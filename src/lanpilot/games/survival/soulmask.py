"""Soulmask. Facts and how they were measured: docs/games/survival.md. What to know:

* **RCON takes a connection from any address but only answers the ones it knows**: they stand under
  ``[Server.SafeIP]`` in Engine.ini. To the others the server says nothing at all.
* Answers longer than 4 KB come in pages. The server then waits for the number of the next one.
* There is no command to remove a player, only lists of accounts that may not join.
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
    ConnectionSettings,
    ConsoleCommand,
    DiscoveredServer,
    Player,
    ProtocolError,
    ServerStatus,
)
from lanpilot.core.adapters.base import answer_lines
from lanpilot.core.transports import a2s
from lanpilot.core.transports.source_rcon import SourceRcon
from lanpilot.games.common import QUERY_TIMEOUT_SECONDS, find_by_a2s, shown
from lanpilot.games.survival.common import WORLD, ConsoleAdapter, WorldConnection
from lanpilot.i18n import M

QUERY_PORT = 27015
RCON_PORT = 19000
FOLDER = "Soulmask"
PASSWORD_TAG = re.compile(r",PSW_s:([01])(?:,|$)")
# Behind a page of a long answer.
PAGE_FOOTER = re.compile(
    r"\r\n\r\n=+QUERY INTERACTIVE MODE=+\r\n\| +PAGE: +(\d{1,4}) of (\d{1,4}) *\|\r\n[^=]*=+\s*$"
)
MOST_PAGES = 100
LEAVE_PAGES = "q"
HEADING = re.compile(r"\| *Account \| *PlayerName \| *PawnID \| *Position \|")
# Names may contain bars, the other columns not.
PLAYER_LINE = re.compile(r"\| *([A-Za-z0-9_-]{1,64}) \| (.*) \| *[^|]* \| *[^|]* \|")
ACCOUNT = re.compile(r"[A-Za-z0-9_-]{1,64}")
BLOCKED_ACCOUNTS = 1  # the list usp changes; the server uses it unless told otherwise
NOT_OFFERED = re.compile(r"Disconnect|SaveAndExit")
HELP_ENTRY = re.compile(r" *\d{1,3}: (\w{1,60})")


class SoulmaskConnection(WorldConnection):
    port: int = Field(
        default=QUERY_PORT,
        title=M("Query port"),
        description=M("The value of -QueryPort on the server's command line."),
        ge=1,
        le=65535,
    )
    rcon_port: int = Field(
        default=RCON_PORT,
        title=M("RCON port"),
        description=M("The value of -rconport on the server's command line."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"),
        description=M(
            "The value of -rconpsw on the server's command line. The server also needs LANPilot's "
            "address in Engine.ini, as IP=<address> under [Server.SafeIP]."
        ),
    )


def parse_players(answer: str) -> list[Player]:
    """The players in an answer to ``lp``."""
    first, *lines = answer_lines(answer)
    if not HEADING.fullmatch(first.rstrip()):
        raise ProtocolError(M("The server's list of players could not be read."))
    players = []
    for line in lines:
        if not line.strip():
            continue
        found = PLAYER_LINE.fullmatch(line.rstrip())
        if found is None:
            raise ProtocolError(M("The server's list of players could not be read."))
        name = discovery.clean_text(found[2].strip()) or found[1]
        players.append(Player(id=found[1], name=name, can_kick=False))
    return players


class SoulmaskAdapter(ConsoleAdapter):
    id = "soulmask"
    name = "Soulmask"
    connection_schema = SoulmaskConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.PLAYERS,
            Capability.BAN,
            Capability.CHAT,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.RESTART_HARD,
            Capability.DISCOVER,
        }
    )
    stop_command = "SaveAndExit 1"  # after a second
    ends_server = re.compile(r"(?:SaveAndExit|close|exit|shutdown)(?![a-z0-9_])", re.IGNORECASE)
    chat_max_length = 200

    def __init__(self, connection: ConnectionSettings) -> None:
        assert isinstance(connection, SoulmaskConnection)  # noqa: S101 - see base class
        self._settings = connection
        super().__init__(connection)

    def _new_console(self) -> SourceRcon:
        return SourceRcon(
            self._settings.host,
            self._settings.rcon_port,
            self._settings.rcon_password.get_secret_value(),
            single_packet_answers=True,
        )

    async def _ask(self, command: str) -> str:
        """The whole answer: the server keeps back all but the first page of a long one."""
        answer = await self._console.execute(command)
        footer = PAGE_FOOTER.search(answer)
        if footer is None:
            return answer
        pages = [answer[: footer.start()]]
        for number in range(2, min(int(footer[2]), MOST_PAGES) + 1):
            answer = await self._console.execute(str(number))
            footer = PAGE_FOOTER.search(answer)
            if footer is None:
                break
            pages.append(answer[: footer.start()])
        await self._console.execute(LEAVE_PAGES)
        return "\r\n".join(pages)

    async def _status_by_query(self) -> ServerStatus:
        info = await a2s.query_info(self._settings.host, self._settings.port, QUERY_TIMEOUT_SECONDS)
        # The flag of the Steam query says "open" even with a password.
        password = PASSWORD_TAG.search(info.keywords)
        return ServerStatus(
            name=shown(info.name, self.name),
            players=info.players,
            max_players=info.max_players,
            map=WORLD,
            password_protected=password[1] == "1" if password else None,
        )

    async def _status_by_console(self) -> ServerStatus:
        # The console tells neither the name nor how many may play.
        players = await self.list_players()
        return ServerStatus(name=self.name, players=len(players), max_players=0, map=WORLD)

    async def list_players(self) -> Sequence[Player]:
        return parse_players(await self._ask("List_OnlinePlayers"))

    async def ban(self, player: Player, reason: str = "") -> None:
        if not ACCOUNT.fullmatch(player.id):
            raise CommandRejectedError(M("This player cannot be removed over RCON."))
        answer = await self._ask(f"Update_ServerPermissionList {BLOCKED_ACCOUNTS} 1 {player.id}")
        if "done" not in answer:
            raise CommandRejectedError(M("This player cannot be removed over RCON."))

    async def say(self, message: str) -> None:
        await self._ask(f"SayToSystemChannel {message}")

    async def console(self, command: str) -> str:
        if self.ends_server.match(command.strip()):
            return await super().console(command)  # which refuses
        return await self._ask(command.strip())

    async def list_commands(self) -> CommandList:
        commands: list[ConsoleCommand] = []
        for line in answer_lines(await self._ask("ShowHelp")):
            text = line.strip()
            if found := HELP_ENTRY.fullmatch(line.rstrip()):
                commands.append(ConsoleCommand(found[1]))
            elif commands and text.startswith("DESC: "):
                what = text.removeprefix("DESC: ").rstrip(" (,")
                commands[-1] = ConsoleCommand(commands[-1].name, description=what)
        offered = [item for item in commands if not NOT_OFFERED.fullmatch(item.name)]
        if not offered:
            raise ProtocolError(M("The server's list of commands could not be read."))
        return CommandList(offered)

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        return await find_by_a2s(cls.id, FOLDER, networks, wait, (QUERY_PORT,))
