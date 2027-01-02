"""Conan Exiles. Facts and how they were measured: docs/games/survival.md. What to know:

* RCON takes one command at a time and gives every answer the id of the packet before.
* **The server allows about one command per second.** After 60 more it refuses commands and logins
  for a while (``RconMaxKarma``), so LANPilot asks no more than it has to.
* The Steam query has no folder and calls every server open, also with a password.
* ``shutdown`` and ``restart`` both end the server, which can take minutes. In that time it accepts
  logins but no longer answers.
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
from lanpilot.games.common import QUERY_TIMEOUT_SECONDS, clean_reason, find_by_a2s, shown
from lanpilot.games.survival.common import WORLD, ConsoleAdapter, WorldConnection
from lanpilot.i18n import M

QUERY_PORT = 27015
RCON_PORT = 25575
GAME = "Conan Exiles"
# All columns are filled up with blanks to the longest entry.
HEADING = re.compile(
    r"Idx \| Char name *\| Player name *\| User ID *\| Platform ID *\| Platform Name *"
)
TOO_MANY = "Too many commands"
# Names may contain bars, the ids may not.
PLAYER_LINE = re.compile(
    r" *(\d{1,4}) \| (.*) \| ([A-Za-z0-9_-]{1,80}) *\| ([A-Za-z0-9_-]{0,80}) *\|[^|]{0,80}"
)
USER_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
COMMAND = re.compile(r"\t(\w{1,60})")
USAGE = re.compile(r"\t\tUsage: \w+ ?(.*)")


class ConanConnection(WorldConnection):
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
        description=M("The value of RconPort in Game.ini."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"),
        description=M("The value of RconPassword in Game.ini, which also needs RconEnabled=1."),
    )


def parse_players(answer: str) -> list[Player]:
    """The players in an answer to ``listplayers``."""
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
        # The character; somebody who still makes one has only the name of the account.
        character, _, account = found[2].partition(" | ")
        name = discovery.clean_text(character.strip() or account.strip()) or found[1]
        players.append(Player(id=found[3], name=name))
    return players


class ConanAdapter(ConsoleAdapter):
    id = "conan"
    name = GAME
    connection_schema = ConanConnection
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
    stop_command = "shutdown"
    ends_server = re.compile(r"(?:shutdown|restart|quit|exit)(?![a-z0-9])", re.IGNORECASE)
    chat_max_length = 200

    def __init__(self, connection: ConnectionSettings) -> None:
        assert isinstance(connection, ConanConnection)  # noqa: S101 - see base class
        self._settings = connection
        super().__init__(connection)

    def _new_console(self) -> SourceRcon:
        return SourceRcon(
            self._settings.host,
            self._settings.rcon_port,
            self._settings.rcon_password.get_secret_value(),
            timeout_seconds=10.0,
            previous_id=True,
        )

    async def _ask(self, command: str) -> str:
        answer = await self._console.execute(command)
        if answer.startswith(TOO_MANY):
            raise CommandRejectedError(
                M("The server takes no more commands for now. Try again in a minute.")
            )
        return answer

    async def _status_by_query(self) -> ServerStatus:
        info = await a2s.query_info(self._settings.host, self._settings.port, QUERY_TIMEOUT_SECONDS)
        return ServerStatus(
            name=shown(info.name, self.name),
            players=info.players,
            max_players=info.max_players,
            map=WORLD,
        )

    async def _status_by_console(self) -> ServerStatus:
        # The console tells neither the name nor how many may play.
        players = await self.list_players()
        return ServerStatus(name=self.name, players=len(players), max_players=0, map=WORLD)

    async def list_players(self) -> Sequence[Player]:
        return parse_players(await self._ask("listplayers"))

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("kickplayer", player, reason)

    async def ban(self, player: Player, reason: str = "") -> None:
        await self._remove("banplayer", player, reason)

    async def _remove(self, command: str, player: Player, reason: str) -> None:
        if not USER_ID.fullmatch(player.id):
            raise CommandRejectedError(M("This player cannot be removed over RCON."))
        why = clean_reason(reason, '"')
        answer = await self._ask(f"{command} userid {player.id} {why}".rstrip())
        if answer.startswith("No player with"):
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))

    async def say(self, message: str) -> None:
        await self._ask(f"broadcast {message}")

    async def list_commands(self) -> CommandList:
        commands: list[ConsoleCommand] = []
        for line in answer_lines(await self._ask("help")):
            if found := USAGE.fullmatch(line):
                if commands:
                    usage = found[1].split(". ", 1)[0]
                    commands[-1] = ConsoleCommand(commands[-1].name, usage)
            elif found := COMMAND.fullmatch(line):
                commands.append(ConsoleCommand(found[1]))
        offered = [item for item in commands if not self.ends_server.fullmatch(item.name)]
        if not offered:
            raise ProtocolError(M("The server's list of commands could not be read."))
        return CommandList(offered)

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        return await find_by_a2s(cls.id, "", networks, wait, (QUERY_PORT,), game=GAME)
