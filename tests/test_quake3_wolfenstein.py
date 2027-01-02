"""The Wolfenstein games, Soldier of Fortune II and Medal of Honor, against the simulator: what
differs from Quake 3 (docs/games/quake3.md)."""

import time
from ipaddress import IPv4Network

import pytest
from pydantic import SecretStr

from lanpilot.core.adapters import (
    BotMode,
    BotSettings,
    Capability,
    CommandRejectedError,
    MapRef,
    RestartMode,
    RotationStorage,
    ServerUnreachableError,
)
from lanpilot.core.transports.quake3 import Pace, get_status
from lanpilot.games.quake3 import common
from lanpilot.games.quake3.common import (
    GAME_TYPE_KEY,
    Quake3Connection,
    Quake3FamilyAdapter,
    StatusEntry,
    parse_status,
)
from lanpilot.games.quake3.wolfenstein import EnemyTerritoryAdapter, ETLegacyAdapter
from lanpilot.testing.quake3 import (
    ENEMY_TERRITORY,
    ET_LEGACY,
    MEDAL_OF_HONOR,
    SOF2,
    WOLFENSTEIN,
    Flavour,
    Quake3Simulator,
    SimulatedClient,
)
from tests.test_quake3 import (  # noqa: F401 - fixtures
    ADAPTERS,
    FLAVOURS,
    adapter,
    fast_rate_limit,
    rcon,
    simulator,
)

CAMPAIGN = {GAME_TYPE_KEY: "4"}
NEW_GAMES = ["rtcw", "et", "etlegacy", "sof2", "mohaa"]
WOLFENSTEIN_GAMES = ["rtcw", "et", "etlegacy"]


def no_people(server: Quake3Simulator) -> None:
    server.clients = [client for client in server.clients if client.bot]


def bot_names(server: Quake3Simulator) -> list[str]:
    return [client.name for client in server.clients if client.bot]


# --- status ------------------------------------------------------------------------------------

STATUS_RTCW = (
    "cl score ping name            address                                 rate \n"
    "-- ----- ---- --------------- --------------------------------------- -----\n"
    " 0     0 CON An na           ^710.10.0.5                           25000\n"
    " 1    12   24 ^1Ada^7          ^710.10.0.6                           25000\n"
    " 2     0    0 Sarge            bot                                    25000\n"
)
STATUS_ETLEGACY = (
    "cpu server utilization: 0 %\navg response time     : 0 ms\nserver time           : 64400\n"
    "internal time         : 64404\nmap                   : oasis\n\n"
    "num score ping name                                lastmsg address               qport rate"
    "  lastConnectTime\n"
    "--- ----- ---- ------------------------------- ------- --------------------- ----- ----- "
    "---------------\n"
    "  0     0    0 ^o[BOT]^7Sean^7                      0 bot                       0 25000 "
    "     12\n"
    "  1     5   31 Ada Lovelace^7                    120 10.0.0.9:27960         1234 25000 "
    "  64300\n"
)


def test_status_rows_of_rtcw() -> None:
    rows = parse_status(STATUS_RTCW)

    assert [(r.slot, r.name, r.ping, r.address) for r in rows] == [
        ("0", "An na", None, "10.10.0.5"),  # CON: connecting; the colour code is not part of it
        ("1", "Ada", 24, "10.10.0.6"),
        ("2", "Sarge", 0, "bot"),
    ]


def test_status_rows_of_et_legacy() -> None:
    rows = parse_status(STATUS_ETLEGACY)

    assert [(r.slot, r.name, r.address) for r in rows] == [
        ("0", "[BOT]Sean", "bot"),
        ("1", "Ada Lovelace", "10.0.0.9:27960"),
    ]


@pytest.mark.parametrize("separator", ["\x0b", "\x1e", "\x85", "\u2028"])
def test_a_name_cannot_forge_rtcw_rows(separator: str) -> None:
    forged = " 1    12   24 Ada^7 ^7192.168.0.1 25000"
    answer = (
        "cl score ping name            address                                 rate \n"
        f" 0     0   10 Mallory{separator}{forged}^7 ^710.0.0.6 25000\n"
        " 1    12   24 ^1Ada^7          ^710.10.0.6                           25000\n"
    )

    rows = parse_status(answer)

    assert [(r.slot, r.address) for r in rows] == [("0", "10.0.0.6"), ("1", "10.10.0.6")]


async def test_rtcw_players_while_connecting() -> None:
    server = await simulator(WOLFENSTEIN)
    server.clients[2].ping_text = "ZMB"
    server.clients[0].ping_text = "CON"
    players = await adapter("rtcw", server).list_players()
    server.stop()

    assert [(p.name, p.ping) for p in players] == [
        ("Ada", None),
        ("Sarge", None),
        ("Bob the Builder", None),
    ]
    assert players[0].can_ban  # the address has no port and a colour code in front of it


@pytest.mark.parametrize(
    ("adapter_id", "answer"),
    [
        ("rtcw", '"g_gametype" is:"5^7", the default\n'),
        ("et", '"g_gametype" is:"2^7" default:"2^7"\n'),
        ("etlegacy", '"g_gametype" is: "2^7", the default\n'),
        ("sof2", '"g_gametype" is:"dm^7" default:"dm^7"\n'),
        ("mohaa", '"g_gametype" is:"1" default:"1"\n'),
    ],
)
async def test_the_games_answer_a_cvar_in_their_own_form(adapter_id: str, answer: str) -> None:
    server = await simulator(FLAVOURS[adapter_id])
    shown = await adapter(adapter_id, server).console("g_gametype")
    server.stop()

    assert shown == answer


async def test_cvar_that_is_not_the_default() -> None:
    server = await simulator(ET_LEGACY)
    server.game_type = "3"
    shown = await adapter("etlegacy", server).console("g_gametype")
    server.stop()

    assert shown == '"g_gametype" is: "3^7" default:"2^7"\n'


# --- the transport -------------------------------------------------------------------------------


async def test_medal_of_honor_answers_only_with_the_direction_byte() -> None:
    server = await simulator(MEDAL_OF_HONOR)
    with pytest.raises(ServerUnreachableError):
        await get_status("127.0.0.1", server.port, 0.2)
    status = await get_status("127.0.0.1", server.port, 0.5, direction_byte=True)
    game = adapter("mohaa", server)
    assert (await game.query()).map == MapRef("dm/mohdm1")
    assert await game.console("echo hi") == "hi \n"
    plain = rcon(server)
    plain._direction_byte = False
    with pytest.raises(ServerUnreachableError):
        await plain.execute("echo hi")
    server.stop()

    assert status.info["mapname"] == "dm/mohdm1"
    assert "gamename" not in status.info


async def test_the_bucket_counts_commands_and_status_queries_together() -> None:
    server = await simulator(WOLFENSTEIN)
    game = adapter("rtcw", server)

    for number in range(40):
        assert (await game.query()).players == 3
        assert await game.console(f"echo {number}") == f"{number} \n"
    server.stop()

    assert server.dropped == 0  # 80 packets, and it never sent more than the server takes


async def test_et_legacy_bucket_drops_what_is_too_much() -> None:
    server = await simulator(ET_LEGACY)
    server.bucket_seconds = 60
    for _ in range(10):
        await get_status("127.0.0.1", server.port, 0.5)
    with pytest.raises(ServerUnreachableError):
        await get_status("127.0.0.1", server.port, 0.2)
    with pytest.raises(ServerUnreachableError):
        await rcon(server).execute("echo hi")
    server.stop()

    assert server.dropped == 2


async def test_pace_allows_a_burst_and_then_one_per_interval() -> None:
    pace = Pace(0.05, burst=3)
    started = time.monotonic()
    for _ in range(3):
        await pace.wait()
    assert time.monotonic() - started < 0.04
    await pace.wait()
    assert time.monotonic() - started >= 0.045

    single = Pace(0.05)
    await single.wait()
    before = time.monotonic()
    await single.wait()
    assert time.monotonic() - before >= 0.045

    free = Pace(0)
    before = time.monotonic()
    for _ in range(5):
        await free.wait()
    assert time.monotonic() - before < 0.02


# --- Enemy Territory campaigns -----------------------------------------------------------------


@pytest.mark.parametrize("adapter_id", ["et", "etlegacy"])
async def test_a_campaign_starts_in_one_frame(adapter_id: str) -> None:
    server = await simulator(FLAVOURS[adapter_id])
    game = adapter(adapter_id, server)
    await game.change_map(MapRef("battery", extra={GAME_TYPE_KEY: "2"}))

    # As two commands the game takes the type back: battery does not start a campaign.
    plain = rcon(server)
    await plain.execute("g_gametype 4")
    await plain.execute("map oasis")
    assert (server.current_map, server.game_type) == ("oasis", "2")

    await game.change_map(MapRef("battery", extra={GAME_TYPE_KEY: "2"}))
    server.commands.clear()
    await game.change_map(MapRef("radar", extra=CAMPAIGN))
    server.stop()

    assert (server.current_map, server.game_type) == ("radar", "4")
    assert server.commands[1:3] == [
        'set lanpilot_map "g_gametype 4; map radar"',
        "vstr lanpilot_map",
    ]
    assert server.commands[0] == "dir maps bsp"


@pytest.mark.parametrize("adapter_id", ["et", "etlegacy"])
async def test_a_map_that_starts_no_campaign_is_reported(adapter_id: str) -> None:
    server = await simulator(FLAVOURS[adapter_id])
    with pytest.raises(CommandRejectedError, match=r"not as Campaign"):
        await adapter(adapter_id, server).change_map(MapRef("battery", extra=CAMPAIGN))
    server.stop()

    assert (server.current_map, server.game_type) == ("battery", "2")


@pytest.mark.parametrize("name", ["nowhere", "dm/oasis; quit", "../x", "a//b", "/a"])
async def test_an_unknown_campaign_map_is_refused_before_anything_is_set(name: str) -> None:
    server = await simulator(ENEMY_TERRITORY)
    with pytest.raises(CommandRejectedError):
        await adapter("et", server).change_map(MapRef(name, extra=CAMPAIGN))
    server.stop()

    assert server.commands in ([], ["dir maps bsp"])
    assert (server.current_map, server.game_type) == ("oasis", "2")


async def test_a_hard_restart_does_not_end_a_campaign() -> None:
    server = await simulator(ENEMY_TERRITORY)
    server.clients = []
    game = adapter("et", server)
    await game.change_map(MapRef("oasis", extra=CAMPAIGN))
    server.commands.clear()

    await game.restart(RestartMode.HARD)

    assert server.commands == ["map_restart"]
    assert server.restarts[-1] == "soft"
    assert server.game_type == "4"

    server.game_type = "2"
    server.commands.clear()
    await game.restart(RestartMode.HARD)
    server.stop()
    assert server.commands[-1] == "map oasis"


async def test_nextcampaign_takes_the_place_of_nextmap_while_a_campaign_runs() -> None:
    server = await simulator(ET_LEGACY)
    game = adapter("etlegacy", server)
    maps = [MapRef("fueldump", None, "Stopwatch"), MapRef("goldrush", None, "Single-Map Objective")]

    await game.set_rotation(maps, 0)
    assert server.nextmap == "g_gametype 3; map fueldump"
    assert server.nextcampaign == ""

    await game.change_map(MapRef("oasis", extra=CAMPAIGN))
    await game.set_rotation(maps, 1)
    assert server.nextcampaign == "g_gametype 2; map goldrush"
    assert server.nextmap == "map_restart 0"  # a map load has reset it
    assert (await game.read_rotation()).next == MapRef("goldrush", None, "Single-Map Objective")

    server.end_match()
    server.stop()
    assert (server.current_map, server.game_type) == ("goldrush", "2")


# --- the time limit ----------------------------------------------------------------------------


@pytest.mark.parametrize("adapter_id", WOLFENSTEIN_GAMES)
async def test_the_time_limit_survives_a_restart_and_a_new_map(adapter_id: str) -> None:
    server = await simulator(FLAVOURS[adapter_id])
    no_people(server)
    game = adapter(adapter_id, server)
    code = server.flavour.game_types[0]
    target = MapRef(server.maps[1], extra={GAME_TYPE_KEY: code})

    await game.change_map(target)
    own = server.limits["timelimit"]
    await game.set_limits({"timelimit": 12})
    assert server.cvars["g_userTimeLimit"] == "12"
    await game.restart(RestartMode.SOFT)
    assert server.limits["timelimit"] == "12"
    await game.change_map(MapRef(server.maps[0], extra={GAME_TYPE_KEY: code}))
    assert server.limits["timelimit"] == "12"
    assert (await game.read_limits()).values["timelimit"] == 12

    await game.set_limits({"timelimit": 12})
    server.cvars["g_userTimeLimit"] = "0"  # somebody else takes it back
    await game.restart(RestartMode.SOFT)
    server.stop()
    assert server.limits["timelimit"] in ("30", "20")  # the map's own again
    assert own in ("30", "20")


@pytest.mark.parametrize(
    ("adapter_id", "stopwatch"), [("rtcw", "6"), ("et", "3"), ("etlegacy", "3")]
)
async def test_stopwatch_leaves_the_time_limit_alone(adapter_id: str, stopwatch: str) -> None:
    server = await simulator(FLAVOURS[adapter_id])
    no_people(server)
    game = adapter(adapter_id, server)
    await game.change_map(MapRef(server.maps[0], extra={GAME_TYPE_KEY: stopwatch}))
    server.commands.clear()

    await game.set_limits({"timelimit": 7})
    server.stop()

    assert server.commands == ["g_userTimeLimit 7"]  # no "timelimit 7"
    assert server.limits["timelimit"] == "30"


@pytest.mark.parametrize("adapter_id", WOLFENSTEIN_GAMES)
async def test_kept_limits_go_out_with_the_game_type_that_comes(adapter_id: str) -> None:
    server = await simulator(FLAVOURS[adapter_id])
    no_people(server)
    game = adapter(adapter_id, server)
    types = game.game_types
    first, second = server.flavour.game_types[:2]
    one = MapRef(server.maps[0], None, types[first], {GAME_TYPE_KEY: first})
    two = MapRef(server.maps[1], None, types[second], {GAME_TYPE_KEY: second})

    # No operator has set a limit: the server keeps what it has.
    game.keep_limits({})
    await game.change_map(one)
    await game.set_rotation([one])
    assert not any("g_userTimeLimit" in command for command in server.commands)
    assert server.nextmap == f"g_gametype {first}; map {one.key}"

    game.keep_limits({types[second]: {"timelimit": 9}})
    server.commands.clear()
    await game.change_map(two)
    assert server.commands[0] == "g_userTimeLimit 9"
    assert server.limits["timelimit"] == "9"
    await game.change_map(one)  # a type without one gets the map's own: 0
    assert "g_userTimeLimit 0" in server.commands
    assert server.limits["timelimit"] in ("30", "20")

    await game.set_rotation([two])
    assert server.nextmap == f"g_userTimeLimit 9; g_gametype {second}; map {two.key}"
    assert (await game.read_rotation()).next == MapRef(two.key, None, types[second])
    await game.set_rotation([one])
    assert server.nextmap == f"g_userTimeLimit 0; g_gametype {first}; map {one.key}"
    server.end_match()
    server.stop()
    assert server.current_map == one.key


# --- bots of ET: Legacy ------------------------------------------------------------------------


async def test_et_legacy_fills_up_with_bots() -> None:
    server = await simulator(ET_LEGACY)
    game = adapter("etlegacy", server)  # two people and one bot
    assert Capability.BOTS in game.capabilities

    await game.set_bots(BotSettings(6, BotMode.FILL, "2"))
    assert (len(server.clients), len(bot_names(server))) == (6, 4)
    assert "bot minbots -1" in server.commands and "bot maxbots 6" in server.commands
    assert "bot kickall" in server.commands  # the first bot played with another difficulty
    assert all(name.endswith("skill 2^7") for name in bot_names(server))
    assert await game.read_bots() == BotSettings(6, BotMode.FILL, "2")

    server.commands.clear()
    await game.set_bots(BotSettings(4, BotMode.FILL, "2"))  # same difficulty: the bots stay
    assert "bot kickall" not in server.commands
    assert (len(server.clients), len(bot_names(server))) == (4, 2)

    await game.set_bots(BotSettings(0, BotMode.FILL, "2"))
    assert bot_names(server) == []
    server.stop()


async def test_et_legacy_replaces_the_bots_for_a_new_difficulty() -> None:
    server = await simulator(ET_LEGACY)
    game = adapter("etlegacy", server)
    await game.set_bots(BotSettings(5, BotMode.FILL, "2"))

    await game.set_bots(BotSettings(5, BotMode.FILL, "5"))
    server.stop()

    assert len(bot_names(server)) == 3
    assert all(name.endswith("skill 5^7") for name in bot_names(server))
    assert server.bot_settings["difficulty"] == 5


async def test_et_legacy_without_omnibot_or_with_odd_values() -> None:
    server = await simulator(ET_LEGACY)
    game = adapter("etlegacy", server)
    server.cvars["omnibot_enable"] = "0"
    with pytest.raises(CommandRejectedError, match="omnibot_enable"):
        await game.set_bots(BotSettings(4, BotMode.FILL, "2"))
    with pytest.raises(CommandRejectedError):
        await game.set_bots(BotSettings(4, BotMode.FILL, "2; quit"))
    server.stop()

    assert not any(command.startswith("bot ") for command in server.commands)


async def test_et_legacy_counts_the_bots_when_it_does_not_know_the_note() -> None:
    server = await simulator(ET_LEGACY)  # the server was started: nothing noted
    server.clients.append(SimulatedClient(3, "^o[BOT]^7Ann^7", address="bot"))
    settings = await adapter("etlegacy", server).read_bots()
    server.stop()

    assert settings == BotSettings(2, BotMode.FILL, None)


# --- Soldier of Fortune II ---------------------------------------------------------------------


async def test_sof2_kicks_with_a_cleaned_reason_and_bans_with_banip() -> None:
    server = await simulator(SOF2)
    game = adapter("sof2", server)
    ada, sarge, _ = await game.list_players()

    await game.kick(sarge, 'because; "quit"\n')
    assert server.commands[-1] == "clientkick 1 because quit"
    assert server.kicks == [(1, "because quit")]

    await game.ban(ada, "cheating")  # the address has a negative port
    server.stop()
    assert server.commands[-2:] == ["banip 10.0.0.5", "clientkick 0 cheating"]
    assert server.banned == ["10.0.0.5"]


async def test_sof2_asks_for_its_variables_in_parts() -> None:
    server = await simulator(SOF2)
    found = await adapter("sof2", server).list_commands()
    server.stop()

    asked = [command for command in server.commands if command.startswith("cvarlist")]
    assert asked[:3] == ["cvarlist g_*", "cvarlist sv_*", "cvarlist gt_*"]
    assert not any(command == "cvarlist" for command in asked)
    names = {item.name for item in found.commands}
    assert {"g_gametype", "g_speed", "sv_hostname", "sv_cheats", "map"} <= names
    assert "rcon_password" not in names
    assert not found.complete  # the total counts all variables


@pytest.mark.parametrize("adapter_id", ["rtcw", "mohaa"])
async def test_rtcw_and_mohaa_refuse_a_reason_with_a_kick(adapter_id: str) -> None:
    server = await simulator(FLAVOURS[adapter_id])
    game = adapter(adapter_id, server)
    sarge = (await game.list_players())[1]

    assert "Usage: clientkick" in await game.console("clientkick 1 because")
    assert server.kicks == []
    await game.kick(sarge, "because")  # the adapter leaves the reason out
    server.stop()

    assert server.commands[-1] == "clientkick 1"
    assert server.kicks == [(1, "")]


async def test_et_legacy_lists_its_commands_with_descriptions() -> None:
    server = await simulator(ET_LEGACY)
    found = {
        item.name: item for item in (await adapter("etlegacy", server).list_commands()).commands
    }
    server.stop()

    assert str(found["weapalt"].description) == "Switches to the alternative weapon."
    assert "sv_hostname" in found and found["sv_hostname"].variable


async def test_rtcw_lists_the_variables_a_set_made() -> None:
    server = await simulator(WOLFENSTEIN)
    server.variables["d6"] = "map x"
    found = {item.name for item in (await adapter("rtcw", server).list_commands()).commands}
    server.stop()

    assert {"d6", "sv_hostname", "g_gametype"} <= found


# --- Medal of Honor ----------------------------------------------------------------------------


async def test_mohaa_refuses_a_map_of_the_wrong_folder_and_puts_the_type_back() -> None:
    server = await simulator(MEDAL_OF_HONOR)
    no_people(server)
    game = adapter("mohaa", server)

    with pytest.raises(CommandRejectedError, match="folder obj"):
        await game.change_map(MapRef("dm/mohdm2", extra={GAME_TYPE_KEY: "4"}))
    assert server.commands[-3:] == ["g_gametype 4", "map dm/mohdm2", "g_gametype 1"]
    assert (server.current_map, server.game_type, server.pending_game_type) == (
        "dm/mohdm1",
        "1",
        None,
    )

    with pytest.raises(CommandRejectedError, match="folder obj"):
        await game.change_map(MapRef("obj/obj_team1", extra={GAME_TYPE_KEY: "1"}))
    assert server.pending_game_type is None

    await game.change_map(MapRef("obj/obj_team1", extra={GAME_TYPE_KEY: "4"}))
    server.stop()
    assert (server.current_map, server.game_type) == ("obj/obj_team1", "4")


async def test_mohaa_raw_answers_for_the_wrong_folder() -> None:
    server = await simulator(MEDAL_OF_HONOR)
    client = rcon(server)
    assert await client.execute("map obj/obj_team1") == (
        "Can't load objective map in non-objective game type\n"
    )
    await client.execute("g_gametype 4")
    assert await client.execute("map dm/mohdm2") == (
        "Can't load regular dm map in objective game type\n"
    )
    assert "Can't find map maps/nowhere.bsp" in await client.execute("map nowhere")
    server.stop()

    assert server.pending_game_type == "4"  # latched, the map did not change
    assert server.current_map == "dm/mohdm1"


async def test_mohaa_refuses_a_list_that_is_too_long_before_it_sends_anything() -> None:
    server = await simulator(MEDAL_OF_HONOR)
    game = adapter("mohaa", server)
    before = server.maplist
    long = [MapRef(f"dm/a_rather_long_map_name_{number:02}") for number in range(12)]

    with pytest.raises(CommandRejectedError, match="too long"):
        await game.set_rotation(long)
    server.stop()

    assert server.commands == [] and server.maplist == before


@pytest.mark.parametrize(
    ("running", "nextmap", "coming"),
    [
        ("dm/mohdm2", "", "dm/mohdm3"),  # the map behind the running one
        ("dm/mohdm3", "", "dm/mohdm1"),  # and round again
        ("obj/obj_team1", "", "dm/mohdm1"),  # the running one is not in the list: the first
        ("dm/mohdm2", "dm/mohdm6", "dm/mohdm6"),  # a bare name first
        ("dm/mohdm2", "dm/mohdm9; quit", "dm/mohdm3"),  # no map name
    ],
)
async def test_mohaa_reads_which_map_comes_next(running: str, nextmap: str, coming: str) -> None:
    server = await simulator(MEDAL_OF_HONOR)
    server.current_map, server.nextmap = running, nextmap
    rotation = await adapter("mohaa", server).read_rotation()

    assert rotation.next == MapRef(coming)
    assert [item.key for item in rotation.maps] == ["dm/mohdm1", "dm/mohdm2", "dm/mohdm3"]
    server.end_match()  # the simulated server does what LANPilot has read
    server.stop()
    assert server.current_map == coming
    assert server.nextmap == ""


async def test_mohaa_soft_restart_does_not_apply_a_latched_type() -> None:
    server = await simulator(MEDAL_OF_HONOR)
    no_people(server)
    game = adapter("mohaa", server)
    await game.console("g_gametype 2")

    await game.restart(RestartMode.SOFT)
    assert server.commands[-1] == "restart" and server.restarts == ["soft"]
    assert (server.game_type, server.pending_game_type) == ("1", "2")
    await game.console("map_restart")  # does nothing there
    assert server.restarts == ["soft"]

    await game.restart(RestartMode.HARD)  # loads the map, and the latched type comes
    server.stop()
    assert server.game_type == "2"


async def test_mohaa_stops_on_a_map_it_does_not_have() -> None:
    server = await simulator(MEDAL_OF_HONOR)
    server.nextmap = "dm/gone"
    server.end_match()

    with pytest.raises(ServerUnreachableError):
        await adapter("mohaa", server).query()
    server.stop()
    assert server.silent


async def test_mohaa_empties_a_list_that_is_longer_than_255_characters() -> None:
    server = await simulator(MEDAL_OF_HONOR)
    await rcon(server).execute(f'set sv_maplist "{"a" * 256}"')
    server.stop()

    assert server.maplist == ""


# --- maps --------------------------------------------------------------------------------------


async def test_rtcw_offers_stock_maps_with_their_game_types_only() -> None:
    server = await simulator(WOLFENSTEIN)
    maps = await adapter("rtcw", server).list_maps()
    server.stop()

    types = {key: {i.extra[GAME_TYPE_KEY] for i in maps if i.key == key} for key in server.maps}
    assert types["mp_destruction"] == {"7"}
    assert types["mp_depot"] == {"5", "7"}
    assert types["mp_beach"] == {"5", "6"}
    assert types["castle"] == {"5", "6", "7"}  # unknown to the table: every game type


async def test_et_offers_campaign_starts_with_every_type() -> None:
    server = await simulator(ENEMY_TERRITORY)
    maps = await adapter("et", server).list_maps()
    server.stop()

    types = {key: {i.extra[GAME_TYPE_KEY] for i in maps if i.key == key} for key in server.maps}
    assert types["oasis"] == {"2", "3", "4", "5"}
    assert types["battery"] == {"2", "3", "5"}


@pytest.mark.parametrize(
    ("adapter_id", "single_player", "multiplayer"),
    [
        ("rtcw", ["castle", "dam", "boss1", "escape2", "village1"], ["mp_castle", "mp_dam"]),
        ("sof2", ["air1", "inf", "arioche/mp_small", "hos1"], ["mp_shop", "mp_hos1", "mp_air1"]),
    ],
)
def test_single_player_maps_are_not_playable(
    adapter_id: str, single_player: list[str], multiplayer: list[str]
) -> None:
    game = ADAPTERS[adapter_id]

    assert not any(game.playable(key) for key in single_player)
    assert all(game.playable(key) for key in multiplayer)


async def test_sof2_and_rtcw_list_their_single_player_maps_too() -> None:
    for adapter_id, key in (("rtcw", "castle"), ("sof2", "arioche/mp_small")):
        server = await simulator(FLAVOURS[adapter_id])
        keys = {item.key for item in await adapter(adapter_id, server).list_maps()}
        server.stop()
        assert key in keys


async def test_sof2_reports_a_map_that_fell_back_to_deathmatch() -> None:
    server = await simulator(SOF2, unsupported={("mp_barn", "inf")})
    with pytest.raises(CommandRejectedError, match=r"not as Infiltration.*Deathmatch"):
        await adapter("sof2", server).change_map(MapRef("mp_barn", extra={GAME_TYPE_KEY: "inf"}))
    server.stop()

    assert (server.current_map, server.game_type) == ("mp_barn", "dm")


@pytest.mark.parametrize("adapter_id", NEW_GAMES)
async def test_an_unknown_map_is_refused(adapter_id: str) -> None:
    server = await simulator(FLAVOURS[adapter_id])
    game = adapter(adapter_id, server)
    code = server.flavour.game_types[0]

    with pytest.raises(CommandRejectedError, match="does not have the map nowhere"):
        await game.change_map(MapRef("nowhere", extra={GAME_TYPE_KEY: code}))
    server.stop()

    assert server.pending_game_type is None


@pytest.mark.parametrize("adapter_id", NEW_GAMES)
@pytest.mark.parametrize("name", ["dm/mohdm1; quit", "../x", "a//b", "/a", "a/b/c/d", "x y"])
async def test_a_map_name_cannot_carry_a_command(adapter_id: str, name: str) -> None:
    server = await simulator(FLAVOURS[adapter_id])
    game = adapter(adapter_id, server)
    code = server.flavour.game_types[0]

    for target in (MapRef(name), MapRef(name, extra={GAME_TYPE_KEY: code})):
        with pytest.raises(CommandRejectedError, match="cannot be sent"):
            await game.change_map(target)
    if Capability.ROTATION in game.capabilities:
        with pytest.raises(CommandRejectedError):
            await game.set_rotation([MapRef(name)])
        with pytest.raises(CommandRejectedError):
            await game.rotation_file([MapRef(name)], "")
    server.stop()

    assert server.commands == []


def test_the_rotation_of_each_game_is_stored_as_its_game_does() -> None:
    assert ADAPTERS["rtcw"].rotation_storage is RotationStorage.STEERED
    assert ADAPTERS["et"].rotation_storage is RotationStorage.STEERED
    assert ADAPTERS["etlegacy"].rotation_storage is RotationStorage.STEERED
    assert ADAPTERS["mohaa"].rotation_storage is RotationStorage.MEMORY
    assert ADAPTERS["sof2"].rotation_storage is None


# --- LAN scan ----------------------------------------------------------------------------------


async def test_a_quake3_scan_does_not_take_the_new_games(monkeypatch: pytest.MonkeyPatch) -> None:
    servers = {adapter_id: await simulator(FLAVOURS[adapter_id]) for adapter_id in FLAVOURS}
    monkeypatch.setattr(
        common,
        "SCAN_PORTS",
        tuple(s.port for s in servers.values() if not s.flavour.direction_byte),
    )
    monkeypatch.setattr(common, "MOHAA_SCAN_PORTS", (servers["mohaa"].port,))
    networks = [IPv4Network("127.0.0.1/32")]

    found = await ADAPTERS["q3a"].discover(networks, 0.3)
    others = {
        adapter_id: len(await ADAPTERS[adapter_id].discover(networks, 0.3))
        for adapter_id in NEW_GAMES
    }
    for server in servers.values():
        server.stop()

    assert [item.port for item in found] == [servers["q3a"].port]
    assert others == dict.fromkeys(NEW_GAMES, 1)


def test_the_flavours_and_adapters_match() -> None:
    flavour: Flavour
    for adapter_id in NEW_GAMES:
        flavour = FLAVOURS[adapter_id]
        adapter_class: type[Quake3FamilyAdapter] = ADAPTERS[adapter_id]
        assert set(flavour.game_types) == set(adapter_class.game_types)
        assert adapter_class.direction_byte == flavour.direction_byte
        assert (adapter_class.rcon_burst > 1) == bool(flavour.rate_burst)


# --- what stays out of lists -----------------------------------------------------------------


def test_game_types_that_choose_their_own_maps_are_not_in_the_rotation() -> None:
    kept = {
        cls.id: [
            name for name in cls.game_types.values() if cls.in_rotation(MapRef("x", None, name))
        ]
        for cls in (EnemyTerritoryAdapter, ETLegacyAdapter)
    }
    expected = ["Single-Map Objective", "Stopwatch", "Last Man Standing"]
    assert kept == {"et": expected, "etlegacy": expected}


async def test_the_row_of_a_client_that_has_left_is_not_a_player(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = Quake3Connection(host="127.0.0.1", rcon_password=SecretStr("x"))
    game = EnemyTerritoryAdapter(connection)

    async def entries() -> list[StatusEntry]:
        return [
            StatusEntry("0", "", 0, None, "192.0.2.5:27960"),  # ZMBI
            StatusEntry("1", "", 0, 30, "192.0.2.6:27960"),  # plays without a name
            StatusEntry("2", "Ada", 0, None, "192.0.2.7:27960"),  # connecting
        ]

    monkeypatch.setattr(game, "_entries", entries)
    assert [player.id for player in await game.list_players()] == ["1", "2"]
