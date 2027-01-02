"""The Front. Facts and how they were measured: docs/games/survival.md. What to know:

* The remote control is a service port without a password. The server opens it for its own machine
  only, unless it is started with ``-OperationAddr``.
* It tells how many play, but not who: there is no list of players, and so no kick button.
* The Steam query has a number for a name and says 200 places. The real name is in its rules, the
  places come from the service port.
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from ipaddress import IPv4Network

from pydantic import Field

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    AdapterError,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
    DiscoveredServer,
    ProtocolError,
    ServerStatus,
    ServerUnreachableError,
)
from lanpilot.core.transports import a2s
from lanpilot.core.transports.thefront import FrontConsole
from lanpilot.games.common import QUERY_TIMEOUT_SECONDS, find_by_a2s, shown
from lanpilot.games.survival.common import (
    QUERY_PAUSE_SECONDS,
    WORLD,
    WorldAdapter,
    WorldConnection,
)
from lanpilot.i18n import M

QUERY_PORT = 27015
SERVICE_PORT = 5003
FOLDER = "ProjectWar"
NAME_RULE, PASSWORD_RULE, MODE_RULE = "ServerName_s", "FServerInfoData_HasPWD_b", "GameMode_s"
COUNTS = re.compile(r"([a-z ]{2,30})=(\d{1,6})(?:, |$)")
STOP_COMMAND = "shutdown"
# The first word of a command, or the one behind "exec", that ends the server or its world.
ENDS_SERVER = re.compile(r"shutdown.*|exec (?:quit|exit|servertravel).*")


class FrontConnection(WorldConnection):
    port: int = Field(
        default=QUERY_PORT,
        title=M("Query port"),
        description=M("The value of -QueryPort on the server's command line."),
        ge=1,
        le=65535,
    )
    service_port: int = Field(
        default=SERVICE_PORT,
        title=M("Service port"),
        description=M(
            "The port of -OperationAddr=0.0.0.0:<port> on the server's command line. With "
            "-ShutDownServicePort alone only programs on the server's machine reach it."
        ),
        ge=1,
        le=65535,
    )


def parse_counts(answer: str) -> dict[str, int]:
    """``max player=8, queue threshold=8, … game players=0, gm num=0``"""
    counts = {name: int(value) for name, value in COUNTS.findall(answer)}
    if "max player" not in counts or "game players" not in counts:
        raise ProtocolError(M("The server's status answer could not be read."))
    return counts


class FrontAdapter(WorldAdapter):
    id = "thefront"
    name = "The Front"
    connection_schema = FrontConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.RESTART_HARD,
            Capability.DISCOVER,
        }
    )

    def __init__(self, connection: ConnectionSettings) -> None:
        assert isinstance(connection, FrontConnection)  # noqa: S101 - see base class
        super().__init__(connection)
        self._settings = connection
        self._console = FrontConsole(connection.host, connection.service_port)
        self._rules_from = self._counts_from = 0.0  # when they may be asked again

    async def _counts(self) -> dict[str, int]:
        return parse_counts(await self._console.execute("queue"))

    async def _check_console(self) -> None:
        await self._counts()

    async def query(self) -> ServerStatus:
        """Name and rules from the Steam query, the numbers from the service port; one is enough."""
        rules: dict[str, str] = {}
        counts: dict[str, int] = {}
        problem: AdapterError | None = None
        host, port = self._settings.host, self._settings.port
        if time.monotonic() >= self._rules_from:
            try:
                rules = await a2s.query_rules(host, port, QUERY_TIMEOUT_SECONDS)
            except (ServerUnreachableError, ProtocolError) as exc:
                self._rules_from, problem = time.monotonic() + QUERY_PAUSE_SECONDS, exc
        if time.monotonic() >= self._counts_from:
            try:
                counts = await self._counts()
            except (ServerUnreachableError, ProtocolError) as exc:
                self._counts_from, problem = time.monotonic() + QUERY_PAUSE_SECONDS, exc
        if not rules and not counts:
            self._rules_from = self._counts_from = 0.0
            raise problem or ServerUnreachableError(M("Nothing answers on the server's port."))
        if counts:
            players, most = counts["game players"], counts["max player"]
        else:
            # The Steam query says 200 places on every server.
            info = await a2s.query_info(host, port, QUERY_TIMEOUT_SECONDS)
            players, most = info.players, 0
        details: dict[str, str] = {}
        if waiting := counts.get("queue size"):
            details[M("Waiting")] = str(waiting)
        protected = rules.get(PASSWORD_RULE)
        return ServerStatus(
            name=shown(rules.get(NAME_RULE, ""), self.name),
            players=players,
            max_players=most,
            map=WORLD,
            game_type=shown(rules.get(MODE_RULE, "")) or None,
            password_protected=protected == "true" if protected else None,
            details=details,
        )

    async def _stop(self) -> None:
        await self._console.finish(STOP_COMMAND)  # saves the world first

    async def console(self, command: str) -> str:
        # The server leaves out some signs, | and " among them: "ex|it" is "exit" to it.
        words = re.sub(r"[^a-z0-9 ]", "", command.lower()).split()
        if ENDS_SERVER.fullmatch(" ".join(words)):
            raise CommandRejectedError(
                M(
                    "LANPilot does not end this server from the console. Use Restart, "
                    "which is offered only for servers that are started again automatically."
                )
            )
        answer = await self._console.execute(command)
        if not answer:
            raise CommandRejectedError(M("The server did not answer this command."))
        return answer

    async def list_commands(self) -> CommandList:
        return COMMANDS

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        found = await find_by_a2s(cls.id, FOLDER, networks, wait, (QUERY_PORT,))

        async def named(server: DiscoveredServer) -> DiscoveredServer:
            rules = await a2s.query_rules(
                server.host, server.port or QUERY_PORT, QUERY_TIMEOUT_SECONDS
            )
            name = discovery.clean_text(rules.get(NAME_RULE, ""))
            return DiscoveredServer(cls.id, server.host, server.port, name=name)

        return await discovery.gather_found(named(server) for server in found)


COMMANDS = CommandList(
    (
        ConsoleCommand(
            "queue",
            M("setmaxplayer <number>, setmaxqueue <number> or setthreshold <number>"),
            M("Places, players and how many wait; or change how many may play and wait"),
        ),
        ConsoleCommand(
            "stat",
            "player | charater | npc | supply | construction | vehicle | resource",
            M("How many of them are in the world"),
        ),
        ConsoleCommand("save", description=M("Save the world")),
        ConsoleCommand(
            "acct",
            M("state <account> or kick <account>"),
            M("Whether somebody plays, or remove a player"),
        ),
        ConsoleCommand("exec", M("<command>"), M("Run a command of the engine")),
    ),
    complete=False,
)
