"""The Front: the adapter, the service port and the Steam query (docs/games/survival.md)."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Awaitable, Callable
from ipaddress import IPv4Network

import pytest

from lanpilot.core.adapters import (
    CommandRejectedError,
    DiscoveredServer,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.core.commands import clean_commands
from lanpilot.core.transports.thefront import MAX_ANSWER_BYTES, FrontConsole
from lanpilot.games.survival import thefront
from lanpilot.games.survival.thefront import (
    FrontAdapter,
    FrontConnection,
    parse_counts,
)
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.own_rcon import FRONT_END, FRONT_GREETING, FrontSimulator
from lanpilot.testing.survival import ArkSimulator

HERE = [IPv4Network("127.0.0.1/32")]
PLAYERS = {"Anna": "76561197960265729", "Bernd": "76561197960265730"}
MARKER = "exec lanpilot-end"


def make(**kwargs: object) -> FrontSimulator:
    return FrontSimulator(players=PLAYERS, **kwargs)  # type: ignore[arg-type]


def free_port() -> int:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        return int(free.getsockname()[1])


def adapter(
    server: FrontSimulator,
    *,
    restarts: bool = False,
    port: int | None = None,
    service_port: int | None = None,
) -> FrontAdapter:
    return FrontAdapter(
        FrontConnection(
            host="127.0.0.1",
            port=port or server.port,
            service_port=service_port or server.service_port,
            restarts_itself=restarts,
        )
    )


def sent(server: FrontSimulator) -> list[str]:
    """What the server was told, without the end marker of the client."""
    return [line for line in server.commands if line != MARKER]


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(thefront, "QUERY_TIMEOUT_SECONDS", 0.3)


def patience(client: FrontAdapter, monkeypatch: pytest.MonkeyPatch, seconds: float = 0.3) -> None:
    monkeypatch.setattr(client._console, "_seconds", seconds)


# --- contract -------------------------------------------------------------------------------


async def test_the_contract() -> None:
    async with make() as server:
        client = adapter(server, restarts=True)
        await check_adapter(client)
        assert server.stops >= 1


def test_it_is_registered() -> None:
    assert load_registry().get("thefront") is FrontAdapter


async def test_the_command_list_is_clean() -> None:
    async with make() as server:
        found = await adapter(server).list_commands()
    assert len(found.commands) > 1
    assert clean_commands(found).commands and len(clean_commands(found).commands) == len(
        found.commands
    )
    assert "shutdown" not in [item.name for item in found.commands]


# --- status ---------------------------------------------------------------------------------


async def test_the_status_from_both_sources() -> None:
    async with make(name="Front LAN") as server:
        status = await adapter(server).query()
    assert status.name == "Front LAN"
    assert status.game_type == "PVP"
    assert status.password_protected is True
    assert (status.players, status.max_players) == (2, 8)
    assert status.details == {}


async def test_the_steam_query_alone_does_not_know_the_places() -> None:
    async with make(name="Front LAN") as server:
        status = await adapter(server, service_port=free_port()).query()
    assert (status.name, status.players, status.max_players) == ("Front LAN", 2, 0)
    assert status.game_type == "PVP"


async def test_the_service_port_alone_has_no_name() -> None:
    async with make(steam=False) as server:
        status = await adapter(server).query()
    assert (status.name, status.players, status.max_players) == ("The Front", 2, 8)
    assert status.game_type is None and status.password_protected is None


async def test_nothing_answering_is_unreachable() -> None:
    async with make(steam=False) as server:
        client = adapter(server, service_port=free_port())
        with pytest.raises(ServerUnreachableError):
            await client.query()


async def test_waiting_players_are_shown() -> None:
    async with make() as server:
        server.queue_size = 3
        assert (await adapter(server).query()).details == {"Waiting": "3"}


async def test_a_changed_number_of_places_is_shown() -> None:
    async with make() as server:
        client = adapter(server)
        assert await client.console("queue setmaxplayer 5") == "ok"
        assert (await client.query()).max_players == 5


async def test_a_silent_steam_query_is_asked_again_after_the_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with make(steam=False) as server:
        client = adapter(server)
        for _ in range(3):
            assert (await client.query()).max_players == 8
        assert server.queries == 1
        monkeypatch.setattr(thefront, "QUERY_PAUSE_SECONDS", 0.0)
        client._rules_from = 0.0
        await client.query()
        assert server.queries == 2


async def test_a_silent_service_port_is_asked_again_after_the_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with make() as server:
        client = adapter(server)
        patience(client, monkeypatch, 0.1)
        server.dead = True
        for _ in range(3):
            status = await client.query()
            assert (status.players, status.max_players) == (2, 0)
        assert server.connections == 1
        server.restart_process()
        client._counts_from = 0.0
        assert (await client.query()).max_players == 8
        assert server.connections == 2


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "invalid command",
        "garbage",
        "max player=8",
        "game players=1",
        "max player=x, game players=y",
    ],
)
async def test_odd_queue_answers(answer: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async with make() as server:
        monkeypatch.setattr(server, "_queue", lambda arguments: answer)
        with pytest.raises(ProtocolError):
            parse_counts(answer)
        # The Steam query still says who plays; without it nothing is known.
        assert (await adapter(server).query()).max_players == 0
        server.steam = False
        with pytest.raises(ProtocolError):
            await adapter(server).query()


async def test_a_queue_answer_with_extra_words_is_read() -> None:
    counts = parse_counts("max player=8, something new=3, game players=2, gm num=0, odd=a")
    assert (counts["max player"], counts["game players"]) == (8, 2)


@pytest.mark.parametrize("cut", [8, 11, 25, 60])
async def test_truncated_rules_are_ignored(cut: int, monkeypatch: pytest.MonkeyPatch) -> None:
    async with make() as server:
        whole = server.rules_answer()
        monkeypatch.setattr(server, "rules_answer", lambda: whole[:cut])
        status = await adapter(server).query()
    assert (status.name, status.game_type, status.password_protected) == ("The Front", None, None)
    assert (status.players, status.max_players) == (2, 8)


async def test_odd_rules() -> None:
    async with make() as server:
        server.rule_changes = {"ServerName_s": "  \x01 ", "FServerInfoData_HasPWD_b": "false"}
        status = await adapter(server).query()
        assert (status.name, status.password_protected) == ("The Front", False)
        server.rule_changes = {"GameMode_s": "", "FServerInfoData_HasPWD_b": "maybe"}
        status = await adapter(server).query()
        assert (status.game_type, status.password_protected) == (None, False)


# --- maps and restart -----------------------------------------------------------------------


async def test_the_one_world_is_listed() -> None:
    async with make() as server:
        assert [item.key for item in await adapter(server).list_maps()] == ["world"]


async def test_the_map_list_needs_the_service_port() -> None:
    async with make() as server:
        with pytest.raises(ServerUnreachableError):
            await adapter(server, service_port=free_port()).list_maps()


async def test_a_restart_needs_to_be_switched_on() -> None:
    async with make() as server:
        with pytest.raises(CommandRejectedError):
            await adapter(server).restart(RestartMode.HARD)
        assert server.commands == [] and server.stops == 0


@pytest.mark.parametrize("acknowledges", [True, False])
async def test_a_restart_sends_shutdown_once(acknowledges: bool) -> None:
    async with make() as server:
        server.acknowledges = acknowledges
        server.max_players = 3
        client = adapter(server, restarts=True)
        await client.restart(RestartMode.HARD)
        assert sent(server).count("shutdown") == 1 and server.stops == 1
        assert server.saves == 1
        # Back at once, with the first settings.
        assert (await client.query()).max_players == 8


# --- console --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "answer"),
    [
        (
            "queue",
            "max player=8, queue threshold=8, max queue=50, queue size=0, reserved=0, "
            "lobby player=0, travel players=0, game players=2, gm num=0",
        ),
        (
            "QUEUE",
            "max player=8, queue threshold=8, max queue=50, queue size=0, reserved=0, "
            "lobby player=0, travel players=0, game players=2, gm num=0",
        ),
        ("stat player", "2"),
        ("stat  resource", "1340"),
        ("?stat npc", "0"),
        ('"stat" "vehicle"', "0"),
        ("save", "save complete"),
        ("acct state 76561197960265729", "unknown"),
        ("acct kick 76561197960265729", "ok"),
        ("stat", "err: need args"),
        ("exec foo bar", "foo bar  failed!"),
        ("frobnicate", "unsupport command"),
        ("queue setmaxplayer 5", "ok"),
        ("queue foo 3", "invalid command"),
        ("queue setmaxplayer", "invalid command"),
        ("queue setmaxplayer x", "invalid command"),
    ],
)
async def test_console_answers(command: str, answer: str) -> None:
    async with make() as server:
        assert await adapter(server).console(command) == answer


@pytest.mark.parametrize("command", ["stat foo", "acct", "acct foo 1"])
async def test_a_command_without_answer_is_rejected_and_the_next_one_works(command: str) -> None:
    async with make() as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError, match="did not answer"):
            await client.console(command)
        assert await client.console("save") == "save complete"


@pytest.mark.parametrize(
    "command",
    [
        "shutdown",
        "SHUTDOWN now",
        "?shutdown",
        '"shutdown"',
        "shutdown?",
        "  Shutdown\t",
        "exec exit",
        'exec  "QUIT"',
        "exec servertravel x",
        "EXEC ?ServerTravel",
    ],
)
async def test_the_console_does_not_end_the_server(command: str) -> None:
    async with make() as server:
        with pytest.raises(CommandRejectedError):
            await adapter(server).console(command)
        assert server.connections == 0 and server.commands == [] and server.stops == 0


@pytest.mark.parametrize(
    "command",
    [
        "queuë",
        "stat\u00a0player",
        "stat\tplayer",
        "x" * 201,
        "",
        "   ",
        "queue\nsave",
        "save\r\nsave",
        "a\x00b",
    ],
)
async def test_odd_console_lines_are_refused_and_nothing_is_sent(command: str) -> None:
    async with make() as server:
        with pytest.raises(CommandRejectedError):
            await adapter(server).console(command)
        assert server.connections == 0 and server.commands == []


async def test_a_command_of_the_longest_size_is_sent() -> None:
    async with make() as server:
        assert await adapter(server).console("exec " + "x" * 195) == "x" * 195 + "  failed!"


# --- transport ------------------------------------------------------------------------------


async def test_every_command_gets_its_own_connection() -> None:
    async with make() as server:
        console = FrontConsole("127.0.0.1", server.service_port, seconds=1.0)
        first = await console.execute("save")
        # The connection is closed: another client is greeted at once.
        reader, writer = await asyncio.open_connection("127.0.0.1", server.service_port)
        try:
            greeting = await asyncio.wait_for(reader.readuntil(FRONT_END), 1.0)
        finally:
            writer.close()
        assert (first, greeting) == ("save complete", FRONT_GREETING)
        results = await asyncio.gather(*(console.execute("stat player") for _ in range(4)))
        assert results == ["2"] * 4
        assert server.connections == 6


async def test_a_connection_held_by_somebody_else_is_unreachable() -> None:
    async with make() as server:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.service_port)
        try:
            assert await reader.readuntil(FRONT_END) == FRONT_GREETING
            console = FrontConsole("127.0.0.1", server.service_port, seconds=0.3)
            with pytest.raises(ServerUnreachableError, match="another program"):
                await console.execute("save")
            assert server.commands == []
        finally:
            writer.close()
        # Free again: the next try works, and nothing of the first one was run.
        assert await FrontConsole("127.0.0.1", server.service_port, seconds=1.0).execute("save")


async def test_a_dead_service_port_is_unreachable() -> None:
    async with make() as server:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.service_port)
        await reader.readuntil(FRONT_END)
        writer.write(b"x" * 1001 + b"\n")
        await writer.drain()
        assert await reader.read() == b""  # the server hung up
        assert server.dead
        console = FrontConsole("127.0.0.1", server.service_port, seconds=0.2)
        with pytest.raises(ServerUnreachableError, match="another program"):
            await console.execute("save")
        server.restart_process()
        assert await console.execute("save") == "save complete"


async def test_nothing_listening_is_unreachable() -> None:
    console = FrontConsole("127.0.0.1", free_port(), seconds=0.3)
    with pytest.raises(ServerUnreachableError):
        await console.execute("save")
    with pytest.raises(ServerUnreachableError):
        await console.finish("shutdown")


async def serve_raw(
    behaviour: Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]],
) -> tuple[asyncio.Server, int]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await behaviour(reader, writer)
        except ConnectionError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, int(server.sockets[0].getsockname()[1])


async def test_a_wrong_greeting_is_a_protocol_error() -> None:
    async def behave(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"Hello there" + FRONT_END)
        await writer.drain()
        await reader.read()

    server, port = await serve_raw(behave)
    async with server:
        with pytest.raises(ProtocolError):
            await FrontConsole("127.0.0.1", port, seconds=0.5).execute("save")


async def test_an_endless_answer_without_end_is_bounded() -> None:
    async def behave(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(FRONT_GREETING)
        await reader.readline()
        for _ in range(100):
            writer.write(b"a" * 20_000)
            await writer.drain()

    server, port = await serve_raw(behave)
    async with server:
        with pytest.raises(ProtocolError):
            await FrontConsole("127.0.0.1", port, seconds=2.0).execute("save")


async def test_endless_answers_each_with_an_end_are_bounded() -> None:
    async def behave(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(FRONT_GREETING)
        await reader.readline()
        for _ in range(MAX_ANSWER_BYTES // 1000 + 50):
            writer.write(b"a" * 1000 + FRONT_END)
            await writer.drain()

    server, port = await serve_raw(behave)
    async with server:
        with pytest.raises(ProtocolError):
            await FrontConsole("127.0.0.1", port, seconds=2.0).execute("save")


@pytest.mark.parametrize("greet", [False, True])
async def test_a_connection_closed_in_the_middle_is_unreachable(greet: bool) -> None:
    async def behave(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if greet:
            writer.write(FRONT_GREETING)
            await reader.readline()
            writer.write(b"half an answ")
            await writer.drain()

    server, port = await serve_raw(behave)
    async with server:
        with pytest.raises(ServerUnreachableError):
            await FrontConsole("127.0.0.1", port, seconds=1.0).execute("save")


async def test_a_server_that_never_closes_after_shutdown_is_unreachable() -> None:
    async def behave(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(FRONT_GREETING)
        await reader.readline()
        await asyncio.sleep(2)

    server, port = await serve_raw(behave)
    async with server:
        with pytest.raises(ServerUnreachableError):
            await FrontConsole("127.0.0.1", port, seconds=0.3).finish("shutdown")


# --- LAN scan -------------------------------------------------------------------------------


async def test_the_scan_names_the_server_by_its_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    async with make(name="Front LAN") as server:
        monkeypatch.setattr(thefront, "QUERY_PORT", server.port)
        found = await FrontAdapter.discover(HERE, 0.2)
    assert found == [DiscoveredServer("thefront", "127.0.0.1", server.port, "Front LAN")]


async def test_the_scan_ignores_another_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    async with ArkSimulator() as other:
        monkeypatch.setattr(thefront, "QUERY_PORT", other.port)
        assert await FrontAdapter.discover(HERE, 0.2) == []
