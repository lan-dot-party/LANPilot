"""Colony Survival against the simulator (docs/games/survival.md)."""

from __future__ import annotations

import asyncio
import struct
from collections.abc import AsyncIterator
from ipaddress import IPv4Network

import pytest
from pydantic import SecretStr

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    Player,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
)
from lanpilot.core.transports import colonysurvival
from lanpilot.core.transports.colonysurvival import parse_announcement, unpack_block
from lanpilot.games.survival.colonysurvival import (
    ColonySurvivalAdapter,
    ColonySurvivalConnection,
    parse_players,
)
from lanpilot.testing.colonysurvival import ColonySurvivalSimulator
from lanpilot.testing.contract import check_adapter

# What a real server sent, with its address, Steam number and own number replaced.
REAL = bytes.fromhex(
    "2132bb8d65000000c00002015ff04ebd690012000b0102030405060708"
    "1d4c414e50696c6f74207465737420436f6c6f6e7920537572766976616c"
    "0008010001000000203031323334353637383961626364656630313233343536373839616263646566"
    "000000000000000000"
)


def connect(
    server: ColonySurvivalSimulator, given: str = "secret", *, restarts: bool = True
) -> ColonySurvivalAdapter:
    return ColonySurvivalAdapter(
        ColonySurvivalConnection(
            host="127.0.0.1",
            port=server.port,
            rcon_password=SecretStr(given),
            restarts_itself=restarts,
        )
    )


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(colonysurvival, "LISTEN_SECONDS", 0.3)


@pytest.fixture
async def server() -> AsyncIterator[ColonySurvivalSimulator]:
    async with ColonySurvivalSimulator() as simulator:
        yield simulator


async def test_contract(server: ColonySurvivalSimulator) -> None:
    server.players = ["Anna B | x", "Ben"]
    server.news = ["Something happened", "1 | Forged | Players+PlayerID | [1, 2, 3]"]
    adapter = connect(server)
    await check_adapter(adapter)
    assert server.stops
    await adapter.close()


# --- announcement ---------------------------------------------------------------------------


def test_an_announcement_of_a_real_server() -> None:
    heard = parse_announcement(REAL)
    assert heard is not None
    assert (heard.port, heard.name) == (27069, "LANPilot test Colony Survival")
    assert (heard.version, heard.players, heard.max_players) == ("0.18.0.11", 0, 8)
    assert (heard.password, heard.modded, heard.colonists) == (True, False, 0)


def test_only_whole_announcements_count() -> None:
    assert parse_announcement(b"") is None
    assert parse_announcement(b"\x00" + REAL[1:]) is None
    assert all(parse_announcement(REAL[:end]) is None for end in range(len(REAL)))
    # A length that fits, but a block that ends in the middle.
    for end in range(13, len(REAL)):
        cut = REAL[:4] + struct.pack("<I", end - 8) + REAL[8:end]
        assert parse_announcement(cut) is None or end == len(REAL)


def test_blocks_with_copies() -> None:
    def unpacked(block: str) -> bytes:
        out = bytearray()
        unpack_block(bytes.fromhex(block), out)
        return bytes(out)

    assert unpacked("30 616263") == b"abc"
    assert unpacked("32 616263 0300 10 78") == b"abcabcabcx"  # reaches into its own copy
    assert unpacked("1f 61 0100 05 00") == b"a" * 25
    for bad in ("30 6162", "32 616263 0400", "32 616263 0000", "32 616263 03", "f0", "1f 61 0100"):
        with pytest.raises(colonysurvival._MalformedError):
            unpacked(bad)
    with pytest.raises(colonysurvival._MalformedError):  # 300 bytes that want to be 76000
        unpacked("1f 61 0100" + "ff" * 300 + "00")


async def announce(server: ColonySurvivalSimulator) -> None:
    while True:
        server.announce(b"rubbish")
        server.announce()
        await asyncio.sleep(0.02)


async def test_status_and_search_from_the_announcement(server: ColonySurvivalSimulator) -> None:
    server.players = ["Anna"]
    task = asyncio.create_task(announce(server))
    adapter = connect(server, "not asked for")
    status = await adapter.query()
    found = await ColonySurvivalAdapter.discover([IPv4Network("127.0.0.1/32")], 0.1)
    elsewhere = await ColonySurvivalAdapter.discover([IPv4Network("192.0.2.0/24")], 0.1)
    task.cancel()
    assert (status.name, status.players, status.max_players) == ("Colony simulator", 1, 8)
    assert status.password_protected is True
    assert dict(status.details) == {"Version": "0.18.0.11", "Colonists": "3"}
    assert [(item.host, item.port, item.name) for item in found] == [
        ("127.0.0.1", server.port, "Colony simulator")
    ]
    assert not elsewhere
    assert server.logins == server.refused == 0


async def test_status_over_rcon_without_an_announcement(server: ColonySurvivalSimulator) -> None:
    server.players = ["Anna", "Ben"]
    adapter = connect(server)
    status = await adapter.query()
    assert (status.name, status.players, status.max_players) == ("Colony Survival", 2, 0)
    await adapter.close()


async def test_nobody_there(server: ColonySurvivalSimulator) -> None:
    adapter = connect(server)
    await server.__aexit__(None, None, None)
    with pytest.raises(ServerUnreachableError):
        await adapter.query()


# --- login ----------------------------------------------------------------------------------


async def test_a_wrong_password_is_sent_once(server: ColonySurvivalSimulator) -> None:
    adapter = connect(server, "wrong")
    for _ in range(3):
        with pytest.raises(AuthenticationError):
            await adapter.list_players()
    assert server.refused == 1


async def test_a_server_without_a_password_hangs_up(server: ColonySurvivalSimulator) -> None:
    server.password = ""
    with pytest.raises(ServerUnreachableError):
        await connect(server).list_players()


async def test_a_closed_connection_is_opened_again(server: ColonySurvivalSimulator) -> None:
    adapter = connect(server)
    await adapter.list_players()
    await adapter.list_players()
    assert server.logins == 1
    server.hang_up()
    await asyncio.sleep(0.05)
    assert await adapter.list_players() == []
    assert server.logins == 2
    await adapter.close()


@pytest.mark.parametrize(
    "garbage", [b"\xff\xff\xff\xff", b"\x00\x00\x00\x7f", b"\x03\x00\x00\x00\x34\x02\x00"]
)
async def test_garbage_is_refused(server: ColonySurvivalSimulator, garbage: bytes) -> None:
    server.garbage = garbage
    with pytest.raises(ProtocolError):
        await connect(server).list_players()


async def test_an_endless_answer_is_cut(server: ColonySurvivalSimulator) -> None:
    line = ("x" * 1000).encode()
    body = b"\x34\x02\x00\x00\x00" + b"\xe8\x07" + line
    server.garbage = (struct.pack("<i", len(body)) + body) * 400
    with pytest.raises(ProtocolError):
        await connect(server).list_players()


# --- players --------------------------------------------------------------------------------


def test_names_that_cannot_be_banned() -> None:
    def entry(number: int, name: str) -> str:
        return f"{number} | {name} | Players+PlayerID | [1, -2, 3]"

    names = ["Ben", "ben", "76561197960265730", 'a "b"', " Anna", "two\nlines", "", "Carl's"]
    lines = ["Connected players -> index: name | id | [x, y, z]"]
    lines += [entry(number, name) for number, name in enumerate(names)]
    players = parse_players(lines)
    assert [item.can_ban for item in players] == [False] * 7 + [True]
    assert not any(item.can_kick for item in players)
    assert players[6].name == "?"
    assert len({item.id for item in players}) == len(names)
    with pytest.raises(ProtocolError):
        parse_players([])
    with pytest.raises(ProtocolError):
        parse_players(["something else"])


async def test_ban_goes_by_the_name(server: ColonySurvivalSimulator) -> None:
    server.players = ["Anna B | x", "Ben", "BEN"]
    adapter = connect(server)
    anna, ben, _ = await adapter.list_players()
    await adapter.ban(anna)
    assert server.banned == ["Anna B | x"]
    with pytest.raises(CommandRejectedError):  # two of that name
        await adapter.ban(ben)
    with pytest.raises(CommandRejectedError):  # gone
        await adapter.ban(Player(id="Carl", name="Carl"))
    with pytest.raises(CommandRejectedError):
        await adapter.ban(Player(id='x" y', name="x"))
    assert server.banned == ["Anna B | x"]
    await adapter.close()


# --- chat, console, restart -----------------------------------------------------------------


async def test_a_message_is_never_a_command(server: ColonySurvivalSimulator) -> None:
    adapter = connect(server)
    for message in ("/stopserver", ' "/stopserver"', "'/blacklist clear", "Hello\n/stopserver"):
        await adapter.say(message)
    assert not server.stops
    assert not server.commands
    assert server.chat[0] == "LANPilot: /stopserver"
    assert server.chat[-1] == "Hello /stopserver"
    await adapter.close()


async def test_console(server: ColonySurvivalSimulator) -> None:
    server.news = ["Something happened"]
    adapter = connect(server)
    assert await adapter.console("/save") == (
        "Something happened\nSaving in 3 seconds\n[Player 1]: /save\nSomething happened"
    )
    with pytest.raises(CommandRejectedError):  # the server says nothing at all
        await adapter.console("/nosuch")
    for command in (
        "/stopserver",
        " /StopServer",
        '"/stopserver"',
        "/save\n/stopserver",
        "",
        "a\0",
    ):
        with pytest.raises(CommandRejectedError):
            await adapter.console(command)
    assert not server.stops
    await adapter.close()


async def test_restart(server: ColonySurvivalSimulator) -> None:
    with pytest.raises(CommandRejectedError):
        await connect(server, restarts=False).restart(RestartMode.HARD)
    before = server.stops
    adapter = connect(server)
    await adapter.restart(RestartMode.HARD)
    assert (before, server.stops) == (0, 1)
    assert await adapter.list_players() == []
    await adapter.close()
