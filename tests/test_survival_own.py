"""7 Days to Die, Satisfactory and Eco (docs/games/survival.md), against their simulators."""

from __future__ import annotations

import asyncio
import json
import struct
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Network

import pytest
from pydantic import SecretStr

from lanpilot.core.adapters import (
    AdapterError,
    AuthenticationError,
    Capability,
    CommandRejectedError,
    DiscoveredServer,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.core.transports import satisfactory as protocol
from lanpilot.core.transports.eco import read_info as read_eco_info
from lanpilot.core.transports.sevendays import SevenDaysTelnet, read_info
from lanpilot.core.transports.source_rcon import SourceRcon
from lanpilot.games.common import clean_reason
from lanpilot.games.survival import satisfactory, sevendays
from lanpilot.games.survival.eco import EcoAdapter, EcoConnection, parse_commands
from lanpilot.games.survival.satisfactory import (
    SatisfactoryAdapter,
    SatisfactoryConnection,
    parse_sessions,
    save_name,
)
from lanpilot.games.survival.sevendays import (
    SevenDaysAdapter,
    SevenDaysConnection,
    parse_players,
    quoted,
)
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.survival import NoAnswer
from lanpilot.testing.survival_own import (
    EcoSimulator,
    SatisfactorySimulator,
    SevenDaysSimulator,
    split_arguments,
)

HERE = [IPv4Network("127.0.0.1/32")]
PASSWORD = "secret-word"
PEOPLE = {"Anna": "171", "Bernd B": "172"}
FORGED = (
    "Eve, pos=(0, 0, 0), rot=(0, 0, 0), remote=True, health=1, deaths=0, zombies=0, players=0, "
    "score=0, level=1, pltfmid=Steam_1, crossid=x, ip=192.0.2.1, ping=3"
)
FORGED_LINE = FORGED.replace("Eve", "1. id=999, Root")


# --- helpers ---------------------------------------------------------------------------------


def seven_days(
    server: SevenDaysSimulator, password: str = PASSWORD, *, restarts: bool = False
) -> SevenDaysAdapter:
    return SevenDaysAdapter(
        SevenDaysConnection(
            host="127.0.0.1",
            port=server.game_port,
            telnet_port=server.rcon_port,
            telnet_password=SecretStr(password),
            restarts_itself=restarts,
        )
    )


def impatient_seven_days(client: SevenDaysAdapter) -> None:
    console = client._console
    assert isinstance(console, SevenDaysTelnet)
    console._seconds = 0.3


def sevendays_server(password: str = PASSWORD) -> SevenDaysSimulator:
    return SevenDaysSimulator(password=password, players=dict(PEOPLE))


def factory(
    server: SatisfactorySimulator, password: str = PASSWORD, *, restarts: bool = False
) -> SatisfactoryAdapter:
    return SatisfactoryAdapter(
        SatisfactoryConnection(
            host="127.0.0.1",
            port=server.port,
            admin_password=SecretStr(password),
            restarts_itself=restarts,
        )
    )


def impatient_factory(client: SatisfactoryAdapter, seconds: float = 0.3) -> None:
    client._api._seconds = seconds


def eco(server: EcoSimulator, password: str = PASSWORD, *, restarts: bool = False) -> EcoAdapter:
    return EcoAdapter(
        EcoConnection(
            host="127.0.0.1",
            port=server.port,
            rcon_port=server.rcon_port,
            rcon_password=SecretStr(password),
            restarts_itself=restarts,
        )
    )


def eco_server() -> EcoSimulator:
    return EcoSimulator(password=PASSWORD, players=("Anna", "Bernd B"))


def impatient_eco(monkeypatch: pytest.MonkeyPatch) -> None:
    original = EcoAdapter._new_rcon

    def quick(self: EcoAdapter) -> SourceRcon:
        rcon = original(self)
        rcon._timeout = 0.3
        return rcon

    monkeypatch.setattr(EcoAdapter, "_new_rcon", quick)


@asynccontextmanager
async def raw_server(data: bytes) -> AsyncIterator[int]:
    """A server of no known protocol that sends ``data`` to everybody and hangs up after a while."""

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(data)
        await asyncio.sleep(0.5)
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    try:
        yield int(server.sockets[0].getsockname()[1])
    finally:
        server.close()


def count(server: SevenDaysSimulator | EcoSimulator, command: str) -> int:
    return sum(item.startswith(command) for item in server.commands)


def test_they_are_registered() -> None:
    registry = load_registry()
    for item in (SevenDaysAdapter, SatisfactoryAdapter, EcoAdapter):
        assert registry.get(item.id) is item


# --- 7 Days to Die: the contract and the status ---------------------------------------------


async def test_sevendays_contract() -> None:
    async with sevendays_server() as server:
        await check_adapter(seven_days(server, restarts=True))
        assert server.stops == 1
        assert server.commands[server.commands.index("saveworld") + 1] == "shutdown"
        assert len(server.messages) == 3
        assert server.messages[0] == "hello"


async def test_sevendays_status_comes_from_the_game_port() -> None:
    async with sevendays_server("wrong") as server:
        client = seven_days(server, "wrong")
        status = await client.query()
        assert (status.name, status.players, status.max_players) == ("Test Host", 2, 8)
        assert status.map == MapRef("world", name="Navezgane")
        assert status.password_protected is True
        assert status.details == {"Version": "V.3.50.16", "Day in the game": "1, 07:00"}
        assert server.connections == 0  # nobody logged in
        await client.close()


async def test_sevendays_status_from_the_console() -> None:
    async with sevendays_server() as server:
        client = seven_days(server)
        client.connection = client.connection.model_copy(update={"port": server.port})
        status = await client.query()  # nothing listens on that TCP port
        assert (status.name, status.players, status.max_players) == ("7 Days to Die", 2, 8)
        await client.close()


@pytest.mark.parametrize(
    "info",
    [
        b"",
        b"\r\n",
        b"00012\r\nshort",
        b"0001\r\nGameType:7DTD;\r\n",
        b"abcde\r\nGameType:7DTD;\r\n",
        b"-0012\r\nGameType:7DTD;\r\n",
        b"999999\r\nGameType:7DTD;\r\n",
        b"00000\r\n",
        b"00013\r\nGameType:Eco;\r\n",
        b"\xff\xfe\x00\x01" * 50,
    ],
)
async def test_sevendays_information_that_cannot_be_read(info: bytes) -> None:
    async with sevendays_server() as server:
        server.info_raw = info
        client = seven_days(server)
        with pytest.raises(ProtocolError):
            await client.query()
        await client.close()


async def test_sevendays_information_with_odd_values() -> None:
    text = b"GameType:7DTD;\r\nMaxPlayers:lots;\r\nCurrentPlayers:-3;\r\nGameHost:\x07;\r\n"
    text += b"CurrentServerTime:99999999999999999999;\r\nIsPasswordProtected:maybe;\r\nno colon\r\n"
    async with sevendays_server() as server:
        server.info_raw = f"{len(text):05}\r\n".encode() + text
        status = await seven_days(server).query()
        assert (status.name, status.players, status.max_players) == ("7 Days to Die", 0, 0)
        assert status.password_protected is None
        assert status.details == {}


async def test_sevendays_information_is_read_with_a_limit() -> None:
    async with sevendays_server() as server:
        server.info_raw = b"00100\r\n" + b"x" * 200_000
        assert await read_info("127.0.0.1", server.game_port) == {}  # read as far as needed


# --- 7 Days to Die: the password --------------------------------------------------------------


async def test_sevendays_a_wrong_password_is_sent_only_once() -> None:
    async with sevendays_server() as server:
        client = seven_days(server, "wrong")
        for _ in range(3):
            with pytest.raises(AuthenticationError):
                await client.list_players()
        with pytest.raises(AuthenticationError):
            await client.kick(Player(id="171", name="Anna"))
        await client.close()
        assert server.bad_passwords == 1
        assert server.connections == 1
        assert (await client.query()).players == 2  # the status needs no password


async def test_sevendays_ten_wrong_passwords_end_the_connection() -> None:
    async with sevendays_server() as server:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.rcon_port)
        writer.write(b"x\r\n" * 12)
        assert b"Too many failed login attempts!" in await reader.read()
        writer.close()
        assert server.bad_passwords == 10


@pytest.mark.parametrize("password", ["", "  ", "a\nb", "a\rb", "a\x00b"])
def test_sevendays_passwords_that_cannot_be_sent(password: str) -> None:
    with pytest.raises(AuthenticationError):
        SevenDaysTelnet("127.0.0.1", 1, password)


# --- 7 Days to Die: players -------------------------------------------------------------------


async def test_sevendays_players_kick_and_ban() -> None:
    async with sevendays_server() as server:
        client = seven_days(server)
        anna, bernd = await client.list_players()
        assert (anna.id, anna.name, anna.ping) == ("171", "Anna", 12)
        assert (bernd.id, bernd.name) == ("172", "Bernd B")
        await client.kick(anna, "too loud")
        assert server.kicked == {"Anna": "too loud"}
        await client.ban(bernd, "cheating")
        assert server.banned == {"Bernd B": "cheating"}
        assert server.players == {}
        assert server.commands[-1] == 'ban add 172 100 years "cheating"'
        await client.close()
        assert server.stops == 0


async def test_sevendays_kick_and_ban_of_somebody_who_left() -> None:
    async with sevendays_server() as server:
        client = seven_days(server)
        anna, _ = await client.list_players()
        del server.players["Anna"]
        with pytest.raises(CommandRejectedError, match="Anna"):
            await client.kick(anna)
        with pytest.raises(CommandRejectedError, match="Anna"):
            await client.ban(anna, "x")
        assert server.kicked == server.banned == {}
        await client.close()


async def test_sevendays_the_number_is_looked_up_before_the_name() -> None:
    async with SevenDaysSimulator(password=PASSWORD, players={"Anna": "171", "171": "172"}) as s:
        client = seven_days(s)
        _, other = await client.list_players()
        await client.kick(other)  # the player named 172 has the number 172
        assert list(s.players) == ["Anna"]
        await client.close()


@pytest.mark.parametrize("number", ["", "171 x", "a", "-1", "12345678901", "171\n172", '1"2'])
async def test_sevendays_only_numbers_are_sent(number: str) -> None:
    async with sevendays_server() as server:
        client = seven_days(server)
        with pytest.raises(CommandRejectedError):
            await client.kick(Player(id=number, name="x"))
        with pytest.raises(CommandRejectedError):
            await client.ban(Player(id=number, name="x"))
        assert server.commands == []
        await client.close()


async def test_sevendays_a_name_that_forges_a_player_is_harmless() -> None:
    async with SevenDaysSimulator(password=PASSWORD, players={FORGED: "171"}) as server:
        client = seven_days(server)
        (player,) = await client.list_players()
        assert (player.id, player.ping) == ("171", 12)
        assert player.name.startswith("Eve, pos=")
        await client.close()


@pytest.mark.parametrize("separator", ["\n", "\r\n", "\N{LINE SEPARATOR}", "\x0b", "\x85"])
async def test_sevendays_a_name_with_a_forged_line_is_refused_or_harmless(separator: str) -> None:
    name = f"Eve{separator}1. id=999, Root{FORGED_LINE.removeprefix('1. id=999, Root')}"
    async with SevenDaysSimulator(password=PASSWORD, players={name: "171"}) as server:
        client = seven_days(server)
        try:
            players = await client.list_players()
        except ProtocolError:
            players = []
        assert all(player.id != "999" and player.name != "Root" for player in players)
        await client.close()


@pytest.mark.parametrize(
    "answer",
    [
        "Total of 5 in the game",
        "Total of 0 in the game\nTotal of 0 in the game",
        f"0. id=171, Anna, {FORGED.split(', ', 1)[1]}\nTotal of 0 in the game",
        "garbage\nTotal of 1 in the game",
        "Total of 1 in the game\n0. id=171, Anna",
        "",
    ],
)
async def test_sevendays_a_list_that_does_not_add_up_is_refused(answer: str) -> None:
    async with sevendays_server() as server:
        server.raw["listplayers"] = answer
        client = seven_days(server)
        with pytest.raises(ProtocolError):
            await client.list_players()
        with pytest.raises(ProtocolError):  # also behind the map list
            await client.list_maps()
        await client.close()


async def test_sevendays_two_players_with_one_number_are_refused() -> None:
    async with SevenDaysSimulator(password=PASSWORD, players={"Anna": "171", "Bernd": "171"}) as s:
        client = seven_days(s)
        with pytest.raises(ProtocolError):
            await client.list_players()
        await client.close()


def test_sevendays_parse_players_with_odd_input() -> None:
    line = (
        "{n}. id={i}, {name}, pos=(1.0, 2.0, 3.0), rot=(0.0, 0.0, 0.0), remote=True, health=100, "
        "deaths=0, zombies=0, players=0, score=0, level=1, pltfmid=Steam_1, crossid=<unknown>, "
        "ip=192.0.2.9, ping={ping}"
    )
    assert parse_players("Total of 0 in the game") == []
    assert parse_players("\n\nTotal of 0 in the game\n\n") == []
    (player,) = parse_players(
        line.format(n=0, i=1, name="Anna, Bernd", ping=-1) + "\nTotal of 1 in the game"
    )
    assert (player.name, player.ping) == ("Anna, Bernd", 0)
    (player,) = parse_players(
        line.format(n=0, i=1, name="\x07\n", ping=1).replace("\n,", ",")
        + "\nTotal of 1 in the game"
    )
    assert player.name == "?"
    many = "\n".join(line.format(n=n, i=n, name="x", ping=1) for n in range(1001))
    for answer in (
        many + "\nTotal of 1001 in the game",
        "Total of 99999999 in the game",
        "Total of",
    ):
        with pytest.raises(ProtocolError):
            parse_players(answer)


# --- 7 Days to Die: quoting ----------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "",
        "a",
        "a b",
        '"',
        '""',
        'x" kick 171 "y',
        " a ",
        '" "',
        "a\\",
        "'x'",
        'ends in a quote"',
        "ä €",
    ],
)
def test_sevendays_quoting_gives_one_argument(text: str) -> None:
    assert split_arguments(f"say {quoted(text)}") == (["say", text], "")
    assert split_arguments(f"ban add 1 2 years {quoted(text)}")[0][-1] == text


@pytest.mark.parametrize(
    ("line", "words", "error"),
    [
        ("a  b   c", ["a", "b", "c"], ""),
        ('say "a b" c', ["say", "a b", "c"], ""),
        ('say "a ""b"" c"', ["say", 'a "b" c'], ""),
        ('say "abc', ["say"], "Quotation started at position 4 was not closed"),
        ('say "a""', ["say"], "Quotation started at position 4 was not closed"),
        ("", [], ""),
    ],
)
def test_the_simulators_way_to_split(line: str, words: list[str], error: str) -> None:
    assert split_arguments(line) == (words, error)


async def test_sevendays_reasons_and_messages_make_one_argument() -> None:
    async with sevendays_server() as server:
        client = seven_days(server)
        anna, bernd = await client.list_players()
        hostile = 'too "loud" 172 "\N{RIGHT-TO-LEFT OVERRIDE} " kick 172 "x" ""'
        await client.kick(anna, hostile)
        assert server.kicked == {"Anna": clean_reason(hostile)}
        await client.ban(bernd, 'x" 5 years "y')
        assert server.banned == {"Bernd B": 'x" 5 years "y'}
        await client.say('x" kick 172 "y')
        await client.say("")
        assert server.messages == ['x" kick 172 "y', ""]
        assert server.players == {}
        await client.close()


@pytest.mark.parametrize("message", ["a\nkick 171", "a\r\nkick 171", "a\x00b", "x" * 1100])
async def test_sevendays_a_message_cannot_become_two_commands(message: str) -> None:
    async with sevendays_server() as server:
        client = seven_days(server)
        with pytest.raises(CommandRejectedError):
            await client.say(message)
        assert server.commands == []
        assert len(server.players) == 2
        await client.close()


# --- 7 Days to Die: the connection ---------------------------------------------------------


async def test_sevendays_log_lines_do_not_reach_the_answers() -> None:
    async with sevendays_server() as server:
        client = seven_days(server)
        assert len(await client.list_players()) == 2
        console = client._console
        assert isinstance(console, SevenDaysTelnet)
        await console.close()
        answer = await console.execute("gettime")
        assert answer == "Day 1, 07:00"  # not "... INF Executing command 'gettime' ..."
        await client.close()


async def test_sevendays_log_lines_that_cannot_be_switched_off() -> None:
    async with sevendays_server() as server:
        server.loglevel_works = False
        client = seven_days(server)
        with pytest.raises(ProtocolError):  # the log line is no player
            await client.list_players()
        with pytest.raises(CommandRejectedError):
            await client.say("hello")
        with pytest.raises(CommandRejectedError):
            await client.kick(Player(id="171", name="Anna"))
        assert all(not name.startswith("20") for name in server.players)
        assert count(server, "listplayers") == 1
        await client.close()


async def test_sevendays_a_kept_connection_that_was_closed_is_opened_again() -> None:
    async with sevendays_server() as server:
        client = seven_days(server)
        anna, _ = await client.list_players()
        server.hang_up()
        await asyncio.sleep(0.05)
        await client.kick(anna, "bye")
        assert count(server, "kick") == 1
        assert server.connections == 2
        await client.close()


async def test_sevendays_no_answer() -> None:
    async with sevendays_server() as server:
        client = seven_days(server)
        impatient_seven_days(client)
        await client.list_players()
        server.deaf = True
        with pytest.raises(ServerUnreachableError):
            await client.list_players()
        assert count(server, "listplayers") == 1  # not sent again
        server.deaf = False
        assert len(await client.list_players()) == 2
        server.deaf = True  # not even the login
        await client.close()
        with pytest.raises(ServerUnreachableError):
            await client.list_players()
        await client.close()


async def test_sevendays_a_server_that_is_off() -> None:
    server = sevendays_server()
    await server.start()
    await server.stop()
    client = seven_days(server)
    with pytest.raises(ServerUnreachableError):
        await client.query()
    with pytest.raises(ServerUnreachableError):
        await client.list_players()
    await client.close()


async def test_sevendays_the_world_is_loading() -> None:
    async with sevendays_server() as server:
        server.loading = True
        client = seven_days(server)
        with pytest.raises(CommandRejectedError, match="loading"):
            await client.list_players()
        with pytest.raises(CommandRejectedError, match="loading"):
            await client.list_maps()
        assert (await client.query()).players == 2
        await client.close()


@pytest.mark.parametrize("size", [70_000, 1_100_000])
async def test_sevendays_answers_that_are_too_long(size: int) -> None:
    async with sevendays_server() as server:
        client = seven_days(server)
        server.raw["listplayers"] = "x" * 70_000 if size == 70_000 else "x" * 59 + "\n"
        if size != 70_000:
            server.raw["listplayers"] *= size // 60
        with pytest.raises(ProtocolError):
            await client.list_players()
        await client.close()
        server.raw.clear()
        assert len(await client.list_players()) == 2  # on a new connection
        await client.close()


@pytest.mark.parametrize("what", ["telnet", "information", "search"])
async def test_sevendays_garbage(what: str, monkeypatch: pytest.MonkeyPatch) -> None:
    junk = b"\x00\xff\xfb\x01 this is no server\r\n" * 30
    async with sevendays_server() as server:
        server.garbage = junk
        client = seven_days(server)
        impatient_seven_days(client)
        if what == "telnet":
            with pytest.raises(ProtocolError):
                await client.list_players()
        elif what == "information":
            with pytest.raises(ProtocolError):
                await client.query()
        else:
            monkeypatch.setattr(sevendays, "LAN_PORT", server.port)
            assert await SevenDaysAdapter.discover(HERE, 0.2) == []
        await client.close()
    async with raw_server(junk) as port:
        client = SevenDaysAdapter(
            SevenDaysConnection(
                host="127.0.0.1",
                port=port,
                telnet_port=port,
                telnet_password=SecretStr(PASSWORD),
            )
        )
        impatient_seven_days(client)
        for call in (client.query, client.list_players):
            with pytest.raises((ProtocolError, ServerUnreachableError)):
                await call()
        await client.close()


# --- 7 Days to Die: console, commands, restart -------------------------------------------


@pytest.mark.parametrize(
    "line", ["shutdown", " SHUTDOWN now", '"shutdown"', "exit", " Exit ", '"exit"']
)
async def test_sevendays_the_console_does_not_end_the_server(line: str) -> None:
    async with sevendays_server() as server:
        client = seven_days(server)
        with pytest.raises(CommandRejectedError):
            await client.console(line)
        await client.close()
        assert server.commands == []
        assert server.stops == 0


async def test_sevendays_the_console() -> None:
    async with sevendays_server() as server:
        client = seven_days(server)
        assert await client.console("gettime") == "Day 1, 07:00"
        assert await client.console("xyz 1 2") == "*** ERROR: unknown command 'xyz'"
        assert (
            await client.console('say "open')
            == "*** ERROR: Quotation started at position 4 was not closed"
        )
        assert await client.console("say") == "*** ERROR: Wrong number of arguments"
        assert (await client.console("lp")).endswith("Total of 2 in the game")
        await client.close()


async def test_sevendays_the_command_list() -> None:
    async with sevendays_server() as server:
        client = seven_days(server)
        found = await client.list_commands()
        names = [item.name for item in found.commands]
        assert "listplayers" in names
        assert "lp" in names
        assert "ban" in names
        assert not {"shutdown", "exit"} & set(names)
        assert {item.name: item.description for item in found.commands}[
            "ban"
        ] == "Manage ban entries"
        assert found.complete
        server.raw["help"] = "*** List of Commands ***\nnot a line\n" + "\n".join(
            [
                " shutdown => x",
                " Exit => y",
                " lp listplayers => z",
                " ban => \N{RIGHT-TO-LEFT OVERRIDE} bad",
            ]
        )
        names = [item.name for item in (await client.list_commands()).commands]
        assert names == ["lp", "listplayers", "ban"]
        await client.close()


async def test_sevendays_restart_needs_to_be_switched_on() -> None:
    async with sevendays_server() as server:
        client = seven_days(server)
        with pytest.raises(CommandRejectedError):
            await client.restart(RestartMode.HARD)
        with pytest.raises(Exception) as caught:
            await client.restart(RestartMode.SOFT)
        assert isinstance(caught.value, AdapterError)
        await client.close()
        assert server.commands == []


async def test_sevendays_restart_saves_first_and_does_not_check_twice() -> None:
    async with sevendays_server() as server:
        client = seven_days(server, restarts=True)
        await client.restart(RestartMode.HARD)
        assert server.commands == ["listplayers", "saveworld", "shutdown"]
        assert server.stops == 1
        assert server.saves == 1
        await client.close()


async def test_sevendays_restart_does_not_shut_down_a_server_without_a_working_console() -> None:
    async with sevendays_server("other") as server:
        client = seven_days(server, restarts=True)
        with pytest.raises(AuthenticationError):
            await client.restart(RestartMode.HARD)
        assert server.stops == 0
        await client.close()


# --- 7 Days to Die: discovery --------------------------------------------------------------


async def test_sevendays_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    async with sevendays_server() as server:
        monkeypatch.setattr(sevendays, "LAN_PORT", server.port)
        found = await SevenDaysAdapter.discover(HERE, 0.3)
        assert found == [DiscoveredServer("sevendays", "127.0.0.1", server.game_port, "Test Host")]
        server.info_raw = b"00013\r\nGameType:Eco;\r\n"  # another game on that port
        assert await SevenDaysAdapter.discover(HERE, 0.3) == []
        server.info_raw = None
        server.query = False
        assert await SevenDaysAdapter.discover(HERE, 0.2) == []
        server.query = True
        await server.stop()
        assert await SevenDaysAdapter.discover(HERE, 0.2) == []


# --- Satisfactory: the contract and the status ---------------------------------------------


async def test_satisfactory_contract() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        await check_adapter(factory(server, restarts=True))
        assert server.stops == 1
        assert server.active == "Beta"
        assert server.commands == ["SaveGame", "LoadGame", "SaveGame", "Shutdown"]


async def test_satisfactory_status() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        server.connected = 3
        client = factory(server)
        status = await client.query()
        assert (status.name, status.players, status.max_players) == ("Satisfactory Test", 3, 4)
        assert status.map == MapRef("Alpha")
        assert status.load == {"FPS": 29.6}
        assert status.details == {"Play time": "0:00 h", "Tier": "2", "Version": "447000"}
        server.active = None
        status = await client.query()
        assert status.map is None
        assert "Play time" not in status.details
        await client.close()


async def test_satisfactory_status_without_the_query(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(satisfactory, "QUERY_SECONDS", 0.1)
    async with SatisfactorySimulator(password=PASSWORD) as server:
        server.query = False
        client = factory(server)
        status = await client.query()
        assert (status.name, "Version" in status.details) == ("Satisfactory", False)
        server.query = True
        assert (await client.query()).name == "Satisfactory Test"
        server.query = False
        assert (await client.query()).name == "Satisfactory Test"  # as long as it was
        await client.close()


async def test_satisfactory_the_status_of_a_server_in_a_strange_state() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        client = factory(server)
        server.active = "x" * 300
        assert (await client.query()).map is None
        server.active = "bad\nname"
        assert (await client.query()).map is None
        server.connected = -5
        server.max_players = 10**12
        status = await client.query()
        assert (status.players, status.max_players) == (0, 0)
        await client.close()


async def test_satisfactory_the_query_of_the_transport() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        answer = await protocol.query("127.0.0.1", server.port, 1.0)
        assert answer == protocol.QueryAnswer("Satisfactory Test", 3, 447000)
        server.active = None
        answer = await protocol.query("127.0.0.1", server.port, 1.0)
        assert answer is not None
        assert answer.state == 1
        server.raw_query = b"\xd5\xf6"
        assert await protocol.query("127.0.0.1", server.port, 0.1) is None
        server.query = False
        assert await protocol.query("127.0.0.1", server.port, 0.1) is None


def test_satisfactory_parse_query_with_odd_input() -> None:
    cookie = b"LANPilot"
    head = b"\xd5\xf6\x01\x01" + cookie
    state = struct.pack("<BIQB", 3, 1, 0, 1) + b"abc"
    good = head + state + struct.pack("<H", 2) + b"Hi\x01"
    assert protocol.parse_query(good, cookie) == protocol.QueryAnswer("Hi", 3, 1)
    assert protocol.parse_query(good, b"someone") is None
    assert protocol.parse_query(b"\xd5\xf7" + good[2:], cookie) is None
    assert protocol.parse_query(b"\xd5\xf6\x00" + good[3:], cookie) is None
    assert protocol.parse_query(good[:-4], cookie) is None
    assert protocol.parse_query(head + struct.pack("<BIQB", 3, 1, 0, 255), cookie) is None
    assert protocol.parse_query(b"", cookie) is None
    assert protocol.parse_query(head + state + struct.pack("<H", 9) + b"Hi", cookie) is None
    named = head + state + struct.pack("<H", 2) + b"\xff\xfe"
    assert protocol.parse_query(named, cookie) == protocol.QueryAnswer("��", 3, 1)
    assert protocol.encode_query(cookie) == b"\xd5\xf6\x00\x01LANPilot\x01"


# --- Satisfactory: the password and the token ------------------------------------------------


async def test_satisfactory_a_wrong_password_is_sent_only_once() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        client = factory(server, "wrong")
        for _ in range(3):
            with pytest.raises(AuthenticationError):
                await client.list_maps()
        with pytest.raises(AuthenticationError):
            await client.console("FG.DSAutoPause")
        assert server.bad_passwords == 1
        assert server.requests == 1
        await client.close()


async def test_satisfactory_the_client_password_gives_no_admin_rights() -> None:
    async with SatisfactorySimulator(password=PASSWORD, client_password="players") as server:
        client = factory(server, "players")
        assert (await client.query()).players == 0  # a client may look
        for _ in range(2):
            with pytest.raises(AuthenticationError, match="admin"):
                await client.list_maps()
        with pytest.raises(AuthenticationError):
            await client.change_map(MapRef("Beta"))
        assert server.commands == []
        await client.close()


async def test_satisfactory_an_expired_token_logs_in_again() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        client = factory(server)
        await client.list_maps()
        server.expire_tokens()
        assert [item.key for item in await client.list_maps()] == ["Alpha", "Beta"]
        assert len(server.tokens) == 1
        await client.close()


async def test_satisfactory_a_changed_password_is_noticed() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        client = factory(server)
        await client.list_maps()
        server.expire_tokens()
        server.password = "changed"
        with pytest.raises(AuthenticationError):
            await client.list_maps()
        with pytest.raises(AuthenticationError):
            await client.list_maps()
        assert server.bad_passwords == 1
        await client.close()


async def test_satisfactory_errors_of_the_api() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        api = protocol.SatisfactoryApi("127.0.0.1", server.port, PASSWORD)
        with pytest.raises(CommandRejectedError, match="Function Nope"):
            await api.call("Nope")
        with pytest.raises(CommandRejectedError, match="Missing parameter"):
            await api.call("SaveGame", {})
        with pytest.raises(CommandRejectedError, match="Missing parameter"):
            await api.call("LoadGame", {"SaveName": "x"})
        with pytest.raises(protocol.BusyError, match="invalid filename"):
            await api.call("SaveGame", {"SaveName": ""})
        with pytest.raises(CommandRejectedError, match="save not found"):
            await api.call("LoadGame", {"SaveName": "x", "EnableAdvancedGameSettings": False})
        assert await api.call("SaveGame", {"SaveName": "x"}) == {}
        assert server.saved == ["x"]
        await api.call("EnumerateSessions")
        server.tokens.clear()
        await api.call("EnumerateSessions")  # the token was refused once, and is not any more
        bad = protocol.SatisfactoryApi("127.0.0.1", server.port, "wrong")
        with pytest.raises(AuthenticationError):
            await bad.call("EnumerateSessions")


# --- Satisfactory: maps ----------------------------------------------------------------------


async def test_satisfactory_change_map_saves_first_and_loads_the_newest_save() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        client = factory(server)
        assert [item.key for item in await client.list_maps()] == ["Alpha", "Beta"]
        await client.change_map(MapRef("Beta"))
        assert server.commands == ["SaveGame", "LoadGame"]
        assert server.saved == [save_name("Alpha")]
        assert server.loaded == ["Beta_autosave_1"]
        assert (await client.query()).map == MapRef("Beta")
        await client.change_map(MapRef("Alpha"))  # its newest save is the one made just now
        assert server.loaded[-1] == save_name("Alpha")
        assert server.saved == [save_name("Alpha"), save_name("Beta")]
        await client.change_map(MapRef("Beta"))
        await client.change_map(MapRef("Alpha"))
        assert len(server.sessions["Alpha"]) == 3  # overwritten, not added again
        await client.close()


async def test_satisfactory_change_map_of_the_running_session() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        client = factory(server)
        await client.change_map(MapRef("Alpha"))
        assert server.loaded == [save_name("Alpha")]
        await client.close()


async def test_satisfactory_change_map_without_a_running_game() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        server.active = None
        client = factory(server)
        await client.change_map(MapRef("Beta"))
        assert server.commands == ["LoadGame"]
        assert (await client.query()).map == MapRef("Beta")
        await client.close()


@pytest.mark.parametrize("key", ["Gamma", "", "alpha", "Alpha ", "Alpha\nBeta", "../Alpha"])
async def test_satisfactory_an_unknown_session_is_refused(key: str) -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        client = factory(server)
        with pytest.raises(CommandRejectedError, match="no saved game"):
            await client.change_map(MapRef(key))
        assert server.commands == []
        await client.close()


async def test_satisfactory_change_map_tries_again_while_the_server_is_saving(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(satisfactory, "SAVE_PAUSE_SECONDS", 0.0)
    async with SatisfactorySimulator(password=PASSWORD) as server:
        server.busy = 3
        client = factory(server)
        await client.change_map(MapRef("Beta"))
        assert [name for name, _ in server.calls].count("SaveGame") == 4
        assert server.saved == [save_name("Alpha")]
        assert server.active == "Beta"
        server.active = "Alpha"
        server.busy = 100
        with pytest.raises(CommandRejectedError, match="invalid filename"):
            await client.change_map(MapRef("Beta"))
        assert [name for name, _ in server.calls].count(
            "SaveGame"
        ) == 4 + satisfactory.SAVE_ATTEMPTS
        assert server.loaded == ["Beta_autosave_1"]  # no second one
        await client.close()


async def test_satisfactory_a_slow_load_counts_as_accepted() -> None:
    async with SatisfactorySimulator(password=PASSWORD, load_delay=0.6) as server:
        client = factory(server)
        impatient_factory(client, 0.2)
        await client.change_map(MapRef("Beta"))
        assert server.active == "Alpha"
        with pytest.raises(ServerUnreachableError):  # busy loading, as the real one
            await client.list_maps()
        await asyncio.sleep(0.6)
        assert server.active == "Beta"
        assert (await client.query()).map == MapRef("Beta")
        await client.close()


async def test_satisfactory_sessions_with_odd_content_are_ignored() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        server.sessions["bad\nname"] = {"x": "2027.01.01-01.00.00"}
        server.sessions["   "] = {"x": "2027.01.01-01.00.00"}
        server.sessions["z" * 300] = {"x": "2027.01.01-01.00.00"}
        server.sessions["Empty"] = {}
        client = factory(server)
        assert [item.key for item in await client.list_maps()] == ["Alpha", "Beta"]
        await client.close()


def test_satisfactory_parse_sessions_with_odd_input() -> None:
    save = {"saveName": "s", "saveDateTime": "2027.01.01-01.00.00"}
    assert parse_sessions({}) == []
    assert parse_sessions({"sessions": "x"}) == []
    assert parse_sessions({"sessions": [None, 1, "x", [], {}]}) == []
    odd = [
        {"sessionName": 5, "saveHeaders": [save]},
        {"sessionName": "a", "saveHeaders": "x"},
        {"sessionName": "a", "saveHeaders": [None, {"saveName": ""}, {"saveName": 7}, {}]},
        {"sessionName": "  ", "saveHeaders": [save]},
        {"sessionName": "a\x00", "saveHeaders": [save]},
        {"sessionName": "a" * 201, "saveHeaders": [save]},
    ]
    assert parse_sessions({"sessions": odd}) == []
    good: dict[str, object] = {
        "sessions": [
            {"sessionName": "a", "saveHeaders": [save, {"saveName": "t", "saveDateTime": None}]},
            {"sessionName": "a", "saveHeaders": [{"saveName": "other"}]},
            {
                "sessionName": "b",
                "saveHeaders": [
                    {"saveName": "old", "saveDateTime": "2027.01.01-01.00.00"},
                    {"saveName": "new", "saveDateTime": "2027.01.01-01.00.01"},
                ],
            },
        ]
    }
    found = parse_sessions(good)
    assert [(item.name, item.newest) for item in found] == [("a", "s"), ("b", "new")]


def test_satisfactory_save_names_are_safe_and_distinct() -> None:
    sessions = ["a b", "a_b", "a-b", "A/B", "../x", "ü", "ö", "", " ", "x" * 200, "x" * 201, "a\nb"]
    names = [save_name(session) for session in sessions]
    assert len(set(names)) == len(sessions)
    for name in names:
        assert len(name) <= 60
        assert name.isascii()
        assert all(ch.isalnum() or ch == "_" for ch in name)
        assert name.startswith("LANPilot_")
    assert save_name("a b") == save_name("a b")


# --- Satisfactory: console, commands, restart -------------------------------------------


async def test_satisfactory_the_console() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        client = factory(server)
        assert (
            await client.console(" FG.DSAutoPause ")
            == 'FG.DSAutoPause = "true"      LastSetBy: Constructor\n'
        )
        assert await client.console("xyz") == "Unknown Console Command"
        with pytest.raises(CommandRejectedError):
            await client.console("")  # the server misses a parameter
        assert server.commands == ["RunCommand"] * 3
        await client.close()


@pytest.mark.parametrize("line", ["quit", " QUIT", "exit", "Exit 1"])
async def test_satisfactory_the_console_does_not_end_the_server(line: str) -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        client = factory(server)
        with pytest.raises(CommandRejectedError):
            await client.console(line)
        await client.close()
        assert server.commands == []
        assert server.stops == 0


async def test_satisfactory_the_command_list() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        found = await factory(server).list_commands()
        names = [item.name for item in found.commands]
        assert "server.SaveGame" in names
        assert not found.complete
        assert not any(name.lower().startswith(("quit", "exit")) for name in names)
        assert server.requests == 0


async def test_satisfactory_restart() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        client = factory(server)
        with pytest.raises(CommandRejectedError):
            await client.restart(RestartMode.HARD)
        assert server.commands == []
        client = factory(server, restarts=True)
        await client.restart(RestartMode.HARD)
        assert server.commands == ["SaveGame", "Shutdown"]
        assert server.saved == [save_name("Alpha")]
        await asyncio.sleep(0.2)
        with pytest.raises(ServerUnreachableError):
            await client.query()
        await client.close()


async def test_satisfactory_restart_without_a_running_game() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        server.active = None
        client = factory(server, restarts=True)
        await client.restart(RestartMode.HARD)
        assert server.commands == ["Shutdown"]
        await client.close()


async def test_satisfactory_restart_is_not_tried_with_a_wrong_password() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        client = factory(server, "wrong", restarts=True)
        with pytest.raises(AuthenticationError):
            await client.restart(RestartMode.HARD)
        assert server.stops == 0
        await client.close()


# --- Satisfactory: no answer, garbage, discovery ----------------------------------------


async def test_satisfactory_no_answer() -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        server.silent = True
        client = factory(server)
        impatient_factory(client)
        with pytest.raises(ServerUnreachableError):
            await client.list_maps()
        with pytest.raises(ServerUnreachableError):
            await client.query()
        await client.close()


async def test_satisfactory_a_server_that_is_off() -> None:
    server = SatisfactorySimulator(password=PASSWORD)
    await server.start()
    await server.stop()
    client = factory(server)
    with pytest.raises(ServerUnreachableError):
        await client.query()
    with pytest.raises(ServerUnreachableError):
        await client.list_maps()
    await client.close()


@pytest.mark.parametrize(
    "reply",
    [
        b"",
        b"<html>no</html>",
        b"[1, 2]",
        b"null",
        b"\xff\xfe\x00",
        b"{" * 100_000,
        b'{"data": {"authenticationToken": "a\\r\\nX-Evil: 1"}}',
        b'{"data": {"authenticationToken": "\\u00e4"}}',
        b'{"data": {"authenticationToken": 5}}',
        b'{"data": "x"}',
    ],
)
async def test_satisfactory_garbage_from_the_api(reply: bytes) -> None:
    async with SatisfactorySimulator(password=PASSWORD) as server:
        server.raw_reply = reply
        client = factory(server)
        with pytest.raises(AdapterError):
            await client.list_maps()
        server.raw_reply = None
        assert len(await client.list_maps()) == 2
        await client.close()


async def test_satisfactory_garbage_on_the_port() -> None:
    async with raw_server(b"HTTP/1.1 200 OK\r\nContent-Length: 999999999\r\n\r\nxx") as port:
        client = SatisfactoryAdapter(
            SatisfactoryConnection(host="127.0.0.1", port=port, admin_password=SecretStr("x"))
        )
        impatient_factory(client)
        with pytest.raises((ProtocolError, ServerUnreachableError)):
            await client.list_maps()
        await client.close()
    async with raw_server(b"\x16\x03\x01garbage" * 20) as port:
        client = SatisfactoryAdapter(
            SatisfactoryConnection(host="127.0.0.1", port=port, admin_password=SecretStr("x"))
        )
        impatient_factory(client)
        with pytest.raises((ProtocolError, ServerUnreachableError)):
            await client.query()
        await client.close()


async def test_satisfactory_an_answer_that_is_too_long(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(protocol, "MAX_ANSWER_BYTES", 1000)
    async with SatisfactorySimulator(
        password=PASSWORD, sessions=tuple("S" * 50 + str(n) for n in range(40))
    ) as s:
        client = factory(s)
        with pytest.raises(ProtocolError, match="too long"):
            await client.list_maps()
        await client.close()


async def test_satisfactory_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    async with SatisfactorySimulator(password=PASSWORD, name="My\nFactory") as server:
        monkeypatch.setattr(satisfactory, "PORT", server.port)
        found = await SatisfactoryAdapter.discover(HERE, 0.3)
        assert [(item.host, item.port, item.adapter_id) for item in found] == [
            ("127.0.0.1", server.port, "satisfactory")
        ]
        assert "\n" not in (found[0].name or "")
        server.raw_query = b"\xd5\xf6\x01\x01garbage"
        assert await SatisfactoryAdapter.discover(HERE, 0.2) == []
        server.raw_query = None
        server.query = False
        assert await SatisfactoryAdapter.discover(HERE, 0.2) == []


# --- Eco: the contract and the status -------------------------------------------------------


async def test_eco_contract() -> None:
    async with eco_server() as server:
        await check_adapter(eco(server, restarts=True))
        assert server.stops == 1
        assert server.messages[0] == "hello"
        assert server.messages[1] == 'a "quote"; quit // $x % \\ | aeoeue EUR'
        assert len(server.messages) == 3


async def test_eco_status_needs_no_password() -> None:
    async with eco_server() as server:
        client = eco(server, "wrong")
        status = await client.query()
        assert (status.name, status.players, status.max_players) == ("My Eco Server", 2, 0)
        assert status.password_protected is False
        assert status.details == {
            "Version": "0.12.0.2",
            "Day in the game": "4",
            "Days until the meteor": "20",
        }
        assert server.connections == 0
        server.info.update({"HasMeteor": False, "DaysRunning": -3, "HasPassword": "yes"})
        status = await client.query()
        assert status.details == {"Version": "0.12.0.2", "Day in the game": "1"}
        assert status.password_protected is None
        await client.close()


async def test_eco_a_wrong_password_is_sent_only_once() -> None:
    async with eco_server() as server:
        client = eco(server, "wrong")
        for _ in range(3):
            with pytest.raises(AuthenticationError):
                await client.list_maps()
        await client.close()
        assert server.bad_passwords == 1
        assert server.connections == 1


async def test_eco_a_server_that_is_off() -> None:
    server = eco_server()
    await server.start()
    await server.stop()
    client = eco(server)
    with pytest.raises(ServerUnreachableError):
        await client.query()
    with pytest.raises(ServerUnreachableError):
        await client.list_maps()
    await client.close()


# --- Eco: players ----------------------------------------------------------------------------


async def test_eco_players_that_cannot_be_named_to_the_server() -> None:
    names = (
        "Anna",
        "Bernd B",
        "a,b",
        "12345",
        "?",
        "Jürgen",
        "Eve",
        "eve",
        "x",
        "-",
        ".",
        "a" * 65,
    )
    async with EcoSimulator(password=PASSWORD, players=names) as server:
        client = eco(server)
        players = await client.list_players()
        assert [(player.name, player.can_kick, player.can_ban) for player in players] == [
            ("Anna", True, True),
            ("Bernd B", True, True),
            ("a,b", False, False),
            ("12345", False, False),
            ("?", False, False),
            ("Jürgen", False, False),
            ("Eve", False, False),  # the server cannot tell them apart
            ("eve", False, False),
            ("x", True, True),
            ("-", True, True),
            (".", True, True),
            ("a" * 65, False, False),
        ]
        assert len({player.id for player in players}) == len(players)
        for player in players:
            if not player.can_kick:
                with pytest.raises(CommandRejectedError, match="cannot be sent"):
                    await client.kick(player)
                with pytest.raises(CommandRejectedError, match="cannot be sent"):
                    await client.ban(player)
        assert count(server, "manage kick") == count(server, "manage ban") == 0
        await client.close()


async def test_eco_names_of_the_web_page_that_are_no_names() -> None:
    async with eco_server() as server:
        client = eco(server)
        server.info["OnlinePlayersNames"] = ["Anna", None, 5, ["x"], "Bernd"]
        assert [player.name for player in await client.list_players()] == ["Anna", "Bernd"]
        for bad in ("Anna", 5, None, {"a": 1}):
            server.info["OnlinePlayersNames"] = bad
            with pytest.raises(ProtocolError):
                await client.list_players()
        server.info["OnlinePlayersNames"] = ["x"] * 1001
        with pytest.raises(ProtocolError):
            await client.list_players()
        await client.close()


async def test_eco_kick_and_ban() -> None:
    async with eco_server() as server:
        client = eco(server)
        anna, bernd = await client.list_players()
        await client.kick(anna, "too, loud <b>")
        assert server.kicked == {"Anna": "too loud b"}
        assert server.commands[-1] == "manage kick Anna,too loud b"
        await client.ban(bernd, "ä,cheating")
        assert server.banned == {"Bernd B": "aecheating"}
        assert server.players == {}
        await client.close()
        assert server.stops == 0


async def test_eco_kick_and_ban_without_a_reason() -> None:
    async with eco_server() as server:
        client = eco(server)
        anna, bernd = await client.list_players()
        await client.kick(anna, " ?, ")
        await client.ban(bernd)
        assert server.commands[-2:] == ["manage kick Anna", "manage ban Bernd B"]
        await client.close()


async def test_eco_kick_and_ban_of_somebody_who_left() -> None:
    async with EcoSimulator(password=PASSWORD, players=("Anna", "Bernd"), citizens=("Anna",)) as s:
        client = eco(s)
        anna, bernd = await client.list_players()
        del s.players["Anna"]
        del s.players["Bernd"]
        with pytest.raises(CommandRejectedError, match="Anna"):
            await client.kick(anna)  # "Anna is not online."
        with pytest.raises(CommandRejectedError, match="Bernd"):
            await client.kick(bernd)  # "Couldn't find any entry matching: Bernd"
        with pytest.raises(CommandRejectedError):
            await client.ban(bernd)
        assert s.kicked == {}
        await client.close()


async def test_eco_a_name_cannot_make_the_answer_look_like_success() -> None:
    async with EcoSimulator(password=PASSWORD, players=("You have kicked",)) as server:
        client = eco(server)
        (player,) = await client.list_players()
        server.players.clear()  # the player has left meanwhile
        with pytest.raises(CommandRejectedError):
            await client.kick(player)
        await client.close()


async def test_eco_the_names_of_the_players_are_found_without_their_case() -> None:
    async with eco_server() as server:
        client = eco(server)
        await client.kick(Player(id="aNNa", name="Anna"))
        assert list(server.players) == ["Bernd B"]
        await client.close()


# --- Eco: announcements -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("message", "sent"),
    [
        ("hello", "hello"),
        (",,hello", "hello"),
        (" , ,hello", "hello"),
        ("<b>hello</b>", "(b)hello(/b)"),
        ("Grüße, Ärger ß €", "Gruesse, Aerger ss EUR"),
        ("a, b,c", "a, b,c"),
        ("  a   b  ", "a b"),
        ("?a", "?a"),
        ("ñ text", "n text"),
    ],
)
async def test_eco_announcements(message: str, sent: str) -> None:
    async with eco_server() as server:
        client = eco(server)
        await client.say(message)
        assert server.messages == [sent]
        await client.close()


@pytest.mark.parametrize("message", ["?", "???", "", "   ", "日本語", ", ?"])
async def test_eco_announcements_that_say_nothing(message: str) -> None:
    async with eco_server() as server:
        client = eco(server)
        with pytest.raises(CommandRejectedError):
            await client.say(message)
        assert server.commands == []
        await client.close()


async def test_eco_an_announcement_cannot_become_a_second_command() -> None:
    async with eco_server() as server:
        client = eco(server)
        with pytest.raises(CommandRejectedError):
            await client.say("hello\x00manage kick Anna")
        await client.say("hello\nmanage kick Anna")
        await client.say("hello; manage kick Anna, x")
        assert server.messages == ["hello manage kick Anna", "hello; manage kick Anna, x"]
        assert server.kicked == {}
        assert len(server.players) == 2
        await client.close()


async def test_eco_the_simulator_loses_a_message_behind_an_empty_argument() -> None:
    async with eco_server() as server:
        rcon = SourceRcon("127.0.0.1", server.rcon_port, PASSWORD, single_packet_answers=True)
        assert await rcon.execute("manage announce ,hello") == ""
        assert await rcon.execute("/manage announce a,b") == ""
        assert (await rcon.execute("manage announce ?")).startswith("announce text")
        assert server.messages == ["a,b"]
        await rcon.close()


# --- Eco: the console ---------------------------------------------------------------------


async def test_eco_the_console() -> None:
    async with EcoSimulator(password=PASSWORD, players=("Jürgen", "Anna")) as server:
        client = eco(server)
        assert (await client.console("/help")).startswith("Admin commands:")
        assert await client.console("manage players") == "Online: J?rgen, Anna\n"
        assert (
            await client.console("xyz 1")
            == "Unknown command: 'xyz'. Type /? for a list of commands.\n"
        )
        assert await client.console("manage announce Grüße") == ""
        assert server.seen[-1] == "manage announce Gr??e"
        assert server.messages == ["Gr??e"]
        await client.close()


@pytest.mark.parametrize(
    "line",
    [
        "manage maintenance x",
        "/manage maintenance x",
        " MANAGE   MAINTENANCE",
        "/maintenance",
        "maintenance",
    ],
)
async def test_eco_the_console_does_not_end_the_server(line: str) -> None:
    async with eco_server() as server:
        client = eco(server)
        with pytest.raises(CommandRejectedError):
            await client.console(line)
        await client.close()
        assert server.commands == []
        assert server.maintenance is None


async def test_eco_an_answer_that_is_too_long_is_explained() -> None:
    async with eco_server() as server:
        client = eco(server)
        with pytest.raises(CommandRejectedError, match="4096"):
            await client.console("helpful")
        assert (await client.console("manage players")).startswith("Online:")
        with pytest.raises(CommandRejectedError, match="4096"):
            await client.console("/HELPFUL")
        assert count(server, "helpful") >= 1
        await client.close()


async def test_eco_an_answer_that_is_too_long_was_carried_out_once() -> None:
    async with eco_server() as server:
        client = eco(server)
        with pytest.raises(CommandRejectedError, match="4096"):
            await client.console("helpful")
        assert count(server, "helpful") == 1
        await client.close()


async def test_eco_the_console_of_a_server_that_is_gone() -> None:
    async with eco_server() as server:
        client = eco(server)
        await server.stop()
        with pytest.raises(ServerUnreachableError):
            await client.console("help")
        await client.close()


async def test_eco_answers_at_the_limit() -> None:
    async with eco_server() as server:
        texts = {"a": "x" * (4096 - 14), "b": "x" * (4096 - 13), "c": ""}
        server.players.clear()
        rcon = SourceRcon("127.0.0.1", server.rcon_port, PASSWORD, single_packet_answers=True)
        original = server._answer
        server._answer = lambda text: texts.get(text, original(text))  # type: ignore[method-assign]
        assert await rcon.execute("a") == texts["a"]
        assert await rcon.execute("c") == ""
        with pytest.raises(ServerUnreachableError):
            await rcon.execute("b")
        await rcon.close()


async def test_eco_no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    impatient_eco(monkeypatch)
    async with eco_server() as server:
        client = eco(server)

        def silent(command: str) -> str:
            raise NoAnswer

        monkeypatch.setattr(server, "run", silent)
        with pytest.raises(ServerUnreachableError):
            await client.list_maps()
        with pytest.raises(ServerUnreachableError):
            await client.console("help")
        with pytest.raises(ServerUnreachableError):
            await client.kick(Player(id="Anna", name="Anna"))
        await client.close()


async def test_eco_a_kept_connection_that_was_closed_is_opened_again() -> None:
    async with eco_server() as server:
        client = eco(server)
        await client.list_maps()
        server.hang_up()
        await asyncio.sleep(0.05)
        anna, _ = await client.list_players()
        await client.kick(anna, "bye")
        assert count(server, "manage kick") == 1
        assert server.connections == 2
        await client.close()


async def test_eco_the_command_list() -> None:
    async with eco_server() as server:
        found = await eco(server).list_commands()
        by_name = {item.name: item for item in found.commands}
        assert {"chat", "manage", "help", "helpful", "ban", "mute"} <= set(by_name)
        assert "maintenance" not in by_name
        assert by_name["manage"].arguments == "announce | ban | kick | players"
        assert by_name["manage"].description == "Shows commands for users administration."
        assert by_name["chat"].arguments == "mute"
        assert by_name["ban"].arguments.startswith("text nameOrID(optional)")
        assert "helpful" not in server.commands  # it would close the connection
        assert "manage maintenance" not in server.commands


def test_eco_parse_commands_with_odd_input() -> None:
    assert parse_commands("") == []
    assert parse_commands("Admin commands:\nno command here\n/ -- x\n/UPPER -- x") == []
    found = parse_commands("/a -- x\r\n/b (/c) text -- y\r\n")
    assert [(item.name, item.short, item.arguments) for item in found] == [
        ("a", "", ""),
        ("b", "c", "text"),
    ]
    assert [item.name for item in parse_commands("kick x -- y\n/manage -- z")] == ["kick", "manage"]
    assert len(parse_commands("\n".join(f"/c{'x' * 3} -- y" for _ in range(3)))) == 3
    assert parse_commands("/a " + "x" * 401 + " -- y") == []
    (long_short,) = parse_commands("/a (/" + "x" * 41 + ") t -- y")
    assert long_short.short == ""  # too long for a short name: part of the arguments


# --- Eco: restart -----------------------------------------------------------------------


@pytest.mark.parametrize("hours", [0, 2, -2])
async def test_eco_restart_takes_the_time_of_the_servers_clock(hours: int) -> None:
    async with eco_server() as server:
        server.clock_offset = timedelta(hours=hours)
        client = eco(server, restarts=True)
        await client.restart(RestartMode.HARD)
        assert server.maintenance is not None
        when, message, reason = server.maintenance
        assert abs((when - server.now()).total_seconds() - 10) < 5
        assert (message, reason) == ("The server restarts", "Restart")
        assert server.stops == 1
        assert server.commands[0] == "manage players"
        await client.close()


async def test_eco_restart_without_a_usable_date_uses_the_local_clock() -> None:
    async with eco_server() as server:
        server.date = "yesterday, about noon"
        client = eco(server, restarts=True)
        await client.restart(RestartMode.HARD)
        assert server.maintenance is not None
        assert abs((server.maintenance[0] - datetime.now(UTC)).total_seconds() - 10) < 5
        await client.close()


async def test_eco_restart_needs_to_be_switched_on() -> None:
    async with eco_server() as server:
        client = eco(server)
        with pytest.raises(CommandRejectedError):
            await client.restart(RestartMode.HARD)
        await client.close()
        assert server.commands == []


async def test_eco_restart_is_refused_by_the_server() -> None:
    async with eco_server() as server:
        client = eco(server, restarts=True)
        server.maintenance = (datetime.now(UTC) + timedelta(hours=1), "x", "Shutdown")
        with pytest.raises(CommandRejectedError, match="already scheduled"):
            await client.restart(RestartMode.HARD)
        server.maintenance = None
        server.clock_offset = timedelta(0)
        rcon = SourceRcon("127.0.0.1", server.rcon_port, PASSWORD, single_packet_answers=True)
        past = f"{datetime.now(UTC) - timedelta(hours=1):%Y-%m-%dT%H:%M:%SZ}"
        assert (
            await rcon.execute(f"manage maintenance {past},m,Restart")
            == "Maintenance cannot be in the past.\n"
        )
        future = f"{datetime.now(UTC) + timedelta(hours=1):%Y-%m-%dT%H:%M:%SZ}"
        answer = await rcon.execute(f"manage maintenance {future},m,Explode")
        assert (
            answer == "Invalid maintenance reason: Explode. "
            "Valid options are [Shutdown, Restart, Update]\n"
        )
        assert server.maintenance is None
        await rcon.close()
        await client.close()


async def test_eco_restart_only_with_a_working_console() -> None:
    async with eco_server() as server:
        client = eco(server, "wrong", restarts=True)
        with pytest.raises(AuthenticationError):
            await client.restart(RestartMode.HARD)
        assert server.maintenance is None
        await client.close()


# --- Eco: garbage -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [b"", b"<html>", b"null", b"[]", b'{"Description": "x"}', b"\xff\xfe", b"{" * 100_000],
)
async def test_eco_garbage_from_the_web_server(body: bytes) -> None:
    async with eco_server() as server:
        server.raw_info = body
        client = eco(server)
        with pytest.raises(ProtocolError):
            await client.query()
        with pytest.raises(ProtocolError):
            await client.list_players()
        with pytest.raises(ProtocolError):
            await read_eco_info("127.0.0.1", server.port)
        await client.close()


async def test_eco_a_web_server_that_sends_too_much() -> None:
    async with eco_server() as server:
        server.raw_info = b" " * (1024 * 1024 + 10)
        with pytest.raises(ProtocolError, match="too long"):
            await read_eco_info("127.0.0.1", server.port)


async def test_eco_the_answers_of_rcon_that_are_no_lists() -> None:
    async with eco_server() as server:
        client = eco(server)
        monkey = pytest.MonkeyPatch()
        monkey.setattr(server, "_answer", lambda text: "garbage")
        with pytest.raises(ProtocolError):
            await client.list_maps()
        with pytest.raises(CommandRejectedError):
            await client.kick(Player(id="Anna", name="Anna"))
        assert await client.list_commands() is not None
        monkey.undo()
        await client.close()


async def test_eco_garbage_on_the_rcon_port(monkeypatch: pytest.MonkeyPatch) -> None:
    impatient_eco(monkeypatch)
    for junk in (b"\xff" * 100, b"\x10\x00\x00\x00" + b"x" * 16, b"\x01\x00\x00\x00\x00"):
        async with raw_server(junk) as port, eco_server() as server:
            client = EcoAdapter(
                EcoConnection(
                    host="127.0.0.1",
                    port=server.port,
                    rcon_port=port,
                    rcon_password=SecretStr("x"),
                )
            )
            with pytest.raises((ProtocolError, ServerUnreachableError)):
                await client.list_maps()
            with pytest.raises((ProtocolError, ServerUnreachableError)):
                await client.console("help")
            await client.close()


async def test_eco_the_date_of_the_server_is_not_needed() -> None:
    async with eco_server() as server:
        data, clock = await read_eco_info("127.0.0.1", server.port)
        assert data["OnlinePlayers"] == 2
        assert clock is not None
        assert abs((clock - datetime.now(UTC)).total_seconds()) < 5
        server.date = "garbage"
        assert (await read_eco_info("127.0.0.1", server.port))[1] is None
        assert json.loads(json.dumps(data))["Description"] == "My Eco Server"


def test_the_capabilities_are_the_documented_ones() -> None:
    assert Capability.DISCOVER in SevenDaysAdapter.capabilities
    assert Capability.DISCOVER in SatisfactoryAdapter.capabilities
    assert Capability.DISCOVER not in EcoAdapter.capabilities
    assert Capability.MAP_CHANGE in SatisfactoryAdapter.capabilities
    assert Capability.MAP_CHANGE not in EcoAdapter.capabilities
