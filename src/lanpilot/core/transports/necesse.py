"""The game connection of Necesse (UDP), as far as an owner needs it to type commands.

Measured packet by packet in docs/protocols/necesse.md. What to know:

* There is no remote console. Who joins with the number given to ``-owner`` may run every command
  of the server in the chat, and is the only one who gets the answer. **The number is the
  password**: the server asks for nothing else and does not encrypt anything.
* A visitor takes a player's place, but nobody sees them until they have chosen a character.
  Visits are as short as possible, and LANPilot does not answer pings: a ping that is answered is
  announced to all players, whose games then ask who that is and are told the number.
* Nothing is repeated by the protocol and nothing is acknowledged. A command is therefore followed
  by a mark, a question whose answer repeats it. Only the mark is sent again, never the command.
* Everybody can make the server say something to everybody (``/me``), so an answer is only what
  arrives between a command and its mark, and callers have to check its form.
* The numbers of the packets behind the first ones change with the game's version. That chat is
  where LANPilot expects it is tried with a mark before any command is sent.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import secrets
import struct
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

GAME_PORT = 14159
#: Where a server listens for searches in the local network: the first one that is free.
LAN_PORTS = (55169, 51868, 49745, 54198, 60631, 58737, 61410)

# The numbers of the packets, by their place in the game's registry.
STATUS, STATUS_REQUEST, PING, CONNECT, _, DISCONNECT, APPROVED, NEW_SESSION = range(8)
MODS_MISMATCH, PASSWORD_NEEDED = 9, 10
CHAT = 89  # in version 1.4.1

# Why the server ends a connection.
KICKED, WRONG_PASSWORD, BANNED, ALREADY_PLAYING, FULL, LEAVING = 2, 7, 9, 11, 12, 13

EVERYBODY = 255  # the sender of what the server itself says
OWNER = 4
FIRST_FREE_NUMBER = 501  # the ones below are the developers'
LAST_NUMBER = (1 << 63) - 1

TRIES = 3
MAX_COMMAND_LENGTH = 480  # so that it fits into one packet
MAX_MESSAGES = 2000
MAX_TEXT = 8000
MAX_PARTS = 64
MAX_UNFINISHED = 16
MAX_DEPTH = 8  # of texts inside texts
# The server counts its players twenty times a second.
COUNTED_SECONDS = 0.15
COLOUR = re.compile(r"§(?:#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})|[!0-9a-z])")
DIFFICULTIES = ("Casual", "Adventure", "Classic", "Hard", "Brutal")


class _MalformedError(Exception):
    """The data ends too early or does not make sense."""


class Writer:
    """Values in the game's order of bytes. Yes/no values share a byte: eight of them go into the
    one the first of them opened, also when other values have been written in between."""

    def __init__(self) -> None:
        self.data = bytearray()
        self._at = self._bit = 0

    def pack(self, form: str, *values: int) -> Writer:
        self.data += struct.pack(">" + form, *values)
        return self

    def flag(self, value: bool) -> Writer:
        if self._bit == 0:
            self._at = len(self.data)
            self.data.append(0)
        self.data[self._at] |= value << self._bit
        self._bit = (self._bit + 1) % 8
        return self

    def text(self, value: str) -> Writer:
        raw = value.encode("utf-16-be", "replace")
        self.pack("H", len(raw) // 2)
        self.data += raw
        return self

    def block(self, data: bytes | bytearray) -> Writer:
        self.pack("i", len(data))
        self.data += data
        return self


class Reader:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._next = self._at = self._bit = 0

    def take(self, length: int) -> bytes:
        if not 0 <= length <= len(self._data) - self._next:
            raise _MalformedError
        self._next += length
        return self._data[self._next - length : self._next]

    def number(self, form: str) -> int:
        return int(struct.unpack(">" + form, self.take(struct.calcsize(form)))[0])

    def flag(self) -> bool:
        if self._bit == 0:
            self._at = self._next
            self.take(1)
        value = self._data[self._at] >> self._bit & 1
        self._bit = (self._bit + 1) % 8
        return bool(value)

    def text(self) -> str:
        return self.take(2 * self.number("H")).decode("utf-16-be", "replace")

    def block(self) -> bytes:
        return self.take(self.number("i"))

    def rest(self) -> bytes:
        return self.take(len(self._data) - self._next)


# --- packets -------------------------------------------------------------------------------


def packet(number: int, body: bytes) -> bytes:
    """A packet in one piece. The yes/no values in front say: not split, no time."""
    return b"\x00" + struct.pack(">H", number) + body


@dataclass
class _Unfinished:
    parts: list[bytes | None]


class Assembler:
    """Packets out of datagrams. What is larger than 992 bytes arrives in parts."""

    def __init__(self) -> None:
        self._unfinished: dict[int, _Unfinished] = {}

    def add(self, datagram: bytes) -> tuple[int, bytes] | None:
        """Number and body, if this datagram completes a packet; ``None`` also for rubbish."""
        try:
            return self._add(datagram)
        except _MalformedError:
            return None

    def _add(self, datagram: bytes) -> tuple[int, bytes] | None:
        data = Reader(datagram)
        if not data.flag():
            return self._finished(data)
        identifier, index, count = data.number("i"), data.number("H"), data.number("H")
        if not (index < count <= MAX_PARTS):
            raise _MalformedError
        entry = self._unfinished.get(identifier)
        if entry is None or len(entry.parts) != count:
            while len(self._unfinished) >= MAX_UNFINISHED:
                del self._unfinished[next(iter(self._unfinished))]
            entry = self._unfinished[identifier] = _Unfinished([None] * count)
        # The first part has the head of the packet, whose yes/no value shares the first byte.
        entry.parts[index] = datagram[:1] + data.rest() if index == 0 else data.rest()
        if None in entry.parts:
            return None
        del self._unfinished[identifier]
        whole = Reader(b"".join(part for part in entry.parts if part is not None))
        whole.flag()
        return self._finished(whole)

    @staticmethod
    def _finished(data: Reader) -> tuple[int, bytes]:
        number = data.number("H")
        if data.flag():
            data.take(8)  # when it was sent
        return number, data.rest()


def connect_body(owner: int, mods: int, password: str, version: str) -> bytes:
    data = Writer().pack("qii", owner, mods, java_hash(password)).text(version)
    # Settings of the player, and no additional content: an empty list for no particular slot.
    data.flag(False).flag(False).block(Writer().pack("Bi", 255, 0).data)
    return bytes(data.data)


def java_hash(text: str) -> int:
    """What the game sends instead of the password for players; 0 for none."""
    value = 0
    raw = text.encode("utf-16-be", "surrogatepass")
    for (unit,) in struct.iter_unpack(">H", raw):
        value = (31 * value + unit) & 0xFFFFFFFF
    return value - (1 << 32) if value >> 31 else value


def chat_body(slot: int, message: str) -> bytes:
    return bytes(Writer().pack("B", slot).block(Writer().pack("H", 0).text(message).data).data)


def read_text(data: Reader, depth: int = 0) -> str:
    """One of the game's texts: a plain one, one of the game's own texts by its name (LANPilot
    does not have them, so the name has to do), or several in a row."""
    if depth > MAX_DEPTH:
        raise _MalformedError
    kind = data.number("H")
    if kind == 0:
        return data.text()
    if kind == 1:
        category, key = data.text(), data.text()
        values = []
        for _ in range(data.number("H")):
            name = data.text()
            values.append(f"{name}: {read_text(Reader(data.block()), depth + 1)}")
        known = DIFFICULTY_TEXTS.get(f"{category}.{key}", key)
        return f"{known} ({', '.join(values)})" if values else known
    if kind == 2:
        parts = [read_text(Reader(data.block()), depth + 1) for _ in range(data.number("H"))]
        return "".join(parts)
    raise _MalformedError


DIFFICULTY_TEXTS = {f"ui.diff{name.lower()}": name for name in DIFFICULTIES}


# --- status --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Status:
    world: int  # a number the world was given when it was made
    players: int
    places: int
    password: bool
    mods: int
    version: str
    difficulty: str = ""


# The port to answer to (0: the one this comes from) and a number that is repeated.
STATUS_QUESTION = struct.pack(">Hi", 0, 1)


def parse_status(body: bytes) -> Status:
    data = Reader(body)
    try:
        data.number("i")
        world, players, places = data.number("q"), data.number("B"), data.number("B")
        password, mods, version = data.flag(), data.number("i"), data.text()
        if not version or len(version) > 32 or not version.isprintable():
            raise _MalformedError
    except _MalformedError:
        raise ProtocolError(M("The server's status answer could not be read.")) from None
    difficulty = ""
    with contextlib.suppress(_MalformedError, IndexError):
        data.flag()  # cheats
        difficulty = DIFFICULTIES[data.number("B")]
    return Status(world, players, places, password, mods, version, difficulty)


def read_status(datagram: bytes) -> Status | None:
    """The status in a datagram; ``None`` if it is something else."""
    found = Assembler().add(datagram)
    if found is None or found[0] != STATUS:
        return None
    try:
        return parse_status(found[1])
    except ProtocolError:
        return None


# --- connection ----------------------------------------------------------------------------


class _Inbox(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.queue: asyncio.Queue[tuple[int, bytes] | None] = asyncio.Queue(maxsize=5000)
        self._assembler = Assembler()

    def datagram_received(self, data: bytes, addr: object) -> None:
        found = self._assembler.add(data)
        if found is not None:
            with contextlib.suppress(asyncio.QueueFull):
                self.queue.put_nowait(found)

    def error_received(self, exc: Exception) -> None:
        with contextlib.suppress(asyncio.QueueFull):
            self.queue.put_nowait(None)  # nothing listens on the port


@dataclass
class _Visit:
    """What belongs to one stay on the server."""

    inbox: _Inbox
    transport: asyncio.DatagramTransport
    seconds: float
    slot: int = -1
    texts: list[str] = field(default_factory=list)

    def send(self, number: int, body: bytes) -> None:
        self.transport.sendto(packet(number, body))

    async def wait_for(self, numbers: Sequence[int]) -> tuple[int, bytes] | None:
        """The next packet with one of these numbers; ``None`` if none comes in time."""
        try:
            async with asyncio.timeout(self.seconds):
                while True:
                    found = await self.inbox.queue.get()
                    if found is None:
                        raise ServerUnreachableError(M("Nothing answers on the server's port."))
                    if found[0] in numbers:
                        return found
        except TimeoutError:
            return None

    async def ask(self, number: int, body: bytes, answers: Sequence[int]) -> tuple[int, bytes]:
        for _ in range(TRIES):
            self.send(number, body)
            if found := await self.wait_for(answers):
                return found
        raise ServerUnreachableError(M("The server does not answer."))


class NecesseServer:
    """Status questions and short visits, one after the other."""

    def __init__(
        self, host: str, port: int, owner: int, password: str = "", *, seconds: float = 1.0
    ) -> None:
        self._address = (host, port)
        self._owner = owner
        self._password = password
        self._seconds = seconds  # until the answer to one packet
        self._lock = asyncio.Lock()
        self._left = 0.0  # when LANPilot was last on the server
        self._refused: str | None = None

    async def status(self) -> Status:
        async with self._lock:
            # LANPilot itself must not be counted as a player.
            await asyncio.sleep(max(0.0, self._left + COUNTED_SECONDS - time.monotonic()))
            async with self._open() as visit:
                return await self._status(visit)

    async def run(self, *commands: str) -> list[list[str]]:
        """Join, run commands (without the slash) and leave. Returns what the server said after
        each of them.

        Callers that build a command from parts must validate the parts.
        """
        if self._refused is not None:
            raise AuthenticationError(self._refused)  # do not try again with every poll
        for command in commands:
            if not command.strip() or not command.isprintable():
                raise CommandRejectedError(M("This cannot be sent to the server as one command."))
            if len(command.encode("utf-16-be", "replace")) > 2 * MAX_COMMAND_LENGTH:
                raise CommandRejectedError(M("The command is too long for the game's protocol."))
        async with self._lock, self._open() as visit:
            await self._join(visit)
            try:
                if not await self._mark(visit):
                    raise ProtocolError(
                        M("The server does not react to chat. LANPilot may not know this version.")
                    )
                answers = []
                for command in commands:
                    visit.texts.clear()
                    visit.send(CHAT, chat_body(visit.slot, "/" + command.strip()))
                    if not await self._mark(visit):
                        raise ServerUnreachableError(M("The server does not answer."))
                    answers.append(visit.texts.copy())
                return answers
            finally:
                await self._leave(visit)

    async def end(self, command: str) -> None:
        """Run a command that ends the server."""
        async with self._lock, self._open() as visit:
            await self._join(visit)
            try:
                if not await self._mark(visit):
                    raise ProtocolError(
                        M("The server does not react to chat. LANPilot may not know this version.")
                    )
                for _ in range(TRIES):
                    visit.send(CHAT, chat_body(visit.slot, "/" + command))
                    # The server takes leave of everybody and then saves the world.
                    with contextlib.suppress(ServerUnreachableError):
                        if await visit.wait_for((DISCONNECT,)) is None:
                            continue
                    return
                raise ServerUnreachableError(M("The server does not answer."))
            finally:
                self._left = time.monotonic()

    @contextlib.asynccontextmanager
    async def _open(self) -> AsyncIterator[_Visit]:
        loop = asyncio.get_running_loop()
        try:
            transport, inbox = await loop.create_datagram_endpoint(
                _Inbox, remote_addr=self._address
            )
        except OSError as exc:
            raise ServerUnreachableError(M("The server's address cannot be reached.")) from exc
        try:
            yield _Visit(inbox, transport, self._seconds)
        finally:
            transport.close()

    @staticmethod
    async def _status(visit: _Visit) -> Status:
        _, body = await visit.ask(STATUS_REQUEST, STATUS_QUESTION, (STATUS,))
        return parse_status(body)

    async def _join(self, visit: _Visit) -> None:
        # The server takes only its own version and its own mods; the status tells both.
        status = await self._status(visit)
        body = connect_body(self._owner, status.mods, self._password, status.version)
        try:
            number, answer = await visit.ask(
                CONNECT, body, (APPROVED, DISCONNECT, MODS_MISMATCH, PASSWORD_NEEDED)
            )
        except BaseException:
            self._left = time.monotonic()
            raise
        if number == PASSWORD_NEEDED:
            self._refuse(M("The server has a password for players. LANPilot needs it as well."))
        if number == MODS_MISMATCH:
            raise ProtocolError(M("The server refused LANPilot because of its mods."))
        data = Reader(answer)
        try:
            if number == DISCONNECT:
                data.take(1)
                self._turned_away(data.number("B"))
            data.take(8)
            visit.slot = data.number("B")
            data.take(1 + 8)
            outside_characters, new = data.flag(), data.flag()
            level = data.number("B") if new or not outside_characters else -1
        except _MalformedError:
            await self._leave(visit)
            raise ProtocolError(M("The server's answer could not be read.")) from None
        if not new:
            await self._leave(visit)
            self._refuse(
                M(
                    "The owner number belongs to somebody who plays on this server. LANPilot "
                    "needs a number of its own."
                )
            )
        if level < OWNER:
            await self._leave(visit)
            self._refuse(
                M(
                    "The server does not know this number as its owner. It has to be the one "
                    "behind -owner on the server's command line."
                )
            )

    def _refuse(self, message: str) -> None:
        self._refused = message
        raise AuthenticationError(message)

    def _turned_away(self, code: int) -> None:
        if code == WRONG_PASSWORD:
            self._refuse(M("The server refused the password for players."))
        if code == BANNED:
            raise CommandRejectedError(M("The owner number is banned on this server."))
        if code == ALREADY_PLAYING:
            raise CommandRejectedError(
                M(
                    "Somebody is on the server with the owner number. If it was LANPilot, the "
                    "server lets go of it after about half a minute."
                )
            )
        if code == FULL:
            raise CommandRejectedError(
                M(
                    "The server is full. LANPilot needs a free place for a moment; give the "
                    "server one more than you have players."
                )
            )
        raise CommandRejectedError(
            M("The server refused the connection (reason {code}).", code=code)
        )

    async def _mark(self, visit: _Visit) -> bool:
        """Ask something whose answer repeats a word nobody can guess, and gather what the server
        says until then. ``help`` changes nothing, every version has it, and unlike an unknown
        command it does not make the server forget that it asked for a confirmation."""
        word = f"lanpilot-{secrets.token_hex(6)}"
        for _ in range(TRIES):
            visit.send(CHAT, chat_body(visit.slot, f"/help {word}"))
            while found := await visit.wait_for((CHAT, DISCONNECT, NEW_SESSION)):
                number, body = found
                if number == CHAT:
                    text = _said_by_server(body)
                    if text is None:
                        continue
                    if word in text:
                        return True
                    if len(visit.texts) < MAX_MESSAGES:
                        visit.texts.append(text[:MAX_TEXT])
                elif number == NEW_SESSION or _is_about(body, visit.slot):
                    visit.slot = -1
                    raise ServerUnreachableError(M("The server ended the connection."))
        return False

    async def _leave(self, visit: _Visit) -> None:
        """Say goodbye until the server has understood. Otherwise it keeps the place for half a
        minute."""
        if visit.slot < 0:
            self._left = time.monotonic()
            return
        body = Writer().pack("BB", visit.slot, LEAVING).block(Writer().text("").data).data
        try:
            with contextlib.suppress(ServerUnreachableError):
                for _ in range(TRIES):
                    visit.send(DISCONNECT, bytes(body))
                    while found := await visit.wait_for((DISCONNECT, NEW_SESSION)):
                        if found[0] == NEW_SESSION or _is_about(found[1], visit.slot):
                            return
        finally:
            self._left = time.monotonic()


def _is_about(body: bytes, slot: int) -> bool:
    """Whether a goodbye is meant for the visitor in this slot; everybody is told all of them."""
    return body[:1] in (bytes((slot,)), b"\xff", b"\xfe")


def _said_by_server(body: bytes) -> str | None:
    """The text of a chat message, without colours; ``None`` for one of a player."""
    data = Reader(body)
    try:
        if data.number("B") != EVERYBODY:
            return None
        return COLOUR.sub("", read_text(Reader(data.block())))
    except _MalformedError:
        return None
