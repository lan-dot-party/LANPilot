"""Vintage Story: LANPilot joins the game as a player and types commands into the chat.

Measured on servers 1.22.8, 1.21.6 and 1.20.12, byte for byte in
docs/protocols/vintagestory.md. What to know:

* A packet is its length (four bytes, big endian) and a message in the encoding of Protocol
  Buffers. The highest bit of the length says that the message is compressed with Zstandard, as
  everything above 1460 bytes is.
* A server with ``VerifyPlayerAuth`` off believes what a player says about themselves. The player's
  id (UID) is therefore what proves that LANPilot is LANPilot, and it is **told to other players**:
  to those near LANPilot's figure, and to all when LANPilot leaves.
* LANPilot stops half way: it is admitted, but never asks for the world. The server then sends next
  to nothing, announces neither its coming nor its going, and carries out its commands.
* It stays there, because an empty server cleans up for about a second after every visit.
* A version that does not fit is refused, and the refusal names the right one.
* Who comes while the server still has a connection with the same UID ends that one, and is then
  forgotten: no welcome, no refusal. The next attempt works.
* Commands are carried out in order. A line to a group that does not exist is refused without
  being logged, which marks the end of an answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import re
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from weakref import WeakValueDictionary

import zstandard

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.core.discovery import clean_text
from lanpilot.i18n import M

GAME_PORT = 42420
#: The version of the protocol LANPilot tries first. The server names its own if it is another.
NETWORK_VERSION = "1.22.6"

COMPRESSED = 0x80000000
MAX_FRAME_BYTES = 1_000_000  # nothing LANPilot reads comes near
MAX_LINES = 1000
MAX_LINE_LENGTH = 2000

# Kinds of packets, and the field each has its content in. The kind itself is field 1 of what a
# client sends and field 90 of what the server sends; there it is left out if it is 1.
CLIENT_KIND, SERVER_KIND = 1, 90
LOGIN, PONG, SAY, LEAVE, POSITIONS_BY_TCP = 1, 2, 4, 14, 34
CLIENT_FIELDS: Final = {LOGIN: 2, PONG: 6, SAY: 4, LEAVE: 9}
WELCOME, PING, SAID, GOODBYE, LEFT, READY, QUEUED = 1, 2, 8, 9, 41, 73, 82
SERVER_FIELDS: Final = {WELCOME: 1, SAID: 7, GOODBYE: 8}

# Groups of the chat.
EVERYBODY, COMMANDS, NOWHERE = 0, -1, 2_000_000_000
NO_SUCH_GROUP = "No such group exists on this server."
# Kinds of chat lines.
DONE, FAILED, OWN = 0, 1, 2

PAUSE_SECONDS = 1.1  # the server takes one chat line per second
PATIENCE = 3
JOIN_ATTEMPTS = 4
SILENT_SECONDS = 15.0  # the server sends something every second
# "You: v1.22.8 (nv: 1.0.0) Server: v1.22.8 (nv: 1.22.6)", in the server's language, some of which
# have brackets and colons of their own.
VERSION = re.compile(r"[(\uff08]\s*(?:nv\s*[:\uff1a]\s*)?(\d{1,4}\.[\w.-]{1,20})\s*[)\uff09]")
WRONG_PASSWORD = "Password is invalid"  # noqa: S105 - what the server says
# "Bad game session, try relogging", "Auth server reports issue ..." and the like.
ACCOUNT = re.compile(r"game session|auth server", re.IGNORECASE)
BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
MARKUP = re.compile(r"</?[a-zA-Z][^<>]*>")

Value = int | bytes


class _MalformedError(Exception):
    pass


# --- messages ------------------------------------------------------------------------------


def _varint(number: int) -> bytes:
    found = bytearray()
    while number > 0x7F:
        found.append(number & 0x7F | 0x80)
        number >>= 7
    found.append(number)
    return bytes(found)


def encode(*fields: tuple[int, int | str | bytes]) -> bytes:
    """Fields as a message. Negative numbers are sent like the game does, in 32 bits."""
    message = b""
    for number, value in fields:
        if isinstance(value, int):
            message += _varint(number << 3) + _varint(value & 0xFFFFFFFF)
        else:
            data = value.encode() if isinstance(value, str) else value
            message += _varint(number << 3 | 2) + _varint(len(data)) + data
    return message


def decode(message: bytes) -> list[tuple[int, Value]]:
    """The fields of a message, in order."""
    found: list[tuple[int, Value]] = []
    at = 0

    def varint() -> int:
        nonlocal at
        number = 0
        for shift in range(0, 70, 7):
            if at >= len(message):
                break
            byte = message[at]
            at += 1
            number |= (byte & 0x7F) << shift
            if byte < 0x80:
                return number
        raise _MalformedError

    while at < len(message):
        key = varint()
        kind = key & 7
        if kind == 0:
            found.append((key >> 3, varint()))
            continue
        if kind not in (1, 2, 5):
            raise _MalformedError
        size = varint() if kind == 2 else 8 if kind == 1 else 4
        if size > len(message) - at:
            raise _MalformedError
        found.append((key >> 3, message[at : at + size]))
        at += size
    return found


def text_of(fields: list[tuple[int, Value]], number: int) -> str:
    value = dict(fields).get(number, b"")
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else ""


def number_of(fields: list[tuple[int, Value]], number: int) -> int:
    """A number of 32 bits with a sign; 0 is left out by the sender."""
    value = dict(fields).get(number, 0)
    value = value & 0xFFFFFFFF if isinstance(value, int) else 0
    return value - 0x100000000 if value & 0x80000000 else value


def frame(message: bytes, *, compress: bool = False) -> bytes:
    size = 0
    if compress:
        message, size = zstandard.ZstdCompressor().compress(message), COMPRESSED
    return struct.pack(">I", size | len(message)) + message


def request(kind: int, body: bytes = b"") -> bytes:
    """What a client sends."""
    content = [(CLIENT_FIELDS[kind], body)] if kind in CLIENT_FIELDS else []
    return frame(encode((CLIENT_KIND, kind), *content))


def unpack(data: bytes) -> bytes:
    """A compressed message. What it says about its own size is not believed."""
    try:
        reader = zstandard.ZstdDecompressor(max_window_size=1 << 23).stream_reader(data)
        message = reader.read(MAX_FRAME_BYTES + 1)
    except zstandard.ZstdError:
        raise _MalformedError from None
    if len(message) > MAX_FRAME_BYTES:
        raise _MalformedError
    return message


def plain(text: str) -> str:
    """A chat line without the game's markup, which looks like HTML."""
    return html.unescape(MARKUP.sub("", BREAK.sub("\n", text)))


@dataclass(frozen=True)
class Line:
    group: int
    kind: int
    text: str


# --- a player called LANPilot --------------------------------------------------------------

Key = tuple[str, int, str, str, str]  # address, port, name, UID, password


class _Visit:
    """One stay on the server."""

    def __init__(
        self, key: Key, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.key = key
        self.lock = asyncio.Lock()  # for what reads the chat
        self.open = True
        self.ready = False
        self.queued = False
        self.forgotten = False
        self.reason: str | None = None  # why the server ended it
        self.server_name = ""
        self.version = ""
        self.heard = time.monotonic()
        self.marks = 0  # how many the server has answered
        self._sent = 0
        self._lines: list[tuple[int, Line]] = []
        self._changed = asyncio.Event()
        self._reader, self._writer = reader, writer
        self._task = asyncio.create_task(self._read())

    async def _read(self) -> None:
        try:
            while True:
                size = struct.unpack(">I", await self._reader.readexactly(4))[0]
                left = size & ~COMPRESSED
                if left > MAX_FRAME_BYTES:
                    while left:
                        left -= len(await self._reader.readexactly(min(left, 65536)))
                    continue
                data = await self._reader.readexactly(left)
                with contextlib.suppress(_MalformedError):
                    self._packet(unpack(data) if size & COMPRESSED else data)
                self.heard = time.monotonic()
                self._changed.set()
        except (OSError, EOFError):
            pass
        finally:
            self.end()

    def _packet(self, message: bytes) -> None:
        fields = decode(message)
        kind = number_of(fields, SERVER_KIND) or WELCOME
        body = dict(fields).get(SERVER_FIELDS.get(kind, 0), b"")
        content = decode(body) if isinstance(body, bytes) else []
        if kind == PING:
            self.send(request(PONG))
        elif kind == SAID:
            self._said(
                Line(number_of(content, 2), number_of(content, 3), plain(text_of(content, 1)))
            )
        elif kind == WELCOME:
            self.server_name, self.version = text_of(content, 3), text_of(content, 17)
        elif kind == READY:
            self.ready = True
        elif kind == QUEUED:
            self.queued = True
        elif kind == LEFT and not self.version and self.key[3].encode() in message:
            self.forgotten = True  # it was LANPilot who left: see the top of this file
        elif kind == GOODBYE:
            self.reason = plain(text_of(content, 1))

    def _said(self, line: Line) -> None:
        if (line.group, line.text) == (COMMANDS, NO_SUCH_GROUP):
            self.marks += 1
        elif len(self._lines) < MAX_LINES:
            self._lines.append((self.marks, line))

    def send(self, data: bytes) -> None:
        if self.open:
            self._writer.write(data)

    def end(self) -> None:
        if not self.open:
            return
        self.open = False
        if _VISITS.get(self.key) is self:
            del _VISITS[self.key]
        self._writer.close()
        self._task.cancel()
        self._changed.set()

    def leave(self) -> None:
        self.send(request(LEAVE))
        self.end()

    async def until(self, ready: Callable[[], bool], seconds: float) -> bool:
        """Wait for something the server sends; ``False`` if it does not come in time."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                while not ready():
                    if not self.open:
                        raise ServerUnreachableError(M("The server ended the connection."))
                    self._changed.clear()
                    await self._changed.wait()
                return True
        return False

    async def ask(self, text: str, group: int, seconds: float, patience: float) -> list[Line]:
        """Say something, and everything the server says until it is done with it.

        An answer that came too late for an earlier question is not taken for this one's: the
        lines are counted by the marks between them. Only what a command of the console says after
        ``patience`` can still end up in the next answer."""
        async with self.lock:
            self._lines.clear()
            before = self._sent
            self._sent += 1
            # Both at once: the server needs one look at its network for the two.
            self.send(say(text, group) + say("-", NOWHERE))
            if not await self.until(lambda: self.marks > before, seconds):
                raise ServerUnreachableError(M("The server does not answer."))
            if patience and not self._between(before):
                # The server is still asking the game's account server about a name.
                with contextlib.suppress(ServerUnreachableError):
                    await self.until(lambda: bool(self._lines), patience)
                return [line for _, line in self._lines]
            return self._between(before)

    def _between(self, mark: int) -> list[Line]:
        return [line for number, line in self._lines if number == mark]


def say(text: str, group: int) -> bytes:
    return request(SAY, encode((1, text), (2, group)))


#: Where LANPilot is at the moment. A player who comes a second time throws out the first, so
#: whoever tests the connection to a server that is being watched has to share the visit.
_VISITS: dict[Key, _Visit] = {}
_DOORS: WeakValueDictionary[Key, asyncio.Lock] = WeakValueDictionary()


class VintageStoryServer:
    """LANPilot's player, who joins when they are first needed and stays."""

    def __init__(
        self,
        host: str,
        port: int,
        name: str,
        uid: str,
        password: str,
        *,
        seconds: float = 6.0,
        join_seconds: float = 15.0,
    ) -> None:
        self._key: Key = (host, port, name, uid, password)
        self._seconds = seconds
        # Somebody new is first given a place in the world, which may have to be made.
        self._join_seconds = join_seconds
        self._version = NETWORK_VERSION
        self._visit: _Visit | None = None  # only one's own
        self._refused: str | None = None
        self._door = _DOORS.get(self._key) or asyncio.Lock()
        _DOORS[self._key] = self._door

    async def close(self) -> None:
        visit, self._visit = self._visit, None
        if visit is not None:
            visit.leave()

    async def describe(self) -> tuple[str, str]:
        """The name and the version of the server."""
        visit = await self._there()
        return visit.server_name, visit.version

    async def command(self, line: str, *, patience: float = 0.0) -> list[str]:
        """Run a command, without the slash, and return what it says; without LANPilot's UID.
        ``patience``: how long to wait for a command that says nothing at first.

        Callers that build a command from parts must validate the parts.
        """
        self._check(line)
        lines = await self._ask("/" + line, COMMANDS, patience)
        return [self._shown(found.text) for found in lines if found.group == COMMANDS]

    async def chat(self, text: str) -> None:
        """Say something to everybody. What begins with a slash would be a command, and what
        begins with a dot would get lost."""
        if text.startswith(("/", ".")):
            raise ValueError("not a chat line")
        for attempt in range(PATIENCE):
            if attempt:
                await asyncio.sleep(PAUSE_SECONDS)
            lines = await self._ask(text, EVERYBODY)
            if any(line.kind == OWN for line in lines):
                return
        said = clean_text(" ".join(line.text for line in lines if line.kind == FAILED), 200)
        raise CommandRejectedError(said or M("The server did not pass on the message."))

    async def end(self, line: str) -> None:
        """Run a command that ends the server."""
        self._check(line)
        visit = await self._there()
        visit.send(say("/" + line, COMMANDS))
        with contextlib.suppress(ServerUnreachableError):
            if not await visit.until(lambda: visit.reason is not None, self._seconds):
                raise CommandRejectedError(M("The server did not end."))
        visit.end()

    def _shown(self, text: str) -> str:
        return text.replace(self._key[3], "***")

    def _check(self, text: str) -> None:
        if not text.strip() or not text.isprintable():
            raise CommandRejectedError(M("This cannot be sent to the server as one command."))
        if len(text) > MAX_LINE_LENGTH:
            raise CommandRejectedError(M("The command is too long for the game's protocol."))

    async def _ask(self, text: str, group: int, patience: float = 0.0) -> list[Line]:
        self._check(text)
        return await (await self._there()).ask(text, group, self._seconds, patience)

    async def _there(self) -> _Visit:
        if self._refused is not None:
            raise AuthenticationError(self._refused)  # do not try again with every poll
        async with self._door:
            visit = _VISITS.get(self._key)
            if visit is not None:
                if time.monotonic() - visit.heard < SILENT_SECONDS:
                    return visit
                visit.end()
            self._visit = await self._join()
            return self._visit

    async def _join(self) -> _Visit:
        tried: set[str] = set()
        for _ in range(JOIN_ATTEMPTS):
            tried.add(self._version)
            visit = await self._enter()
            if visit.ready and visit.open:
                _VISITS[self._key] = visit
                return visit
            visit.leave()
            if visit.forgotten:
                continue
            if visit.queued:
                raise CommandRejectedError(
                    M(
                        "The server is full. LANPilot gets in all the same if its player has the "
                        "privilege controlserver."
                    )
                )
            if visit.reason is None:
                raise ServerUnreachableError(M("The server does not answer."))
            versions = VERSION.findall(visit.reason)  # the player's and the server's
            if versions[:1] != [self._version] or versions[-1] in tried:
                raise self._turned_away(visit.reason)
            self._version = versions[-1]
        raise ProtocolError(M("The server does not let LANPilot in."))

    async def _enter(self) -> _Visit:
        host, port, name, uid, password = self._key
        try:
            async with asyncio.timeout(self._seconds):
                reader, writer = await asyncio.open_connection(host, port)
        except (OSError, TimeoutError) as exc:
            raise ServerUnreachableError(M("Nothing answers on the server's port.")) from exc
        visit = _Visit(self._key, reader, writer)
        try:
            # Otherwise the server tries UDP for ten seconds. LANPilot does not read positions.
            visit.send(request(POSITIONS_BY_TCP))
            visit.send(
                request(
                    LOGIN, encode((2, name), (4, password), (6, uid), (7, 32), (9, self._version))
                )
            )
            with contextlib.suppress(ServerUnreachableError):
                await visit.until(
                    lambda: (
                        visit.ready or visit.queued or visit.forgotten or visit.reason is not None
                    ),
                    self._join_seconds,
                )
        except BaseException:
            visit.leave()
            raise
        return visit

    def _turned_away(self, reason: str) -> Exception:
        if reason == WRONG_PASSWORD:
            self._refused = M("The server refused its password.")
            return AuthenticationError(self._refused)
        if ACCOUNT.search(reason):
            return CommandRejectedError(
                M(
                    "This server checks the account of every player, and LANPilot has none. Set "
                    "VerifyPlayerAuth to false in serverconfig.json."
                )
            )
        said = clean_text(self._shown(" ".join(reason.split())), 300)
        if not said:
            return ProtocolError(M("The server ended the connection."))
        return CommandRejectedError(M("The server refused the connection: {text}", text=said))
