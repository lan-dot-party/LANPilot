"""The GoldSrc and Source games beyond Counter-Strike, against the simulators.

The engine code is tested with Counter-Strike (test_goldsrc.py, test_source.py); this file
checks what each further game sets: its id, its round restart, its images and its LAN scan.
"""

from ipaddress import IPv4Network
from typing import Literal

import pytest
from pydantic import SecretStr

from lanpilot.core.adapters import (
    BotMode,
    BotSettings,
    Capability,
    CommandRejectedError,
    DiscoveredServer,
    MapRef,
    RestartMode,
    UnsupportedError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.games.valve import common
from lanpilot.games.valve.goldsrc import GoldSrcConnection, GoldSrcEngine
from lanpilot.games.valve.goldsrcmods import (
    ActionHalfLifeAdapter,
    BaseDefenseAdapter,
    BrainBreadAdapter,
    DeathmatchClassicAdapter,
    NaturalSelectionAdapter,
    RicochetAdapter,
    SvenCoopAdapter,
    TheSpecialistsAdapter,
    VampireSlayerAdapter,
)
from lanpilot.games.valve.halflife import (
    ConditionZeroAdapter,
    DayOfDefeatAdapter,
    HalfLifeDeathmatchAdapter,
    OpposingForceAdapter,
    TeamFortressClassicAdapter,
)
from lanpilot.games.valve.source import SourceConnection, SourceEngine
from lanpilot.games.valve.sourcegames import (
    BlackMesaAdapter,
    DayOfDefeatSourceAdapter,
    HalfLife2DeathmatchAdapter,
    HalfLifeDeathmatchSourceAdapter,
    TeamFortress2Adapter,
)
from lanpilot.games.valve.sourcemods import (
    ActionSourceAdapter,
    BrainBread2Adapter,
    CodenameCureAdapter,
    DystopiaAdapter,
    EmpiresAdapter,
    FistfulOfFragsAdapter,
    IOSoccerAdapter,
    NoMoreRoomInHellAdapter,
    PiratesVikingsKnightsAdapter,
    SourceFortsClassicAdapter,
    TeamFortress2ClassifiedAdapter,
    ZombieMasterRebornAdapter,
    ZombiePanicAdapter,
)
from lanpilot.games.valve.won import CounterStrike15Adapter, HalfLifeWonAdapter
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.goldsrc import GoldSrcSimulator
from lanpilot.testing.source import DEFAULT_MAPS, SourceSimulator

PASSWORD = "rcon-s3cret"
LOCAL = [IPv4Network("127.0.0.1/32")]

# Adapter, game folder, game name, app id and round restart, as the real servers reported
# them (docs/games/valve.md).
GOLDSRC_GAMES = [
    (HalfLifeDeathmatchAdapter, "valve", "Half-Life", 70, None),
    (TeamFortressClassicAdapter, "tfc", "Team Fortress Classic", 20, None),
    (DayOfDefeatAdapter, "dod", "Day of Defeat", 30, "mp_clan_restartround 1"),
    (OpposingForceAdapter, "gearbox", "Opposing Force", 50, None),
    (ConditionZeroAdapter, "czero", "Condition Zero", 80, "sv_restart 1"),
    (RicochetAdapter, "ricochet", "Ricochet", 60, None),
    (DeathmatchClassicAdapter, "dmc", "DMC", 40, None),
    (SvenCoopAdapter, "svencoop", "Sven Co-op 5.26", 0, None),
    (NaturalSelectionAdapter, "ns", "NS v3.2.0", 70, None),
    (TheSpecialistsAdapter, "ts", "The Specialists (DM)", 70, None),
    (ActionHalfLifeAdapter, "action", "Action Teamplay w/o rounds", 70, None),
    (BrainBreadAdapter, "brainbread", "BrainBread", 70, None),
    (BaseDefenseAdapter, "bdef", "Base Defense", 0, None),
    (VampireSlayerAdapter, "vs", "Vampire Slayer", 70, None),
]


ENGINES: dict[str, Literal["rehlds", "svencoop"]] = {"action": "rehlds", "svencoop": "svencoop"}


def goldsrc_simulator(folder: str, game: str, app_id: int) -> GoldSrcSimulator:
    return GoldSrcSimulator(
        password=PASSWORD,
        folder=folder,
        game=game,
        app_id=app_id,
        hostname=f"{game} server",
        engine=ENGINES.get(folder, "hlds"),
    )


def goldsrc_adapter(cls: type[GoldSrcEngine], server: GoldSrcSimulator) -> GoldSrcEngine:
    return cls(
        GoldSrcConnection(host="127.0.0.1", port=server.port, rcon_password=SecretStr(PASSWORD))
    )


@pytest.mark.parametrize(("cls", "folder", "game", "app_id", "soft"), GOLDSRC_GAMES)
async def test_goldsrc_game_fulfils_the_contract(
    cls: type[GoldSrcEngine], folder: str, game: str, app_id: int, soft: str | None
) -> None:
    async with goldsrc_simulator(folder, game, app_id) as server:
        await check_adapter(goldsrc_adapter(cls, server))


@pytest.mark.parametrize(("cls", "folder", "game", "app_id", "soft"), GOLDSRC_GAMES)
def test_goldsrc_game_is_registered(
    cls: type[GoldSrcEngine], folder: str, game: str, app_id: int, soft: str | None
) -> None:
    assert load_registry().get(cls.id) is cls
    assert (Capability.RESTART_SOFT in cls.capabilities) == (soft is not None)
    assert cls.soft_restart_command == soft


@pytest.mark.parametrize(("cls", "folder", "game", "app_id", "soft"), GOLDSRC_GAMES)
async def test_goldsrc_restarts(
    cls: type[GoldSrcEngine], folder: str, game: str, app_id: int, soft: str | None
) -> None:
    async with goldsrc_simulator(folder, game, app_id) as server:
        adapter = goldsrc_adapter(cls, server)
        await adapter.restart(RestartMode.HARD)
        if soft is None:
            with pytest.raises(UnsupportedError):
                await adapter.restart(RestartMode.SOFT)
        else:
            await adapter.restart(RestartMode.SOFT)
    assert server.restarts == ["hard"] if soft is None else ["hard", "soft"]
    assert server.commands[-1] == ("restart" if soft is None else soft)


async def test_goldsrc_games_are_told_apart_by_the_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    servers = [
        goldsrc_simulator(folder, game, app_id) for _, folder, game, app_id, _ in GOLDSRC_GAMES
    ]
    for server in servers:
        await server.start()
    try:
        monkeypatch.setattr(common, "QUERY_PORTS", tuple(server.port for server in servers))
        found = {cls.id: await cls.discover(LOCAL, 0.2) for cls, *_ in GOLDSRC_GAMES}
    finally:
        for server in servers:
            server.stop()
    assert found == {
        cls.id: [DiscoveredServer(cls.id, "127.0.0.1", server.port, name=f"{game} server")]
        for (cls, _, game, _, _), server in zip(GOLDSRC_GAMES, servers, strict=True)
    }


def test_image_sources_name_each_game() -> None:
    lookups = {cls.id: dict(cls.image_lookup) for cls, *_ in GOLDSRC_GAMES}
    assert lookups == {
        "hldm": {"gametracker": "hl", "gamebanana": "34"},
        "tfc": {"gametracker": "tfc", "gamebanana": "284"},
        "dod": {"gametracker": "dod", "gamebanana": "11"},
        "opfor": {"gametracker": "hl", "gamebanana": "262"},
        "czero": {"gametracker": "czero", "gamebanana": "7"},
        "ricochet": {"gametracker": "hl", "gamebanana": "270"},
        "dmc": {"gametracker": "hl", "gamebanana": "558"},
        "svencoop": {"gametracker": "hl", "gamebanana": "54"},
        "ns": {"gametracker": "hl", "gamebanana": "152"},
        "ts": {"gametracker": "hl", "gamebanana": "62"},
        "ahl": {"gametracker": "hl", "gamebanana": "1218"},
        "brainbread": {"gametracker": "hl", "gamebanana": "39"},
        "bdef": {"gametracker": "hl", "gamebanana": "6368"},
        "vs": {"gametracker": "hl", "gamebanana": "5345"},
    }


async def test_a_new_order_on_sven_coop_counts_for_the_next_map() -> None:
    async with goldsrc_simulator("svencoop", "Sven Co-op 5.26", 0) as server:
        adapter = goldsrc_adapter(SvenCoopAdapter, server)
        maps = [MapRef(name) for name in ("cs_italy", "de_nuke", "cs_office")]

        await adapter.set_rotation(maps, 1)

        played = []
        for _ in range(4):
            server.end_match()
            played.append(server.current_map)
        assert played == ["de_nuke", "cs_office", "cs_italy", "de_nuke"]


async def test_a_new_order_on_brainbread_counts_one_map_later() -> None:
    async with goldsrc_simulator("brainbread", "BrainBread", 70) as server:
        picked = server.picked

        await goldsrc_adapter(BrainBreadAdapter, server).set_rotation([MapRef("cs_italy")])

        server.end_match()
        assert server.current_map == picked
        server.end_match()
        assert server.current_map == "cs_italy"


WON_GAMES = [
    (CounterStrike15Adapter, "cstrike", "CounterStrike"),
    (HalfLifeWonAdapter, "valve", "Half-Life"),
]


def won_simulator(folder: str, game: str) -> GoldSrcSimulator:
    return GoldSrcSimulator(
        password=PASSWORD, folder=folder, game=game, hostname=f"{game} server", engine="won"
    )


@pytest.mark.parametrize(("cls", "folder", "game"), WON_GAMES)
async def test_game_without_steam_fulfils_the_contract(
    cls: type[GoldSrcEngine], folder: str, game: str
) -> None:
    assert load_registry().get(cls.id) is cls
    async with won_simulator(folder, game) as server:
        adapter = goldsrc_adapter(cls, server)
        await check_adapter(adapter)
        status = await adapter.query()
    assert (status.name, status.players, status.max_players) == (f"{game} server", 3, 16)
    assert status.map is not None


async def test_a_kick_without_steam_has_a_space_before_the_user_id() -> None:
    async with won_simulator("cstrike", "CounterStrike") as server:
        adapter = goldsrc_adapter(CounterStrike15Adapter, server)
        player, *others = await adapter.list_players()

        await adapter.kick(player, "too; loud")

        assert server.commands[-1] == f"kick # {player.id} too loud"
        assert [item.id for item in await adapter.list_players()] == [item.id for item in others]


async def test_the_scan_tells_games_without_steam_from_the_later_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with (
        won_simulator("cstrike", "CounterStrike") as cs15,
        won_simulator("valve", "Half-Life") as hlwon,
        won_simulator("some_mod", "Some mod") as mod,
        goldsrc_simulator("cstrike", "Counter-Strike", 10) as cs16,
        goldsrc_simulator("valve", "Half-Life", 70) as hldm,
    ):
        servers = {"cs15": cs15, "hlwon": hlwon, "cs16": cs16, "hldm": hldm}
        ports = (*(server.port for server in servers.values()), mod.port)
        monkeypatch.setattr(common, "QUERY_PORTS", ports)
        found = await common.find_servers(LOCAL, 0.2)

    assert {item.adapter_id: item.port for item in found} == {
        adapter_id: server.port for adapter_id, server in servers.items()
    }


async def test_rehlds_shows_the_map_cycle_file() -> None:
    async with goldsrc_simulator("cstrike", "Counter-Strike", 10) as server:
        server.engine = "rehlds"
        server.files["mapcycle.txt"] = "// Friday\nde_nuke\nde_dust2\n"

        found = await goldsrc_adapter(RicochetAdapter, server).read_rotation()

        assert [item.key for item in found.maps] == ["de_nuke", "de_dust2"]
        assert found.source.startswith("// Friday\n")
        assert server.match.values["motdfile"] == "motd.txt"
        assert server.files["motd.txt"] == "Welcome!\n"


# --- Source --------------------------------------------------------------------------------

# Adapter and what its server answers to the status query (docs/games/valve.md).
SOURCE_GAMES = [
    (DayOfDefeatSourceAdapter, ("dod", "Day of Defeat", 300, "11003710")),
    (HalfLife2DeathmatchAdapter, ("hl2mp", "Half-Life 2 Deathmatch", 320, "10889068")),
    (TeamFortress2Adapter, ("tf", "Team Fortress", 440, "11138802")),
    (
        HalfLifeDeathmatchSourceAdapter,
        ("hl1mp", "Half-Life Deathmatch: Source", 360, "11345314"),
    ),
    (BlackMesaAdapter, ("bms", "Black Mesa", 0, "100002")),
    (NoMoreRoomInHellAdapter, ("nmrih", "NMRiH: Classic", 0, "1.1.5.0")),
    (ZombiePanicAdapter, ("zps", "ZPS 3.3.1", 17500, "3108")),
    (FistfulOfFragsAdapter, ("fof", "Shootout", 0, "649")),
    (TeamFortress2ClassifiedAdapter, ("tf2classified", "Team Fortress", 0, "5208")),
    (CodenameCureAdapter, ("cure", "Codename CURE", 0, "5000002")),
    (DystopiaAdapter, ("dystopia", "Dystopia", 17580, "1.5.9.117")),
    (EmpiresAdapter, ("empires", "Empires", 17740, "2.39.4.3522")),
    (IOSoccerAdapter, ("iosoccer", "IOSoccer", 0, "1.0.1.02")),
    (PiratesVikingsKnightsAdapter, ("pvkii", "PVKII: Booty", 17570, "1.0.1.1")),
    (SourceFortsClassicAdapter, ("sfclassic", "SourceForts Classic V1.0", 0, "4630212")),
    (
        ZombieMasterRebornAdapter,
        ("zombie_master_reborn", "Zombie Master: Reborn b6", 0, "6630498"),
    ),
    (BrainBread2Adapter, ("brainbread2", "BrainBread 2", 0, "1.0.5.1")),
    (ActionSourceAdapter, ("ahl2", "Action: Source", 0, "0.0.08")),
]
#: The command for the round restart, where it is another one than mp_restartgame 1.
SOFT_RESTARTS = {
    "dystopia": "map_restart",
    "iosoccer": "sv_restart 0",
    "zmr": "roundrestart",
    **dict.fromkeys(["hldms", "blackmesa", "nmrih", "zps", "fof", "cure", "empires"]),
    **dict.fromkeys(["pvkii", "sfclassic", "brainbread2", "actionsource"]),
}


def source_simulator(identity: tuple[str, str, int, str]) -> SourceSimulator:
    # What is played on BrainBread 2 stands in the map's name.
    maps = (
        ("bba_ambit", "bbc_farm", "bbe_rooftop") if identity[0] == "brainbread2" else DEFAULT_MAPS
    )
    return SourceSimulator(
        password=PASSWORD,
        game="css",
        maps=maps,
        identity=identity,
        hostname=f"{identity[1]} server",
    )


def source_adapter(cls: type[SourceEngine], server: SourceSimulator) -> SourceEngine:
    connection = SourceConnection(
        host="127.0.0.1", port=server.port, rcon_password=SecretStr(PASSWORD)
    )
    return cls(connection)


@pytest.mark.parametrize(("cls", "identity"), SOURCE_GAMES)
async def test_source_game_fulfils_the_contract(
    cls: type[SourceEngine], identity: tuple[str, str, int, str]
) -> None:
    async with source_simulator(identity) as server:
        adapter = source_adapter(cls, server)
        try:
            await check_adapter(adapter)
        finally:
            await adapter.close()


@pytest.mark.parametrize(("cls", "identity"), SOURCE_GAMES)
async def test_source_game_restarts_the_match_and_reloads_the_level(
    cls: type[SourceEngine], identity: tuple[str, str, int, str]
) -> None:
    assert load_registry().get(cls.id) is cls
    async with source_simulator(identity) as server:
        adapter = source_adapter(cls, server)
        soft = SOFT_RESTARTS.get(cls.id, "mp_restartgame 1")
        assert cls.soft_restart_command == soft
        assert (Capability.RESTART_SOFT in cls.capabilities) == (soft is not None)
        try:
            if soft:
                await adapter.restart(RestartMode.SOFT)
            await adapter.restart(RestartMode.HARD)
        finally:
            await adapter.close()
    expected = [soft] if soft else []
    assert server.commands == [*expected, f"changelevel {server.maps[0]}"]


async def test_source_games_are_told_apart_by_the_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    servers = [source_simulator(identity) for _, identity in SOURCE_GAMES]
    for server in servers:
        await server.start()
    try:
        monkeypatch.setattr(common, "QUERY_PORTS", tuple(server.port for server in servers))
        found = {cls.id: await cls.discover(LOCAL, 0.2) for cls, _ in SOURCE_GAMES}
    finally:
        for server in servers:
            server.stop()
    assert found == {
        cls.id: [DiscoveredServer(cls.id, "127.0.0.1", server.port, name=f"{identity[1]} server")]
        for (cls, identity), server in zip(SOURCE_GAMES, servers, strict=True)
    }


def test_source_image_sources_name_each_game() -> None:
    lookups = {cls.id: dict(cls.image_lookup) for cls, _ in SOURCE_GAMES}
    assert lookups == {
        "dods": {"gametracker": "dods", "gamebanana": "10"},
        "hl2dm": {"gametracker": "hl2dm", "gamebanana": "5"},
        "tf2": {"gametracker": "tf2", "gamebanana": "297"},
        "hldms": {"gametracker": "hl", "gamebanana": "1378"},
        "blackmesa": {"gamebanana": "12"},
        "nmrih": {"gamebanana": "124"},
        "zps": {"gamebanana": "119"},
        "fof": {"gamebanana": "1999"},
        "tf2c": {"gametracker": "tf2", "gamebanana": "5418"},
        "cure": {"gamebanana": "5483"},
        "dystopia": {"gamebanana": "143"},
        "empires": {"gamebanana": "231"},
        "iosoccer": {"gamebanana": "6705"},
        "pvkii": {"gamebanana": "236"},
        "sfclassic": {"gametracker": "hl2dm", "gamebanana": "142"},
        "zmr": {"gametracker": "hl2dm", "gamebanana": "353"},
        "brainbread2": {"gamebanana": "5681"},
        "actionsource": {},
    }


async def test_zombie_panic_takes_its_players_from_users() -> None:
    async with source_simulator(("zps", "ZPS 3.3.1", 17500, "3108")) as server:
        # A quotation mark in a name does not end it.
        server.player_commands.roster[1].name = 'x" 9:9:"y'
        adapter = source_adapter(ZombiePanicAdapter, server)
        try:
            players = await adapter.list_players()
            await adapter.kick(players[0], 'go; "home"')
        finally:
            await adapter.close()

    assert [(item.id, item.name, item.can_ban) for item in players] == [
        ("2", "Ada", False),
        ("3", 'x" 9:9:"y', False),
    ]
    assert server.player_commands.kicks == [(2, "go home")]


async def test_dystopia_takes_a_number_of_bots_and_refuses_other_settings() -> None:
    async with source_simulator(("dystopia", "Dystopia", 17580, "1.5.9.117")) as server:
        adapter = source_adapter(DystopiaAdapter, server)
        try:
            wanted = BotSettings(4, BotMode.FIXED, "configured")
            await adapter.set_bots(wanted)
            assert await adapter.read_bots() == wanted
            for refused in (
                BotSettings(4, BotMode.FILL, "configured"),
                BotSettings(4, BotMode.FIXED, "3; quit"),
            ):
                with pytest.raises(CommandRejectedError):
                    await adapter.set_bots(refused)
        finally:
            await adapter.close()
    assert [item for item in server.commands if " " in item] == ["bot_quota 4"]


async def test_classified_names_its_four_teams() -> None:
    async with source_simulator(("tf2classified", "Team Fortress", 0, "5208")) as server:
        for player, team in zip(server.player_commands.roster, (4, 5), strict=True):
            player.team = team
        adapter = source_adapter(TeamFortress2ClassifiedAdapter, server)
        try:
            assert [item.team for item in await adapter.list_players()] == ["Green", "Yellow"]
        finally:
            await adapter.close()


@pytest.mark.parametrize(
    ("cls", "identity", "numbers", "names"),
    [
        (IOSoccerAdapter, ("iosoccer", "IOSoccer", 0, "1.0.1.02"), (2, 3), ["Home", "Away"]),
        (
            PiratesVikingsKnightsAdapter,
            ("pvkii", "PVKII: Booty", 17570, "1.0.1.1"),
            (4, 2),
            ["Knights", "Pirates"],
        ),
    ],
)
async def test_games_with_scripts_name_their_teams(
    cls: type[SourceEngine],
    identity: tuple[str, str, int, str],
    numbers: tuple[int, int],
    names: list[str],
) -> None:
    async with source_simulator(identity) as server:
        for player, team in zip(server.player_commands.roster, numbers, strict=True):
            player.team = team
        adapter = source_adapter(cls, server)
        try:
            assert [item.team for item in await adapter.list_players()] == names
        finally:
            await adapter.close()


async def test_brainbread_2_has_a_time_limit_for_every_kind_of_map() -> None:
    async with source_simulator(("brainbread2", "BrainBread 2", 0, "1.0.5.1")) as server:
        server.maps.append("example_map")
        adapter = source_adapter(BrainBread2Adapter, server)
        try:
            found = {item.key: item.game_type for item in await adapter.list_maps()}
            assert found["bbc_farm"] == "Objective" and found["example_map"] is None
            for item, field in (
                ("bba_ambit", "mp_timelimit_arena"),
                ("bbe_rooftop", "mp_timelimit_elimination"),
            ):
                await adapter.change_map(MapRef(item))
                limits = await adapter.read_limits()
                assert limits.game_type == found[item] == (await adapter.query()).game_type
                assert [(entry.key, entry.least) for entry in limits.fields] == [(field, 10)]
            await adapter.change_map(MapRef("example_map"))
            assert (await adapter.read_limits()).fields == ()
        finally:
            await adapter.close()
