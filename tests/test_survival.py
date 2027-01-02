"""The games with one world per server (docs/games/survival.md)."""

from __future__ import annotations

import asyncio
import struct
from ipaddress import IPv4Network

import pytest
from pydantic import SecretStr

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    DiscoveredServer,
    GameAdapter,
    Player,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.core.commands import clean_commands
from lanpilot.core.transports import a2s, avorion, webrcon
from lanpilot.core.transports.source_rcon import AUTH, EXECCOMMAND, SourceRcon, encode
from lanpilot.core.transports.webrcon import NoAnswerError, WebRcon
from lanpilot.games.common import clean_reason, in_ascii
from lanpilot.games.survival import ark, common, conan, rust, soulmask, zomboid
from lanpilot.games.survival.ark import ArkAdapter, ArkConnection
from lanpilot.games.survival.avorion import AvorionAdapter, AvorionConnection
from lanpilot.games.survival.common import number
from lanpilot.games.survival.conan import ConanAdapter, ConanConnection
from lanpilot.games.survival.humanitz import HumanitzAdapter, HumanitzConnection, parse_info
from lanpilot.games.survival.palworld import PalworldAdapter, PalworldConnection
from lanpilot.games.survival.rust import RustAdapter, RustConnection, parse_commands
from lanpilot.games.survival.soulmask import SoulmaskAdapter, SoulmaskConnection
from lanpilot.games.survival.zomboid import ZomboidAdapter, ZomboidConnection
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.survival import (
    ArkSimulator,
    AvorionSimulator,
    ConanSimulator,
    HumanitzSimulator,
    PalworldSimulator,
    RconSimulator,
    RustSimulator,
    SoulmaskSimulator,
    ZomboidSimulator,
)

HERE = [IPv4Network("127.0.0.1/32")]
PASSWORD = "secret-word"
ANNA, BERND = "76561197960265729", "76561197960265730"
Simulator = (
    ArkSimulator
    | AvorionSimulator
    | ConanSimulator
    | HumanitzSimulator
    | ZomboidSimulator
    | PalworldSimulator
    | RustSimulator
    | SoulmaskSimulator
)


def adapter(server: Simulator, password: str = PASSWORD, *, restarts: bool = False) -> GameAdapter:
    host, secret = "127.0.0.1", SecretStr(password)
    if isinstance(server, PalworldSimulator):
        return PalworldAdapter(
            PalworldConnection(
                host=host, port=server.rcon_port, admin_password=secret, restarts_itself=restarts
            )
        )
    if isinstance(server, HumanitzSimulator):
        return HumanitzAdapter(
            HumanitzConnection(
                host=host, port=server.rcon_port, rcon_password=secret, restarts_itself=restarts
            )
        )
    adapter_class: type[GameAdapter]
    connection: type[
        ArkConnection
        | AvorionConnection
        | ConanConnection
        | SoulmaskConnection
        | ZomboidConnection
        | RustConnection
    ]
    if isinstance(server, ArkSimulator):
        adapter_class, connection = ArkAdapter, ArkConnection
    elif isinstance(server, AvorionSimulator):
        adapter_class, connection = AvorionAdapter, AvorionConnection
    elif isinstance(server, ConanSimulator):
        adapter_class, connection = ConanAdapter, ConanConnection
    elif isinstance(server, SoulmaskSimulator):
        adapter_class, connection = SoulmaskAdapter, SoulmaskConnection
    elif isinstance(server, ZomboidSimulator):
        adapter_class, connection = ZomboidAdapter, ZomboidConnection
    else:
        adapter_class, connection = RustAdapter, RustConnection
    return adapter_class(
        connection(
            host=host,
            port=server.port,
            rcon_port=server.rcon_port,
            rcon_password=secret,
            restarts_itself=restarts,
        )
    )


def make(game: str) -> Simulator:
    if game == "ark":
        return ArkSimulator(password=PASSWORD, players={"Anna": ANNA, "Bernd B": BERND})
    if game == "avorion":
        return AvorionSimulator(password=PASSWORD, players={"Anna": ANNA, "Bernd B": BERND})
    if game == "conan":
        people = {"Anna": ("anna#1", "A1B2"), "Bernd B": ("bb#22", "C3D4")}
        return ConanSimulator(password=PASSWORD, players=people)
    if game == "humanitz":
        return HumanitzSimulator(password=PASSWORD, players={"Anna": ANNA, "Bernd B": BERND})
    if game == "soulmask":
        return SoulmaskSimulator(password=PASSWORD, players={"Anna": ANNA, "Bernd B": BERND})
    if game == "zomboid":
        return ZomboidSimulator(password=PASSWORD, players=("Anna", "Bernd B"))
    if game == "palworld":
        users = {"Anna": f"steam_{ANNA}", "Bernd B": f"steam_{BERND}"}
        return PalworldSimulator(password=PASSWORD, players=users)
    return RustSimulator(password=PASSWORD, players={"Anna": ANNA, "Bernd B": BERND})


GAMES = ("ark", "avorion", "conan", "humanitz", "palworld", "rust", "soulmask", "zomboid")
KICKING = ("ark", "avorion", "conan", "humanitz", "palworld", "rust", "zomboid")
CONSOLES = ("ark", "avorion", "conan", "rust", "soulmask", "zomboid")


# --- all of them ------------------------------------------------------------------------------


@pytest.mark.parametrize("game", GAMES)
async def test_the_contract(game: str) -> None:
    async with make(game) as server:
        await check_adapter(adapter(server, restarts=True))
        assert server.stops == 1
        assert server.messages[0] == "hello"
        assert len(server.messages) == 3


def test_they_are_registered() -> None:
    registry = load_registry()
    for item in (
        ArkAdapter,
        AvorionAdapter,
        ConanAdapter,
        HumanitzAdapter,
        PalworldAdapter,
        RustAdapter,
        SoulmaskAdapter,
        ZomboidAdapter,
    ):
        assert registry.get(item.id) is item


@pytest.mark.parametrize("game", KICKING)
async def test_players_kick_and_ban(game: str) -> None:
    async with make(game) as server:
        client = adapter(server)
        anna, bernd = await client.list_players()
        assert (anna.name, bernd.name) == ("Anna", "Bernd B")
        assert anna.can_kick and anna.can_ban
        await client.kick(anna, 'too "loud"\nquit')
        assert list(server.players) == ["Bernd B"]
        await client.ban(bernd)
        assert server.players == {}
        with pytest.raises(CommandRejectedError, match="Anna"):
            await client.kick(anna)
        await client.close()
        assert server.stops == 0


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
async def test_restart_needs_to_be_switched_on(game: str) -> None:
    async with make(game) as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.restart(RestartMode.HARD)
        await client.close()
        assert server.commands == []


@pytest.mark.parametrize("game", GAMES)
async def test_a_server_that_is_off(game: str) -> None:
    server = make(game)
    await server.start()
    await server.stop()
    client = adapter(server)
    with pytest.raises(ServerUnreachableError):
        await client.query()
    await client.close()


@pytest.mark.parametrize("game", CONSOLES)
async def test_status_works_without_the_password(game: str) -> None:
    async with make(game) as server:
        client = adapter(server, "wrong")
        for _ in range(3):
            assert (await client.query()).players == 2
        with pytest.raises(AuthenticationError):  # which is how operators learn about it
            await client.list_maps()
        await client.close()
        assert server.bad_passwords == 1


@pytest.mark.parametrize("game", CONSOLES)
async def test_the_console_replaces_a_query_without_an_answer(
    game: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for module in CONSOLES:
        name = f"lanpilot.games.survival.{module}.QUERY_TIMEOUT_SECONDS"
        monkeypatch.setattr(name, 0.05)
    async with make(game) as server:
        server.query = False
        client = adapter(server)
        status = await client.query()
        assert status.players == 2
        assert status.max_players == (0 if game in ("ark", "avorion", "conan", "soulmask") else 10)
        assert isinstance(client, common.ConsoleAdapter)
        # The query is left alone for a while, but not when the server is gone altogether.
        monkeypatch.setattr(client, "_status_by_query", None)
        assert (await client.query()).players == 2
        await server.stop()
        with pytest.raises(ServerUnreachableError):
            await client.query()
        assert client._query_from == 0.0
        await client.close()


@pytest.mark.parametrize(
    ("game", "line"),
    [
        ("ark", "DoExit"),
        ("ark", " doexit now"),
        ("ark", "quit_x"),
        ("avorion", "/stop"),
        ("avorion", " STOP 5"),
        ("avorion", '"/stop"'),
        ("conan", "shutdown"),
        ("conan", " RESTART"),
        ("humanitz", "shutdown"),
        ("humanitz", " RestartNow"),
        ("humanitz", "restart 5"),
        ("humanitz", "QUICKRESTART"),
        ("rust", "quit"),
        ("rust", "Global.Quit"),
        ("rust", "restart 5"),
        ("zomboid", "quit"),
        ("zomboid", " QUIT now"),
        ("zomboid", "quit;x"),
        ("soulmask", "SaveAndExit 1"),
        ("soulmask", "  CLOSE"),
        ("soulmask", "Exit"),
        ("soulmask", " sHuTdOwN now"),
    ],
)
async def test_the_console_does_not_end_the_server(game: str, line: str) -> None:
    async with make(game) as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.console(line)
        await client.close()
        assert server.commands == []


@pytest.mark.parametrize("game", CONSOLES)
async def test_a_kept_connection_that_was_closed_is_opened_again(game: str) -> None:
    async with make(game) as server:
        client = adapter(server, restarts=True)
        await client.list_players()
        other = adapter(server, restarts=True)
        await other.restart(RestartMode.HARD)  # its connection ends, this one is kept
        if isinstance(server, RconSimulator):
            server.hang_up()
        assert len(await client.list_players()) == 2
        await client.close()


def test_reasons_and_numbers() -> None:
    assert clean_reason('  a\tb\n"c" ', '"') == "a b c"
    assert len(clean_reason("x" * 500)) == 100
    assert number(12.5) == 12.5
    bad = (True, -1, "5", None, float("nan"), float("inf"), 1e30)
    assert [number(value) for value in bad] == [0.0] * len(bad)


# --- ARK ------------------------------------------------------------------------------------


async def test_ark_status_and_ids() -> None:
    async with ArkSimulator(password=PASSWORD, players={"Anna, 1. B, 76": ANNA}) as server:
        client = adapter(server)
        status = await client.query()
        assert (status.name, status.map and status.map.name) == ("My ARK", "TheIsland")
        assert status.details == {"Version": "361.7"}
        (player,) = await client.list_players()
        assert (player.id, player.name) == (ANNA, "Anna, 1. B, 76")
        server.players.clear()
        assert await client.list_players() == []
        await client.close()


async def test_ark_does_not_believe_the_answer_to_a_kick() -> None:
    async with make("ark") as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.ban(Player(id="1", name="Nobody"))
        with pytest.raises(CommandRejectedError):
            await client.kick(Player(id="1 2", name="Nobody"))
        assert server.banned == {}
        await client.close()


async def test_ark_messages_and_answers() -> None:
    async with make("ark") as server:
        client = adapter(server)
        await client.say("Grüße für 5 € … Zoë 🦖")
        assert server.messages == ["Gruesse fuer 5 EUR ... Zoe"]
        with pytest.raises(CommandRejectedError):
            await client.say("🦖")
        assert await client.console("Slomo 1") == ""
        await client.close()
    assert in_ascii("ÄÖÜß") == "AeOeUess"


async def test_ark_saves_the_world_before_it_ends() -> None:
    async with ArkSimulator(password=PASSWORD) as server:
        client = adapter(server, restarts=True)
        await client.restart(RestartMode.HARD)
        assert (server.saves, server.stops) == (1, 1)
        await client.close()


@pytest.mark.parametrize("answer", ["", "0. Anna", "junk"])
def test_ark_lists_that_cannot_be_read(answer: str) -> None:
    with pytest.raises(ProtocolError):
        ark.parse_players(answer)


# --- Conan Exiles ---------------------------------------------------------------------------


async def test_conan_lists_names_with_bars() -> None:
    people = {"A | B": ("a#1", "A1"), "A character with a long name": ("somebody#22", "B2")}
    async with ConanSimulator(password=PASSWORD, players=people) as server:
        client = adapter(server)
        first, second = await client.list_players()
        assert (first.id, first.name) == ("A1", "A")
        assert (second.id, second.name) == ("B2", "A character with a long name")
        with pytest.raises(CommandRejectedError):
            await client.kick(Player(id="A1 x", name="A"))
        await client.close()


async def test_conan_refuses_commands_for_a_while() -> None:
    people = {"Anna": ("anna#1", "A1B2"), "Bernd B": ("bb#22", "C3D4")}
    async with ConanSimulator(password=PASSWORD, players=people) as server:
        client = adapter(server)
        await client.list_players()
        server.tired = True
        with pytest.raises(CommandRejectedError, match="no more commands"):
            await client.list_players()
        assert (await client.query()).players == 2
        await client.close()
        with pytest.raises(ProtocolError):  # not taken for a wrong password
            await client.list_players()
        server.tired = False
        assert len(await client.list_players()) == 2
        await client.close()


@pytest.mark.parametrize("answer", ["", "junk", "Idx | Char name\n"])
def test_conan_lists_that_cannot_be_read(answer: str) -> None:
    with pytest.raises(ProtocolError):
        conan.parse_players(answer)


async def test_conan_offers_no_commands_that_end_the_server() -> None:
    async with make("conan") as server:
        client = adapter(server)
        found = clean_commands(await client.list_commands()).commands
        assert [item.name for item in found] == ["BanPlayer", "listplayers"]
        await client.close()


# --- RCON with a mirrored end marker --------------------------------------------------------


def mirrored(server: AvorionSimulator | ZomboidSimulator) -> SourceRcon:
    return SourceRcon(
        "127.0.0.1", server.rcon_port, PASSWORD, timeout_seconds=0.5, mirrored_marker=True
    )


@pytest.mark.parametrize("game", ["avorion", "zomboid"])
async def test_answers_of_any_length(game: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async with make(game) as server:
        assert isinstance(server, AvorionSimulator | ZomboidSimulator)
        texts = {"empty": "", "long": "ä" * 9000, "exact": "x" * 4086, "short": "ok"}
        monkeypatch.setattr(server, "run", texts.__getitem__)
        client = mirrored(server)
        for command in ("empty", "long", "exact", "short", "empty", "short"):
            assert await client.execute(command) == texts[command]
        await client.close()
        assert server.connections == 1


@pytest.mark.parametrize("game", ["avorion", "zomboid"])
async def test_the_usual_end_marker_would_show_up_in_the_answer(game: str) -> None:
    async with make(game) as server:
        client = SourceRcon("127.0.0.1", server.rcon_port, PASSWORD, timeout_seconds=0.5)
        with pytest.raises(ServerUnreachableError):  # no empty answer ever comes
            await client.execute("players")


# --- Avorion -------------------------------------------------------------------------------


def test_the_avorion_question_is_the_measured_one() -> None:
    assert avorion.question(1234).hex(" ", 4) == (
        "00000000 00000000 00000000 10000000 00000000 06000000 d2040000 00000000 00000000"
    )


async def test_avorion_status() -> None:
    async with AvorionSimulator(password=PASSWORD, description="LAN; the big one") as server:
        info = await avorion.query("127.0.0.1", server.port, 1.0)
        status = await adapter(server).query()
        found = server.answer_query(avorion.question(7))
    assert info == avorion.AvorionInfo("LAN; the big one", 0, 10, 27000, True)
    assert (status.name, status.max_players, status.password_protected) == (
        "LAN; the big one",
        10,
        True,
    )
    assert found is not None
    assert avorion.parse(found, 7) is not None
    assert avorion.parse(found, 8) is None  # the answer to another question
    assert "192.0.2.77" not in repr(info) + repr(status)


@pytest.mark.parametrize("cut", [0, 1, 19, 20, 35, 40, 60, 70, 80])
def test_odd_avorion_answers(cut: int) -> None:
    whole = AvorionSimulator(players={"A": ANNA}).answer_query(avorion.question())
    assert whole is not None
    assert avorion.parse(whole[:cut]) is None
    for value in (-1, 2**31 - 1, 5000):
        assert avorion.parse(whole[:12] + struct.pack("<i", value) + whole[16:36]) is None
        assert avorion.parse(whole[:36] + struct.pack("<i", value) + whole[40:]) is None


async def test_avorion_players_without_steam() -> None:
    players = {"Anna": ANNA, "Alt 1": "0", "7": "0"}
    async with AvorionSimulator(password=PASSWORD, players=players) as server:
        client = adapter(server)
        found = list(await client.list_players())
        assert found == [
            Player(id=ANNA, name="Anna"),
            Player(id="2", name="Alt 1", can_ban=False),
            Player(id="3", name="7", can_ban=False),
        ]
        with pytest.raises(CommandRejectedError):
            await client.ban(found[1])
        await client.kick(found[1])
        await client.close()
        assert list(server.players) == ["Anna", "7"]


async def test_an_avorion_ban_uses_numbers_only() -> None:
    async with make("avorion") as server:
        assert isinstance(server, AvorionSimulator)
        server.whitelist.append(ANNA)
        client = adapter(server)
        await client.ban(Player(id=ANNA, name="Anna"), "x")
        for name in ("Anna", "1 2", "", "--id"):
            with pytest.raises(CommandRejectedError):
                await client.ban(Player(id=name, name="x"))
        for name in ("Anna", "1 2", "", "--id"):
            with pytest.raises(CommandRejectedError):
                await client.kick(Player(id=name, name="x"))
        await client.close()
        assert (server.blacklist, server.whitelist) == ([ANNA], [])
        assert list(server.players) == ["Bernd B"]


async def test_avorion_messages() -> None:
    async with make("avorion") as server:
        client = adapter(server)
        await client.say('say "hi"  \\c(f00)red')
        await client.close()
        assert server.messages == ["say 'hi'  /c(f00)red"]


async def test_avorion_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    async with AvorionSimulator(description="LAN") as server:
        monkeypatch.setattr(avorion, "QUERY_PORT", server.port)
        found = await AvorionAdapter.discover(HERE, 0.2)
    assert found == [DiscoveredServer("avorion", "127.0.0.1", server.port, "LAN")]


# --- Project Zomboid -----------------------------------------------------------------------


async def test_zomboid_status() -> None:
    async with make("zomboid") as server:
        status = await adapter(server).query()
    assert (status.name, status.players, status.max_players) == ("My Zomboid Server", 2, 10)
    assert status.map is not None and status.map.label == "Muldraugh, KY"
    assert status.details == {"Version": "42.23.0"}
    assert status.password_protected is True


async def test_zomboid_names_that_cannot_be_sent() -> None:
    found = zomboid.parse_players('Players connected (3): \n-Anna\n-a"b\n-- x\n')
    assert [(item.id, item.can_kick) for item in found] == [
        ("Anna", True),
        ('a"b', False),
        ("- x", True),
    ]
    async with make("zomboid") as server:
        client = adapter(server)
        for name in ('a" "b', "", " ", "a\nquit", "x" * 65):
            for remove in (client.kick, client.ban):
                with pytest.raises(CommandRejectedError):
                    await remove(Player(id=name, name=name))
        assert server.commands == []
        await client.kick(Player(id="Bernd B", name="Bernd B"), 'be "nice" -r')
        await client.close()
        assert server.kicked == {"Bernd B": "be nice -r"}


@pytest.mark.parametrize("answer", ["", "Unknown command players", "Players: 3\n-x"])
def test_zomboid_lists_nobody_can_read(answer: str) -> None:
    with pytest.raises(ProtocolError):
        zomboid.parse_players(answer)


async def test_zomboid_protects_players() -> None:
    async with make("zomboid") as server:
        assert isinstance(server, ZomboidSimulator)
        server.protected.add("Anna")
        client = adapter(server)
        for remove in (client.kick, client.ban):
            with pytest.raises(CommandRejectedError, match="protects"):
                await remove(Player(id="Anna", name="Anna"))
        await client.close()


async def test_zomboid_messages_stay_one_argument() -> None:
    async with make("zomboid") as server:
        client = adapter(server)
        await client.say('he said "quit" -r')
        await client.close()
        assert server.messages == ["he said 'quit' -r"]


async def test_zomboid_command_list_in_two_packets() -> None:
    async with make("zomboid") as server:
        client = adapter(server)
        found = {item.name: item.description for item in (await client.list_commands()).commands}
        await client.close()
    assert set(found) == {"additem", "createhorde2", "kick"}
    assert found["createhorde2"] == ""


# --- Palworld ------------------------------------------------------------------------------


async def test_palworld_status() -> None:
    async with make("palworld") as server:
        status = await adapter(server).query()
    assert (status.name, status.players, status.max_players) == ("Default Palworld Server", 2, 10)
    assert status.load == {"FPS": 58.0, "ms/frame": 17.25}
    assert status.details == {"Version": "v1.1.1.106792", "Day in the game": "3"}


@pytest.mark.parametrize("body", [b"", b"[]", b"null", b"xx", b"\xff", b"[" * 100_000])
async def test_odd_palworld_answers(body: bytes) -> None:
    async with make("palworld") as server:
        assert isinstance(server, PalworldSimulator)
        server.raw = dict.fromkeys(("info", "players"), body)
        client = adapter(server)
        for ask in (client.query, client.list_players):
            with pytest.raises(ProtocolError):
                await ask()


async def test_a_palworld_answer_without_end() -> None:
    async with make("palworld") as server:
        assert isinstance(server, PalworldSimulator)
        server.raw["info"] = b" " * (2 * 1024 * 1024)
        with pytest.raises(ProtocolError, match="too long"):
            await adapter(server).query()


async def test_palworld_players_with_odd_fields() -> None:
    async with make("palworld") as server:
        assert isinstance(server, PalworldSimulator)
        server.raw["players"] = (
            b'{"players": [7, {}, {"name": "A\\u2028", "userId": "x/../ban", "ping": "9"},'
            b' {"name": null, "userId": "steam_1", "ping": -4}]}'
        )
        found = list(await adapter(server).list_players())
    assert found == [
        Player(id="?0", name="A", ping=0, can_kick=False, can_ban=False),
        Player(id="steam_1", name="steam_1", ping=0),
    ]


async def test_palworld_saves_before_it_ends() -> None:
    async with make("palworld") as server:
        assert isinstance(server, PalworldSimulator)
        await adapter(server, restarts=True).restart(RestartMode.HARD)
        assert server.commands == ["save", "shutdown"]
        assert (server.saves, server.stops) == (1, 1)


# --- Rust ----------------------------------------------------------------------------------


async def test_rust_status() -> None:
    async with make("rust") as server:
        client = adapter(server)
        status = await client.query()
        await client.close()
    assert (status.name, status.players, status.max_players) == ("My Rust Server", 2, 10)
    assert status.load == {"FPS": 230.0}
    assert status.details == {"Version": "2638"}
    assert status.map is not None and status.map.label == "Procedural Map"


async def test_webrcon_answers() -> None:
    async with make("rust") as server:
        client = WebRcon("127.0.0.1", server.rcon_port, PASSWORD, seconds=1.0)
        assert await client.execute("save") == "Saved 745 ents.\nSaving complete"
        assert await client.execute("say x") == ""
        with pytest.raises(NoAnswerError):
            await client.execute("nonsense")
        for command in ("", " ", "a\nb", "x" * 1001):
            with pytest.raises(CommandRejectedError):
                await client.execute(command)
        assert server.connections == 1
        await client.close()


@pytest.mark.parametrize("password", ["", "a b", "a/b", "a?b", "a#b", "a%20b", "ä", "..", "a\n"])
def test_webrcon_passwords_that_do_not_fit_into_an_address(password: str) -> None:
    with pytest.raises(AuthenticationError):
        WebRcon("127.0.0.1", 28016, password)


async def test_webrcon_passwords_arrive_as_they_are() -> None:
    password = "aZ09._~!$&'()*+,;=:@-"
    async with RustSimulator(password=password) as server:
        client = WebRcon("127.0.0.1", server.rcon_port, password, seconds=1.0)
        assert await client.execute("serverinfo")
        await client.close()


async def test_webrcon_tries_again_after_a_long_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(webrcon, "REFUSED_PAUSE_SECONDS", 0.0)
    async with make("rust") as server:
        client = WebRcon("127.0.0.1", server.rcon_port, "wrong", seconds=1.0)
        for _ in range(2):
            with pytest.raises(AuthenticationError):
                await client.execute("status")
        assert server.bad_passwords == 2


@pytest.mark.parametrize(
    "answer", ["", "{}", "null", "[1]", '[{"SteamID": 5}, {"SteamID": "1 2", "DisplayName": "x"}]']
)
async def test_odd_rust_players(answer: str) -> None:
    async with make("rust") as server:
        assert isinstance(server, RustSimulator)
        server.raw["playerlist"] = (answer,)
        client = adapter(server)
        if answer.startswith("["):
            assert await client.list_players() == []
        else:
            with pytest.raises(ProtocolError):
                await client.list_players()
        await client.close()


async def test_rust_never_shows_values() -> None:
    async with make("rust") as server:
        client = adapter(server)
        found = clean_commands(await client.list_commands()).commands
        await client.close()
    texts = {item.name: (item.description, item.variable) for item in found}
    assert texts == {
        "kick": ("Kicks the player (with a reason)", False),
        "nexus.secretkey": ("Shared secret key", True),
        "server.hostname": ("Server name", True),
        "server.maxplayers": ("", True),
        "server.save": ("Force save the current game", False),
    }
    assert "hidden-key" not in repr(found)


def test_rust_values_with_line_breaks_are_not_commands() -> None:
    found = parse_commands("Variables:\n server.description  Text (a\nb secret)\n\nCommands:\n")
    assert [(item.name, item.description) for item in found] == [("server.description", "Text")]


@pytest.mark.parametrize("name", ["Anna", "1 2", "", '1" quit'])
async def test_rust_takes_only_steam_ids(name: str) -> None:
    async with make("rust") as server:
        client = adapter(server)
        for remove in (client.kick, client.ban):
            with pytest.raises(CommandRejectedError):
                await remove(Player(id=name, name=name))
        await client.close()
        assert server.commands == []


# --- Soulmask ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tag", "protected"), [(True, True), (False, False), (None, None)], ids=["1", "0", "missing"]
)
async def test_soulmask_status(tag: bool | None, protected: bool | None) -> None:
    async with SoulmaskSimulator(password=PASSWORD, players={"Anna": ANNA}, join_password=tag) as s:
        status = await adapter(s).query()
        info = await a2s.query_info("127.0.0.1", s.port, 1.0)
    assert (status.name, status.players, status.max_players) == ("My Soulmask", 1, 10)
    assert status.password_protected is protected
    assert (info.folder, info.game, info.password) == ("Soulmask", "Soulmask", False)


async def read_packet(reader: asyncio.StreamReader) -> tuple[int, int, str]:
    (size,) = struct.unpack("<i", await reader.readexactly(4))
    data = await reader.readexactly(size)
    packet_id, packet_type = struct.unpack_from("<ii", data)
    return packet_id, packet_type, data[8:-2].decode()


async def test_soulmask_framing() -> None:
    async with make("soulmask") as server:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.rcon_port)
        writer.write(encode(7, AUTH, PASSWORD))
        assert await read_packet(reader) == (7, 2, "")  # nothing before it
        writer.write(encode(8, EXECCOMMAND, "LP"))
        packet_id, packet_type, body = await read_packet(reader)
        assert (packet_id, packet_type) == (8, 0) and body.startswith("|")
        writer.write(encode(9, EXECCOMMAND, "lp") + encode(10, EXECCOMMAND, "lp"))
        assert (await read_packet(reader))[:2] == (9, 0)
        with pytest.raises(TimeoutError):  # the second is not answered
            await asyncio.wait_for(read_packet(reader), 0.2)
        writer.write(encode(11, EXECCOMMAND, ""))
        assert await reader.read() == b""  # an empty command ends the connection
        writer.close()
        reader, writer = await asyncio.open_connection("127.0.0.1", server.rcon_port)
        writer.write(encode(1, AUTH, "wrong"))
        assert await read_packet(reader) == (-1, 2, "The password not correct.")
        writer.close()


async def test_soulmask_players_and_names_with_bars() -> None:
    people = {"A | B": ANNA, "Bernd B": BERND}
    async with SoulmaskSimulator(password=PASSWORD, players=people) as server:
        client = adapter(server)
        first, second = await client.list_players()
        assert (first.id, first.name, second.id, second.name) == (ANNA, "A | B", BERND, "Bernd B")
        assert not first.can_kick and first.can_ban
        server.players.clear()
        assert await client.list_players() == []
        await client.close()


async def test_soulmask_joins_the_pages_of_a_long_list() -> None:
    people = {f"Player {number}": f"7656119796026{number:04d}" for number in range(40)}
    async with SoulmaskSimulator(password=PASSWORD, players=people, page_size=500) as server:
        client = adapter(server)
        found = await client.list_players()
        assert [item.id for item in found] == list(people.values())
        pages = len(server.commands) - 2
        assert pages > 3
        assert server.commands == ["List_OnlinePlayers", *map(str, range(2, pages + 2)), "q"]
        await client.close()


async def test_soulmask_commands_across_pages() -> None:
    async with SoulmaskSimulator(password=PASSWORD, page_size=300) as server:
        client = adapter(server)
        found = (await client.list_commands()).commands
        assert server.commands[0] == "ShowHelp" and server.commands[-1] == "q"
        await client.close()
    names = [item.name for item in found]
    assert names == [
        "ShowHelp",
        "List_OnlinePlayers",
        "SayToSystemChannel",
        "Update_ServerPermissionList",
        "List_ServerPermissionList",
        "ServerFPS",
        "SaveWorld",
    ]
    assert found[0].description == "View Help."


async def test_soulmask_ban_and_messages() -> None:
    async with make("soulmask") as server:
        client = adapter(server)
        await client.ban(Player(id=ANNA, name="Anna"), "reason")
        assert server.commands == [f"Update_ServerPermissionList 1 1 {ANNA}"]
        assert server.banned == {ANNA: ""}
        assert ANNA in await client.console("LSP")
        for name in ("1 2", "1,2", "", "a;b"):
            with pytest.raises(CommandRejectedError):
                await client.ban(Player(id=name, name="x"))
        assert len(server.commands) == 2
        await client.say("hello there")
        assert server.messages == ["hello there"]
        await client.close()


@pytest.mark.parametrize("answer", ["", "junk", "x Not Found!", "| Account | PlayerName |"])
def test_soulmask_lists_that_cannot_be_read(answer: str) -> None:
    with pytest.raises(ProtocolError):
        soulmask.parse_players(answer)


async def test_soulmask_unreadable_list(monkeypatch: pytest.MonkeyPatch) -> None:
    async with make("soulmask") as server:
        assert isinstance(server, SoulmaskSimulator)
        monkeypatch.setattr(server, "run", lambda command: "lp Not Found!")
        client = adapter(server)
        with pytest.raises(ProtocolError):
            await client.list_players()
        await client.close()


async def test_soulmask_console_allows_the_rest() -> None:
    async with make("soulmask") as server:
        client = adapter(server)
        assert await client.console(" cc ") == "cc Not Found!"
        assert await client.console("closer") == "closer Not Found!"
        assert await client.console("fps") == "ServerFPS: 30.0"
        assert server.commands == ["cc", "closer", "fps"]
        await client.close()


async def test_soulmask_restart_saves_by_ending() -> None:
    async with make("soulmask") as server:
        client = adapter(server, restarts=True)
        await client.restart(RestartMode.HARD)
        assert server.commands == ["List_OnlinePlayers", "SaveAndExit 1"]
        assert server.stops == 1
        await client.close()


async def test_soulmask_does_not_answer_a_blocked_address() -> None:
    async with SoulmaskSimulator(password=PASSWORD, blocked=True) as server:
        client = adapter(server)
        assert (await client.query()).players == 0  # the Steam query is not blocked
        with pytest.raises(ServerUnreachableError):
            await client.list_players()
        await client.close()


async def test_soulmask_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    async with make("soulmask") as one, ArkSimulator() as other:
        monkeypatch.setattr(soulmask, "QUERY_PORT", one.port)
        found = await SoulmaskAdapter.discover(HERE, 0.2)
        monkeypatch.setattr(soulmask, "QUERY_PORT", other.port)  # another game's folder
        assert await SoulmaskAdapter.discover(HERE, 0.2) == []
    assert found == [DiscoveredServer("soulmask", "127.0.0.1", one.port, "My Soulmask")]


# --- LAN scan by the Steam query -------------------------------------------------------------


async def test_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    def set_ports(ports: tuple[int, ...]) -> None:
        monkeypatch.setattr(rust, "SCAN_PORTS", ports)
        monkeypatch.setattr(zomboid, "GAME_PORT", ports[-1])

    async with make("rust") as one, make("zomboid") as two:
        set_ports((one.port, two.port))
        rust_found = await RustAdapter.discover(HERE, 0.2)
        zomboid_found = await ZomboidAdapter.discover(HERE, 0.2)
    assert rust_found == [DiscoveredServer("rust", "127.0.0.1", one.port, "My Rust Server")]
    assert zomboid_found == [
        DiscoveredServer("zomboid", "127.0.0.1", two.port, "My Zomboid Server")
    ]


# --- HumanitZ -------------------------------------------------------------------------------


async def test_humanitz_status() -> None:
    async with HumanitzSimulator(password=PASSWORD, players={"Anna": ANNA}) as server:
        client = adapter(server)
        status = await client.query()
        assert (status.name, status.players, status.max_players) == ("My HumanitZ", 1, 0)
        assert status.load == {"FPS": 60.0}
        assert status.details == {"Season": "Autumn", "Time in the game": "8:05"}
        await client.console("weather rain")
        assert (await client.query()).details["Weather"] == "Rain"
        server.players.clear()
        assert list(await client.list_players()) == []
        await client.close()


async def test_humanitz_does_not_believe_in_two_ids() -> None:
    players = {"Eve (1) Lv:9 Clan: DPassed:1": ANNA, "Bernd (B)": BERND}
    async with HumanitzSimulator(password=PASSWORD, players=players) as server:
        server.clans["Bernd (B)"] = "The Clan: of two"
        client = adapter(server)
        eve, bernd = await client.list_players()
        assert not eve.can_kick and not eve.can_ban
        assert (bernd.id, bernd.name, bernd.can_ban) == (BERND, "Bernd (B)", True)
        await client.close()


async def test_humanitz_commands_without_an_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    async with make("humanitz") as server:
        client = adapter(server)
        assert isinstance(client, HumanitzAdapter)
        assert isinstance(client._console, SourceRcon)
        monkeypatch.setattr(client._console, "_timeout", 0.1)
        with pytest.raises(CommandRejectedError, match="does not know"):
            await client.console("dance")
        await server.stop()
        with pytest.raises(ServerUnreachableError):
            await client.console("dance")
        await client.close()


async def test_humanitz_saves_the_world_and_keeps_markup_out() -> None:
    async with make("humanitz") as server:
        client = adapter(server, restarts=True)
        await client.say("<b>hello</>")
        assert server.messages == ["(b)hello(/)"]
        await client.restart(RestartMode.HARD)
        assert server.commands[-2:] == ["save", "shutdown"]
        with pytest.raises(CommandRejectedError):
            await client.kick(Player(id="1 2", name="Nobody"))
        await client.close()


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "Name: x",
        "Name: x (Uptime: 1 minutes)\r\nmany connected.",
        "Name: x (Uptime: 1 minutes)\r\n1 connected.\r\nPlayers:\r\nAnna",
    ],
)
def test_humanitz_answers_that_cannot_be_read(answer: str) -> None:
    with pytest.raises(ProtocolError):
        parse_info(answer)
