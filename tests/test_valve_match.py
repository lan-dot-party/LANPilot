"""Limits, chat and game modes of the Valve games, against the simulators."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import SecretStr

from lanpilot.core.adapters import CommandRejectedError, GameAdapter, MapRef
from lanpilot.core.adapters.registry import load_registry
from lanpilot.games.counterstrike.modes import CS2_MODES, CSGO_MODES, sort_maps
from lanpilot.games.valve.common import one_command
from lanpilot.testing.goldsrc import GoldSrcSimulator
from lanpilot.testing.source import SourceSimulator
from lanpilot.testing.valve_match import console_commands

PASSWORD = "rcon-s3cret"
TIME, FRAGS = "mp_timelimit", "mp_fraglimit"
ROUNDS, WINS = "mp_maxrounds", "mp_winlimit"


def adapter_for(game: str, server: Any, password: str = PASSWORD) -> GameAdapter:
    cls = load_registry().get(game)
    assert cls is not None
    connection = cls.connection_schema(  # type: ignore[call-arg]
        host="127.0.0.1", port=server.port, rcon_password=SecretStr(password)
    )
    return cls(connection)


@pytest.fixture(params=["csgo", "cs2"])
async def modern(request: pytest.FixtureRequest) -> AsyncIterator[tuple[GameAdapter, Any]]:
    maps = ("de_dust2", "de_train", "ar_shoots", "de_nuke", "aim_custom")
    async with SourceSimulator(password=PASSWORD, game=request.param, maps=maps) as server:
        adapter = adapter_for(request.param, server)
        yield adapter, server
        await adapter.close()


@pytest.mark.parametrize(
    ("game", "keys"),
    [
        ("cs16", [TIME, ROUNDS, WINS]),
        ("czero", [TIME, ROUNDS, WINS]),
        ("css", [TIME, ROUNDS, WINS]),
        ("tf2", [TIME, ROUNDS, WINS]),
        ("hldm", [TIME, FRAGS]),
        ("cs15", [TIME, ROUNDS, WINS]),
        ("hlwon", [TIME, FRAGS]),
        ("opfor", [TIME, FRAGS]),
        ("tfc", [TIME, FRAGS]),
        ("hl2dm", [TIME, FRAGS]),
        ("dod", [TIME]),
        ("ricochet", [TIME, FRAGS]),
        ("dmc", [TIME, FRAGS]),
        ("svencoop", [TIME]),
        ("ns", [TIME]),
        ("ts", [TIME, FRAGS]),
        ("ahl", [TIME, FRAGS]),
        ("brainbread", [TIME, FRAGS]),
        ("vs", [TIME]),
        ("dods", [TIME]),
        ("hldms", [TIME, FRAGS]),
        ("blackmesa", [TIME, FRAGS]),
        ("nmrih", [TIME]),
        ("zps", [TIME]),
        ("fof", [TIME]),
        ("tf2c", [TIME, ROUNDS, WINS]),
        ("cure", [TIME]),
        ("empires", [TIME]),
        ("pvkii", [TIME]),
        ("sfclassic", [TIME]),
        ("actionsource", [TIME, FRAGS, ROUNDS]),
    ],
)
async def test_only_limits_that_were_measured_are_offered(game: str, keys: list[str]) -> None:
    source = "css tf2 hl2dm dods hldms blackmesa nmrih zps fof tf2c cure empires pvkii sfclassic"
    source += " actionsource"
    goldsrc = game not in source.split()
    server: Any = (
        GoldSrcSimulator(password=PASSWORD)
        if goldsrc
        else SourceSimulator(password=PASSWORD, game="css")
    )
    async with server:
        adapter = adapter_for(game, server)
        limits = await adapter.read_limits()
        assert limits.game_type == ""
        assert [item.key for item in limits.fields] == keys

        server.match.values[TIME] = "12.5"
        assert (await adapter.read_limits()).values[TIME] is None
        await adapter.set_limits({TIME: 30})
        assert server.match.values[TIME] == "30"
        with pytest.raises(CommandRejectedError):
            await adapter.set_limits({"rcon_password": 1})
        await adapter.close()


# --- game modes ------------------------------------------------------------------------


async def test_the_status_names_the_game_mode(modern: tuple[GameAdapter, Any]) -> None:
    adapter, server = modern
    assert (await adapter.query()).game_type == "Casual"
    asked = len(server.commands)

    server.match.values.update(game_type="1", game_mode="2")
    assert (await adapter.query()).game_type == "Casual"  # not asked with every status
    assert not any(command == "game_type" for command in server.commands[asked:])
    server.current_map = "de_nuke"
    assert (await adapter.query()).game_type == "Deathmatch"

    server.match.values.update(game_type="3", game_mode="0")  # a mode LANPilot does not offer
    server.current_map = "de_train"
    assert (await adapter.query()).game_type is None


async def test_a_wrong_password_leaves_the_status(modern: tuple[GameAdapter, Any]) -> None:
    adapter, server = modern
    server.password = "another one"

    for _ in range(3):
        status = await adapter.query()
        assert (status.map, status.game_type) == (MapRef("de_dust2"), None)
    assert server.bad_passwords == 1  # not sent again


async def test_maps_are_listed_for_the_modes_they_are_made_for(
    modern: tuple[GameAdapter, Any],
) -> None:
    adapter, _ = modern
    found = {(item.key, item.game_type) for item in await adapter.list_maps()}

    assert {("de_dust2", "Casual"), ("de_dust2", "Deathmatch"), ("ar_shoots", "Arms Race")} < found
    assert ("ar_shoots", "Casual") not in found and ("de_dust2", "Arms Race") not in found
    assert ("aim_custom", None) in found  # goes with every mode
    assert "Arms Race" in adapter.common_game_types


async def test_a_mode_is_set_before_the_map_is_loaded(modern: tuple[GameAdapter, Any]) -> None:
    adapter, server = modern
    await adapter.query()
    server.commands.clear()

    await adapter.change_map(MapRef("ar_shoots", None, "Arms Race"))

    changing = [command for command in server.commands if " " in command]
    assert changing == ["game_type 1", "game_mode 0", "changelevel ar_shoots"]
    status = await adapter.query()
    assert (status.map, status.game_type) == (MapRef("ar_shoots"), "Arms Race")
    limits = await adapter.read_limits()
    assert (limits.game_type, dict(limits.values)) == ("Arms Race", {TIME: 30})

    await adapter.change_map(MapRef("aim_custom"))  # keeps the mode
    assert (await adapter.query()).game_type == "Arms Race"


async def test_a_refused_map_leaves_the_mode(modern: tuple[GameAdapter, Any]) -> None:
    adapter, server = modern

    with pytest.raises(CommandRejectedError, match="does not have the map"):
        await adapter.change_map(MapRef("de_lost", None, "Deathmatch"))
    assert (server.match.values["game_type"], server.match.values["game_mode"]) == ("0", "0")

    with pytest.raises(CommandRejectedError, match="cannot be sent"):
        await adapter.change_map(MapRef("de_nuke", None, "x; quit"))
    with pytest.raises(CommandRejectedError, match="cannot be sent"):
        await adapter.change_map(MapRef("de_nuke; quit", None, "Deathmatch"))
    assert server.map_changes == []


def test_the_modes_are_consistent() -> None:
    for modes in (CSGO_MODES, CS2_MODES):
        assert len({mode.name for mode in modes}) == len(modes)
        assert len({(mode.game_type, mode.game_mode) for mode in modes}) == len(modes)
        assert all(len(set(mode.maps)) == len(mode.maps) for mode in modes)
    workshop = MapRef("bhop_water", extra={"workshop": "1"})
    assert sort_maps(CS2_MODES, [workshop]) == [workshop]


# --- chat ------------------------------------------------------------------------------


@pytest.mark.parametrize("game", ["css", "csgo", "cs2"])
async def test_a_message_never_starts_another_command(game: str) -> None:
    async with SourceSimulator(password=PASSWORD, game=game) as server:  # type: ignore[arg-type]
        adapter = adapter_for(game, server)

        await adapter.say("Pizza; quit // rcon_password x; https://lan.party//menu ;;")
        await adapter.say("; quit")
        await adapter.say('say "it" loud äöü €')
        await adapter.say("//")
        await adapter.close()

    assert server.match.messages == [
        "Pizza, quit / rcon_password x, lan.party/menu ,,",
        ", quit",
        'say "it" loud äöü €',
        "/",
    ]
    assert all(command.startswith("say ") for command in server.commands)


async def test_goldsrc_shows_a_message_as_it_is() -> None:
    async with GoldSrcSimulator(password=PASSWORD) as server:
        adapter = adapter_for("cs16", server)
        await adapter.say('Pizza; "now" // https://lan.party äöü')
        await adapter.close()

    assert server.match.messages == ['Pizza; "now" // https://lan.party äöü']


def test_one_command() -> None:
    for text in ("a;b", "a//b", "a///b;;//", "HTTP://x//y", "a/ /b", 'a";b"//c'):
        assert len(console_commands(f"say {one_command(text)}")) == 1
        assert console_commands(f"say {one_command(text)}") == [f"say {one_command(text)}"]


@pytest.mark.parametrize(
    ("game", "hidden", "shown"),
    [
        ("hldm", "c0a0 c2a2b1 c1a4k t0a0b2 hldemo1 test_box", "crossfire contamination c1_arena"),
        ("tfc", "c0a0e crossfire boot_camp", "2fort cz2 well"),
        ("dod", "c5a1 stalkyard", "dod_anzio"),
        ("opfor", "of1a4b of7a0 ofboot4", "op4_datacore op4ctf_dam op4cp_park"),
        ("ricochet", "crossfire c4a1", "rc_arena rc_deathmatch2"),
        ("svencoop", "_server_start c1a0", "-sp_campaign_portal hl_c01_a1 svencoop1"),
        ("ns", "undertow t0a0", "ns_hera co_core"),
        ("ahl", "c0a0e c4a1", "ahl_hydro"),
        ("css", "test_hardware test_speakers", "de_dust2 cs_assault"),
        ("blackmesa", "background07 bm_c1a0a credits", "dm_bounce dm_lambdabunker"),
        ("l4d", "credits tutorial_standards", "l4d_vs_farm01_hilltop l4d_sv_lighthouse"),
        ("l4d2", "zoo_urban_foliage_01 test_mall curling_stadium", "c1m3_mall c5m1_waterfront"),
        ("tf2", "background01 itemtest tr_target", "cp_5gorge mvm_decoy tow_dynamite"),
        ("tf2c", "itemtest itemtest_4team", "4koth_frigid vip_harbor"),
        ("fof", "cm_movement_tutorial cm_weapon_course", "fof_depot cm_forest tp_snowy"),
        ("empires", "emp_tutorial_2015_fix", "con_district402 emp_canyon"),
        ("iosoccer", "background01 tutorial", "8v8_vienna 4v4_arena"),
        ("zmr", "zmr_example zmr_testmap zmr_tutorial", "zm_deathball zmr_debunked_b5"),
        ("brainbread2", "example_map tutorial", "bba_ambit bbs_forgotten_mansion"),
        ("csgo", "training1 gd_cbble lobby_mapveto", "de_train ar_dizzy"),
    ],
)
def test_maps_nobody_plays_are_not_offered(game: str, hidden: str, shown: str) -> None:
    adapter = load_registry().get(game)
    assert adapter is not None
    assert not any(adapter.playable(name) for name in hidden.split())
    assert all(adapter.playable(name) for name in shown.split())
