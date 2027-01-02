"""Pavlov VR. Facts and how they were measured: docs/games/unreal4.md. What to know:

* The console is one of its own with JSON answers; the Steam query does not exist.
* ``SwitchMap`` says "true" to everything, also when nothing follows, so LANPilot looks whether the
  map changes. An unknown map ends in Datacenter, an unknown game type in Team Deathmatch.
* The map rotation is in Game.ini, and the server saves every change. It never gives up its last
  entry, and it counts its place in the list by number: LANPilot cannot tell what comes next.
* Bots play, but the server neither lists nor counts them.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Mapping, Sequence
from typing import ClassVar

from pydantic import Field, SecretStr

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
    GameAdapter,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    Rotation,
    RotationFile,
    RotationScope,
    RotationStorage,
    ServerStatus,
    ServerUnreachableError,
)
from lanpilot.core.transports.pavlov import PavlovRcon
from lanpilot.games.common import shown
from lanpilot.i18n import M

RCON_PORT = 9100
MAP_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
GAME_TYPE = re.compile(r"[A-Za-z0-9_]{1,24}")
PLAYER_ID = re.compile(r"[A-Za-z0-9_.-]{1,80}")
COUNT = re.compile(r"(\d{1,4})/(\d{1,4})")
HELP_LINE = re.compile(r"([A-Za-z]{2,40})((?: \S{1,40}){0,4})")
ENDS_SERVER = re.compile(r"shutdownserver(?![a-z0-9_])", re.IGNORECASE)
# A command that is unknown gets no answer; the slowest known one took nine seconds, with a map.
CONSOLE_SECONDS = 10.0
MAX_PLAYERS = 256
# Loading took three to nine seconds on a slow machine, and LANPilot gives an action 15.
CHANGE_SECONDS = 11.0
POLL_SECONDS = 0.5

GAME_TYPES: Mapping[str, str] = {
    "BR": "Battle Royale",
    "CTF": "Capture the Flag",
    "CUSTOM": "Custom",
    "DM": "Deathmatch",
    "GUN": "Gun Game",
    "HIDE": "The Hidden",
    "HNT": "Hunt",
    "INFECTION": "Infection",
    "KH": "Killhouse",
    "KOTH": "King of the Hill",
    "OITC": "One in the Chamber",
    "PH": "Prop Hunt",
    "PUSH": "Push",
    "SND": "Search and Destroy",
    "TANKTDM": "Tank Team Deathmatch",
    "TDM": "Team Deathmatch",
    "TTT": "Trouble in Terrorist Town",
    "TTTCLASSIC": "Trouble in Terrorist Town (classic)",
    "WW2GUN": "WW2 Gun Game",
    "ZWV": "Zombie Waves",
}
CODES = {title: code for code, title in GAME_TYPES.items()}
REPORTED_AS = {"WW2TDM": "TANKTDM"}  # what ServerInfo calls a game type -> what commands take
# Every one was loaded on a real server; the titles are the server's.
STOCK_MAPS: Mapping[str, str] = {
    "autumn": "Autumn",
    "bridge": "Bridge",
    "bunker": "Bunker",
    "carnival": "Carnival",
    "containeryard": "Container Yard",
    "datacenter": "Datacenter",
    "foundation": "Foundation",
    "haguenau": "Haguenau",
    "harbor": "Harbor",
    "hospital": "Hospital",
    "industry": "Industry",
    "japan": "Japan",
    "killhouse": "Killhouse",
    "ogcontainers": "OG Containers",
    "sand": "Sand",
    "santorini": "Santorini",
    "siberia": "Siberia",
    "stalingrad": "Stalingrad",
    "stalingrad_shack": "Stalingrad Shack",
    "station": "Station",
}
NIGHT_MAPS: Mapping[str, str] = {
    "containeryard_night": "Container Yard Massacre",
    "datacenter_night": "Datacenter Night",
    "industry_night": "Industry Night",
    "sand_night": "Sand Night",
    "santorini_night": "Santorini Night",
    "siberia_night": "Siberia Night",
    "stalingrad_night": "Stalingrad Night",
    "station_night": "Station Night",
}
# What the game's wiki names for them. Everything else can still stand in the rotation.
DAY_TYPES = (
    *("DM", "GUN", "KOTH", "OITC", "PH", "PUSH"),
    *("SND", "TDM", "TTT", "TTTCLASSIC", "WW2GUN", "ZWV"),
)
NIGHT_TYPES = ("HIDE", "INFECTION", "ZWV")


def map_ref(key: str, code: str) -> MapRef:
    """A map with its game type, also one that does not come with the game."""
    small = key.lower()
    title = STOCK_MAPS.get(small) or NIGHT_MAPS.get(small)
    code = REPORTED_AS.get(code.upper(), code)
    return MapRef(small if title else key, title, GAME_TYPES.get(code.upper(), code) or None)


STOCK = tuple(
    map_ref(key, code)
    for maps, codes in ((STOCK_MAPS, DAY_TYPES), (NIGHT_MAPS, NIGHT_TYPES))
    for key in maps
    for code in (*codes, *(("TANKTDM",) if key == "stalingrad" else ()))
)


class PavlovConnection(ConnectionSettings):
    port: int = Field(
        default=RCON_PORT,
        title=M("RCON port"),
        description=M("The value of Port in Pavlov/Saved/Config/RconSettings.txt."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"),
        description=M("The value of Password in Pavlov/Saved/Config/RconSettings.txt."),
        min_length=1,
    )


def _text(source: Mapping[str, object], key: str) -> str:
    value = source.get(key)
    return value if isinstance(value, str) else ""


def _whole(value: object) -> int | None:
    """A number, which the server sometimes sends as text."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float) and -1e6 < value < 1e6:
        return round(value)
    if isinstance(value, str) and re.fullmatch(r"-?\d{1,6}", value):
        return int(value)
    return None


class PavlovAdapter(GameAdapter):
    id = "pavlov"
    name = "Pavlov VR"
    family = "unreal4"
    connection_schema = PavlovConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_HARD,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.BAN,
            Capability.ROTATION,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
        }
    )
    rotation_storage = RotationStorage.FILE
    rotation_scope: ClassVar[RotationScope] = RotationScope.MIXED
    rotation_takes_next = False
    rotation_hint = M(
        "The server counts its place in this list by itself. A map change by hand does not move "
        "it, and a new list goes on at the same place."
    )

    def __init__(self, connection: ConnectionSettings) -> None:
        assert isinstance(connection, PavlovConnection)  # noqa: S101 - see base class
        super().__init__(connection)
        self._rcon = PavlovRcon(
            connection.host, connection.port, connection.rcon_password.get_secret_value()
        )
        self._remembered: dict[tuple[str, str], MapRef] = {}

    async def close(self) -> None:
        await self._rcon.close()

    # --- status ------------------------------------------------------------------------

    async def _info(self) -> Mapping[str, object]:
        answer = await self._rcon.execute("ServerInfo")
        info = answer.get("ServerInfo")
        if isinstance(info, dict):
            return info
        if answer.get("Successful") is False:
            raise CommandRejectedError(M("The server is busy loading a map."))
        raise ProtocolError(M("The server's status answer could not be read."))

    async def query(self) -> ServerStatus:
        info = await self._info()
        count = COUNT.fullmatch(_text(info, "PlayerCount"))
        key = _text(info, "MapLabel")
        if count is None or not key:
            raise ProtocolError(M("The server's status answer could not be read."))
        running = map_ref(shown(key), shown(_text(info, "GameMode")))
        if running.name is None:
            running = MapRef(running.key, shown(_text(info, "MapName")) or None, running.game_type)
        details: dict[str, str] = {}
        if info.get("Teams") is True:
            scores = _whole(info.get("Team0Score")), _whole(info.get("Team1Score"))
            if None not in scores:
                details[M("Score")] = f"{scores[0]} : {scores[1]}"
        return ServerStatus(
            name=shown(_text(info, "ServerName"), self.name),
            players=int(count[1]),
            max_players=int(count[2]),
            map=running,
            game_type=running.game_type,
            details=details,
        )

    # --- maps --------------------------------------------------------------------------

    async def _listed(self) -> list[tuple[str, str]]:
        """The entries of the rotation as the server has them."""
        entries = (await self._rcon.execute("MapList")).get("MapList")
        if not isinstance(entries, list):
            raise ProtocolError(M("The server's list of maps could not be read."))
        return [
            (_text(item, "MapId"), _text(item, "GameMode"))
            for item in entries
            if isinstance(item, dict)
        ]

    async def _rotation(self) -> list[MapRef]:
        return [
            map_ref(key, code)
            for key, code in await self._listed()
            if MAP_NAME.fullmatch(key) and GAME_TYPE.fullmatch(code)
        ]

    async def list_maps(self) -> Sequence[MapRef]:
        found = {(item.key, item.game_type or ""): item for item in STOCK}
        for item in await self._rotation():
            found.setdefault((item.key, item.game_type or ""), item)
        return list((self._remembered | found).values())

    def remember_maps(self, maps: Sequence[MapRef]) -> None:
        self._remembered = {
            (item.key, item.game_type or ""): item for item in maps if self._line(item) is not None
        }

    @staticmethod
    def _line(item: MapRef) -> str | None:
        """What commands take for a map; ``None`` if it cannot be sent."""
        code = CODES.get(item.game_type or "", item.game_type or "")
        if MAP_NAME.fullmatch(item.key) and GAME_TYPE.fullmatch(code):
            return f"{item.key} {code}"
        return None

    async def change_map(self, target: MapRef) -> None:
        line = self._line(target)
        if line is None:
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        before = await self._running()
        if (await self._rcon.execute(f"SwitchMap {line}")).get("SwitchMap") is not True:
            raise CommandRejectedError(M("The server refused the map change."))
        wanted = (target.key.lower(), line.partition(" ")[2].upper())
        # The server says so to everything, and now and then nothing follows.
        now = before
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(CHANGE_SECONDS):
                while (now := await self._running()) != wanted:
                    # A map with rules of its own names another game type than it was given.
                    if now is not None and now[0] == wanted[0] and now != before:
                        return
                    await asyncio.sleep(POLL_SECONDS)
        if now is None or now == wanted:
            return
        raise CommandRejectedError(
            M("The server accepted the map change, but stayed on its map. Try again in a moment.")
        )

    async def _running(self) -> tuple[str, str] | None:
        """Map and game type, or ``None`` while the server is between two maps."""
        try:
            info = await self._info()
        except (CommandRejectedError, ServerUnreachableError):
            return None  # a large map keeps the server from answering for over 14 seconds
        if _text(info, "RoundState") == "Rotating":
            return None
        return _text(info, "MapLabel").lower(), _text(info, "GameMode").upper()

    async def restart(self, mode: RestartMode) -> None:
        if mode is not RestartMode.HARD:
            await super().restart(mode)
        running = (await self.query()).map
        assert running is not None  # noqa: S101 - see query()
        await self.change_map(running)

    # --- the order of the maps ---------------------------------------------------------

    async def read_rotation(self) -> Rotation:
        return Rotation("", tuple(await self._rotation()))

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        lines = [self._line(item) for item in (*maps[first:], *maps[:first])]
        if not lines or None in lines:
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        before = [f"{key} {code}" for key, code in await self._listed()]
        # The new ones first: the server keeps its last entry, and it always removes the first
        # one that fits, which then is an old one.
        for line in lines:
            await self._rcon.execute(f"AddMapRotation {line}")
        for line in before:
            await self._rcon.execute(f"RemoveMapRotation {line}")

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        text = ""
        for item in maps:
            key, _, code = (self._line(item) or "").partition(" ")
            if key:
                text += f'MapRotation=(MapId="{key}", GameMode="{code}")\n'
        return RotationFile(
            "Game.ini",
            text,
            M(
                "Put these lines under [/Script/Pavlov.DedicatedServer] in Game.ini, in place of "
                "the ones there, while the server is stopped."
            ),
        )

    # --- players -----------------------------------------------------------------------

    async def list_players(self) -> Sequence[Player]:
        items = (await self._rcon.execute("InspectAll")).get("InspectList")
        if not isinstance(items, list):
            raise ProtocolError(M("The server's list of players could not be read."))
        players: dict[str, Player] = {}
        for place, item in enumerate(items[:MAX_PLAYERS]):
            if not isinstance(item, dict):
                continue
            number = _text(item, "UniqueId")
            known = PLAYER_ID.fullmatch(number) is not None and number not in players
            key = number if known else f"?{place}"
            players[key] = Player(
                id=key,
                name=discovery.clean_text(_text(item, "PlayerName")) or shown(number, "?"),
                score=_whole(item.get("Score")),
                ping=_whole(item.get("Ping")),
                can_kick=known,
                can_ban=known,
            )
        return list(players.values())

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("Kick", player)

    async def ban(self, player: Player, reason: str = "") -> None:
        await self._remove("Ban", player)

    async def _remove(self, command: str, player: Player) -> None:
        """Neither command takes a reason."""
        if not PLAYER_ID.fullmatch(player.id):
            raise CommandRejectedError(M("This player cannot be removed over RCON."))
        if (await self._rcon.execute(f"{command} {player.id}")).get("Successful") is not True:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))

    # --- console -----------------------------------------------------------------------

    async def console(self, command: str) -> str:
        if ENDS_SERVER.match(command.strip()):
            raise CommandRejectedError(M("LANPilot does not end this server from the console."))
        return await self._rcon.raw(command.strip(), seconds=CONSOLE_SECONDS)

    async def list_commands(self) -> CommandList:
        """``Help`` lists all commands with the names of their arguments."""
        lines = (await self._rcon.execute("Help")).get("Help")
        commands: dict[str, ConsoleCommand] = {}
        for line in lines if isinstance(lines, list) else ():
            found = HELP_LINE.fullmatch(line) if isinstance(line, str) else None
            if found and not ENDS_SERVER.fullmatch(found[1]):
                commands.setdefault(found[1], ConsoleCommand(found[1], found[2].strip()))
        if not commands:
            raise ProtocolError(M("The server's list of commands could not be read."))
        return CommandList(tuple(commands.values()))
