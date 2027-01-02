"""The order of the maps on every game, against the simulators. The contract test checks for
each game that a list comes back as it was set; here the simulated servers play it."""

import re
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

import pytest

from lanpilot.core.adapters import (
    CommandRejectedError,
    GameAdapter,
    MapRef,
    RotationStorage,
    UnsupportedError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.games.quake3.common import rotation_entries
from lanpilot.testing.gbxremote import GbxRemoteSimulator
from lanpilot.testing.quake3 import Quake3Simulator
from lanpilot.testing.source import SourceSimulator
from lanpilot.testing.uweb import UnrealSimulator, UT3Simulator
from tests.test_quake3 import ADAPTERS as QUAKE_FAMILY
from tests.test_quake3 import adapter as quake_adapter
from tests.test_quake3 import fast_rate_limit, game  # noqa: F401 - fixtures
from tests.test_trackmania import either  # noqa: F401 - fixture
from tests.test_unreal import (
    adapter as ut2004_adapter,
)
from tests.test_unreal import server as ut2004  # noqa: F401 - fixture
from tests.test_unreal import (  # noqa: F401 - fixtures
    ut3,
    ut3_adapter,
    ut99,
    ut99_adapter,
)
from tests.test_valve_match import PASSWORD, adapter_for, modern  # noqa: F401 - fixture


def names(maps: Sequence[MapRef]) -> list[str]:
    return [item.key for item in maps]


async def played(server: Any, ends: int) -> list[str]:
    maps = []
    for _ in range(ends):
        server.end_match()
        maps.append(server.current_map)
    return maps


def test_which_games_can_do_it() -> None:
    kinds: dict[RotationStorage | None, set[str]] = {}
    for adapter_class in load_registry().all():
        kinds.setdefault(adapter_class.rotation_storage, set()).add(adapter_class.id)
    assert kinds[RotationStorage.FILE] == {
        *("cs16", "czero", "hldm", "opfor", "tfc", "dod"),
        *("ricochet", "dmc", "svencoop", "ns", "ts", "ahl", "brainbread", "vs", "cs15", "hlwon"),
        *("ut99", "ut2004", "kf2", "mordhau", "pavlov", "ns2", "ns2combat"),
    }
    assert kinds[RotationStorage.STEERED] == {
        *("bf1942", "bfvietnam"),
        *("css", "csgo", "cs2", "hl2dm", "dods", "tf2"),
        *("hldms", "blackmesa", "insurgency", "doi"),
        *("nmrih", "zps", "fof", "tf2c", "cure", "empires"),
        *("iosoccer", "jbep3", "pvkii", "sfclassic", "zmr", "brainbread2", "actionsource"),
        *("q3a", "rtcw", "et", "etlegacy", "squad", "squad44"),
        *("openra_ra", "openra_cnc", "openra_d2k"),
    }
    assert {"cod", "coduo", "cod2", "cod4", "codwaw", "mohaa"} <= kinds[RotationStorage.MEMORY]
    assert {"tmforever", "tmsunrise"} <= kinds[RotationStorage.MEMORY]
    assert kinds[RotationStorage.BY_HAND] == {"ut3", "chivalry"}
    assert {"sof2", "toxikk", "eldewrito", "factorio", "bdef", "l4d", "l4d2", "gmod"} <= kinds[None]
    assert "dystopia" in kinds[None]  # goes on in its own file, whatever nextlevel says


# --- Call of Duty and Quake 3 --------------------------------------------------------------


async def test_quake_family_plays_the_list(
    game: tuple[str, Quake3Simulator],  # noqa: F811
) -> None:
    adapter_id, server = game
    adapter = quake_adapter(adapter_id, server)
    if adapter_id == "sof2":  # plays its own file, which cannot be written from here
        with pytest.raises(UnsupportedError):
            await adapter.set_rotation([MapRef("mp_shop")])
        return
    maps = [item for item in await adapter.list_maps() if item.key != server.current_map][:3]
    steered = adapter.rotation_storage is RotationStorage.STEERED

    await adapter.set_rotation(maps, 1)

    assert await played(server, 1) == [maps[1].key]
    if steered:  # LANPilot names the next one after every change
        assert (await adapter.read_rotation()).next is None
        await adapter.set_rotation(maps, 2)
        assert await played(server, 1) == [maps[2].key]
    else:
        assert await played(server, 3) == [maps[2].key, maps[0].key, maps[1].key]


@pytest.mark.parametrize("adapter_id", sorted(set(QUAKE_FAMILY) - {"sof2"}))  # no rotation
@pytest.mark.parametrize(
    "bad", [MapRef('x"; quit; "'), MapRef("mp_crash;quit"), MapRef("mp_crash", None, "a; quit")]
)
async def test_quake_family_checks_what_goes_into_the_command(adapter_id: str, bad: MapRef) -> None:
    from tests.test_quake3 import FLAVOURS, simulator

    server = await simulator(FLAVOURS[adapter_id])
    try:
        adapter = quake_adapter(adapter_id, server)
        with pytest.raises(CommandRejectedError):
            await adapter.set_rotation([bad])
        with pytest.raises(CommandRejectedError):
            await adapter.rotation_file([bad], "")
        assert not any("quit" in command for command in server.commands)
    finally:
        server.stop()


@pytest.mark.parametrize(
    ("value", "entries"),
    [
        ("gametype war map mp_crash map mp_vacant", [("war", "mp_crash"), ("war", "mp_vacant")]),
        ("map mp_crash gametype SD map mp_bog", [(None, "mp_crash"), ("sd", "mp_bog")]),
        ("\\ gametype sd exec x.cfg map mp_crash", [("sd", "mp_crash")]),  # a stray word
        ("gametype war map", []),
        ("map mp;quit map mp_bog", [(None, "mp_bog")]),
    ],
)
def test_the_servers_own_rotation_is_read_like_the_game_does(
    value: str, entries: list[tuple[str | None, str]]
) -> None:
    assert rotation_entries(value) == entries


async def test_a_long_call_of_duty_list_names_each_game_type_once() -> None:
    from tests.test_quake3 import FLAVOURS, simulator

    server = await simulator(FLAVOURS["cod4"])
    try:
        adapter = quake_adapter("cod4", server)
        kind = adapter.game_types["war"]
        fits = [MapRef(f"mp_a_long_name_{n:02}", None, kind) for n in range(35)]
        await adapter.set_rotation(fits)
        assert server.rotation.count("gametype") == 1
        assert names((await adapter.read_rotation()).maps) == names(fits)

        before = server.rotation
        with pytest.raises(CommandRejectedError, match="too long"):
            await adapter.set_rotation([MapRef(f"mp_a_long_name_{n:02}") for n in range(60)])
        assert server.rotation == before
    finally:
        server.stop()


# --- Source --------------------------------------------------------------------------------


SCRIPTED = {
    "css": None,
    "tf2": ("tf", "Team Fortress", 440, "11138802"),
    "dods": ("dod", "Day of Defeat Source", 300, "11345311"),
    "hl2dm": ("hl2mp", "Half-Life 2 Deathmatch", 320, "11345306"),
    "fof": ("fof", "Shootout", 0, "649"),
    "tf2c": ("tf2classified", "Team Fortress", 0, "5208"),
}


@pytest.fixture(params=sorted(SCRIPTED))
async def scripted(request: pytest.FixtureRequest) -> AsyncIterator[tuple[GameAdapter, Any]]:
    maps = ("de_dust2", "cs_office", "de_nuke", "de_train")
    async with SourceSimulator(
        password=PASSWORD, game="css", identity=SCRIPTED[request.param], maps=maps
    ) as server:
        adapter = adapter_for(request.param, server)
        yield adapter, server
        await adapter.close()


async def test_source_plays_the_list_when_the_match_is_over(
    scripted: tuple[GameAdapter, Any],
) -> None:
    adapter, server = scripted
    maps = [MapRef("cs_office"), MapRef("de_nuke"), MapRef("de_dust2")]
    before = await adapter.read_rotation()
    assert (before.next, before.source) == (None, "mapcycle.txt")

    await adapter.set_rotation(maps, 1)
    assert (await adapter.read_rotation()).next == MapRef("de_nuke")
    server.end_round()
    assert server.current_map == "de_dust2"  # nextlevel would have changed the map here
    server.end_match()
    assert server.current_map == "de_nuke"
    # server.cfg has named the server's own file again.
    assert (await adapter.read_rotation()).next is None

    await adapter.set_rotation(maps, 0)
    await adapter.set_rotation([], 0, before.source)  # the server decides again
    assert server.match.values["mapcyclefile"] == "mapcycle.txt"
    assert {c for c in server.commands if c.startswith("nextlevel ")} == {'nextlevel ""'}


async def test_source_goes_on_in_order_without_lanpilot(scripted: tuple[GameAdapter, Any]) -> None:
    adapter, server = scripted
    await adapter.set_rotation([MapRef("de_dust2"), MapRef("de_nuke"), MapRef("cs_office")], 1)

    assert server.script_files["lanpilot_mapcycle.txt"].split() == [
        "de_dust2",
        "de_nuke",
        "cs_office",
    ]
    # The same map once more.
    await adapter.set_rotation([MapRef("de_dust2")])
    assert (await adapter.read_rotation()).next == MapRef("de_dust2")


async def test_a_nextlevel_from_before_is_taken_away(scripted: tuple[GameAdapter, Any]) -> None:
    adapter, server = scripted
    await adapter.set_rotation([MapRef("de_nuke")])
    server.match.values["nextlevel"] = "de_nuke"
    assert (await adapter.read_rotation()).next is None  # so LANPilot sets it right

    await adapter.set_rotation([MapRef("de_nuke")])
    server.end_round()
    assert server.current_map == "de_dust2"


async def test_source_checks_what_goes_into_the_console(scripted: tuple[GameAdapter, Any]) -> None:
    adapter, server = scripted
    with pytest.raises(CommandRejectedError):
        await adapter.set_rotation([MapRef('de_nuke"; quit')])
    for source in ("a; quit", "../../secret", 'x"', ""):
        await adapter.set_rotation([], 0, source)
        assert server.match.values["mapcyclefile"] == "mapcycle.txt"
    assert not any("quit" in command for command in server.commands)

    many = [MapRef(f"de_a_rather_long_name_{number:03}") for number in range(300)]
    await adapter.set_rotation(many)
    assert server.script_files["lanpilot_mapcycle.txt"].split() == ["de_dust2", *names(many)]
    assert max(map(len, server.commands)) < 500

    server.scripts = False
    with pytest.raises(CommandRejectedError, match="too old"):
        await adapter.set_rotation([MapRef("de_nuke")])


async def test_a_round_does_not_end_the_match_on_the_newer_games(
    modern: tuple[GameAdapter, Any],  # noqa: F811
) -> None:
    adapter, server = modern
    await adapter.set_rotation([MapRef("de_nuke")])
    assert (await adapter.read_rotation()).next == MapRef("de_nuke")
    server.end_round()
    assert server.current_map == "de_dust2"


async def test_players_do_not_vote_while_lanpilot_sets_the_order(
    modern: tuple[GameAdapter, Any],  # noqa: F811
) -> None:
    adapter, server = modern
    before = await adapter.read_rotation()
    assert (before.next, before.source) == (None, "1")
    maps = [MapRef("de_train"), MapRef("de_nuke")]

    await adapter.set_rotation(maps, 1)
    assert server.match.values["mp_endmatch_votenextmap"] == "0"
    server.end_match()
    assert server.current_map == "de_nuke"
    # The configuration of the game mode has switched the vote on again.
    assert (await adapter.read_rotation()).next is None

    await adapter.set_rotation(maps, 0)
    await adapter.set_rotation([], 0, before.source)
    assert server.match.values["mp_endmatch_votenextmap"] == "1"


async def test_the_map_group_file_is_well_formed(
    modern: tuple[GameAdapter, Any],  # noqa: F811
) -> None:
    adapter, _ = modern
    kind = (await adapter.read_rotation()).game_type

    file = await adapter.rotation_file([MapRef("de_train"), MapRef("de_nuke")], kind)

    assert file.name == "gamemodes_server.txt"
    assert file.text.count("{") == file.text.count("}")
    assert file.text.count('"') % 2 == 0
    assert re.search(r'"maps"\s*\{\s*"de_train"\s+""\s+"de_nuke"\s+""\s*\}', file.text)
    assert re.search(r'"classic".*"casual".*"mapgroupsMP"\s*\{\s*"mg_lanpilot"', file.text, re.S)


# --- Trackmania ----------------------------------------------------------------------------


async def test_trackmania_plays_the_list(
    either: tuple[Any, GbxRemoteSimulator],  # noqa: F811
) -> None:
    adapter, server = either
    tracks = [item for item in await adapter.list_maps() if "\n" not in item.key][:3]
    order = [tracks[2], tracks[0]]

    await adapter.set_rotation(order, 1)

    seen = []
    for _ in range(3):
        server.end_match()
        seen.append(server.current_track["FileName"])
    assert seen == [tracks[0].key, tracks[2].key, tracks[0].key]
    # What is out of the playlist is still offered, once LANPilot has told about it.
    adapter.remember_maps(tracks)
    assert {item.key for item in tracks} <= {item.key for item in await adapter.list_maps()}


async def test_trackmania_never_loses_its_playlist(
    either: tuple[Any, GbxRemoteSimulator],  # noqa: F811
) -> None:
    adapter, server = either
    before = [item["FileName"] for item in server.tracks]

    with pytest.raises(CommandRejectedError):
        await adapter.set_rotation([MapRef("Missing.Challenge.Gbx")])
    with pytest.raises(CommandRejectedError):
        await adapter.set_rotation([MapRef("../../secret")])

    assert [item["FileName"] for item in server.tracks] == before


# --- Unreal Tournament ---------------------------------------------------------------------


Unreal = tuple[GameAdapter, UnrealSimulator]


@pytest.fixture(params=["ut99", "ut2004"])
async def unreal(request: pytest.FixtureRequest) -> AsyncIterator[Unreal]:
    async with UnrealSimulator(game=request.param, password="wa-s3cret") as server:
        make: Callable[..., GameAdapter] = (
            ut99_adapter if request.param == "ut99" else ut2004_adapter
        )
        adapter = make(server, "wa-s3cret")
        yield adapter, server
        await adapter.close()


async def test_unreal_keeps_a_list_for_each_game_type(unreal: Unreal) -> None:
    adapter, server = unreal
    maps = [item for item in await adapter.list_maps() if item.game_type != "Capture the Flag"]
    label, kind = maps[0].game_type, server.game_class
    others = {name: lists for name, lists in server.map_lists.items() if name != kind}
    other_maps = str(others)
    wanted = [item for item in maps if item.game_type == label][::-1][:3]

    await adapter.set_rotation(wanted, 1)

    kept = [item.removesuffix(".unr") for item in server.map_lists[kind][0]]  # saved, not edited
    assert [name.lower() for name in kept] == [name.lower() for name in names(wanted)]
    assert str(others) == other_maps
    rotation = await adapter.read_rotation()
    assert (rotation.game_type, len(rotation.maps), rotation.next) == (label, len(wanted), None)


async def test_unreal_takes_nothing_out_unless_everything_can_go_in(unreal: Unreal) -> None:
    adapter, server = unreal
    before = str(server.map_lists)

    for wanted in ([MapRef("DM-Missing")], []):
        with pytest.raises(CommandRejectedError):
            await adapter.set_rotation(wanted)

    assert str(server.map_lists) == before


async def test_a_layout_comes_back_with_the_servers_own_list(
    ut2004: UnrealSimulator,  # noqa: F811
) -> None:
    ut2004.game_class = "Onslaught.ONSOnslaughtGame"
    ut2004.map_lists[ut2004.game_class] = (
        ["ONS-TORLAN?LinkSetup=Night"],
        ["ONS-TORLAN?LinkSetup=Default", "ONS-Dawn"],
    )
    adapter = ut2004_adapter(ut2004)
    before = await adapter.read_rotation()
    assert names(before.maps) == ["ONS-TORLAN"]
    await adapter.set_rotation([MapRef("ONS-Dawn")])

    await adapter.set_rotation(before.maps, 0, before.source)

    assert ut2004.map_lists[ut2004.game_class][0] == ["ONS-TORLAN?LinkSetup=Night"]


async def test_unreal_ini_sections(unreal: Unreal) -> None:
    adapter, _ = unreal
    with pytest.raises(CommandRejectedError):  # which class that is, the map list tells
        await adapter.rotation_file([MapRef("CTF-Face")], "Capture the Flag")
    known = [item for item in await adapter.list_maps() if item.game_type == "Capture the Flag"]
    adapter.remember_maps(known)

    file = await adapter.rotation_file([MapRef("CTF-Face"), MapRef("CTF-B")], "Capture the Flag")

    if adapter.id == "ut99":
        assert file.text == (
            "[Botpack.CTFmaplist]\nMaps[0]=CTF-Face.unr\nMaps[1]=CTF-B.unr\n"
            + "".join(f"Maps[{n}]=\n" for n in range(2, 32))
            + "MapNum=0\n"
        )
    else:
        assert file.text == (
            "[LANPilotxCTFGame MaplistRecord]\nDefaultTitle=LANPilot xCTFGame\n"
            "DefaultGameType=XGame.xCTFGame\nDefaultActive=0\n"
            "DefaultMaps=CTF-Face\nDefaultMaps=CTF-B\n"
        )


async def test_ut3_tells_its_list_but_people_put_the_file_in_place(
    ut3: UT3Simulator,  # noqa: F811
) -> None:
    adapter = ut3_adapter(ut3)
    maps = await adapter.list_maps()

    rotation = await adapter.read_rotation()
    file = await adapter.rotation_file([MapRef("DM-Deck")], "Deathmatch")

    assert (rotation.game_type, names(rotation.maps)) == ("Deathmatch", ["DM-Arsenal", "DM-Deck"])
    assert 'GameSpecificMapCycles=(GameClassName="UTDeathmatch",Maps=("DM-Deck"))' in file.text
    ut3.game_class = maps[-1].extra["game_class"]
    assert names((await adapter.read_rotation()).maps) == ["WAR-Avalanche"]
