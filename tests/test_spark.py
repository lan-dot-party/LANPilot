"""Natural Selection 2 and NS2: Combat: the adapters against a simulator of the games' web interface
and Steam query (docs/games/natural-selection-2.md)."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from ipaddress import IPv4Network
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from lanpilot.core.adapters import (
    AdapterError,
    AuthenticationError,
    BotMode,
    BotSettings,
    CommandRejectedError,
    DiscoveredServer,
    MapRef,
    Player,
    RestartMode,
    ServerUnreachableError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.core.transports import a2s
from lanpilot.games.spark import adapter as games
from lanpilot.games.spark import common
from lanpilot.games.spark.adapter import NaturalSelection2Adapter, Ns2CombatAdapter
from lanpilot.games.spark.common import SparkAdapter, SparkConnection
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.spark import SparkPlayer, SparkSimulator

PASSWORD = "Spark-w0rd"
LOCAL = [IPv4Network("127.0.0.1/32")]
CYCLE_TIME = 30 * 60


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common, "START_SECONDS", 2.0)
    monkeypatch.setattr(common, "REMOVED_SECONDS", 0.2)
    monkeypatch.setattr(common, "LOOK_AGAIN_SECONDS", 0.02)
    monkeypatch.setattr(common, "QUERY_SECONDS", 0.3)
    monkeypatch.setattr(games, "CLOCK_SECONDS", 6.0)


@pytest.fixture
async def server() -> AsyncIterator[SparkSimulator]:
    async with SparkSimulator(password=PASSWORD) as simulator:
        yield simulator


@pytest.fixture
async def combat() -> AsyncIterator[SparkSimulator]:
    async with SparkSimulator(password=PASSWORD, combat=True) as simulator:
        yield simulator


@pytest.fixture(params=[False, True], ids=["ns2", "combat"])
async def either(request: pytest.FixtureRequest) -> AsyncIterator[SparkSimulator]:
    async with SparkSimulator(password=PASSWORD, combat=request.param) as simulator:
        yield simulator


def adapter(server: SparkSimulator, password: str = PASSWORD) -> SparkAdapter:
    settings = SparkConnection(
        host="127.0.0.1",
        port=server.web_port,
        username=server.username,
        password=SecretStr(password),
        query_port=server.query_port,
    )
    return (Ns2CombatAdapter if server.combat else NaturalSelection2Adapter)(settings)


def commands(server: SparkSimulator) -> list[str]:
    """The console lines of the requests, as they were sent."""
    return [request["rcon"] for request in server.requests if "rcon" in request]


def test_they_are_registered() -> None:
    registry = load_registry()
    assert registry.get("ns2") is NaturalSelection2Adapter
    assert registry.get("ns2combat") is Ns2CombatAdapter


async def test_the_contract(either: SparkSimulator, monkeypatch: pytest.MonkeyPatch) -> None:
    either.load_seconds = 0  # the status is asked right after a change
    game = adapter(either)
    original = game.change_map

    async def change(target: MapRef) -> None:
        await original(target)
        await either.wait_loaded()
        either.set_age(5)  # a map that is new would report uptime 0 for a second

    monkeypatch.setattr(game, "change_map", change)
    await check_adapter(game)


# --- status -----------------------------------------------------------------------------------


async def test_the_status_with_the_steam_query(
    either: SparkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    either.password_protected = True
    asked = 0
    query = a2s.query_info

    async def spy(*args: Any) -> a2s.ServerInfo:
        nonlocal asked
        asked += 1
        return await query(*args)

    monkeypatch.setattr(a2s, "query_info", spy)
    game = adapter(either)
    for _ in range(3):
        status = await game.query()
        assert (status.name, status.players, status.max_players) == (either.name, 3, 16)
        assert status.password_protected is True
        assert status.load == {"FPS": 60.1}
        assert status.map == MapRef(either.map)
    assert asked == 1  # not again within 30 seconds


async def test_the_status_of_a_hidden_server(
    either: SparkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    either.steam = False
    asked = 0
    query = a2s.query_info

    async def spy(*args: Any) -> a2s.ServerInfo:
        nonlocal asked
        asked += 1
        return await query(*args)

    monkeypatch.setattr(a2s, "query_info", spy)
    game = adapter(either)
    for _ in range(2):
        status = await game.query()
        assert (status.players, status.max_players, status.password_protected) == (3, 0, None)
    assert asked == 1  # no answer is an answer too


async def test_the_query_is_asked_again_after_a_while(
    server: SparkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(common, "QUERY_AGAIN_SECONDS", 0.0)
    game = adapter(server)
    await game.query()
    await game.query()
    assert server.query_count == 2


async def test_a_wrong_password_is_sent_once(either: SparkSimulator) -> None:
    game = adapter(either, "wrong")
    for _ in range(3):
        with pytest.raises(AuthenticationError):
            await game.query()
    assert either.refused == 1
    assert either.challenges == 1
    assert either.requests == []


async def test_the_loading_page_is_no_answer(either: SparkSimulator) -> None:
    either.loading = True
    with pytest.raises(ServerUnreachableError):
        await adapter(either).query()
    # A wrong password is refused also while the map loads.
    with pytest.raises(AuthenticationError):
        await adapter(either, "wrong").query()


async def test_a_port_with_nothing_behind_it(server: SparkSimulator) -> None:
    game = adapter(server)
    await server.stop()
    with pytest.raises(ServerUnreachableError):
        await game.query()


@pytest.mark.parametrize("is_combat", [False, True])
async def test_the_connection_closes_the_way_the_game_does(is_combat: bool) -> None:
    async with SparkSimulator(combat=is_combat) as server:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.web_port)
        writer.write(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
        head = await asyncio.wait_for(reader.read(), 2)  # to the end: the server closes
        writer.close()
    text = head.decode()
    assert text.startswith("HTTP/1.1 401")
    assert 'WWW-Authenticate: Digest qop="auth", realm="0.0.0.0", nonce="' in text
    assert ("Connection: close" in text) is not is_combat


# --- maps -------------------------------------------------------------------------------------


async def test_the_maps_and_their_mods(server: SparkSimulator, combat: SparkSimulator) -> None:
    maps = await adapter(server).list_maps()
    assert [item.key for item in maps] == [name for name, _ in server.maps]
    harbor = next(item for item in maps if item.key == "ns2_harbor")
    assert harbor.extra == {"workshop_id": str(0x4B430CC)}
    assert all(not item.extra for item in maps if item.key != "ns2_harbor")
    assert [item.key for item in await adapter(combat).list_maps()] == [
        "co_core",
        "co_nest",
        "cp_core",
    ]


async def test_a_map_change(either: SparkSimulator) -> None:
    either.run("addbots 2")
    target = "co_nest" if either.combat else "ns2_veil"
    game = adapter(either)
    await game.change_map(MapRef(target))
    assert commands(either)[-1] == f"sv_changemap {target}"
    await either.wait_loaded()
    state = either.status()
    assert state["map"] == target
    assert state["uptime"] == 0
    # The bots went with the map, the people stay.
    assert [item["name"] for item in state["player_list"]] == ["Ada", "<b>Bob</b>", "Guest"]
    assert either.filling == 12


async def test_a_hard_restart_loads_the_same_map_again(either: SparkSimulator) -> None:
    before = either.map
    await adapter(either).restart(RestartMode.HARD)
    await either.wait_loaded()
    assert commands(either) == [f"sv_changemap {before}"]
    assert either.map == before and either.age < 5


async def test_a_soft_restart(either: SparkSimulator) -> None:
    await adapter(either).restart(RestartMode.SOFT)
    assert commands(either) == ["sv_reset"]
    assert either.resets == 1


async def test_a_change_the_server_ignores_is_reported(
    either: SparkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(common, "START_SECONDS", 0.2)
    monkeypatch.setattr(either, "_change_map", lambda name: None)
    with pytest.raises(CommandRejectedError, match="did not change"):
        await adapter(either).change_map(MapRef(either.maps[1][0]))


@pytest.mark.parametrize("name", ["ns2_nowhere", "ns2 summit", "ns2_summit;quit", "../x", ""])
async def test_an_unknown_map_is_refused_before_a_command(
    server: SparkSimulator, name: str
) -> None:
    server.maps = (*server.maps, ("ns2 summit", "0"), ("ns2_summit;quit", "0"))
    with pytest.raises(CommandRejectedError):
        await adapter(server).change_map(MapRef(name))
    assert commands(server) == []


async def test_a_running_map_with_a_bad_name_is_not_loaded_again(server: SparkSimulator) -> None:
    server.map = "ns2 x;quit"
    with pytest.raises(CommandRejectedError):
        await adapter(server).restart(RestartMode.HARD)
    assert commands(server) == []


async def test_what_the_game_does_with_an_unknown_map(
    server: SparkSimulator, combat: SparkSimulator
) -> None:
    server.run("sv_changemap ns2_nowhere")
    await server.wait_loaded()
    assert server.map == "ns2_veil"  # behind ns2_summit, the last of the cycle
    combat.run("sv_changemap co_nowhere")
    await combat.wait_loaded()
    assert combat.map == "co_core"
    combat.run("cyclemap")
    await combat.wait_loaded()
    assert combat.map == "co_nest"


# --- players and chat -------------------------------------------------------------------------


async def test_the_players(server: SparkSimulator) -> None:
    server.players.append(SparkPlayer("Copy", 1000001))
    server.players.append(SparkPlayer("Bot7", 0, bot=True, team=1))
    server.players.append(SparkPlayer("Huge", 10**30))
    players = await adapter(server).list_players()
    assert [(item.id, item.name, item.can_kick, item.can_ban) for item in players] == [
        ("#1", "Ada", False, False),  # the server would take "Copy" for this account
        ("1000002", "<b>Bob</b>", True, True),
        ("#3", "Guest", False, False),
        ("#4", "Copy", False, False),
        ("#5", "Bot7", False, False),
        ("#6", "Huge", False, False),
    ]
    assert [item.team for item in players][:2] == ["Marines", "Aliens"]
    assert players[4].bot and players[4].ping is None


async def test_kick_and_ban_by_account(server: SparkSimulator) -> None:
    game = adapter(server)
    ada, bob, _ = await game.list_players()
    await game.kick(ada, "too\nloud\x07 now")
    assert commands(server) == ["sv_kick 1000001 too loud now"]
    await game.ban(bob, "word " * 25)
    assert commands(server)[-1] == "sv_ban 1000002 0 " + " ".join(["word"] * 20)
    assert [item.steamid for item in server.players] == [0]
    assert server.bans == [
        {"name": "<b>Bob</b>", "id": 1000002, "reason": " ".join(["word"] * 20), "time": 0}
    ]
    assert [item.name for item in await game.list_players()] == ["Guest"]


async def test_a_kick_without_reason_has_no_trailing_space(server: SparkSimulator) -> None:
    game = adapter(server)
    await game.kick((await game.list_players())[0])
    assert commands(server) == ["sv_kick 1000001"]


async def test_bots_and_players_without_an_account_are_not_removed(
    server: SparkSimulator,
) -> None:
    server.run("addbots 1")
    game = adapter(server)
    guest, bot = (await game.list_players())[2:]
    for player in (guest, bot, Player("0", "x"), Player("#9", "x"), Player("1 2", "x")):
        with pytest.raises(CommandRejectedError):
            await game.kick(player)
        with pytest.raises(CommandRejectedError):
            await game.ban(player)
    assert commands(server) == []
    assert len(server.players) == 4


async def test_a_kick_that_has_no_effect_is_reported(server: SparkSimulator) -> None:
    server.leaves = False
    game = adapter(server)
    with pytest.raises(CommandRejectedError, match="did not remove"):
        await game.kick((await game.list_players())[0])
    assert commands(server) == ["sv_kick 1000001"]


async def test_the_chat(either: SparkSimulator) -> None:
    game = adapter(either)
    await game.say("hello   there  all")
    await game.say("y" * 150)
    assert either.chat[0] == {
        "id": 1,
        "player": "Admin",
        "message": "hello there all",
        "steamId": 0,
        "team": 0,
        "teamOnly": False,
    }
    assert len(str(either.chat[1]["message"])) == 120
    for n in range(30):
        await game.say(f"line {n}")
    last = await game._web.get("getchatlist")
    assert len(last) == 20 and last[-1]["message"] == "line 29"


async def test_the_console(either: SparkSimulator) -> None:
    game = adapter(either)
    assert "Sent" in await game.console("sv_unknown a b")
    words = " ".join(["w"] * 32)
    await game.console(f"sv_say {words}")  # the most the game reads
    assert len(either.chat) == 1
    for line in (
        f"sv_say {words} w",
        "",
        "  ",
        "sv_say a\nsv_kick 1000001",
        "sv_say a\tb",
        "a\x00b",
    ):
        with pytest.raises(CommandRejectedError):
            await game.console(line)
    assert len(commands(either)) == 2
    assert either.kicked == []


def test_the_game_drops_a_long_command() -> None:
    server = SparkSimulator()
    server.run("sv_say " + " ".join(["w"] * 33))
    server.run("sv_say a\tb\nc")
    assert [item["message"] for item in server.chat] == ["a b c"]


# --- limits and rotation ----------------------------------------------------------------------


async def test_a_limit_keeps_the_rest_of_the_cycle(either: SparkSimulator) -> None:
    either.cycle["mods"] = ["4b430cc"]
    before = dict(either.cycle)
    game = adapter(either)
    assert (await game.read_limits()).values == {"map_time": 30}
    await game.set_limits({"map_time": 45})
    assert either.cycle == {**before, "time": 45}
    assert (await game.read_limits()).values == {"map_time": 45}
    with pytest.raises(CommandRejectedError):
        await game.set_limits({"frag_limit": 3})


@pytest.mark.parametrize("value", [0.5, "x", True, None, float("nan"), -3, 10**9, [1]])
async def test_a_time_that_makes_no_sense_reads_as_none(
    server: SparkSimulator, value: object
) -> None:
    server.cycle["time"] = value
    assert (await adapter(server).read_limits()).values == {"map_time": None}


async def test_the_rotation_is_read(server: SparkSimulator, combat: SparkSimulator) -> None:
    rotation = await adapter(server).read_rotation()
    assert [item.key for item in rotation.maps] == ["ns2_veil", "ns2_tanith_beta", "ns2_summit"]
    assert rotation.next == MapRef("ns2_veil")  # the first, whatever ran
    rotation = await adapter(combat).read_rotation()
    assert [item.key for item in rotation.maps] == ["co_core", "co_nest"]
    assert rotation.next == MapRef("co_nest")  # behind the running map
    combat.map = "co_nest"
    assert (await adapter(combat).read_rotation()).next == MapRef("co_core")


async def test_entries_with_mods_stay_with_their_map(server: SparkSimulator) -> None:
    await adapter(server).set_rotation([MapRef("ns2_summit"), MapRef("ns2_tanith_beta")])
    assert server.cycle == {
        "mode": "order",
        "time": 30,
        "maps": ["ns2_summit", {"map": "ns2_tanith_beta", "mods": ["4b430cc"]}],
    }


async def test_a_new_map_from_a_mod_names_its_mod(server: SparkSimulator) -> None:
    game = adapter(server)
    await game.set_rotation([MapRef("ns2_veil"), MapRef("ns2_harbor")])
    assert server.cycle["maps"] == ["ns2_veil", {"map": "ns2_harbor", "mods": ["4b430cc"]}]
    # A cycle that loads the mod anyway needs no entry of its own.
    server.cycle = {"mode": "order", "time": 30, "maps": ["ns2_veil"], "mods": ["4b430cc"]}
    await game.set_rotation([MapRef("ns2_veil"), MapRef("ns2_harbor")], 1)
    assert server.cycle["maps"] == ["ns2_harbor", "ns2_veil"]


async def test_a_random_cycle_has_no_next_map_and_is_given_an_order(
    server: SparkSimulator,
) -> None:
    server.cycle["mode"] = "random"
    game = adapter(server)
    rotation = await game.read_rotation()
    assert rotation.next is None
    await game.set_rotation([MapRef("ns2_tram"), MapRef("ns2_ayumi")])
    assert server.cycle["mode"] == "order"
    # The server's own list comes back with its mode.
    await game.set_rotation(list(rotation.maps), 0, rotation.source)
    assert server.cycle["mode"] == "random"
    assert server.cycle["maps"] == [
        "ns2_veil",
        {"map": "ns2_tanith_beta", "mods": ["4b430cc"]},
        "ns2_summit",
    ]


async def test_a_rotation_that_is_too_long(server: SparkSimulator, combat: SparkSimulator) -> None:
    maps = [MapRef(f"ns2_filler_{n:04d}") for n in range(1000)]
    before = dict(server.cycle)
    with pytest.raises(CommandRejectedError, match="too long"):
        await adapter(server).set_rotation(maps)
    assert server.cycle == before
    await adapter(combat).set_rotation(maps)  # Combat takes it
    assert len(combat.cycle["maps"]) == 1000


@pytest.mark.parametrize("maps", [[], [MapRef("a b")], [MapRef("x;y")], [MapRef("")]])
async def test_a_rotation_the_server_cannot_take_is_refused(
    server: SparkSimulator, maps: list[MapRef]
) -> None:
    before = dict(server.cycle)
    with pytest.raises(CommandRejectedError):
        await adapter(server).set_rotation(maps)
    assert server.cycle == before


async def test_the_first_map_of_the_cycle_comes_after_a_round(server: SparkSimulator) -> None:
    game = adapter(server)
    chosen = [MapRef("ns2_tram"), MapRef("ns2_veil"), MapRef("ns2_summit")]
    await game.set_rotation(chosen, first=1)
    assert list(server.cycle["maps"]) == ["ns2_veil", "ns2_summit", "ns2_tram"]
    assert (await game.read_rotation()).next == MapRef("ns2_veil")
    assert server.end_round() is None  # the map is too young
    server.set_age(CYCLE_TIME + 1)
    assert server.end_round() == "ns2_veil"
    assert server.map == "ns2_veil"
    # Whatever ran before: it is the first again.
    await game.set_rotation(chosen, first=2)
    server.set_age(CYCLE_TIME + 1)
    assert server.end_round() == "ns2_summit"
    server.cycle["time"] = 0
    server.set_age(10**6)
    assert server.end_round() is None  # 0 is never


async def test_combat_goes_on_behind_the_running_map(combat: SparkSimulator) -> None:
    game = adapter(combat)
    chosen = [MapRef("cp_core"), MapRef("co_nest"), MapRef("co_core")]
    await game.set_rotation(chosen, first=2)
    assert combat.cycle["maps"] == ["co_core", "cp_core", "co_nest"]
    combat.set_age(CYCLE_TIME + 1)
    assert combat.end_round() == "cp_core"  # behind co_core, not the chosen first one
    combat.set_age(CYCLE_TIME + 1)
    assert combat.end_round() == "co_nest"


# --- bots -------------------------------------------------------------------------------------


def fixed(count: int) -> BotSettings:
    return BotSettings(count, BotMode.FIXED, "server")


async def test_bots(server: SparkSimulator) -> None:
    game = adapter(server)
    assert await game.read_bots() == BotSettings(0, None, "server")
    await game.set_bots(fixed(3))
    assert server.bots == 3 and server.filling is None
    assert await game.read_bots() == fixed(3)
    await game.set_bots(fixed(1))
    assert server.bots == 1
    await game.set_bots(fixed(0))
    assert server.bots == 0
    assert await game.read_bots() == fixed(0)


async def test_the_number_that_already_plays_ends_the_filling(server: SparkSimulator) -> None:
    game = adapter(server)
    server.run("addbots 2")
    server.refill()  # as if the server had added them itself
    await game.set_bots(fixed(2))
    assert server.filling is None and server.bots == 2
    assert commands(server) == ["removebots 1", "addbots 1"]


async def test_bots_leave_with_the_map(server: SparkSimulator) -> None:
    game = adapter(server)
    await game.set_bots(fixed(2))
    await game.change_map(MapRef("ns2_veil"))
    await server.wait_loaded()
    assert await game.read_bots() == BotSettings(0, None, "server")


async def test_bots_that_are_not_taken_over_are_reported(
    server: SparkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "run", lambda line: None)
    with pytest.raises(CommandRejectedError):
        await adapter(server).set_bots(fixed(2))


def test_combat_removes_the_bots_of_an_empty_server() -> None:
    server = SparkSimulator(combat=True)
    server.run("addbots 3")
    assert server.bots == 3
    server.players = [item for item in server.players if item.bot]
    server.run("addbots 1")
    assert server.bots == 0


# --- hostile answers ----------------------------------------------------------------------------

HOSTILE: list[Any] = [
    b"not json",
    b"",
    b"[1, 2, 3]",
    b'"text"',
    b"null",
    b'{"player_list": "abc", "map": "ns2_x"}',
    b'{"player_list": [], "map": ["x"], "maps": 3, "mode": {}}',
    b'{"player_list": {}, "map": "a b;c", "uptime": NaN, "frame_rate": Infinity}',
    b'{"player_list": [1, null, "x", []], "map": "ns2_tram", "uptime": true, "server_name": 5}',
    b'{"player_list": [{"name": "a\\u0007\\u202eb\\n", "steamid": NaN, "score": Infinity,'
    b' "ping": 1e999, "team": true, "isbot": 1}], "map": "ns2_x", "frame_rate": true}',
    b'{"player_list": [{"name": 5, "steamid": 1e30, "team": 1e30, "score": -1e30}],'
    b' "frame_rate": 1e30}',
    b'{"player_list": [{"name": "x", "steamid": ' + b"9" * 400 + b'}], "frame_rate": "60"}',
    b'{"player_list": [], "map": "ns2_x", "frame_rate": ' + b"9" * 400 + b"}",
    b'{"player_list": [], "time": NaN,'
    b' "maps": [5, null, {"map": ["x"]}, "a b", {"map": "ok_map"}]}',
    b'{"player_list": [], "time": 1e999, "maps": {}, "mode": "random"}',
    b"[" * 100000,
    b" " * (2 * 1024 * 1024),
]


def hostile_calls(game: SparkAdapter) -> list[Callable[[], Awaitable[object]]]:
    return [
        game.query,
        game.list_players,
        game.list_maps,
        game.read_limits,
        game.read_rotation,
        lambda: game.change_map(MapRef("ns2_veil")),
        lambda: game.restart(RestartMode.HARD),
        lambda: game.set_limits({"map_time": 5}),
        lambda: game.set_rotation([MapRef("ns2_veil"), MapRef("ns2_harbor")]),
        lambda: game.kick(Player("1000001", "Ada")),
    ]


@pytest.mark.parametrize("raw", HOSTILE, ids=range(len(HOSTILE)))
async def test_hostile_answers_only_raise_adapter_errors(
    either: SparkSimulator, raw: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(common, "START_SECONDS", 0.1)
    either.answer = raw
    game = adapter(either)
    calls = hostile_calls(game)
    if isinstance(game, NaturalSelection2Adapter):
        calls.append(game.read_bots)
    for call in calls:
        with contextlib.suppress(AdapterError):
            await call()
    # Only a name that is safe to write can end up in a command.
    sent = [line for line in commands(either) if not line.startswith("sv_kick")]
    assert all(re.fullmatch(r"sv_changemap [A-Za-z0-9_.-]{1,64}", line) for line in sent)


async def test_a_map_name_with_characters_of_a_command_is_no_map(server: SparkSimulator) -> None:
    server.map = "ns2_x;sv_kick 1000001"
    assert (await adapter(server).query()).map is None


async def test_names_with_control_characters_are_cleaned(server: SparkSimulator) -> None:
    server.name = "Fine\x1b[31m\nserver"
    server.players[0].name = "A\x00d\x07a\u202e"
    game = adapter(server)
    assert all(ch.isprintable() for ch in (await game.query()).name)
    assert all(ch.isprintable() for ch in (await game.list_players())[0].name)


# --- the scan and the connection ----------------------------------------------------------------


async def test_the_scan_finds_only_its_own_game(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with SparkSimulator() as ns2, SparkSimulator(combat=True) as combat:
        monkeypatch.setattr(common, "QUERY_PORTS", (ns2.query_port, combat.query_port))
        found = await NaturalSelection2Adapter.discover(LOCAL, 0.3)
        assert found == [
            DiscoveredServer(
                "ns2", "127.0.0.1", name="Simulated NS2", values={"query_port": str(ns2.query_port)}
            )
        ]
        found = await Ns2CombatAdapter.discover(LOCAL, 0.3)
        assert found == [
            DiscoveredServer(
                "ns2combat",
                "127.0.0.1",
                name="Simulated NS2 Combat",
                values={"query_port": str(combat.query_port)},
            )
        ]
        assert found[0].port is None  # the web port is not told


async def test_a_hidden_server_is_not_found(
    server: SparkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.steam = False
    monkeypatch.setattr(common, "QUERY_PORTS", (server.query_port,))
    assert await NaturalSelection2Adapter.discover(LOCAL, 0.2) == []


@pytest.mark.parametrize("username", ["a:b", ":", "bad\nname", ""])
def test_a_bad_user_name_is_refused(username: str) -> None:
    with pytest.raises(ValidationError):
        SparkConnection(host="127.0.0.1", username=username, password=SecretStr("x"))


def test_the_defaults_of_the_connection() -> None:
    settings = SparkConnection(host="127.0.0.1", password=SecretStr("x"))
    assert (settings.port, settings.username, settings.query_port) == (8080, "admin", 27016)


async def test_a_hard_restart_reports_a_server_that_never_answers(
    server: SparkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(common, "START_SECONDS", 0.2)
    monkeypatch.setattr(server, "start_seconds", 5.0)  # the map does not change in time
    with pytest.raises(CommandRejectedError):
        await adapter(server).restart(RestartMode.HARD)
