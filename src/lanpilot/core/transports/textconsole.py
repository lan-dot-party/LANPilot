"""What the consoles of Soldat and Teeworlds have in common: lines of text over TCP.
The one of SCP: Secret Laboratory shares how the connection is kept.

Both greet, want the password as the first line, and then send **everything that happens on the
server** to everybody who is logged in, in between the answers. Two things follow from that:

* A connection nobody reads from fills up, and a game server that waits for it stands still or
  hangs up. So a connection that is kept is closed after ``IDLE_SECONDS`` without a command.
* An answer needs an end of its own; the two protocols have different ones.
"""

from __future__ import annotations

import asyncio
import contextlib
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import TypeVar

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

T = TypeVar("T")

IDLE_SECONDS = 30.0
MAX_LINE = 64 * 1024
MAX_ANSWER_BYTES = 256 * 1024


def check_line(text: str, longest: int) -> None:
    """Refuse what is not one line for the server."""
    if not text.strip() or len(text) > longest or any(ch in text for ch in "\r\n\x00"):
        raise CommandRejectedError(M("The command is empty, too long or contains a line break."))


class TextConsole(ABC):
    """One connection to a server, opened when it is needed. Used by one task at a time."""

    encoding = "utf-8"
    #: For a server that itself hangs up earlier than after ``IDLE_SECONDS``.
    idle_seconds: float | None = None

    def __init__(self, host: str, port: int, password: str, *, seconds: float = 8.0) -> None:
        if not password.strip() or any(ch in password for ch in "\r\n\x00"):
            raise AuthenticationError(
                M("The password is empty or contains a line break, which cannot be sent.")
            )
        self._address = (host, port)
        self._password = password
        self._seconds = seconds
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._idle: asyncio.TimerHandle | None = None
        self._refused = False
        self._heard = False

    async def close(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        writer, self._reader, self._writer = self._writer, None, None
        if writer is not None:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    def _hang_up(self) -> None:
        writer, self._reader, self._writer = self._writer, None, None
        if writer is not None:
            writer.close()

    @abstractmethod
    async def _log_in(self) -> None:
        """Send the password and read until the server has taken or refused it."""

    def _refuse(self) -> AuthenticationError:
        """Remember that the password is wrong: servers may ban who keeps trying."""
        self._refused = True
        return AuthenticationError(M("The server refused the password."))

    async def _run(self, action: Callable[[], Awaitable[T]]) -> T:
        """Do ``action`` on a connection that is logged in."""
        if self._refused:
            raise AuthenticationError(
                M("The server refused the password. Edit the server to enter another one.")
            )
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        kept = self._writer is not None
        self._heard = False
        try:
            async with asyncio.timeout(self._seconds):
                if not kept:
                    await self._connect()
                result = await action()
        except (TimeoutError, asyncio.IncompleteReadError, OSError) as exc:
            await self.close()
            if kept and not self._heard and not isinstance(exc, TimeoutError):
                # The server had closed the kept connection, so nobody read the command.
                return await self._run(action)
            raise ServerUnreachableError(
                M("The server stopped answering on its console port.")
            ) from exc
        except BaseException:
            await self.close()  # the stream may hold half an answer
            raise
        self._idle = asyncio.get_running_loop().call_later(
            self.idle_seconds or IDLE_SECONDS, self._hang_up
        )
        return result

    async def _connect(self) -> None:
        try:
            self._reader, self._writer = await asyncio.open_connection(
                *self._address, limit=MAX_LINE
            )
        except OSError as exc:
            raise ServerUnreachableError(M("Nothing answers on the console port.")) from exc
        await self._log_in()

    async def _send(self, *lines: str) -> None:
        assert self._writer is not None  # noqa: S101 - only called while connected
        data = "".join(f"{line}\r\n" for line in lines)
        self._writer.write(data.encode(self.encoding, "replace"))
        await self._writer.drain()

    async def _line(self) -> str:
        assert self._reader is not None  # noqa: S101 - only called while connected
        try:
            line = await self._reader.readuntil(b"\n")
        except asyncio.LimitOverrunError as exc:
            raise ProtocolError(M("The server's answer is too long.")) from exc
        # Teeworlds ends its lines with a zero byte or two, which begin the next line here.
        return line.decode(self.encoding, "replace").rstrip("\r\n").lstrip("\x00")

    async def _bytes(self, number: int) -> bytes:
        assert self._reader is not None  # noqa: S101 - only called while connected
        return await self._reader.readexactly(number)

    async def _lines_until(self, last: Callable[[str], bool]) -> list[str]:
        """The lines up to the one ``last`` accepts, without it."""
        lines: list[str] = []
        size = 0
        while not last(line := await self._line()):
            self._heard = True
            size += len(line) + 1
            if size > MAX_ANSWER_BYTES:
                raise ProtocolError(M("The server's answer is too long."))
            lines.append(line)
        return lines
