"""The server side of the Unreal Engine 4 game connection, for tests.

:class:`Ue4Simulator` speaks what :mod:`lanpilot.core.transports.ue4net` speaks, the way a real
server was observed to (docs/protocols/unreal-tournament-4.md): the cookie before anything
else, acknowledgements with two more values, bunches in parts, names that are told only once.
With ``beacon`` it is a beacon and not a game. Repetition and bad networks come from
:class:`Ue3Simulator`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from lanpilot.core.transports.ue3net import (
    ACTOR_TYPE,
    CHANNEL_TYPES,
    CONTROL_TYPE,
    MAX_BUNCH_BITS,
    PACKET_NUMBERS,
    SEQUENCES,
    BitReader,
    BitWriter,
    nearest,
)
from lanpilot.core.transports.ue4net import (
    CHANNELS,
    COOKIE_BITS,
    HAS_CHECKSUM,
    HAS_PATH,
    Message,
    write_packed,
)
from lanpilot.testing.ue3net import Address, Ue3Simulator, Visitor

COOKIE = 0x2_5A5A_5A5A_5A5A_5A5A_5A5A_5A5A_5A5A_5A5A_5A5A_5A5A_5A5B  # odd: marks the handshake
PART_BITS = 3000


@dataclass
class Visitor4(Visitor):
    names: set[int] = field(default_factory=set)  # objects whose names it knows
    version_told: bool = False


class Ue4Simulator(Ue3Simulator):
    def __init__(self, version: int, *, level: str = "", game_class: str = "", beacon: str = ""):
        super().__init__(None, {}, level=level, game_class=game_class)
        self.version = version
        self.beacon = beacon
        self.cookies = 0
        #: Put bunches with names into parts, as a real server always does.
        self.part_bits = PART_BITS

    # --- objects -----------------------------------------------------------------------

    def appear(
        self, visitor: Visitor, channel: int, number: int, kind: str, *blocks: BitWriter
    ) -> None:
        """Show a visitor the object ``number`` made from ``kind``, a name."""
        assert isinstance(visitor, Visitor4)
        origin = 2 * sum(kind.encode()) + 1  # odd: not a moving object
        package = 5
        names = None
        if origin not in visitor.names:
            visitor.names.update((origin, package))
            names = BitWriter().bit(False).int32(1)
            write_packed(names, origin).bits(HAS_PATH | HAS_CHECKSUM, 8)
            write_packed(names, package).bits(HAS_PATH, 8)
            write_packed(names, 0)
            names.string("/Script/Game").string(kind).int32(0x1234)
        body = BitWriter().bits(1, 16)  # objects that have to be known first: one
        write_packed(body, origin)
        write_packed(body, number)
        if number % 2 == 0:
            write_packed(body, origin)
            body.bit(True).below(3, 24)  # at a place
            for _ in range(3):
                body.below(17, 32)
            body.bit(True).bit(False).bit(True).bits(900, 16).bit(False).bits(0, 2)
        for block in blocks:
            body.append(block)
        self.send(visitor, channel, body, opens=True, names=names, mapped=True)

    def call(self, visitor: Visitor, channel: int, number: int, fields: int, *args: object) -> None:
        self.send(visitor, channel, calls((number, args), fields=fields))

    # --- network -----------------------------------------------------------------------

    def _packet(
        self,
        visitor: Visitor,
        acks: tuple[int, ...] = (),
        reliable: tuple[int, BitWriter] | None = None,
    ) -> None:
        writer = BitWriter().bit(False).below(visitor.packet % PACKET_NUMBERS, PACKET_NUMBERS)
        for ack in acks:
            writer.bit(True).below(ack, PACKET_NUMBERS).bit(True).bits(7, 8)
            write_packed(writer, 300)
        if reliable is not None:
            writer.bit(False).append(reliable[1])
            visitor.unacknowledged[visitor.packet] = reliable
        visitor.packet += 1
        self._transmit(writer.bits(3, 2).to_bytes(), visitor.address)

    def send(
        self,
        visitor: Visitor,
        channel: int,
        payload: BitWriter,
        *,
        opens: bool = False,
        closes: bool = False,
        names: BitWriter | None = None,
        mapped: bool = False,
    ) -> None:
        parts: list[tuple[BitWriter, bool]] = [] if names is None else [(names, True)]
        reader = BitReader.of(payload)
        while reader.left or not parts:
            size = min(reader.left, self.part_bits)
            parts.append((BitWriter().bits(reader.bits(size), size), False))
        for index, (part, exports) in enumerate(parts):
            first, last = index == 0, index == len(parts) - 1
            sequence = visitor.sent.get(channel, 0) + 1
            visitor.sent[channel] = sequence
            opening, closing = opens and first, closes and last
            bunch = BitWriter().bit(opening or closing)
            if opening or closing:
                bunch.bit(opening).bit(closing)
                if closing:
                    bunch.bit(False)
            bunch.bit(False).bit(True).below(channel, CHANNELS)
            bunch.bit(exports).bit(mapped and last).bit(len(parts) > 1)
            bunch.below(sequence % SEQUENCES, SEQUENCES)
            if len(parts) > 1:
                bunch.bit(first).bit(last)
            bunch.below(CONTROL_TYPE if channel == 0 else ACTOR_TYPE, CHANNEL_TYPES)
            bunch.below(part.length, MAX_BUNCH_BITS).append(part)
            visitor.waiting.append(bunch)
        self._send_waiting(visitor)

    def datagram_received(self, data: bytes, addr: tuple[str | int, int]) -> None:
        if self.silent or self.lose(data, True):
            return
        address: Address = (str(addr[0]), int(addr[1]))
        assert len(data) <= 512, "packet too large for the engine"
        value = int.from_bytes(data, "little")
        length = value.bit_length() - 1
        value &= (1 << length) - 1
        if value & 1:
            assert length == COOKIE_BITS
            if value != COOKIE:
                self.cookies += 1
                answer = BitWriter().bits(COOKIE, COOKIE_BITS).bit(True)
                self._transmit(answer.to_bytes(), address)
            else:
                self.visitors.setdefault(address, Visitor4(address))
            return
        visitor = self.visitors.get(address)
        if visitor is None:
            return
        value >>= 1
        reader = BitReader(value, value.bit_length() - 1)
        number = reader.below(PACKET_NUMBERS)
        bunches = []
        while reader.left:
            if reader.bit():
                acknowledged = reader.below(PACKET_NUMBERS)
                assert reader.bits(9) == 0
                for packet in [
                    p for p in visitor.unacknowledged if p % PACKET_NUMBERS == acknowledged
                ]:
                    del visitor.unacknowledged[packet]
                continue
            control = reader.bit()
            _opens, closes = (reader.bit(), reader.bit()) if control else (False, False)
            if closes:
                assert not reader.bit()
            assert not reader.bit() and reader.bit(), "LANPilot sends reliable bunches only"
            channel = reader.below(CHANNELS)
            assert reader.bits(3) == 0
            sequence = reader.below(SEQUENCES)
            assert reader.below(CHANNEL_TYPES) == (CONTROL_TYPE if channel == 0 else ACTOR_TYPE)
            size = reader.below(MAX_BUNCH_BITS)
            bunches.append((channel, sequence, closes, BitReader(reader.bits(size), size)))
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

    # --- control channel ---------------------------------------------------------------

    def _handle(self, visitor: Visitor, channel: int, closes: bool, data: BitReader) -> None:
        if channel == 0 and not closes:
            self._control4(visitor, Message(data.bits(8)), data)
        else:
            super()._handle(visitor, channel, closes, data)

    def _control4(self, visitor: Visitor, message: Message, data: BitReader) -> None:
        def answer(message: Message, body: BitWriter | None = None) -> None:
            self.send(visitor, 0, BitWriter().bits(message, 8).append(body or BitWriter()))

        match message:
            case Message.HELLO:
                assert data.bits(8) == 1
                if data.int32() != self.version:
                    answer(Message.UPGRADE, BitWriter().int32(self.version))
                elif self.beacon:
                    answer(Message.BEACON_WELCOME)
                else:
                    answer(Message.CHALLENGE, BitWriter().string("5D9137DF"))
            case Message.LOGIN:
                data.string()
                visitor.options = data.string()
                assert data.int32() == 0, "LANPilot never claims to have an account"
                self.logins.append(visitor.options)
                if (refusal := self.refuses(visitor)) is not None:
                    answer(Message.FAILURE, BitWriter().string(refusal))
                    return
                body = BitWriter().string(self.level).string(self.game_class)
                answer(Message.WELCOME, body.string(""))
            case Message.JOIN:
                visitor.joined = True
                self.joined(visitor)
            case Message.BEACON_JOIN:
                assert data.string() == self.beacon
                answer(Message.BEACON_ASSIGN, write_packed(BitWriter(), 4))
            case Message.BEACON_ACK:
                assert data.string() == self.beacon
                visitor.joined = True
                self.joined(visitor)

    def end_visits(self) -> None:
        for visitor in list(self.visitors.values()):
            self.send(visitor, 0, BitWriter(), closes=True)
        self.visitors.clear()


def calls(*items: tuple[int, tuple[object, ...]], fields: int) -> BitWriter:
    """A block with calls of an object's functions: number and arguments. ``None`` leaves an
    argument out, a ``BitWriter`` is taken as it is."""
    block = BitWriter()
    for number, arguments in items:
        parameters = BitWriter()
        for argument in arguments:
            match argument:
                case None:
                    parameters.bit(False)
                case bool(flag):
                    parameters.bit(flag)
                case str(text):
                    parameters.bit(True).string(text)
                case BitWriter():
                    parameters.append(argument)
                case _:
                    raise AssertionError(f"cannot write {argument!r}")
        write_packed(block.below(number, fields + 1), parameters.length).append(parameters)
    return write_packed(BitWriter().bit(False).bit(True), block.length).append(block)


def properties(values: dict[int, Callable[[BitWriter], object]]) -> BitWriter:
    """A block with changed properties: number -> what writes the value."""
    block = BitWriter().bit(False)
    for number, write in values.items():
        write(write_packed(block, number))
    write_packed(block, 0)
    return write_packed(BitWriter().bit(True).bit(True), block.length).append(block)
