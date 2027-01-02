"""OpenRA against the simulator (docs/protocols/openra.md)."""

from __future__ import annotations

import asyncio
import struct
from collections.abc import AsyncIterator, Callable
from ipaddress import IPv4Network

import pytest
from pydantic import SecretStr, ValidationError

from lanpilot.core import catalog
from lanpilot.core.adapters import (
    AuthenticationError,
    BotMode,
    BotSettings,
    CommandRejectedError,
    MapRef,
    Player,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.core.transports import openra as transport
from lanpilot.core.transports.openra import (
    INVALID,
    KEY,
    READY,
    Note,
    order,
    read_beacon,
    read_order,
    read_yaml,
    request,
    write_text,
)
from lanpilot.games import openra as game
from lanpilot.games.openra import (
    COMMANDS,
    Dune2000Adapter,
    OpenRAAdapter,
    OpenRAConnection,
    RedAlertAdapter,
    TiberianDawnAdapter,
)
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.openra import MAPS, OpenRASimulator, Person

FIRST, SMALL, LARGE = MAPS
PASSWORD = "lanpilot-test-password"
RUSH = BotSettings(2, BotMode.FIXED, "rush")


def connect(
    server: OpenRASimulator,
    *,
    password: str = "",
    kind: type[OpenRAAdapter] = RedAlertAdapter,
) -> OpenRAAdapter:
    adapter = kind(
        OpenRAConnection(host="127.0.0.1", port=server.port, password=SecretStr(password))
    )
    adapter._host.seconds = 0.5
    adapter._host.return_seconds = 0.02
    return adapter


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(game, "START_SECONDS", 0.02)


@pytest.fixture
async def server(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[OpenRASimulator]:
    simulator = OpenRASimulator()
    await simulator.start()
    monkeypatch.setattr(transport, "BEACON_PORT", simulator.beacon_port)
    yield simulator
    await simulator.stop()


@pytest.fixture
async def adapter(server: OpenRASimulator) -> AsyncIterator[OpenRAAdapter]:
    found = connect(server)
    yield found
    await found.close()


async def until(ready: Callable[[], bool], seconds: float = 2.0) -> None:
    async with asyncio.timeout(seconds):
        while not ready():  # noqa: ASYNC110 - a test may look twice
            await asyncio.sleep(0.005)


def in_match(server: OpenRASimulator, adapter: OpenRAAdapter) -> bool:
    visit = adapter._host._visit
    return server.playing and (visit is None or not visit.open)


async def player(adapter: OpenRAAdapter, name: str) -> Player:
    return next(item for item in await adapter.list_players() if item.name == name)


async def start_match(server: OpenRASimulator, adapter: OpenRAAdapter, *names: str) -> list[Person]:
    await adapter.query()
    people = [await Person(server, name).join() for name in names]
    for person in people:
        person.command(f"state {READY}")
    await until(lambda: in_match(server, adapter))
    return people


# --- the protocol ---------------------------------------------------------------------------


def test_packets_match_recorded_ones() -> None:
    assert order("Command", "spectate").hex() == "ff07436f6d6d616e640400087370656374617465"
    assert request(b"\xff").hex() == "0500000000000000ff"
    long = "x" * 300
    assert write_text(long)[:2] == b"\xac\x02"
    assert read_order(order("SyncInfo", long)) == ("SyncInfo", long)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x65" + bytes(12),
        b"\xff",
        b"\xff\x04Chat",
        b"\xff\x04Chat\x04",
        b"\xff\x04Chat\x04\x00\x7fx",  # a text longer than the packet
        b"\xff\x04Chat\x05\x00\x01x",  # a field LANPilot does not know the size of
        b"\xff" + b"\xff" * 9,
    ],
)
def test_odd_orders_are_refused(data: bytes) -> None:
    with pytest.raises(transport._MalformedError):
        read_order(data)


def test_an_order_without_a_text() -> None:
    disable = b"\xff\x10DisableChatEntry\x20\x00\x88\x13\x00\x00"
    assert read_order(disable) == ("DisableChatEntry", "")


def test_yaml() -> None:
    top = read_yaml(
        "A@1:\n\tName: x: y\\#z\n\tEmpty:\n\t\tDeep: 1\n\t\t\t\t\tToo deep: 2\nB: 3\n\n"
    )
    first, second = top.nodes
    assert (first.key, first.get("Name"), second.value) == ("A@1", "x: y#z", "3")
    assert [node.key for node in first.below("Empty")] == ["Deep"]
    assert first.below("Empty")[0].nodes == []
    assert first.get("nothing") == "" and first.below("nothing") == []


def test_yaml_is_bounded() -> None:
    deep = "\n".join("\t" * level + "k: v" for level in range(2000))
    assert len(read_yaml(deep).nodes) == 1
    assert len(read_yaml("a: b\n" * 30_000).nodes) == transport.MAX_LINES


@pytest.mark.parametrize("text", ["", "x", "-", "9" * 40, "1e5", "\N{ARABIC-INDIC DIGIT FIVE}"])
def test_odd_numbers(text: str) -> None:
    assert transport._number(text) == 0


def test_notes_are_readable() -> None:
    assert str(Note(KEY + "kick-none")) == "kick none"
    assert str(Note(KEY + "joined", {"player": "Ann"})) == "joined (player: Ann)"
    assert str(Note("", text="Welcome")) == "Welcome"


def test_the_beacon() -> None:
    text = (
        b"Game:\n\tName: Lobby\n\tAddress: 0.0.0.0:1234\n\tMod: ra\n\tVersion: v\n\tMap: m\n"
        b"\tState: 2\n\tMaxPlayers: 3\n\tProtected: True\n\tClients:\n\t\tClient@0:\n"
        b"\t\t\tName: Ann\n\t\t\tTeam: 1\n\t\t\tIsSpectator: False\n\t\t\tIsBot: False\n"
    )
    seen = read_beacon(b"\x00\x0dOpenRALANGame\x75\x22" + struct.pack(">H", len(text)) + text)
    assert seen is not None and seen.playing and seen.protected
    assert (seen.port, seen.name, seen.places, seen.clients[0].name) == (1234, "Lobby", 3, "Ann")
    for other in (b"", b"\x00\x05Other", transport.PROBE, transport.PROBE + b"\0\0\0\1x"):
        assert read_beacon(other) is None


# --- the lobby ------------------------------------------------------------------------------


async def test_contract(server: OpenRASimulator, adapter: OpenRAAdapter) -> None:
    server.maps = {key: (title, 8) for key, (title, _) in MAPS.items()}
    await check_adapter(adapter)
    assert not server.crashed


async def test_contract_in_an_older_release(server: OpenRASimulator) -> None:
    server.protocol, server.version, server.pool = 20, "release-20231010", False
    older = connect(server)
    # Without a list of maps there is only the one that is loaded, which is no work for a rotation.
    assert [item.key for item in await older.list_maps()] == [FIRST]
    await older.change_map(MapRef(LARGE))
    status = await older.query()
    assert status.map == MapRef(LARGE, name="Big Lake")
    await older.close()


async def test_lanpilot_is_the_host_and_watches(
    server: OpenRASimulator, adapter: OpenRAAdapter
) -> None:
    status = await adapter.query()
    me = server.members[0]
    assert (me.name, me.admin, me.slot, me.state) == ("LANPilot", True, "", INVALID)
    assert (status.name, status.players, status.max_players) == ("Test lobby", 0, 4)
    assert status.map == MapRef(FIRST)
    assert status.details == {"Version": "release-20250330", "State": "In the lobby"}
    assert await adapter.list_players() == []
    person = await Person(server, "Ann").join()
    guest = await Person(server, "Ben").join()
    guest.command("spectate")
    await until(lambda: server.members[-1].slot == "")
    await asyncio.sleep(0.05)
    status = await adapter.query()
    assert (status.players, status.details["Spectators"]) == (1, "1")
    assert [(item.name, item.team) for item in await adapter.list_players()] == [
        ("Ann", None),
        ("Ben", "Spectators"),
    ]
    assert server.joined.count("LANPilot") == 1
    await person.leave()
    await guest.leave()


async def test_map_names(server: OpenRASimulator, adapter: OpenRAAdapter) -> None:
    known = next(iter(catalog.load().keys("openra_ra")))
    server.maps = {**MAPS, known: ("Its title", 2)}
    await adapter.change_map(MapRef(LARGE))
    await adapter.change_map(MapRef(known))
    maps = {item.key: item.name for item in await adapter.list_maps()}
    # The server names a map when it loads it. The name of a known one comes from the catalogue.
    assert maps == {FIRST: None, SMALL: None, LARGE: "Big Lake", known: None}
    name = catalog.load().name("openra_ra", known)
    assert name is not None and name.endswith(")")


@pytest.mark.parametrize("kind", [RedAlertAdapter, TiberianDawnAdapter, Dune2000Adapter])
async def test_without_a_map_pool(kind: type[OpenRAAdapter]) -> None:
    simulator = OpenRASimulator(pool=False, mod=kind.mod, beacon=False)
    await simulator.start()
    adapter = connect(simulator, kind=kind)
    keys = [item.key for item in await adapter.list_maps()]
    assert len(keys) > 40 and set(catalog.load().keys(kind.id)) < set(keys)
    await adapter.close()
    await simulator.stop()


async def test_unknown_maps(server: OpenRASimulator, adapter: OpenRAAdapter) -> None:
    with pytest.raises(CommandRejectedError, match="does not have this map"):
        await adapter.change_map(MapRef("a" * 40))
    server.searches = True
    with pytest.raises(CommandRejectedError, match="looking for it"):
        await adapter.change_map(MapRef("a" * 40))
    before = list(server.commands)
    for key in ("x", f"{FIRST} 1", FIRST + "\n", "A" * 40):
        with pytest.raises(CommandRejectedError):
            await adapter.change_map(MapRef(key))
        with pytest.raises(CommandRejectedError):
            await adapter.set_rotation([MapRef(key)])
    assert server.commands == before


async def test_kick_and_ban(server: OpenRASimulator, adapter: OpenRAAdapter) -> None:
    await adapter.query()
    for name in ("Ann", "Ben"):
        await Person(server, name).join()
    await asyncio.sleep(0.05)
    ann, ben = await player(adapter, "Ann"), await player(adapter, "Ben")
    await adapter.kick(ann, "some reason")
    with pytest.raises(CommandRejectedError, match="No player"):
        await adapter.kick(ann)
    with pytest.raises(CommandRejectedError, match="No player"):
        await adapter.kick(Player(ben.id, "Somebody else"))
    me = server.members[0]
    with pytest.raises(CommandRejectedError, match="No player"):
        await adapter.kick(Player(str(me.index), me.name))
    await adapter.ban(ben)
    assert server.bans == {"Ben"}
    assert server.commands[-2:] == [f"kick {ann.id} False", f"kick {ben.id} True"]


async def test_chat(server: OpenRASimulator, adapter: OpenRAAdapter) -> None:
    await adapter.query()
    ann = await Person(server, "Ann").join()
    await adapter.say("  ")
    await adapter.say("/kick ä \U0001f600")
    assert server.chat == ["/kick ä \U0001f600"]
    await until(lambda: any(name == "Chat" for _, name, _ in ann.heard))
    server.chat_limit = 1
    with pytest.raises(CommandRejectedError, match="number of messages"):
        await adapter.say("again")


# --- the match ------------------------------------------------------------------------------


async def test_the_match_starts_when_everybody_is_ready(
    server: OpenRASimulator, adapter: OpenRAAdapter
) -> None:
    await adapter.query()
    ann = await Person(server, "Ann").join()
    ben = await Person(server, "Ben").join()
    guest = await Person(server, "Guest").join()
    guest.command("spectate")
    ann.command(f"state {READY}")
    await asyncio.sleep(0.1)
    assert not server.playing
    ben.command(f"state {READY}")
    await until(lambda: in_match(server, adapter))
    # LANPilot is not in the match, which would have to wait for it at every moment.
    assert {item.name for item in server.matches[0]} == {"Ann", "Ben"}
    status = await adapter.query()
    assert status.details["State"] == "A match is running"
    assert (status.players, status.max_players, status.password_protected) == (2, 4, False)
    players = await adapter.list_players()
    assert [(item.name, item.can_kick, item.can_ban) for item in players] == [
        ("Ann", False, False),
        ("Ben", False, False),
    ]
    for call in (
        adapter.change_map(MapRef(LARGE)),
        adapter.kick(players[0]),
        adapter.set_bots(RUSH),
        adapter.say("hello"),
        adapter.console("option fog False"),
    ):
        with pytest.raises(CommandRejectedError, match="match is running"):
            await call


async def test_one_person_is_not_always_enough(
    server: OpenRASimulator, adapter: OpenRAAdapter
) -> None:
    server.alone = False
    await adapter.query()
    ann = await Person(server, "Ann").join()
    ann.command(f"state {READY}")
    await asyncio.sleep(0.1)
    assert "startgame" not in server.commands
    ben = await Person(server, "Ben").join()
    ben.command(f"state {READY}")
    await until(lambda: server.playing)


async def test_a_required_place_has_to_be_taken(
    server: OpenRASimulator, adapter: OpenRAAdapter
) -> None:
    server.required = {"Multi1"}
    await adapter.query()
    ann = await Person(server, "Ann").join()
    ann.command(f"state {READY}")
    await asyncio.sleep(0.1)
    assert "startgame" not in server.commands


async def test_a_refused_start_is_not_repeated(
    server: OpenRASimulator, adapter: OpenRAAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "_do_startgame", lambda member: None)
    await adapter.query()
    ann = await Person(server, "Ann").join()
    ann.command(f"state {READY}")
    await until(lambda: "startgame" in server.commands)
    await asyncio.sleep(0.1)
    assert server.commands.count("startgame") == 1
    ann.command("state NotReady")
    await asyncio.sleep(0.05)
    ann.command(f"state {READY}")
    await until(lambda: server.commands.count("startgame") == 2)


async def test_the_next_lobby_gets_map_options_and_bots_back(
    server: OpenRASimulator, adapter: OpenRAAdapter
) -> None:
    await adapter.change_map(MapRef(LARGE))
    await adapter.console("option gamespeed fast")
    await adapter.set_bots(RUSH)
    (ann,) = await start_match(server, adapter, "Ann")
    # The bots are played by the computer of somebody who is in the match.
    bots = [item for item in server.matches[0] if item.bot]
    assert len(bots) == 2 and {item.controller for item in bots} == {ann.index}
    assert await adapter.read_bots() == RUSH
    await ann.leave()
    await until(lambda: not server.playing and len(server.members) == 3)
    status = await adapter.query()
    assert status.map is not None and status.map.key == LARGE
    assert server.options["gamespeed"] == "fast"
    assert await adapter.read_bots() == RUSH
    assert server.members[0].admin and server.members[0].name == "LANPilot"
    assert "option cheats False" not in server.commands  # locked


async def test_the_rotation(server: OpenRASimulator, adapter: OpenRAAdapter) -> None:
    await adapter.set_rotation([MapRef(FIRST), MapRef(SMALL)], 1)
    assert (await adapter.read_rotation()).next == MapRef(SMALL)
    (ann,) = await start_match(server, adapter, "Ann")
    await ann.leave()
    await until(lambda: server.map == SMALL)
    assert (await adapter.query()).map is not None
    assert (await adapter.read_rotation()).next is None  # LANPilot names the next one
    await adapter.set_rotation([])
    assert (await adapter.read_rotation()).next is None


async def test_the_gap_between_match_and_lobby(
    server: OpenRASimulator, adapter: OpenRAAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.loading_seconds = 30
    (ann,) = await start_match(server, adapter, "Ann")
    await adapter.query()
    await ann.leave()
    await until(lambda: not server.members)
    server.playing = False
    assert (await adapter.query()).players == 1  # still that of the match
    monkeypatch.setattr(game, "LOADING_SECONDS", 0.0)
    with pytest.raises(ServerUnreachableError):
        await adapter.query()


async def test_lanpilot_leaves_if_a_match_starts_with_it(
    server: OpenRASimulator, adapter: OpenRAAdapter
) -> None:
    await adapter.query()
    visit = adapter._host._visit
    assert visit is not None
    server.members[0].send(order("StartGame", ""))
    await until(lambda: not visit.open)
    assert visit.match


async def test_lanpilot_goes_on_saying_that_it_has_no_map(
    server: OpenRASimulator, adapter: OpenRAAdapter
) -> None:
    await adapter.console("option gamespeed fast")  # makes everybody "NotReady"
    await until(lambda: server.members[0].state == INVALID)


# --- bots -----------------------------------------------------------------------------------


async def test_bots(server: OpenRASimulator, adapter: OpenRAAdapter) -> None:
    await adapter.set_bots(RUSH)
    await adapter.set_bots(BotSettings(3, BotMode.FIXED, "naval"))
    assert [item.bot for item in server.members[1:]] == ["naval"] * 3
    players = await adapter.list_players()
    assert {(item.name, item.bot, item.can_kick) for item in players} == {("Naval", True, False)}
    status = await adapter.query()
    assert (status.players, status.max_players) == (3, 4)
    await adapter.set_bots(BotSettings(0, BotMode.FIXED, "naval"))
    assert len(server.members) == 1
    assert await adapter.read_bots() == BotSettings(0, BotMode.FIXED, "naval")


async def test_a_place_stays_free_for_people(
    server: OpenRASimulator, adapter: OpenRAAdapter
) -> None:
    await adapter.change_map(MapRef(SMALL))
    await adapter.set_bots(RUSH)
    assert sum(bool(item.bot) for item in server.members) == 1
    now = await adapter.read_bots()
    assert now == RUSH and now.pending
    await adapter.change_map(MapRef(LARGE))
    assert await adapter.read_bots() == BotSettings(1, BotMode.FIXED, "rush")  # LANPilot acts
    server.no_bots = True
    await adapter.change_map(MapRef(FIRST))
    server.members = server.members[:1]
    await adapter.set_bots(RUSH)
    assert (await adapter.read_bots()).pending


async def test_bots_of_others(server: OpenRASimulator, adapter: OpenRAAdapter) -> None:
    await adapter.query()
    for slot, kind in (("Multi1", "rush"), ("Multi2", "turtle")):
        await adapter.console(f"slot_bot {slot} 0 {kind}")
    assert await adapter.read_bots() == BotSettings(2, BotMode.FIXED, None)
    adapter.forget_bots()
    assert await adapter.read_bots() == BotSettings(2, BotMode.FIXED, None)


# --- hosts ----------------------------------------------------------------------------------


async def test_somebody_else_is_the_host(server: OpenRASimulator) -> None:
    ann = await Person(server, "Ann").join()
    adapter = connect(server)
    status = await adapter.query()
    assert (status.players, status.details["Host"]) == (1, "Ann")
    for call in (
        adapter.change_map(MapRef(LARGE)),
        adapter.set_bots(RUSH),
        adapter.console("startgame"),
    ):
        with pytest.raises(CommandRejectedError, match="Ann is the host"):
            await call
    await adapter.say("hello")
    ann.command(f"state {READY}")
    await asyncio.sleep(0.05)
    assert not server.playing  # that is the host's business
    await ann.leave()
    visit = await adapter._host.lobby()
    await until(lambda: visit.host)
    await adapter.change_map(MapRef(LARGE))
    await adapter.close()


async def test_a_host_removes_lanpilot(server: OpenRASimulator, adapter: OpenRAAdapter) -> None:
    await adapter.query()
    ann = await Person(server, "Ann").join()
    await adapter.console(f"make_admin {ann.index}")
    ann.command(f"kick {server.members[0].index} False")
    await until(lambda: len(server.members) == 1)
    await asyncio.sleep(0.1)
    assert server.joined.count("LANPilot") == 1
    status = await adapter.query()  # from the beacon
    assert (status.players, status.details["State"]) == (1, "In the lobby")
    with pytest.raises(CommandRejectedError, match="has removed LANPilot"):
        await adapter.change_map(MapRef(LARGE))
    with pytest.raises(CommandRejectedError, match="has removed LANPilot"):
        await adapter.say("hello")


async def test_no_spectators_and_no_host(server: OpenRASimulator) -> None:
    ann = await Person(server, "Ann").join()
    ann.command("allow_spectators False")
    await until(lambda: not server.spectators)
    adapter = connect(server)
    with pytest.raises(CommandRejectedError, match="admits no spectators"):
        await adapter.query()
    await until(lambda: len(server.members) == 1)  # LANPilot does not keep somebody's place
    await adapter.close()


# --- the console ----------------------------------------------------------------------------


async def test_console(server: OpenRASimulator, adapter: OpenRAAdapter) -> None:
    assert "option changed (player: LANPilot" in await adapter.console(" option  gamespeed fast ")
    assert await adapter.console("option") == (
        "cheats = False (locked)\nfog = True\ngamespeed = fast"
    )
    assert await adapter.console("option cheats True") == "option locked (option: cheats)"
    assert await adapter.console("kick 77 False") == "kick none"
    assert await adapter.console("startgame") == "no start without players"
    ann = await Person(server, "Ann").join()
    assert await adapter.console("startgame") == ""
    assert server.playing
    await ann.leave()


@pytest.mark.parametrize(
    "line",
    ["team 99 1", "team", "sync_lobby x", "faction 1", "state Ready", "spectate", "name x", "x"],
)
async def test_commands_that_can_end_the_server(adapter: OpenRAAdapter, line: str) -> None:
    with pytest.raises(CommandRejectedError, match="passes on these commands"):
        await adapter.console(line)


@pytest.mark.parametrize(
    "line", ["kick", "kick 1", "kick Ann True", "map x", "slot_bot Multi1 x rush", "startgame now"]
)
async def test_malformed_commands(
    server: OpenRASimulator, adapter: OpenRAAdapter, line: str
) -> None:
    with pytest.raises(CommandRejectedError, match="Write it like this"):
        await adapter.console(line)
    assert line not in server.commands and not server.crashed


async def test_unprintable_commands(adapter: OpenRAAdapter) -> None:
    for line in ("", "kick\x001", "x" * 600):
        with pytest.raises(CommandRejectedError):
            await adapter.console(line)


def test_the_examples_are_right() -> None:
    for name, known in COMMANDS.items():
        first, _, rest = known.example.partition(" ")
        assert first == name and known.parts.fullmatch(rest)


# --- troubles -------------------------------------------------------------------------------


async def test_passwords(server: OpenRASimulator) -> None:
    server.password = PASSWORD
    good = connect(server, password=PASSWORD)
    await good.query()
    for password, text in (("wrong", "refused its password"), ("", "needs its password")):
        bad = connect(server, password=password)
        for _ in range(2):
            with pytest.raises(AuthenticationError, match=text):
                await bad.query()
        assert bad._host._refused is not None  # not tried again with every look
        await bad.close()
    await good.close()
    assert PASSWORD not in repr(good.connection)


def test_password_without_line_breaks() -> None:
    with pytest.raises(ValidationError, match="line breaks"):
        OpenRAConnection(host="127.0.0.1", password=SecretStr("a\n\tName: x"))


@pytest.mark.parametrize(
    ("reason", "text"),
    [
        ("requires-authentication", "RequireAuthentication"),
        ("no-permission-to-join", "ProfileIDWhitelist"),
        ("you-were-banned", "banned"),
        ("something new", "something new"),
    ],
)
async def test_refusals(server: OpenRASimulator, reason: str, text: str) -> None:
    server.refuses = reason
    adapter = connect(server)
    with pytest.raises(CommandRejectedError, match=text):
        await adapter.query()
    await adapter.close()


async def test_an_unknown_version(server: OpenRASimulator) -> None:
    server.protocol = 99
    adapter = connect(server)
    with pytest.raises(CommandRejectedError, match="not supported"):
        await adapter.query()
    server.protocol, server.handshake = 21, 8
    with pytest.raises(ProtocolError):
        await adapter.query()
    await adapter.close()


async def test_another_game(server: OpenRASimulator) -> None:
    adapter = connect(server, kind=Dune2000Adapter)
    with pytest.raises(CommandRejectedError, match="Red Alert"):
        await adapter.query()
    assert server.joined == []
    await adapter.close()


async def test_nobody_there(server: OpenRASimulator) -> None:
    server.mute = True
    adapter = connect(server)
    adapter._host.seconds = 0.1
    with pytest.raises(ServerUnreachableError, match="does not answer"):
        await adapter.query()
    await server.stop()
    with pytest.raises(ServerUnreachableError, match="Nothing answers"):
        await adapter.query()
    await adapter.close()


async def test_lanpilot_comes_back(server: OpenRASimulator, adapter: OpenRAAdapter) -> None:
    await adapter.query()
    writer = server.members[0].writer
    assert writer is not None
    writer.close()
    await until(lambda: server.joined.count("LANPilot") == 2)


async def test_a_silent_server(server: OpenRASimulator, adapter: OpenRAAdapter) -> None:
    server.ping_seconds = 30
    await adapter.query()
    visit = adapter._host._visit
    assert visit is not None
    visit.heard -= transport.SILENT_SECONDS + 1
    await adapter.query()
    assert not visit.open and adapter._host._visit is not visit


async def test_what_other_clients_send_changes_nothing(
    server: OpenRASimulator, adapter: OpenRAAdapter
) -> None:
    await adapter.query()
    eve = await Person(server, "Eve").join()
    forged = order("SyncLobbyClients", "Client@0:\n\tIndex: 0\n\tName: Forged\n\tSlot: Multi0\n")
    eve.send(forged, number=7)
    eve.command(f"state {INVALID}")
    await asyncio.sleep(0.1)
    assert [item.name for item in await adapter.list_players()] == ["Eve"]


async def test_odd_packets_do_no_harm(server: OpenRASimulator, adapter: OpenRAAdapter) -> None:
    await adapter.query()
    me = server.members[0]
    for data in (b"\xff", b"\xff\x04Chat", b"\x10abc", order("FluentMessage", ""), b"\x00"):
        me.send(data)
    me.send(order("SyncLobbyClients", "Client@0:\n\tIndex: x\n\tName: \x1b[1m\n\tSlot: A B;\n"))
    me.send(server.sync())
    me.send(b"\xff" + bytes(transport.MAX_FRAME_BYTES + 10))
    await adapter.say("still here")
    assert (await adapter.query()).players == 0


# --- the beacon and the LAN scan ------------------------------------------------------------


async def test_discovery(server: OpenRASimulator, monkeypatch: pytest.MonkeyPatch) -> None:
    networks = [IPv4Network("127.0.0.1/32")]
    (found,) = await RedAlertAdapter.discover(networks, 0.1)
    assert (found.adapter_id, found.port, found.name) == ("openra_ra", server.port, "Test lobby")
    assert await Dune2000Adapter.discover(networks, 0.1) == []


async def test_several_servers_share_the_beacon(
    server: OpenRASimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The system picks who gets a question, so LANPilot asks from many ports."""
    asked = 0
    describe = server.describe

    def other() -> bytes:
        nonlocal asked
        asked += 1
        text = describe()
        own, wrong = f":{server.port}\n".encode(), b":1\n"
        return text if asked == 9 else text.replace(own, wrong)

    monkeypatch.setattr(server, "describe", other)
    seen = await transport.look("127.0.0.1", server.port, 0.3)
    assert seen is not None and seen.port == server.port
    monkeypatch.setattr(server, "describe", lambda: describe().replace(b"Address", b"Elsewhere"))
    assert await transport.look("127.0.0.1", server.port, 0.1) is None
    monkeypatch.setattr(server, "describe", lambda: b"?")
    assert await transport.look("127.0.0.1", server.port, 0.05) is None
