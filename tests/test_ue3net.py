"""The Unreal Engine 3 game connection: values, handshake, bad networks, bad servers."""

import asyncio
import bz2
import random
import socket
import struct
from collections.abc import AsyncIterator

import pytest

from lanpilot.core.adapters import (
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.core.transports import ue3net
from lanpilot.core.transports.ue3net import (
    MAX_PACKAGES,
    MAX_PAYLOAD_BITS,
    BitReader,
    BitWriter,
    ChannelListener,
    Kind,
    NetClass,
    NetField,
    ObjectRef,
    Ue3Connection,
    checksum,
    nearest,
    read_fields,
    read_value,
    write_call,
)
from lanpilot.games.toxikk.session import DIALECT
from lanpilot.testing.ue3net import Ue3Simulator, Visitor, write_function, write_value

THING = NetClass(
    "Thing",
    7,
    (
        NetField("size", "int"),
        NetField("", ("struct", ("vector", "rotator", "name", "float"))),
        NetField("marks", ("list", 4, "byte")),
        NetField("", parameters=("string", "bool")),
        NetField("Speak", parameters=("string", "bool", "int")),
        NetField(),
    ),
)


class Recorder(ChannelListener):
    def __init__(self) -> None:
        self.open: dict[int, BitReader] = {}
        self.data: list[tuple[int, int]] = []
        self.gone: list[int] = []
        self.fail = False

    def opened(self, channel: int, data: BitReader) -> None:
        self.open[channel] = data

    def received(self, channel: int, data: BitReader) -> None:
        if self.fail:
            raise ProtocolError("nonsense")
        self.data.append((channel, data.int32()))

    def closed(self, channel: int) -> None:
        self.gone.append(channel)


class World(Ue3Simulator):
    """Opens channel 5 and sends the numbers 0 to ``amount`` - 1 there."""

    amount = 0

    def joined(self, visitor: Visitor) -> None:
        self.calls: list[int] = []
        self.gone: list[Visitor] = []
        self.open_object(visitor, 5, 99, BitWriter())
        for number in range(self.amount):
            self.update(visitor, 5, BitWriter().int32(number))

    def called(self, visitor: Visitor, channel: int, data: BitReader) -> None:
        assert channel == 5
        self.calls.append(data.int32())

    def left(self, visitor: Visitor) -> None:
        self.gone.append(visitor)


PACKAGES = {f"package{number}": bytes([number]) * 16 for number in range(60)}


@pytest.fixture
async def world() -> AsyncIterator[World]:
    async with World(DIALECT, dict(PACKAGES), level="BL-Test", game_class="a.B") as simulator:
        yield simulator


def connection(listener: ChannelListener | None = None, **options: float) -> Ue3Connection:
    settings = {"timeout_seconds": 10.0, "resend_seconds": 0.1} | options
    return Ue3Connection(DIALECT, listener or Recorder(), **settings)


# --- values ------------------------------------------------------------------------------


def test_numbers_below_a_limit_use_no_bit_that_could_only_exceed_it() -> None:
    # 215 of 216: 128 + 64 = 192, then 32 would exceed the limit only for some values.
    for limit in (2, 8, 20, 29, 69, 216, 217, 0x4000):
        for value in {0, 1, limit // 2, limit - 2, limit - 1} - {-1}:
            writer = BitWriter().below(value, limit)
            assert writer.length <= (limit - 1).bit_length()
            reader = BitReader.of(writer)
            assert reader.below(limit) == value
            assert reader.left == 0
    with pytest.raises(ValueError, match="not below"):
        BitWriter().below(5, 5)


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        ("bool", True),
        ("byte", 200),
        ("int", -5),
        ("float", 1.5),
        ("string", "BL-Foundation"),
        ("string", "Grüße"),
        ("string", "Ω → 雪"),
        ("string", ""),
        ("name", 700),
        ("vector", (0, 0, 0)),
        ("vector", (-1200, 3, 40000)),
        (("bits", 3), 5),
        (("struct", ("int", ("list", 2, "string"))), (1, ("a", "b"))),
    ],
)
def test_values_survive_the_way_to_the_other_side(kind: Kind, value: object) -> None:
    writer = write_value(BitWriter().bits(1, 3), kind, value)  # not aligned to bytes
    reader = BitReader.of(writer)
    reader.bits(3)
    assert read_value(reader, kind) == value
    assert reader.left == 0


def test_references_name_a_channel_or_a_static_object() -> None:
    assert read_value(BitReader.of(BitWriter().bit(True).below(12, 0x800)), "object") == ObjectRef(
        channel=12
    )
    nothing = BitWriter().bit(True).below(0, 0x800)
    assert read_value(BitReader.of(nothing), "object") == ObjectRef()
    static = BitWriter().bit(False).below(59162, 1 << 31)
    assert read_value(BitReader.of(static), "object") == ObjectRef(number=59162)


def test_names_and_orientations_are_read() -> None:
    name = BitWriter().bit(False).string("Say").int32(0)
    assert read_value(BitReader.of(name), "name") == ("Say", 0)
    turned = BitWriter().bit(False).bit(True).bits(64, 8).bit(False)
    assert read_value(BitReader.of(turned), "rotator") == (0, 64 << 8, 0)
    with pytest.raises(ValueError, match="unknown kind"):
        read_value(BitReader.of(name), "colour")


@pytest.mark.parametrize("length", [2**31 - 1, -(2**31), 5000, -5000])
def test_a_string_longer_than_its_message_is_refused_before_it_is_read(length: int) -> None:
    with pytest.raises(ProtocolError):
        BitReader.of(BitWriter().int32(length).raw(b"abc")).string()


def test_all_changes_and_calls_of_a_bunch_are_read() -> None:
    writer = BitWriter().below(0, 6).int32(3)
    write_value(
        writer.below(1, 6),
        ("struct", ("vector", "rotator", "name", "float")),
        ((1, 2, 3), 0, 4, 0.5),
    )
    writer.below(2, 6).bits(3, 8).bits(77, 8)  # element 3 of the array
    write_function(writer, THING, 3, "unwanted", True)
    write_function(writer, THING, "Speak", "hello", False, None)
    assert list(read_fields(BitReader.of(writer), THING)) == [
        ("size", 3),
        ("marks", 77),
        ("Speak", ("hello", False, None)),
    ]


def test_a_call_only_clients_make_is_not_accepted_from_a_server() -> None:
    with pytest.raises(ProtocolError):
        list(read_fields(BitReader.of(BitWriter().below(5, 6)), THING))


def test_calls_mark_which_arguments_are_given() -> None:
    call = write_call(THING, "Speak", "hi", True, "")
    reader = BitReader.of(call)
    assert reader.below(6) == 4
    assert reader.bit()
    assert reader.string() == "hi"
    assert reader.bit()  # a yes-or-no value is the bit itself
    assert not reader.bit()  # empty: not sent
    assert reader.left == 0


def test_checksum_and_sequence_arithmetic() -> None:
    # bzip2 has the same checksum and writes it behind the start of its first block.
    text = DIALECT.handshake_text % -123456
    packed = bz2.compress(text.encode("utf-16-le"))
    assert checksum(text) == int.from_bytes(packed[10:14], "big")
    assert nearest(1, 1023, 1024) == 1025
    assert nearest(1023, 1024, 1024) == 1023
    assert nearest(5, 5, 1024) == 5


# --- joining -----------------------------------------------------------------------------


async def test_joining_confirms_every_package(world: World) -> None:
    listener = Recorder()
    visit = connection(listener)
    welcome = await visit.connect("127.0.0.1", world.port, "?Name=Test")
    assert (welcome.level, welcome.game_class) == ("BL-Test", "a.B")
    assert welcome.packages == PACKAGES
    assert await visit.wait_for(lambda: 5 in listener.open, 10)
    (visitor,) = world.visitors.values()
    assert visitor.confirmed == set(PACKAGES.values())
    assert world.logins == ["?Name=Test"]
    await visit.close()
    await visit.close()
    await asyncio.sleep(0.05)
    assert world.gone == [visitor]
    assert not visit.alive


async def test_a_refused_login_has_the_servers_reason(world: World) -> None:
    world.refusal = "Engine.AccessControl.WrongPassword\n"
    with pytest.raises(ue3net.JoinRefusedError) as refused:
        await connection().connect("127.0.0.1", world.port, "?Name=Test")
    assert refused.value.reason == "Engine.AccessControl.WrongPassword"


async def test_another_game_or_version_is_refused(world: World) -> None:
    world.dialect = ue3net.Dialect(
        world.dialect.game_id, 99999, 99998, world.dialect.handshake_text
    )
    with pytest.raises(ProtocolError, match="another version"):
        await connection().connect("127.0.0.1", world.port, "?Name=Test")


async def test_no_server_and_a_silent_server(world: World) -> None:
    world.silent = True
    with pytest.raises(ServerUnreachableError, match="did not answer"):
        await connection(timeout_seconds=0.2).connect("127.0.0.1", world.port, "?Name=Test")
    world.stop()
    with pytest.raises(ServerUnreachableError, match="Nothing answers"):
        await connection().connect("127.0.0.1", world.port, "?Name=Test")
    for host in ("no such host.invalid", "a..b"):
        with pytest.raises(ServerUnreachableError, match="address"):
            await connection().connect(host, 1, "?Name=Test")


async def test_a_server_that_names_packages_forever_is_left(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ue3net, "MAX_PACKAGES", 20)
    assert MAX_PACKAGES > 1000
    with pytest.raises(ProtocolError, match="too long"):
        await connection().connect("127.0.0.1", world.port, "?Name=Test")


async def test_a_cancelled_join_leaves_nothing_behind(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server would keep the place of a visitor who just vanishes for minutes."""
    started = asyncio.Event()
    monkeypatch.setattr(world, "_login", lambda visitor, answer: started.set())  # never answers
    visit = connection()
    task = asyncio.create_task(visit.connect("127.0.0.1", world.port, "?Name=Test"))
    await started.wait()
    assert world.visitors
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not visit.alive
    assert not world.visitors


async def test_the_goodbye_is_repeated_until_it_arrives(world: World) -> None:
    listener = Recorder()
    visit = connection(listener, resend_seconds=60.0)
    await visit.connect("127.0.0.1", world.port, "?Name=Test")
    await visit.wait_for(lambda: 5 in listener.open, 10)
    await visit.flushed(10)
    lost: list[bytes] = []

    def lose_two(data: bytes, incoming: bool) -> bool:
        if incoming and len(lost) < 2:
            lost.append(data)
            return True
        return False

    world.lose = lose_two
    await visit.close()
    assert len(lost) == 2
    assert not world.visitors


async def test_a_lost_packet_holds_back_the_ones_far_behind_it(world: World) -> None:
    """The engine drops a client that sends too far past a missing bunch."""
    listener = Recorder()
    visit = connection(listener, resend_seconds=3.0)
    await visit.connect("127.0.0.1", world.port, "?Name=Test")
    await visit.wait_for(lambda: 5 in listener.open, 10)
    await visit.flushed(10)
    lost: list[bytes] = []

    def lose_the_first_call(data: bytes, incoming: bool) -> bool:
        if incoming and not lost and len(data) > 12:  # more than acknowledgements
            lost.append(data)
            return True
        return False

    world.lose = lose_the_first_call
    visit.call(5, BitWriter().int32(0))
    await asyncio.sleep(0.05)
    for number in range(1, 700):
        visit.call(5, BitWriter().int32(number))
    (visitor,) = world.visitors.values()
    for _ in range(100):
        if len(visitor.early) > 50:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    assert world.calls == []
    assert 50 < len(visitor.early) < 128
    assert await visit.flushed(10)
    assert world.calls == list(range(700))
    await visit.close()


# --- an unreliable network ---------------------------------------------------------------


async def test_loss_reordering_and_repetition_change_nothing(world: World) -> None:
    chance = random.Random(7)  # noqa: S311 - reproducible, not secret
    world.lose = lambda _data, _incoming: chance.random() < 0.2
    world.shuffle = True
    world.amount = 1200  # more than one round of sequence numbers
    listener = Recorder()
    visit = connection(listener, timeout_seconds=20.0)
    await visit.connect("127.0.0.1", world.port, "?Name=Test")
    assert await visit.wait_for(lambda: len(listener.data) == world.amount, 60)
    assert [number for _, number in listener.data] == list(range(world.amount))
    for number in range(1100):
        visit.call(5, BitWriter().int32(number))
    assert await visit.flushed(60)
    assert world.calls == list(range(1100))
    await visit.close()


async def test_a_lost_challenge_does_not_lock_lanpilot_out(world: World) -> None:
    """The server puts the session id in front of its next packet already."""
    lost: list[bytes] = []

    def lose_the_challenge(data: bytes, incoming: bool) -> bool:
        if not incoming and not lost and len(data) > 12:
            lost.append(data)
            return True
        return False

    world.lose = lose_the_challenge
    visit = connection()
    assert (await visit.connect("127.0.0.1", world.port, "?Name=Test")).level == "BL-Test"
    assert lost
    await visit.close()


async def test_a_server_that_falls_silent_is_noticed(world: World) -> None:
    visit = connection(silence_seconds=0.4)
    await visit.connect("127.0.0.1", world.port, "?Name=Test")
    world.silent = True
    for task in asyncio.all_tasks():
        if task is world._ticker:
            task.cancel()
    with pytest.raises(ServerUnreachableError, match="stopped answering"):
        await visit.wait_for(lambda: False, 10)
    with pytest.raises(ServerUnreachableError):
        visit.call(5, BitWriter())


async def test_the_server_ending_the_visit_is_noticed(world: World) -> None:
    listener = Recorder()
    visit = connection(listener)
    await visit.connect("127.0.0.1", world.port, "?Name=Test")
    await visit.wait_for(lambda: 5 in listener.open, 10)
    (visitor,) = world.visitors.values()
    world.close_object(visitor, 5)
    assert await visit.wait_for(lambda: listener.gone == [5], 10)
    with pytest.raises(ProtocolError, match="closed the object"):
        visit.call(5, BitWriter())
    world.end_visits()
    with pytest.raises(ServerUnreachableError, match="ended the connection"):
        await visit.wait_for(lambda: False, 10)


# --- nonsense ----------------------------------------------------------------------------


def datagram(world: World, *bunches: BitWriter, number: int = 9000) -> bytes:
    (visitor,) = world.visitors.values()
    writer = BitWriter().raw(visitor.session).below(number, 0x4000)
    for bunch in bunches:
        writer.bit(False).append(bunch)
    return writer.bit(True).to_bytes()


async def test_garbage_is_dropped_and_the_visit_goes_on(world: World) -> None:
    listener = Recorder()
    visit = connection(listener)
    await visit.connect("127.0.0.1", world.port, "?Name=Test")
    await visit.wait_for(lambda: 5 in listener.open, 10)
    (visitor,) = world.visitors.values()
    assert world._transport is not None
    for garbage in (
        b"",
        b"\x01",
        b"\0" * 40,
        b"\xff" * 3000,
        b"\xaa\xbb\xcc" + b"\x55" * 60,  # another session
        datagram(world)[:4],
        datagram(world, BitWriter().bits(0b1, 1).bits(0xFFFF, 16)),  # cut off
        # A bunch that claims more data than the datagram has.
        datagram(world, BitWriter().bit(False).bit(False).below(5, 2048).below(4000, 4096)),
        # Data for a channel nobody opened.
        datagram(world, BitWriter().bit(False).bit(False).below(77, 2048).below(0, 4096)),
    ):
        world._transport.sendto(garbage, visitor.address)
    world.update(visitor, 5, BitWriter().int32(41))
    assert await visit.wait_for(lambda: listener.data == [(5, 41)], 2)
    await visit.close()


async def test_an_unreadable_bunch_does_not_take_others_with_it(world: World) -> None:
    listener = Recorder()
    visit = connection(listener)
    await visit.connect("127.0.0.1", world.port, "?Name=Test")
    await visit.wait_for(lambda: 5 in listener.open, 10)
    (visitor,) = world.visitors.values()
    world.update(visitor, 5, BitWriter().bits(1, 3))  # too short for the number
    world.update(visitor, 5, BitWriter().int32(8))
    assert await visit.wait_for(lambda: listener.data == [(5, 8)], 2)
    listener.fail = True
    for _ in range(ue3net.MAX_NONSENSE + 1):
        world.update(visitor, 5, BitWriter().int32(1))
    with pytest.raises(ProtocolError, match="does not understand"):
        await visit.wait_for(lambda: False, 10)


async def test_bunches_that_never_fit_together_are_not_kept_forever(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ue3net, "MAX_EARLY_BUNCHES", 20)
    listener = Recorder()
    visit = connection(listener)
    await visit.connect("127.0.0.1", world.port, "?Name=Test")
    await visit.wait_for(lambda: 5 in listener.open, 10)
    (visitor,) = world.visitors.values()
    assert world._transport is not None
    for sequence in range(3, 60):  # number 2 never comes
        bunch = BitWriter().bit(False).bit(True).below(5, 2048).below(sequence, 1024)
        bunch.below(2, 8).below(0, 4096)
        world._transport.sendto(datagram(world, bunch, number=sequence), visitor.address)
        if sequence % 10 == 0:
            await asyncio.sleep(0.01)
    with pytest.raises(ProtocolError, match="does not understand"):
        await visit.wait_for(lambda: False, 10)


async def test_random_datagrams_never_raise(world: World) -> None:
    visit = connection(Recorder())
    await visit.connect("127.0.0.1", world.port, "?Name=Test")
    chance = random.Random(1)  # noqa: S311
    (visitor,) = world.visitors.values()
    for _ in range(3000):
        data = visitor.session + chance.randbytes(chance.randrange(1, 120))
        visit._nonsense = 0
        visit.datagram_received(data, ("127.0.0.1", world.port))
    await visit.close()


async def test_an_object_is_closed_even_if_its_last_words_are_unreadable(world: World) -> None:
    listener = Recorder()
    visit = connection(listener)
    await visit.connect("127.0.0.1", world.port, "?Name=Test")
    await visit.wait_for(lambda: 5 in listener.open, 10)
    (visitor,) = world.visitors.values()
    world.send(visitor, 5, BitWriter().bits(1, 3), closes=True)
    assert await visit.wait_for(lambda: listener.gone == [5], 10)
    await visit.close()


async def test_a_command_that_fits_no_packet_is_refused(world: World) -> None:
    listener = Recorder()
    visit = connection(listener)
    await visit.connect("127.0.0.1", world.port, "?Name=Test")
    await visit.wait_for(lambda: 5 in listener.open, 10)
    with pytest.raises(CommandRejectedError, match="too long"):
        visit.call(5, BitWriter().bits(0, MAX_PAYLOAD_BITS + 1))
    visit.call(5, BitWriter().int32(6).bits(0, MAX_PAYLOAD_BITS - 32))  # the longest that fits
    assert await visit.flushed(10)
    assert world.calls == [6]
    await visit.close()


async def test_another_senders_packets_do_not_reach_the_visit(world: World) -> None:
    listener = Recorder()
    visit = connection(listener)
    await visit.connect("127.0.0.1", world.port, "?Name=Test")
    await visit.wait_for(lambda: 5 in listener.open, 10)
    (visitor,) = world.visitors.values()
    forged = BitWriter().bit(False).bit(False).below(5, 2048).below(32, 4096).int32(666)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other:
        other.sendto(datagram(world, forged), visitor.address)
    await asyncio.sleep(0.1)
    assert listener.data == []
    await visit.close()


def test_the_session_id_is_the_upper_part_of_the_challenge() -> None:
    assert struct.pack(">i", 0x2E6EC721)[:3] == bytes.fromhex("2e6ec7")
