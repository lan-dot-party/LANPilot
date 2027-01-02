"""TOXIKK, against the simulator and against packets recorded from a real server."""

import asyncio
import logging
import socket
import struct
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from ipaddress import IPv4Network
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from lanpilot.auth.roles import Role
from lanpilot.core import catalog
from lanpilot.core.adapters import (
    AdapterError,
    AuthenticationError,
    BotMode,
    BotSettings,
    Capability,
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
from lanpilot.core.transports import udk_beacon
from lanpilot.core.transports.udk_beacon import query_beacon
from lanpilot.core.transports.ue3net import BitWriter
from lanpilot.games.toxikk import adapter as toxikk
from lanpilot.games.toxikk import netfields, session
from lanpilot.games.toxikk.adapter import (
    GAME_CLASS_KEY,
    ToxikkAdapter,
    ToxikkBeacon,
    ToxikkConnection,
)
from lanpilot.games.toxikk.session import Session
from lanpilot.games.unreal import discovery as unreal
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.toxikk import SimulatedPlayer, ToxikkSimulator
from lanpilot.testing.ue3net import write_function
from tests.conftest import ClientFactory, Query, UserFactory, csrf_token, sign_in

PASSWORD = "test-password"
FIXTURES = Path(__file__).parent / "fixtures" / "toxikk"
DEKK = MapRef("BL-Dekk", None, "Bloodlust", {GAME_CLASS_KEY: "cruzade.CRZBloodLust"})


@pytest.fixture(autouse=True)
def short_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, seconds in (
        ("LIST_SECONDS", 0.15),
        ("LIST_QUIET_SECONDS", 0.08),
        ("LOGIN_SECONDS", 1.0),
        ("MAP_LIST_SECONDS", 2.0),
        ("TRAVEL_SECONDS", 2.0),
        ("KICK_SECONDS", 2.0),
        ("MESSAGE_SECONDS", 0.1),
        ("SETTLE_SECONDS", 3.0),
    ):
        monkeypatch.setattr(session, name, seconds)
    monkeypatch.setattr(toxikk, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(toxikk, "COUNTDOWN_SECONDS", 0.05)
    monkeypatch.setattr(toxikk, "CHANGE_SECONDS", 8.0)


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(20):
        while not condition():  # noqa: ASYNC110 - the simulator has no event for everything
            await asyncio.sleep(0.01)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture
def answer_port(monkeypatch: pytest.MonkeyPatch) -> int:
    """Beacon answers go to 255.255.255.255:14001 in reality."""
    port = free_port()
    monkeypatch.setattr(udk_beacon, "BROADCAST", "127.0.0.1")
    monkeypatch.setattr(udk_beacon, "ANSWER_PORT", port)
    return port


@pytest.fixture
async def server(
    answer_port: int, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[ToxikkSimulator]:
    async with ToxikkSimulator(password=PASSWORD, answer_port=answer_port) as simulator:
        monkeypatch.setattr(udk_beacon, "BEACON_PORT", simulator.beacon_port)
        original = udk_beacon.query_beacon

        async def quick(beacon: ToxikkBeacon, host: str, port: int) -> dict[str, object]:
            return await original(beacon, host, port, wait_seconds=0.05)

        monkeypatch.setattr(toxikk, "query_beacon", quick)
        yield simulator


def adapter(server: ToxikkSimulator, password: str = PASSWORD) -> ToxikkAdapter:
    return ToxikkAdapter(
        ToxikkConnection(host="127.0.0.1", port=server.port, password=SecretStr(password))
    )


async def test_the_adapter_fulfils_the_contract(server: ToxikkSimulator) -> None:
    server.add(SimulatedPlayer("Bot", bot=True))
    await check_adapter(adapter(server))
    assert not server.ended


def test_the_adapter_is_registered_and_its_maps_have_names() -> None:
    assert load_registry().get("toxikk") is ToxikkAdapter
    assert catalog.load().name("toxikk", "CC-Twin_Peaks") == "Twin Peaks"
    assert Capability.BAN not in ToxikkAdapter.capabilities


# --- status ------------------------------------------------------------------------------


async def test_status_needs_neither_visit_nor_password(server: ToxikkSimulator) -> None:
    server.players = [
        SimulatedPlayer("a", id=1),
        SimulatedPlayer("b", id=2, bot=True),
        SimulatedPlayer("c", id=3, spectator=True),
    ]
    status = await adapter(server, "").query()
    assert status.name == "Simulated TOXIKK"
    assert (status.players, status.max_players) == (1, 8)
    assert status.map == MapRef("BL-Foundation")
    assert status.game_type == "Bloodlust"
    assert status.password_protected is False
    assert status.details == {"Bots": "1"}
    assert server.logins == []


async def test_a_name_outside_utf8_does_not_hide_the_server(server: ToxikkSimulator) -> None:
    server.server_name = "Grüße\x07 aus Köln"
    assert (await adapter(server).query()).name == "Grüße aus Köln"


async def test_status_of_a_server_that_is_off(server: ToxikkSimulator) -> None:
    server.silent = True
    with pytest.raises(ServerUnreachableError, match="did not answer"):
        await adapter(server).query()


async def test_a_real_beacon_is_understood() -> None:
    beacon = ToxikkBeacon("192.0.2.7")
    data = (FIXTURES / "beacon.bin").read_bytes()
    beacon.client_nonce = data[8:16]
    assert beacon._is_valid_response(data)
    parsed = beacon._parse_response(data)
    assert parsed["raw"]["hostport"] == 7777
    assert (parsed["map"], parsed["game_type"]) == ("BL-Foundation", "cruzade.CRZBloodLust")
    assert toxikk._server_name(parsed) == "LANPilot Test"


async def test_two_servers_on_one_machine_are_told_apart(
    answer_port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A query to the machine reaches one of them only, a broadcast both. 127.0.0.2 plays
    the broadcast address here."""
    monkeypatch.setattr(udk_beacon, "BROADCAST", "127.0.0.2")
    first = ToxikkSimulator(answer_port=answer_port, answer_address="127.0.0.2")
    second = ToxikkSimulator(answer_port=answer_port, answer_address="127.0.0.2", level="BL-Dekk")
    await first.start()
    await second.start(beacon=("127.0.0.2", first.beacon_port))
    monkeypatch.setattr(udk_beacon, "BEACON_PORT", first.beacon_port)
    try:
        for server, level in ((first, "BL-Foundation"), (second, "BL-Dekk")):
            status = await query_beacon(
                ToxikkBeacon("127.0.0.1"), "127.0.0.1", server.port, wait_seconds=0.2
            )
            assert status["map"] == level
        with pytest.raises(ServerUnreachableError, match="No server on game port 9 answers"):
            await query_beacon(ToxikkBeacon("127.0.0.1"), "127.0.0.1", 9, wait_seconds=0.05)
        # An answer from another machine is not this server's, even with the same port.
        monkeypatch.setattr(udk_beacon, "is_own", lambda address: address == "127.0.0.3")
        with pytest.raises(ServerUnreachableError):
            await query_beacon(
                ToxikkBeacon("127.0.0.3"), "127.0.0.3", second.port, wait_seconds=0.05
            )
    finally:
        first.stop()
        second.stop()


async def test_malformed_and_foreign_beacons_are_ignored(answer_port: int) -> None:
    beacon = ToxikkBeacon("127.0.0.1")
    answers = udk_beacon._Answers(beacon)
    good = ToxikkSimulator().beacon(beacon.client_nonce)
    for data in (
        b"",
        b"x" * 9000,
        good[:60],
        good[:16],
        good.replace(beacon.client_nonce, bytes(8)),
    ):
        answers.datagram_received(data, ("127.0.0.1", 14001))
    assert answers.queue.empty()
    answers.datagram_received(good, ("127.0.0.1", 14001))
    assert answers.queue.qsize() == 1


async def test_an_unusable_address_is_reported(answer_port: int) -> None:
    for host in ("no such host.invalid", "a..b"):
        with pytest.raises(ServerUnreachableError, match="address"):
            await query_beacon(ToxikkBeacon("x"), host, 7777)
        with pytest.raises(ServerUnreachableError, match="address"):
            await ToxikkAdapter(ToxikkConnection(host="a..b", password=SecretStr("x"))).query()


async def test_the_lan_scan_finds_servers_with_their_port(monkeypatch: pytest.MonkeyPatch) -> None:
    port = free_port()
    async with ToxikkSimulator(answer_port=port, game_class="Mod.Fun\x01Game") as server:
        monkeypatch.setattr(unreal, "UT3_BEACON_PORT", server.beacon_port)
        monkeypatch.setattr(unreal, "UT3_ANSWER_PORT", port)
        found = await ToxikkAdapter.discover([IPv4Network("127.0.0.1/32")], 0.2)
    assert found == [
        DiscoveredServer(
            "toxikk", "127.0.0.1", port=server.port, name="Simulated TOXIKK", game_type="FunGame"
        )
    ]


# --- maps --------------------------------------------------------------------------------


async def test_the_map_list_is_the_servers_own(server: ToxikkSimulator) -> None:
    server.votes += [
        ("BL-Custom", "BLOODLUST"),  # an entry with a game type's name as its own name
        ("BL-Custom", "Instagib"),  # the game type behind this name is unknown
        ("BL-Dekk?Game=x", "cruzade.CRZBloodLust"),
        ("bl-dekk", "Cruzade.crzbloodlust"),  # again
    ]
    control = adapter(server)
    maps = await control.list_maps()
    assert [(item.key, item.game_type, item.extra[GAME_CLASS_KEY]) for item in maps] == [
        ("BL-Foundation", "Bloodlust", "cruzade.CRZBloodLust"),
        ("BL-Foundation", "Squad Assault", "cruzade.CRZTeamGame"),
        ("BL-Dekk", "Bloodlust", "cruzade.CRZBloodLust"),
        ("BL-Dekk", "Squad Survival", "cruzade.CRZSquadSurvival"),
        ("CC-Citadel", "Cell Capture", "cruzade.CRZCellCapture"),
        ("BL-Custom", "Bloodlust", "cruzade.CRZBloodLust"),
    ]
    server.level = "BL-DEKK"  # the server spells a map the way it first met it
    assert (await control.query()).map == MapRef("BL-Dekk")
    await control.close()


async def test_an_interrupted_map_list_goes_on_where_it_was(server: ToxikkSimulator) -> None:
    control = adapter(server)
    await control.list_players()
    visit = control._session
    assert visit is not None
    task = asyncio.create_task(visit.map_list())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.05)
    assert len(await visit.map_list()) == 5
    assert len(await visit.map_list()) == 5
    await control.close()


async def test_a_server_without_a_map_list(server: ToxikkSimulator) -> None:
    server.votes = []
    control = adapter(server)
    with pytest.raises(ProtocolError, match="did not send its map list"):
        await control.list_maps()
    await control.close()


async def test_a_change_loads_map_and_game_type_and_keeps_the_options(
    server: ToxikkSimulator,
) -> None:
    control = adapter(server)
    await control.query()
    await control.list_maps()
    survival = MapRef("bl-dekk", None, None, {GAME_CLASS_KEY: "cruzade.crzsquadsurvival"})
    await control.change_map(survival)
    status = await control.query()
    assert status.map == MapRef("BL-Dekk")
    assert status.game_type == "Squad Survival"
    # The next visit meets another controller class.
    assert await control.list_players() == []
    await control.restart(RestartMode.HARD)
    assert (await control.query()).game_type == "Squad Survival"
    await control.close()


@pytest.mark.parametrize(
    "target",
    [
        MapRef("BL-Dekk?Game=x", None, None, {GAME_CLASS_KEY: "cruzade.CRZBloodLust"}),
        MapRef("BL-Dekk", None, None, {GAME_CLASS_KEY: "cruzade.CRZBloodLust?AdminPassword=x"}),
        MapRef("../BL-Dekk", None, None, {GAME_CLASS_KEY: "cruzade.CRZBloodLust"}),
        MapRef("BL-Dekk", None, None, {}),
    ],
)
async def test_what_is_no_map_name_is_never_sent(server: ToxikkSimulator, target: MapRef) -> None:
    with pytest.raises(CommandRejectedError, match="cannot be sent"):
        await adapter(server).change_map(target)
    assert server.logins == []


async def test_a_map_the_server_does_not_offer_is_never_sent(server: ToxikkSimulator) -> None:
    """It would end the server process."""
    control = adapter(server)
    await control.list_maps()
    server.votes = [vote for vote in server.votes if vote[0] != "BL-Dekk"]
    await control.close()  # a new visit reads the list again
    with pytest.raises(CommandRejectedError, match="Refresh the map list"):
        await control.change_map(DEKK)
    unknown = MapRef("BL-Gone", None, None, dict(DEKK.extra))
    with pytest.raises(CommandRejectedError, match="Refresh the map list"):
        await control.change_map(unknown)
    assert not server.ended
    await control.close()


async def test_a_listed_map_that_is_not_there_is_reported(server: ToxikkSimulator) -> None:
    server.maps.discard("bl-dekk")
    control = adapter(server)
    with pytest.raises(CommandRejectedError, match="names a map it does not have"):
        await control.change_map(DEKK)
    await control.close()


async def test_a_slow_change_is_not_waited_for(
    server: ToxikkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(toxikk, "CHANGE_SECONDS", 0.3)
    server.loading = 3600.0
    control = adapter(server)
    await control.change_map(DEKK)
    await until(lambda: server.silent)  # the countdown is over
    with pytest.raises(ServerUnreachableError, match="loading a map"):
        await control.query()
    server.silent, server.level = False, "BL-Dekk"
    assert (await control.query()).map == MapRef("BL-Dekk")
    server.silent = True
    with pytest.raises(ServerUnreachableError, match="did not answer"):
        await control.query()  # not loading any more
    await control.close()


async def test_another_map_than_the_wanted_one_is_reported(
    server: ToxikkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    travel = server._travel

    async def elsewhere(url: str) -> None:
        await travel("CC-Citadel?Game=cruzade.CRZCellCapture")

    monkeypatch.setattr(server, "_travel", elsewhere)
    server.loading = 0.4
    control = adapter(server)
    with pytest.raises(CommandRejectedError, match="loaded CC-Citadel instead"):
        await control.change_map(DEKK)
    await control.close()


async def test_a_lost_answer_in_the_countdown_is_not_the_change(
    server: ToxikkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(toxikk, "COUNTDOWN_SECONDS", 0.0)
    server.countdown = 0.6
    answers = [0]
    plain = server._answer_beacon

    def sometimes() -> None:
        answers[0] += 1
        server.silent, silent = server.silent or 3 <= answers[0] <= 4, server.silent
        plain()
        server.silent = silent

    assert server._beacon is not None
    asyncio.get_running_loop().add_reader(server._beacon, sometimes)
    control = adapter(server)
    await control.change_map(DEKK)
    assert (await control.query()).map == MapRef("BL-Dekk")
    assert answers[0] > 5
    await control.close()


async def test_lanpilot_stays_until_the_server_changes(server: ToxikkSimulator) -> None:
    """A server nobody visits during the countdown loads its first map instead."""
    server.countdown = 0.5
    control = adapter(server)
    await control.change_map(DEKK)
    assert (await control.query()).map == MapRef("BL-Dekk")
    await control.restart(RestartMode.HARD)
    assert (await control.query()).map == MapRef("BL-Dekk")
    await control.close()


async def test_an_announced_change_that_never_happens(
    server: ToxikkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(toxikk, "CHANGE_SECONDS", 0.8)
    server.countdown = 3600.0
    control = adapter(server)
    with pytest.raises(CommandRejectedError, match="did not make it"):
        await control.change_map(DEKK)
    await control.close()


async def test_a_change_the_server_does_not_start(
    server: ToxikkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def nothing(url: str) -> None:
        return

    monkeypatch.setattr(server, "_travel", nothing)
    control = adapter(server)
    with pytest.raises(CommandRejectedError, match="did not start the change"):
        await control.change_map(DEKK)
    with pytest.raises(UnsupportedError):
        await control.restart(RestartMode.SOFT)
    await control.close()


# --- players -----------------------------------------------------------------------------


async def test_players_teams_bots_and_spectators(
    server: ToxikkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session, "LIST_SECONDS", 1.0)
    monkeypatch.setattr(session, "LIST_QUIET_SECONDS", 0.8)
    server.entry_delay = 0.03  # the entries come one by one
    for player in (
        SimulatedPlayer("Anna", score=12.0, ping=10, team=0),
        SimulatedPlayer("Bob\x1b", score=-1.0, team=1),
        SimulatedPlayer("CYCLONE", bot=True, ping=3),
        SimulatedPlayer("Watcher", spectator=True),
        SimulatedPlayer("Chief", admin=True),
        SimulatedPlayer("Ghost", inactive=True),
    ):
        server.add(player)
    control = adapter(server)
    players = await control.list_players()
    assert sorted(players, key=lambda item: item.id) == [
        Player("256", "Anna", 12, 40, "Red", can_ban=False),
        Player("257", "Bob", -1, 0, "Blue", can_ban=False),
        Player("258", "CYCLONE", 0, None, None, bot=True, can_ban=False),
        Player("259", "Watcher", 0, 0, "Spectator", can_ban=False),
        Player("260", "Chief", 0, 0, None, can_kick=False, can_ban=False),
    ]
    # LANPilot itself is a spectator nobody sees here, and it did not log in for this.
    assert server.logins == ["?Name=LANPilot?SpectatorOnly=1"]
    assert not any(player.admin for player in server.players if player.name == "LANPILOT")
    server.add(late := SimulatedPlayer("Late"))
    for visitor in server.visitors.values():
        server._show(visitor, late)
    server.set(late, "Score", 3.0)
    visit = control._session
    assert visit is not None
    await until(lambda: any(entry.score == 3.0 for entry in visit._entries.values()))
    assert Player("263", "Late", 3, 0, None, can_ban=False) in await control.list_players()
    assert len(server.logins) == 1  # still the same visit
    await control.close()
    assert "LANPILOT" not in [player.name for player in server.players]


async def test_kick(server: ToxikkSimulator) -> None:
    server.add(SimulatedPlayer("Anna"))
    server.add(SimulatedPlayer("CYCLONE", bot=True))
    server.kick_delay = 0.1  # the entry goes away a while after the player
    control = adapter(server)
    anna = next(item for item in await control.list_players() if item.name == "Anna")
    await control.kick(anna, "reason; quit | exit")
    assert [player.name for player in server.players] == ["CYCLONE", "LANPILOT"]
    with pytest.raises(CommandRejectedError, match="has left"):
        await control.kick(anna)
    await control.close()


async def test_a_number_as_a_name_does_not_redirect_a_kick(server: ToxikkSimulator) -> None:
    """The server compares with names first. Measured: kicking 266 removed the player who
    was called "266"."""
    anna = server.add(SimulatedPlayer("Anna"))
    server.add(SimulatedPlayer(str(anna.id)))
    control = adapter(server)
    await control.kick(Player(str(anna.id), "Anna"))
    assert [player.name for player in server.players][:1] == [str(anna.id)]
    # The one with the number as a name can be removed by it.
    trickster = server.players[0]
    trickster.id, number = trickster.id, str(trickster.id)
    await control.kick(Player(number, trickster.name))
    assert [player.name for player in server.players] == ["LANPILOT"]
    await control.close()


async def test_a_kick_that_would_hit_the_wrong_player_is_refused(server: ToxikkSimulator) -> None:
    anna = server.add(SimulatedPlayer("Anna"))
    server.add(SimulatedPlayer("ANNA"))
    server.add(SimulatedPlayer(str(anna.id)))
    control = adapter(server)
    with pytest.raises(CommandRejectedError, match="number as a name"):
        await control.kick(Player(str(anna.id), "Anna"))
    assert len(server.players) == 4
    await control.close()


async def test_administrators_and_stubborn_players_stay(server: ToxikkSimulator) -> None:
    chief = server.add(SimulatedPlayer("Chief", admin=True))
    control = adapter(server)
    with pytest.raises(CommandRejectedError, match="administrators"):
        await control.kick(Player(str(chief.id), "Chief"))
    server.kick_delay = 5.0
    anna = server.add(SimulatedPlayer("Anna"))
    await control.close()
    with pytest.raises(CommandRejectedError, match="did not remove"):
        await control.kick(Player(str(anna.id), "Anna"))
    await control.close()


# --- console -----------------------------------------------------------------------------


async def test_console_returns_messages_or_says_where_the_output_is(
    server: ToxikkSimulator,
) -> None:
    control = adapter(server)
    assert await control.console("say hello") == "hello"
    assert "Launch.log" in await control.console("getall WorldInfo TimeSeconds")
    assert server.commands == ["say hello", "getall WorldInfo TimeSeconds"]
    await control.close()


@pytest.mark.parametrize(
    "command",
    [
        "quit",
        "EXIT",
        "  Quit  ",
        "quit now",
        "quit;",
        "exit_",
        "say hello|QUIT",
        "say hello | exit",
        "||quit",
        'say "a|quit"',
        '"quit"',
        "demoplay x",
        "admin quit",
        "Admin admin exit",
        "disconnect",
        "debug crash",
        "exec commands.txt",
        "servertravel BL-Nowhere",
        "open BL-Nowhere",
        "switchlevel BL-Nowhere",
        "AdminChangeMap BL-Nowhere",
        "seamlesstravel BL-Nowhere",
    ],
)
async def test_commands_that_can_end_the_server_are_refused(
    server: ToxikkSimulator, command: str
) -> None:
    with pytest.raises(CommandRejectedError, match="can end the server"):
        await adapter(server).console(command)
    assert server.logins == []


@pytest.mark.parametrize(
    "command", ["", "   ", "\u00a0quit", "a\nquit", "a\rquit", "a\0", "x" * 401]
)
async def test_what_is_no_command_line_is_refused(server: ToxikkSimulator, command: str) -> None:
    with pytest.raises(CommandRejectedError, match="empty, too long"):
        await adapter(server).console(command)


async def test_harmless_commands_that_look_similar_are_sent(server: ToxikkSimulator) -> None:
    control = adapter(server)
    await control.console("say quit is a word | stat exitcount")
    assert not server.ended
    await control.close()


# --- login -------------------------------------------------------------------------------


async def test_a_refused_password_is_sent_once(server: ToxikkSimulator) -> None:
    control = adapter(server, "wrong")
    with pytest.raises(AuthenticationError, match="refused the admin password"):
        await control.list_maps()
    for _ in range(2):
        with pytest.raises(AuthenticationError, match="Edit the server"):
            await control.list_maps()
        with pytest.raises(AuthenticationError):
            await control.kick(Player("1", "x"))
    assert server.wrong_passwords == 1
    # What needs no password goes on.
    assert await control.list_players() == []
    assert (await control.query()).name
    await control.close()


async def test_an_interrupted_login_does_not_send_the_password_again(
    server: ToxikkSimulator,
) -> None:
    """LANPilot limits every call; a wrong password shows only after a wait."""
    control = adapter(server, "wrong")
    await control.list_players()
    for _ in range(2):
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.2):
                await control.list_maps()
    with pytest.raises(AuthenticationError):
        await control.list_maps()
    assert server.wrong_passwords == 1


async def test_the_message_confirms_the_login_too(
    server: ToxikkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The change of the player list may be lost, and somebody else may log in."""
    monkeypatch.setattr(server, "set", lambda player, name, value: None)
    monkeypatch.setattr(session, "LOGIN_SECONDS", 0.5)
    control = adapter(server)
    assert len(await control.list_maps()) == 5
    await control.close()

    server.password = "other"
    control = adapter(server)
    await control.list_players()
    (visitor,) = server.visitors.values()
    someone = write_function(
        BitWriter(),
        netfields.CONTROLLERS[0],
        "TeamMessage",
        99,
        session.LOGIN_MESSAGE,
        "Event",
        None,
    )
    server.update(visitor, 2, someone)
    with pytest.raises(AuthenticationError):
        await control.list_maps()


async def test_an_empty_password_is_not_sent(server: ToxikkSimulator) -> None:
    control = adapter(server, "")
    with pytest.raises(AuthenticationError, match="empty"):
        await control.console("say x")
    assert server.wrong_passwords == 0
    await control.close()


async def test_a_game_password_is_replaced_by_the_admins(server: ToxikkSimulator) -> None:
    server.game_password = "lan"
    control = adapter(server)
    assert len(await control.list_maps()) == 5
    # The password is only sent after the server asked for one.
    assert server.logins == [
        "?Name=LANPilot?SpectatorOnly=1",
        f"?Name=LANPilot?SpectatorOnly=1?Password={PASSWORD}",
    ]
    assert (await control.query()).password_protected is True
    await control.close()


async def test_a_refused_password_is_not_offered_as_game_password_again(
    server: ToxikkSimulator,
) -> None:
    server.game_password = "lan"
    control = adapter(server, "wrong")
    for _ in range(3):
        with pytest.raises(AuthenticationError):
            await control.list_players()
    assert sum("Password=" in login for login in server.logins) == 1


@pytest.mark.parametrize("password", ["a?Name=x", "a b", "50%", "a/b", 'a"b', "naïve"])
async def test_a_password_that_would_change_the_url_is_not_sent(
    server: ToxikkSimulator, password: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    server.password = password
    control = adapter(server, password)
    assert await control.console("say hi") == "hi"  # inside a call it can be anything
    await control.close()
    server.game_password = "lan"
    control = adapter(server, password)
    for _ in range(2):  # the explanation stays the same
        with pytest.raises(CommandRejectedError, match="none of these characters") as refused:
            await control.list_maps()
        assert password not in str(refused.value)
    assert not any("Password" in login for login in server.logins)
    assert password not in caplog.text


@pytest.mark.parametrize(
    ("reason", "error", "text"),
    [
        ("Engine.AccessControl.IPBanned", CommandRejectedError, "banned the address"),
        ("Engine.Errors.SteamClientRequired", CommandRejectedError, r"bIsLanMatch=true"),
        ("Server requires authentication", CommandRejectedError, "internet mode"),
        ("Engine.AccessControl.WrongPassword", AuthenticationError, "refused the admin"),
        ("Something else", CommandRejectedError, "refused the connection: Something else"),
    ],
)
async def test_refusals_are_explained(
    server: ToxikkSimulator, reason: str, error: type[AdapterError], text: str
) -> None:
    server.refusal = reason
    with pytest.raises(error, match=text):
        await adapter(server).list_players()


async def test_all_spectator_places_taken(server: ToxikkSimulator) -> None:
    for number in range(4):
        server.add(SimulatedPlayer(f"S{number}", spectator=True))
    with pytest.raises(CommandRejectedError, match="MaxSpectators"):
        await adapter(server).list_players()


# --- visits ------------------------------------------------------------------------------


async def test_lanpilot_leaves_when_it_is_idle_and_comes_back(
    server: ToxikkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(toxikk, "IDLE_SECONDS", 0.1)
    control = adapter(server)
    await control.list_players()
    await until(lambda: server.players == [])
    await control.list_players()
    assert len(server.logins) == 2
    await control.close()
    await control.close()


async def test_a_restarted_server_is_visited_anew(server: ToxikkSimulator) -> None:
    control = adapter(server)
    await control.list_players()
    port = server.port
    server.stop()
    await until(lambda: control._session is None or not control._session.alive)
    with pytest.raises(ServerUnreachableError):
        await control.list_players()
    server.players.clear()
    await server.start(port, ("127.0.0.1", 0))
    assert await control.list_players() == []
    await control.close()


async def test_another_version_of_the_game_is_not_controlled(server: ToxikkSimulator) -> None:
    server.packages["cruzade"] = bytes(16)
    with pytest.raises(ProtocolError, match="version of TOXIKK"):
        await adapter(server).list_players()
    await until(lambda: server.players == [])  # it left


async def test_a_controller_of_a_mod_is_not_mistaken_for_the_games(
    server: ToxikkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("lanpilot.testing.toxikk.PACKAGE_START", 100)
    plain = server.open_object

    def shifted(visitor, channel, number, fields):  # type: ignore[no-untyped-def]
        plain(visitor, channel, number + (3 if channel == 2 else 0), fields)

    monkeypatch.setattr(server, "open_object", shifted)
    monkeypatch.setattr(session, "SETTLE_SECONDS", 1.0)
    monkeypatch.setattr(session, "FEW_OBJECTS", 2)
    with pytest.raises(ProtocolError, match="mod"):
        await adapter(server).list_players()
    monkeypatch.setattr(session, "FEW_OBJECTS", 500)
    with pytest.raises(ServerUnreachableError, match="too slowly"):
        await adapter(server).list_players()


async def test_the_controller_is_found_when_it_arrives_late(server: ToxikkSimulator) -> None:
    """The first object sent is the controller, but its packet can be the one that is lost."""
    lost: list[bytes] = []

    def lose_the_controller(data: bytes, incoming: bool) -> bool:
        joined = any(visitor.joined for visitor in server.visitors.values())
        if joined and not incoming and len(data) > 12 and not lost:
            lost.append(data)
            return True
        return False

    server.lose = lose_the_controller
    server.add(SimulatedPlayer("Anna"))
    control = adapter(server)
    assert [player.name for player in await control.list_players()] == ["Anna"]
    assert lost
    assert len(await control.list_maps()) == 5
    await control.close()


async def test_a_bad_network_changes_nothing(
    server: ToxikkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("LOGIN_SECONDS", "MAP_LIST_SECONDS", "SETTLE_SECONDS"):
        monkeypatch.setattr(session, name, 20.0)
    monkeypatch.setattr(session, "LIST_SECONDS", 1.5)
    turn = iter(range(10**9))
    server.lose = lambda _data, _incoming: next(turn) % 7 == 3
    server.shuffle = True
    server.add(SimulatedPlayer("Anna"))
    control = adapter(server)
    assert len(await control.list_maps()) == 5
    assert [player.name for player in await control.list_players()] == ["Anna"]
    await control.close()


# --- recorded from a real server ---------------------------------------------------------


async def test_a_real_visit_is_understood(monkeypatch: pytest.MonkeyPatch) -> None:
    """The packets a TOXIKK 1.2 server sent while LANPilot joined, listed the players,
    logged in, read the map list and said hello (tests/fixtures/toxikk/visit.bin)."""

    class Nowhere:
        def sendto(self, data: bytes) -> None:
            assert len(data) <= 512

        def close(self) -> None: ...

    visit = Session()
    line = visit._connection
    line._transport = cast(asyncio.DatagramTransport, Nowhere())
    line._welcome = asyncio.get_running_loop().create_future()
    data = (FIXTURES / "visit.bin").read_bytes()
    position = packets = 0
    visit._vote_asked = True
    while position < len(data):
        (length,) = struct.unpack_from("<H", data, position)
        line.datagram_received(data[position + 2 : position + 2 + length], ("192.0.2.7", 7777))
        position += 2 + length
        packets += 1
    assert packets == 100
    assert line._nonsense == 0  # every bit was understood
    welcome = await line._welcome
    assert (welcome.level, welcome.game_class) == ("BL-Foundation", "cruzade.CRZBloodLust")
    assert len(welcome.packages) == 301
    assert {name: welcome.packages[name].hex() for name in netfields.PACKAGES} == netfields.PACKAGES
    entries = await visit.entries()
    assert {(entry.name, entry.bot) for entry in entries} == {
        ("IKARUS", True),
        ("VACHERON", True),
        ("NITRO", True),
        ("REGANT", True),
    }
    own = visit._own_entry()
    assert (own.name, own.spectator, own.admin) == ("LANPILOT", True, True)
    maps = toxikk._maps(await visit.map_list())
    assert len(maps) == 32
    assert (
        MapRef("CC-Twin_Peaks", None, "Cell Capture", {GAME_CLASS_KEY: "cruzade.CRZCellCapture"})
        in maps
    )
    assert visit.messages[-1] == "hello"
    await visit.close()


def test_the_numbers_of_the_functions() -> None:
    """Confirmed by calling them on a real server."""
    for controller in netfields.CONTROLLERS:
        assert controller.number("ServerAdminLogin") == 177
        assert controller.number("ServerAdmin") == 179
        assert controller.number("ServerChangeMap") == 181
        assert len(controller.fields) == (217 if "TT" in controller.name else 216)


# --- through the web interface -----------------------------------------------------------


@pytest.fixture
def background_server(
    answer_port: int, monkeypatch: pytest.MonkeyPatch
) -> Iterator[ToxikkSimulator]:
    """A simulator in its own thread: the test client blocks the test's event loop."""
    server = ToxikkSimulator(password=PASSWORD, answer_port=answer_port)
    server.add(SimulatedPlayer("Anna"))
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    async def stop() -> None:
        server.stop()

    def run() -> None:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(server.start())
        ready.set()
        loop.run_forever()
        loop.run_until_complete(stop())
        loop.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(5)
    monkeypatch.setattr(udk_beacon, "BEACON_PORT", server.beacon_port)
    yield server
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)


def test_a_toxikk_server_in_the_web_interface(
    background_server: ToxikkSimulator,
    make_client: ClientFactory,
    make_user: UserFactory,
    query: Query,
) -> None:
    make_user("root", Role.ADMIN)
    client: TestClient = make_client()
    sign_in(client, "root")

    def post(path: str, **data: str) -> tuple[int, str]:
        response = client.post(path, data={**data, "csrf_token": csrf_token(client)})
        return response.status_code, response.text

    form = client.get("/admin/servers/new?adapter=toxikk").text
    assert "Admin password" in form and 'name="c_port" type="number" value="7777"' in form
    status, page = post(
        "/admin/servers/new",
        adapter="toxikk",
        name="Arena",
        enabled="1",
        c_host="127.0.0.1",
        c_port=str(background_server.port),
        c_password=PASSWORD,
    )
    assert status == 303, page
    [(server_id,)] = query("SELECT id FROM servers")
    assert query("SELECT count(*) FROM server_maps") == [(5,)]
    page = client.get(f"/servers/{server_id}").text
    assert '<optgroup label="Squad Assault"' in page and "Foundation" in page
    assert "Anna" in client.get(f"/servers/{server_id}/players").text

    [(target,)] = query("SELECT id FROM server_maps WHERE key = 'CC-Citadel'")
    assert post(f"/servers/{server_id}/map", map_id=str(target))[0] == 303
    assert background_server.game_class == "cruzade.CRZCellCapture"
    assert not background_server.ended
    for path in (f"/servers/{server_id}", "/admin/servers", "/admin/audit"):
        assert PASSWORD not in client.get(path).text


# --- bots --------------------------------------------------------------------------------


def fill(count: int, level: str = "2") -> BotSettings:
    return BotSettings(count, BotMode.FILL, level)


def bots(server: ToxikkSimulator) -> int:
    return sum(player.bot for player in server.players)


async def test_bots_fill_the_server_up(server: ToxikkSimulator) -> None:
    server.add(SimulatedPlayer("ADA"))
    server.add(SimulatedPlayer("OLD BOT", bot=True))
    game = adapter(server)
    try:
        assert await game.read_bots() == fill(2)  # one person, one bot
        await game.set_bots(fill(5))
        assert (server.desired, bots(server)) == (5, 4)
        assert server.commands == ["KillBots", "AddBots 4"]

        await game.set_bots(fill(5))  # already so: the bots go on playing
        assert len(server.commands) == 2

        await game.set_bots(fill(3))
        assert (server.desired, bots(server)) == (3, 2)
        await game.set_bots(fill(1))
        assert (server.desired, bots(server)) == (1, 0)
        assert await game.read_bots() == fill(1)
        await game.set_bots(fill(0))
        assert bots(server) == 0
        assert await game.read_bots() == fill(0)
    finally:
        await game.close()


async def test_more_bots_than_the_game_adds_at_once(server: ToxikkSimulator) -> None:
    server.max_players = 32
    game = adapter(server)
    try:
        await game.set_bots(fill(20))
        assert (server.desired, bots(server)) == (20, 20)
        assert server.commands == ["KillBots", "AddBots 20", "AddBots 0", "AddBots 0"]
    finally:
        await game.close()


async def test_a_number_below_the_people_is_kept_for_later(server: ToxikkSimulator) -> None:
    for name in ("ADA", "BO", "CY"):
        server.add(SimulatedPlayer(name))
    server.add(SimulatedPlayer("BOT", bot=True))
    server.add(SimulatedPlayer("BOT2", bot=True))
    game = adapter(server)
    try:
        await game.set_bots(fill(2))
        assert server.commands == ["KillBots", "AddBots -1"]
        assert (server.desired, bots(server)) == (2, 0)
        assert await game.read_bots() == fill(2)
    finally:
        await game.close()


async def test_a_new_difficulty_waits_for_the_next_map(server: ToxikkSimulator) -> None:
    game = adapter(server)
    try:
        await game.set_bots(fill(4, "2"))
        await game.set_bots(fill(4, "6"))

        settings = await game.read_bots()
        assert settings == fill(4, "6")
        assert settings.pending
        assert server.commands == ["KillBots", "AddBots 4"]  # nothing sent for it

        await game.change_map(DEKK)

        assert server.travels == ["BL-Dekk?Game=cruzade.CRZBloodLust?NumPlay=4?Difficulty=6"]
        await game.query()
        # An empty server brings the bots in bit by bit; until then it tells fewer or none.
        waiting, server.players = server.players, []
        assert await game.read_bots() == fill(4, "6")
        server.players = waiting
        settings = await game.read_bots()
        assert (settings, settings.pending) == (fill(4, "6"), False)
        assert (server.difficulty, bots(server)) == (6, 4)
    finally:
        await game.close()


async def test_reloading_the_level_sets_the_difficulty_too(server: ToxikkSimulator) -> None:
    game = adapter(server)
    try:
        await game.set_bots(fill(3, "5"))
        await game.restart(RestartMode.HARD)
        assert server.travels == ["BL-Foundation?Game=cruzade.CRZBloodLust?NumPlay=3?Difficulty=5"]
        assert not (await game.read_bots()).pending

        server.votes = server.votes[1:]  # the running map is not in the vote any more
        await game.restart(RestartMode.HARD)
        assert server.travels[1:] == ["?restart"]
    finally:
        await game.close()


async def test_no_bots_have_to_be_sent_away_on_every_map(server: ToxikkSimulator) -> None:
    game = adapter(server)
    try:
        await game.set_bots(fill(0))
        await game.change_map(DEKK)

        assert server.travels[0].endswith("?NumPlay=1?Difficulty=2")  # the game knows no 0
        assert await game.read_bots() == fill(1)  # so LANPilot sets it again
        await game.set_bots(fill(0))
        assert bots(server) == 0
        assert await game.read_bots() == fill(0)
    finally:
        await game.close()


async def test_a_map_the_players_voted_for_brings_the_old_number_back(
    server: ToxikkSimulator,
) -> None:
    game = adapter(server)
    try:
        await game.query()
        await game.set_bots(fill(6))
        await game.query()
        assert (await game.read_bots()).count == 6
        server.level = "BL-Dekk"  # with the options the server was started with
        for player in [player for player in server.players if player.bot][2:]:
            server.remove(player)

        await game.query()

        assert (await game.read_bots()).count == 2
    finally:
        await game.close()


async def test_released_bots_are_not_part_of_the_next_change(server: ToxikkSimulator) -> None:
    game = adapter(server)
    try:
        await game.set_bots(fill(4, "6"))
        game.forget_bots()
        await game.change_map(DEKK)

        assert server.travels == ["BL-Dekk?Game=cruzade.CRZBloodLust"]
        assert await game.read_bots() == fill(4, "2")
    finally:
        await game.close()


async def test_a_server_that_adds_no_bots_is_reported(
    server: ToxikkSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(toxikk, "BOTS_SECONDS", 0.1)
    server.adds_bots = False
    game = adapter(server)
    try:
        with pytest.raises(CommandRejectedError, match="did not add"):
            await game.set_bots(fill(4))
        with pytest.raises(CommandRejectedError):
            await game.set_bots(BotSettings(4, BotMode.FILL, "2?Game=x"))
        await game.change_map(DEKK)
        assert server.travels == ["BL-Dekk?Game=cruzade.CRZBloodLust"]
    finally:
        await game.close()
