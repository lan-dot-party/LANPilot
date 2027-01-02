"""Unreal Tournament 4, against the simulator and against data measured on a real server."""

import asyncio
import random
import socket
import time
from collections.abc import AsyncIterator, Callable
from ipaddress import IPv4Network
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from lanpilot.core.adapters import (
    AdapterError,
    AuthenticationError,
    BotMode,
    BotSettings,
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
from lanpilot.core.transports import ue4lan
from lanpilot.core.transports.ue3net import BitReader, BitWriter
from lanpilot.core.transports.ue4net import (
    Appearance,
    read_appearance,
    read_names,
    read_packed,
    read_properties,
    write_call,
    write_packed,
)
from lanpilot.games.ut4 import adapter as ut4
from lanpilot.games.ut4 import session
from lanpilot.games.ut4.adapter import PATH_KEY, Ut4Adapter, Ut4Connection
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.ut4 import SimulatedPlayer, Ut4Simulator

PASSWORD = "test-password"
MAPS = "/Game/RestrictedAssets/Maps"
CHILL = MapRef("DM-Chill", None, "Deathmatch", {PATH_KEY: f"{MAPS}/DM-Chill"})
FACE = MapRef("CTF-Face", None, "Capture the Flag", {PATH_KEY: f"{MAPS}/CTF-Face"})


@pytest.fixture(autouse=True)
def short_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, seconds in (
        ("LIST_SECONDS", 0.15),
        ("LIST_QUIET_SECONDS", 0.08),
        ("ANSWER_SECONDS", 1.0),
        ("TRAVEL_SECONDS", 0.5),
        ("KICK_SECONDS", 0.5),
        ("MESSAGE_SECONDS", 0.1),
        ("SETTLE_SECONDS", 3.0),
        ("STATE_SECONDS", 0.2),
        ("INFO_SECONDS", 0.3),
    ):
        monkeypatch.setattr(session, name, seconds)
    monkeypatch.setattr(ut4, "LAN_SECONDS", 0.1)
    monkeypatch.setattr(ut4, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(ut4, "COUNTDOWN_SECONDS", 0.05)
    monkeypatch.setattr(ut4, "CHANGE_SECONDS", 8.0)


@pytest.fixture
def answer_port(monkeypatch: pytest.MonkeyPatch) -> int:
    """Answers go to 255.255.255.255:14808 in reality."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    monkeypatch.setattr(ue4lan, "BROADCAST", "127.0.0.1")
    monkeypatch.setattr(ue4lan, "ANSWER_PORT", port)
    return port


@pytest.fixture
async def server(answer_port: int, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Ut4Simulator]:
    async with Ut4Simulator(password=PASSWORD, answer_port=answer_port) as simulator:
        monkeypatch.setattr(ue4lan, "LAN_PORT", simulator.lan_port)
        yield simulator


def adapter(server: Ut4Simulator, password: str = PASSWORD, **more: object) -> Ut4Adapter:
    return Ut4Adapter(
        Ut4Connection.model_validate(
            {
                "host": "127.0.0.1",
                "port": server.port,
                "beacon_port": server.beacon_port,
                "password": SecretStr(password),
                **more,
            }
        )
    )


@pytest.fixture
async def ready(server: Ut4Simulator) -> AsyncIterator[Ut4Adapter]:
    item = adapter(server)
    yield item
    await item.close()


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(10):
        while not condition():  # noqa: ASYNC110 - the simulator has no event for everything
            await asyncio.sleep(0.01)


async def test_the_adapter_fulfils_the_contract(server: Ut4Simulator) -> None:
    server.add(SimulatedPlayer("Ben"))
    await check_adapter(adapter(server))
    assert not server.ended
    assert server.visitors == {}


async def test_the_contract_on_a_bad_network(server: Ut4Simulator) -> None:
    chance = random.Random(4)  # noqa: S311 - reproducible, not secret
    server.lose = lambda _data, _incoming: chance.random() < 0.1
    server.shuffle = True
    item = adapter(server)
    await item.list_maps()
    await item.say("still here")
    assert "still here" in server.messages
    await item.close()


def test_the_adapter_is_registered() -> None:
    assert load_registry().get("ut4") is Ut4Adapter


# --- status ------------------------------------------------------------------------------


async def test_status_needs_neither_visit_nor_password(server: Ut4Simulator) -> None:
    server.players = [
        SimulatedPlayer("a"),
        SimulatedPlayer("b", bot=True),
        SimulatedPlayer("c", spectator=True),
    ]
    server.game_password = "secret"
    status = await adapter(server, "").query()
    assert status.name == "Simulated UT4"
    assert (status.players, status.max_players) == (1, 6)
    assert status.map == MapRef("DM-Outpost23")
    assert status.game_type == "Deathmatch"
    assert status.password_protected is True
    assert status.details == {"Bots": "1"}
    assert server.logins == []


async def test_status_without_the_lan_search(
    server: Ut4Simulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From another network segment there is no answer to it; the beacon tells less."""
    monkeypatch.setattr(ue4lan, "LAN_PORT", 9)
    server.players = [SimulatedPlayer("a"), SimulatedPlayer("b", bot=True)]
    item = adapter(server)
    status = await item.query()
    assert (status.players, status.max_players) == (2, 0)
    assert (status.game_type, status.password_protected) == (None, None)
    await item.list_players()  # a visit tells the game type
    assert (await item.query()).game_type == "Deathmatch"
    await item.close()


async def test_the_lan_search_lags_behind(server: Ut4Simulator, ready: Ut4Adapter) -> None:
    server.lan_settings = {"MapName": "DM-Chill", "GameMode": "/Script/X.UTCTFGameMode"}
    status = await ready.query()
    assert status.game_type is None and status.max_players == 6
    server.lan_settings = {"GameMode": "/Script/X.UTCTFGameMode"}
    assert (await ready.query()).game_type == "Capture the Flag"
    await ready.list_players()
    assert (await ready.query()).game_type == "Deathmatch"  # what the visit told is newer


async def test_status_of_a_server_that_is_off(server: Ut4Simulator, ready: Ut4Adapter) -> None:
    server.info_beacon.silent = True
    with pytest.raises(ServerUnreachableError, match="did not answer"):
        await ready.query()
    server.info_beacon.silent = False
    server.info_beacon.mute = True
    with pytest.raises(ServerUnreachableError, match="did not answer"):
        await ready.query()
    server.info_beacon.stop()
    with pytest.raises(ServerUnreachableError):
        await ready.query()


def test_the_beacons_answer_of_a_real_server() -> None:
    data = bytes.fromhex(
        "7e6bc05a8d30000000476f616c2053636f726509300954696d65204c696d697409313009416c6c6f77204f76"
        "657274696d65095472756509005700000047656e676869730930096e6f6e65094b726161676573680930096e"
        "6f6e65094472656b6f7269670930096e6f6e65094b7261676f74680930096e6f6e6509546179650930096e6f"
        "6e65095370617a0930096e6f6e6509000f0000004c414e50696c6f74207465737420000d000000444d2d556e"
        "6465726c616e6400240000002f5363726970742f556e7265616c546f75726e616d656e742e555447616d654d"
        "6f64650000"
    )
    beacon = session._Beacon()
    beacon.channel = 2
    beacon.received(2, BitReader(int.from_bytes(data, "little"), 1793))
    assert beacon.answer is not None
    info = session.read_info(beacon.answer)
    assert info.rules == {"Goal Score": "0", "Time Limit": "10", "Allow Overtime": "True"}
    assert info.players == ("Genghis", "Kraagesh", "Drekorig", "Kragoth", "Taye", "Spaz")
    assert (info.name, info.level) == ("LANPilot test", "DM-Underland")


@pytest.mark.parametrize("players", ["", "a", "a\t1", "a\t1\tnone\tb", "\t\t\t"])
def test_odd_answers_of_the_beacon(players: str) -> None:
    body = BitWriter().bit(True)
    for text in ("Goal Score", players, "name", "../x", ""):
        body.string(text)
    info = session.read_info(BitReader.of(body))
    assert info.rules == {} and len(info.players) <= 1
    assert session.read_info(BitReader.of(BitWriter().bit(False))).level == ""


# --- search in the LAN -------------------------------------------------------------------


async def test_the_scan_finds_the_server(server: Ut4Simulator) -> None:
    found = await Ut4Adapter.discover([IPv4Network("127.0.0.1/32")], 0.2)
    assert found == [
        DiscoveredServer(
            "ut4",
            "127.0.0.1",
            port=server.port,
            name="Simulated UT4",
            game_type="Deathmatch",
            values={"beacon_port": str(server.beacon_port)},
        )
    ]
    assert await Ut4Adapter.discover([IPv4Network("192.0.2.0/24")], 0.1) == []
    server.lan_settings = {"GameMode": "/Script/OtherGame.Mode"}  # the number is no one's own
    assert await Ut4Adapter.discover([IPv4Network("127.0.0.1/32")], 0.1) == []


def test_malformed_and_foreign_lan_answers() -> None:
    nonce = bytes(range(8))
    good = Ut4Simulator().lan_answer(nonce)
    found = ue4lan.read_answer(good, 1337, nonce)
    assert found is not None and found.settings["MapName"] == "DM-Outpost23"
    assert ue4lan.read_answer(good, 1338, nonce) is None
    assert ue4lan.read_answer(good, 1337, bytes(8)) is None
    assert ue4lan.read_answer(b"", 1337, nonce) is None
    for end in range(16, len(good) - 1, 3):
        with pytest.raises(ProtocolError):
            ue4lan.read_answer(good[:end], 1337, nonce)
    answers = ue4lan._Answers(1337, nonce)
    for data in (good[:40], good + bytes(9000), bytes(20)):
        answers.datagram_received(data, ("127.0.0.1", 14808))
    assert answers.queue.empty()
    for _ in range(ue4lan.MAX_ANSWERS + 5):
        answers.datagram_received(good, ("127.0.0.1", 14808))
    assert answers.queue.qsize() == ue4lan.MAX_ANSWERS


def test_a_setting_of_unknown_length_ends_the_list() -> None:
    nonce = bytes(8)
    data = (
        Ut4Simulator()
        .lan_answer(nonce)
        .replace(b"\x00\x00\x00\x07MapName\x06", b"\x00\x00\x00\x07MapName\x08")
    )
    found = ue4lan.read_answer(data, 1337, nonce)
    assert found is not None and "GameMode" in found.settings and "MapName" not in found.settings


async def test_two_servers_on_one_machine(
    answer_port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A question to the machine reaches one of them only, a broadcast both. 127.0.0.2 plays
    the broadcast address here."""
    monkeypatch.setattr(ue4lan, "BROADCAST", "127.0.0.2")
    first = Ut4Simulator(answer_port=answer_port, answer_address="127.0.0.2")
    second = Ut4Simulator(
        answer_port=answer_port, answer_address="127.0.0.2", path=f"{MAPS}/DM-Chill"
    )
    await first.start()
    await second.start(lan=("127.0.0.2", first.lan_port))
    monkeypatch.setattr(ue4lan, "LAN_PORT", first.lan_port)
    try:
        for server, level in ((first, "DM-Outpost23"), (second, "DM-Chill")):
            found = await ue4lan.ask_one("127.0.0.1", server.port, 1337, 0.3)
            assert found is not None and found.settings["MapName"] == level
        assert await ue4lan.ask_one("127.0.0.1", 9, 1337, 0.05) is None
        assert await ue4lan.ask_one("a..b", 9, 1337, 0.05) is None
    finally:
        first.stop()
        second.stop()


# --- visits ------------------------------------------------------------------------------


async def test_a_wrong_password_is_sent_once(server: Ut4Simulator) -> None:
    item = adapter(server, "wrong")
    for _ in range(3):
        with pytest.raises(AuthenticationError, match="Rcon password") as error:
            await item.say("hello")
        assert "wrong" not in str(error.value)
    assert server.wrong_passwords == 1
    await item.list_players()  # which needs none
    await item.close()
    with pytest.raises(AuthenticationError, match="empty"):
        await adapter(server, "").say("hello")


async def test_a_server_with_a_game_password(server: Ut4Simulator) -> None:
    server.game_password = "abc"
    with pytest.raises(AuthenticationError, match="password for players"):
        await adapter(server).list_players()
    item = adapter(server, game_password="abc")
    assert await item.list_players() == []
    await item.close()
    logins = len(server.logins)
    with pytest.raises(CommandRejectedError, match="no spaces") as error:
        await adapter(server, game_password="a?b=c").list_players()
    assert "a?b=c" not in str(error.value)
    assert len(server.logins) == logins


@pytest.mark.parametrize(
    ("reason", "error", "text"),
    [
        ("NOTLOGGEDIN", CommandRejectedError, "-Lan"),
        ("BANNED", CommandRejectedError, "banned"),
        ("Server full.", CommandRejectedError, "spectator places"),
        ("Something\nelse", CommandRejectedError, "Somethingelse"),
    ],
)
async def test_refusals_are_explained(
    server: Ut4Simulator, ready: Ut4Adapter, reason: str, error: type[AdapterError], text: str
) -> None:
    server.refusal = reason
    with pytest.raises(error, match=text):
        await ready.list_players()


async def test_another_version_of_the_game(server: Ut4Simulator, ready: Ut4Adapter) -> None:
    server.version += 1
    with pytest.raises(ProtocolError, match="another version"):
        await ready.list_players()


async def test_lanpilot_stays_for_a_while_and_leaves(
    server: Ut4Simulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ut4, "IDLE_SECONDS", 0.2)
    item = adapter(server)
    await item.say("one")
    await item.say("two")
    assert len(server.logins) == 1
    assert server.logins[0] == "?Name=LANPilot?VersionCheck=1?SpectatorOnly=1"
    await until(lambda: not server.visitors)
    await item.say("three")
    assert len(server.logins) == 2
    await item.close()
    assert not server.visitors


# --- maps --------------------------------------------------------------------------------


async def test_every_map_comes_with_its_game_types(server: Ut4Simulator, ready: Ut4Adapter) -> None:
    maps = await ready.list_maps()
    assert CHILL in maps and FACE in maps
    assert {item.game_type for item in maps if item.key == "DM-Chill"} == {
        "Deathmatch",
        "Team Deathmatch",
        "Duel",
        "Showdown",
        "Duel Showdown",
    }
    assert {item.game_type for item in maps if item.key.startswith("FR-")} == {"Blitz", "Siege"}


async def test_change_map_and_game_type(server: Ut4Simulator, ready: Ut4Adapter) -> None:
    await ready.change_map(FACE)
    assert server.travels == [f"{MAPS}/CTF-Face?Game=CTF"]
    status = await ready.query()
    assert status.map == MapRef("CTF-Face") and status.game_type == "Capture the Flag"
    # The LAN search still tells the type before, LANPilot knows better.
    server.lan_settings = {"GameMode": "/Script/UnrealTournament.UTDMGameMode"}
    assert (await ready.query()).game_type == "Capture the Flag"


async def test_a_map_the_server_does_not_have(server: Ut4Simulator, ready: Ut4Adapter) -> None:
    server.maps.remove(CHILL.extra[PATH_KEY].lower())
    with pytest.raises(CommandRejectedError, match="does not have this map"):
        await ready.change_map(CHILL)
    assert server.travels == []


@pytest.mark.parametrize(
    "target",
    [
        MapRef("DM-Chill", None, "Deathmatch"),
        MapRef("DM-Chill", None, "Nonsense", CHILL.extra),
        MapRef("DM-Chill", None, None, CHILL.extra),
        MapRef("x", None, "Deathmatch", {PATH_KEY: "/Game/DM-X?Game=DM"}),
        MapRef("x", None, "Deathmatch", {PATH_KEY: "/Game/DM-X|quit"}),
        MapRef("x", None, "Deathmatch", {PATH_KEY: "/Game/DM-X\n"}),
        MapRef("x", None, "Deathmatch", {PATH_KEY: "/Engine/DM-X"}),
        MapRef("x", None, "Deathmatch", {PATH_KEY: "DM-X"}),
    ],
)
async def test_targets_that_are_never_sent(
    server: Ut4Simulator, ready: Ut4Adapter, target: MapRef
) -> None:
    with pytest.raises(CommandRejectedError, match="cannot be sent"):
        await ready.change_map(target)
    assert server.logins == []


async def test_the_server_does_not_start_the_change(
    server: Ut4Simulator, ready: Ut4Adapter
) -> None:
    server.refuses_travel = True
    with pytest.raises(CommandRejectedError, match="did not start the change"):
        await ready.change_map(CHILL)


async def test_an_announced_change_that_does_not_happen(
    server: Ut4Simulator, ready: Ut4Adapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.countdown = 60
    monkeypatch.setattr(ut4, "CHANGE_SECONDS", 0.5)
    with pytest.raises(CommandRejectedError, match="did not make it"):
        await ready.change_map(CHILL)


async def test_a_slow_map_is_reported_as_loading(
    server: Ut4Simulator, ready: Ut4Adapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.loading = 60
    monkeypatch.setattr(ut4, "CHANGE_SECONDS", 1.0)
    monkeypatch.setattr(session, "INFO_SECONDS", 0.2)
    await ready.change_map(CHILL)
    with pytest.raises(ServerUnreachableError, match="loading a map"):
        await ready.query()


async def test_maps_added_by_hand(server: Ut4Simulator, ready: Ut4Adapter) -> None:
    server.maps.add("/game/maps/dm-mine")
    found = await ready.look_up_map("/Game/Maps/DM-Mine")
    assert found == MapRef("DM-Mine", None, "Deathmatch", {PATH_KEY: "/Game/Maps/DM-Mine"})
    assert server.next_map == server.level  # asking does not change what comes next
    team = await ready.look_up_map(" /Game/Maps/DM-Mine?game=tdm ")
    assert team.game_type == "Team Deathmatch"
    await ready.change_map(team)
    assert server.travels == ["/Game/Maps/DM-Mine?Game=TDM"]
    with pytest.raises(CommandRejectedError, match="does not have this map"):
        await ready.look_up_map("/Game/Maps/DM-Other")
    for key in ("DM-Mine", "/Game/../DM-Mine?x=1", "/Game/Maps/DM-Mine?Game=TDM?Admin=1", ""):
        with pytest.raises(CommandRejectedError, match="Enter the map's path"):
            await ready.look_up_map(key)
    for key in ("/Game/Maps/AS-Mine", "/Game/Maps/DM-Mine?Game=XX"):
        with pytest.raises(CommandRejectedError, match="does not know this game type"):
            await ready.look_up_map(key)


async def test_restart(server: Ut4Simulator, ready: Ut4Adapter) -> None:
    await ready.restart(RestartMode.HARD)
    assert server.travels == [f"{MAPS}/DM-Outpost23?Game=DM"]
    with pytest.raises(UnsupportedError):
        await ready.restart(RestartMode.SOFT)
    server.game_class = "/Game/Mod/Mod.Mod_C"
    await ready.restart(RestartMode.HARD)
    assert server.travels[-1] == "?Restart"
    assert server.level == f"{MAPS}/DM-Outpost23"


# --- after a match -----------------------------------------------------------------------


async def test_no_change_while_the_server_reports_a_result(
    server: Ut4Simulator, ready: Ut4Adapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.set_state("WaitingPostMatch")
    server.reporting = True
    with pytest.raises(CommandRejectedError, match=r"match has just ended.* 3[23] seconds"):
        await ready.change_map(CHILL)
    with pytest.raises(CommandRejectedError, match=r"match has just ended.* 3[23] seconds"):
        await ready.restart(RestartMode.HARD)
    assert server.travels == []
    server.set_state("MapVoteHappening")
    monkeypatch.setattr(ut4, "REPORT_SECONDS", 1.0)  # a short rest is waited for
    server.reporting = False
    await ready.change_map(CHILL)
    assert not server.ended and server.level.endswith("DM-Chill")


async def test_the_end_of_a_match_is_remembered_between_visits(
    server: Ut4Simulator, ready: Ut4Adapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = time.monotonic()
    clock = [now]
    server.set_state("WaitingPostMatch")
    await ready.list_players()
    assert ready._over is not None
    await ready._leave()
    monkeypatch.setattr(ut4, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    clock[0] = now + 40
    assert ready._over[0] + ut4.REPORT_SECONDS < clock[0]
    await ready.list_players()
    assert ready._over == (ready._over[0], clock[0]) and ready._over[0] < now + 5
    # Long after that it must be another match.
    await ready._leave()
    clock[0] = now + 400
    await ready.list_players()
    assert ready._over == (clock[0], clock[0])
    await ready._leave()
    server.set_state("InProgress")
    await ready.list_players()
    assert ready._over is None


async def test_a_server_that_does_not_report(server: Ut4Simulator) -> None:
    server.set_state("WaitingPostMatch")
    item = adapter(server, skips_report=True)
    await item.change_map(CHILL)
    assert server.level.endswith("DM-Chill")


# --- players -----------------------------------------------------------------------------


async def test_the_player_list(server: Ut4Simulator, ready: Ut4Adapter) -> None:
    for item in (
        SimulatedPlayer("Ben", score=7, ping=3),
        SimulatedPlayer("Kragoth", bot=True, score=-1),
        SimulatedPlayer("Eve", spectator=True),
        SimulatedPlayer("Gone", inactive=True),
        SimulatedPlayer("x" * 200 + "\x07"),
    ):
        server.add(item)
    ben, bot, eve, long = await ready.list_players()
    assert ben == Player("name:Ben", "Ben", score=7, ping=12, can_ban=False)
    assert (bot.bot, bot.score, bot.ping, bot.can_kick) == (True, -1, None, False)
    assert (eve.team, eve.ping, eve.can_kick) == ("Spectator", 0, True)
    assert len(long.name) <= 64
    server.players[0].score = 9
    server.update_entry(server.players[0])
    await asyncio.sleep(0.1)
    assert (await ready.list_players())[0].score == 9


async def test_kick(server: Ut4Simulator, ready: Ut4Adapter) -> None:
    server.add(SimulatedPlayer("Ben"))
    server.add(SimulatedPlayer("Eve"))
    ben, _ = await ready.list_players()
    await ready.kick(ben, "a reason | quit")
    assert [item.name for item in server.players] == ["Eve"]
    with pytest.raises(CommandRejectedError, match="has left"):
        await ready.kick(ben)
    server.kick_delay = 60
    with pytest.raises(CommandRejectedError, match="did not remove"):
        await ready.kick((await ready.list_players())[0])


@pytest.mark.parametrize(
    "names", [("Ben", "ben"), ("INVALID", "Eve"), ("LANPilot", "Eve"), ("0a" * 16, "Eve")]
)
async def test_names_whose_kick_would_hit_others(
    server: Ut4Simulator, ready: Ut4Adapter, names: tuple[str, str]
) -> None:
    for name in names:
        server.add(SimulatedPlayer(name))
    first, _ = await ready.list_players()
    assert not first.can_kick
    with pytest.raises(CommandRejectedError, match="would remove others"):
        await ready.kick(first)
    await asyncio.sleep(0.1)
    assert len(server.players) == 2


# --- bots, limits, messages ---------------------------------------------------------------


async def test_bots_during_a_match(server: Ut4Simulator, ready: Ut4Adapter) -> None:
    server.add(SimulatedPlayer("Ben"))
    server.add(SimulatedPlayer("Eve", spectator=True))
    server.set_state("InProgress")
    assert await ready.read_bots() == BotSettings(1, BotMode.FILL, None)
    await ready.set_bots(BotSettings(4, BotMode.FILL, "5"))
    assert server.commands == ["SetBotCount 3"]
    now = await ready.read_bots()
    assert now == BotSettings(4, BotMode.FILL, "5") and now.pending
    await ready.set_bots(BotSettings(1, BotMode.FILL, "5"))  # nobody but Ben
    assert server.commands[-1] == "KillBots"
    await ready.set_bots(BotSettings(4, BotMode.FILL, "5"))
    await ready.restart(RestartMode.HARD)
    assert server.travels[-1].endswith("?BotFill=4?Difficulty=5")
    assert not (await ready.read_bots()).pending


async def test_bots_the_server_does_not_have(
    server: Ut4Simulator, ready: Ut4Adapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ut4, "BOTS_SECONDS", 0.0)
    server.warm_up = 6
    server.set_state("WaitingToStart")
    await ready.set_bots(BotSettings(3, BotMode.FILL, "1"))
    assert (await ready.read_bots()).count == 3  # before a match their number says nothing
    server.fill = 5
    server.set_state("InProgress")
    await until(lambda: sum(item.bot for item in server.players) == 5)
    await asyncio.sleep(0.1)
    assert (await ready.read_bots()).count == 5  # so LANPilot sets them again
    ready.forget_bots()
    assert await ready.read_bots() == BotSettings(5, BotMode.FILL, None)
    for settings in (BotSettings(17, BotMode.FILL, "1"), BotSettings(1, BotMode.FILL, "9")):
        with pytest.raises(CommandRejectedError):
            await ready.set_bots(settings)


async def test_limits_come_with_the_next_map(server: Ut4Simulator, ready: Ut4Adapter) -> None:
    limits = await ready.read_limits()
    assert limits.game_type == "Deathmatch" and limits.values == {"time": 15, "score": 0}
    await ready.set_limits({"score": 20})
    assert (await ready.read_limits()).pending
    await ready.restart(RestartMode.HARD)
    assert server.travels[-1].endswith("?Game=DM?TimeLimit=?GoalScore=20")
    now = await ready.read_limits()
    assert now.values == {"time": 15, "score": 20} and not now.pending
    await ready.change_map(FACE)  # another type has limits of its own
    assert server.travels[-1].endswith("?Game=CTF?TimeLimit=?GoalScore=")
    now = await ready.read_limits()
    assert now.values == {"time": 15, "score": 0}  # the server tells the seconds of a half
    blitz = next(item for item in await ready.list_maps() if item.game_type == "Blitz")
    await ready.set_limits({"time": 10})
    await ready.change_map(blitz)
    assert server.travels[-1].endswith("?Game=FLAGRUN?TimeLimit=?GoalScore=")
    assert (await ready.read_limits()).fields == ()
    with pytest.raises(CommandRejectedError):
        await ready.set_limits({"time": 10})


async def test_messages_are_no_commands(server: Ut4Simulator, ready: Ut4Adapter) -> None:
    for text in ("quit | exit", "Grüße €", ";?="):
        await ready.say(text)
    assert server.messages == ["quit | exit", "Grüße €", ";?="]
    assert server.commands == []


async def test_console(server: Ut4Simulator, ready: Ut4Adapter) -> None:
    assert "keeps the output" in await ready.console("stat fps")
    assert await ready.console("say hi") == "hi"
    for command in (
        "quit",
        " QUIT now",
        "stat fps|exit",
        "servertravel DM-X",
        "open DM-X",
        "'debug crash",
        "",
        "a\nb",
        "x" * 500,
    ):
        with pytest.raises(CommandRejectedError):
            await ready.console(command)
    assert server.commands == ["stat fps", "say hi"]
    names = {item.name for item in (await ready.list_commands()).commands}
    assert "SetBotCount" in names and not {name.lower() for name in names} & ut4.REFUSED_COMMANDS


# --- the connection ----------------------------------------------------------------------


def test_packed_numbers() -> None:
    for value in (0, 1, 127, 128, 300, 2**32 - 1):
        assert read_packed(BitReader.of(write_packed(BitWriter(), value))) == value
    with pytest.raises(ProtocolError):
        read_packed(BitReader((1 << 64) - 1, 64))


def test_an_entry_of_a_real_server() -> None:
    """LANPilot's own, as the server sent it: owner, name, number, two marks, a time."""
    data = bytes.fromhex(
        "1408481200000098829ca0d2d8dee8004c3a0200005cc2b41910c0a973206b01000060082988ea8b"
        "e96d2c8c0d000000000000"
    )
    block = BitReader(int.from_bytes(data, "little"), 405)
    values = read_properties(block, session.PLAYER_KINDS)
    assert values == {5: 2, 18: "LANPilot", 19: 285, 23: True, 24: True}


def test_properties_end_at_an_unknown_one() -> None:
    body = BitWriter().bit(False)
    write_packed(body, 20).bit(True)
    write_packed(body, 99)
    write_packed(body, 21).bit(True)
    assert read_properties(BitReader.of(body), {20: "bool", 21: "bool"}) == {20: True}
    with pytest.raises(ProtocolError):
        read_properties(BitReader.of(BitWriter().bit(True)), {})
    name = write_packed(BitWriter().bit(False), 20).bit(True)
    assert read_properties(BitReader.of(write_packed(name, 7)), {20: "name"}) == {20: 7}


def test_endless_names_are_refused() -> None:
    nested = BitWriter().bit(False).int32(1)
    for _ in range(40):
        write_packed(nested, 3).bits(1, 8)
    with pytest.raises(ProtocolError):
        read_names(BitReader.of(nested), {})
    for count in (-1, 5000):
        with pytest.raises(ProtocolError):
            read_names(BitReader.of(BitWriter().bit(False).int32(count)), {})
    with pytest.raises(ProtocolError):
        read_names(BitReader.of(BitWriter().bit(True)), {})


def test_parts_of_the_map_have_their_own_name() -> None:
    body = write_packed(BitWriter(), 7)
    assert read_appearance(BitReader.of(body), {7: "Lift"}) == Appearance(7, "Lift")


async def test_random_datagrams_never_raise(server: Ut4Simulator, ready: Ut4Adapter) -> None:
    await ready.list_players()
    assert ready._session is not None
    connection = ready._session._connection
    chance = random.Random(3)  # noqa: S311
    for _ in range(3000):
        data = chance.randbytes(chance.randrange(1, 120)) + b"\x03"
        connection._nonsense = 0
        connection.datagram_received(data, ("127.0.0.1", server.port))


async def test_a_long_answer_comes_in_parts(server: Ut4Simulator, ready: Ut4Adapter) -> None:
    server.part_bits = server.info_beacon.part_bits = 200
    for number in range(40):
        server.add(SimulatedPlayer(f"Player {number:02}"))
    assert len(await ready.list_players()) == 40
    assert (await ready.query()).players == 40


def test_a_call_is_written_as_the_game_does() -> None:
    call = write_call(104, 189, "", "Hi", False)
    reader = BitReader.of(call)
    assert (reader.bit(), reader.bit()) == (False, True)
    assert read_packed(reader) == reader.left
    assert reader.below(190) == 104
    assert read_packed(reader) == reader.left
    assert (reader.bit(), reader.bit(), reader.string(), reader.bit()) == (False, True, "Hi", False)
