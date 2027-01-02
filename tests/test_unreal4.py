"""Insurgency: Sandstorm, Operation: Harsh Doorstop, MORDHAU, Squad and Squad 44.

The games' own tests are in test_unreal4_squad.py (docs/games/unreal4.md).
"""

from __future__ import annotations

from ipaddress import IPv4Network
from typing import Any

import pytest
from pydantic import SecretStr

from lanpilot.core.adapters import (
    AuthenticationError,
    BotMode,
    BotSettings,
    CommandRejectedError,
    GameAdapter,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.core.commands import clean_commands
from lanpilot.games.unreal4 import harshdoorstop, sandstorm
from lanpilot.games.unreal4.common import UnrealConnection
from lanpilot.games.unreal4.harshdoorstop import HarshDoorstopAdapter, HarshDoorstopConnection
from lanpilot.games.unreal4.mordhau import MordhauAdapter, MordhauConnection
from lanpilot.games.unreal4.sandstorm import SandstormAdapter, SandstormConnection
from lanpilot.games.unreal4.squad import (
    Squad44Adapter,
    Squad44Connection,
    SquadAdapter,
    SquadConnection,
)
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.unreal4 import (
    HarshDoorstopSimulator,
    MordhauSimulator,
    SandstormSimulator,
    Squad44Simulator,
    SquadSimulator,
)

HERE = [IPv4Network("127.0.0.1/32")]
PASSWORD = "secret-word"
PLAYERS = {"Anna": "76561197960265729", "Bernd | B": "76561197960265730"}
Simulator = (
    SandstormSimulator
    | HarshDoorstopSimulator
    | MordhauSimulator
    | SquadSimulator
    | Squad44Simulator
)
GAMES = ("sandstorm", "harshdoorstop", "mordhau", "squad", "squad44")
# Squad has no Steam query; the first two have maps that load.
QUERY_GAMES = ("sandstorm", "harshdoorstop", "mordhau", "squad44")
LOADING_GAMES = ("sandstorm", "harshdoorstop")
ADAPTERS = (SandstormAdapter, HarshDoorstopAdapter, MordhauAdapter, SquadAdapter, Squad44Adapter)


def make(game: str) -> Any:
    sims: dict[str, type[Simulator]] = {
        "sandstorm": SandstormSimulator,
        "harshdoorstop": HarshDoorstopSimulator,
        "mordhau": MordhauSimulator,
        "squad": SquadSimulator,
        "squad44": Squad44Simulator,
    }
    return sims[game](password=PASSWORD, players=PLAYERS)


def adapter(server: Simulator, password: str = PASSWORD) -> Any:
    """The adapter of a simulator; ``Any``, since the tests use what the games have of their own."""
    secret = SecretStr(password)
    if isinstance(server, SquadSimulator):
        return SquadAdapter(
            SquadConnection(host="127.0.0.1", port=server.rcon_port, rcon_password=secret)
        )
    kinds: dict[type, tuple[type[GameAdapter], type[UnrealConnection]]] = {
        SandstormSimulator: (SandstormAdapter, SandstormConnection),
        HarshDoorstopSimulator: (HarshDoorstopAdapter, HarshDoorstopConnection),
        MordhauSimulator: (MordhauAdapter, MordhauConnection),
        Squad44Simulator: (Squad44Adapter, Squad44Connection),
    }
    game, kind = kinds[type(server)]
    settings = kind(
        host="127.0.0.1", port=server.port, rcon_port=server.rcon_port, rcon_password=secret
    )
    return game(settings)


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lanpilot.games.unreal4.common.QUERY_TIMEOUT_SECONDS", 0.2)
    # The simulators know a few maps only; the real table has all of the game's.
    monkeypatch.setattr(
        harshdoorstop, "STOCK_MAPS", {"OmahaBeach": "Omaha Beach", "Carentan": "Carentan"}
    )


# --- both -----------------------------------------------------------------------------------


@pytest.mark.parametrize("game", GAMES)
async def test_the_contract(game: str) -> None:
    async with make(game) as server:
        await check_adapter(adapter(server))
        assert server.messages[0] == "hello"
        assert len(server.messages) == 3
        assert server.connections <= 2


def test_they_are_registered() -> None:
    registry = load_registry()
    for item in ADAPTERS:
        assert registry.get(item.id) is item


@pytest.mark.parametrize("game", GAMES)
async def test_players_kick_and_ban(game: str) -> None:
    async with make(game) as server:
        client = adapter(server)
        anna, bernd = await client.list_players()
        assert (anna.name, bernd.name) == ("Anna", "Bernd | B")
        await client.kick(anna, 'too "loud"\nquit')
        assert server.kicked == {"Anna": "too loud quit"}
        await client.ban(bernd)
        assert list(server.banned) == ["Bernd | B"]
        with pytest.raises(CommandRejectedError, match="Anna"):
            await client.kick(anna)
        with pytest.raises(CommandRejectedError):
            await client.kick(Player(id="1; quit", name="x"))
        await client.close()


@pytest.mark.parametrize("game", QUERY_GAMES)
async def test_status_works_without_the_password(game: str) -> None:
    async with make(game) as server:
        client = adapter(server, "wrong")
        for _ in range(3):
            status = await client.query()
            assert status.players == 2
            assert status.map is not None
        with pytest.raises(AuthenticationError):
            await client.list_maps()
        await client.close()
        assert server.bad_passwords == 1


@pytest.mark.parametrize("game", GAMES)
async def test_a_wrong_password_is_sent_only_once(game: str) -> None:
    async with make(game) as server:
        client = adapter(server, "wrong")
        for _ in range(3):
            with pytest.raises(AuthenticationError):
                await client.list_players()
        await client.close()
        assert server.bad_passwords == 1


@pytest.mark.parametrize("game", GAMES)
async def test_a_server_that_is_off(game: str) -> None:
    server = make(game)
    await server.start()
    await server.stop()
    client = adapter(server)
    with pytest.raises(ServerUnreachableError):
        await client.query()
    await client.close()


@pytest.mark.parametrize(
    ("game", "line"),
    [
        *((game, line) for game in GAMES for line in ("quit", " EXIT", "exit now")),
        *((game, "quit_x") for game in LOADING_GAMES),
        ("mordhau", "shutdown"),
        ("squad", "AdminKillServer 1"),
        ("squad44", " adminkillserver"),
    ],
)
async def test_the_console_does_not_end_the_server(game: str, line: str) -> None:
    async with make(game) as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.console(line)
        await client.close()
        assert server.commands == []


@pytest.mark.parametrize("game", LOADING_GAMES)
async def test_a_map_change_waits_for_the_one_before(game: str) -> None:
    async with make(game) as server:
        client = adapter(server)
        target = (await client.list_maps())[-1]
        server.loading = True
        with pytest.raises(CommandRejectedError, match="loading a map"):
            await client.change_map(target)
        with pytest.raises(CommandRejectedError, match="loading a map"):
            await client.restart(RestartMode.HARD)
        assert (await client.query()).players == 2
        assert server.travels == []
        server.loading = False  # and the status is complete again at once
        status = await client.query()
        assert status.map is not None and status.map.name in ("Hideout", "Omaha Beach")
        await client.close()


@pytest.mark.parametrize("game", GAMES)
async def test_an_unknown_map(game: str) -> None:
    async with make(game) as server:
        client = adapter(server)
        for key in ("Nowhere", "a b", "x;quit"):
            with pytest.raises(CommandRejectedError):
                await client.change_map(MapRef(key))
        assert server.travels == []
        await client.close()


@pytest.mark.parametrize("game", GAMES)
async def test_the_command_list(game: str) -> None:
    async with make(game) as server:
        client = adapter(server)
        found = await client.list_commands()
        assert len(clean_commands(found).commands) == len(found.commands) > 1
        await client.close()


# --- Sandstorm ------------------------------------------------------------------------------


async def test_scenarios_are_levels_with_game_types() -> None:
    async with SandstormSimulator(password=PASSWORD) as server:
        client = adapter(server)
        found = [(item.key, item.name, item.game_type) for item in await client.list_maps()]
        assert found == [
            ("Town", "Hideout", "Checkpoint (Security)"),
            ("Town", "Hideout", "Push (Insurgents)"),
            ("Farmhouse", "Farmhouse", "Skirmish"),
            ("Farmhouse", "Farmhouse", "Team Deathmatch"),
        ]
        await client.change_map(MapRef("Town", game_type="Push (Insurgents)"))
        status = await client.query()
        assert status.map == MapRef("Town", name="Hideout")
        assert status.game_type == "Push (Insurgents)"
        assert status.details == {"Version": "374269"}
        await client.change_map(MapRef("Farmhouse"))
        assert server.scenario == "Scenario_Farmhouse_Skirmish"
        with pytest.raises(CommandRejectedError):
            await client.change_map(MapRef("Farmhouse", game_type="Push (Insurgents)"))
        await client.restart(RestartMode.HARD)
        assert server.travels[-2:] == ["Scenario_Farmhouse_Skirmish"] * 2
        await client.restart(RestartMode.SOFT)
        assert server.rounds == 1
        await client.close()


def test_scenarios_of_mods() -> None:
    line = "{} (level: {}, gamemode: Class'/Game/Mods/X.{}')\n"
    text = (
        line.format("Scenario_OldTown_BigWar", "OldTown", "BP_BigWar_C")
        + line.format("Strange", "Strange", "Odd_C")
        + line.format("Scenario_Gap_Domination_East", "Gap", "DominationGameMode")
        + line.format("Scenario_Gap_Other_East", "Gap", "DominationGameMode")
        + line.format("Bad;name", "Gap", "DominationGameMode")
        + line.format("Scneario_Citadel_TDM_Small", "Citadel", "INSTeamDeathmatchGameMode")
        + "junk\n"
    )
    found = sandstorm.parse_scenarios(text)
    assert [(item.map.key, item.map.name, item.map.game_type) for item in found] == [
        ("OldTown", "Old Town", "Big War"),
        ("Strange", "Strange", "Strange"),
        ("Gap", "Gap", "Domination (East)"),
        ("Gap", "Gap", "Scenario_Gap_Other_East"),
    ]


async def test_a_map_list_longer_than_a_packet() -> None:
    mode = "Class'/Script/Insurgency.INSPushGameMode'"
    many = {f"Scenario_Level{at}_Push_Security": (f"Level{at}", mode) for at in range(300)}
    async with SandstormSimulator(password=PASSWORD, scenarios=many) as server:
        client = adapter(server)
        assert len(await client.list_maps()) == 300
        await client.close()


async def test_soldiers_of_the_computer_are_no_players() -> None:
    async with make("sandstorm") as server:
        client = adapter(server)
        players = await client.list_players()
        assert [(item.id, item.score) for item in players] == [
            ("76561197960265729", 10),
            ("76561197960265730", 20),
        ]
        server.players.clear()
        assert await client.list_players() == []
        await client.close()


@pytest.mark.parametrize(
    "rows", ["x\t | A\t | 7656\t | ip\t | 5\t |", "1\t | A\tB\t | 1\t | 2\t | 3"]
)
def test_player_rows_that_cannot_be_read(rows: str) -> None:
    with pytest.raises(ProtocolError):
        sandstorm.parse_players(f"ID\t | Name\t | NetID\n====\n{rows}")
    with pytest.raises(ProtocolError):
        sandstorm.parse_players("junk")


def test_a_player_without_a_usable_id() -> None:
    (player,) = sandstorm.parse_players("ID | NetID\n====\n3\t | A\t | a b\t | ip\t | 5\t | ")
    assert (player.id, player.can_kick, player.can_ban) == ("3", False, False)


# --- Harsh Doorstop -------------------------------------------------------------------------


async def test_bots_keep_the_server_awake() -> None:
    async with HarshDoorstopSimulator(password=PASSWORD) as server:
        client = adapter(server)
        for count in (4, 2, 3):
            wanted = BotSettings(count, BotMode.FIXED, "server")
            await client.set_bots(wanted)
            assert await client.read_bots() == wanted
            assert not server.sleeps
        players = await client.list_players()
        assert all(item.bot and item.can_kick and not item.can_ban for item in players)
        assert (await client.query()).players == 3
        await client.set_bots(BotSettings(0, BotMode.FIXED, "server"))
        assert server.sleeps and not server.bots
        await client.close()


async def test_a_server_in_lan_mode_has_no_steam_query() -> None:
    async with make("harshdoorstop") as server:
        server.query = False
        client = adapter(server)
        status = await client.query()
        assert (status.name, status.players, status.max_players) == ("My Harsh Doorstop", 2, 10)
        assert status.map == MapRef("OmahaBeach", name="Omaha Beach")
        await client.close()


async def test_maps_with_and_without_a_title() -> None:
    async with HarshDoorstopSimulator(password=PASSWORD) as server:
        client = adapter(server)
        server.map = "LamDong"
        assert (await client.query()).map == MapRef("LamDong", name="Lam Dong")
        server.map = "Carentan_Skirmish_Church"
        assert (await client.query()).map == MapRef(server.map, name="Carentan: Church")
        server.map = "WorkshopMap"
        assert (await client.list_maps())[-1] == MapRef("WorkshopMap", name="Somebody's Map")
        await client.restart(RestartMode.HARD)
        assert server.travels == ["WorkshopMap"]
        await client.close()


def test_a_name_cannot_pretend_to_be_the_status() -> None:
    text = (
        "Server Name: x\nMap: A [A]\n1 Human Players, 0 Bots, 0 Spectators\n"
        "256\tMap: B [B]      7656\nMap: C [C]\n9 Human Players, 9 Bots, 0 Spectators\n"
    )
    report = harshdoorstop.parse_status(text)
    assert report.map is not None and report.map.key == "A"
    assert (report.humans, [item.name for item in report.players]) == (1, ["Map: B [B]"])
    with pytest.raises(ProtocolError):
        harshdoorstop.parse_status("Server Name: x")


# --- LAN scan -------------------------------------------------------------------------------


@pytest.mark.parametrize("game", QUERY_GAMES)
async def test_the_scan_finds_it(game: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async with make(game) as server:
        client = adapter(server)
        monkeypatch.setattr(type(client), "query_port", server.port)
        (found,) = await type(client).discover(HERE, 0.2)
        assert (found.adapter_id, found.port) == (client.id, server.port)
        monkeypatch.setattr(type(client), "folder", "other")
        assert await type(client).discover(HERE, 0.2) == []
        await client.close()
