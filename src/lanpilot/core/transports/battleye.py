"""BattlEye RCon as the server of Arma Reforger speaks it (UDP, ``rcon`` in the server's JSON).

The packets are those of BattlEye's own specification; what the server does with them was measured
on version 1.9 and is described in docs/protocols/battleye.md. What to know:

* A packet is ``BE``, the CRC32 of what follows (little-endian), ``FF`` and a payload: ``00`` login,
  ``01`` command, ``02`` message of the server.
* Commands are numbered from 0 after every login. **The server runs them strictly in order**: one
  that arrives twice runs once, one that leaves out a number never. So a command without an
  acknowledgement can be sent again without harm.
* The acknowledgement is empty. **The answer comes as messages**: first ``Processing Command: …``
  with the command, then its output, cut into parts of about 1000 bytes, then nothing. LANPilot
  sends a second command that does not exist; the message that repeats it marks the end.
* The server sends the next message only when the last one is acknowledged, and only answers to
  one's own commands.
* Without a packet for 45 seconds it forgets the client, without a word.
"""

from __future__ import annotations

import asyncio
import itertools
import socket
import struct
import time
import zlib

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

LOGIN, COMMAND, MESSAGE = 0, 1, 2
HEAD_SIZE = 7
ECHO = "Processing Command: "
MARKER = "#lanpilot-"
IDLE_LOGIN_SECONDS = 30.0
RESEND_SECONDS = 1.0
# A login that comes twice starts the numbers again, so a slow server gets more time for it.
LOGIN_RESEND_SECONDS = 4.0
MAX_COMMAND_BYTES = 800  # a longer echo would come in two parts
FULL_PART_BYTES = 1015  # a line that is longer than this is cut in the middle
MAX_ANSWER_BYTES = 1024 * 1024


def packet(payload: bytes) -> bytes:
    body = b"\xff" + payload
    return b"BE" + struct.pack("<I", zlib.crc32(body)) + body


def payload_of(data: bytes) -> bytes | None:
    """What a packet carries; ``None`` for anything that is none."""
    if len(data) <= HEAD_SIZE or data[:2] != b"BE" or data[6] != 0xFF:
        return None
    if struct.unpack_from("<I", data, 2)[0] != zlib.crc32(data[6:]):
        return None
    return data[HEAD_SIZE:]


def join_parts(parts: list[bytes]) -> bytes:
    """One answer from its messages. The server cuts at the end of a line and drops the line break,
    or in the middle of a line that is too long."""
    answer = b""
    for index, part in enumerate(parts):
        before = parts[index - 1] if index else b""
        cut = len(before) == FULL_PART_BYTES and b"\n" not in before
        answer += part if cut or not index else b"\n" + part
    return answer


class _Session(asyncio.DatagramProtocol):
    """One login. Acknowledges messages as they come, also between two commands."""

    def __init__(self) -> None:
        self.transport: asyncio.DatagramTransport | None = None
        self.login: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        #: What the server said; ``None``: a command was acknowledged.
        self.messages: asyncio.Queue[bytes | OSError | None] = asyncio.Queue()
        self.numbers = itertools.count()
        self.acknowledged: set[int] = set()
        self._last_message: int | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def send(self, payload: bytes) -> None:
        if self.transport is not None:
            self.transport.sendto(packet(payload))

    def datagram_received(self, data: bytes, addr: object) -> None:
        payload = payload_of(data)
        if payload is None or len(payload) < 2:
            return
        kind, number = payload[0], payload[1]
        if kind == LOGIN and not self.login.done():
            self.login.set_result(number == 1)
        elif kind == COMMAND:
            self.acknowledged.add(number)
            self.messages.put_nowait(None)
        elif kind == MESSAGE:
            self.send(bytes((MESSAGE, number)))
            # The server repeats a message until it is acknowledged, never an older one.
            if number != self._last_message:
                self._last_message = number
                self.messages.put_nowait(payload[2:])

    def error_received(self, exc: Exception) -> None:
        error = exc if isinstance(exc, OSError) else OSError(str(exc))
        if not self.login.done():
            self.login.set_exception(error)
            self.login.exception()  # somebody may have stopped waiting for it
        self.messages.put_nowait(error)


class BattlEyeRcon:
    """One session with one server, opened on first use and kept. Not safe for concurrent use;
    LANPilot calls an adapter from one task at a time."""

    def __init__(self, host: str, port: int, password: str, *, seconds: float = 14.0) -> None:
        self._address = (host, port)
        self._password = password
        self._seconds = seconds
        self._session: _Session | None = None
        self._last_used = 0.0
        self._refused = False
        self._markers = itertools.count(1)

    async def close(self) -> None:
        session, self._session = self._session, None
        if session is not None and session.transport is not None:
            session.transport.close()

    async def execute(self, command: str, *, late_seconds: float = 0.0) -> str:
        """Run a command and return its output, "" if it has none.

        ``late_seconds``: how much longer to wait for the first line of a command whose output
        comes after it, because the server asks an online service. Callers that build ``command``
        from parts must validate the parts; this method only rejects what cannot be one command.
        """
        text = command.encode()
        if (
            not text.strip()
            or len(text) > MAX_COMMAND_BYTES
            or any(ch in command for ch in "\r\n\x00")
        ):
            raise CommandRejectedError(
                M("The command is empty, too long or contains a line break.")
            )
        if self._session and time.monotonic() - self._last_used > IDLE_LOGIN_SECONDS:
            await self.close()
        try:
            if self._session is None:
                self._session = await self._login()
            answer = await self._exchange(self._session, text, late_seconds)
        except TimeoutError as exc:
            await self.close()
            raise ServerUnreachableError(M("The server stopped answering over RCON.")) from exc
        except OSError as exc:
            await self.close()
            raise ServerUnreachableError(M("Nothing answers on the server's port.")) from exc
        except BaseException:
            await self.close()
            raise
        self._last_used = time.monotonic()
        return answer.decode("utf-8", errors="replace")

    async def _login(self) -> _Session:
        if self._refused:
            # Never sent again: many servers ban addresses that keep trying.
            raise AuthenticationError(
                M("The server refused the RCON password. Edit the server to enter another one.")
            )
        loop = asyncio.get_running_loop()
        transport, session = await loop.create_datagram_endpoint(
            _Session, remote_addr=self._address, family=socket.AF_INET
        )
        try:
            async with asyncio.timeout(self._seconds):
                while not session.login.done():
                    session.send(bytes((LOGIN,)) + self._password.encode())
                    await asyncio.wait((session.login,), timeout=LOGIN_RESEND_SECONDS)
            accepted = session.login.result()
        except BaseException:
            transport.close()
            raise
        if not accepted:
            transport.close()
            self._refused = True
            raise AuthenticationError(M("The server refused the RCON password."))
        return session

    async def _exchange(self, session: _Session, command: bytes, late_seconds: float) -> bytes:
        marker = f"{MARKER}{next(self._markers)}".encode()
        waiting: dict[int, bytes] = {}
        for text in (command, marker):
            number = next(session.numbers) % 256
            session.acknowledged.discard(number)
            waiting[number] = bytes((COMMAND, number)) + text
        parts: list[bytes] = []
        started = False
        size = 0
        async with asyncio.timeout(self._seconds) as limit:
            while True:
                message = await self._next_message(session, waiting)
                if not started:
                    started = message == ECHO.encode() + command
                    continue
                if message == ECHO.encode() + marker:
                    break
                parts.append(message)
                size += len(message)
                if size > MAX_ANSWER_BYTES:
                    raise ProtocolError(M("The server's answer is too long."))
            if not parts and late_seconds:
                limit.reschedule(asyncio.get_running_loop().time() + late_seconds)
                while not parts:
                    message = await self._next_message(session, waiting)
                    if not message.endswith(marker[1:] + b"'"):  # unknown command 'lanpilot-1'
                        parts.append(message)
        return join_parts(parts)

    async def _next_message(self, session: _Session, waiting: dict[int, bytes]) -> bytes:
        """The next message. Sends the waiting commands, each until it is acknowledged: one that
        overtakes another would be acknowledged too, but never run."""
        sent: int | None = None
        while True:
            for number in session.acknowledged & waiting.keys():
                del waiting[number]
            due = next(iter(waiting), None)
            if due is not None and due != sent:
                session.send(waiting[due])
                sent = due
            try:
                async with asyncio.timeout(None if due is None else RESEND_SECONDS):
                    message = await session.messages.get()
            except TimeoutError:
                sent = None
                continue
            if message is None:
                continue
            if isinstance(message, OSError):
                raise message
            return message
