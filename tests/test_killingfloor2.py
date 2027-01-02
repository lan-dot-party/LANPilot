"""Killing Floor 2: the adapter against a simulator of the game's WebAdmin
(docs/games/killing-floor-2.md)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from pydantic import SecretStr

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    DiscoveredServer,
    MapRef,
    ProtocolError,
    RestartMode,
    UnsupportedError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.core.commands import clean_commands
from lanpilot.core.transports.uweb import parse
from lanpilot.games.unreal import killingfloor2, ue3admin
from lanpilot.games.unreal.killingfloor2 import KillingFloor2Adapter, KillingFloor2Connection
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.killingfloor2 import URL, KF2Simulator

PASSWORD = "kf2-s3cret"
SURVIVAL = {"game_class": "KFGameContent.KFGameInfo_Survival"}


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ue3admin, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(KillingFloor2Adapter, "kick_seconds", 0.2)


@pytest.fixture
async def server() -> AsyncIterator[KF2Simulator]:
    async with KF2Simulator(password=PASSWORD) as simulator:
        yield simulator


def adapter(server: KF2Simulator, password: str = PASSWORD) -> KillingFloor2Adapter:
    settings = KillingFloor2Connection(
        host="127.0.0.1", port=server.web_port, password=SecretStr(password)
    )
    return KillingFloor2Adapter(settings)


async def test_the_contract(server: KF2Simulator) -> None:
    await check_adapter(adapter(server))


def test_it_is_registered() -> None:
    assert load_registry().get("kf2") is KillingFloor2Adapter


def test_the_title_of_a_definition_is_read() -> None:
    page = parse('<dl><dt>Map</dt><dd title="KF-A">One</dd><dt>Wave</dt><dd>1/4</dd></dl>')
    assert page.titles == {"Map": "KF-A"}
    assert page.definitions == {"Map": ["One"], "Wave": ["1/4"]}


async def test_the_status(server: KF2Simulator) -> None:
    game = adapter(server)
    status = await game.query()
    assert (status.name, status.players, status.max_players) == ("Simulated KF2", 3, 6)
    assert status.map == MapRef("KF-BIOTICSLAB", "Biotics Lab")
    assert status.game_type == "Survival"
    assert status.details == {"Wave": "2/4", "Difficulty": "Hard"}
    await game.list_maps()
    # Now LANPilot knows how the map list writes it.
    assert (await game.query()).map == MapRef("KF-BioticsLab", "Biotics Lab")
    assert server.sessions == 1  # the session cookie is kept


async def test_the_maps_of_every_game_type(server: KF2Simulator) -> None:
    game = adapter(server)
    maps = await game.list_maps()
    assert maps[-1] == MapRef("KF-Prison", "Prison", "Survival", SURVIVAL)
    assert {item.game_type for item in maps} == {"Endless", "Survival"}
    assert game.unplayable_maps is not None and game.unplayable_maps.fullmatch("KF-Default")


async def test_a_change_keeps_the_options_of_the_address(server: KF2Simulator) -> None:
    game = adapter(server)
    maps = {(item.key, item.game_type): item for item in await game.list_maps()}
    await game.change_map(maps["KF-Prison", "Endless"])
    assert server.changes == [("KF-Prison", "KFGameContent.KFGameInfo_Endless", URL, "")]
    await game.restart(RestartMode.HARD)
    assert server.changes[-1] == server.changes[0]


@pytest.mark.parametrize(
    "target",
    [
        MapRef("KF-Prison?AdminPassword=x", None, None, SURVIVAL),
        MapRef("KF-Prison", None, None, {"game_class": "A.B?x=1"}),
        MapRef("KF-Prison", None, None, {**SURVIVAL, "options": "?GamePassword=x"}),
        MapRef("KF Prison", None, None, SURVIVAL),
    ],
)
async def test_unsafe_values_are_not_sent(server: KF2Simulator, target: MapRef) -> None:
    with pytest.raises(CommandRejectedError):
        await adapter(server).change_map(target)
    assert server.changes == []


async def test_the_players(server: KF2Simulator) -> None:
    players = await adapter(server).list_players()
    assert [(item.name, item.score, item.ping) for item in players] == [
        ("Ada", None, 48),  # two of that name: whose kills are whose cannot be told
        ("<b>Bob</b>", 1, 60),
        ("Ada", None, 52),
    ]
    assert [item.can_ban for item in players] == [True, True, False]


async def test_kick_and_ban(server: KF2Simulator) -> None:
    game = adapter(server)
    ada, bob, other = await game.list_players()
    await game.kick(ada, "reason")
    await game.ban(bob)
    assert [player.id for player in server.roster] == [258]
    assert server.banned_accounts == [0x0110000100000002]
    with pytest.raises(CommandRejectedError):
        await game.ban(other)  # has no account
    assert [player.id for player in server.roster] == [258]


async def test_a_player_who_does_not_leave_is_reported() -> None:
    async with KF2Simulator(password=PASSWORD, leaves=False) as server:
        game = adapter(server)
        with pytest.raises(CommandRejectedError, match="still connected"):
            await game.kick((await game.list_players())[0])


async def test_the_chat_has_a_page_of_its_own(server: KF2Simulator) -> None:
    await adapter(server).say("Grüße | ; <b> // 100%")
    assert server.messages == ["Grüße | ; <b> // 100%"]
    assert server.commands == []


async def test_the_rotation(server: KF2Simulator) -> None:
    game = adapter(server)
    await game.list_maps()
    rotation = await game.read_rotation()
    # Written as in the map list, not as in the server's file.
    assert [item.key for item in rotation.maps] == ["KF-Outpost", "KF-BioticsLab", "KF-Prison"]
    assert rotation.next == MapRef("KF-Prison")  # behind the running map
    server.cycle_index = 2
    assert (await game.read_rotation()).next == MapRef("KF-Outpost")
    server.cycle_index = 0
    assert (await game.read_rotation()).next == MapRef("KF-BioticsLab")
    await game.set_rotation([MapRef("KF-Prison"), MapRef("KF-Outpost")])
    assert server.cycle == ["KF-Prison", "KF-Outpost"]
    server.cycle_index, server.current_map = -1, "KF-BioticsLab"
    # The running map is not in the list: the game then takes the second one.
    assert (await game.read_rotation()).next == MapRef("KF-Outpost")


async def test_the_rotation_without_the_console(server: KF2Simulator) -> None:
    server.console_enabled = False
    rotation = await adapter(server).read_rotation()
    assert len(rotation.maps) == 3 and rotation.next is None


async def test_an_empty_rotation(server: KF2Simulator) -> None:
    server.cycle = []
    rotation = await adapter(server).read_rotation()
    assert rotation.maps == () and rotation.next is None


async def test_rotations_the_server_would_ignore_are_refused(server: KF2Simulator) -> None:
    game, before = adapter(server), list(server.cycle)
    for maps in ([], [MapRef("KF-A\nKF-B")], [MapRef(f"KF-LongName{n:04d}") for n in range(300)]):
        with pytest.raises(CommandRejectedError):
            await game.set_rotation(maps)
    assert server.cycle == before
    most = [MapRef(f"KF-LongName{n:04d}") for n in range(210)]
    await game.set_rotation(most)
    assert len(server.cycle) == 210


async def test_the_rotation_file(server: KF2Simulator) -> None:
    file = await adapter(server).rotation_file([MapRef("KF-A"), MapRef("KF-B")], "")
    assert file.text == '[KFGame.KFGameInfo]\nGameMapCycles=(Maps=("KF-A","KF-B"))\n'


async def test_the_console(server: KF2Simulator) -> None:
    game = adapter(server)
    assert "disabled" in await game.console("set KFGameInfo MaxPlayers 3")
    found = await game.list_commands()
    assert len(clean_commands(found).commands) == len(found.commands) > 5
    server.console_enabled = False
    with pytest.raises(UnsupportedError, match=r"KFWebAdmin\.ini"):
        await game.console("getmaxtickrate")


async def test_a_wrong_password_is_sent_once(server: KF2Simulator) -> None:
    game = adapter(server, "wrong")
    for _ in range(2):
        with pytest.raises(AuthenticationError):
            await game.query()
    assert server.refused == 1


async def test_a_page_without_the_facts_is_a_protocol_error(
    server: KF2Simulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    game = adapter(server)

    async def nothing(path: str) -> str:
        return "<html></html>"

    monkeypatch.setattr(game._web, "get", nothing)
    for call in (game.query, game.list_players, game.read_rotation, game.list_maps):
        with pytest.raises(ProtocolError):
            await call()


async def test_discovery_leaves_the_port_open(monkeypatch: pytest.MonkeyPatch) -> None:
    async def found(*_: object) -> list[DiscoveredServer]:
        return [DiscoveredServer("kf2", "192.0.2.5", 27015, name="Test")]

    monkeypatch.setattr(killingfloor2, "find_by_a2s", found)
    # The Steam query does not name the port of the WebAdmin.
    assert await KillingFloor2Adapter.discover([], 0) == [
        DiscoveredServer("kf2", "192.0.2.5", name="Test")
    ]
