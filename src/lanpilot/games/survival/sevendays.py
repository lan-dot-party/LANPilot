"""7 Days to Die, over its telnet console. Facts and how they were measured:
docs/games/survival.md.

The status comes from the game port without a password, the rest from the console.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from ipaddress import IPv4Network

from pydantic import Field, SecretStr

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    Capability,
    CommandList,
    CommandRejectedError,
    ConsoleCommand,
    DiscoveredServer,
    MapRef,
    Player,
    ProtocolError,
    ServerStatus,
    answer_lines,
)
from lanpilot.core.transports.sevendays import SevenDaysTelnet, read_info
from lanpilot.games.common import clean_reason, shown
from lanpilot.games.survival.common import WORLD, ConsoleAdapter, WorldConnection
from lanpilot.i18n import M

GAME_PORT = 26900
TELNET_PORT = 8081
GAME = "7DTD"
LAN_PORT = 11000  # the same for every server; only one on a host can have it
TICKS_PER_HOUR = 1000
MAX_PLAYERS = 1000
BAN_YEARS = 100
NOT_STARTED = "can only be executed when a game is started"

# "0. id=171, <name>, pos=(…), rot=(…), remote=True, health=…, …, ping=12". The name is free text:
# the line is read from its end, where nothing comes from a player.
PLAYER_LINE = re.compile(
    r"\d+\. id=(?P<id>\d{1,10}), (?P<name>.*), pos=\([^()]*\), rot=\([^()]*\), remote=\w+, "
    r"health=-?\d+, deaths=\d+, zombies=\d+, players=\d+, score=-?\d+, level=\d+, "
    r"pltfmid=[^,]*, crossid=[^,]*, ip=[^,]*, ping=(?P<ping>-?\d+)"
)
TOTAL_LINE = re.compile(r"Total of (\d{1,5}) in the game")
# " ban => Manage ban entries", with all names of the command in front of the arrow.
HELP_LINE = re.compile(r" (?P<names>[A-Za-z0-9_-]{1,64}(?: [A-Za-z0-9_-]{1,64})*) => ?(?P<text>.*)")


class SevenDaysConnection(WorldConnection):
    port: int = Field(
        default=GAME_PORT,
        title=M("Port"),
        description=M("The value of ServerPort in serverconfig.xml."),
        ge=1,
        le=65535,
    )
    telnet_port: int = Field(
        default=TELNET_PORT,
        title=M("Telnet port"),
        description=M("The value of TelnetPort. The console needs TelnetEnabled set to true."),
        ge=1,
        le=65535,
    )
    telnet_password: SecretStr = Field(
        title=M("Telnet password"),
        description=M(
            "The value of TelnetPassword. Without one the server takes only connections from its "
            "own computer."
        ),
        min_length=1,
    )


def quoted(text: str) -> str:
    """One argument of the console, whatever ``text`` contains."""
    return '"' + text.replace('"', '""') + '"'


def count(value: str | None) -> int:
    return int(value) if value is not None and re.fullmatch(r"\d{1,5}", value) else 0


def parse_players(answer: str) -> list[Player]:
    """The players in an answer to ``listplayers``."""
    lines = [line for line in answer_lines(answer) if line.strip()]
    total = TOTAL_LINE.fullmatch(lines[-1]) if lines else None
    if total is None or int(total[1]) != len(lines) - 1 or len(lines) > MAX_PLAYERS:
        raise ProtocolError(M("The server's list of players could not be read."))
    players = []
    for line in lines[:-1]:
        found = PLAYER_LINE.fullmatch(line)
        if found is None:
            raise ProtocolError(M("The server's list of players could not be read."))
        ping = max(0, int(found["ping"]))
        players.append(Player(id=found["id"], name=shown(found["name"], "?"), ping=ping))
    if len({player.id for player in players}) != len(players):
        raise ProtocolError(M("The server's list of players could not be read."))
    return players


class SevenDaysAdapter(ConsoleAdapter):
    id = "sevendays"
    name = "7 Days to Die"
    connection_schema = SevenDaysConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.BAN,
            Capability.CHAT,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.RESTART_HARD,
            Capability.DISCOVER,
        }
    )
    chat_max_length = 200
    stop_command = "shutdown"
    ends_server = re.compile(r'"?(?:shutdown|exit)\b', re.IGNORECASE)

    def _new_console(self) -> SevenDaysTelnet:
        assert isinstance(self.connection, SevenDaysConnection)  # noqa: S101 - see base class
        return SevenDaysTelnet(
            self.connection.host,
            self.connection.telnet_port,
            self.connection.telnet_password.get_secret_value(),
        )

    async def _run(self, command: str) -> str:
        answer = await self._console.execute(command)
        if answer.startswith("*** ERROR:"):
            if NOT_STARTED in answer:
                raise CommandRejectedError(M("The server is still loading its world."))
            raise ProtocolError(M("The server does not know a command LANPilot needs."))
        return answer

    async def _status_by_query(self) -> ServerStatus:
        assert isinstance(self.connection, SevenDaysConnection)  # noqa: S101 - see base class
        info = await read_info(self.connection.host, self.connection.port)
        if info.get("GameType") != GAME:
            raise ProtocolError(M("The server's status could not be read."))
        details = {M("Version"): shown(info.get("ServerVersion", ""))}
        clock = info.get("CurrentServerTime", "")
        if re.fullmatch(r"\d{1,12}", clock):
            day, hour = divmod(int(clock) // TICKS_PER_HOUR, 24)
            details[M("Day in the game")] = f"{day + 1}, {hour:02}:00"
        locked = info.get("IsPasswordProtected")
        return ServerStatus(
            name=shown(info.get("GameHost", ""), self.name),
            players=count(info.get("CurrentPlayers")),
            max_players=count(info.get("MaxPlayers")),
            map=MapRef(WORLD.key, name=shown(info.get("LevelName", ""), WORLD.label)),
            password_protected=locked == "True" if locked in ("True", "False") else None,
            details={label: value for label, value in details.items() if value},
        )

    async def _status_by_console(self) -> ServerStatus:
        players = await self.list_players()
        limit = re.fullmatch(
            r"GamePref\.ServerMaxPlayerCount = (\d{1,5})",
            (await self._run("getgamepref ServerMaxPlayerCount")).strip(),
        )
        return ServerStatus(
            name=self.name,
            players=len(players),
            max_players=int(limit[1]) if limit else 0,
            map=WORLD,
        )

    async def list_players(self) -> Sequence[Player]:
        return parse_players(await self._run("listplayers"))

    def _checked(self, player: Player) -> str:
        # The number of the player in the world. The console looks for such a number first, and
        # only then for a player with that name.
        if not re.fullmatch(r"\d{1,10}", player.id):
            raise CommandRejectedError(M("This player name cannot be sent to the server."))
        return player.id

    async def kick(self, player: Player, reason: str = "") -> None:
        answer = await self._run(f"kick {self._checked(player)} {quoted(clean_reason(reason))}")
        if not answer.startswith("Kicking Player "):
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))

    async def ban(self, player: Player, reason: str = "") -> None:
        answer = await self._run(
            f"ban add {self._checked(player)} {BAN_YEARS} years {quoted(clean_reason(reason))}"
        )
        if " banned until " not in answer:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))

    async def say(self, message: str) -> None:
        answer = await self._run(f"say {quoted(message)}")
        if answer.strip():
            raise CommandRejectedError(M("The server did not take the message."))

    async def list_commands(self) -> CommandList:
        commands: dict[str, ConsoleCommand] = {}  # some commands share a name
        for line in answer_lines(await self._run("help")):
            found = HELP_LINE.fullmatch(line)
            if found is None:
                continue
            for name in found["names"].split():
                if not self.ends_server.match(name):
                    command = ConsoleCommand(name, description=found["text"])
                    commands.setdefault(name, command)
        return CommandList(list(commands.values()))

    async def _stop(self) -> None:
        await self._run("saveworld")
        await super()._stop()

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        replies = await discovery.broadcast(networks, [(b"", LAN_PORT)], wait)
        found = {
            (reply.host, int.from_bytes(reply.data, "little"))
            for reply in replies
            if reply.port == LAN_PORT and len(reply.data) == 4
        }

        async def look(host: str, port: int) -> DiscoveredServer | None:
            info = await read_info(host, port)
            if info.get("GameType") != GAME:
                return None
            # The telnet port stays at its default: the server does not tell it.
            name = discovery.clean_text(info.get("GameHost", ""))
            return DiscoveredServer(cls.id, host, port, name=name)

        return await discovery.gather_found(
            look(host, port) for host, port in sorted(found) if 0 < port < 65536
        )
