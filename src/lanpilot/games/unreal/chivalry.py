"""Chivalry: Medieval Warfare (Unreal Engine 3): status from a query, control over its own RCon.

Protocol facts and how they were measured: docs/games/chivalry.md. What to know:

* The RCon tells the players and the maps of the rotation, but not the running map: the one it names
  is outdated after the first change. The Steam query tells it, or in LAN mode the LAN beacon.
* A map's name begins with its game type. The server loads the next map of its rotation if it does
  not have the one it is told.
* A kick only asks the player's game to leave, so LANPilot looks whether the player is gone.
* Bots exist, but the only way to ask for them from outside is an option of the next map's address,
  and the server never forgets the first number it got. LANPilot does not offer that.
"""

from __future__ import annotations

import asyncio
import re
import textwrap
from collections.abc import Mapping, Sequence
from ipaddress import IPv4Network
from typing import Any

from opengsq.protocols.udk import UDK
from pydantic import Field, SecretStr

from lanpilot.core import catalog, discovery
from lanpilot.core.adapters import (
    Capability,
    CommandRejectedError,
    ConnectionSettings,
    DiscoveredServer,
    GameAdapter,
    MapRef,
    Player,
    RestartMode,
    Rotation,
    RotationFile,
    RotationScope,
    RotationStorage,
    ServerStatus,
    ServerUnreachableError,
    UnsupportedError,
)
from lanpilot.core.transports import a2s
from lanpilot.core.transports.chivalry import (
    LINE_LENGTH,
    PLAYER_ID,
    ChivalryRcon,
    Message,
    ServerState,
    text,
)
from lanpilot.core.transports.udk_beacon import query_beacon
from lanpilot.games.common import A2S_ANSWERS, QUERY_TIMEOUT_SECONDS, clean_reason, shown
from lanpilot.games.unreal.common import KICK_SECONDS, MAP_NAME, STILL_THERE
from lanpilot.games.unreal.discovery import find_beacons
from lanpilot.i18n import M

FOLDER = "chivalrymedievalwarfare"  # in the Steam query
QUERY_PORTS = (27015, 27016, 7779)
MAP_PROPERTY = 0x50000000  # of the beacon
TRAVEL_SECONDS = 4.0
STEAM_ID = re.compile(r"[1-9]\d{0,19}")
# By the beginning of a map's name.
GAME_TYPES: Mapping[str, str] = {
    "aocto": "Team Objective",
    "to2": "Team Objective",
    "aoctd": "Team Deathmatch",
    "aoclts": "Last Team Standing",
    "aocffa": "Free For All",
    "aockoth": "King of the Hill",
    "aocctf": "Capture the Flag",
    "aocduel": "Duel",
}


class ChivalryBeacon(UDK):  # type: ignore[misc]  # opengsq has no type hints
    """The LAN beacon as this game speaks it: a later version than UT3's, with an id of its own."""

    def __init__(self, host: str) -> None:
        super().__init__(host)
        self.packet_version = 7
        self.game_id = 0x4D5707DB

    def _is_valid_response(self, buffer: bytes) -> bool:
        # Asked for platform 1 (Windows), a server on Linux answers with platform 0.
        if len(buffer) < 2:
            return False
        return bool(super()._is_valid_response(buffer[:1] + bytes([self.platform]) + buffer[2:]))

    def _read_string(self, br: Any) -> str:
        length = int.from_bytes(br.read_bytes(4), "big", signed=True)
        return bytes(br.read_bytes(length)).decode("utf-8", "replace") if length > 0 else ""


class ChivalryConnection(ConnectionSettings):
    port: int = Field(
        default=7777,
        title=M("Game port"),
        description=M("Needed for a server in LAN mode, which does not answer the Steam query."),
        ge=1,
        le=65535,
    )
    query_port: int = Field(
        default=27015,
        title=M("Query port"),
        description=M("QueryPort of the server (LinuxGSM uses 7779)."),
        ge=1,
        le=65535,
    )
    rcon_port: int = Field(
        default=27960,
        title=M("RCON port"),
        description=M("RConPort in [AOC.AOCRCon] of the server's UDKGame.ini."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("Admin password"),
        description=M("AdminPassword in [Engine.AccessControl] of the server's UDKGame.ini."),
    )


def _map(key: str) -> MapRef:
    return MapRef(key, None, GAME_TYPES.get(key.partition("-")[0].lower()))


class ChivalryAdapter(GameAdapter):
    id = "chivalry"
    name = "Chivalry: Medieval Warfare"
    family = "unreal"
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_HARD,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.BAN,
            Capability.CHAT,
            Capability.ROTATION,
            Capability.DISCOVER,
        }
    )
    connection_schema = ChivalryConnection
    unplayable_maps = re.compile(r"AOCTUT-.*", re.IGNORECASE)
    rotation_storage = RotationStorage.BY_HAND
    rotation_scope = RotationScope.MIXED
    rotation_takes_next = False
    rotation_hint = M("Players can vote for another map, unless the server forbids it.")

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, ChivalryConnection)  # noqa: S101 - see base class
        self._settings = connection
        self._rcon = ChivalryRcon(
            connection.host, connection.rcon_port, connection.rcon_password.get_secret_value()
        )
        # The rotation's way of writing names; the queries answer in lower case.
        self._keys: dict[str, str] = {}
        self._lan = False  # which of the two queries answered last

    # --- status --------------------------------------------------------------------------

    async def query(self) -> ServerStatus:
        for lan in (self._lan, not self._lan):
            try:
                status = await (self._by_beacon() if lan else self._by_steam())
            except ServerUnreachableError:
                continue
            self._lan = lan
            return status
        raise ServerUnreachableError(
            M("The server answered neither the Steam query nor the search for LAN servers.")
        )

    async def _by_steam(self) -> ServerStatus:
        info = await a2s.query_info(
            self._settings.host, self._settings.query_port, QUERY_TIMEOUT_SECONDS
        )
        return self._status(info.name, info.players, info.max_players, info.map)

    async def _by_beacon(self) -> ServerStatus:
        beacon = ChivalryBeacon(self._settings.host)
        found = await query_beacon(beacon, self._settings.host, self._settings.port)
        return self._status(
            found["name"], found["num_players"], found["max_players"], _beacon_map(found)
        )

    def _status(self, name: object, players: int, most: int, key: str) -> ServerStatus:
        known = MAP_NAME.fullmatch(key) is not None
        return ServerStatus(
            name=shown(name),
            players=max(0, players),
            max_players=max(0, most),
            map=MapRef(self._keys.get(key.lower(), key)) if known else None,
            game_type=_map(key).game_type if known else None,
        )

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        public, beacons = await asyncio.gather(
            cls._find_public(networks, wait),
            find_beacons(ChivalryBeacon("255.255.255.255"), networks, wait),
        )
        found = {(item.host, item.port): item for item in public}
        for host, parsed in beacons:
            port = parsed["raw"]["hostport"]
            if 0 < port < 65536:
                item = DiscoveredServer(cls.id, host, port, name=shown(parsed["name"]))
                found.setdefault((host, port), item)
        return list(found.values())

    @classmethod
    async def _find_public(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> list[DiscoveredServer]:
        packets = [(a2s.QUERY, port) for port in QUERY_PORTS]
        replies = await discovery.broadcast(networks, packets, wait)
        senders = {(item.host, item.port) for item in replies if item.data.startswith(A2S_ANSWERS)}

        async def look(host: str, port: int) -> DiscoveredServer | None:
            info = await a2s.query_info(host, port, QUERY_TIMEOUT_SECONDS)
            if info.folder != FOLDER or not info.port:
                return None
            values = {"query_port": str(port)}
            return DiscoveredServer(cls.id, host, info.port, shown(info.name), values=values)

        return await discovery.gather_found(look(host, port) for host, port in sorted(senders))

    # --- maps ----------------------------------------------------------------------------

    async def _state(self) -> ServerState:
        async with self._rcon.session() as session:
            return await session.state()

    async def _travel(self, address: str) -> None:
        async with self._rcon.session() as session:
            await session.state()  # it ends with the message that is waited for
            await session.send(Message.CHANGE_MAP, text(address))
            if not await session.wait_for(Message.MAP_CHANGED, TRAVEL_SECONDS):
                raise CommandRejectedError(
                    M("The server did not start the change. It may be loading another map.")
                )

    async def list_maps(self) -> Sequence[MapRef]:
        """The maps of the rotation, then the other ones that come with the game."""
        names = {name.lower(): name for name in (await self._state()).maps}
        self._keys = dict(names)
        for key in catalog.load().keys(self.id):
            names.setdefault(key, key)
        return [_map(name) for name in names.values() if MAP_NAME.fullmatch(name)]

    async def change_map(self, target: MapRef) -> None:
        if not MAP_NAME.fullmatch(target.key):
            raise CommandRejectedError(M("This map cannot be sent to the server."))
        await self._travel(target.key)

    async def restart(self, mode: RestartMode) -> None:
        if mode is RestartMode.SOFT:
            raise UnsupportedError(M("{game} cannot restart only the round", game=self.name))
        await self._travel("?restart")

    async def read_rotation(self) -> Rotation:
        maps = (await self._state()).maps
        return Rotation("", tuple(_map(name) for name in maps if MAP_NAME.fullmatch(name)))

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        lines = "".join(f"Maplist={item.key}\n" for item in maps)
        return RotationFile(
            "UDKGame.ini",
            f"[AOC.AOCGame]\n{lines}",
            M(
                "Replace the lines Maplist= under [AOC.AOCGame] in the server's "
                "PCServer-UDKGame.ini while the server is stopped."
            ),
        )

    # --- players and chat ----------------------------------------------------------------

    async def list_players(self) -> Sequence[Player]:
        return [
            Player(id=str(number), name=shown(name))
            if number
            # Bots, and the peasants and the like of some maps.
            else Player(f"bot-{place}", shown(name), bot=True, can_kick=False, can_ban=False)
            for place, (number, name) in enumerate((await self._state()).players)
        ]

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove(Message.KICK_PLAYER, player, reason)

    async def ban(self, player: Player, reason: str = "") -> None:
        await self._remove(Message.BAN_PLAYER, player, reason)

    async def _remove(self, kind: Message, player: Player, reason: str) -> None:
        if not STEAM_ID.fullmatch(player.id) or int(player.id) >= 1 << 64:
            raise CommandRejectedError(M("This player cannot be removed over RCON."))
        number = int(player.id)
        async with self._rcon.session() as session:
            players = [who for who, _ in (await session.state()).players]
            if players.count(number) != 1:
                raise CommandRejectedError(M("The player is no longer on the server."))
            await session.send(kind, PLAYER_ID.pack(number) + text(clean_reason(reason)))
            if not await session.wait_for(Message.PLAYER_DISCONNECT, KICK_SECONDS, number):
                raise CommandRejectedError(STILL_THERE)

    async def say(self, message: str) -> None:
        lines = textwrap.wrap(message, LINE_LENGTH)
        async with self._rcon.session() as session:
            for line in lines:
                await session.send(Message.SAY_ALL, text(line))
            # The server reads what came with its next frame; until then the connection stays.
            await session.state()


def _beacon_map(found: Mapping[str, Any]) -> str:
    for item in found["raw"]["settings_properties"]:
        if item["id"] == MAP_PROPERTY and isinstance(item["data"], str):
            return str(item["data"])
    return ""
