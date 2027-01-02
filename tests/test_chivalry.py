"""Chivalry: Medieval Warfare: the adapter and the game's own console protocol
(docs/games/chivalry.md)."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator
from ipaddress import IPv4Network
from typing import Any

import pytest
from pydantic import SecretStr

from lanpilot.core import catalog
from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    DiscoveredServer,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
    UnsupportedError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.core.transports import chivalry as transport
from lanpilot.core.transports import udk_beacon
from lanpilot.games.unreal import chivalry, discovery
from lanpilot.games.unreal.chivalry import ChivalryAdapter, ChivalryConnection
from lanpilot.testing.chivalry import ChivalrySimulator, message, string
from lanpilot.testing.contract import check_adapter

PASSWORD = "Chivalry1"
LOCAL = [IPv4Network("127.0.0.1/32")]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transport, "QUIET_SECONDS", 0.05)
    monkeypatch.setattr(transport, "BUSY_SECONDS", 0.3)
    monkeypatch.setattr(transport, "BUSY_PAUSE_SECONDS", 0.02)
    monkeypatch.setattr(chivalry, "KICK_SECONDS", 0.2)
    monkeypatch.setattr(chivalry, "QUERY_TIMEOUT_SECONDS", 0.2)


@pytest.fixture
async def server(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[ChivalrySimulator]:
    """Answers of the beacon go to 255.255.255.255:14001 in reality."""
    port = free_port()
    async with ChivalrySimulator(password=PASSWORD, answer_port=port) as simulator:
        monkeypatch.setattr(udk_beacon, "BROADCAST", "127.0.0.1")
        monkeypatch.setattr(udk_beacon, "ANSWER_PORT", port)
        monkeypatch.setattr(udk_beacon, "BEACON_PORT", simulator.beacon_port)
        monkeypatch.setattr(discovery, "UT3_BEACON_PORT", simulator.beacon_port)
        monkeypatch.setattr(discovery, "UT3_ANSWER_PORT", port)
        yield simulator


def adapter(server: ChivalrySimulator, password: str = PASSWORD) -> ChivalryAdapter:
    settings = ChivalryConnection(
        host="127.0.0.1",
        port=server.game_port,
        query_port=server.query_port,
        rcon_port=server.port,
        rcon_password=SecretStr(password),
    )
    return ChivalryAdapter(settings)


async def test_the_contract(server: ChivalrySimulator) -> None:
    await check_adapter(adapter(server))


def test_it_is_registered() -> None:
    assert load_registry().get("chivalry") is ChivalryAdapter


# --- status -----------------------------------------------------------------------------------


@pytest.mark.parametrize("lan", [False, True])
async def test_the_status(server: ChivalrySimulator, lan: bool) -> None:
    server.lan = lan
    server.current = "AOCLTS-Arena3_p"
    game = adapter(server)
    for _ in range(2):
        status = await game.query()
        assert (status.name, status.players, status.max_players) == ("Simulated Chivalry", 2, 32)
        # From the query: what the console calls the map is the one of the start.
        assert status.map == MapRef("aoclts-arena3_p")
        assert status.game_type == "Last Team Standing"
    assert server.logins == 0


async def test_a_server_that_leaves_lan_mode_is_found_again(server: ChivalrySimulator) -> None:
    game = adapter(server)
    for lan in (True, False, True):
        server.lan = lan
        assert (await game.query()).max_players == 32


async def test_no_answer_to_either_query(server: ChivalrySimulator) -> None:
    server.lan = True
    server.game_port = 7779
    game = adapter(server)
    server.game_port = 7780  # another server on the same machine
    with pytest.raises(ServerUnreachableError):
        await game.query()


async def test_the_scan_finds_both_kinds(
    server: ChivalrySimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chivalry, "QUERY_PORTS", (server.query_port,))
    values = {"query_port": str(server.query_port)}
    assert await ChivalryAdapter.discover(LOCAL, 0.2) == [
        DiscoveredServer("chivalry", "127.0.0.1", 7777, "Simulated Chivalry", values=values)
    ]
    server.lan = True
    assert await ChivalryAdapter.discover(LOCAL, 0.2) == [
        DiscoveredServer("chivalry", "127.0.0.1", 7777, name="Simulated Chivalry")
    ]


# --- maps -------------------------------------------------------------------------------------


async def test_the_maps_of_the_rotation_come_first(server: ChivalrySimulator) -> None:
    server.rotation.append("AOCTO-Bad?AdminPassword=x")
    maps = await adapter(server).list_maps()
    assert maps[:3] == [
        MapRef("AOCTO-Hillside_P", None, "Team Objective"),
        MapRef("AOCLTS-Arena3_p", None, "Last Team Standing"),
        MapRef("AOCFFA-Custom_p", None, "Free For All"),
    ]
    stock = catalog.load().keys("chivalry")
    assert len(stock) > 100
    assert {item.key.lower() for item in maps} == {*stock, "aocffa-custom_p"}
    assert len(maps) == len(stock) + 1  # nothing twice
    assert all(item.game_type for item in maps)


async def test_changing_and_reloading(server: ChivalrySimulator) -> None:
    game = adapter(server)
    await game.change_map(MapRef("AOCLTS-Arena3_p"))
    await game.restart(RestartMode.HARD)
    assert server.travels == ["AOCLTS-Arena3_p", "?restart"]
    with pytest.raises(UnsupportedError):
        await game.restart(RestartMode.SOFT)
    for key in ("AOCTO-A?AdminPassword=x", "", "AOC TO", "../x"):
        with pytest.raises(CommandRejectedError):
            await game.change_map(MapRef(key))
    assert len(server.travels) == 2


async def test_a_change_the_server_ignores_is_reported(
    server: ChivalrySimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chivalry, "TRAVEL_SECONDS", 0.1)
    monkeypatch.setattr(server, "_handle", lambda kind, data: b"")  # it is loading another one
    with pytest.raises(CommandRejectedError, match="loading another map"):
        await adapter(server).change_map(MapRef("AOCLTS-Arena3_p"))


async def test_the_rotation_is_read_and_offered_as_a_file(server: ChivalrySimulator) -> None:
    game = adapter(server)
    rotation = await game.read_rotation()
    assert [item.key for item in rotation.maps] == server.rotation
    assert rotation.next is None
    file = await game.rotation_file(rotation.maps[:2], "")
    assert file.text == "[AOC.AOCGame]\nMaplist=AOCTO-Hillside_P\nMaplist=AOCLTS-Arena3_p\n"


# --- players and chat -------------------------------------------------------------------------


async def test_players_and_bots(server: ChivalrySimulator) -> None:
    assert await adapter(server).list_players() == [
        Player("76561197960265729", "Anna"),
        Player("bot-1", "BOT Tim the Enchanter", bot=True, can_kick=False, can_ban=False),
        Player("76561197960265730", "Bernd"),
        Player("bot-3", "Filthy Peasant", bot=True, can_kick=False, can_ban=False),
    ]


async def test_kick_and_ban(server: ChivalrySimulator) -> None:
    game = adapter(server)
    anna, bot, bernd, _ = await game.list_players()
    await game.kick(anna, "too\nloud")
    await game.ban(bernd)
    assert server.kicked == [(76561197960265729, "too loud")]
    assert server.banned == [(76561197960265730, "")]
    for player in (anna, bot, Player("0", "x"), Player("99999999999999999999", "x")):
        with pytest.raises(CommandRejectedError):
            await game.kick(player)
    assert len(server.kicked) == 1


async def test_an_id_that_is_there_twice_is_not_removed(server: ChivalrySimulator) -> None:
    server.players.append((76561197960265729, "Copy"))
    with pytest.raises(CommandRejectedError):
        await adapter(server).kick(Player("76561197960265729", "Anna"))
    assert server.kicked == []


async def test_a_player_who_does_not_leave_is_reported(server: ChivalrySimulator) -> None:
    server.leaves = False
    with pytest.raises(CommandRejectedError, match="still connected"):
        await adapter(server).kick(Player("76561197960265729", "Anna"))


async def test_long_messages_are_split_before_they_are_sent(server: ChivalrySimulator) -> None:
    game = adapter(server)
    await game.say("A message with spaces that is quite a bit longer than fifty characters")
    await game.say("x" * 120)
    assert server.chat == [
        "A message with spaces that is quite a bit longer",
        "than fifty characters",
        "x" * 50,
        "x" * 50,
        "x" * 20,
    ]


# --- the protocol -----------------------------------------------------------------------------


async def test_a_wrong_password_is_tried_twice_and_never_again(server: ChivalrySimulator) -> None:
    game = adapter(server, "wrong")
    for _ in range(3):
        with pytest.raises(AuthenticationError):
            await game.list_maps()
    assert server.bad_passwords == 2


async def test_a_server_that_was_slow_once_gets_another_try(server: ChivalrySimulator) -> None:
    server.hiccups = 1
    assert len(await adapter(server).list_players()) == 4
    assert server.logins == 1


async def test_characters_outside_latin_1_lose_their_upper_byte(server: ChivalrySimulator) -> None:
    server.password = "gr\u00fc\x7f"
    password = "gr\u00fc" + chr(0x17F)
    assert len(await adapter(server, password).list_players()) == 4


async def test_another_program_on_the_console(server: ChivalrySimulator) -> None:
    game = adapter(server)
    reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
    await reader.readexactly(6)
    with pytest.raises(ServerUnreachableError, match="only one"):
        await game.list_players()
    assert server.turned_away > 1
    waiting = asyncio.create_task(game.list_players())
    await asyncio.sleep(0.05)
    writer.close()
    assert len(await waiting) == 4  # it goes on as soon as the other one has left


async def test_calls_right_after_each_other(server: ChivalrySimulator) -> None:
    game = adapter(server)
    for _ in range(10):
        await game.list_players()
    assert server.logins == 10


@pytest.mark.parametrize(
    "garbage",
    [
        message(4, b"\0" * 5),
        message(10, b"\0\0\0\x09ab"),
        message(10, b"\xff\xff\xff\xff"),
        b"\0\x0a\x7f\xff\xff\xff",
        message(10, string("AOCTO-A_p")) * (transport.MAX_MESSAGES + 1),
    ],
)
async def test_malformed_answers(server: ChivalrySimulator, garbage: bytes) -> None:
    server.after_login = garbage
    with pytest.raises(ProtocolError):
        await adapter(server).list_maps()


@pytest.mark.parametrize("greeting", [message(9, b""), message(0, b"\0\0"), b"HTTP/1.1 400 Bad"])
async def test_a_port_that_is_something_else(server: ChivalrySimulator, greeting: bytes) -> None:
    server.greeting = greeting
    with pytest.raises(ProtocolError):
        await adapter(server).list_maps()
    assert server.logins == 0


async def test_nothing_on_the_port(server: ChivalrySimulator) -> None:
    game = adapter(server)
    game._rcon._address = ("127.0.0.1", 1)
    with pytest.raises(ServerUnreachableError):
        await game.list_maps()


def test_a_beacon_of_another_game_is_no_answer() -> None:
    beacon: Any = chivalry.ChivalryBeacon("127.0.0.1")
    assert not beacon._is_valid_response(b"")
    assert not beacon._is_valid_response(bytes(200))
