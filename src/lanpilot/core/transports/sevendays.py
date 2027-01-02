"""7 Days to Die: the telnet console and the information port of the server.

Measured request by request in docs/protocols/sevendays.md.

**Console.** Lines of UTF-8 text, in clear text, without telnet's own control codes:

* The server asks "Please enter password:" and answers "Logon successful." and a greeting, or
  "Password incorrect, please enter password:". After ten wrong ones it blocks the address.
* A command's answer has no end mark, so LANPilot sends a command behind it that no server knows,
  under a new random name every time: the line that says so is the end.
* The server reads at most 64 characters when something arrives, and the rest only when something
  more does. Empty lines are ignored, so LANPilot sends them until the answer is there.
* Every connection also gets the server's log, in between the answers and with the text of every
  command. ``loglevel ALL false`` switches that off for the connection.

**Information.** Who connects to the game port over TCP gets ``NNNNN\\r\\n`` and that many bytes of
``Name:value;`` lines, without a password, and the connection is closed. A query in the LAN, an
empty datagram to UDP port 11000, is answered with the game port.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import time

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

QUIET = "loglevel ALL false"
UNKNOWN = "*** ERROR: unknown command '{}'"
ACCEPTED = "Logon successful."
REFUSED = ("Password incorrect", "Too many failed login attempts")
MAX_LINE = 64 * 1024
MAX_ANSWER_BYTES = 1024 * 1024
MAX_LOGIN_LINES = 20
MAX_COMMAND_LENGTH = 1000
IDLE_RECONNECT_SECONDS = 60.0
NUDGE_SECONDS = 0.1
MAX_INFO_BYTES = 64 * 1024  # the server itself has room for 32 KiB


async def read_info(host: str, port: int, seconds: float = 3.0) -> dict[str, str]:
    """What the server tells everybody about itself, by name."""
    data = bytearray()
    try:
        async with asyncio.timeout(seconds):
            reader, writer = await asyncio.open_connection(host, port)
            try:
                while len(data) <= MAX_INFO_BYTES and (chunk := await reader.read(4096)):
                    data += chunk
            finally:
                writer.close()
    except OSError as exc:  # TimeoutError is one
        raise ServerUnreachableError(
            M("The server does not tell its status on the game port.")
        ) from exc
    length, separator, text = bytes(data).partition(b"\r\n")
    if not separator or not length.isdigit() or len(length) != 5 or len(text) < int(length):
        raise ProtocolError(M("The server's status could not be read."))
    values: dict[str, str] = {}
    for line in text[: int(length)].decode("utf-8", errors="replace").split("\r\n"):
        name, colon, value = line.partition(":")
        if colon:
            values.setdefault(name, value.removesuffix(";"))
    return values


class SevenDaysTelnet:
    """Sends console commands to one server, over a connection that is kept open."""

    def __init__(self, host: str, port: int, password: str, *, seconds: float = 10.0) -> None:
        if not password.strip() or any(ch in password for ch in "\r\n\x00"):
            raise AuthenticationError(
                M("The telnet password is empty or contains a line break, which cannot be sent.")
            )
        self._address = (host, port)
        self._password = password
        self._seconds = seconds
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._last_used = 0.0
        self._refused = False
        self._answered = False

    async def close(self) -> None:
        writer, self._reader, self._writer = self._writer, None, None
        if writer is not None:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    async def execute(self, command: str) -> str:
        """Run a command and return what it printed. Callers check the parts they build it from."""
        if (
            not command.strip()
            or len(command) > MAX_COMMAND_LENGTH
            or any(ch in command for ch in "\r\n\x00")
        ):
            raise CommandRejectedError(
                M("The command is empty, too long or contains a line break.")
            )
        if self._refused:
            # Do not try again: the server blocks addresses that keep sending wrong passwords.
            raise AuthenticationError(
                M("The server refused the telnet password. Edit the server to enter another one.")
            )
        if self._writer is not None and time.monotonic() - self._last_used > IDLE_RECONNECT_SECONDS:
            await self.close()
        kept = self._writer is not None
        nudges = asyncio.create_task(self._nudge())
        try:
            async with asyncio.timeout(self._seconds):
                if not kept:
                    await self._connect()
                text = await self._exchange(command)
        except (TimeoutError, asyncio.IncompleteReadError, OSError) as exc:
            await self.close()
            if kept and not self._answered and not isinstance(exc, TimeoutError):
                # The kept connection was closed in the meantime, so nothing read the command.
                return await self.execute(command)
            raise ServerUnreachableError(
                M("The server stopped answering on its telnet port.")
            ) from exc
        except BaseException:
            await self.close()  # the stream may hold half an answer
            raise
        finally:
            nudges.cancel()
        self._last_used = time.monotonic()
        return text

    async def _nudge(self) -> None:
        """Make the server read what is left of a long line, until this is cancelled."""
        while True:
            await asyncio.sleep(NUDGE_SECONDS)
            if self._writer is not None:
                self._writer.write(b"\r\n")

    async def _connect(self) -> None:
        try:
            self._reader, self._writer = await asyncio.open_connection(
                *self._address, limit=MAX_LINE
            )
        except OSError as exc:
            raise ServerUnreachableError(M("Nothing answers on the telnet port.")) from exc
        # Without waiting for the question: the server reads the line either way.
        self._writer.write(self._password.encode() + b"\r\n")
        for _ in range(MAX_LOGIN_LINES):
            line = await self._line()
            if line == ACCEPTED:
                await self._exchange(QUIET)
                return
            if line.startswith(REFUSED):
                self._refused = True
                raise AuthenticationError(M("The server refused the telnet password."))
        raise ProtocolError(M("This is not the telnet port of 7 Days to Die."))

    async def _line(self) -> str:
        assert self._reader is not None  # noqa: S101 - only called while connected
        try:
            line = await self._reader.readuntil(b"\n")
        except asyncio.LimitOverrunError as exc:
            raise ProtocolError(M("The server's answer is too long.")) from exc
        # A null byte stands for a line that came before the login.
        return line.decode("utf-8", errors="replace").rstrip("\r\n").lstrip("\x00")

    async def _exchange(self, command: str) -> str:
        assert self._writer is not None  # noqa: S101 - only called while connected
        marker = f"lanpilot{secrets.token_hex(8)}"
        end = UNKNOWN.format(marker)
        self._answered = False
        self._writer.write(f"{command}\r\n{marker}\r\n".encode())
        await self._writer.drain()
        lines: list[str] = []
        size = 0
        while (line := await self._line()) != end:
            self._answered = True
            size += len(line) + 1
            if size > MAX_ANSWER_BYTES:
                raise ProtocolError(M("The server's answer is too long."))
            lines.append(line)
        return "\n".join(lines)
