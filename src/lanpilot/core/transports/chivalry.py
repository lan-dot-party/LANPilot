"""The remote console of Chivalry: Medieval Warfare (TCP, ``RConPort`` in ``[AOC.AOCRCon]``).

Described by its makers and measured on the server of December 2026, byte for byte in
docs/protocols/unreal3.md. What to know:

* A message is a type (two bytes), a length (four bytes) and that many bytes of data, all numbers
  with the most significant byte first. A text is its length and UTF-8.
* The server greets with a challenge. The answer is the SHA-1 of the *admin password* and the
  challenge in upper-case hex digits. It has to arrive as one piece of exactly 50 bytes, within two
  seconds, or the server closes the connection. That is also its only answer to a wrong password.
* A login is followed by everybody on the server, a map and the maps of the rotation. There is no
  end mark. The map is the one the server *started* with: it is not updated when the map changes.
* Commands are not answered; only their effects are reported. A change of the map is announced at
  once, unless the server is about to load another one.
* The server serves one connection at a time and closes others at once. LANPilot therefore opens one
  for every call and gives it back.
* A ``SAY_ALL`` of more than 50 characters is split at spaces, in a loop that never ends if there is
  none. The callers keep to :data:`LINE_LENGTH`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import struct
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from enum import IntEnum

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

HEADER = struct.Struct(">hi")
NUMBER = struct.Struct(">i")
PLAYER_ID = struct.Struct(">Q")
LINE_LENGTH = 50
MAX_MESSAGE_BYTES = 16 * 1024
MAX_MESSAGES = 5000  # looked at per connection
MAX_COMMAND_BYTES = 1000
QUIET_SECONDS = 0.4  # after the last message of the login, which arrive all at once
BUSY_SECONDS = 3.0  # how long to try again while the server is with another program
BUSY_PAUSE_SECONDS = 0.3


class Message(IntEnum):
    """The messages LANPilot uses, by number."""

    SERVER_CONNECT = 0
    SERVER_CONNECT_SUCCESS = 1
    PASSWORD = 2
    PLAYER_CONNECT = 4
    PLAYER_DISCONNECT = 5
    SAY_ALL = 6
    MAP_CHANGED = 9
    MAP_LIST = 10
    CHANGE_MAP = 11
    KICK_PLAYER = 17
    BAN_PLAYER = 19


@dataclass
class ServerState:
    """What a login tells. Players without a Steam account, as bots are, have the id 0."""

    players: list[tuple[int, str]] = field(default_factory=list)
    maps: list[str] = field(default_factory=list)


class _ClosedError(Exception):
    pass


def text(value: str) -> bytes:
    data = value.encode("utf-8", errors="replace")
    return NUMBER.pack(len(data)) + data


def _read_text(data: bytes) -> str:
    if len(data) < NUMBER.size:
        raise ProtocolError(M("The server sent a malformed RCON answer."))
    (length,) = NUMBER.unpack_from(data)
    if not 0 <= length <= len(data) - NUMBER.size:
        raise ProtocolError(M("The server sent a malformed RCON answer."))
    return data[NUMBER.size : NUMBER.size + length].decode("utf-8", errors="replace")


def _read_id(data: bytes) -> int:
    if len(data) < PLAYER_ID.size:
        raise ProtocolError(M("The server sent a malformed RCON answer."))
    return int(PLAYER_ID.unpack_from(data)[0])


class ChivalrySession:
    """A connection that is logged in."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer
        self._left = MAX_MESSAGES

    async def receive(self) -> tuple[int, bytes]:
        self._left -= 1
        if self._left < 0:
            raise ProtocolError(M("The server's answer is too long."))
        try:
            kind, length = HEADER.unpack(await self._reader.readexactly(HEADER.size))
            if not 0 <= length <= MAX_MESSAGE_BYTES:
                raise ProtocolError(M("The server sent a malformed RCON answer."))
            return kind, await self._reader.readexactly(length)
        except (asyncio.IncompleteReadError, OSError) as exc:
            raise _ClosedError from exc

    async def send(self, kind: Message, data: bytes = b"") -> None:
        if len(data) > MAX_COMMAND_BYTES:
            raise CommandRejectedError(M("The command is too long for the game's protocol."))
        # In one piece: the server reads the password only if it arrives alone and complete.
        self._writer.write(HEADER.pack(kind, len(data)) + data)
        await self._writer.drain()

    async def state(self) -> ServerState:
        """The messages that follow the login, up to a pause."""
        state = ServerState()
        while True:
            try:
                async with asyncio.timeout(QUIET_SECONDS):
                    kind, data = await self.receive()
            except TimeoutError:
                return state
            if kind == Message.PLAYER_CONNECT:
                state.players.append((_read_id(data), _read_text(data[PLAYER_ID.size :])))
            elif kind == Message.PLAYER_DISCONNECT:
                gone = _read_id(data)
                state.players = [item for item in state.players if item[0] != gone or not gone]
            elif kind == Message.MAP_LIST:
                state.maps.append(_read_text(data))

    async def wait_for(self, wanted: Message, seconds: float, player: int | None = None) -> bool:
        """Whether the server reports ``wanted`` (about ``player``) within ``seconds``."""
        try:
            async with asyncio.timeout(seconds):
                while True:
                    kind, data = await self.receive()
                    if kind == wanted and player in (None, _read_id(data) if data else None):
                        return True
        except TimeoutError:
            return False


class ChivalryRcon:
    def __init__(self, host: str, port: int, password: str, *, seconds: float = 12.0) -> None:
        self._address = (host, port)
        self._password = password
        self._seconds = seconds  # a server that loads a map or lets a player in answers late
        self._refused = False

    @asynccontextmanager
    async def session(self) -> AsyncIterator[ChivalrySession]:
        """Log in, and leave at the end."""
        if self._refused:
            raise AuthenticationError(
                M("The server refused the admin password. Edit the server to enter another one.")
            )
        loop = asyncio.get_running_loop()
        end = loop.time() + BUSY_SECONDS
        refusals = 0
        try:
            while True:
                reader, writer = await self._open()
                try:
                    session = ChivalrySession(reader, writer)
                    try:
                        async with asyncio.timeout(self._seconds):
                            kind, data = await session.receive()
                    except _ClosedError:
                        # Another program is connected, or LANPilot was a moment ago.
                        if loop.time() >= end:
                            raise ServerUnreachableError(
                                M(
                                    "The server closed the RCON connection. It takes only one at "
                                    "a time: is another program connected?"
                                )
                            ) from None
                    else:
                        async with asyncio.timeout(self._seconds):
                            accepted = await self._log_in(session, kind, data)
                        if accepted:
                            yield session
                            return
                        # A server that is busy for two seconds in between closes the
                        # connection too, so once is not enough.
                        refusals += 1
                        if refusals > 1:
                            self._refused = True
                            raise AuthenticationError(M("The server refused the admin password."))
                finally:
                    writer.close()
                    with contextlib.suppress(OSError, TimeoutError):
                        async with asyncio.timeout(1.0):
                            await writer.wait_closed()
                await asyncio.sleep(BUSY_PAUSE_SECONDS)
        except TimeoutError as exc:
            raise ServerUnreachableError(M("The server stopped answering over RCON.")) from exc
        except (_ClosedError, OSError) as exc:
            raise ServerUnreachableError(
                M("The RCON connection was closed by the server.")
            ) from exc

    async def _open(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        try:
            async with asyncio.timeout(self._seconds):
                return await asyncio.open_connection(*self._address, limit=MAX_MESSAGE_BYTES)
        except (OSError, TimeoutError) as exc:
            raise ServerUnreachableError(
                M("Nothing accepts RCON connections on that port.")
            ) from exc

    async def _log_in(self, session: ChivalrySession, kind: int, data: bytes) -> bool:
        if kind != Message.SERVER_CONNECT:
            raise ProtocolError(M("The server sent a malformed RCON answer."))
        # The server takes the lower byte of every character of the password. SHA-1 is what the
        # protocol asks for.
        secret = (self._password + _read_text(data)).encode("utf-16-le", "surrogatepass")[::2]
        digest = hashlib.sha1(secret, usedforsecurity=False).hexdigest().upper()
        await session.send(Message.PASSWORD, text(digest))
        try:
            kind, _ = await session.receive()
        except _ClosedError:
            return False
        if kind != Message.SERVER_CONNECT_SUCCESS:
            raise ProtocolError(M("The server sent a malformed RCON answer."))
        return True
