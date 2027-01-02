"""The remote console of The Isle: Evrima (TCP, ``RconPort`` in Game.ini).

A protocol of the game's own, measured on the server of December 2026 and described byte for byte in
docs/protocols/survival.md. What to know:

* The login is ``01 <password> 00``, a command ``02 <number of the command> <data> 00``. The answer
  is plain text without a length or an end.
* The server reads what has arrived about ten times a second and takes it for **one** packet, so a
  second command that arrives with the first is lost. LANPilot therefore waits for the first bytes
  of the answer, sends a harmless command behind it and reads until that one's answer.
* Some commands have no answer, and neither have unknown ones.
* **An address that logged in once stays logged in until the server restarts**: the server then
  answers "Password Accepted" to a wrong password from there, and takes commands without a login.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

LOGIN, COMMAND = b"\x01", b"\x02"
ACCEPTED, REFUSED = b"Password Accepted", b"Incorrect Password"
QUEUE_STATUS = 0x93
# "[2026.12.31-17.48.35] QueueEnabled: false, QueueLength: 0, PendingConnections: 0"
MARKER_ANSWER = re.compile(
    rb"\[[0-9.-]{10,30}\] QueueEnabled: [a-z]{4,5}, QueueLength: -?\d+, PendingConnections: -?\d+$"
)
# A command without an answer: the server has read it by then.
SILENCE_SECONDS = 1.0
IDLE_RECONNECT_SECONDS = 60.0
MAX_DATA_LENGTH = 1000
MAX_ANSWER_BYTES = 1024 * 1024


class _ClosedError(Exception):
    def __init__(self, *, answered: bool) -> None:
        super().__init__("closed")
        self.answered = answered


class IsleRcon:
    """One connection to one server, opened on first use and kept. Not safe for concurrent use;
    LANPilot calls an adapter from one task at a time."""

    def __init__(self, host: str, port: int, password: str, *, seconds: float = 6.0) -> None:
        self._address = (host, port)
        self._password = password
        self._seconds = seconds
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._last_used = 0.0
        self._refused = False

    async def close(self) -> None:
        writer, self._reader, self._writer = self._writer, None, None
        if writer is not None:
            writer.close()
            with contextlib.suppress(OSError, TimeoutError):
                async with asyncio.timeout(1.0):
                    await writer.wait_closed()

    async def execute(self, number: int, data: str = "", *, last: bool = False) -> str:
        """Run a command and return its answer, "" if it has none.

        ``last``: the server ends with it; nothing is waited for but the end of the connection.
        Callers that build ``data`` from parts must validate the parts.
        """
        payload = data.encode()
        if len(payload) > MAX_DATA_LENGTH or any(ch in data for ch in "\r\n\x00"):
            raise CommandRejectedError(
                M("The command is empty, too long or contains a line break.")
            )
        if self._writer is not None and time.monotonic() - self._last_used > IDLE_RECONNECT_SECONDS:
            await self.close()
        packet = COMMAND + bytes((number,)) + payload + b"\x00"
        kept = self._writer is not None
        try:
            if not kept:
                await self._connect()
            try:
                answer = await self._exchange(packet, last)
            except _ClosedError as closed:
                if last:
                    await self.close()
                    return ""
                if not kept or closed.answered:
                    raise
                # The kept connection was closed in the meantime: try a fresh one.
                await self.close()
                await self._connect()
                answer = await self._exchange(packet, last)
        except TimeoutError as exc:
            await self.close()
            raise ServerUnreachableError(M("The server stopped answering over RCON.")) from exc
        except (_ClosedError, OSError) as exc:
            await self.close()
            raise ServerUnreachableError(
                M("The RCON connection was closed by the server.")
            ) from exc
        except BaseException:
            await self.close()
            raise
        self._last_used = time.monotonic()
        return answer.decode("utf-8", errors="replace")

    async def _connect(self) -> None:
        if self._refused:
            # Never sent again: many servers ban addresses that keep trying.
            raise AuthenticationError(
                M("The server refused the RCON password. Edit the server to enter another one.")
            )
        try:
            async with asyncio.timeout(self._seconds):
                self._reader, self._writer = await asyncio.open_connection(*self._address)
        except (OSError, TimeoutError) as exc:
            raise ServerUnreachableError(
                M("Nothing accepts RCON connections on that port.")
            ) from exc
        async with asyncio.timeout(self._seconds):
            await self._send(LOGIN + self._password.encode() + b"\x00")
            answer = b""
            while ACCEPTED not in answer:
                answer += await self._receive(answered=bool(answer))
                if REFUSED in answer:
                    self._refused = True
                    raise AuthenticationError(M("The server refused the RCON password."))
                if len(answer) > MAX_DATA_LENGTH:
                    raise ProtocolError(M("The server sent a malformed RCON answer."))

    async def _exchange(self, packet: bytes, last: bool) -> bytes:
        await self._send(packet)
        answer = b""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(self._seconds if last else SILENCE_SECONDS):
                answer = await self._receive(answered=False)
                while last:
                    answer += await self._receive(answered=True)
        if last:
            return answer
        async with asyncio.timeout(self._seconds):
            await self._send(COMMAND + bytes((QUEUE_STATUS,)) + b"\x00")
            while (end := MARKER_ANSWER.search(answer[-200:])) is None:
                answer += await self._receive(answered=bool(answer))
                if len(answer) > MAX_ANSWER_BYTES:
                    raise ProtocolError(M("The server's answer is too long."))
        return answer[: len(answer) - len(answer[-200:]) + end.start()]

    async def _send(self, packet: bytes) -> None:
        assert self._writer is not None  # noqa: S101 - _connect() succeeded
        try:
            self._writer.write(packet)
            await self._writer.drain()
        except ConnectionError as exc:
            raise _ClosedError(answered=False) from exc

    async def _receive(self, *, answered: bool) -> bytes:
        assert self._reader is not None  # noqa: S101 - _connect() succeeded
        try:
            data = await self._reader.read(65536)
        except ConnectionError as exc:
            raise _ClosedError(answered=answered) from exc
        if not data:
            raise _ClosedError(answered=answered)
        return data
