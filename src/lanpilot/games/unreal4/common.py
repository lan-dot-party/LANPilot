"""What shooters on Unreal Engine 4 have in common (docs/games/unreal4.md).

The Steam query tells the status without a password, but not everything: which scenario, or which
map by the name commands take, only the remote console knows. LANPilot asks both. One of them that
does not answer is left alone for a minute, so that the status stays quick.
"""

from __future__ import annotations

import re
import time
from abc import abstractmethod
from collections.abc import Sequence
from ipaddress import IPv4Network
from typing import ClassVar

from pydantic import Field, SecretStr

from lanpilot.core.adapters import (
    AdapterError,
    CommandRejectedError,
    ConnectionSettings,
    DiscoveredServer,
    GameAdapter,
    ServerStatus,
    ServerUnreachableError,
)
from lanpilot.core.transports import a2s
from lanpilot.core.transports.a2s import ServerInfo
from lanpilot.core.transports.source_rcon import SourceRcon
from lanpilot.games.common import QUERY_TIMEOUT_SECONDS, find_by_a2s
from lanpilot.i18n import M

PAUSE_SECONDS = 60.0
# While a map loads, the servers answer late: up to 12 seconds were measured on a slow machine.
RCON_TIMEOUT_SECONDS = 14.0
# The engine takes everything that begins with these words for them, "quit_x" too (measured).
ENDS_SERVER = re.compile(r"(?:quit|exit)(?![A-Za-z0-9])", re.IGNORECASE)


class UnrealConnection(ConnectionSettings):
    """Subclasses set the defaults and the texts of ``port`` and ``rcon_port``."""

    port: int
    rcon_port: int
    rcon_password: SecretStr = Field(title=M("RCON password"))


class ConsoleGame(GameAdapter):
    """The remote console alone. Not registered itself."""

    family = "unreal4"
    #: A command that does nothing and is always answered (SourceRcon's ``marker_command``).
    marker_command: ClassVar[str] = ""
    #: What the server would read as a command that ends it, at the beginning of a line.
    ends_server: ClassVar[re.Pattern[str]] = ENDS_SERVER

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        self._console = self._new_console()

    @abstractmethod
    def _new_console(self) -> SourceRcon: ...

    async def close(self) -> None:
        await self._console.close()

    async def console(self, command: str) -> str:
        if self.ends_server.match(command.strip()):
            raise CommandRejectedError(M("LANPilot does not end this server from the console."))
        return await self._console.execute(command.strip())


class UnrealAdapter(ConsoleGame):
    """The Steam query and the remote console. Not registered itself."""

    #: The game's folder in the Steam query, and the port the query usually has.
    folder: ClassVar[str]
    query_port: ClassVar[int]

    def __init__(self, connection: ConnectionSettings) -> None:
        assert isinstance(connection, UnrealConnection)  # noqa: S101 - see connection_schema
        self._settings = connection
        super().__init__(connection)
        # When they may be asked for the status again.
        self._console_from = 0.0
        self._query_from = 0.0

    def _new_console(self) -> SourceRcon:
        return SourceRcon(
            self._settings.host,
            self._settings.rcon_port,
            self._settings.rcon_password.get_secret_value(),
            timeout_seconds=RCON_TIMEOUT_SECONDS,
            marker_command=self.marker_command,
        )

    async def query(self) -> ServerStatus:
        info: ServerInfo | None = None
        unreachable: ServerUnreachableError | None = None
        if time.monotonic() >= self._query_from:
            try:
                info = await a2s.query_info(
                    self._settings.host, self._settings.port, QUERY_TIMEOUT_SECONDS
                )
            except ServerUnreachableError as exc:
                unreachable = exc
        if info is not None and time.monotonic() < self._console_from:
            return self._status_of(info)
        try:
            status = await self._full_status(info)
        except AdapterError as exc:
            if info is not None:
                if not isinstance(exc, CommandRejectedError):  # that is a server busy with a map
                    self._console_from = time.monotonic() + PAUSE_SECONDS
                return self._status_of(info)
            self._query_from = 0.0
            if unreachable is not None and isinstance(exc, ServerUnreachableError):
                raise unreachable from exc
            raise
        self._console_from = 0.0
        if unreachable is not None:
            self._query_from = time.monotonic() + PAUSE_SECONDS
        return status

    @abstractmethod
    def _status_of(self, info: ServerInfo) -> ServerStatus:
        """What the Steam query alone tells."""

    @abstractmethod
    async def _full_status(self, info: ServerInfo | None) -> ServerStatus:
        """The status with what the console knows; ``info`` is None without a Steam query."""

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        return await find_by_a2s(cls.id, cls.folder, networks, wait, (cls.query_port,))
