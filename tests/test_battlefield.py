"""Battlefield 1942 and Battlefield Vietnam against the simulator (docs/games/battlefield.md)."""

from __future__ import annotations

import asyncio
import struct
from collections.abc import Iterator
from ipaddress import IPv4Network

import pytest
from pydantic import SecretStr

from lanpilot.core import catalog
from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
    UnsupportedError,
)
from lanpilot.core.transports import refractor
from lanpilot.core.transports.refractor import RefractorConsole, hidden, message
from lanpilot.games.battlefield import common
from lanpilot.games.battlefield.bf1942 import Battlefield1942Adapter
from lanpilot.games.battlefield.common import BattlefieldAdapter, BattlefieldConnection
from lanpilot.games.battlefield.maps import STOCK_1942, STOCK_VIETNAM, Level
from lanpilot.games.battlefield.vietnam import BattlefieldVietnamAdapter
from lanpilot.testing.battlefield import BattlefieldSimulator
from lanpilot.testing.contract import check_adapter

PASSWORD = "secret"
KEY = bytes(range(200, 210))  # no letter is equal to one of them


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(refractor, "NEW_KEY_SECONDS", 0.01)
    monkeypatch.setattr(common, "QUERY_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(common, "OBEY_SECONDS", 0.2)
    monkeypatch.setattr(common, "OBEY_PAUSE_SECONDS", 0.02)
    yield


def connect(server: BattlefieldSimulator, **changes: object) -> BattlefieldAdapter:
    values: dict[str, object] = {
        "host": "127.0.0.1",
        "port": server.port,
        "query_port": server.query_port,
        "user": "admin",
        "password": SecretStr(PASSWORD),
    }
    connection = BattlefieldConnection.model_validate(values | changes)
    return (BattlefieldVietnamAdapter if server.vietnam else Battlefield1942Adapter)(connection)


async def console(server: BattlefieldSimulator, password: str = PASSWORD) -> RefractorConsole:
    return RefractorConsole("127.0.0.1", server.port, "admin", password, seconds=1.0)


@pytest.mark.parametrize("vietnam", [False, True])
async def test_contract(vietnam: bool) -> None:
    async with BattlefieldSimulator(vietnam=vietnam) as server:
        await check_adapter(connect(server))
    assert "a 'quote'; quit // $x % \\ | äöü ?" in server.said


# --- the connection ---------------------------------------------------------------------------


def test_a_letter_equal_to_its_byte_of_the_key_cannot_be_sent() -> None:
    assert hidden(b"ab", b"xyzxyzxyzx") == b"\3\0\0\0" + bytes([97 ^ 120, 98 ^ 121]) + b"\0"
    assert hidden(b"ab", b"xbzxyzxyzx") is None
    assert hidden(b"0123456789a", b"aBCDEFGHIJ") is None  # the key begins again after ten


async def test_login_waits_for_a_key_the_server_reads_right() -> None:
    async with BattlefieldSimulator() as server:
        # The first would cut off the user name, the second the password.
        server.keys = [b"a" + KEY[1:], KEY[:2] + b"c" + KEY[3:], KEY]
        adapter = await console(server)
        assert await adapter.execute("admin.votingTime") == "60"
        assert (server.logins, server.refused, server.keys) == (1, 0, [])
        await adapter.close()


async def test_a_server_whose_keys_never_fit_is_not_asked_for_ever() -> None:
    async with BattlefieldSimulator() as server:
        server.keys = [b"a" + KEY[1:]] * 50
        with pytest.raises(ServerUnreachableError):
            await (await console(server)).execute("admin.votingTime")
        assert len(server.keys) == 50 - refractor.KEY_TRIES


async def test_a_wrong_password_is_sent_once() -> None:
    async with BattlefieldSimulator() as server:
        adapter = connect(server, password=SecretStr("wrong"))
        for _ in range(3):
            with pytest.raises(AuthenticationError) as caught:
                await adapter.list_maps()
            assert "wrong" not in str(caught.value)
        assert server.refused == 1
        with pytest.raises(AuthenticationError):
            await adapter.query()
        await adapter.close()


@pytest.mark.parametrize("password", ["", "x" * 32, "Ω", "a\0b"])
async def test_passwords_the_server_cannot_have_are_not_sent(password: str) -> None:
    async with BattlefieldSimulator() as server:
        with pytest.raises(AuthenticationError):
            await (await console(server, password)).execute("admin.votingTime")
        assert (server.logins, server.refused) == (0, 0)


async def test_the_longest_password_works() -> None:
    async with BattlefieldSimulator(password="x" * 31) as server:
        adapter = await console(server, "x" * 31)
        assert await adapter.execute("admin.votingTime") == "60"
        await adapter.close()


@pytest.mark.parametrize("command", ["", "  ", "a\nb", "a\0b", "say Ω", "x" * 1001])
async def test_what_is_not_one_command_is_not_sent(command: str) -> None:
    async with BattlefieldSimulator() as server:
        with pytest.raises(CommandRejectedError):
            await (await console(server)).execute(command)
        assert server.logins == 0


async def test_connects_again_after_a_map_change() -> None:
    async with BattlefieldSimulator() as server:
        adapter = await console(server)
        await adapter.execute("admin.votingTime")
        assert adapter.connected
        server.drop()
        assert await adapter.execute("admin.votingTime") == "60"
        assert (adapter.connections, server.logins) == (2, 2)
        await adapter.close()
        assert not adapter.connected


@pytest.mark.parametrize(
    "answer",
    [
        struct.pack("<I", 0),
        struct.pack("<I", 1 << 30),
        struct.pack("<II", 1, refractor.MAX_ANSWER_BYTES + 1),
    ],
)
async def test_malformed_answers_end_the_connection(answer: bytes) -> None:
    async with BattlefieldSimulator() as server:
        adapter = await console(server)
        server.raw_answer = answer
        with pytest.raises(ProtocolError):
            await adapter.execute("admin.votingTime")
        assert not adapter.connected
        assert await adapter.execute("admin.votingTime") == "60"
        await adapter.close()


async def test_a_late_answer_is_not_taken_for_the_next_one() -> None:
    async with BattlefieldSimulator() as server:
        adapter = RefractorConsole("127.0.0.1", server.port, "admin", "secret", seconds=0.2)
        server.raw_answer = message(b"60")[:-2]
        with pytest.raises(ServerUnreachableError):
            await adapter.execute("admin.votingTime")
        assert await adapter.execute("admin.timeLimit") == "0"
        await adapter.close()


async def test_messages_somebody_switched_on_are_not_answers() -> None:
    async with BattlefieldSimulator() as server:
        first, second = connect(server), connect(server)
        await first.console("admin.enableConsoleInfoServer")
        await second.list_maps()
        await first.say("one")
        await first.say("two")
        assert await second.console("admin.votingTime") == "60"
        assert await first.console("admin.votingTime") == "60"
        await first.close()
        await second.close()


# --- status and maps --------------------------------------------------------------------------


async def test_status_of_battlefield_1942() -> None:
    async with BattlefieldSimulator() as server:
        adapter = connect(server)
        server.current = ("El_Alamein", "GPM_CQ", "bf1942")
        status = await adapter.query()
        assert status.map == MapRef("El_Alamein", None, "Conquest")
        assert (status.name, status.players, status.max_players) == ("Simulated Battlefield", 2, 32)
        assert (status.game_type, status.password_protected) == ("Conquest", True)
        assert dict(status.details) == {"Version": "v1.612"}
        server.current = ("berlin", "GPM_COOP", "bf1942")
        assert (await adapter.query()).map == MapRef("berlin", None, "Co-op")
        server.current = ("berlin", "GPM_CQ", "DesertCombat")
        running = (await adapter.query()).map
        assert running == MapRef("DesertCombat/berlin", "berlin (DesertCombat)", "Conquest")
        await adapter.close()


async def test_status_of_vietnam_knows_the_maps_by_their_titles() -> None:
    async with BattlefieldSimulator(vietnam=True) as server:
        adapter = connect(server)
        assert (await adapter.query()).map == MapRef("hue", None, "Conquest")
        server.current = ("hue_alt", "GPM_CQ", "bfvietnam")
        assert (await adapter.query()).map == MapRef("hue_alt", None, "Conquest")
        server.current = ("iwo_jima", "GPM_CQ", "bfv_ww2mod")
        assert (await adapter.query()).map == MapRef("iwo_jima", None, "Conquest")
        await adapter.close()


async def test_status_while_the_console_is_closed() -> None:
    async with BattlefieldSimulator(vietnam=True) as server:
        adapter = connect(server, port=1)
        assert (await adapter.query()).map == MapRef("hue", None, "Conquest")
        server.current = ("unknown_place", "GPM_CQ", "bfvietnam")
        assert (await adapter.query()).map == MapRef("unknown_place")
        await adapter.close()


async def test_a_loading_server_is_unreachable_for_a_while() -> None:
    async with BattlefieldSimulator(loading=2.0) as server:
        adapter = connect(server)
        await adapter.change_map(MapRef("anzio", None, "Team Deathmatch"))
        await asyncio.sleep(0.05)
        with pytest.raises(ServerUnreachableError):
            await adapter.query()
        with pytest.raises(ServerUnreachableError):
            await adapter.list_players()
        await asyncio.sleep(1.2)
        assert (await adapter.query()).map == MapRef("anzio", None, "Team Deathmatch")
        assert len(await adapter.list_players()) == 4
        await adapter.close()


async def test_the_other_game_is_recognised() -> None:
    async with BattlefieldSimulator() as server:
        adapter = BattlefieldVietnamAdapter(connect(server).connection)
        with pytest.raises(ProtocolError, match="Another game"):
            await adapter.query()


async def test_map_list_has_the_servers_own_first() -> None:
    async with BattlefieldSimulator() as server:
        server.maps.append(("Berlin", "GPM_CQ", "bf1942"))  # twice in the file
        server.maps.append(("x y", "GPM_CQ", "bf1942"))
        adapter = connect(server)
        maps = [(item.key, item.game_type) for item in await adapter.list_maps()]
        assert [(key.lower(), game_type) for key, game_type in maps[:6]] == [
            ("berlin", "Conquest"),
            ("el_alamein", "Conquest"),
            ("berlin", "Co-op"),
            ("anzio", "Team Deathmatch"),
            ("desertcombat/berlin", "Conquest"),
            ("aberdeen", "Conquest"),
        ]
        assert len(maps) == len(STOCK_1942) + 1
        await adapter.close()


def test_the_maps_that_come_with_the_games_have_names() -> None:
    assert (len(STOCK_1942), len(STOCK_VIETNAM)) == (116, 38)
    for game, stock in (("bf1942", STOCK_1942), ("bfvietnam", STOCK_VIETNAM)):
        assert set(catalog.load().keys(game)) == {level.name for level in stock}


async def test_change_map() -> None:
    async with BattlefieldSimulator() as server:
        adapter = connect(server)
        await adapter.change_map(MapRef("berlin", None, "Co-op"))
        assert server.commands[-1] == "admin.changeMap berlin GPM_COOP bf1942"
        await adapter.change_map(MapRef("DesertCombat/berlin", None, "Conquest"))
        assert server.commands[-1] == "admin.changeMap berlin GPM_CQ DesertCombat"
        await adapter.change_map(MapRef("iwo_jima", None, "Co-op"))  # not in its list
        assert server.current == ("iwo_jima", "GPM_COOP", "bf1942")
        for wrong in (
            MapRef("berlin", None, "Objective Mode"),
            MapRef("berlin GPM_CQ bf1942", None, "Conquest"),
            MapRef("nowhere"),
        ):
            with pytest.raises(CommandRejectedError):
                await adapter.change_map(wrong)
            assert server.commands[-1] == "game.listMaps"
        await adapter.close()


async def test_a_map_the_server_lacks_is_reported() -> None:
    async with BattlefieldSimulator() as server:
        adapter = connect(server)
        with pytest.raises(CommandRejectedError, match="did not begin"):
            await adapter.change_map(MapRef("telemark", None, "Conquest"))
        assert server.current[0] == "berlin"
        await adapter.close()


async def test_both_restarts() -> None:
    async with BattlefieldSimulator() as server:
        adapter = connect(server)
        server.current = ("berlin", "GPM_COOP", "bf1942")
        await adapter.restart(RestartMode.SOFT)
        assert (server.restarts, server.loads) == (1, 0)
        await adapter.restart(RestartMode.HARD)
        assert server.commands[-1] == "admin.changeMap berlin GPM_COOP bf1942"
        server.current = ("elsewhere", "GPM_CQ", "bf1942")
        with pytest.raises(UnsupportedError):
            await adapter.restart(RestartMode.HARD)
        await adapter.close()


# --- the next map -----------------------------------------------------------------------------


async def test_the_next_map_is_remembered_until_a_map_is_loaded() -> None:
    async with BattlefieldSimulator() as server:
        adapter = connect(server)
        assert (await adapter.read_rotation()).next is None
        await adapter.set_rotation([MapRef("El_Alamein"), MapRef("anzio")], 1)
        for _ in range(2):
            assert (await adapter.read_rotation()).next == MapRef("anzio", None, "Team Deathmatch")
        server.end_round()
        await asyncio.sleep(0.05)
        assert server.current[0] == "anzio"
        assert (await adapter.read_rotation()).next is None
        assert (await adapter.read_rotation()).next is None
        await adapter.close()


async def test_the_server_gets_its_own_order_back() -> None:
    async with BattlefieldSimulator() as server:
        adapter = connect(server)
        server.current = server.maps[-1]
        await adapter.set_rotation([MapRef("anzio")])
        await adapter.set_rotation([])
        assert server.coming == server.maps[0]
        server.current = server.extra[0]
        server.coming = server.maps[3]
        await adapter.set_rotation([])
        assert server.coming == server.maps[0]
        server.current = server.maps[1]
        await adapter.set_rotation([])
        assert server.coming == server.maps[2]
        assert (await adapter.read_rotation()).next is None
        await adapter.close()


async def test_rotation_file() -> None:
    async with BattlefieldSimulator() as server:
        adapter = connect(server)
        order = [MapRef("anzio", None, "Team Deathmatch"), MapRef("berlin", None, "Co-op")]
        file = await adapter.rotation_file(order, "")
        assert file.name == "maplist.con"
        assert file.text == (
            "game.addLevel anzio GPM_TDM XPack1\n"
            "game.addLevel berlin GPM_COOP bf1942\n"
            "game.setCurrentLevel anzio GPM_TDM XPack1\n"
        )
        assert (await adapter.rotation_file([], "")).text == ""
        await adapter.close()


# --- limits -----------------------------------------------------------------------------------


async def test_the_time_limit_is_kept_in_seconds() -> None:
    async with BattlefieldSimulator() as server:
        adapter = connect(server)
        await adapter.set_limits({"time": 15})
        assert server.settings["admin.timeLimit"] == 900
        assert dict((await adapter.read_limits()).values) == {"time": 15}
        for odd in (90, 4294967291):
            server.settings["admin.timeLimit"] = odd
            assert dict((await adapter.read_limits()).values) == {"time": None}
        await adapter.close()


# --- players ----------------------------------------------------------------------------------


async def test_players_with_points_and_bots() -> None:
    async with BattlefieldSimulator() as server:
        adapter = connect(server)
        assert await adapter.list_players() == [
            Player("255", "Oscar Fullfoot", bot=True, can_kick=False, can_ban=False),
            Player("254", "Wilhelm Pelzer", bot=True, can_kick=False, can_ban=False),
            Player("3", "Böller is remote", score=8, ping=23, team="Axis"),
            Player("0", "Anna", score=5, ping=20, team="Axis"),
        ]
        await adapter.close()


async def test_players_of_vietnam_have_their_team_in_the_list() -> None:
    async with BattlefieldSimulator(vietnam=True) as server:
        adapter = connect(server)
        players = await adapter.list_players()
        assert [(item.id, item.team, item.bot) for item in players] == [
            ("255", "US", True),
            ("254", "NVA", True),
            ("3", "US", False),
            ("0", "NVA", False),
        ]
        server.silent = True  # without the status there are no points
        assert [item.score for item in await adapter.list_players()] == [None] * 4
        await adapter.close()


async def test_kick_and_ban() -> None:
    async with BattlefieldSimulator() as server:
        adapter = connect(server)
        anna, bot = Player("0", "Anna"), Player("255", "Oscar Fullfoot")
        for wrong in (bot, Player("3", "Anna"), Player("9", "Anna"), Player("0; x", "Anna")):
            with pytest.raises(CommandRejectedError):
                await adapter.kick(wrong)
            assert server.commands[-1] == "game.listPlayers"
        await adapter.kick(anna, "a reason")
        assert server.commands[-1] == "admin.kickPlayer 0"
        await adapter.ban(next(p for p in await adapter.list_players() if p.id == "3"))
        assert server.banned == ["192.0.2.11"]
        await adapter.close()


async def test_points_need_a_name_that_is_there_once() -> None:
    async with BattlefieldSimulator() as server:
        server.players = {1: ("Anna", "192.0.2.10"), 2: ("Anna", "192.0.2.11")}
        adapter = connect(server)
        assert [item.score for item in await adapter.list_players()] == [None, None]
        await adapter.close()


# --- chat, console, LAN scan -------------------------------------------------------------------


async def test_console() -> None:
    async with BattlefieldSimulator() as server:
        adapter = connect(server)
        assert await adapter.console("admin.nothing") == "Unauthorized method!"
        for command in (
            "admin.disableRemoteConsole",
            " ADMIN.enableRemoteConsole a b 1",
        ):
            with pytest.raises(CommandRejectedError):
                await adapter.console(command)
        assert server.commands == ["admin.nothing"]
        await adapter.close()


async def test_a_refusal_is_shown() -> None:
    async with BattlefieldSimulator() as server:
        adapter = connect(server)
        server.raw_answer = message(b"Unauthorised method!")
        with pytest.raises(CommandRejectedError, match="Unauthorised"):
            await adapter.restart(RestartMode.SOFT)
        await adapter.close()


@pytest.mark.parametrize("vietnam", [False, True])
async def test_lan_scan(vietnam: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    networks = [IPv4Network("127.0.0.1/32")]
    async with BattlefieldSimulator(vietnam=vietnam) as server:
        monkeypatch.setattr(common, "LAN_PORTS", (server.query_port,))
        adapter = connect(server)
        (found,) = await type(adapter).discover(networks, 0.1)
        assert (found.host, found.port, found.name) == ("127.0.0.1", None, "Simulated Battlefield")
        assert dict(found.values) == {"query_port": str(server.query_port)}
        other = Battlefield1942Adapter if vietnam else BattlefieldVietnamAdapter
        assert await other.discover(networks, 0.1) == []


def test_only_plain_names_are_taken_from_the_map_list() -> None:
    answer = (
        "Map:0 'berlin' Mod:bf1942 GPM:GPM_CQ\n"
        "Map:1 'a b' Mod:bf1942 GPM:GPM_CQ\n"
        "Map:2 'x\";' Mod:bf1942 GPM:GPM_CQ\n"
        "something else\n"
    )
    assert common.parse_levels(answer) == [Level("berlin", "bf1942", "GPM_CQ")]
