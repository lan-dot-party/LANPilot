"""The server side of the Unreal Engine 3 game connection, for tests.

:class:`Ue3Simulator` speaks what :mod:`lanpilot.core.transports.ue3net` speaks, the way a
real server was observed to (docs/games/toxikk.md): the challenge, the session id in front
of every packet, one acknowledgement per packet, reliable bunches that are repeated until
acknowledged, and no objects for a client that did not confirm every package. What happens
in the game is up to a subclass: :meth:`joined`, :meth:`called` and :meth:`left`.

``lose`` and ``shuffle`` make the network bad: ``lose`` is asked for every datagram (its
content, and whether it comes from the client), ``shuffle`` sends every second datagram
before the previous one.
"""

from __future__ import annotations

import asyncio
import socket
import struct
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from types import TracebackType
from typing import Self

from lanpilot.core.transports.ue3net import (
    ACTOR_TYPE,
    CHANNEL_TYPES,
    CHANNELS,
    CONTROL_TYPE,
    MAX_BUNCH_BITS,
    OBJECT_NUMBERS,
    PACKET_NUMBERS,
    SEQUENCES,
    BitReader,
    BitWriter,
    Dialect,
    Kind,
    Message,
    NetClass,
    checksum,
    nearest,
)

LOOPBACK = "127.0.0.1"
CHALLENGE = -0x5D9137DF  # negative: the text to sign has a signed number
Address = tuple[str, int]


@dataclass
class Visitor:
    """A client as the server sees it."""

    address: Address
    session: bytes = b"\0\0\0"
    signed: bool = False
    options: str = ""
    joined: bool = False
    confirmed: set[bytes] = field(default_factory=set)
    packet: int = 0
    sent: dict[int, int] = field(default_factory=dict)  # channel -> last sequence
    received: dict[int, int] = field(default_factory=dict)
    early: dict[tuple[int, int], tuple[bool, BitReader]] = field(default_factory=dict)
    # Packet number -> place of its bunch in the order of sending, and the bunch.
    unacknowledged: dict[int, tuple[int, BitWriter]] = field(default_factory=dict)
    waiting: deque[BitWriter] = field(default_factory=deque)
    place: int = 0

    def option(self, name: str) -> str:
        for part in self.options.split("?")[1:]:
            key, _, value = part.partition("=")
            if key.lower() == name.lower():
                return value
        return ""


class Ue3Simulator(asyncio.DatagramProtocol):
    def __init__(
        self, dialect: Dialect | None, packages: dict[str, bytes], *, level: str, game_class: str
    ) -> None:
        self.dialect = dialect
        self.packages = packages
        self.level = level
        self.game_class = game_class
        self.refusal: str | None = None  # answers a login with this reason
        self.silent = False
        self.lose: Callable[[bytes, bool], bool] = lambda _data, _incoming: False
        self.shuffle = False
        self.port = 0
        self.visitors: dict[Address, Visitor] = {}
        #: URL options of every login, in order.
        self.logins: list[str] = []
        self._transport: asyncio.DatagramTransport | None = None
        self._held: tuple[bytes, Address] | None = None
        self._ticker: asyncio.Task[None] | None = None

    # --- for subclasses ----------------------------------------------------------------

    def joined(self, visitor: Visitor) -> None: ...

    def called(self, visitor: Visitor, channel: int, data: BitReader) -> None: ...

    def left(self, visitor: Visitor) -> None: ...

    def open_object(self, visitor: Visitor, channel: int, number: int, fields: BitWriter) -> None:
        body = BitWriter().bit(False).below(number, OBJECT_NUMBERS)
        write_value(body, "vector", (0, 0, 0))
        self.send(visitor, channel, body.append(fields), opens=True)

    def update(self, visitor: Visitor, channel: int, fields: BitWriter) -> None:
        self.send(visitor, channel, fields)

    def close_object(self, visitor: Visitor, channel: int) -> None:
        self.send(visitor, channel, BitWriter(), closes=True)

    def end_visits(self) -> None:
        """What a server does before it loads another map."""
        for visitor in list(self.visitors.values()):
            self.send(visitor, 0, BitWriter().bits(Message.UNLOAD, 8).raw(bytes(16)))
            self.send(visitor, 0, BitWriter(), closes=True)
        self.visitors.clear()

    # --- lifecycle ---------------------------------------------------------------------

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.stop()

    async def start(self, port: int = 0) -> None:
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: self, local_addr=(LOOPBACK, port), family=socket.AF_INET
        )
        self._transport = transport
        self.port = int(transport.get_extra_info("sockname")[1])
        self._ticker = asyncio.create_task(self._repeat())

    def stop(self) -> None:
        if self._ticker is not None:
            self._ticker.cancel()
            self._ticker = None
        if self._transport is not None:
            self._transport.close()
            self._transport = None
        self.visitors.clear()

    # --- network -----------------------------------------------------------------------

    async def _repeat(self) -> None:
        """A real server sends something five times a second and repeats what got lost."""
        while True:
            await asyncio.sleep(0.05)
            for visitor in list(self.visitors.values()):
                for number, reliable in list(visitor.unacknowledged.items()):
                    if number < visitor.packet - 1:
                        del visitor.unacknowledged[number]
                        self._packet(visitor, reliable=reliable)
                self._packet(visitor)

    def _transmit(self, data: bytes, address: Address) -> None:
        if self._transport is None or self.lose(data, False):
            return
        if self.shuffle and self._held is None:
            self._held = (data, address)
            return
        self._transport.sendto(data, address)
        if self._held is not None:
            held, self._held = self._held, None
            self._transport.sendto(*held)

    def _packet(
        self,
        visitor: Visitor,
        acks: tuple[int, ...] = (),
        reliable: tuple[int, BitWriter] | None = None,
    ) -> None:
        writer = (
            BitWriter().raw(visitor.session).below(visitor.packet % PACKET_NUMBERS, PACKET_NUMBERS)
        )
        for ack in acks:
            writer.bit(True).below(ack, PACKET_NUMBERS)
        if reliable is not None:
            writer.bit(False).append(reliable[1])
            visitor.unacknowledged[visitor.packet] = reliable
        visitor.packet += 1
        self._transmit(writer.bit(True).to_bytes(), visitor.address)

    def send(
        self,
        visitor: Visitor,
        channel: int,
        payload: BitWriter,
        *,
        opens: bool = False,
        closes: bool = False,
    ) -> None:
        sequence = visitor.sent.get(channel, 0) + 1
        visitor.sent[channel] = sequence
        bunch = BitWriter().bit(opens or closes)
        if opens or closes:
            bunch.bit(opens).bit(closes)
        bunch.bit(True).below(channel, CHANNELS).below(sequence % SEQUENCES, SEQUENCES)
        bunch.below(CONTROL_TYPE if channel == 0 else ACTOR_TYPE, CHANNEL_TYPES)
        bunch.below(payload.length, MAX_BUNCH_BITS).append(payload)
        visitor.waiting.append(bunch)
        self._send_waiting(visitor)

    def _send_waiting(self, visitor: Visitor) -> None:
        """The engine sends at most 128 reliable bunches past an unacknowledged one."""
        while visitor.waiting:
            places = [place for place, _ in visitor.unacknowledged.values()]
            if visitor.place - min(places, default=visitor.place) >= 100:
                return
            self._packet(visitor, reliable=(visitor.place, visitor.waiting.popleft()))
            visitor.place += 1

    def datagram_received(self, data: bytes, addr: tuple[str | int, int]) -> None:
        if self.silent or self.lose(data, True):
            return
        address = (str(addr[0]), int(addr[1]))
        visitor = self.visitors.get(address)
        if visitor is None:
            if data[:3] != b"\0\0\0":
                return  # late packets of a visitor who left
            visitor = self.visitors[address] = Visitor(address)
        value = int.from_bytes(data, "little")
        reader = BitReader(value, value.bit_length() - 1)
        assert len(data) <= 512, "packet too large for the engine"
        if reader.raw(3) != visitor.session:
            return
        number = reader.below(PACKET_NUMBERS)
        bunches = []
        while reader.left:
            if reader.bit():
                acknowledged = reader.below(PACKET_NUMBERS)
                for packet in [
                    p for p in visitor.unacknowledged if p % PACKET_NUMBERS == acknowledged
                ]:
                    del visitor.unacknowledged[packet]
                continue
            control = reader.bit()
            _opens, closes = (reader.bit(), reader.bit()) if control else (False, False)
            assert reader.bit(), "LANPilot sends reliable bunches only"
            channel, sequence = reader.below(CHANNELS), reader.below(SEQUENCES)
            assert reader.below(CHANNEL_TYPES) == (CONTROL_TYPE if channel == 0 else ACTOR_TYPE)
            length = reader.below(MAX_BUNCH_BITS)
            bunches.append((channel, sequence, closes, BitReader(reader.bits(length), length)))
        self._packet(visitor, acks=(number,))
        self._send_waiting(visitor)
        for channel, sequence, closes, body in bunches:
            last = visitor.received.get(channel, 0)
            place = nearest(sequence, last, SEQUENCES)
            if place > last:
                visitor.early[(channel, place)] = (closes, body)
            while (key := (channel, visitor.received.get(channel, 0) + 1)) in visitor.early:
                visitor.received[channel] = key[1]
                self._handle(visitor, channel, *visitor.early.pop(key))

    # --- handshake ---------------------------------------------------------------------

    def _handle(self, visitor: Visitor, channel: int, closes: bool, data: BitReader) -> None:
        if channel != 0:
            self.called(visitor, channel, data)
            return
        if closes:
            if self.visitors.pop(visitor.address, None) is not None and visitor.joined:
                self.left(visitor)
            return
        self._control(visitor, Message(data.bits(8)), data)

    def _control(self, visitor: Visitor, message: Message, data: BitReader) -> None:
        def answer(message: Message, body: BitWriter | None = None) -> None:
            self.send(visitor, 0, BitWriter().bits(message, 8).append(body or BitWriter()))

        if message is Message.HANDSHAKE_START:
            answer(Message.HANDSHAKE_CHALLENGE, BitWriter().int32(CHALLENGE))
            visitor.session = struct.pack(">i", CHALLENGE)[:3]
        elif message is Message.HANDSHAKE_RESPONSE:
            assert self.dialect is not None
            expected = checksum(self.dialect.handshake_text % CHALLENGE)
            if data.bits(32) == expected:
                visitor.signed = True
                answer(Message.HANDSHAKE_COMPLETE)
        elif not visitor.signed:
            return
        elif message is Message.HELLO:
            assert self.dialect is not None
            oldest, version, _auth = data.int32(), data.int32(), data.int32()
            game = b"".join(struct.pack(">I", data.bits(32)) for _ in range(4))
            if game != self.dialect.game_id.bytes:
                answer(
                    Message.FAILURE, BitWriter().string("Engine.Errors.ServerHostingDifferentGame")
                )
            elif oldest > self.dialect.engine_version or version < self.dialect.oldest_version:
                answer(Message.UPGRADE, BitWriter().int32(0).int32(0))
            else:
                answer(Message.CHALLENGE, BitWriter().int32(version).string("5D9137DF"))
        elif message is Message.LOGIN:
            data.string()
            visitor.options = data.string()
            self.logins.append(visitor.options)
            self._login(visitor, answer)
        elif message is Message.HAVE:
            visitor.confirmed.add(data.raw(16))
        elif message is Message.JOIN:
            visitor.joined = True
            # Without a confirmation of every package nothing is ever replicated.
            if visitor.confirmed >= set(self.packages.values()):
                self.joined(visitor)

    def _login(self, visitor: Visitor, answer: Callable[[Message, BitWriter], None]) -> None:
        if (refusal := self.refuses(visitor)) is not None:
            answer(Message.FAILURE, BitWriter().string(refusal))
            return
        for name, guid in self.packages.items():
            body = BitWriter().raw(guid).string(name).string("None").string("u")
            answer(Message.USES, body.int32(0x200001).int32(1).string("").bits(0, 8))
        download = BitWriter().string("Engine.ChannelDownload").string("Enabled").int32(0)
        answer(Message.DOWNLOAD, download)
        answer(Message.WELCOME, BitWriter().string(self.level).string(self.game_class).string(""))

    def refuses(self, visitor: Visitor) -> str | None:
        return self.refusal


def write_value(writer: BitWriter, kind: Kind, value: object) -> BitWriter:
    """The counterpart of ``ue3net.read_value``, for the kinds the simulators need."""
    match kind, value:
        case "bool", bool(flag):
            writer.bit(flag)
        case "byte", int(number):
            writer.bits(number, 8)
        case "int", int(number):
            writer.int32(number)
        case "float", (float() | int()) as number:
            writer.raw(struct.pack("<f", number))
        case "string", str(text):
            writer.string(text)
        case "object", int(channel):  # a replicated object
            writer.bit(True).below(channel, CHANNELS)
        case "name", int(number):
            writer.bit(True).below(number, 0x400)
        case "name", str(text):
            writer.bit(False).string(text).int32(0)
        case "vector", (int(x), int(y), int(z)):
            size = max(1, max(map(abs, (x, y, z))).bit_length())
            writer.below(size, 20)
            for part in (x, y, z):
                writer.below(part + (1 << (size + 1)), 1 << (size + 2))
        case "rotator", _:
            writer.bit(False).bit(False).bit(False)
        case ("bits", int(count)), int(number):
            writer.bits(number, count)
        case ("struct", tuple(kinds)), tuple(members):
            for member_kind, member in zip(kinds, members, strict=True):
                write_value(writer, member_kind, member)
        case ("list", int(count), (str() | tuple()) as item), tuple(items):
            assert len(items) == count
            for entry in items:
                write_value(writer, item, entry)
        case _:
            raise AssertionError(f"cannot write {value!r} as {kind!r}")
    return writer


def write_property(writer: BitWriter, net_class: NetClass, name: str, value: object) -> BitWriter:
    number = net_class.number(name)
    kind = net_class.fields[number].kind
    assert kind is not None
    return write_value(writer.below(number, len(net_class.fields)), kind, value)


def write_function(
    writer: BitWriter, net_class: NetClass, function: str | int, *arguments: object
) -> BitWriter:
    """A call of a client function, by name or number; ``None`` leaves a parameter out."""
    number = function if isinstance(function, int) else net_class.number(function)
    parameters = net_class.fields[number].parameters
    assert parameters is not None
    writer.below(number, len(net_class.fields))
    for kind, argument in zip(parameters, arguments, strict=True):
        if kind == "bool":
            writer.bit(bool(argument))
        else:
            writer.bit(argument is not None)
            if argument is not None:
                write_value(writer, kind, argument)
    return writer
