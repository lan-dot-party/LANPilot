"""Squad and Squad 44. Facts and how they were measured: docs/games/unreal4.md. What to know:

* Both have the same kind of console, but Squad's knows more: it tells its layers and its whole
  state, while Squad 44 only tells the running map. LANPilot has a table of its maps.
* Squad has no status query (its query port is open and nobody reads it), Squad 44 has Steam's.
* The answer to an empty packet is followed by seven bytes that belong to nothing, so a harmless
  command marks the end of an answer.
* A wrong password closes the connection without a word.
* Squad travels at once. Squad 44 ends the match instead, which it can only do while people play.
* Both forget the next map when the match is restarted.
"""

from __future__ import annotations

import json
import re
from abc import abstractmethod
from collections.abc import Iterable, Mapping, Sequence
from typing import ClassVar

from pydantic import Field, SecretStr

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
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
from lanpilot.core.adapters.base import answer_lines
from lanpilot.core.transports.a2s import ServerInfo
from lanpilot.core.transports.source_rcon import SourceRcon
from lanpilot.games.common import clean_reason, shown
from lanpilot.games.unreal4.common import (
    RCON_TIMEOUT_SECONDS,
    ConsoleGame,
    UnrealAdapter,
    UnrealConnection,
)
from lanpilot.i18n import M

RCON_PORT = 21114
MARKER = "ShowNextMap"
MAP_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_ .+-]{0,99}")
ONLINE = re.compile(r"-+ Active Players -+")
OFFLINE = re.compile(r"-+ Recently Disconnected Players .*")
# The forms are taken from the servers' own programs. Names may contain anything, so the parts
# behind them are matched from the end.
SQUAD_PLAYER = re.compile(
    r"ID: (\d{1,9}) \| Online IDs: ([^|]{0,200}?) \| Name: (.*) \| Team ID: ([^|]*?)"
    r"(?: \| Party ID: [^|]*)? \| Squad ID: [^|]*(?: \| Is Leader: [^|]*)?(?: \| Role: [^|]*)?"
    r"(?: \| Vehicle: .*)?"
)
SQUAD44_PLAYER = re.compile(
    r"ID: (\d{1,9}) \| SteamID: (\d{1,20}) \| Name: (.*?)"
    r"(?: \| Team ID: ([^|]*?))?(?: \| Squad ID: [^|]*)?"
)
ONLINE_ID = re.compile(r"(EOS|steam): ?([0-9A-Za-z]{1,40})", re.IGNORECASE)
COMMAND_LINE = re.compile(r"([A-Za-z][A-Za-z0-9_.]{1,60})(?: (.*?))?(?: \(([^()].*)\))?")
ENDS_SERVER = re.compile(r"(?:AdminKillServer|DebugCrash|quit|exit)(?![A-Za-z0-9_])", re.IGNORECASE)


class SquadConnection(ConnectionSettings):
    port: int = Field(
        default=RCON_PORT,
        title=M("RCON port"),
        description=M("The value of Port in Rcon.cfg, which also needs Password."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(title=M("RCON password"))


class Squad44Connection(UnrealConnection):
    port: int = Field(
        default=10037,
        title=M("Query port"),
        description=M("The value of -QueryPort on the server's command line."),
        ge=1,
        le=65535,
    )
    rcon_port: int = Field(
        default=RCON_PORT,
        title=M("RCON port"),
        description=M("The value of Port in Rcon.cfg, which also needs Password."),
        ge=1,
        le=65535,
    )


def _console(host: str, port: int, password: SecretStr) -> SourceRcon:
    return SourceRcon(
        host,
        port,
        password.get_secret_value(),
        timeout_seconds=RCON_TIMEOUT_SECONDS,
        marker_command=MARKER,
        closes_when_refused=True,
    )


def parse_players(answer: str, pattern: re.Pattern[str]) -> list[tuple[str, Player]]:
    """Who is online in an answer to ``ListPlayers``, with the number each one has now."""
    found: list[tuple[str, Player]] = []
    lines = iter(answer_lines(answer))
    if ONLINE.fullmatch(next(lines, "").strip()) is None:
        raise ProtocolError(M("The server's list of players could not be read."))
    for line in lines:
        text = line.strip()
        if OFFLINE.fullmatch(text):
            return found
        if not text:
            continue
        item = pattern.fullmatch(text)
        if item is None:
            raise ProtocolError(M("The server's list of players could not be read."))
        online = ONLINE_ID.findall(item[2])
        key = online[0][1] if online else item[2] if item[2].isdigit() else ""
        team = item[4] if item[4] in ("1", "2") else None
        name = discovery.clean_text(item[3].strip()) or key or item[1]
        # Without an id of its own, a player could be mixed up with the next one of that number.
        known = bool(key)
        found.append(
            (
                item[1],
                Player(key or f"#{item[1]}", name, team=team, can_kick=known, can_ban=known),
            )
        )
    raise ProtocolError(M("The server's list of players could not be read."))


class SquadBase(ConsoleGame):
    """What both games can do over the console. Not registered itself."""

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
            Capability.CHAT,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
        }
    )
    ends_server = ENDS_SERVER
    chat_max_length = 200
    rotation_storage = RotationStorage.STEERED
    rotation_scope: ClassVar[RotationScope] = RotationScope.MIXED
    change_command: ClassVar[str]
    next_command: ClassVar[str]
    player_line: ClassVar[re.Pattern[str]]

    async def _order(self, command: str, target: MapRef) -> None:
        if not MAP_NAME.fullmatch(target.key):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        if "ERROR" in await self._console.execute(f"{command} {target.key}"):
            raise CommandRejectedError(M("The server does not have this map."))

    async def change_map(self, target: MapRef) -> None:
        await self._order(self.change_command, target)

    async def restart(self, mode: RestartMode) -> None:
        if mode is not RestartMode.HARD:
            await super().restart(mode)
        await self._console.execute("AdminRestartMatch")

    # --- the next map ------------------------------------------------------------------

    @abstractmethod
    async def _next_map(self) -> MapRef | None: ...

    async def read_rotation(self) -> Rotation:
        return Rotation("", (), await self._next_map())

    # --- players -----------------------------------------------------------------------

    async def _people(self) -> list[tuple[str, Player]]:
        return parse_players(await self._console.execute("ListPlayers"), self.player_line)

    async def list_players(self) -> Sequence[Player]:
        return [player for _, player in await self._people()]

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("AdminKickById {}", player, reason)

    async def ban(self, player: Player, reason: str = "") -> None:
        await self._remove('AdminBanById {} "0"', player, reason)  # 0 is forever

    async def _remove(self, command: str, player: Player, reason: str) -> None:
        # The numbers are given anew with every map, so look up the present one.
        number = next((at for at, other in await self._people() if other.id == player.id), None)
        answer = "ERROR"
        if number is not None and player.can_kick:
            line = f"{command.format(number)} {clean_reason(reason, chr(34)) or 'LANPilot'}"
            answer = await self._console.execute(line)
        if "ERROR" in answer:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))

    # --- chat and console --------------------------------------------------------------

    async def say(self, message: str) -> None:
        # The server takes a double quote at the end away.
        await self._console.execute(f"AdminBroadcast {message.replace(chr(34), chr(39))}")

    async def list_commands(self) -> CommandList:
        commands = []
        for line in answer_lines(await self._console.execute("ListCommands 1")):
            found = COMMAND_LINE.fullmatch(line.strip())
            if found and not self.ends_server.fullmatch(found[1]):
                commands.append(ConsoleCommand(found[1], found[2] or "", found[3] or ""))
        if not commands:
            raise ProtocolError(M("The server's list of commands could not be read."))
        return CommandList(commands)


# --- Squad ----------------------------------------------------------------------------------

LAYER = re.compile(
    r"(.+)_(AAS|RAAS|Invasion|Seed|Skirmish|TC|Insurgency|Destruction|Tanks|Track)_v(\d.*)"
)
GAME_TYPES: Mapping[str, str] = {
    "AAS": "Advance and Secure",
    "RAAS": "Random Advance and Secure",
    "TC": "Territory Control",
}
LEVELS: Mapping[str, str] = {"Sumari": "Sumari Bala"}
RUNNING_LAYER = re.compile(r"Current level is .*, layer is ([^,]+), factions .*")
NEXT_LAYER = re.compile(r"Next level is .*, layer is ([^,]+), factions .*")
WORD_START = re.compile(r"(?<=[a-z])(?=[A-Z])")


def layer_ref(key: str) -> MapRef:
    """A layer: a level with a game type and a version, "AlBasrah_RAAS_v2"."""
    found = LAYER.fullmatch(key)
    if found is None:
        return MapRef(key)
    level = LEVELS.get(found[1]) or WORD_START.sub(" ", found[1]).replace("_", " ")
    version = found[3].replace("_", " ")
    return MapRef(key, name=f"{level} v{version}", game_type=GAME_TYPES.get(found[2], found[2]))


class SquadAdapter(SquadBase):
    id = "squad"
    name = "Squad"
    connection_schema = SquadConnection
    change_command = "AdminChangeLayer"
    next_command = "AdminSetNextLayer"
    player_line = SQUAD_PLAYER
    unplayable_maps = re.compile(r".*Automation.*|.*InstallChunk", re.DOTALL)

    def __init__(self, connection: ConnectionSettings) -> None:
        assert isinstance(connection, SquadConnection)  # noqa: S101 - see base class
        self._settings = connection
        super().__init__(connection)

    def _new_console(self) -> SourceRcon:
        return _console(self._settings.host, self._settings.port, self._settings.rcon_password)

    async def query(self) -> ServerStatus:
        # First, because the other answer names the map before for a while after a change.
        running = RUNNING_LAYER.fullmatch((await self._console.execute("ShowCurrentMap")).strip())
        try:
            state = json.loads(await self._console.execute("ShowServerInfo"))
        except ValueError:
            state = None
        if running is None or not isinstance(state, dict):
            raise ProtocolError(M("The server's status answer could not be read."))
        item = layer_ref(running[1]) if MAP_NAME.fullmatch(running[1]) else None
        password = state.get("Password_b")
        return ServerStatus(
            name=shown(state.get("ServerName_s") or "", self.name),
            players=_count(state.get("PlayerCount_I")),
            max_players=_count(state.get("MaxPlayers")),
            map=item,
            game_type=item.game_type if item else None,
            password_protected=password if isinstance(password, bool) else None,
        )

    async def list_maps(self) -> Sequence[MapRef]:
        first, *lines = answer_lines(await self._console.execute("ListLayers"))
        if not first.startswith("List of available layers"):
            raise ProtocolError(M("The server's list of maps could not be read."))
        names = (line.strip() for line in lines)
        return [layer_ref(name) for name in dict.fromkeys(names) if MAP_NAME.fullmatch(name)]

    async def _next_map(self) -> MapRef | None:
        found = NEXT_LAYER.fullmatch((await self._console.execute("ShowNextMap")).strip())
        return layer_ref(found[1]) if found and MAP_NAME.fullmatch(found[1]) else None

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        if maps:
            await self._order(self.next_command, maps[first])
        else:
            await self._console.execute("AdminClearNextLayer")

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        return RotationFile(
            "LayerRotation.cfg",
            "".join(f"{item.key}\n" for item in maps),
            M(
                "Put this file into SquadGame/ServerConfig on the server. It counts with "
                "MapRotationMode=LayerList in Server.cfg."
            ),
        )


def _count(value: object) -> int:
    """A number from the server's JSON, which has some of them as texts."""
    text = str(value)
    return int(text) if re.fullmatch(r"\d{1,5}", text) else 0


# --- Squad 44 -------------------------------------------------------------------------------

# Every name was given to a real server, which refuses those it does not have. The makers' own
# MapRotation.cfg has another 160 that this version does not know any more.
SQUAD44_MAPS: Mapping[str, str] = {
    "Arnhem": "Conquest 01, Frontline 01, Offensive Random 01, RAAS UK, Seeding 01",
    "Best": "Frontline 01, Offensive Random 01, Seeding 01, Z",
    "Carentan": (
        "Frontline 01, Invasion 01, Offensive Random 01, RAAS US, Seeding 01, Skirmish, "
        "Supremacy 1944, Z"
    ),
    "Colmar": ("Frontline 01, Frontline 02, Offensive Random 01, Offensive Random 02, Seeding 01"),
    "Dinant": "Frontline 01, Offensive Random 01, Seeding 01, Skirmish",
    "Doorwerth": (
        "Armoured 1944, Armoured 1944 Light, Frontline 01, Offensive Random 01, RAAS UK, "
        "Seeding 01, Skirmish, Supremacy 1944"
    ),
    "Driel": (
        "Armoured 1940, Armoured 1944, Armoured 1944 Light, Frontline 01, "
        "Offensive Random 01, RAAS UK 01, Seeding 01, Supremacy 1944"
    ),
    "Edson Ridge": "Frontline 01, Seeding",
    "Foy": (
        "Armoured 1944, Frontline 01, Offensive Random 01, RAAS, Seeding 01, Supremacy 1944, Z"
    ),
    "Grave": "Conquest 01, Frontline 01, Offensive Random 01, RAAS US, Seeding 01, Skirmish",
    "Guadalcanal": "Offensive Random 01, Offensive Random 02, Seeding, Z",
    "Haguenau": (
        "Conquest 01, Frontline 01, Offensive Random 01, RAAS, Seeding 01, Supremacy 1944, Z"
    ),
    "Heelsum": ("Frontline 01, Offensive Random 01, RAAS UK, Seeding 01, Skirmish, Supremacy 1944"),
    "Henderson Field": "Frontline 01, Seeding",
    "Iwo Jima": (
        "Frontline 01, Frontline 02, Frontline 03, Offensive Random 01, Offensive Random 02, "
        "Seeding 01, Z"
    ),
    "Maginot": (
        "Frontline 01, Offensive Random 01, Seeding 01, Skirmish, Supremacy 1940, Supremacy 1944"
    ),
    "Maleme": "Event Day, Event Night, Frontline 01, Offensive Random 01, Seeding 01",
    "Oosterbeek": (
        "Armoured 1944, Armoured 1944 Light, Conquest 01, Frontline 01, Offensive Random 01, "
        "RAAS UK, Seeding 01, Supremacy 1944"
    ),
    "Rethymno": "Armoured, Frontline 01, Offensive Random 01, RAAS, Seeding 01",
    "St Mere Eglise": (
        "Armoured 1944, Armoured 1944 Light, Conquest 01, Frontline 01, Invasion 01, "
        "Invasion 02, Offensive Random 01, Supremacy 1944, Z"
    ),
    "Stonne": (
        "Armoured 1940, Armoured 1944, Armoured 1944 Light, Frontline 01, "
        "Offensive Random 01, Skirmish, Supremacy 1940, Z"
    ),
    "Utah Beach": (
        "Armoured 1944, Armoured 1944 Light, Frontline 01, Invasion 01, Invasion 02, "
        "Offensive Random 01, Supremacy 1944, Z"
    ),
    "Veghel": (
        "Armoured 1944, Armoured 1944 Light, Frontline 01, Offensive Random 01, Skirmish, "
        "Supremacy 1944"
    ),
    "Velmolen": (
        "Armoured 1940, Armoured 1944, Armoured 1944 Light, Frontline 01, "
        "Offensive Random 01, Supremacy 1944"
    ),
}
SQUAD44_NOW = re.compile(r"Current map is (.*), Next map is ?(.*)")
SQUAD44_TYPE = re.compile(
    r"(.+?) (Offensive|RAAS|Frontline|Conquest|Seeding|Invasion|Skirmish|Supremacy|Armoured|Z"
    r"|Event)(?: (.+))?"
)
SQUAD44_TYPES: Mapping[str, str] = {
    "RAAS": "Random Advance and Secure",
    "Z": "Zombies",
}


def squad44_ref(key: str) -> MapRef:
    """A map: a place with a game type and often a number, "Best Offensive Random 01"."""
    found = SQUAD44_TYPE.fullmatch(key)
    if found is None:
        return MapRef(key)
    name = f"{found[1]} ({found[3]})" if found[3] else found[1]
    return MapRef(key, name=name, game_type=SQUAD44_TYPES.get(found[2], found[2]))


def _squad44_maps() -> Iterable[MapRef]:
    for place, kinds in SQUAD44_MAPS.items():
        for kind in kinds.split(", "):
            yield squad44_ref(f"{place} {kind}")


class Squad44Adapter(SquadBase, UnrealAdapter):
    id = "squad44"
    name = "Squad 44"
    connection_schema = Squad44Connection
    capabilities = SquadBase.capabilities | {Capability.DISCOVER}
    folder = "postscriptum"
    query_port = 10037
    change_command = "AdminChangeMap"
    next_command = "AdminSetNextMap"
    player_line = SQUAD44_PLAYER

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        self._remembered: dict[str, MapRef] = {}

    def _new_console(self) -> SourceRcon:
        return _console(self._settings.host, self._settings.rcon_port, self._settings.rcon_password)

    async def _maps(self) -> tuple[MapRef | None, MapRef | None]:
        """The running map and the next one."""
        found = SQUAD44_NOW.fullmatch((await self._console.execute("ShowNextMap")).strip())
        if found is None:
            raise ProtocolError(M("The server did not report which map is running."))
        running, coming = (
            squad44_ref(name) if MAP_NAME.fullmatch(name) else None
            for name in (found[1].strip(), found[2].strip())
        )
        return running, coming

    def _status_of(self, info: ServerInfo) -> ServerStatus:
        item = squad44_ref(info.map) if MAP_NAME.fullmatch(info.map) else None
        return ServerStatus(
            name=shown(info.name, self.name),
            players=info.players,
            max_players=info.max_players,
            map=item,
            game_type=item.game_type if item else None,
            # The query's flag says "open" even with a password.
        )

    async def _full_status(self, info: ServerInfo | None) -> ServerStatus:
        running, _ = await self._maps()
        if info is None:
            players = len(await self._people())
        return ServerStatus(
            name=shown(info.name, self.name) if info else self.name,
            players=info.players if info else players,
            max_players=info.max_players if info else 0,  # the console does not tell
            map=running,
            game_type=running.game_type if running else None,
        )

    async def list_maps(self) -> Sequence[MapRef]:
        running, _ = await self._maps()
        maps = {item.key: item for item in _squad44_maps()} | self._remembered
        if running is not None:
            maps.setdefault(running.key, running)
        return list(maps.values())

    def remember_maps(self, maps: Sequence[MapRef]) -> None:
        self._remembered = {
            item.key: squad44_ref(item.key) for item in maps if MAP_NAME.fullmatch(item.key)
        }

    async def change_map(self, target: MapRef) -> None:
        await super().change_map(target)
        if not await self._people():
            raise CommandRejectedError(
                M(
                    "The server has noted this map as the next one. It cannot change the map "
                    "while nobody is on it."
                )
            )

    async def _next_map(self) -> MapRef | None:
        return (await self._maps())[1]

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        # There is no command to take the next map back, so the last one stays.
        if maps:
            await self._order(self.next_command, maps[first])

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        return RotationFile(
            "MapRotation.cfg",
            "".join(f"{item.key}\n" for item in maps),
            M("Put this file into PostScriptum/ServerConfig on the server."),
        )
