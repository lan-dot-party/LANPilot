"""Necesse against the simulator (docs/games/survival.md)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from ipaddress import IPv4Network

import pytest
from pydantic import SecretStr, ValidationError

from lanpilot.core.adapters import (
    AdapterError,
    AuthenticationError,
    CommandRejectedError,
    Player,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
)
from lanpilot.core.transports import necesse as transport
from lanpilot.core.transports.necesse import (
    Assembler,
    NecesseServer,
    Reader,
    Writer,
    java_hash,
    parse_status,
    read_status,
    read_text,
)
from lanpilot.games.survival import necesse
from lanpilot.games.survival.necesse import NecesseAdapter, NecesseConnection, parse_players
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.necesse import NecesseSimulator, split

OWNER = 123456789012345
# What a real server sent, with the number of its world replaced.
STATUS = bytes.fromhex(
    "000000000000010102030405060708"
    "00064f0000000000050031002e0034002e0031020101003f8000003f80000000000000ffffffffffffffff"
)


def connect(
    server: NecesseSimulator,
    number: int = OWNER,
    password: str = "",
    *,
    restarts: bool = True,
) -> NecesseAdapter:
    adapter = NecesseAdapter(
        NecesseConnection(
            host="127.0.0.1",
            port=server.port,
            owner_number=SecretStr(str(number)),
            password=SecretStr(password),
            restarts_itself=restarts,
        )
    )
    adapter._server._seconds = 0.15
    return adapter


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transport, "COUNTED_SECONDS", 0.0)


@pytest.fixture
async def server() -> AsyncIterator[NecesseSimulator]:
    async with NecesseSimulator(owner=OWNER) as simulator:
        yield simulator


async def test_contract(server: NecesseSimulator) -> None:
    server.add(572151549916377337, "Ben Ä 1", 12)
    server.news = ["Ben Ä 1 says something"]
    adapter = connect(server)
    await check_adapter(adapter)
    assert server.stops == 1
    assert server.chat[1] == "a 'quote'; quit // $x % \\ | äöü €"
    assert OWNER not in [item.number for item in server.slots if item is not None]


# --- packets --------------------------------------------------------------------------------


def test_the_status_of_a_real_server() -> None:
    status = read_status(STATUS)
    assert status is not None
    assert (status.world, status.players, status.places) == (0x0102030405060708, 0, 6)
    assert (status.password, status.mods, status.version) == (True, 0, "1.4.1")
    assert status.difficulty == "Classic"


def test_a_cut_status_is_refused_or_has_no_difficulty() -> None:
    for end in range(len(STATUS)):
        status = read_status(STATUS[:end])
        assert status is None or (end >= 32 and status.version == "1.4.1")
    with pytest.raises(ProtocolError):
        parse_status(b"")
    strange = Writer().pack("iqBB", 1, 1, 0, 6).flag(False).pack("i", 0).text("a\nb")
    with pytest.raises(ProtocolError):
        parse_status(bytes(strange.data))


def test_connecting_as_measured() -> None:
    packet = transport.packet(
        transport.CONNECT, transport.connect_body(123456789012345678, 0, "secret", "1.4.1")
    )
    assert packet.hex() == (
        "00000301b69b4ba630f34e00000000c9fb4eb000050031002e0034002e00310000000005ff00000000"
    )
    assert (java_hash(""), java_hash("secret"), java_hash("hello")) == (0, -906277200, 99162322)


def test_yes_no_values_share_a_byte() -> None:
    data = Writer().flag(True).pack("H", 5).flag(False).flag(True).text("a")
    for _ in range(6):
        data.flag(True)
    assert data.data.hex() == "fd0005" + "00010061" + "01"
    found = Reader(bytes(data.data))
    assert (found.flag(), found.number("H"), found.flag(), found.flag()) == (True, 5, False, True)
    assert found.text() == "a"
    assert all(found.flag() for _ in range(6))
    assert found.rest() == b""


def test_packets_in_parts() -> None:
    body = bytes(range(256)) * 10
    parts = split(89, body)
    assert len(parts) == 3
    for order in (parts, parts[::-1], [parts[1], parts[0], parts[0], parts[2]]):
        box = Assembler()
        found = [box.add(part) for part in order]
        assert found[-1] == (89, body)
        assert found[:-1] == [None] * (len(order) - 1)
    box = Assembler()
    for bad in (b"", b"\x01", b"\x00\x00", b"\x01" + bytes(4) + b"\x00\x02\x00\x02\x00"):
        assert box.add(bad) is None
    # Parts that never become whole must not pile up.
    for identifier in range(1000):
        assert box.add(split(89, body, identifier)[0]) is None
    assert len(box._unfinished) <= transport.MAX_UNFINISHED


def test_texts() -> None:
    def block(data: Writer) -> bytes:
        return bytes(data.data)

    plain = Writer().pack("H", 0).text("Changed to ")
    own = Writer().pack("H", 1).text("ui").text("diffhard").pack("H", 0)
    both = Writer().pack("HH", 2, 2).block(block(plain)).block(block(own))
    assert read_text(Reader(block(both))) == "Changed to Hard"
    joined = Writer().pack("H", 1).text("misc").text("playerjoined").pack("H", 1).text("player")
    joined.block(block(Writer().pack("H", 0).text("Ben")))
    assert read_text(Reader(block(joined))) == "playerjoined (player: Ben)"
    deep = plain
    for _ in range(20):
        deep = Writer().pack("HH", 2, 1).block(block(deep))
    for bad in (block(deep), b"\x00\x09", b"", b"\x00\x00\x00\x05a"):
        with pytest.raises(transport._MalformedError):
            read_text(Reader(bad))


# --- status and search ----------------------------------------------------------------------


async def test_status_without_joining(server: NecesseSimulator) -> None:
    server.password = "secret"
    server.add(1000, "Ben")
    status = await connect(server).query()
    assert (status.name, status.players, status.max_players) == ("Necesse", 1, 6)
    assert status.password_protected is True
    assert dict(status.details) == {"Version": "1.4.1", "Difficulty": "Classic"}
    assert server.joined == 0


async def test_search(server: NecesseSimulator, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(necesse, "GAME_PORT", server.port)
    networks = [IPv4Network("127.0.0.1/32")]
    [found] = await NecesseAdapter.discover(networks, 0.1)
    assert (found.host, found.port, found.name) == ("127.0.0.1", server.port, None)
    # The port for searches answers as well; the game port is the better one.
    monkeypatch.setattr(necesse, "GAME_PORT", 1)
    monkeypatch.setattr(necesse, "LAN_PORTS", (server.port,))
    [found] = await NecesseAdapter.discover(networks, 0.1)
    assert found.port == server.port


async def test_nobody_there(server: NecesseSimulator) -> None:
    adapter = connect(server)
    await server.__aexit__(None, None, None)
    with pytest.raises(ServerUnreachableError):
        await adapter.query()
    with pytest.raises(ServerUnreachableError):
        await adapter.list_maps()


# --- joining --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "number",
    [
        "",
        "abc",
        "0123456789012345",
        "12345678901",
        "9999999999999999999",
        "76561197960265730",
        "-5",
    ],
)
def test_owner_numbers_that_are_refused(number: str) -> None:
    with pytest.raises(ValidationError):
        NecesseConnection(host="192.0.2.1", owner_number=SecretStr(number))


async def test_a_wrong_number_is_tried_once(server: NecesseSimulator) -> None:
    adapter = connect(server, OWNER + 1)
    for _ in range(3):
        with pytest.raises(AuthenticationError):
            await adapter.list_maps()
    assert server.joined == 1
    assert server.names() == []


async def test_password_for_players(server: NecesseSimulator) -> None:
    server.password = "secret"
    for given in ("", "wrong"):
        with pytest.raises(AuthenticationError):
            await connect(server, password=given).list_maps()
    assert await connect(server, password="secret").list_maps()


async def test_refusals(server: NecesseSimulator) -> None:
    adapter = connect(server)
    for number in range(6):
        server.add(1000 + number, f"Ben {number}")
    with pytest.raises(CommandRejectedError, match="full"):
        await adapter.list_players()
    server.slots = [None] * 6
    server.add(OWNER, "Somebody")
    with pytest.raises(CommandRejectedError, match="owner number"):
        await adapter.list_maps()
    server.slots = [None] * 6
    server.banned = [str(OWNER)]
    with pytest.raises(CommandRejectedError, match="banned"):
        await adapter.list_maps()
    server.banned = []
    assert await adapter.list_maps()  # none of this is remembered


async def test_mods_are_repeated(server: NecesseSimulator) -> None:
    server.mods = -77
    assert await connect(server).list_maps()


async def test_an_unknown_version_gets_no_commands(server: NecesseSimulator) -> None:
    server.version = "9.9.9"
    adapter = connect(server)
    assert await adapter.list_maps()
    server.chat_number = 91
    with pytest.raises(ProtocolError):
        await adapter.say("hello")
    with pytest.raises(ProtocolError):
        await adapter.restart(RestartMode.HARD)
    assert not server.commands
    assert not server.stops
    assert server.names() == []


async def test_lost_packets(server: NecesseSimulator) -> None:
    server.in_parts = True
    server.lost = [transport.STATUS, transport.APPROVED, transport.DISCONNECT, transport.CHAT]
    adapter = connect(server)
    assert await adapter.list_maps()
    assert server.names() == []
    # A command that is lost is not sent again by itself: it could be one that must not run twice.
    server.add(1000, "Ben")
    server.lost = []
    assert await adapter.console("difficulty list")
    assert server.commands.count("difficulty list") == 1


async def test_a_lost_answer_is_asked_for_again(server: NecesseSimulator) -> None:
    server.add(1000, "Ben")
    adapter = connect(server)
    run = adapter._server.run

    async def without_the_last_line(*commands: str) -> list[list[str]]:
        answers = await run(*commands)
        adapter._server.run = run  # type: ignore[method-assign]
        return [answer[:-1] for answer in answers]

    adapter._server.run = without_the_last_line  # type: ignore[method-assign]
    assert [item.name for item in await adapter.list_players()] == ["Ben"]


async def test_a_cancelled_visit_says_goodbye(server: NecesseSimulator) -> None:
    visitor = NecesseServer("127.0.0.1", server.port, OWNER, seconds=5)
    server.chat_number = 91  # so that the mark stays without an answer
    task = asyncio.create_task(visitor.run("players"))
    await asyncio.sleep(0.1)
    assert server.names()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.05)
    assert server.names() == []


# --- players --------------------------------------------------------------------------------


def line(slot: int, number: int, name: str, ping: int = 0) -> str:
    return (
        f'Slot {slot}: {number} "[teleport={name}]", latency: {ping}, '
        "level: [setlevel=surface],conn: 192.0.2.7:5020"
    )


def test_list_of_players() -> None:
    lines = [
        "Ben waves",
        "Players online: 5/6",
        line(1, 1000, "Ben", 12),
        line(2, OWNER, f"player{OWNER}"),
        line(3, 1002, "ben"),
        line(5, 1003, "player1003"),
        line(6, 1004, "Anna "),
    ]
    players = parse_players(lines, OWNER)
    assert [(item.id, item.name, item.ping, item.can_kick) for item in players] == [
        ("1000", "Ben", 12, True),
        ("1002", "ben", None, False),  # the server would take the first
        ("1003", "player1003", None, True),
        ("1004", "Anna", None, False),
    ]
    assert str(OWNER) not in repr(players)


@pytest.mark.parametrize(
    "lines",
    [
        [],
        ["Players online: 2/6", line(1, 1000, "Ben")],
        ["Players online: 1/6", "Players online: 1/6", line(1, 1000, "Ben")],
        ["Players online: 1/6", line(1, 1000, "Ben"), line(5, 1001, "Forged")],
        ["Players online: 2/6", line(2, 1000, "Ben"), line(1, 1001, "Forged")],
    ],
)
def test_forged_lists_are_refused(lines: list[str]) -> None:
    with pytest.raises(ProtocolError):
        parse_players(lines, OWNER)


async def test_an_empty_server_is_left_asleep(server: NecesseSimulator) -> None:
    assert await connect(server).list_players() == []
    assert server.joined == 0


async def test_kick(server: NecesseSimulator) -> None:
    server.add(1000, "Ben")
    server.add(1001, "Benny B")
    server.add(1002, "ben")
    adapter = connect(server)
    ben, benny, other = await adapter.list_players()
    with pytest.raises(CommandRejectedError):
        await adapter.kick(other)
    await adapter.kick(benny, 'a "reason" /stop')
    assert server.commands[-2] == 'kick "Benny B" "a \'reason\' /stop"'
    await adapter.kick(ben)
    assert server.names() == ["ben"]
    with pytest.raises(CommandRejectedError):  # gone
        await adapter.kick(ben)
    server.keeps_players = True
    with pytest.raises(CommandRejectedError):
        await adapter.kick(other)
    with pytest.raises(CommandRejectedError):
        await adapter.kick(Player(id='1" x', name='x" y'))


async def test_ban_holds_for_the_number(server: NecesseSimulator) -> None:
    server.add(1000, "Ben")
    server.add(1001, "ben")
    adapter = connect(server)
    ben, other = await adapter.list_players()
    await adapter.ban(ben, "why")
    assert server.banned == ["1000"]
    await adapter.ban(other)
    assert server.banned == ["1000", "1001"]
    server.add(1002, "ben")
    server.add(1003, "BEN")
    _, second = await adapter.list_players()
    await adapter.ban(second)  # cannot be kicked by name, so the ban throws out first
    assert server.banned == ["1000", "1001", "ben", "1003"]
    assert server.names() == ["ben"]


# --- chat, console, restart -----------------------------------------------------------------


async def test_a_message_is_never_a_command(server: NecesseSimulator) -> None:
    adapter = connect(server)
    for message in ("/stop", '" /stop', "don't  stop"):
        await adapter.say(message)
    assert server.chat == ["/stop", "' /stop", "don't  stop"]
    assert not server.stops


async def test_console_hides_the_number(server: NecesseSimulator) -> None:
    adapter = connect(server)
    answer = await adapter.console("/players")
    assert answer.startswith('Players online: 1/6\nSlot 1: *** "[teleport=player***]"')
    assert str(OWNER) not in answer
    assert await adapter.console("nosuch") == (
        'Could not find command: "nosuch", use command "help".'
    )
    for command in ("stop", "/stop", " / Stop now", "quit", "EXIT", "", "a\nb", "x" * 481):
        with pytest.raises(AdapterError):
            await adapter.console(command)
    assert not server.stops


async def test_commands(server: NecesseSimulator) -> None:
    found = await connect(server).list_commands()
    assert [item.name for item in found.commands][:3] == ["ban", "bans", "difficulty"]
    assert found.commands[-1].arguments == "<authentication/name>"
    assert len(found.commands) == 9


async def test_restart(server: NecesseSimulator) -> None:
    with pytest.raises(CommandRejectedError):
        await connect(server, restarts=False).restart(RestartMode.HARD)
    before = server.stops
    await connect(server).restart(RestartMode.HARD)
    assert (before, server.stops) == (0, 1)
