"""San Andreas Multiplayer (SA-MP 0.3.7) and its successor open.mp.

Protocol facts and how they were measured: docs/games/sanandreas.md. What to know:

* There is one world. What other games do with maps, these servers do with **game modes**: scripts
  in the folder ``gamemodes``. LANPilot lists those of the server's configuration.
* The status has the title a game mode gives itself, not its file. LANPilot knows the titles of the
  modes that come with the servers and learns others when it loads them. A server with a single
  mode needs neither.
* ``changemode`` prints nothing. SA-MP falls silent at once if the mode exists and goes on answering
  if it does not; open.mp goes on answering in both cases, so there LANPilot cannot tell.
* ``varlist`` and settings typed alone are written into the server's log with their values, the RCON
  password among them. LANPilot only asks for the game modes.
* Bots (NPCs) are in the list of RCON, but not in that of the query.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Sequence
from ipaddress import IPv4Network

from pydantic import Field, SecretStr

from lanpilot.core import catalog, discovery
from lanpilot.core.adapters import (
    AuthenticationError,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
    DiscoveredServer,
    GameAdapter,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    ServerStatus,
    UnsupportedError,
)
from lanpilot.core.transports.samp import HEADER, INFO, SampServer, parse_info
from lanpilot.games.common import shown
from lanpilot.i18n import M

# The servers use 7777 and the next ports if there are several.
LAN_PORTS = tuple(range(7777, 7785))
MODE_SETTINGS = tuple(f"gamemode{number}" for number in range(16))
OMP_MODES = "pawn.main_scripts"
OMP = "omp"
SETTING = re.compile(r'(gamemode\d+|pawn\.main_scripts) = "([^"]*)"')
# A mode as it may stand in a command.
MODE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]{0,63}")
LISTED_PLAYER = re.compile(r"(\d{1,4})\t(.*)\t(\d{1,10})\t([0-9.:]+)")
NO_PING = 0xFFFFFFFF  # open.mp's own bots
REMOVED = {"kick": "has been kicked.", "ban": "has been banned."}
STOPS = re.compile(r"exit\b", re.IGNORECASE)
LOCKS_OUT = re.compile(
    r"(?:rcon|rcon_password|rcon\.enable|rcon\.password|query|enable_query)\s+\S", re.IGNORECASE
)
# SA-MP falls silent 0.4 seconds after the order to load a mode that exists.
OBEY_SECONDS = 2.0
OBEY_ANSWER_SECONDS = 0.3
OBEY_PAUSE_SECONDS = 0.1
# Loading takes 12 seconds on both servers, whatever the mode.
LOADED_SECONDS = 15.0

_PLAYER = M("<player number>")
_MODE = M("<game mode>")
_SCRIPT = M("<script>")
COMMANDS = (
    ConsoleCommand("players", "", M("Players on the server with their numbers")),
    ConsoleCommand("say", M("<text>"), M("Write a message to everybody")),
    ConsoleCommand("kick", _PLAYER, M("Remove a player")),
    ConsoleCommand("ban", _PLAYER, M("Ban a player's address")),
    ConsoleCommand("banip", M("<IP address>"), M("Ban an address")),
    ConsoleCommand("unbanip", M("<IP address>"), M("Lift the ban of an address")),
    ConsoleCommand("reloadbans", "", M("Read the file of bans again")),
    ConsoleCommand("changemode", _MODE, M("Load a game mode")),
    ConsoleCommand("gmx", "", M("Load the next game mode of the configuration")),
    ConsoleCommand("loadfs", _SCRIPT, M("Load a filterscript")),
    ConsoleCommand("unloadfs", _SCRIPT, M("Unload a filterscript")),
    ConsoleCommand("reloadfs", _SCRIPT, M("Load a filterscript again")),
    ConsoleCommand("exec", M("<file>"), M("Run the commands of a .cfg file")),
    ConsoleCommand("reloadlog", "", M("Begin the log file again")),
    ConsoleCommand("cmdlist", "", M("All commands")),
    ConsoleCommand("varlist", "", M("All settings; the server writes them into its log, too")),
    ConsoleCommand("echo", M("<text>"), M("Print a text")),
    ConsoleCommand("gravity", "", M("Gravity, normally 0.008"), variable=True),
    ConsoleCommand("weather", "", M("Number of the weather"), variable=True),
    ConsoleCommand("hostname", "", M("Name of the server (SA-MP)"), variable=True),
    ConsoleCommand("password", "", M("Password players need to join"), variable=True),
    ConsoleCommand("maxnpc", "", M("Most bots at the same time (SA-MP)"), variable=True),
    *(
        ConsoleCommand(name, "", M("Entry of the list of game modes (SA-MP)"), variable=True)
        for name in MODE_SETTINGS
    ),
    ConsoleCommand(OMP_MODES, "", M("The list of game modes (open.mp)"), variable=True),
)


class SampConnection(ConnectionSettings):
    port: int = Field(
        default=7777,
        title=M("Port"),
        description=M("The game port; status and RCON use it too."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"),
        description=M(
            "The value of rcon_password in server.cfg, or of rcon.password in config.json. open.mp "
            "also needs rcon 1 or rcon.enable. It crosses the network in plain text."
        ),
    )


def parse_modes(lines: Sequence[str]) -> list[str]:
    """The game modes in the answers to the settings that hold them. Each entry is a file name and
    how often the mode is played before the next one; SA-MP leaves that out of the first."""
    words: list[str] = []
    for line in lines:
        if setting := SETTING.match(line):
            words += setting[2].split()
    names = [word for word in words if MODE_NAME.fullmatch(word) and not word.isdecimal()]
    return list(dict.fromkeys(names))


class SampAdapter(GameAdapter):
    id = "samp"
    name = "San Andreas Multiplayer, open.mp"
    family = "sanandreas"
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
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.DISCOVER,
        }
    )
    connection_schema = SampConnection
    chat_max_length = 120

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, SampConnection)  # noqa: S101 - see base class
        self._password = connection.rcon_password.get_secret_value()
        self._server = SampServer(connection.host, connection.port, self._password)
        self._modes: list[str] = []
        known = catalog.load()
        self._titles = {
            title: key for key in known.keys(self.id) if (title := known.name(self.id, key))
        }
        # The mode LANPilot has loaded, the title before it, and when.
        self._loading: tuple[str, str, float] | None = None

    # --- status ----------------------------------------------------------------------------

    async def query(self) -> ServerStatus:
        info = await self._server.info()
        rules = await self._server.rules()
        if not self._modes:
            await self._read_modes(rules)
        key = self._running(info.mode)
        title = shown(info.mode)
        version = shown(rules.get("version", ""))
        return ServerStatus(
            name=shown(info.name, self.name),
            players=info.players,
            max_players=info.places,
            map=MapRef(key, title or None) if key else MapRef(title) if title else None,
            password_protected=info.password,
            details={M("Version"): version} if version else {},
        )

    def _running(self, title: str) -> str | None:
        """The file of the running game mode, as far as LANPilot can know."""
        if self._loading is not None:
            key, before, since = self._loading
            if title != before or time.monotonic() - since > LOADED_SECONDS:
                self._loading = None
                # The same title as before proves nothing: the mode may not exist (open.mp).
                if title != before:
                    self._titles[title] = key
        key_by_title = self._titles.get(title)
        if key_by_title is None and len(self._modes) == 1:
            return self._modes[0]
        return key_by_title

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        packets = [(HEADER + INFO, port) for port in LAN_PORTS]
        found = {}
        for reply in await discovery.broadcast(networks, packets, wait):
            if not reply.data.startswith(HEADER + INFO):
                continue
            try:
                info = parse_info(reply.data[len(HEADER + INFO) :])
            except ProtocolError:
                continue
            found[reply.host, reply.port] = DiscoveredServer(
                cls.id,
                reply.host,
                reply.port,
                name=discovery.clean_text(info.name),
                game_type=discovery.clean_text(info.mode),
            )
        return [found[place] for place in sorted(found)]

    # --- game modes ------------------------------------------------------------------------

    async def _read_modes(self, rules: dict[str, str] | None = None) -> None:
        if rules is None:
            rules = await self._server.rules()
        names = (OMP_MODES,) if self._is_omp(rules) else MODE_SETTINGS
        lines = await self._server.execute(*names)
        if not lines:
            raise AuthenticationError(
                M(
                    "The server does not answer RCON commands. Switch RCON on: rcon 1 in "
                    "server.cfg, or rcon.enable in the config.json of open.mp."
                )
            )
        self._modes = parse_modes(lines)

    @staticmethod
    def _is_omp(rules: dict[str, str]) -> bool:
        return rules.get("version", "").startswith(OMP)

    async def list_maps(self) -> Sequence[MapRef]:
        await self._read_modes()
        return [MapRef(name) for name in self._modes]

    async def change_map(self, target: MapRef) -> None:
        if not MODE_NAME.fullmatch(target.key):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        rules = await self._server.rules()
        before = (await self._server.info()).mode
        # The same mode again has the title it had.
        if self._titles.get(before) == target.key:
            before = ""
        await self._server.execute(f"changemode {target.key}")
        if not self._is_omp(rules):
            if not await self._falls_silent():
                raise CommandRejectedError(
                    M(
                        "The server has no game mode {name} in its folder gamemodes.",
                        name=target.key,
                    )
                )
            before = ""  # the next title is the one of this mode, even if it is the same
        self._loading = (target.key, before, time.monotonic())

    async def _falls_silent(self) -> bool:
        end = time.monotonic() + OBEY_SECONDS
        missed = 0  # a single answer may have got lost
        while time.monotonic() < end:
            if await self._server.answers(OBEY_ANSWER_SECONDS):
                missed = 0
            elif (missed := missed + 1) == 2:
                return True
            await asyncio.sleep(OBEY_PAUSE_SECONDS)
        return False

    async def restart(self, mode: RestartMode) -> None:
        if mode is not RestartMode.HARD:
            raise UnsupportedError(M("This game cannot restart a match without loading it again."))
        if not self._modes:
            await self._read_modes()
        key = self._running((await self._server.info()).mode)
        if key is None:
            raise UnsupportedError(
                M(
                    "LANPilot does not know the file of the running game mode, so it cannot load "
                    "it again. Load a game mode from the list once."
                )
            )
        await self.change_map(MapRef(key))

    # --- players ---------------------------------------------------------------------------

    async def list_players(self) -> Sequence[Player]:
        lines = await self._server.execute("players")
        rows = [row for line in lines if (row := LISTED_PLAYER.fullmatch(line))]
        people = await self._server.clients() if rows else None
        players = []
        for row in rows:
            ping = int(row[3])
            players.append(
                Player(
                    id=row[1],
                    name=shown(row[2]) or row[1],
                    score=(people or {}).get(row[2]),
                    ping=None if ping == NO_PING else ping,
                    bot=people is not None and row[2] not in people,
                )
            )
        return players

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("kick", player)

    async def ban(self, player: Player, reason: str = "") -> None:
        """By address and for good."""
        await self._remove("ban", player)

    async def _remove(self, command: str, player: Player) -> None:
        same = [item for item in await self.list_players() if item.id == player.id]
        if len(same) != 1 or same[0].name != player.name:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))
        lines = await self._server.execute(f"{command} {same[0].id}")
        if not any(line.endswith(REMOVED[command]) for line in lines):
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))

    # --- chat and console --------------------------------------------------------------------

    async def say(self, message: str) -> None:
        await self._server.execute(f"say {message}")

    async def console(self, command: str) -> str:
        if STOPS.match(command.strip()):
            raise CommandRejectedError(
                M("This command would stop the server, and LANPilot cannot start it again.")
            )
        if LOCKS_OUT.match(command.strip()):
            raise CommandRejectedError(
                M("This command would lock LANPilot out. Change it in the server's settings.")
            )
        answer = "\n".join(await self._server.execute(command))
        # "varlist" prints it.
        return answer.replace(self._password, "***") if self._password else answer

    async def list_commands(self) -> CommandList:
        return CommandList(COMMANDS, complete=False)
