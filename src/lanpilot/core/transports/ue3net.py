"""The game connection of Unreal Engine 3 servers, as far as a spectator needs it.

Some Unreal Engine 3 games have no remote control besides the connection of the game client
itself: an administrator joins, logs in and calls functions of the player's controller on
the server. This module speaks that connection. It knows no game: the identity of the game
comes in as a :class:`Dialect`, and the numbers of classes, properties and functions belong
to the adapter. Measured against a TOXIKK server (docs/games/toxikk.md).

* **Packets** are UDP datagrams of at most 512 bytes, read bit by bit, least significant bit
  first. Each has a three-byte session id, a 14-bit packet number, and then
  acknowledgements and *bunches*; the last set bit marks the end.
* **Bunches** belong to one of 2048 channels. Reliable ones carry a sequence number per
  channel and are repeated until the packet they travelled in is acknowledged. Channel 0 is
  the control channel (messages of the handshake), the others each stand for one object the
  server replicates to the client.
* **Handshake**: the client proves that it receives at its address (challenge and checksum),
  states engine version and game id, logs in with URL options (``?Name=…``) and confirms
  every package the server uses. Without those confirmations the server accepts the client
  but never replicates anything to it.

Everything received is untrusted: sizes, counts and buffers are bounded, datagrams that make
no sense are dropped, and a server that keeps sending nonsense ends the connection.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import struct
import uuid
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import IntEnum
from typing import cast

from lanpilot.core.adapters import (
    AdapterError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

MAX_PACKET_BYTES = 512
MAX_DATAGRAM_BYTES = 2048  # what is looked at; real servers stay below MAX_PACKET_BYTES
PACKET_NUMBERS = 0x4000
CHANNELS = 0x800
SEQUENCES = 0x400
CHANNEL_TYPES = 8
MAX_BUNCH_BITS = MAX_PACKET_BYTES * 8
OBJECT_NUMBERS = 1 << 31
HARDCODED_NAMES = 0x400
CONTROL_TYPE = 1
ACTOR_TYPE = 2
# What a bunch adds to its payload (with the bit that tells it from an acknowledgement),
# what a packet adds to its bunches, one acknowledgement.
BUNCH_HEADER_BITS = 41
PACKET_HEADER_BITS = 24 + 14 + 1
ACK_BITS = 15
MAX_PAYLOAD_BITS = MAX_BUNCH_BITS - PACKET_HEADER_BITS - BUNCH_HEADER_BITS

NET_SPEED = 10000  # bytes per second the server may send; the game's own default

TICK_SECONDS = 0.1
ACK_DELAY_SECONDS = 0.01
RESEND_SECONDS = 0.5
KEEP_ALIVE_SECONDS = 1.0
SILENCE_SECONDS = 6.0  # a server that is alive sends something five times a second
# Reliable bunches sent since the oldest one that is not acknowledged. The engine keeps at
# most 128 that wait for an earlier one, and sequence numbers repeat after 1024.
SEND_WINDOW = 100
MAX_WAITING_BUNCHES = 1024
MAX_EARLY_BUNCHES = 1024  # reliable bunches kept because an earlier one is missing
MAX_PACKAGES = 4096
MAX_NONSENSE = 50
# A client that leaves without a word keeps its place on the server for minutes, so the
# goodbye is repeated quickly until the server has it.
GOODBYE_SECONDS = 1.5
GOODBYE_RESEND_SECONDS = 0.15


class Message(IntEnum):
    """The messages of the control channel that matter here, by number."""

    HELLO = 0
    WELCOME = 1
    UPGRADE = 2
    CHALLENGE = 3
    NETSPEED = 4
    LOGIN = 5
    FAILURE = 6
    USES = 7
    HAVE = 8
    JOIN = 9
    DOWNLOAD = 11
    UNLOAD = 14
    HANDSHAKE_START = 26
    HANDSHAKE_CHALLENGE = 27
    HANDSHAKE_RESPONSE = 28
    HANDSHAKE_COMPLETE = 29


class BitWriter:
    """Appends values to a string of bits, least significant bit first."""

    def __init__(self) -> None:
        self.value = 0
        self.length = 0

    def bits(self, value: int, count: int) -> BitWriter:
        self.value |= (value & ((1 << count) - 1)) << self.length
        self.length += count
        return self

    def bit(self, value: bool) -> BitWriter:
        return self.bits(int(value), 1)

    def below(self, value: int, limit: int) -> BitWriter:
        """``value`` in as many bits as a number below ``limit`` needs. The engine leaves
        out a bit that could only make the number too large."""
        if not 0 <= value < limit:
            raise ValueError(f"{value} is not below {limit}")
        if limit & (limit - 1) == 0:  # a power of two: simply that many bits
            return self.bits(value, limit.bit_length() - 1)
        written, mask = 0, 1
        while written + mask < limit:
            if value & mask:
                written += mask
            self.bit(bool(value & mask))
            mask <<= 1
        return self

    def raw(self, data: bytes) -> BitWriter:
        return self.bits(int.from_bytes(data, "little"), len(data) * 8)

    def int32(self, value: int) -> BitWriter:
        return self.bits(value, 32)

    def string(self, text: str) -> BitWriter:
        """Length and characters with a final null; a negative length means UTF-16."""
        if not text:
            return self.int32(0)
        try:
            data = text.encode("latin-1") + b"\0"
            self.int32(len(data))
        except UnicodeEncodeError:
            data = text.encode("utf-16-le", errors="replace") + b"\0\0"
            self.int32(-(len(data) // 2))
        return self.raw(data)

    def append(self, other: BitWriter) -> BitWriter:
        return self.bits(other.value, other.length)

    def to_bytes(self) -> bytes:
        return self.value.to_bytes((self.length + 7) // 8, "little")


class BitReader:
    """Reads what :class:`BitWriter` writes. Raises ``ProtocolError`` past the end."""

    def __init__(self, value: int, length: int) -> None:
        self._value = value
        self._length = length
        self._position = 0

    @classmethod
    def of(cls, writer: BitWriter) -> BitReader:
        return cls(writer.value, writer.length)

    @property
    def left(self) -> int:
        return self._length - self._position

    def bits(self, count: int) -> int:
        if count > self.left:
            raise ProtocolError(M("The server sent an incomplete message."))
        value = (self._value >> self._position) & ((1 << count) - 1)
        self._position += count
        return value

    def bit(self) -> bool:
        return bool(self.bits(1))

    def below(self, limit: int) -> int:
        if limit & (limit - 1) == 0:
            return self.bits(limit.bit_length() - 1)
        value, mask = 0, 1
        while value + mask < limit:
            if self.bit():
                value |= mask
            mask <<= 1
        return value

    def raw(self, count: int) -> bytes:
        return self.bits(count * 8).to_bytes(count, "little")

    def int32(self) -> int:
        value = self.bits(32)
        return value - (1 << 32) if value >> 31 else value

    def float32(self) -> float:
        (value,) = struct.unpack("<f", self.raw(4))
        return float(value)

    def string(self) -> str:
        length = self.int32()
        # Checked before anything of that size is read or allocated.
        if abs(length) * (8 if length >= 0 else 16) > self.left:
            raise ProtocolError(M("The server sent an incomplete message."))
        if length >= 0:
            return self.raw(length).decode("latin-1").split("\0", 1)[0]
        return self.raw(-length * 2).decode("utf-16-le", errors="replace").split("\0", 1)[0]


@dataclass(frozen=True)
class ObjectRef:
    """A reference to an object: a replicated one by its channel, a static one (for example
    a class's default object) by its number in the server's list of packages."""

    channel: int | None = None
    number: int | None = None


#: How a value is written. A name for a basic type, or a tuple:
#: ``("bits", n)`` a number of n bits, ``("struct", (kind, …))`` the members one after the
#: other, ``("list", n, kind)`` n values.
Kind = str | tuple[object, ...]


def read_object(reader: BitReader) -> ObjectRef:
    if reader.bit():
        channel = reader.below(CHANNELS)
        return ObjectRef(channel=channel or None)
    return ObjectRef(number=reader.below(OBJECT_NUMBERS))


def read_vector(reader: BitReader) -> tuple[int, int, int]:
    size = reader.below(20)
    bias, limit = 1 << (size + 1), 1 << (size + 2)
    x, y, z = (reader.below(limit) - bias for _ in range(3))
    return x, y, z


def read_value(reader: BitReader, kind: Kind) -> object:
    """One value of ``kind``. Values LANPilot has no use for are read too, because the ones
    behind them can only be found that way."""
    match kind:
        case "bool":
            return reader.bit()
        case "byte":
            return reader.bits(8)
        case "int":
            return reader.int32()
        case "float":
            return reader.float32()
        case "string":
            return reader.string()
        case "object":
            return read_object(reader)
        case "vector":
            return read_vector(reader)
        case "rotator":
            return tuple(reader.bits(8) << 8 if reader.bit() else 0 for _ in range(3))
        case "name":
            if reader.bit():
                return reader.below(HARDCODED_NAMES)
            return reader.string(), reader.int32()
        case ("bits", int(count)):
            return reader.bits(count)
        case ("struct", tuple(members)):
            return tuple(read_value(reader, member) for member in members)
        case ("list", int(count), (str() | tuple()) as item):
            return tuple(read_value(reader, item) for _ in range(count))
    raise ValueError(f"unknown kind {kind!r}")


@dataclass(frozen=True)
class NetField:
    """One field of a class: a property of a ``kind`` or a function with ``parameters``. A
    field without either is a function only clients call, so it never arrives."""

    name: str = ""
    kind: Kind | None = None
    parameters: tuple[Kind, ...] | None = None


@dataclass(frozen=True)
class NetClass:
    """A replicated class: its fields in the order of their numbers, and the place of its
    default object in its package."""

    name: str
    default_object: int
    fields: tuple[NetField, ...] = field(repr=False)

    def number(self, name: str) -> int:
        return next(index for index, item in enumerate(self.fields) if item.name == name)


def read_fields(reader: BitReader, net_class: NetClass) -> Iterator[tuple[str, object]]:
    """The property changes and function calls of a bunch, those with a name. A call yields
    the tuple of its parameters, ``None`` for one that has its default value. The server puts
    all calls of a moment into one bunch, so the others have to be read as well."""
    while reader.left:
        item = net_class.fields[reader.below(len(net_class.fields))]
        if item.kind is not None:
            # The elements of a static array are sent one by one, each with its index.
            many = isinstance(item.kind, tuple) and item.kind[0] == "list"
            if many:
                reader.bits(8)
            value = read_value(reader, item.kind[2] if many else item.kind)  # type: ignore[arg-type]
            if item.name:
                yield item.name, value
        elif item.parameters is not None:
            arguments = tuple(_read_parameter(reader, kind) for kind in item.parameters)
            if item.name:
                yield item.name, arguments
        else:
            raise ProtocolError(M("The server sent an incomplete message."))


def _read_parameter(reader: BitReader, kind: Kind) -> object:
    if kind == "bool":
        return reader.bit()
    return read_value(reader, kind) if reader.bit() else None


def write_call(net_class: NetClass, function: str, *arguments: str | bool) -> BitWriter:
    """The payload of a call to one of the server's functions."""
    writer = BitWriter().below(net_class.number(function), len(net_class.fields))
    for argument in arguments:
        writer.bit(bool(argument))
        if isinstance(argument, str) and argument:
            writer.string(argument)
    return writer


@dataclass(frozen=True)
class Dialect:
    """What a game's servers expect in the handshake."""

    game_id: uuid.UUID
    engine_version: int
    oldest_version: int
    #: The text whose checksum answers the challenge; ``%d`` stands for the challenge.
    handshake_text: str


@dataclass(frozen=True)
class Welcome:
    level: str
    game_class: str
    #: Name in lower case -> GUID of every package the server uses.
    packages: dict[str, bytes] = field(repr=False)


class JoinRefusedError(CommandRejectedError):
    """The server refused the login. ``reason`` is its own text, often the name of a
    localised message such as ``Engine.AccessControl.WrongPassword``."""

    def __init__(self, reason: str) -> None:
        self.reason = "".join(ch for ch in reason if ch.isprintable())[:200]
        super().__init__(M("The server refused the connection: {reason}", reason=self.reason))


def _checksum_table() -> list[int]:
    table = []
    for byte in range(256):
        value = byte << 24
        for _ in range(8):
            value = (value << 1) ^ (0x04C11DB7 if value & 0x80000000 else 0)
        table.append(value & 0xFFFFFFFF)
    return table


_CHECKSUMS = _checksum_table()


def checksum(text: str) -> int:
    """CRC-32 with the polynomial 04C11DB7, most significant bit first, over UTF-16."""
    value = 0xFFFFFFFF
    for byte in text.encode("utf-16-le"):
        value = ((value << 8) & 0xFFFFFFFF) ^ _CHECKSUMS[(value >> 24) ^ byte]
    return value ^ 0xFFFFFFFF


def nearest(value: int, reference: int, modulus: int) -> int:
    """The number that is ``value`` modulo ``modulus`` and closest to ``reference``."""
    half = modulus // 2
    return reference + (value - reference + half) % modulus - half


@dataclass(frozen=True)
class Bunch:
    channel: int
    opens: bool
    closes: bool
    reliable: bool
    sequence: int  # modulo SEQUENCES
    data: BitReader


class ChannelListener:
    """Receives what arrives on the channels of replicated objects, in order. A
    ``ProtocolError`` drops the bunch; too many of them end the connection."""

    def opened(self, channel: int, data: BitReader) -> None: ...

    def received(self, channel: int, data: BitReader) -> None: ...

    def closed(self, channel: int) -> None: ...


@dataclass
class _Sent:
    first: int  # place of the first bunch in the order of sending
    bunches: list[BitWriter]
    at: float


class Ue3Connection(asyncio.DatagramProtocol):
    """One connection to one server. ``connect()`` once, then ``call()`` as often as needed,
    ``close()`` at the end; a connection that ended cannot be used again. What Unreal
    Engine 4 does differently is in ``ue4net``."""

    packet_header_bits = PACKET_HEADER_BITS
    bunch_header_bits = BUNCH_HEADER_BITS
    ack_bits = ACK_BITS
    end_marks = 1

    def __init__(
        self,
        dialect: Dialect | None,
        listener: ChannelListener,
        *,
        timeout_seconds: float = 5.0,
        resend_seconds: float = RESEND_SECONDS,
        silence_seconds: float = SILENCE_SECONDS,
    ) -> None:
        self._dialect = dialect
        self._listener = listener
        self._timeout = timeout_seconds
        self._resend = resend_seconds
        self._silence = silence_seconds
        self._transport: asyncio.DatagramTransport | None = None
        self._welcome: asyncio.Future[Welcome] | None = None
        self._changed = asyncio.Event()  # set whenever something arrived
        self._error: AdapterError | None = None
        self._options = ""
        self._session = b"\0\0\0"
        # Sending: packet number, reliable sequence per channel, what waits and what is
        # on its way.
        self._packet = 0
        self._sent_sequence: dict[int, int] = {}
        self._waiting: deque[BitWriter] = deque()
        self._next = 0  # place of the first waiting bunch in the order of sending
        self._unacknowledged: dict[int, _Sent] = {}
        self._acks: list[int] = []
        # Receiving: last sequence per channel and bunches that came too early.
        self._received_sequence: dict[int, int] = {}
        self._early: dict[int, dict[int, Bunch]] = {}
        self._open: set[int] = set()
        self._packages: dict[str, bytes] = {}
        self._last_sent = 0.0
        self._last_received = 0.0
        self._nonsense = 0
        self._flush_timer: asyncio.Handle | None = None
        self._tick_timer: asyncio.TimerHandle | None = None

    # --- interface ---------------------------------------------------------------------

    @property
    def alive(self) -> bool:
        return self._transport is not None and self._error is None

    async def connect(
        self, host: str, port: int, options: str, *, source: str | None = None
    ) -> Welcome:
        """Join the server with the URL ``options`` (``?Name=…``). The caller validates what
        goes into them. ``source`` sets the local address (used to test bans and kicks)."""
        loop = asyncio.get_running_loop()
        self._options = options
        self._welcome = loop.create_future()
        try:
            await loop.create_datagram_endpoint(
                lambda: self,
                remote_addr=(host, port),
                local_addr=(source, 0) if source else None,
                family=socket.AF_INET,
            )
        except (OSError, UnicodeError) as exc:  # the latter: a name like "a..b"
            raise ServerUnreachableError(M("The game server's address cannot be used.")) from exc
        self._last_received = loop.time()
        self._tick()
        self._greet()
        try:
            async with asyncio.timeout(self._timeout):
                welcome = await self._welcome
        except TimeoutError as exc:
            await self.close()
            raise ServerUnreachableError(M("The game server did not answer.")) from exc
        except BaseException:
            await self.close()
            raise
        return welcome

    def _greet(self) -> None:
        # The byte is the client's platform: 0 is a PC.
        self._control(Message.HANDSHAKE_START, BitWriter().bits(0, 8), opens=True)

    def call(self, channel: int, payload: BitWriter) -> None:
        """Send ``payload`` reliably on the channel of a replicated object."""
        if payload.length > MAX_BUNCH_BITS - self.packet_header_bits - self.bunch_header_bits:
            raise CommandRejectedError(M("The command is too long for the game's protocol."))
        self._raise_if_dead()
        if channel not in self._open:
            raise ProtocolError(M("The server closed the object LANPilot wanted to use."))
        self._queue(channel, ACTOR_TYPE, payload)

    async def wait_for(self, condition: Callable[[], bool], seconds: float) -> bool:
        """Process what arrives until ``condition`` holds. ``False`` when the time is up;
        raises if the connection ends first."""
        try:
            async with asyncio.timeout(seconds):
                while not condition():
                    self._raise_if_dead()
                    self._changed.clear()
                    await self._changed.wait()
        except TimeoutError:
            return condition()
        return True

    async def flushed(self, seconds: float) -> bool:
        """Wait until the server has acknowledged everything that was sent."""
        return await self.wait_for(lambda: not self._waiting and not self._unacknowledged, seconds)

    async def close(self, patience: float = GOODBYE_SECONDS) -> None:
        """Say goodbye, so the server frees the place at once, and release the socket. Waits
        up to ``patience`` seconds for the server to have noticed."""
        if self.alive and self._received_sequence:  # else nobody answered yet
            self._resend = min(self._resend, GOODBYE_RESEND_SECONDS)
            self._queue(0, CONTROL_TYPE, BitWriter(), closes=True)
            with contextlib.suppress(AdapterError):
                await self.flushed(patience)
        self._drop()

    # --- asyncio -----------------------------------------------------------------------

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        # Python 3.11's selector transport does not derive from DatagramTransport.
        self._transport = cast(asyncio.DatagramTransport, transport)

    def connection_lost(self, exc: Exception | None) -> None:
        self._fail(ServerUnreachableError(M("The connection to the game server was closed.")))

    def error_received(self, exc: Exception) -> None:
        if isinstance(exc, ConnectionRefusedError):
            self._fail(ServerUnreachableError(M("Nothing answers on the game port.")))

    def datagram_received(self, data: bytes, addr: tuple[str | int, int]) -> None:
        if not self.alive:
            return
        try:
            self._read_packet(data)
        except ProtocolError:
            self._count_nonsense()
        self._changed.set()

    def _count_nonsense(self) -> None:
        self._nonsense += 1
        if self._nonsense > MAX_NONSENSE:
            self._fail(ProtocolError(M("The server sends data LANPilot does not understand.")))

    # --- receiving ---------------------------------------------------------------------

    def _read_packet(self, data: bytes) -> None:
        if not 3 < len(data) <= MAX_DATAGRAM_BYTES or not data[-1]:
            raise ProtocolError(M("The server sent a malformed packet."))
        value = int.from_bytes(data, "little")
        reader = BitReader(value, value.bit_length() - 1)  # without the end mark
        session = reader.raw(3)
        if any(session) and session != self._session:
            if any(self._session):
                raise ProtocolError(M("The server sent a malformed packet."))
            # The packet with the challenge, which tells the session id, was lost. From now
            # on the server reads only packets with that id, acknowledgements included.
            self._session = session
        number = reader.below(PACKET_NUMBERS)
        acknowledged: list[int] = []
        bunches: list[Bunch] = []
        while reader.left:
            if reader.bit():
                acknowledged.append(reader.below(PACKET_NUMBERS))
            else:
                bunches.append(self._read_bunch(reader))
        self._arrived(number, acknowledged)
        for bunch in bunches:
            self._accept(bunch)

    def _arrived(self, number: int, acknowledged: list[int]) -> None:
        """A packet could be read to its end: only then it counts."""
        self._last_received = asyncio.get_running_loop().time()
        for packet in acknowledged:
            self._unacknowledged.pop(packet, None)
        self._acks.append(number)
        if self._flush_timer is None:
            self._flush_timer = asyncio.get_running_loop().call_later(
                ACK_DELAY_SECONDS, self._flush
            )

    @staticmethod
    def _read_bunch(reader: BitReader) -> Bunch:
        control = reader.bit()
        opens = control and reader.bit()
        closes = control and reader.bit()
        reliable = reader.bit()
        channel = reader.below(CHANNELS)
        sequence = reader.below(SEQUENCES) if reliable else 0
        if reliable or opens:
            reader.below(CHANNEL_TYPES)
        length = reader.below(MAX_BUNCH_BITS)
        return Bunch(
            channel, opens, closes, reliable, sequence, BitReader(reader.bits(length), length)
        )

    def _accept(self, bunch: Bunch) -> None:
        if not bunch.reliable:
            self._deliver(bunch)
            return
        channel = bunch.channel
        last = self._received_sequence.get(channel, 0)
        sequence = nearest(bunch.sequence, last, SEQUENCES)
        if sequence <= last:
            return  # a repetition
        early = self._early.setdefault(channel, {})
        early[sequence] = bunch
        if sum(map(len, self._early.values())) > MAX_EARLY_BUNCHES:
            self._fail(ProtocolError(M("The server sends data LANPilot does not understand.")))
            return
        while (following := self._received_sequence.get(channel, 0) + 1) in early:
            self._received_sequence[channel] = following
            self._deliver(early.pop(following))
        if not early:
            self._early.pop(channel, None)

    def _deliver(self, bunch: Bunch) -> None:
        """Hand a bunch on. One that cannot be read is dropped alone: its packet is already
        acknowledged, so the server would never repeat the other bunches in it."""
        try:
            self._dispatch(bunch)
        except ProtocolError:
            self._count_nonsense()

    def _dispatch(self, bunch: Bunch) -> None:
        if not self.alive:
            return
        if bunch.channel == 0:
            self._read_control(bunch.data)
            if bunch.closes:
                self._fail(ServerUnreachableError(M("The server ended the connection.")))
            return
        try:
            if bunch.opens:
                self._open.add(bunch.channel)
                self._listener.opened(bunch.channel, bunch.data)
            elif bunch.channel in self._open and bunch.data.left:
                self._listener.received(bunch.channel, bunch.data)
        finally:
            if bunch.closes and bunch.channel in self._open:
                self._open.discard(bunch.channel)
                self._listener.closed(bunch.channel)

    def _read_control(self, reader: BitReader) -> None:
        while reader.left >= 8 and self.alive:
            message = reader.bits(8)
            match message:
                case Message.HANDSHAKE_CHALLENGE:
                    challenge = reader.int32()
                    # Every packet from now on starts with the upper three bytes.
                    self._session = struct.pack(">i", challenge)[:3]
                    answer = checksum(self._identity.handshake_text % challenge)
                    self._control(Message.HANDSHAKE_RESPONSE, BitWriter().int32(answer))
                case Message.HANDSHAKE_COMPLETE:
                    self._control(Message.HELLO, self._hello())
                case Message.UPGRADE:
                    self._fail(ProtocolError(M("The server runs another version of the game.")))
                case Message.CHALLENGE:
                    reader.int32()
                    reader.string()  # answered by nothing the server checks
                    self._control(Message.NETSPEED, BitWriter().int32(NET_SPEED))
                    login = BitWriter().string("0").string(self._options).bits(0, 64)
                    self._control(Message.LOGIN, login)
                case Message.FAILURE:
                    self._fail(JoinRefusedError(reader.string()))
                case Message.USES:
                    self._read_package(reader)
                case Message.DOWNLOAD:
                    reader.string()
                    reader.string()
                    reader.int32()
                case Message.WELCOME:
                    self._join(reader.string(), reader.string())
                    return
                case _:
                    # The length of other messages is unknown, so what follows cannot be
                    # read. The server sends them only when it changes the map or closes.
                    return

    @property
    def _identity(self) -> Dialect:
        assert self._dialect is not None  # noqa: S101 - only Unreal Engine 4 has none
        return self._dialect

    def _hello(self) -> BitWriter:
        dialect = self._identity
        writer = BitWriter().int32(dialect.oldest_version).int32(dialect.engine_version)
        writer.int32(0)  # no Steam authentication
        for word in struct.unpack(">4I", dialect.game_id.bytes):
            writer.int32(word)
        return writer

    def _read_package(self, reader: BitReader) -> None:
        guid = reader.raw(16)
        name = reader.string().lower()
        reader.string()  # package it was forced into
        reader.string()  # file extension
        reader.int32()  # flags
        generation = reader.int32()
        reader.string()  # folder
        reader.bits(8)
        if len(self._packages) >= MAX_PACKAGES:
            self._fail(ProtocolError(M("The server's answer is too long.")))
            return
        self._packages[name] = guid
        self._control(Message.HAVE, BitWriter().raw(guid).int32(generation))

    def _join(self, level: str, game_class: str) -> None:
        self._control(Message.JOIN, BitWriter())
        if self._welcome is not None and not self._welcome.done():
            self._welcome.set_result(Welcome(level, game_class, dict(self._packages)))

    # --- sending -----------------------------------------------------------------------

    def _control(self, message: Message, body: BitWriter, *, opens: bool = False) -> None:
        self._queue(0, CONTROL_TYPE, BitWriter().bits(message, 8).append(body), opens=opens)

    def _queue(
        self,
        channel: int,
        channel_type: int,
        payload: BitWriter,
        *,
        opens: bool = False,
        closes: bool = False,
    ) -> None:
        if len(self._waiting) >= MAX_WAITING_BUNCHES + MAX_PACKAGES:
            self._fail(ServerUnreachableError(M("The game server stopped answering.")))
            return
        sequence = self._sent_sequence.get(channel, 0) + 1
        self._sent_sequence[channel] = sequence
        bunch = self._header(channel, channel_type, sequence, opens, closes)
        self._waiting.append(bunch.below(payload.length, MAX_BUNCH_BITS).append(payload))
        if self._flush_timer is None:
            self._flush_timer = asyncio.get_running_loop().call_soon(self._flush)

    def _header(
        self, channel: int, channel_type: int, sequence: int, opens: bool, closes: bool
    ) -> BitWriter:
        """What a reliable bunch starts with, up to the length of its payload."""
        bunch = BitWriter().bit(opens or closes)
        if opens or closes:
            bunch.bit(opens).bit(closes)
        bunch.bit(True).below(channel, CHANNELS).below(sequence % SEQUENCES, SEQUENCES)
        return bunch.below(channel_type, CHANNEL_TYPES)

    def _may_send(self) -> bool:
        oldest = min((sent.first for sent in self._unacknowledged.values()), default=self._next)
        return bool(self._waiting) and self._next - oldest < SEND_WINDOW

    def _flush(self) -> None:
        """Send waiting acknowledgements and bunches, as many per packet as fit."""
        self._flush_timer = None
        while self.alive and (self._acks or self._may_send()):
            room = MAX_PACKET_BYTES * 8 - self.packet_header_bits
            count = min(len(self._acks), room // self.ack_bits)
            acks, self._acks = self._acks[:count], self._acks[count:]
            room -= count * self.ack_bits
            first, bunches = self._next, []
            while self._may_send() and self._waiting[0].length < room:
                bunches.append(self._waiting.popleft())
                self._next += 1
                room -= bunches[-1].length + 1
            now = asyncio.get_running_loop().time()
            self._send(acks, _Sent(first, bunches, now) if bunches else None)

    def _send(self, acks: list[int], sent: _Sent | None) -> None:
        if self._transport is None:
            return
        packet = self._packet_start(acks)
        if sent is not None:
            for bunch in sent.bunches:
                packet.bit(False).append(bunch)
            self._unacknowledged[self._packet] = sent
        self._packet = (self._packet + 1) % PACKET_NUMBERS
        self._last_sent = asyncio.get_running_loop().time()
        self._transport.sendto(packet.bits(-1, self.end_marks).to_bytes())

    def _packet_start(self, acks: list[int]) -> BitWriter:
        packet = BitWriter().raw(self._session).below(self._packet, PACKET_NUMBERS)
        for number in acks:
            packet.bit(True).below(number, PACKET_NUMBERS)
        return packet

    def _tick(self) -> None:
        """Repeat what was not acknowledged, keep the connection alive, notice its end."""
        self._tick_timer = None
        if not self.alive:
            return
        loop = asyncio.get_running_loop()
        now = loop.time()
        for number, sent in list(self._unacknowledged.items()):
            if now - sent.at >= self._resend:
                del self._unacknowledged[number]
                self._send([], _Sent(sent.first, sent.bunches, now))
        if now - self._last_received > self._silence:
            self._fail(ServerUnreachableError(M("The game server stopped answering.")))
            return
        self._flush()
        if now - self._last_sent >= KEEP_ALIVE_SECONDS:
            self._send([], None)
        self._tick_timer = loop.call_later(TICK_SECONDS, self._tick)

    # --- end ---------------------------------------------------------------------------

    def _raise_if_dead(self) -> None:
        if self._error is not None:
            raise self._error
        if self._transport is None:
            raise ServerUnreachableError(M("The connection to the game server was closed."))

    def _fail(self, error: AdapterError) -> None:
        if self._error is None:
            self._error = error
            if self._welcome is not None and not self._welcome.done():
                self._welcome.set_exception(error)
        self._changed.set()
        self._drop()

    def _drop(self) -> None:
        for timer in (self._flush_timer, self._tick_timer):
            if timer is not None:
                timer.cancel()
        self._flush_timer = self._tick_timer = None
        self._waiting.clear()
        self._unacknowledged.clear()
        self._early.clear()
        transport, self._transport = self._transport, None
        if transport is not None:
            transport.close()
