"""Quake II, QuakeWorld, Warfork, Xonotic and Quake Live, against the simulators
(docs/games/quake.md)."""

import asyncio
import hashlib
from collections.abc import AsyncIterator
from ipaddress import IPv4Network

import pytest

from lanpilot.core import catalog
from lanpilot.core.adapters import (
    AuthenticationError,
    BotMode,
    BotSettings,
    Capability,
    CommandRejectedError,
    GameAdapter,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.core.transports import quake
from lanpilot.core.transports.quake import (
    QuakeWorldRcon,
    hmac_md4,
    md4,
    parse_quake2_status,
    parse_quakeworld_status,
    quake_text,
    split_words,
)
from lanpilot.core.transports.quakelive import own_output
from lanpilot.core.transports.zmtp import DealerSocket, frame
from lanpilot.games.quake import quakelive, xonotic
from lanpilot.games.quake.quakelive import QuakeLiveAdapter, game_type_code
from lanpilot.games.quake.quakeworld import localinfo_maps, parse_clients
from lanpilot.games.quake.warfork import well_begun
from lanpilot.games.quake.xonotic import XonoticAdapter, plain
from lanpilot.games.quake3.common import GAME_TYPE_KEY
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.quake import (
    SIMULATORS,
    Quake2Simulator,
    QuakeClient,
    QuakeLiveSimulator,
    QuakeWorldSimulator,
    WarforkSimulator,
    XonoticSimulator,
    _QuakeSimulator,
)

GAMES = list(SIMULATORS)
UDP_GAMES = [game for game in GAMES if game != "quakelive"]
ROTATING = ["quake2", "warfork", "xonotic"]


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quake, "RATE_WINDOW_SECONDS", 0.02)
    monkeypatch.setattr(xonotic, "STATUS_WINDOW_SECONDS", 0.05)
    registry = load_registry()
    for game in GAMES:
        adapter = registry.get(game)
        monkeypatch.setattr(adapter, "rcon_quiet_seconds", 0.03)
        monkeypatch.setattr(adapter, "rcon_interval_seconds", 0.0)


def connect(
    game: str,
    server: _QuakeSimulator,
    password: str = "secret",  # noqa: S107
    **values: object,
) -> GameAdapter:
    adapter = load_registry().get(game)
    assert adapter is not None
    if isinstance(server, QuakeLiveSimulator):
        values["rcon_port"] = server.rcon_port
    values |= {"host": "127.0.0.1", "port": server.port, "rcon_password": password}
    return adapter(adapter.connection_schema.model_validate(values))


@pytest.fixture
async def q2() -> AsyncIterator[Quake2Simulator]:
    async with Quake2Simulator() as server:
        yield server


@pytest.fixture
async def qw() -> AsyncIterator[QuakeWorldSimulator]:
    async with QuakeWorldSimulator() as server:
        yield server


@pytest.fixture
async def wf() -> AsyncIterator[WarforkSimulator]:
    async with WarforkSimulator() as server:
        yield server


@pytest.fixture
async def xon() -> AsyncIterator[XonoticSimulator]:
    async with XonoticSimulator() as server:
        yield server


@pytest.fixture
async def ql() -> AsyncIterator[QuakeLiveSimulator]:
    async with QuakeLiveSimulator() as server:
        yield server


# --- what all of them do -----------------------------------------------------------------------


@pytest.mark.parametrize("game", GAMES)
async def test_contract(game: str) -> None:
    async with SIMULATORS[game]() as server:
        adapter = connect(game, server)
        await check_adapter(adapter)
        await adapter.close()


@pytest.mark.parametrize("game", GAMES)
async def test_a_wrong_password_is_told_and_not_repeated(game: str) -> None:
    async with SIMULATORS[game]() as server:
        adapter = connect(game, server, "wrong")
        with pytest.raises(AuthenticationError):
            await adapter.list_maps()
        with pytest.raises(AuthenticationError):
            await adapter.list_players()
        status = await adapter.query()
        await adapter.close()

    assert status.name == "Simulated Server"
    assert status.players == 2
    assert server.commands == []


@pytest.mark.parametrize("game", GAMES)
async def test_a_server_that_is_down(game: str) -> None:
    async with SIMULATORS[game]() as server:
        adapter = connect(game, server)
    with pytest.raises(ServerUnreachableError):
        await adapter.query()


@pytest.mark.parametrize("game", GAMES)
async def test_a_map_the_server_does_not_have(game: str) -> None:
    async with SIMULATORS[game]() as server:
        adapter = connect(game, server)
        before = server.current_map
        with pytest.raises(CommandRejectedError):
            await adapter.change_map(MapRef("nosuchmap"))
        with pytest.raises(CommandRejectedError):
            await adapter.change_map(MapRef("dm4;quit"))
        await adapter.close()

    assert server.current_map == before
    assert not any("quit" in command for command in server.commands)


@pytest.mark.parametrize("game", GAMES)
async def test_a_chat_message_stays_one_command_without_settings(game: str) -> None:
    async with SIMULATORS[game]() as server:
        adapter = connect(game, server)
        await adapter.say('gg; quit "all" $rcon_password // 5% ü')
        await adapter.close()

    # Quake Live, like Quake 3, puts no settings into a command.
    word = "$rcon_password" if game == "quakelive" else "rcon_password"
    assert server.messages == [f"gg, quit 'all' {word} / 5 ue"]


@pytest.mark.parametrize("game", GAMES)
async def test_kick_names_the_player_and_checks_the_name(game: str) -> None:
    async with SIMULATORS[game]() as server:
        adapter = connect(game, server)
        players = {player.name: player for player in await adapter.list_players()}
        with pytest.raises(CommandRejectedError):
            await adapter.kick(Player(players["Ada"].id, "Somebody else"))
        await adapter.kick(players["Bob the Builder"], "bye; quit")
        await adapter.close()

    assert server.kicks == [4]
    assert players["Ada"].score == 12
    assert players["Ada"].ping == 24
    assert not any(";" in command for command in server.commands)


@pytest.mark.parametrize("game", UDP_GAMES)
async def test_ban_by_address(game: str) -> None:
    async with SIMULATORS[game]() as server:
        adapter = connect(game, server)
        player = next(p for p in await adapter.list_players() if p.name == "Ada")
        await adapter.ban(player)

    assert player.can_ban
    assert server.banned == ["10.0.0.5"]
    assert server.kicks == [1]


@pytest.mark.parametrize("game", GAMES)
async def test_lan_scan(game: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async with SIMULATORS[game]() as server:
        adapter = type(connect(game, server))
        if game == "quakelive":
            monkeypatch.setattr(quakelive, "SCAN_PORTS", (server.port,))
        else:
            monkeypatch.setattr(adapter, "scan_ports", (server.port,))
        found = await adapter.discover([IPv4Network("127.0.0.1/32")], 0.2)

    assert [(item.adapter_id, item.port, item.name) for item in found] == [
        (game, server.port, "Simulated Server")
    ]


@pytest.mark.parametrize("game", ROTATING)
async def test_the_rotation_goes_on_in_the_order_given(game: str) -> None:
    async with SIMULATORS[game]() as server:
        adapter = connect(game, server)
        names = [name for name in server.maps if type(adapter).playable(name)][:3]
        server.current_map = "elsewhere"
        await adapter.set_rotation([MapRef(name) for name in names], first=1)
        waiting = await adapter.read_rotation()
        server.current_map = names[2]
        rotation = await adapter.read_rotation()
        variable = "sv_maplist" if game == "quake2" else "g_maplist"
        server.end_match(variable)

    assert waiting.next == MapRef(names[1])
    assert rotation.next == MapRef(names[0])
    assert server.current_map == names[0]


@pytest.mark.parametrize("game", GAMES)
async def test_the_command_list_has_names_but_no_values(game: str) -> None:
    async with SIMULATORS[game]() as server:
        adapter = connect(game, server)
        found = await adapter.list_commands()
        await adapter.close()
    names = {item.name for item in found.commands}

    assert {"say", "map"} <= names or {"changelevel", "maps"} <= names
    assert any("password" in item.name and item.variable for item in found.commands)
    assert "secret" not in str(found)
    assert found.complete is (game != "warfork")  # which cuts the list of its variables


# --- the transports ----------------------------------------------------------------------------


def test_md4_as_in_rfc_1320() -> None:
    assert md4(b"").hex() == "31d6cfe0d16ae931b73c59d7e0c089c0"
    assert md4(b"abc").hex() == "a448017aaf21d8525fc10ae87aa6729d"
    assert md4(b"1234567890" * 8).hex() == "e33b4ddc9c38f2199c3e7b164fcc0536"
    assert len(hmac_md4(b"key" * 40, b"message")) == 16


def test_words_as_the_engine_sees_them() -> None:
    assert split_words('say "hello  you" x//y // the rest') == ["say", "hello  you", "x//y"]
    assert split_words('echo "open') == ["echo", "open"]


def test_the_brown_letters_of_quake() -> None:
    brown = bytes(byte | 128 for byte in b"Ada")

    assert quake_text(brown + b" \x10\x12\x1b\x11") == "Ada [09]"
    # The second copies of the line feed and the tabulator end no line.
    assert quake_text(b"a\x8ab\x89c") == "a_b_c"


def test_quakeworld_status_leaves_out_spectators() -> None:
    answer = (
        b"\xff\xff\xff\xffn\\*version\\MVDSV 1.10\\map\\dm4\n"
        b'1 7 3 25 "\xc1da" "base" 4 13\n'
        b'2 -9999 3 25 "\\s\\Watcher" "" 0 0\n'
        b'3 S 0 999 "viewer" "" 1 0 ""\n'
        b"nonsense\n\x00"
    )

    status = parse_quakeworld_status(answer)

    assert [(p.name, p.score, p.ping) for p in status.players] == [("Ada", 7, 25)]
    assert status.info["map"] == "dm4"


@pytest.mark.parametrize("answer", [b"", b"\xff\xff\xff\xffprint\nnope", b"\xff\xff\xff\xffnope"])
def test_status_answers_that_are_none(answer: bytes) -> None:
    with pytest.raises(ProtocolError):
        parse_quake2_status(answer)
    with pytest.raises(ProtocolError):
        parse_quakeworld_status(answer)


def test_the_quakeworld_password_never_travels() -> None:
    rcon = QuakeWorldRcon("127.0.0.1", 1, "secret")
    packet = rcon._packet('say "a  b" c').decode()
    word = packet.split()[1]
    digest, stamp = word[:40], word[40:]

    assert "secret" not in packet
    assert packet.endswith(' say "a  b" c\n')
    said = f"rcon secret{stamp} say a  b c "  # the words, without the quotation marks
    assert digest == hashlib.sha1(said.encode()).hexdigest().upper()  # noqa: S324


# --- Quake II ----------------------------------------------------------------------------------


async def test_quake2_maps_from_the_catalogue_the_folder_and_the_rotation(
    q2: Quake2Simulator,
) -> None:
    q2.unpacked = ("mylan", "q2dm1")
    q2.cvars["sv_maplist"] = "q2dm3 base64\n"
    adapter = connect("quake2", q2)
    adapter.remember_maps([MapRef("kept"), MapRef("bad;name")])

    maps = [item.key for item in await adapter.list_maps()]

    assert maps == [*(f"q2dm{number}" for number in range(1, 9)), "mylan", "base64", "kept"]
    assert catalog.load().name("quake2", "q2dm1") == "The Edge"


async def test_quake2_never_sends_gamemap(q2: Quake2Simulator) -> None:
    adapter = connect("quake2", q2)
    await adapter.change_map(MapRef("q2dm4"))
    await adapter.restart(RestartMode.HARD)
    await adapter.set_rotation([MapRef("q2dm1"), MapRef("q2dm2")])

    assert q2.loads == ["q2dm4", "q2dm4"]
    assert not any("gamemap" in command for command in q2.commands)
    assert q2.cvars["sv_maplist"] == "q2dm1,q2dm2"  # a space would end the value


async def test_quake2_gets_its_empty_list_back(q2: Quake2Simulator) -> None:
    adapter = connect("quake2", q2)
    before = await adapter.read_rotation()
    await adapter.set_rotation([MapRef("q2dm1")])
    await adapter.set_rotation(before.maps, 0, before.source)

    assert (await adapter.read_rotation()).maps == before.maps == ()


# --- QuakeWorld --------------------------------------------------------------------------------


async def test_quakeworld_waits_when_commands_come_too_fast(qw: QuakeWorldSimulator) -> None:
    qw.commands_per_second = 2
    qw._window = (0.0, 0)
    adapter = connect("quakeworld", qw)
    await adapter.console("status")
    await adapter.console("status")
    # The third one is refused as if the password was wrong, and so is the second try.
    with pytest.raises(AuthenticationError):
        await adapter.console("status")
    qw.commands_per_second = 0
    again = connect("quakeworld", qw)

    assert "frags" in await again.console("status")


async def test_quakeworld_tries_again_after_a_refusal(
    qw: QuakeWorldSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusals = iter([True, False])
    monkeypatch.setattr(qw, "_too_fast", lambda: next(refusals))

    assert "frags" in await connect("quakeworld", qw).console("status")


async def test_quakeworld_clocks_that_differ(qw: QuakeWorldSimulator) -> None:
    qw.clock_offset = 300
    with pytest.raises(AuthenticationError, match="clock"):
        await connect("quakeworld", qw).list_players()


async def test_quakeworld_without_encryption(qw: QuakeWorldSimulator) -> None:
    qw.encrypted = False
    adapter = connect("quakeworld", qw, rcon_mode="plain")

    assert len(await adapter.list_players()) == 2


async def test_quakeworld_lets_the_server_note_its_maps(qw: QuakeWorldSimulator) -> None:
    qw.maps_noted = False
    maps = await connect("quakeworld", qw).list_maps()

    assert {item.key for item in maps} == set(qw.maps)
    assert "check_maps" in qw.commands


def test_localinfo_has_other_entries() -> None:
    answer = "Local info settings:\n1001 dm3\n1000 dm2\n999 dm1\n1002 a;b\nk_x 5\n[3/9]\n"

    assert localinfo_maps(answer) == ["dm3", "dm2"]


async def test_quakeworld_modes(qw: QuakeWorldSimulator) -> None:
    adapter = connect("quakeworld", qw)
    qw.current_map = "dm4"
    await adapter.change_map(MapRef("dm6", None, "Free For All"))
    assert (await adapter.query()).game_type == "Free For All"
    # KTX looks at the mode only when another map begins.
    await adapter.change_map(MapRef("dm6", None, "1on1"))
    assert (await adapter.query()).game_type == "1on1"
    await adapter.change_map(MapRef("dm3", None, "1on1"))

    assert qw.loads == ["dm6", "dm4", "dm6", "dm3"]
    assert sum("_k_last_xonx" in command for command in qw.commands) == 2


async def test_quakeworld_mode_that_is_not_allowed(qw: QuakeWorldSimulator) -> None:
    qw.forbidden_modes = {15}
    with pytest.raises(CommandRejectedError, match="Wipeout"):
        await connect("quakeworld", qw).change_map(MapRef("dm6", None, "Wipeout"))


async def test_quakeworld_mode_with_a_variant(qw: QuakeWorldSimulator) -> None:
    qw.variant = "-midair"

    assert (await connect("quakeworld", qw).query()).game_type == "2on2"


async def test_quakeworld_without_ktx(qw: QuakeWorldSimulator) -> None:
    qw.ktx = False
    adapter = connect("quakeworld", qw)
    await adapter.change_map(MapRef("dm6", None, "1on1"))
    await adapter.set_limits({"timelimit": 90})
    limits = await adapter.read_limits()

    assert qw.current_map == "dm6"
    assert limits.game_type == ""
    assert limits.values == {"timelimit": 90, "fraglimit": 0}


def test_quakeworld_clients() -> None:
    head = "name               ping frags   id\n  address\n  real ip\n"
    line = "------------------ ---- ----- ------\n"
    rows = (
        "Ann B                25     7   1012 \n10.0.0.5                            \n\n"
        "                    999     0      2 \n10.0.0.6                            \nZOMBIE\n"
        "viewer              999     0      3  (s)\n10.0.0.7                   \nCONNECTING\n"
    )

    found = parse_clients(f"packets/frame : 0\n{head}{line}{rows}\n")

    assert [(c.slot, c.name, c.ping, c.address) for c in found] == [
        ("1012", "Ann B", 25, "10.0.0.5"),
        ("3", "viewer", None, "10.0.0.7"),
    ]


async def test_quakeworld_numbers_players_without_end(qw: QuakeWorldSimulator) -> None:
    qw.clients = [QuakeClient(12345, "Late Guest")]
    adapter = connect("quakeworld", qw)
    await adapter.kick((await adapter.list_players())[0], "too late")

    assert qw.kicks == [12345]
    assert "kick 12345 too late" in qw.commands


# --- Warfork -----------------------------------------------------------------------------------


async def test_warfork_offers_what_the_server_allows(wf: WarforkSimulator) -> None:
    adapter = connect("warfork", wf)
    maps = {(item.key, item.game_type) for item in await adapter.list_maps()}
    titles = {item.key: item.name for item in await adapter.list_maps()}

    assert ("wfctf1", "Capture the Flag") in maps
    assert ("wfctf1", "Deathmatch") not in maps
    assert ("pressure", "Bomb & Defuse") in maps  # nobody knows what it is made for
    assert "Race" not in {game_type for _, game_type in maps}
    assert titles["wfctf1"] == "ctf russus"
    assert titles["pressure"] is None
    assert not type(adapter).playable("wftutorial1")


async def test_warfork_counts_bots_and_people(wf: WarforkSimulator) -> None:
    adapter = connect("warfork", wf)
    await adapter.set_bots(BotSettings(2, BotMode.FIXED, "1"))
    players = await adapter.list_players()

    assert (await adapter.query()).players == 4
    assert [(p.name, p.score) for p in players if p.bot] == [("Bot0", 5), ("Bot1", None)]


async def test_warfork_difficulty_waits_for_the_map(wf: WarforkSimulator) -> None:
    adapter = connect("warfork", wf)
    await adapter.set_bots(BotSettings(0, BotMode.FIXED, "2"))
    assert (await adapter.read_bots()).pending
    await adapter.change_map(MapRef("wfdm2", None, "Deathmatch", {GAME_TYPE_KEY: "dm"}))
    after = await adapter.read_bots()

    assert after == BotSettings(0, BotMode.FIXED, "2")
    assert not after.pending


async def test_warfork_restarts_only_a_match_that_runs(wf: WarforkSimulator) -> None:
    adapter = connect("warfork", wf)
    await adapter.restart(RestartMode.SOFT)
    assert (wf.restarts, wf.loads) == (0, ["wfdm1"])
    wf.clock = "00:15 / 15:00"
    await adapter.restart(RestartMode.SOFT)

    assert (wf.restarts, wf.loads) == (1, ["wfdm1"])
    assert wf.clock == "Warmup"


async def test_warfork_that_does_not_play_its_list(wf: WarforkSimulator) -> None:
    adapter = connect("warfork", wf)
    await adapter.change_map(MapRef("wfca1", None, "Clan Arena", {GAME_TYPE_KEY: "ca"}))
    before = await adapter.read_rotation()
    await adapter.set_rotation([MapRef("wfca1"), MapRef("wfdm2")])
    ours = await adapter.read_rotation()
    await adapter.set_rotation(before.maps, 0, before.source)

    assert before.maps == ()
    assert [item.key for item in ours.maps] == ["wfca1", "wfdm2"]
    assert (wf.cvars["g_maprotation"], wf.cvars["g_maplist"]) == ("0", "return pressure")


async def test_warfork_finds_its_place_by_the_beginning_of_the_name(wf: WarforkSimulator) -> None:
    wf.maps += ["wfdm10", "wfdm20"]
    order = ["wfdm1", "wfdm10", "wfdm2", "wfca1"]
    adapter = connect("warfork", wf)
    await adapter.set_rotation([MapRef(name) for name in order])
    played = []
    for _ in order:
        wf.end_match("g_maplist")
        played.append(wf.current_map)
        coming = (await adapter.read_rotation()).next

    assert wf.cvars["g_maplist"] == "wfdm10 wfdm2 wfca1 wfdm1"
    assert played == ["wfdm10", "wfdm2", "wfca1", "wfdm1"]
    assert coming == MapRef("wfdm10")
    # No place to begin at: both pairs cannot be right at once. The game skips some maps then.
    both = [MapRef(name) for name in ("wfdm1", "wfdm20", "wfdm2", "wfdm10")]
    assert sorted(well_begun(both), key=both.index) == both


async def test_warfork_console_answer_without_the_address(wf: WarforkSimulator) -> None:
    assert await connect("warfork", wf).console("say hi") == "^2console: hi\n"


# --- Xonotic -----------------------------------------------------------------------------------


def test_xonotic_colours() -> None:
    assert plain("^1Red ^xF80Orange ^^1") == "Red Orange ^1"


async def test_xonotic_names_its_maps_and_their_game_types(xon: XonoticSimulator) -> None:
    maps = await connect("xonotic", xon).list_maps()
    types = {key: {m.game_type for m in maps if m.key == key} for key in ("go", "mymap")}

    assert types["go"] == {"Capture the Flag"}
    assert types["mymap"] == set(XonoticAdapter.game_types.values())
    assert {m.name for m in maps if m.key == "stormkeep"} == {"Stormkeep"}
    assert not XonoticAdapter.playable("_hudsetup")


async def test_xonotic_never_sends_map(xon: XonoticSimulator) -> None:
    adapter = connect("xonotic", xon)
    await adapter.change_map(MapRef("go", None, "Capture the Flag", {GAME_TYPE_KEY: "ctf"}))
    await adapter.restart(RestartMode.HARD)
    await adapter.restart(RestartMode.SOFT)

    assert xon.loads == ["go", "go"]
    assert xon.restarts == 1
    assert not any(command.startswith("map ") for command in xon.commands)


async def test_xonotic_answers_one_status_per_second(xon: XonoticSimulator) -> None:
    xon.status_seconds = 0.04
    adapter = connect("xonotic", xon)

    assert [(await adapter.query()).players for _ in range(4)] == [2, 2, 2, 2]


async def test_xonotic_limits_follow_the_game_type(xon: XonoticSimulator) -> None:
    adapter = connect("xonotic", xon)
    await adapter.set_limits({"pointlimit": 7})
    adapter.keep_limits({"Deathmatch": {"pointlimit": 7}, "Something else": {"timelimit": 1}})
    await adapter.change_map(MapRef("go", None, "Capture the Flag", {GAME_TYPE_KEY: "ctf"}))
    assert (await adapter.read_limits()).values["pointlimit"] == 30
    await adapter.change_map(MapRef("boil", None, "Deathmatch", {GAME_TYPE_KEY: "dm"}))
    limits = await adapter.read_limits()

    assert limits.values == {"timelimit": 15, "pointlimit": 7}


async def test_xonotic_leaves_overrides_of_the_server_alone(xon: XonoticSimulator) -> None:
    xon.cvars["timelimit_override"] = "20"
    adapter = connect("xonotic", xon)
    await adapter.change_map(MapRef("boil", None, "Deathmatch", {GAME_TYPE_KEY: "dm"}))

    assert (await adapter.read_limits()).values["timelimit"] == 20


async def test_xonotic_vote_and_mixing_come_back(xon: XonoticSimulator) -> None:
    adapter = connect("xonotic", xon)
    before = await adapter.read_rotation()
    await adapter.set_rotation([MapRef("boil"), MapRef("stormkeep")])
    assert xon.cvars["g_maplist_votable"] == xon.cvars["g_maplist_shuffle"] == "0"
    await adapter.set_rotation(before.maps, 0, before.source)

    assert before.maps == ()
    assert xon.cvars["g_maplist"] == "boil stormkeep mymap"
    assert (xon.cvars["g_maplist_votable"], xon.cvars["g_maplist_shuffle"]) == ("6", "1")


async def test_xonotic_spectators_and_bots(xon: XonoticSimulator) -> None:
    xon.clients = [
        QuakeClient(1, "^1Ada", score=3),
        QuakeClient(2, "Watcher", score=-666, spectator=True),
        QuakeClient(3, "[BOT]Eureka", bot=True),
    ]
    adapter = connect("xonotic", xon)
    players = await adapter.list_players()

    assert [(p.name, p.score, p.bot, p.can_ban) for p in players] == [
        ("Ada", 3, False, True),
        ("Watcher", None, False, True),
        ("[BOT]Eureka", 0, True, False),
    ]
    assert (await adapter.query()).players == 2


async def test_xonotic_says_that_the_password_is_wrong(xon: XonoticSimulator) -> None:
    xon.tells_refusal = True
    with pytest.raises(AuthenticationError):
        await connect("xonotic", xon, "wrong").list_players()


async def test_xonotic_lost_answer_is_no_wrong_password(
    xon: XonoticSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    xon.lost_commands = {"status 1"}
    adapter = connect("xonotic", xon)
    assert isinstance(adapter, XonoticAdapter)
    monkeypatch.setattr(adapter._rcon(), "_first_answer_seconds", 0.1)
    with pytest.raises(ServerUnreachableError):
        await adapter.list_players()

    assert await adapter.console("echo hi") == "hi\n"


async def test_xonotic_leaves_out_the_players_own_settings(xon: XonoticSimulator) -> None:
    names = {item.name for item in (await connect("xonotic", xon).list_commands()).commands}

    assert "hud_width" not in names
    assert "timelimit" in names


# --- Quake Live --------------------------------------------------------------------------------


async def test_quakelive_status_without_steam(
    ql: QuakeLiveSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    ql.answers_query = False
    adapter = connect("quakelive", ql)
    assert isinstance(adapter, QuakeLiveAdapter)
    monkeypatch.setattr(quakelive, "QUERY_TIMEOUT_SECONDS", 0.1)
    status = await adapter.query()
    await adapter.close()

    assert (status.name, status.map, status.game_type) == (
        "Simulated Server",
        MapRef("campgrounds"),
        "Free For All",
    )
    assert (status.players, status.max_players) == (2, 16)


async def test_quakelive_with_an_open_console(ql: QuakeLiveSimulator) -> None:
    ql.mechanism = b"NULL"
    adapter = connect("quakelive", ql)
    with pytest.raises(AuthenticationError, match="open to everybody"):
        await adapter.list_maps()

    assert ql.connections == 0


async def test_quakelive_keeps_one_connection(ql: QuakeLiveSimulator) -> None:
    adapter = connect("quakelive", ql)
    for _ in range(3):
        await adapter.list_players()
    assert ql.connections == 1
    ql.disconnect()  # the server has been started again
    await asyncio.sleep(0.05)
    assert len(await adapter.list_players()) == 2
    await adapter.close()

    assert ql.connections == 2


async def test_quakelive_shares_the_connection(ql: QuakeLiveSimulator) -> None:
    # A second client at the same time makes the real server hang later.
    first, second = connect("quakelive", ql), connect("quakelive", ql)
    answers = await asyncio.gather(first.list_players(), second.list_maps(), first.list_players())
    await second.close()
    await first.list_players()
    assert all(answers)
    assert ql.connections == 1
    await first.close()
    third = connect("quakelive", ql)
    await third.list_players()
    await third.close()

    assert ql.connections == 2


async def test_quakelive_after_a_cancelled_command(ql: QuakeLiveSimulator) -> None:
    adapter = connect("quakelive", ql)
    await adapter.list_players()
    ql.mute = True
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await adapter.list_players()
    ql.mute = False

    assert len(await adapter.list_players()) == 2
    await adapter.close()


async def test_quakelive_that_overlooks_a_client(
    ql: QuakeLiveSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    ql.overlooks = 1
    adapter = connect("quakelive", ql)
    assert isinstance(adapter, QuakeLiveAdapter)
    monkeypatch.setattr(adapter._rcon(), "_first_answer_seconds", 0.2)
    with pytest.raises(ServerUnreachableError, match="Restart"):
        await adapter.list_players()

    assert len(await adapter.list_players()) == 2
    await adapter.close()


def test_quakelive_output_of_others_is_left_out() -> None:
    text = (
        "Ada^7: hi\nzmq RCON command from other: status\nmap: x\n"
        "zmq RCON command from me: status\nmap: campgrounds\nzmq RCON command from other: say\n"
        "num score\nzmq RCON command from me: echo end-1\nend-1 \nlater\n"
    )

    assert own_output(text, "me", "end-1") == "map: campgrounds\nnum score"


async def test_quakelive_game_types_and_maps(ql: QuakeLiveSimulator) -> None:
    adapter = connect("quakelive", ql)
    maps = {(item.key, item.game_type) for item in await adapter.list_maps()}
    await adapter.change_map(MapRef("stronghold", None, None, {GAME_TYPE_KEY: "ad"}))
    status = await adapter.query()
    limits = await adapter.read_limits()
    with pytest.raises(CommandRejectedError, match="not made for"):
        await adapter.change_map(MapRef("overgrowth", None, None, {GAME_TYPE_KEY: "oneflag"}))
    with pytest.raises(CommandRejectedError, match="game type"):
        await adapter.change_map(MapRef("stronghold", None, None, {GAME_TYPE_KEY: "race"}))
    await adapter.restart(RestartMode.HARD)
    await adapter.close()

    assert ("stronghold", "Capture the Flag") in maps
    assert ("campgrounds", "Capture the Flag") not in maps
    assert ("overgrowth", "One Flag CTF") not in maps
    assert ("mymap", "Race") in maps
    assert status.game_type == limits.game_type == "Attack & Defend"
    assert [field.key for field in limits.fields] == ["timelimit", "scorelimit"]
    assert ql.commands[-1] == "map stronghold ad"


@pytest.mark.parametrize(
    ("keywords", "code"),
    [
        ("ffa", "ffa"),
        ("clanarena,vampiric", "vca"),
        ("redrover,infected", "infected"),
        ("ctf,instagib", "ictf"),
        ("harvester", "har"),
        ("mine,instagib", "mine"),
        ("", ""),
    ],
)
def test_quakelive_tags(keywords: str, code: str) -> None:
    assert game_type_code(keywords) == code


async def test_quakelive_bots_wait_for_the_next_map(ql: QuakeLiveSimulator) -> None:
    adapter = connect("quakelive", ql)
    wanted = BotSettings(4, BotMode.FILL, "3")
    await adapter.set_bots(wanted)
    assert (await adapter.read_bots()).pending
    await adapter.change_map(MapRef("campgrounds", None, None, {GAME_TYPE_KEY: "ffa"}))
    after = await adapter.read_bots()
    await adapter.close()

    assert after == wanted
    assert not after.pending
    assert Capability.ROTATION not in adapter.capabilities


async def test_zeromq_frames() -> None:
    assert frame(b"abc") == b"\x00\x03abc"
    assert frame(b"x" * 300)[:9] == b"\x02\x00\x00\x00\x00\x00\x00\x01\x2c"

    reader = asyncio.StreamReader()
    reader.feed_data(
        b"\x04\x05\x04PING" + b"\x01\x02ab" + frame(b"c" * 300) + b"\x02" + b"\xff" * 8
    )
    socket = DealerSocket(reader, None)  # type: ignore[arg-type]
    assert await socket.receive() == b"ab" + b"c" * 300
    with pytest.raises(ProtocolError):  # a length no message has
        await socket.receive()


async def test_a_port_that_does_not_speak_zeromq() -> None:
    async def web(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\n" + b"x" * 64)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(web, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    with pytest.raises(ProtocolError):
        await DealerSocket.connect("127.0.0.1", port, "rcon", "secret")
    server.close()
