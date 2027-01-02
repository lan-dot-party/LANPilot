"""The game connection of Luanti, formerly Minetest (UDP), as far as an administrator needs it to
type commands.

Measured packet by packet in docs/protocols/luanti.md. What to know:

* There is no remote console. Who joins under a name with the right privileges may run the server's
  commands in the chat, and is the only one who gets the answers. Names have a password, which is
  checked with SRP-6a (RFC 5054, SHA-256, 2048 bits) and never sent. What follows is not encrypted.
* **Joining is announced to all players**, and the visitor is a figure in the world. So LANPilot
  joins once and stays, instead of coming back with every question.
* Everything that matters is sent reliably, numbered per channel, and repeated until it is
  acknowledged. LANPilot sends all of its packets on one channel, so that the server reads them in
  the order they were sent.
* A chat line gets any number of answers, none included. LANPilot therefore puts a mark in front of
  it and one behind it: it "leaves" a channel for mods that does not exist, and the server answers
  with the name of that channel. That changes nothing and, unlike a chat line, is not counted.
* A player may send five chat lines at once and then one in a second. A line too many is not
  executed, and the server says so; LANPilot then sends it again.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
import secrets
import socket
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import cast

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.core.discovery import clean_text
from lanpilot.i18n import M

GAME_PORT = 30000
MAGIC = 0x4F457403
SERVER = 1  # the server's number as the sender of a packet; 0: has none yet
FIRST_NUMBER = 65500  # of the reliable packets on each channel

# What a datagram carries.
CONTROL, ORIGINAL, SPLIT, RELIABLE = range(4)
ACKNOWLEDGE, SET_PEER, PING, GOODBYE = range(4)

# Messages to the server ...
INIT, INIT2, LEAVE_CHANNEL, CHAT, READY = 0x02, 0x11, 0x18, 0x32, 0x43
FIRST_SRP, SRP_A, SRP_M = 0x50, 0x51, 0x52
# ... and from it. All others are dropped unread.
HELLO, ACCEPTED, DENIED, SAID, PRIVILEGES = 0x02, 0x03, 0x0A, 0x2F, 0x41
PLAYERS, CHANNEL_SIGNAL, SRP_SALT_B = 0x56, 0x58, 0x60
WANTED = (HELLO, ACCEPTED, DENIED, SAID, PRIVILEGES, PLAYERS, CHANNEL_SIGNAL, SRP_SALT_B)

NUMBER_GIVEN = 0  # not the server's message, but Link's

# The versions of the protocol LANPilot knows: 5.0 to 5.18.
OLDEST_PROTOCOL, NEWEST_PROTOCOL = 37, 54
ANY_FORMAT = 255  # of map data, which LANPilot does not read

# How a name may be checked, as bits.
OLD_PASSWORD, WITH_SRP, NEW_NAME = 1, 2, 4

# Why the server turns somebody away.
WRONG_PASSWORD, WRONG_VERSION, FULL, ALREADY_THERE, OWN_TEXT, SHUTDOWN = 0, 3, 6, 8, 10, 11

NOT_A_MEMBER = 3  # the signal that answers a mark
LISTED, JOINED, LEFT = range(3)  # kinds of a list of players
SYSTEM = 3  # the kind of chat line with which the server refuses one
TOO_MANY = "You cannot send more messages"

CHANNEL = 0  # the one LANPilot sends on
WINDOW = 0x8000
PIECE_BYTES = 480
RESEND_SECONDS = 0.5
TICK_SECONDS = 0.1
PING_SECONDS = 5.0
SILENT_SECONDS = 20.0  # the server sends something at least every five
MAX_WAITING = 4096  # reliable packets that arrived too early, per channel
MAX_MESSAGE_BYTES = 1024 * 1024
MAX_LINES = 2000
MAX_PLAYERS = 2000
MAX_LINE_LENGTH = 480  # the server's own limit is 500 characters
PATIENCE = 5  # how often a line is sent again that was one too many
PAUSE_SECONDS = 1.2
AGAIN_SECONDS = 1.0  # after which the server has let go of a player who left

# A colour, or where a text to be translated or one of its values begins or ends:
# ``ESC(T@origin)Kicked ESCFben ESCE.ESCE``, without the spaces.
ESCAPE = re.compile(r"\x1b(?:\([^)]*\)|.)", re.DOTALL)


class _MalformedError(Exception):
    """The data ends too early or does not make sense."""


class _TooSoonError(Exception):
    """The server has not quite let go of LANPilot's last visit, and ended this one."""


class Reader:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._at = 0

    def take(self, length: int) -> bytes:
        if length > len(self._data) - self._at:
            raise _MalformedError
        self._at += length
        return self._data[self._at - length : self._at]

    def number(self, form: str) -> int:
        return int(struct.unpack(">" + form, self.take(struct.calcsize(form)))[0])

    def block(self) -> bytes:
        return self.take(self.number("H"))

    def text(self) -> str:
        return self.block().decode("utf-8", "replace")

    def wide_text(self) -> str:
        return self.take(2 * self.number("H")).decode("utf-16-be", "replace")


def block(data: bytes) -> bytes:
    return struct.pack(">H", len(data)) + data


def wide_text(text: str) -> bytes:
    raw = text.encode("utf-16-be", "replace")
    return struct.pack(">H", len(raw) // 2) + raw


def datagram(peer: int, channel: int, body: bytes) -> bytes:
    return struct.pack(">IHB", MAGIC, peer, channel) + body


#: Makes a server introduce itself: a reliable ping of somebody without a number.
KNOCK = datagram(0, CHANNEL, struct.pack(">BHBB", RELIABLE, FIRST_NUMBER, CONTROL, PING))


def peer_given(data: bytes) -> int | None:
    """The number a server gives to somebody who knocked; ``None`` for anything else."""
    if len(data) != 14 or struct.unpack_from(">IH", data) != (MAGIC, SERVER):
        return None
    kind, _, inner, control, number = struct.unpack_from(">BHBBH", data, 7)
    return number if (kind, inner, control) == (RELIABLE, CONTROL, SET_PEER) else None


def plain(text: str) -> str:
    """A line of the server as the game shows it, in English and without colours."""
    return ESCAPE.sub("", text)


# --- password ------------------------------------------------------------------------------

# The group of 2048 bits from RFC 5054, appendix A.
PRIME = int(
    "AC6BDB41324A9A9BF166DE5E1389582FAF72B6651987EE07FC3192943DB56050A37329CBB4A099ED"
    "8193E0757767A13DD52312AB4B03310DCD7F48A9DA04FD50E8083969EDB767B0CF6095179A163AB3"
    "661A05FBD5FAAAE82918A9962F0B93B855F97993EC975EEAA80D740ADBF4FF747359D041D5C33EA7"
    "1D281E446B14773BCA97B43A23FB801676BD207A436C6481F1D2B9078717461A5B9D32E688F87748"
    "544523B524B0D57D5EA77A2775D2ECFA032CFBDBF52FB3786160279004E57AE6AF874E7303CE5329"
    "9CCC041C7BC308D82A5698F3A8D0C38271AE35F8E9DBFBB694B5C803D89F7AE435DE236D525F5475"
    "9B65E372FCD68EF20FA7111F9E4AFF73",
    16,
)
GENERATOR = 2
PRIME_BYTES = 256


def digest(*parts: bytes) -> bytes:
    return hashlib.sha256(b"".join(parts)).digest()


def to_number(data: bytes) -> int:
    return int.from_bytes(data, "big")


def short(number: int) -> bytes:
    return number.to_bytes((number.bit_length() + 7) // 8, "big")


def long(number: int) -> bytes:
    return number.to_bytes(PRIME_BYTES, "big")


def _private_key(name: str, password: str, salt: bytes) -> int:
    # The name counts in small letters here, but as it is typed in the proof.
    return to_number(digest(salt, digest(name.lower().encode(), b":", password.encode())))


def verifier(name: str, password: str, salt: bytes) -> bytes:
    """What the server keeps of a password."""
    return short(pow(GENERATOR, _private_key(name, password, salt), PRIME))


MULTIPLIER = to_number(digest(long(PRIME), long(GENERATOR)))


def proof(name: str, salt: bytes, ours: int, theirs: int, shared: int) -> bytes:
    of_group = bytes(
        a ^ b for a, b in zip(digest(short(PRIME)), digest(short(GENERATOR)), strict=True)
    )
    return digest(
        of_group,
        digest(name.encode()),
        salt,
        short(ours),
        short(theirs),
        digest(short(shared)),
    )


class SrpClient:
    def __init__(self, name: str, password: str) -> None:
        self._name = name
        self._password = password
        self._secret = secrets.randbits(512)
        self._public = pow(GENERATOR, self._secret, PRIME)
        self.first = short(self._public)

    def answer(self, salt: bytes, challenge: bytes) -> bytes:
        theirs = to_number(challenge)
        mixed = to_number(digest(long(self._public), long(theirs % PRIME)))
        if theirs >= PRIME or theirs % PRIME == 0 or mixed == 0:
            raise ProtocolError(M("The server's answer to the login could not be read."))
        private = _private_key(self._name, self._password, salt)
        base = (theirs - MULTIPLIER * pow(GENERATOR, private, PRIME)) % PRIME
        shared = pow(base, self._secret + mixed * private, PRIME)
        return proof(self._name, salt, self._public, theirs, shared)


# --- reliable packets ----------------------------------------------------------------------


@dataclass
class _Outgoing:
    data: bytes
    sent: float


@dataclass
class _Incoming:
    """One channel from the server."""

    next: int = FIRST_NUMBER
    waiting: dict[int, bytes] = field(default_factory=dict)
    # The message that arrives in pieces: its number, how many there are, how many came, and the
    # data, or None if LANPilot has no use for it.
    split: int = -1
    count: int = 0
    came: int = 0
    data: bytearray | None = None


class Link(asyncio.DatagramProtocol):
    """Datagrams in, whole messages out. Serves LANPilot's side and the simulator's."""

    def __init__(
        self,
        receive: Callable[[int, bytes], None],
        ended: Callable[[], None],
        *,
        peer: int = 0,
        wanted: Callable[[int], bool] = WANTED.__contains__,
    ) -> None:
        self.peer = peer  # the number this side has as a sender
        self.open = True
        self.heard = time.monotonic()
        self._receive = receive
        self._ended = ended
        self._wanted = wanted
        self._send: Callable[[bytes], None] | None = None
        self._transport: asyncio.DatagramTransport | None = None
        self._channels = (_Incoming(), _Incoming(), _Incoming())
        self._outgoing: dict[int, _Outgoing] = {}
        self._next = FIRST_NUMBER
        self._next_split = FIRST_NUMBER
        self._pinged = self.heard
        self._timer: asyncio.TimerHandle | None = None

    # --- asyncio ---------------------------------------------------------------------------

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        # Before Python 3.12 asyncio's transport is not an instance of DatagramTransport.
        self._transport = cast(asyncio.DatagramTransport, transport)
        self.start(self._transport.sendto)

    def datagram_received(self, data: bytes, addr: object) -> None:
        self.feed(data)

    def error_received(self, exc: Exception) -> None:
        self.end()  # nothing listens on the port (any more)

    @property
    def address(self) -> str:
        return str(self._transport.get_extra_info("sockname")[0]) if self._transport else ""

    # --- life ------------------------------------------------------------------------------

    def start(self, send: Callable[[bytes], None]) -> None:
        self._send = send
        self._tick()

    def _tick(self) -> None:
        """Repeat what was not acknowledged, and show that LANPilot is still there."""
        now = time.monotonic()
        if now - self.heard > SILENT_SECONDS:
            self.end()
            return
        for number, packet in self._outgoing.items():
            if now - packet.sent >= RESEND_SECONDS:
                packet.sent = now
                self._reliable(number, packet.data)
        if self.peer and now - self._pinged >= PING_SECONDS:
            self._pinged = now
            self._put(CHANNEL, bytes((CONTROL, PING)))
        self._timer = asyncio.get_running_loop().call_later(TICK_SECONDS, self._tick)

    def goodbye(self) -> None:
        if self.open and self.peer:
            self._put(CHANNEL, bytes((CONTROL, GOODBYE)))
        self.end()

    def end(self) -> None:
        if not self.open:
            return
        self.open = False
        if self._timer is not None:
            self._timer.cancel()
        if self._transport is not None:
            self._transport.close()
        self._ended()

    # --- out -------------------------------------------------------------------------------

    def _put(self, channel: int, body: bytes) -> None:
        if self._send is not None:
            self._send(datagram(self.peer, channel, body))

    def _reliable(self, number: int, body: bytes) -> None:
        self._put(CHANNEL, struct.pack(">BH", RELIABLE, number) + body)

    def _queue(self, body: bytes) -> None:
        number, self._next = self._next, (self._next + 1) % 65536
        self._outgoing[number] = _Outgoing(body, time.monotonic())
        self._reliable(number, body)

    def knock(self) -> None:
        self._queue(bytes((CONTROL, PING)))

    def give(self, peer: int) -> None:
        """For the simulator: tell a visitor their number."""
        self._queue(struct.pack(">BBH", CONTROL, SET_PEER, peer))

    def send(self, message: int, body: bytes = b"") -> None:
        data = struct.pack(">H", message) + body
        if len(data) <= PIECE_BYTES:
            self._queue(bytes((ORIGINAL,)) + data)
            return
        split, self._next_split = self._next_split, (self._next_split + 1) % 65536
        pieces = [data[at : at + PIECE_BYTES] for at in range(0, len(data), PIECE_BYTES)]
        for index, piece in enumerate(pieces):
            self._queue(struct.pack(">BHHH", SPLIT, split, len(pieces), index) + piece)

    # --- in --------------------------------------------------------------------------------

    def feed(self, data: bytes) -> None:
        if not self.open or len(data) < 8:
            return
        magic, sender, channel = struct.unpack_from(">IHB", data)
        if (
            magic != MAGIC
            or channel >= len(self._channels)
            or (sender != SERVER) == (self.peer != SERVER)
        ):
            return
        self.heard = time.monotonic()
        body = data[7:]
        if body[0] == CONTROL:
            self._control(channel, body)
        elif body[0] == RELIABLE and len(body) > 3:
            self._arrived(channel, struct.unpack_from(">H", body, 1)[0], body[3:])
        # Everything else is unreliable: movements and sounds.

    def _control(self, channel: int, body: bytes) -> None:
        kind = body[1] if len(body) > 1 else -1
        if kind == ACKNOWLEDGE and len(body) >= 4 and channel == CHANNEL:
            self._outgoing.pop(struct.unpack_from(">H", body, 2)[0], None)
        elif kind == SET_PEER and len(body) >= 4 and not self.peer:
            self.peer = struct.unpack_from(">H", body, 2)[0]
            self._receive(NUMBER_GIVEN, b"")
        elif kind == GOODBYE:
            self.end()

    def _arrived(self, channel: int, number: int, body: bytes) -> None:
        state = self._channels[channel]
        ahead = (number - state.next) % 65536
        if ahead < WINDOW and number not in state.waiting:
            if len(state.waiting) >= MAX_WAITING and ahead:
                return  # without an acknowledgement it comes again
            state.waiting[number] = body
        if body[:2] == bytes((CONTROL, SET_PEER)):
            self._control(channel, body)  # the acknowledgement needs the number
        if self.peer:
            self._put(channel, struct.pack(">BBH", CONTROL, ACKNOWLEDGE, number))
        while self.open and (inner := state.waiting.pop(state.next, None)) is not None:
            state.next = (state.next + 1) % 65536
            if inner[0] == CONTROL:
                self._control(channel, inner)
            elif inner[0] == ORIGINAL:
                self._message(inner[1:])
            elif inner[0] == SPLIT and len(inner) > 7:
                self._piece(state, inner)

    def _message(self, data: bytes) -> None:
        if len(data) >= 2:
            message = struct.unpack_from(">H", data)[0]
            if self._wanted(message):
                self._receive(message, data[2:])

    def _piece(self, state: _Incoming, inner: bytes) -> None:
        """Reliable pieces arrive in order, so what LANPilot does not read (the descriptions of all
        blocks, several megabytes with some games) is never kept."""
        split, count, index = struct.unpack_from(">HHH", inner, 1)
        piece = inner[7:]
        if index == 0:
            state.split, state.count, state.came = split, count, 0
            known = len(piece) >= 2 and self._wanted(struct.unpack_from(">H", piece)[0])
            state.data = bytearray() if known else None
        if (split, count, index) != (state.split, state.count, state.came):
            state.data = None
            return
        state.came += 1
        if state.data is None:
            return
        state.data += piece
        if len(state.data) > MAX_MESSAGE_BYTES:
            state.data = None
        elif state.came == count:
            data, state.data = bytes(state.data), None
            self._message(data)


# --- a player called LANPilot --------------------------------------------------------------

MARK = -1  # in the list of lines: the answer to a mark

Key = tuple[str, int, str, str]  # address, port, name, password


class _Visit:
    """One stay on the server."""

    def __init__(self, key: Key) -> None:
        self.key = key
        self.lock = asyncio.Lock()  # for what reads the chat
        self.link = Link(self._receive, self._ended)
        self.players: list[str] = []
        self.privileges: frozenset[str] = frozenset()
        self.lines: list[tuple[int, str]] = []
        self.denied: tuple[int, str] | None = None
        self.accepted = False
        self._messages: dict[int, bytes] = {}
        self._changed = asyncio.Event()

    def _ended(self) -> None:
        if _VISITS.get(self.key) is self:
            del _VISITS[self.key]
        self._changed.set()

    def _receive(self, message: int, body: bytes) -> None:
        with contextlib.suppress(_MalformedError):
            self._read(message, Reader(body), body)
        self._changed.set()

    def _read(self, message: int, data: Reader, body: bytes) -> None:
        if message == SAID:
            data.number("B")
            kind = data.number("B")
            data.wide_text()  # the sender: always empty, the line has the name in it
            if len(self.lines) < MAX_LINES:
                self.lines.append((kind, plain(data.wide_text())))
        elif message == CHANNEL_SIGNAL:
            data.number("B")
            if len(self.lines) < 2 * MAX_LINES:
                self.lines.append((MARK, data.text()))
        elif message == PLAYERS:
            kind, count = data.number("B"), data.number("H")
            names = [data.text() for _ in range(count)]
            others = [name for name in self.players if name not in names]
            if kind == LISTED:
                self.players = names[:MAX_PLAYERS]
            elif kind == JOINED:
                self.players = (others + names)[:MAX_PLAYERS]
            elif kind == LEFT:
                self.players = others
        elif message == PRIVILEGES:
            self.privileges = frozenset(data.text() for _ in range(data.number("H")))
        elif message == DENIED:
            self.denied = (data.number("B"), plain(data.text()))
        else:
            self._messages[message] = body

    async def until(self, ready: Callable[[], bool], seconds: float) -> bool:
        """Wait for something the server sends; ``False`` if it does not come in time."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                while not ready():
                    if self.denied is not None or not self.link.open:
                        raise ServerUnreachableError(M("The server ended the connection."))
                    self._changed.clear()
                    await self._changed.wait()
                return True
        return False

    async def message(self, number: int, seconds: float) -> Reader:
        if not await self.until(lambda: number in self._messages, seconds):
            raise ServerUnreachableError(M("The server does not answer."))
        return Reader(self._messages.pop(number))

    def mark(self) -> str:
        word = f"lanpilot-{secrets.token_hex(6)}"
        self.link.send(LEAVE_CHANNEL, block(word.encode()))
        return word

    async def reach(self, word: str, seconds: float) -> None:
        if not await self.until(lambda: (MARK, word) in self.lines, seconds):
            raise ServerUnreachableError(M("The server does not answer."))

    def between(self, first: str, last: str) -> list[tuple[int, str]]:
        return self.lines[self.lines.index((MARK, first)) + 1 : self.lines.index((MARK, last))]


#: Where LANPilot is at the moment. The server takes a name only once, so whoever tests the
#: connection to a server that is being watched has to share the visit.
_VISITS: dict[Key, _Visit] = {}


class LuantiServer:
    """LANPilot's player, who joins when they are first needed and stays."""

    def __init__(
        self,
        host: str,
        port: int,
        name: str,
        password: str,
        *,
        seconds: float = 4.0,
        join_seconds: float = 12.0,
    ) -> None:
        self._key: Key = (host, port, name, password)
        self._name = name
        self._password = password
        self._seconds = seconds
        # The server first sends its whole game, which LANPilot receives but does not read.
        self._join_seconds = join_seconds
        self._visit: _Visit | None = None  # only one's own
        self._refused: str | None = None

    async def close(self) -> None:
        visit, self._visit = self._visit, None
        if visit is not None:
            visit.link.goodbye()

    async def players(self) -> list[str]:
        """The names of all players, without LANPilot's."""
        visit = await self._there()
        return [name for name in visit.players if name != self._name]

    async def privileges(self) -> frozenset[str]:
        return (await self._there()).privileges

    async def own_address(self) -> str:
        """The address of this computer towards the server."""
        return (await self._there()).link.address

    async def gone(self, name: str, seconds: float) -> bool:
        """Wait until a player has left."""
        visit = await self._there()
        return await visit.until(lambda: name not in visit.players, seconds)

    async def say(self, text: str) -> list[str]:
        """Send a chat line, a command if it begins with a slash, and return what was said until
        the server was done with it. That can include lines of players.

        Callers that build a command from parts must validate the parts.
        """
        if not text.strip() or not text.isprintable():
            raise CommandRejectedError(M("This cannot be sent to the server as one command."))
        if len(text.encode("utf-16-be", "replace")) > 2 * MAX_LINE_LENGTH:
            raise CommandRejectedError(M("The command is too long for the game's protocol."))
        visit = await self._there()
        for _ in range(PATIENCE):
            lines = await self._say(visit, text)
            if not any(kind == SYSTEM and line.startswith(TOO_MANY) for kind, line in lines):
                return [line for _, line in lines]
            await asyncio.sleep(PAUSE_SECONDS)
        raise CommandRejectedError(
            M("The server accepts no more chat lines at the moment. Try again in a few seconds.")
        )

    async def _say(self, visit: _Visit, text: str) -> list[tuple[int, str]]:
        async with visit.lock:
            visit.lines.clear()
            first = visit.mark()
            visit.link.send(CHAT, wide_text(text))
            last = visit.mark()
            await self._reach(visit, last)
            return visit.between(first, last)

    async def end(self, command: str) -> None:
        """Run a command that ends the server."""
        visit = await self._there()
        visit.link.send(CHAT, wide_text(command))
        with contextlib.suppress(ServerUnreachableError):
            if not await visit.until(lambda: False, self._seconds):
                raise CommandRejectedError(M("The server did not end."))
        visit.link.end()

    async def _reach(self, visit: _Visit, word: str) -> None:
        """Wait for the answer to a mark. LANPilot leaves only if the server was silent: one that
        is busy still acknowledges packets, and coming back is announced to everybody."""
        started = time.monotonic()
        try:
            await visit.reach(word, self._seconds)
        except ServerUnreachableError:
            if visit.denied is not None or visit.link.heard < started:
                visit.link.goodbye()
            raise

    async def _there(self) -> _Visit:
        """The visit, after the server has shown that it still answers."""
        visit = self._visit
        if visit is None or not visit.link.open:
            visit = _VISITS.get(self._key)
        if visit is not None:
            try:
                async with visit.lock:
                    visit.lines.clear()
                    await self._reach(visit, visit.mark())
                return visit
            except ServerUnreachableError:
                if visit.link.open:
                    raise
        # Not there yet, or the server was restarted, or LANPilot was thrown out.
        return await self._join()

    async def _join(self) -> _Visit:
        if self._refused is not None:
            raise AuthenticationError(self._refused)  # do not try again with every poll
        try:
            self._visit = await self._enter()
        except _TooSoonError:
            await asyncio.sleep(AGAIN_SECONDS)
            try:
                self._visit = await self._enter()
            except _TooSoonError:
                raise ServerUnreachableError(M("The server ended the connection.")) from None
        return self._visit

    async def _enter(self) -> _Visit:
        visit = _Visit(self._key)
        loop = asyncio.get_running_loop()
        try:
            await loop.create_datagram_endpoint(
                lambda: visit.link, remote_addr=self._key[:2], family=socket.AF_INET
            )
        except OSError as exc:
            raise ServerUnreachableError(M("The server's address cannot be reached.")) from exc
        try:
            await self._introduce(visit)
        except _MalformedError:
            visit.link.goodbye()
            raise ProtocolError(M("The server's answer could not be read.")) from None
        except ServerUnreachableError:
            ended = not visit.link.open
            visit.link.goodbye()
            if visit.denied is not None:
                self._turned_away(*visit.denied)
            if visit.accepted and ended:
                raise _TooSoonError from None
            raise
        except BaseException:
            visit.link.goodbye()
            raise
        _VISITS[self._key] = visit
        return visit

    async def _introduce(self, visit: _Visit) -> None:
        link = visit.link
        link.knock()
        try:
            await visit.message(NUMBER_GIVEN, self._seconds)
        except ServerUnreachableError:
            raise ServerUnreachableError(M("Nothing answers on the server's port.")) from None
        name = self._name.encode()
        link.send(
            INIT,
            struct.pack(">BHHH", ANY_FORMAT, 0, OLDEST_PROTOCOL, NEWEST_PROTOCOL) + block(name),
        )
        hello = await visit.message(HELLO, self._seconds)
        hello.take(5)
        ways = hello.number("I")
        if ways & WITH_SRP:
            login = SrpClient(self._name, self._password)
            link.send(SRP_A, block(login.first) + b"\x01")
            answer = await visit.message(SRP_SALT_B, self._seconds)
            link.send(SRP_M, block(login.answer(answer.block(), answer.block())))
        elif ways & NEW_NAME:
            # Nobody has used this name yet. Who comes first chooses the password.
            salt = secrets.token_bytes(16)
            known = verifier(self._name, self._password, salt)
            link.send(FIRST_SRP, block(salt) + block(known) + b"\x00")
        else:
            raise ProtocolError(
                M("The server wants a kind of login LANPilot does not know. Is it very old?")
            )
        await visit.message(ACCEPTED, self._seconds)
        visit.accepted = True
        link.send(INIT2, block(b""))
        # Version 0.0.0: this is not the game.
        link.send(READY, bytes(4) + block(b"LANPilot") + struct.pack(">H", 1))
        await visit.reach(visit.mark(), self._join_seconds)
        if self._name not in visit.players:
            raise ProtocolError(M("The server's list of players could not be read."))

    def _turned_away(self, reason: int, text: str) -> None:
        if reason == WRONG_PASSWORD:
            self._refused = M("The server refused the password of LANPilot's player.")
            raise AuthenticationError(self._refused)
        if reason == ALREADY_THERE:
            raise CommandRejectedError(
                M(
                    "Somebody is on the server under LANPilot's name. If it was LANPilot, the "
                    "server lets go of it after about half a minute."
                )
            )
        if reason == FULL:
            raise CommandRejectedError(
                M(
                    "The server is full. Only the player named in its setting name, and "
                    "players with the privilege server, may join all the same."
                )
            )
        if reason == WRONG_VERSION:
            raise ProtocolError(M("The server does not accept LANPilot's version of the protocol."))
        if said := clean_text(text, 200):
            raise CommandRejectedError(M("The server refused the connection: {text}", text=said))
        raise CommandRejectedError(
            M("The server refused the connection (reason {code}).", code=reason)
        )
