"""The game connection of Unreal Engine 4 servers, as far as a visitor without the game needs it.

Some Unreal Engine 4 games have no remote control besides the connection of the game client
itself. This module speaks that connection and the smaller one to the engine's "beacons",
which answer questions without a visit to the game. It knows no game: names of classes and
the numbers of their functions belong to the adapter. Measured against the Linux server of
Unreal Tournament 4, engine version 4.15 (docs/protocols/unreal-tournament-4.md).

The engine is a descendant of Unreal Engine 3 and so is this connection: sequence numbers,
repetition and the order of sending come from :mod:`ue3net`. What is different:

* **Handshake.** The first packet is 25 bytes of almost nothing; the server answers with a
  cookie that has to be sent back. Only then does it keep anything about the visitor.
* **Packets** start with a bit that marks the handshake and end with two end marks, one of
  the connection and one of the layer below it. Acknowledgements carry two more values.
* **Bunches** larger than a packet are sent in parts. One can begin with the names of the
  objects it mentions, so a class is recognised by its name and not by a number.
* **Calls** name the function by its number in the class and carry their own length, so a
  call LANPilot does not know can be skipped.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from enum import IntEnum

from lanpilot.core.adapters import ProtocolError, ServerUnreachableError
from lanpilot.core.transports.ue3net import (
    CHANNEL_TYPES,
    MAX_BUNCH_BITS,
    MAX_DATAGRAM_BYTES,
    PACKET_NUMBERS,
    SEQUENCES,
    TICK_SECONDS,
    BitReader,
    BitWriter,
    Bunch,
    ChannelListener,
    JoinRefusedError,
    Ue3Connection,
    Welcome,
)
from lanpilot.i18n import M

CHANNELS = 10240
NET_SPEED = 30000  # bytes per second the server may send
COOKIE_BITS = 194  # mark, number of the secret, time, 20 bytes of checksum
HAS_PATH, HAS_CHECKSUM = 1, 4  # of an exported name
MAX_EXPORTS = 2048
MAX_OUTERS = 16
MAX_NAMES = 50_000
MAX_MESSAGE_BITS = 8 * 65536  # a bunch put together from its parts


class Message(IntEnum):
    """The messages of the control channel that matter here, by number."""

    HELLO = 0
    WELCOME = 1
    UPGRADE = 2
    CHALLENGE = 3
    NETSPEED = 4
    LOGIN = 5
    FAILURE = 6
    JOIN = 9
    BEACON_WELCOME = 25
    BEACON_JOIN = 26
    BEACON_ASSIGN = 27
    BEACON_ACK = 28


@dataclass(frozen=True)
class Part(Bunch):
    packet: int = 0
    exports: bool = False
    mapped: bool = False
    partial: bool = False
    first: bool = False
    last: bool = False


def write_packed(writer: BitWriter, value: int) -> BitWriter:
    """A number in groups of seven bits; the lowest bit of each byte tells of another one."""
    while True:
        rest = value >> 7
        writer.bits((value & 0x7F) << 1 | (rest > 0), 8)
        if not rest:
            return writer
        value = rest


def read_packed(reader: BitReader) -> int:
    value = 0
    for shift in range(0, 35, 7):
        byte = reader.bits(8)
        value |= (byte >> 1) << shift
        if not byte & 1:
            return value
    raise ProtocolError(M("The server sent an incomplete message."))


def _part(reader: BitReader, bits: int) -> BitReader:
    return BitReader(reader.bits(bits), bits)


def read_names(reader: BitReader, names: dict[int, str]) -> None:
    """Add the names a bunch exports to ``names``, by the number the server gave the object.
    It tells each name only once."""
    if reader.bit():  # a description of properties, sent only for recordings
        raise ProtocolError(M("The server sent an incomplete message."))
    count = reader.int32()
    if not 0 <= count <= MAX_EXPORTS:
        raise ProtocolError(M("The server sent an incomplete message."))
    for _ in range(count):
        _read_name(reader, names, 0)


def _read_name(reader: BitReader, names: dict[int, str], depth: int) -> None:
    if depth > MAX_OUTERS or len(names) > MAX_NAMES:
        raise ProtocolError(M("The server sent an incomplete message."))
    number = read_packed(reader)
    if not number:
        return
    flags = reader.bits(8)
    if flags & HAS_PATH:
        _read_name(reader, names, depth + 1)
        names[number] = reader.string()
        if flags & HAS_CHECKSUM:
            reader.bits(32)


@dataclass(frozen=True)
class Appearance:
    """An object that appeared on a channel."""

    number: int  # the server's number for it, which references to it carry
    #: What it was made from, e.g. ``Default__UTPlayerState``; a part of the map has its own
    #: name instead. Empty if the server never told the name.
    kind: str


def read_appearance(reader: BitReader, names: dict[int, str]) -> Appearance:
    """Reads past the place where the object is, up to its first properties."""
    number = read_packed(reader)
    if number & 1 or not number:  # odd: part of the map
        return Appearance(number, names.get(number, ""))
    kind = names.get(read_packed(reader), "")
    if reader.bit():
        _skip_vector(reader)  # place
    if reader.bit():
        for _ in range(3):  # direction
            if reader.bit():
                reader.bits(16)
    for _ in range(2):  # size, speed
        if reader.bit():
            _skip_vector(reader)
    return Appearance(number, kind)


def _skip_vector(reader: BitReader) -> None:
    limit = 1 << (reader.below(24) + 2)
    for _ in range(3):
        reader.below(limit)


def read_blocks(reader: BitReader) -> Iterator[tuple[bool, BitReader]]:
    """The blocks of a bunch about the object itself: whether one holds changed properties
    or calls, and its content. What follows about parts of the object is left out."""
    while reader.left:
        properties = reader.bit()
        if not reader.bit():
            return
        yield properties, _part(reader, read_packed(reader))


def read_calls(block: BitReader, fields: int) -> Iterator[tuple[int, BitReader]]:
    """Number and parameters of every call in a block for an object whose class has
    ``fields`` properties and functions."""
    while block.left:
        number = block.below(fields + 1)
        yield number, _part(block, read_packed(block))


def read_properties(block: BitReader, kinds: Mapping[int, str]) -> dict[int, object]:
    """The changed properties of a block, by number. They come in the order of their numbers
    and without their size, so everything behind one that is not in ``kinds`` is lost."""
    if block.bit():  # with checksums, which no released server sends
        raise ProtocolError(M("The server sent an incomplete message."))
    values: dict[int, object] = {}
    while block.left >= 8 and (number := read_packed(block)) in kinds:
        values[number] = _read_property(block, kinds[number])
    return values


def _read_property(reader: BitReader, kind: str) -> object:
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
        case "object":  # its number, 0 for none
            return read_packed(reader)
        case "name":
            if reader.bit():  # one of the engine's own, by number
                return read_packed(reader)
            text = reader.string()
            reader.int32()  # tells names with the same text apart
            return text
    raise ValueError(f"unknown kind {kind!r}")


def write_call(number: int, fields: int, *arguments: str | bool) -> BitWriter:
    """The payload of a call to one of the server's functions. A truth value is one bit;
    others follow a bit that tells whether they are sent at all."""
    parameters = BitWriter()
    for argument in arguments:
        parameters.bit(bool(argument))
        if isinstance(argument, str) and argument:
            parameters.string(argument)
    call = write_packed(BitWriter().below(number, fields + 1), parameters.length)
    call.append(parameters)
    return write_packed(BitWriter().bit(False).bit(True), call.length).append(call)


class ObjectListener(ChannelListener):
    """Receives what arrives on the channels of replicated objects, in order."""

    def appeared(self, channel: int, thing: Appearance, data: BitReader) -> None:
        """An object appeared; ``data`` holds its first blocks."""


class Ue4Connection(Ue3Connection):
    """One connection to one server: to the game, or to one of its beacons with ``beacon``
    (the name of the beacon's class). Use as :class:`Ue3Connection`."""

    packet_header_bits = 1 + 14 + 2
    bunch_header_bits = 49
    ack_bits = 24
    end_marks = 2

    def __init__(
        self,
        version: int,
        listener: ObjectListener,
        *,
        beacon: str = "",
        timeout_seconds: float = 5.0,
    ) -> None:
        super().__init__(None, listener, timeout_seconds=timeout_seconds)
        self._version = version
        self._objects = listener
        self._beacon = beacon
        self._cookie: int | None = None
        self._confirmed = False  # the server sent something after the handshake
        self._greeted = 0.0
        self._names: dict[int, str] = {}
        self._parts: dict[tuple[int, bool], tuple[Part, BitWriter, int]] = {}

    # --- handshake ---------------------------------------------------------------------

    def _greet(self) -> None:
        hello = BitWriter().bits(0, 8).bits(1, 8).int32(self._version)  # 1: little endian
        self._queue(0, 1, hello, opens=True)
        self._send_handshake()

    def _send_handshake(self) -> None:
        if self._transport is None:
            return
        self._greeted = asyncio.get_running_loop().time()
        body = 1 if self._cookie is None else self._cookie
        self._transport.sendto(BitWriter().bits(body, COOKIE_BITS).bit(True).to_bytes())

    def _may_send(self) -> bool:
        return self._cookie is not None and super()._may_send()

    def _tick(self) -> None:
        if self.alive and not self._confirmed:
            loop = asyncio.get_running_loop()
            if loop.time() - self._greeted >= self._resend and self._greeted:
                self._send_handshake()
            if self._cookie is None:  # nothing else to do yet
                self._tick_timer = loop.call_later(TICK_SECONDS, self._tick)
                return
        super()._tick()

    # --- receiving ---------------------------------------------------------------------

    def _read_packet(self, data: bytes) -> None:
        if not 2 < len(data) <= MAX_DATAGRAM_BYTES or not data[-1]:
            raise ProtocolError(M("The server sent a malformed packet."))
        value = int.from_bytes(data, "little")
        length = value.bit_length() - 1  # without the end mark of the lower layer
        if value & 1:
            if length == COOKIE_BITS and self._cookie is None:
                self._cookie = value & ((1 << COOKIE_BITS) - 1)
                self._send_handshake()
                self._flush()
            return
        if self._cookie is None:
            return
        value = (value & ((1 << length) - 1)) >> 1
        if not value:
            raise ProtocolError(M("The server sent a malformed packet."))
        reader = BitReader(value, value.bit_length() - 1)
        number = reader.below(PACKET_NUMBERS)
        acknowledged: list[int] = []
        bunches: list[Part] = []
        while reader.left:
            if reader.bit():
                acknowledged.append(reader.below(PACKET_NUMBERS))
                if reader.bit():
                    reader.bits(8)  # how long the server took to answer
                read_packed(reader)  # kilobytes per second it receives
            else:
                bunches.append(self._read_part(reader, number))
        self._confirmed = True
        self._arrived(number, acknowledged)
        for bunch in bunches:
            self._accept(bunch)

    @staticmethod
    def _read_part(reader: BitReader, packet: int) -> Part:
        control = reader.bit()
        opens = control and reader.bit()
        closes = control and reader.bit()
        if closes:
            reader.bit()  # dormant: the object goes on without news
        reader.bit()  # replication paused
        reliable = reader.bit()
        channel = reader.below(CHANNELS)
        exports, mapped, partial = reader.bit(), reader.bit(), reader.bit()
        sequence = reader.below(SEQUENCES) if reliable else 0
        first = partial and reader.bit()
        last = partial and reader.bit()
        if reliable or opens:
            reader.below(CHANNEL_TYPES)
        data = _part(reader, reader.below(MAX_BUNCH_BITS))
        return Part(
            channel, opens, closes, reliable, sequence, data,
            packet, exports, mapped, partial, first, last,
        )  # fmt: skip

    def _dispatch(self, bunch: Bunch) -> None:
        assert isinstance(bunch, Part)  # noqa: S101 - _read_packet makes no others
        if bunch.exports:  # every part brings its own names
            read_names(bunch.data, self._names)
        whole = self._whole(bunch) if bunch.partial else bunch
        if whole is None or not self.alive:
            return
        channel, data = whole.channel, whole.data
        if channel == 0:
            self._read_control(data)
            if whole.closes:
                self._fail(ServerUnreachableError(M("The server ended the connection.")))
            return
        try:
            if whole.mapped:
                for _ in range(data.bits(16)):
                    read_packed(data)
            if whole.opens:
                self._open.add(channel)
                self._objects.appeared(channel, read_appearance(data, self._names), data)
            elif channel in self._open and data.left:
                self._listener.received(channel, data)
        finally:
            if whole.closes and channel in self._open:
                self._open.discard(channel)
                self._listener.closed(channel)

    def _whole(self, part: Part) -> Part | None:
        """The bunch once its last part is here. Parts arrive in order: reliable ones because
        of their numbers, others only count if no packet is missing between them."""
        key = part.channel, part.reliable
        if part.first:
            self._parts[key] = part, BitWriter(), part.packet
        if key not in self._parts:
            return None
        first, payload, packet = self._parts.pop(key)
        # The mark of a list of objects at the beginning can be on any of the parts.
        first = replace(first, mapped=first.mapped or part.mapped)
        if not part.reliable and (part.packet - packet) % PACKET_NUMBERS > 1:
            return None
        size = part.data.left
        payload.bits(part.data.bits(size), size)
        if payload.length > MAX_MESSAGE_BITS:
            raise ProtocolError(M("The server's answer is too long."))
        if not part.last:
            self._parts[key] = first, payload, part.packet
            return None
        return replace(first, data=BitReader.of(payload), closes=first.closes or part.closes)

    def _read_control(self, reader: BitReader) -> None:
        while reader.left >= 8 and self.alive:
            message = reader.bits(8)
            match message:
                case Message.UPGRADE:
                    self._fail(ProtocolError(M("The server runs another version of the game.")))
                case Message.FAILURE:
                    self._fail(JoinRefusedError(reader.string()))
                case Message.CHALLENGE:
                    reader.string()  # answered by nothing the server checks
                    # No account: the length of its number is 0.
                    login = BitWriter().string("0").string(self._options).int32(0)
                    self._say(Message.LOGIN, login)
                case Message.WELCOME:
                    level, game_class = reader.string(), reader.string()
                    self._say(Message.NETSPEED, BitWriter().int32(NET_SPEED))
                    self._say(Message.JOIN, BitWriter())
                    self._welcomed(level, game_class)
                    return
                case Message.BEACON_WELCOME:
                    self._say(Message.NETSPEED, BitWriter().int32(NET_SPEED))
                    self._say(Message.BEACON_JOIN, BitWriter().string(self._beacon).int32(0))
                case Message.BEACON_ASSIGN:
                    read_packed(reader)
                    self._say(Message.BEACON_ACK, BitWriter().string(self._beacon))
                    self._welcomed("", self._beacon)
                case _:
                    return  # its length is unknown, so what follows cannot be read

    def _welcomed(self, level: str, game_class: str) -> None:
        if self._welcome is not None and not self._welcome.done():
            self._welcome.set_result(Welcome(level, game_class, {}))

    # --- sending -----------------------------------------------------------------------

    def _say(self, message: Message, body: BitWriter) -> None:
        self._queue(0, 1, BitWriter().bits(message, 8).append(body))

    def _header(
        self, channel: int, channel_type: int, sequence: int, opens: bool, closes: bool
    ) -> BitWriter:
        bunch = BitWriter().bit(opens or closes)
        if opens or closes:
            bunch.bit(opens).bit(closes)
            if closes:
                bunch.bit(False)
        bunch.bit(False).bit(True).below(channel, CHANNELS)
        bunch.bits(0, 3)  # no names, nothing that has to be known, not in parts
        return bunch.below(sequence % SEQUENCES, SEQUENCES).below(channel_type, CHANNEL_TYPES)

    def _packet_start(self, acks: list[int]) -> BitWriter:
        packet = BitWriter().bit(False).below(self._packet, PACKET_NUMBERS)
        for number in acks:
            packet.bit(True).below(number, PACKET_NUMBERS).bits(0, 9)
        return packet
