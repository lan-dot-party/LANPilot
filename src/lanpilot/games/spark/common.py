"""What the games on the Spark engine share: control over the server's web interface.

Protocol facts and how they were measured: docs/games/natural-selection-2.md. What to know:

* The web interface tells everything but the number of places and whether joining needs a
  password. Both come from the Steam query; a server that is hidden (``-hidden``) or has no Steam
  does not answer it, and the status then goes without them.
* Console commands have no answer, so LANPilot looks whether they had an effect.
* Natural Selection 2 loads another map when it does not know the one it is told, and NS2: Combat
  does nothing. The name is therefore looked up in the server's own list first.
* The map cycle is read and written as a whole. Entries may carry mods, which stay with their map.
* The server changes the map at the end of a round, but only after the map has run for the
  time of the cycle. The time 0 switches that off.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from ipaddress import IPv4Network
from typing import Any, ClassVar

from pydantic import Field, SecretStr, field_validator

from lanpilot.core.adapters import (
    AdapterError,
    Capability,
    CommandRejectedError,
    ConnectionSettings,
    DiscoveredServer,
    GameAdapter,
    LimitField,
    Limits,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    Rotation,
    RotationFile,
    RotationScope,
    RotationStorage,
    ServerStatus,
)
from lanpilot.core.transports import a2s
from lanpilot.core.transports.spark import LoadingMapError, SparkWeb
from lanpilot.games.common import clean_reason, find_by_a2s, shown
from lanpilot.i18n import M

MAP_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
MOD_ID = re.compile(r"[0-9A-Fa-f]{1,16}")
# A Steam account as the number behind [U:1:…].
ACCOUNT = re.compile(r"[1-9][0-9]{0,9}")
# The Steam query answers one port above the game, which is on 27015 unless somebody changed it.
QUERY_PORTS = tuple(range(27016, 27022))
QUERY_SECONDS = 1.5
QUERY_AGAIN_SECONDS = 30.0
START_SECONDS = 5.0  # until a map change begins; measured: 0.5
REMOVED_SECONDS = 3.0
LOOK_AGAIN_SECONDS = 0.3
MOST_REASON_WORDS = 20
MOST_MAPS = 2000
MOST_NUMBER = 2**53
MOST_PLAYERS = 256
TEAMS = {0: "Ready room", 1: "Marines", 2: "Aliens", 3: "Spectators"}
# "time" of the map cycle.
MAP_TIME = LimitField("map_time", M("Time on a map"), M("minutes"))


class SparkConnection(ConnectionSettings):
    port: int = Field(
        default=8080,
        title=M("Web interface port"),
        description=M("The value of -webport. The server also needs -webadmin and -webdomain."),
        ge=1,
        le=65535,
    )
    username: str = Field(
        default="admin",
        title=M("User of the web interface"),
        description=M("The value of -webuser on the server's command line."),
        min_length=1,
        max_length=64,
    )
    password: SecretStr = Field(
        title=M("Password of the web interface"),
        description=M("The value of -webpassword on the server's command line."),
    )
    query_port: int = Field(
        default=27016,
        title=M("Query port"),
        description=M(
            "One above the game port. Only the number of places comes from here; a hidden "
            "server does not answer on it."
        ),
        ge=1,
        le=65535,
    )

    @field_validator("username")
    @classmethod
    def _check_username(cls, value: str) -> str:
        if ":" in value or not value.isprintable():
            raise ValueError(M("must not contain a colon"))
        return value


def whole(value: object) -> int | None:
    """A JSON number as a whole one; scores and resources are fractions sometimes."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return int(value) if -MOST_NUMBER < value < MOST_NUMBER else None  # also not for NaN


def number(value: object) -> float:
    return round(float(value), 1) if isinstance(value, int | float) and whole(value) else 0.0


def entry_name(entry: object) -> str | None:
    """The map of one entry of the cycle: a name, or an object that also names mods."""
    name = entry.get("map") if isinstance(entry, dict) else entry
    return name if isinstance(name, str) and MAP_NAME.fullmatch(name) else None


class SparkAdapter(GameAdapter):
    """Status and control of one server. Subclasses add the folder and the map rotation."""

    family = "spark"
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.LOAD_STATS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_SOFT,
            Capability.RESTART_HARD,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.BAN,
            Capability.LIMITS,
            Capability.ROTATION,
            Capability.CHAT,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.DISCOVER,
        }
    )
    connection_schema = SparkConnection
    limits_shared = True
    limits_saved_by_game = True
    rotation_storage = RotationStorage.FILE
    rotation_scope = RotationScope.PLAIN
    #: Whether the server takes the first map of the cycle after a round, whatever map ran.
    cycle_starts_over: ClassVar[bool] = False
    #: The game's folder in the Steam query.
    folder: ClassVar[str]

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, SparkConnection)  # noqa: S101 - see base class
        self._query_address = (connection.host, connection.query_port)
        self._web = SparkWeb(
            connection.host,
            connection.port,
            connection.username,
            connection.password.get_secret_value(),
        )
        self._steam: a2s.ServerInfo | None = None
        self._steam_asked = -math.inf

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        found = await find_by_a2s(cls.id, cls.folder, networks, wait, QUERY_PORTS)
        # The answer does not name the port of the web interface.
        return [
            DiscoveredServer(
                cls.id, item.host, name=item.name, values={"query_port": str(item.port)}
            )
            for item in found
        ]

    # --- status --------------------------------------------------------------------------

    async def _state(self) -> dict[str, Any]:
        state = await self._web.get("json")
        if not isinstance(state, dict) or not isinstance(state.get("player_list"), list | dict):
            raise ProtocolError(M("The server's answer could not be read."))
        return state

    async def _places(self) -> a2s.ServerInfo | None:
        """The answer to the Steam query, asked for now and then only."""
        now = time.monotonic()
        if now - self._steam_asked >= QUERY_AGAIN_SECONDS:
            self._steam_asked = now
            try:
                self._steam = await a2s.query_info(*self._query_address, QUERY_SECONDS)
            except AdapterError:
                self._steam = None
        return self._steam

    async def query(self) -> ServerStatus:
        state = await self._state()
        steam = await self._places()
        name = state.get("map")
        return ServerStatus(
            name=shown(state.get("server_name", "")),
            players=len(state["player_list"]),
            max_players=steam.max_players if steam else 0,
            map=MapRef(name) if isinstance(name, str) and MAP_NAME.fullmatch(name) else None,
            password_protected=steam.password if steam else None,
            load={"FPS": number(state.get("frame_rate"))},
        )

    # --- maps ----------------------------------------------------------------------------

    async def list_maps(self) -> Sequence[MapRef]:
        answer = await self._web.get("getmaplist")
        if not isinstance(answer, list):
            raise ProtocolError(M("The server's answer could not be read."))
        maps = []
        for item in answer[:MOST_MAPS]:
            name = item.get("name") if isinstance(item, dict) else None
            if not isinstance(name, str) or not MAP_NAME.fullmatch(name):
                continue
            mod = item.get("modId")
            # A map from the Steam Workshop: the number in hexadecimal.
            extra = (
                {"workshop_id": str(int(mod, 16))}
                if isinstance(mod, str) and MOD_ID.fullmatch(mod) and mod.strip("0")
                else {}
            )
            maps.append(MapRef(name, extra=extra))
        return maps

    async def change_map(self, target: MapRef) -> None:
        # An unknown name would make Natural Selection 2 load some other map.
        if target.key not in {item.key for item in await self.list_maps()}:
            raise CommandRejectedError(M("The server does not have this map."))
        await self._load(target.key)

    async def _load(self, name: str) -> None:
        before = whole((await self._state()).get("uptime")) or 0
        await self._web.command(f"sv_changemap {name}")
        deadline = time.monotonic() + START_SECONDS
        while time.monotonic() < deadline:
            await asyncio.sleep(LOOK_AGAIN_SECONDS)
            try:
                state = await self._state()
            except LoadingMapError:
                return
            # "uptime" counts from the start of the map.
            if state.get("map") == name and (whole(state.get("uptime")) or 0) < before:
                return
        raise CommandRejectedError(M("The server did not change the map."))

    async def restart(self, mode: RestartMode) -> None:
        if mode is RestartMode.SOFT:
            await self._web.command("sv_reset")
            return
        name = (await self._state()).get("map")
        if not isinstance(name, str) or not MAP_NAME.fullmatch(name):
            raise CommandRejectedError(M("The server did not report its current map."))
        await self._load(name)

    # --- players and chat ----------------------------------------------------------------

    async def list_players(self) -> Sequence[Player]:
        entries = (await self._state())["player_list"]
        people = [
            (item, str(whole(item.get("steamid")) or 0), item.get("isbot") == "true")
            for item in (entries[:MOST_PLAYERS] if isinstance(entries, list) else ())
            if isinstance(item, dict)
        ]
        # Bots and players without Steam all have account 0, so no command can name them. Of
        # two players with the same account the server would take the last one.
        accounts = Counter(account for _, account, _ in people)
        players: list[Player] = []
        for item, account, bot in people:
            known = not bot and accounts[account] == 1 and ACCOUNT.fullmatch(account) is not None
            team = whole(item.get("team"))
            players.append(
                Player(
                    id=account if known else f"#{len(players) + 1}",
                    name=shown(item.get("name", ""), "?"),
                    score=whole(item.get("score")),
                    ping=None if bot else whole(item.get("ping")),
                    team=TEAMS.get(team) if team is not None else None,
                    bot=bot,
                    can_kick=known,
                    can_ban=known,
                )
            )
        return players

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove(f"sv_kick {self._account(player)} {self._reason(reason)}", player)

    async def ban(self, player: Player, reason: str = "") -> None:
        # 0 minutes: for good, until somebody takes the ban back with sv_unban.
        await self._remove(f"sv_ban {self._account(player)} 0 {self._reason(reason)}", player)

    @staticmethod
    def _account(player: Player) -> str:
        if not ACCOUNT.fullmatch(player.id):
            raise CommandRejectedError(M("This player cannot be named in a command."))
        return player.id

    @staticmethod
    def _reason(reason: str) -> str:
        return " ".join(clean_reason(reason).split()[:MOST_REASON_WORDS])

    async def _remove(self, command: str, player: Player) -> None:
        await self._web.command(command.strip())
        deadline = time.monotonic() + REMOVED_SECONDS
        while any(item.id == player.id for item in await self.list_players()):
            if time.monotonic() >= deadline:
                raise CommandRejectedError(M("The server did not remove the player."))
            await asyncio.sleep(LOOK_AGAIN_SECONDS)

    async def say(self, message: str) -> None:
        await self._web.command(f"sv_say {message}")

    # --- limits and the order of the maps ------------------------------------------------

    async def _cycle(self) -> dict[str, Any]:
        cycle = await self._web.get("getmapcycle")
        if not isinstance(cycle, dict) or not isinstance(cycle.get("maps"), list):
            raise ProtocolError(M("The server's map cycle could not be read."))
        return cycle

    async def read_limits(self) -> Limits:
        value = (await self._cycle()).get("time")
        minutes = whole(value)
        if minutes is not None and (minutes != value or not 0 <= minutes <= MAP_TIME.most):
            minutes = None
        return Limits("", (MAP_TIME,), {MAP_TIME.key: minutes})

    async def set_limits(self, values: Mapping[str, int]) -> None:
        if values.keys() != {MAP_TIME.key}:
            raise CommandRejectedError(M("These limits cannot be sent to the server."))
        cycle = await self._cycle()
        await self._web.set_map_cycle({**cycle, "time": values[MAP_TIME.key]})

    async def _next(self, names: Sequence[str]) -> str:
        """The map the server takes after the round, from a cycle in order."""
        if self.cycle_starts_over:
            return names[0]
        running = (await self._state()).get("map")
        # As the game does: the last entry with that name counts, and no entry means the first map.
        place = max((index for index, name in enumerate(names) if name == running), default=-1)
        return names[(place + 1) % len(names)]

    async def read_rotation(self) -> Rotation:
        cycle = await self._cycle()
        names = [name for entry in cycle["maps"] if (name := entry_name(entry))]
        coming = None
        if names and cycle.get("mode") != "random":
            coming = await self._next(names)
        return Rotation(
            "",
            tuple(MapRef(name) for name in names),
            MapRef(coming) if coming else None,
            source=json.dumps({key: cycle[key] for key in ("maps", "mode") if key in cycle}),
        )

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        names = [item.key for item in maps]
        if not names or not all(MAP_NAME.fullmatch(name) for name in names):
            raise CommandRejectedError(M("This rotation cannot be sent to the server."))
        cycle = await self._cycle()
        own = self._own(source)
        if own is not None and {entry_name(entry) for entry in own["maps"]} >= set(names):
            await self._web.set_map_cycle({**cycle, **own})
            return
        names = names[first:] + names[:first]
        entries = {name: entry for entry in cycle["maps"] if (name := entry_name(entry))}
        missing = [name for name in names if name not in entries]
        if missing:
            entries.update(await self._new_entries(missing, cycle.get("mods")))
        ordered = [entries[name] for name in names]
        await self._web.set_map_cycle({**cycle, "mode": "order", "maps": ordered})

    async def _new_entries(self, names: Sequence[str], mods: object) -> dict[str, object]:
        """Entries for maps that are not in the cycle yet: as the game's own web page makes them,
        with the mod a map comes from."""
        active = mods if isinstance(mods, list) else []
        found: dict[str, object] = {name: name for name in names}
        for item in await self.list_maps():
            number = item.extra.get("workshop_id")
            if item.key in found and number and (mod := f"{int(number):x}") not in active:
                found[item.key] = {"map": item.key, "mods": [mod]}
        return found

    @staticmethod
    def _own(source: str) -> dict[str, Any] | None:
        """The list the server had before, as :meth:`read_rotation` kept it."""
        try:
            own = json.loads(source) if source else None
        except (ValueError, RecursionError):
            return None
        return own if isinstance(own, dict) and isinstance(own.get("maps"), list) else None

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        cycle = {"time": 30, "mode": "order", "maps": [item.key for item in maps]}
        return RotationFile(
            "MapCycle.json",
            json.dumps(cycle, indent=4) + "\n",
            M(
                "Belongs into the folder named with -config_path on the server's command line. "
                "The server reads it when it starts; the time is in minutes."
            ),
        )

    # --- console -------------------------------------------------------------------------

    async def console(self, command: str) -> str:
        await self._web.command(command)
        return M(
            "Sent. The game's web interface does not return what a command prints, "
            "also not whether the command exists."
        )
