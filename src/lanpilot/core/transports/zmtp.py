"""A small client for the ZeroMQ wire protocol, ZMTP 3.0: one ``DEALER`` socket with user name and
password (the ``PLAIN`` mechanism), which is what Quake Live's remote console wants.

Written from the specification (https://rfc.zeromq.org/spec/23/ and /spec/24/) and checked against
a Quake Live server (docs/protocols/quakelive.md):

* Both sides send a greeting of 64 bytes: a signature, the version, the name of the mechanism.
* A server without a password names the mechanism ``NULL``: everybody may give commands.
* The client says ``HELLO`` with name and password, in clear text. The server answers ``WELCOME``,
  or closes the connection when it does not accept them.
* ``INITIATE`` and ``READY`` exchange the kind of the sockets; after that messages may flow.
* A frame is a byte of flags (1: more parts follow, 2: the length has eight bytes, 4: a command),
  the length and the content.

Every connection names itself with a random identity: Quake Live takes the name for a text and never
answers a client that has none.
"""

from __future__ import annotations

import asyncio
import secrets
import struct

from lanpilot.core.adapters import (
    AuthenticationError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

MORE, LONG, COMMAND = 1, 2, 4
GREETING_BYTES = 64
VERSION_END = 12  # signature, major and minor version
MAX_FRAME_BYTES = 1024 * 1024
MAX_PARTS = 16


def greeting(mechanism: bytes) -> bytes:
    signature = b"\xff" + bytes(8) + b"\x7f"
    return (signature + b"\x03\x00" + mechanism.ljust(20, b"\x00")).ljust(GREETING_BYTES, b"\x00")


def frame(content: bytes, flags: int = 0) -> bytes:
    if len(content) > 255:
        return bytes([flags | LONG]) + struct.pack(">Q", len(content)) + content
    return bytes([flags, len(content)]) + content


def command(name: bytes, data: bytes = b"") -> bytes:
    return frame(bytes([len(name)]) + name + data, COMMAND)


def _property(name: bytes, value: bytes) -> bytes:
    return bytes([len(name)]) + name + struct.pack(">I", len(value)) + value


class DealerSocket:
    """One connection. ``connect()`` first; ``receive()`` returns one message after the other."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer
        self.identity = secrets.token_hex(16)

    @classmethod
    async def connect(
        cls, host: str, port: int, username: str, password: str, *, seconds: float = 5.0
    ) -> DealerSocket:
        try:
            async with asyncio.timeout(seconds):
                reader, writer = await asyncio.open_connection(host, port)
        except (OSError, TimeoutError) as exc:
            raise ServerUnreachableError(
                M("Nothing answers on the port of the remote console.")
            ) from exc
        socket = cls(reader, writer)
        try:
            async with asyncio.timeout(seconds):
                await socket._shake_hands(username.encode(), password.encode())
        except TimeoutError as exc:
            await socket.close()
            raise ProtocolError(M("The remote console did not finish the handshake.")) from exc
        except BaseException:
            await socket.close()
            raise
        return socket

    async def _shake_hands(self, username: bytes, password: bytes) -> None:
        if len(username) > 255 or len(password) > 255:
            raise AuthenticationError(M("The RCON password is too long for the protocol."))
        # In two steps: ZeroMQ tells its mechanism once it has our version, and hangs up without a
        # word when ours turns out to be another one.
        hello = greeting(b"PLAIN")
        self._writer.write(hello[:VERSION_END])
        try:
            answer = await self._reader.readexactly(GREETING_BYTES)
        except (OSError, asyncio.IncompleteReadError) as exc:
            raise ProtocolError(M("The port does not speak the protocol of ZeroMQ.")) from exc
        if answer[:1] != b"\xff" or answer[9:10] != b"\x7f" or answer[10] < 3:
            raise ProtocolError(M("The port does not speak the protocol of ZeroMQ."))
        mechanism = answer[12:32].rstrip(b"\x00")
        if mechanism != b"PLAIN":
            raise AuthenticationError(
                M(
                    "The server's remote console is open to everybody: it has no password. Set one "
                    "in the server's start parameters."
                )
            )
        self._writer.write(hello[VERSION_END:])
        login = bytes([len(username)]) + username + bytes([len(password)]) + password
        self._writer.write(command(b"HELLO", login))
        await self._expect(b"WELCOME")
        properties = _property(b"Socket-Type", b"DEALER") + _property(
            b"Identity", self.identity.encode()
        )
        self._writer.write(command(b"INITIATE", properties))
        await self._expect(b"READY")

    async def _expect(self, name: bytes) -> None:
        """The next command of the handshake. A refused password ends it: with an ``ERROR``, or
        with nothing but the end of the connection."""
        refused = AuthenticationError(M("The server refused the RCON password."))
        try:
            flags, content = await self._frame()
        except ServerUnreachableError:
            raise refused from None
        if not flags & COMMAND:
            raise ProtocolError(M("The remote console did not finish the handshake."))
        got = content[1 : 1 + content[0]] if content else b""
        if got == b"ERROR":
            raise refused
        if got != name:
            raise ProtocolError(M("The remote console did not finish the handshake."))

    async def _frame(self) -> tuple[int, bytes]:
        try:
            flags = (await self._reader.readexactly(1))[0]
            if flags & LONG:
                (size,) = struct.unpack(">Q", await self._reader.readexactly(8))
            else:
                size = (await self._reader.readexactly(1))[0]
            if flags & ~(MORE | LONG | COMMAND) or size > MAX_FRAME_BYTES:
                raise ProtocolError(M("The remote console sent something unreadable."))
            return flags, await self._reader.readexactly(size)
        except (OSError, asyncio.IncompleteReadError) as exc:
            raise ServerUnreachableError(M("The server closed the remote console.")) from exc

    async def send(self, content: bytes) -> None:
        self._writer.write(frame(content))
        try:
            await self._writer.drain()
        except OSError as exc:
            raise ServerUnreachableError(M("The server closed the remote console.")) from exc

    async def receive(self) -> bytes:
        """The next message; its parts in one piece. Commands in between (pings) are skipped."""
        parts: list[bytes] = []
        while True:
            flags, content = await self._frame()
            if flags & COMMAND:
                continue
            parts.append(content)
            if len(parts) > MAX_PARTS:
                raise ProtocolError(M("The remote console sent something unreadable."))
            if not flags & MORE:
                return b"".join(parts)

    async def close(self) -> None:
        self._writer.close()
        try:
            async with asyncio.timeout(1.0):
                await self._writer.wait_closed()
        except (OSError, TimeoutError):
            pass
