"""Insurgency, Day of Infamy, Left 4 Dead 1 and 2, Garry's Mod, Jabroni Brawl and Military Conflict:
Vietnam, whose maps are loaded with a game type, against the simulators."""

from collections.abc import AsyncIterator
from ipaddress import IPv4Network

import pytest

from lanpilot.core.adapters import (
    AuthenticationError,
    Capability,
    CommandRejectedError,
    GameAdapter,
    LimitField,
    MapRef,
    RestartMode,
    UnsupportedError,
)
from lanpilot.core.transports import a2s
from lanpilot.core.transports.source_rcon import encode
from lanpilot.games.valve import common
from lanpilot.games.valve.conflictvietnam import MilitaryConflictVietnamAdapter
from lanpilot.games.valve.gametypes import GameTypesInStatus
from lanpilot.games.valve.insurgency import DayOfInfamyAdapter, InsurgencyAdapter
from lanpilot.games.valve.jabroni import JabroniBrawlAdapter
from lanpilot.games.valve.left4dead import Left4Dead2Adapter, Left4DeadAdapter
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.source import SourceSimulator
from lanpilot.testing.source_modes import (
    DAY_OF_INFAMY,
    ConflictVietnamSimulator,
    GarrysModSimulator,
    InsurgencySimulator,
    JabroniBrawlSimulator,
    Left4DeadSimulator,
)
from tests.test_valve_match import PASSWORD, adapter_for


def simulator(game: str) -> SourceSimulator:
    if game == "insurgency":
        return InsurgencySimulator(password=PASSWORD, playlist="nwi/coop")
    if game == "doi":
        return InsurgencySimulator(password=PASSWORD, identity=DAY_OF_INFAMY)
    if game == "gmod":
        return GarrysModSimulator(password=PASSWORD)
    if game == "jbep3":
        return JabroniBrawlSimulator(password=PASSWORD)
    if game == "mcv":
        return ConflictVietnamSimulator(password=PASSWORD)
    return Left4DeadSimulator(password=PASSWORD, second=game == "l4d2")


GAMES = ("insurgency", "doi", "l4d", "l4d2", "gmod", "jbep3", "mcv")


@pytest.fixture
async def insurgency() -> AsyncIterator[tuple[GameAdapter, InsurgencySimulator]]:
    async with InsurgencySimulator(password=PASSWORD, playlist="nwi/coop") as server:
        adapter = adapter_for("insurgency", server)
        yield adapter, server
        await adapter.close()


@pytest.fixture
async def gmod() -> AsyncIterator[tuple[GameAdapter, GarrysModSimulator]]:
    async with GarrysModSimulator(password=PASSWORD) as server:
        adapter = adapter_for("gmod", server)
        yield adapter, server
        await adapter.close()


@pytest.mark.parametrize("game", GAMES)
async def test_games_fulfil_the_contract(game: str) -> None:
    async with simulator(game) as server:
        await check_adapter(adapter_for(game, server))


async def test_the_scan_tells_the_games_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    servers = {game: simulator(game) for game in GAMES}
    for server in servers.values():
        await server.start()
    try:
        monkeypatch.setattr(common, "QUERY_PORTS", tuple(s.port for s in servers.values()))
        local = [IPv4Network("127.0.0.1/32")]
        for game, server in servers.items():
            found = await type(adapter_for(game, server)).discover(local, 0.2)
            assert [(item.adapter_id, item.port) for item in found] == [(game, server.port)]
    finally:
        for server in servers.values():
            server.stop()


@pytest.mark.parametrize(
    "cls",
    [
        InsurgencyAdapter,
        DayOfInfamyAdapter,
        Left4DeadAdapter,
        Left4Dead2Adapter,
        JabroniBrawlAdapter,
        MilitaryConflictVietnamAdapter,
    ],
)
def test_the_tables_are_consistent(cls: type[GameTypesInStatus]) -> None:
    assert cls.common_game_types == tuple(item.name for item in cls.game_types)
    assert len({item.key for item in cls.game_types}) == len(cls.game_types)
    for item in cls.game_types:
        assert item.maps, item.key
        assert all(cls.playable(name) and cls.table_name(name) == name for name in item.maps)


@pytest.mark.parametrize("game", GAMES)
async def test_nothing_from_outside_becomes_a_command(game: str) -> None:
    async with simulator(game) as server:
        adapter = adapter_for(game, server)
        known = next(item for item in await adapter.list_maps() if item.game_type)
        for target in (
            MapRef(f"{known.key}; quit", game_type=known.game_type),
            MapRef(f"{known.key}; quit"),
            MapRef(known.key, game_type="x; quit"),
        ):
            with pytest.raises(CommandRejectedError, match="cannot be sent"):
                await adapter.change_map(target)
        await adapter.close()
    assert not any("quit" in command for command in server.commands)
    assert server.map_changes == []


# --- Insurgency and Day of Infamy ------------------------------------------------------


async def test_insurgency_lists_every_map_with_its_game_types(
    insurgency: tuple[GameAdapter, InsurgencySimulator],
) -> None:
    adapter, _ = insurgency
    found = {(item.key, item.game_type) for item in await adapter.list_maps()}

    assert {("embassy", "Push"), ("embassy_night", "Push"), ("ministry", "Skirmish")} < found
    assert {kind for key, kind in found if key == "embassy_coop"} == {"Checkpoint"}
    assert ("ministry", "Push") not in found
    assert ("my_town", None) in found  # goes with every game type
    assert not adapter.playable("training")


async def test_a_playlist_does_not_get_in_the_way(
    insurgency: tuple[GameAdapter, InsurgencySimulator],
) -> None:
    adapter, server = insurgency

    await adapter.change_map(MapRef("embassy_night", game_type="Push"))

    status = await adapter.query()
    assert (status.map, status.game_type) == (MapRef("embassy_night"), "Push")
    assert server.playlist == "nwi/coop"  # set again by the configuration of the server

    with pytest.raises(CommandRejectedError, match="does not have the map"):
        await adapter.change_map(MapRef("lost", game_type="Push"))
    assert server.playlist == "nwi/coop"


async def test_a_restart_keeps_the_game_type(
    insurgency: tuple[GameAdapter, InsurgencySimulator],
) -> None:
    adapter, server = insurgency
    await adapter.change_map(MapRef("embassy", game_type="Hunt"))

    await adapter.restart(RestartMode.HARD)
    assert (server.current_map, server.mode) == ("embassy", "hunt")
    assert server.commands[-1] == "changelevel embassy hunt"

    await adapter.restart(RestartMode.SOFT)
    assert server.commands[-1] == "mp_restartgame 1"

    server.mode = "my_type"  # of a mod
    server._tag()
    assert (await adapter.query()).game_type == "my_type"
    await adapter.restart(RestartMode.HARD)
    assert server.commands[-1] == "changelevel embassy"


async def test_the_next_map_has_its_game_type(
    insurgency: tuple[GameAdapter, InsurgencySimulator],
) -> None:
    adapter, server = insurgency
    maps = [MapRef("embassy", game_type="Push"), MapRef("ministry", game_type="Skirmish")]

    await adapter.set_rotation(maps, 1)
    assert (await adapter.read_rotation()).next == maps[1]
    server.end_match()
    assert (server.current_map, server.mode) == ("ministry", "skirmish")
    assert (await adapter.read_rotation()).next is None

    await adapter.set_rotation([MapRef("my_town")])
    assert (await adapter.read_rotation()).next == MapRef("my_town")
    await adapter.set_rotation([])
    assert (await adapter.read_rotation()).next is None

    server.match.values["nextlevel"] = "a;echo b"
    assert (await adapter.read_rotation()).next is None
    file = await adapter.rotation_file([*maps, MapRef("my_town")], "")
    assert file.text == "embassy push\nministry skirmish\nmy_town\n"


async def test_limits_follow_the_game_type(
    insurgency: tuple[GameAdapter, InsurgencySimulator],
) -> None:
    adapter, _ = insurgency
    limits = await adapter.read_limits()
    assert limits.game_type == "Ambush"
    assert set(limits.values) == {"mp_timelimit", "mp_maxrounds", "mp_winlimit"}

    await adapter.change_map(MapRef("embassy_coop", game_type="Checkpoint"))
    limits = await adapter.read_limits()
    assert limits.game_type == "Checkpoint"
    assert set(limits.values) == {"mp_timelimit", "mp_maxrounds"}


# --- Left 4 Dead -----------------------------------------------------------------------


async def test_left_4_dead_sets_the_game_type_first() -> None:
    async with Left4DeadSimulator(password=PASSWORD) as server:
        adapter = adapter_for("l4d", server)
        assert (await adapter.query()).game_type == "Co-op"

        await adapter.change_map(MapRef("l4d_vs_farm01_hilltop", game_type="Versus"))
        assert server.commands[-2:] == [
            "mp_gamemode versus",
            "changelevel l4d_vs_farm01_hilltop",
        ]
        assert (await adapter.query()).game_type == "Versus"

        with pytest.raises(CommandRejectedError, match="does not have the map"):
            await adapter.change_map(MapRef("lost", game_type="Survival"))
        assert server.mode == "versus"  # as before
        assert server.fresh_starts == 0
        await adapter.close()


async def test_left_4_dead_2_starts_anew_only_for_another_game_type() -> None:
    async with Left4DeadSimulator(password=PASSWORD, second=True) as server:
        adapter = adapter_for("l4d2", server)

        await adapter.change_map(MapRef("c1m4_atrium", game_type="Co-op"))
        assert server.fresh_starts == 0
        await adapter.change_map(MapRef("c1m4_atrium", game_type="Scavenge"))
        assert (server.fresh_starts, server.commands[-1]) == (1, "map c1m4_atrium scavenge")
        assert (await adapter.query()).game_type == "Scavenge"
        await adapter.restart(RestartMode.HARD)
        assert (server.fresh_starts, server.mode) == (1, "scavenge")

        with pytest.raises(CommandRejectedError, match="does not have the map"):
            await adapter.change_map(MapRef("lost", game_type="Versus"))
        await adapter.close()


@pytest.mark.parametrize("game", ["l4d", "l4d2", "gmod"])
async def test_games_without_matches(game: str) -> None:
    async with simulator(game) as server:
        adapter = adapter_for(game, server)
        lacking = {Capability.LIMITS, Capability.ROTATION, Capability.RESTART_SOFT}
        assert lacking.isdisjoint(adapter.capabilities)
        with pytest.raises(UnsupportedError):
            await adapter.restart(RestartMode.SOFT)
        await adapter.close()


# --- Garry's Mod -----------------------------------------------------------------------


async def test_garrys_mod_changes_the_game_mode(
    gmod: tuple[GameAdapter, GarrysModSimulator],
) -> None:
    adapter, server = gmod
    assert (await adapter.query()).game_type == "Sandbox"
    found = {(item.key, item.game_type) for item in await adapter.list_maps()}
    assert found == {
        (level, mode)
        for level in ("gm_construct", "gm_flatgrass")
        for mode in ("Sandbox", "Trouble in Terrorist Town")
    }

    await adapter.change_map(MapRef("gm_flatgrass", game_type="Trouble in Terrorist Town"))
    status = await adapter.query()
    assert (status.map, status.game_type) == (MapRef("gm_flatgrass"), "Trouble in Terrorist Town")

    with pytest.raises(CommandRejectedError, match="does not have the map"):
        await adapter.change_map(MapRef("lost", game_type="Sandbox"))
    assert server.chosen == "terrortown"


async def test_garrys_mod_titles_come_from_the_server(
    gmod: tuple[GameAdapter, GarrysModSimulator],
) -> None:
    adapter, server = gmod
    server.modes["sandbox2"] = ("Sandbox", True)
    server.modes["bad; quit"] = ("Bad", True)

    kinds = {item.game_type for item in await adapter.list_maps()}
    assert kinds == {"Sandbox", "Sandbox (sandbox2)", "Trouble in Terrorist Town"}
    await adapter.change_map(MapRef("gm_construct", game_type="Sandbox (sandbox2)"))
    assert server.running == "sandbox2"
    assert (await adapter.query()).game_type == "Sandbox (sandbox2)"


async def test_garrys_mod_without_lua(gmod: tuple[GameAdapter, GarrysModSimulator]) -> None:
    adapter, server = gmod
    server.lua = False

    assert await adapter.list_maps() == [MapRef("gm_construct"), MapRef("gm_flatgrass")]
    await adapter.change_map(MapRef("gm_flatgrass"))
    assert (await adapter.query()).game_type == "Sandbox"
    assert [player.name for player in await adapter.list_players()] == ["Ada", "Bot01"]


async def test_garrys_mod_players(gmod: tuple[GameAdapter, GarrysModSimulator]) -> None:
    adapter, server = gmod
    ada, bot = await adapter.list_players()

    assert (ada.name, ada.team, ada.score, ada.ping) == ("Ada", "Terrorists", 7, 25)
    assert (bot.team, bot.score, bot.ping) == (None, 2, None)
    await adapter.kick(ada, "bye")
    assert server.player_commands.kicks == [(2, "bye")]


async def test_garrys_mod_takes_no_packet_that_looks_like_tls() -> None:
    """A command of 12 characters makes a packet of 22 bytes, the first byte of a TLS
    handshake; so does a password of 12 characters."""
    assert encode(1, 2, "mp_timelimit")[0] == 0x16
    padded = encode(1, 2, "mp_timelimit", avoid_tls_byte=True)
    assert (padded[0], len(padded)) == (0x17, 27)
    async with GarrysModSimulator(password="twelve chars") as server:
        adapter = adapter_for("gmod", server, "twelve chars")
        assert "Unknown command" in await adapter.console("mp_timelimit")
        assert "Unknown command" in await adapter.console("x" * 268)
        await adapter.close()

        wrong = adapter_for("gmod", server, "12characters")
        with pytest.raises(AuthenticationError):
            await wrong.console("status")
        await wrong.close()
    assert server.commands == ["mp_timelimit", "x" * 268]


# --- Black Mesa ------------------------------------------------------------------------


async def test_black_mesa_counts_seconds_and_names_the_next_map() -> None:
    identity = ("bms", "Black Mesa", 0, "100002")
    async with SourceSimulator(
        password=PASSWORD, game="css", identity=identity, maps=("dm_bounce", "dm_rail", "bm_c1a0a")
    ) as server:
        server.scripts = server.match.scripted = False
        adapter = adapter_for("blackmesa", server)
        fields: dict[str, LimitField] = {
            item.key: item for item in (await adapter.read_limits()).fields
        }
        assert (fields["mp_timelimit"].unit, fields["mp_timelimit"].most) == ("seconds", 9999)
        await adapter.set_rotation([MapRef("dm_rail")])
        assert server.commands[-1] == "nextlevel dm_rail"
        server.end_round()
        assert server.current_map == "dm_bounce"
        server.end_match()
        assert server.current_map == "dm_rail"
        assert [adapter.playable(name) for name in server.maps] == [True, True, False]
        await adapter.list_players()
        assert not any(command.startswith("script") for command in server.commands)
        await adapter.close()


def test_the_answer_may_end_inside_the_tags() -> None:
    server = InsurgencySimulator()
    whole = server.info()
    assert a2s.parse_info(whole).keywords.startswith("g:ambush,")
    for cut in (1, 20, len(server.tags) + 5):
        info = a2s.parse_info(whole[:-cut])
        assert (info.map, info.keywords) == ("embassy", "")


# --- Jabroni Brawl ---------------------------------------------------------------------


async def test_jabroni_brawl_sets_the_game_mode_before_the_map() -> None:
    async with JabroniBrawlSimulator(password=PASSWORD) as server:
        adapter = adapter_for("jbep3", server)
        found = {(item.key, item.game_type) for item in await adapter.list_maps()}
        assert {
            ("crossfire", "Deathmatch"),
            ("jb_well", "Team Mission"),
            ("my_arena", None),
        } < found
        assert ("jb_well", "Deathmatch") not in found
        assert not adapter.playable("test_jbgo")
        assert (await adapter.query()).game_type == "Battle Royale"

        await adapter.change_map(MapRef("jb_well", game_type="Team Mission"))
        assert (await adapter.query()).game_type == "Team Mission"
        assert (await adapter.read_rotation()).game_type == "Team Mission"
        with pytest.raises(CommandRejectedError, match="does not have"):
            await adapter.change_map(MapRef("jb_lost", game_type="Deathmatch"))
        assert server.chosen == "teammission"  # the next map keeps the game mode

        server.chosen = "hazardcourse"  # one LANPilot does not offer
        await adapter.restart(RestartMode.HARD)
        assert (await adapter.query()).game_type == "hz"
        await adapter.close()


# --- Military Conflict: Vietnam --------------------------------------------------------


async def test_a_server_without_answers_gets_what_works_without_them() -> None:
    async with ConflictVietnamSimulator(password=PASSWORD) as server:
        adapter = adapter_for("mcv", server)
        found = {(item.key, item.game_type) for item in await adapter.list_maps()}
        assert {("mcv_siege", "Conquest"), ("mcv_ruins", "Zombies")} < found
        assert ("mcv_ruins", "Conquest") not in found

        await adapter.change_map(MapRef("mcv_ruins", game_type="Zombies"))
        status = await adapter.query()
        assert (status.map, status.game_type) == (MapRef("mcv_ruins"), "Zombies")
        assert server.commands[-3:] == ["game_type 4", "game_mode 0", "changelevel mcv_ruins"]
        assert await adapter.console("version") == ""

        server.values.update(game_type="0", game_mode="12")
        await adapter.restart(RestartMode.HARD)
        assert (await adapter.query()).game_type is None  # not a name to show
        await adapter.close()


async def test_a_wrong_password_shows_although_nothing_is_answered() -> None:
    async with ConflictVietnamSimulator(password="another one") as server:
        adapter = adapter_for("mcv", server)
        with pytest.raises(AuthenticationError):
            await adapter.list_maps()
        await adapter.close()
