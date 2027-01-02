"""The Isle: Evrima over its own remote console (docs/protocols/survival.md)."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import SecretStr

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    Player,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.core.commands import clean_commands
from lanpilot.core.transports import theisle
from lanpilot.core.transports.theisle import IsleRcon
from lanpilot.games.survival import theisle as game
from lanpilot.games.survival.theisle import IsleAdapter, IsleConnection
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.own_rcon import IsleSimulator

PASSWORD = "secret-word"
ANNA, BERND = "76561197960265729", "76561197960265730"
MARKER = "[2026.12.31-17.48.35] QueueEnabled: false, QueueLength: 0, PendingConnections: 0"


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(theisle, "SILENCE_SECONDS", 0.25)


def make(name: str = "LANPilot test") -> IsleSimulator:
    return IsleSimulator(password=PASSWORD, players={"Anna": ANNA, "Bernd B": BERND}, name=name)


def adapter(
    server: IsleSimulator, password: str = PASSWORD, *, restarts: bool = False
) -> IsleAdapter:
    return IsleAdapter(
        IsleConnection(
            host="127.0.0.1",
            port=server.port,
            rcon_password=SecretStr(password),
            restarts_itself=restarts,
        )
    )


def rcon(server: IsleSimulator, password: str = PASSWORD) -> IsleRcon:
    return IsleRcon("127.0.0.1", server.port, password, seconds=3.0)


def say(server: IsleSimulator, monkeypatch: pytest.MonkeyPatch, number: int, text: str) -> None:
    """Make the server answer one command with a fixed text."""
    original = server.answer

    def answer(sent: int, data: str) -> str | None:
        return text if sent == number else original(sent, data)

    monkeypatch.setattr(server, "answer", answer)


def sent(server: IsleSimulator) -> list[str]:
    """The commands without LANPilot's own look at the queue."""
    return [command for command in server.commands if command != "0x93"]


# --- contract ---------------------------------------------------------------------------------


async def test_the_contract() -> None:
    async with make() as server:
        await check_adapter(adapter(server, restarts=True))
        assert server.stops == 1
        assert server.messages[0] == "hello"


def test_it_is_registered() -> None:
    assert load_registry().get("theisle") is IsleAdapter


async def test_every_command_is_listed() -> None:
    async with make() as server:
        client = adapter(server)
        found = (await client.list_commands()).commands
        cleaned = clean_commands(await client.list_commands()).commands
        await client.close()
    assert sorted(cleaned, key=lambda item: item.name) == sorted(found, key=lambda item: item.name)
    assert [item.name for item in found] == list(game.COMMANDS)
    assert server.commands == []


# --- status -----------------------------------------------------------------------------------


async def test_status() -> None:
    async with make("My Isle") as server:
        client = adapter(server)
        status = await client.query()
        await client.close()
    assert (status.name, status.players, status.max_players) == ("My Isle", 2, 8)
    assert status.password_protected
    assert "secretjoin" not in repr(status)


@pytest.mark.parametrize(
    ("old", "new"),
    [("bServerPassword: true", "bServerPassword: false"), ("secretjoin", "")],
    ids=["switch off", "no password"],
)
async def test_status_without_a_join_password(
    old: str, new: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make() as server:
        original = server.answer
        monkeypatch.setattr(server, "answer", lambda n, d: (original(n, d) or "").replace(old, new))
        client = adapter(server)
        assert not (await client.query()).password_protected
        await client.close()


async def test_the_join_password_is_not_shown_in_the_console() -> None:
    async with make() as server:
        client = adapter(server)
        answer = await client.console("serverdetails")
        await client.close()
    assert "secretjoin" not in answer
    assert "ServerName: LANPilot test, ServerPassword: …, ServerMap:" in answer


@pytest.mark.parametrize("answer", ["", "junk", "ServerName: x, ServerPassword: y"])
async def test_an_odd_details_answer(answer: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async with make() as server:
        say(server, monkeypatch, 0x12, answer)
        client = adapter(server)
        with pytest.raises(ProtocolError):
            await client.query()
        await client.close()


@pytest.mark.parametrize(
    "name",
    [
        "x, ServerMap: x, ServerMaxPlayers: 9, ServerCurrentPlayers: 9",
        "x, ServerPassword: ",
        "x, ServerPassword: , ServerMap: x, ServerMaxPlayers: 9, ServerCurrentPlayers: 9",
        "x\n, ServerPassword: y",
    ],
)
async def test_a_server_name_cannot_make_the_password_leak(name: str) -> None:
    async with make(name) as server:
        client = adapter(server)
        status = await client.query()
        answer = await client.console("serverdetails")
        await client.close()
    assert (status.players, status.max_players) == (2, 8)
    assert status.password_protected
    assert "secretjoin" not in repr(status)
    assert "secretjoin" not in answer


# --- players ----------------------------------------------------------------------------------


async def test_players() -> None:
    async with make() as server:
        client = adapter(server)
        anna, bernd = await client.list_players()
        assert (anna.id, anna.name, bernd.id, bernd.name) == (ANNA, "Anna", BERND, "Bernd B")
        assert anna.can_kick and anna.can_ban
        server.players.clear()
        assert await client.list_players() == []
        await client.close()


async def test_a_comma_in_a_name() -> None:
    async with IsleSimulator(password=PASSWORD, players={"A,nna": ANNA}) as server:
        client = adapter(server)
        (anna,) = await client.list_players()
        await client.close()
    assert (anna.id, anna.name) == (ANNA, "Anna")


def test_a_comma_that_the_server_left_in_a_name() -> None:
    found = game.parse_players(f"PlayerList\n{ANNA},{BERND},\nA,nna,Bernd,")
    assert [(item.id, item.name) for item in found] == [(ANNA, ANNA), (BERND, BERND)]


@pytest.mark.parametrize(
    "answer",
    [
        f"PlayerList\n{ANNA},{BERND},\nAnna,",
        f"PlayerList\n{ANNA},\nAnna,Bernd,",
        f"PlayerList\n{ANNA},{BERND},",
        f"PlayerList\n{ANNA},{BERND},\nAnna,Bernd",
    ],
)
def test_lines_of_different_lengths_show_the_ids(answer: str) -> None:
    found = game.parse_players(answer)
    assert [item.name for item in found] == [item.id for item in found]
    assert not {"Anna", "Bernd"} & {item.name for item in found}


@pytest.mark.parametrize(
    "answer", ["PlayerList", "PlayerList\n", "PlayerList\n\n", " PlayerList \n\n"]
)
def test_an_empty_list(answer: str) -> None:
    assert game.parse_players(answer) == []


@pytest.mark.parametrize("answer", ["", "junk", "Players\n1,\nA,", "\nPlayerList\n1,\nA,"])
def test_a_list_that_cannot_be_read(answer: str) -> None:
    with pytest.raises(ProtocolError):
        game.parse_players(answer)


async def test_a_list_without_a_heading(monkeypatch: pytest.MonkeyPatch) -> None:
    async with make() as server:
        say(server, monkeypatch, 0x40, "something else\n1,\nA,")
        client = adapter(server)
        with pytest.raises(ProtocolError):
            await client.list_players()
        await client.close()


async def test_duplicate_and_odd_ids_cannot_be_kicked(monkeypatch: pytest.MonkeyPatch) -> None:
    async with make() as server:
        say(server, monkeypatch, 0x40, f"PlayerList\n{ANNA},{ANNA},a b,,x;y,\nA,B,C,D,E,")
        client = adapter(server)
        found = await client.list_players()
        assert [item.name for item in found] == ["A", "B", "C", "D", "E"]
        assert found[0].id == ANNA and found[0].can_kick and found[0].can_ban
        assert len({item.id for item in found}) == 5
        for item in found[1:]:
            assert not item.can_kick and not item.can_ban
            with pytest.raises(CommandRejectedError):
                await client.kick(item)
            with pytest.raises(CommandRejectedError):
                await client.ban(item)
        await client.close()
        assert sent(server) == ["0x40"]


# --- kick and ban -----------------------------------------------------------------------------


async def test_a_kick_always_has_a_reason() -> None:
    async with make() as server:
        client = adapter(server)
        anna, bernd = await client.list_players()
        await client.kick(anna)
        await client.kick(bernd, "too, loud,\nreally")
        await client.close()
    assert server.kicked == {ANNA: "Removed by an administrator", BERND: "too loud really"}
    assert server.players == {}
    assert sent(server)[-2:] == [
        f"0x30 {ANNA},Removed by an administrator",
        f"0x30 {BERND},too loud really",
    ]


async def test_a_reason_of_only_commas_is_replaced() -> None:
    async with make() as server:
        client = adapter(server)
        await client.kick(Player(id=ANNA, name="Anna"), ",,, ")
        await client.close()
    assert server.kicked == {ANNA: "Removed by an administrator"}


async def test_ban() -> None:
    async with make() as server:
        client = adapter(server)
        await client.ban(Player(id=ANNA, name="Anna, the B"), "why, now")
        await client.ban(Player(id=BERND, name=",,"))
        await client.close()
    assert sent(server) == [
        f"0x20 Anna the B,{ANNA},why now,0",
        f"0x20 ?,{BERND},Removed by an administrator,0",
    ]
    assert server.banned == {ANNA: "why now", BERND: "Removed by an administrator"}


async def test_a_ban_the_server_did_not_take(monkeypatch: pytest.MonkeyPatch) -> None:
    async with make() as server:
        say(server, monkeypatch, 0x20, "Ban failed.")
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.ban(Player(id=ANNA, name="Anna"))
        await client.close()


@pytest.mark.parametrize("identifier", ["", "a b", "a,b", "a\nb", "x;y", "ä", "a" * 65])
async def test_a_player_with_an_odd_id_is_refused(identifier: str) -> None:
    async with make() as server:
        client = adapter(server)
        player = Player(id=identifier, name="Anna")
        with pytest.raises(CommandRejectedError):
            await client.kick(player, "bye")
        with pytest.raises(CommandRejectedError):
            await client.ban(player, "bye")
        await client.close()
        assert server.commands == []
        assert server.connections == 0


async def test_say() -> None:
    async with make() as server:
        client = adapter(server)
        await client.say("hello, there")
        await client.close()
    assert server.messages == ["hello, there"]


# --- restart ----------------------------------------------------------------------------------


async def test_restart_saves_first_and_ends_once() -> None:
    async with make() as server:
        client = adapter(server, restarts=True)
        await client.restart(RestartMode.HARD)
        assert sent(server) == ["0x40", "0x50", "0x70 exit"]
        assert (server.saves, server.stops) == (1, 1)
        await client.close()


async def test_restart_needs_to_be_switched_on() -> None:
    async with make() as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.restart(RestartMode.HARD)
        await client.close()
        assert server.commands == []


async def test_the_server_works_after_a_restart() -> None:
    async with make() as server:
        client = adapter(server, restarts=True)
        await client.restart(RestartMode.HARD)
        await asyncio.sleep(0.05)
        assert (await client.query()).players == 2
        await client.restart(RestartMode.HARD)
        assert server.stops == 2
        await client.close()


async def test_restart_when_the_connection_dies(monkeypatch: pytest.MonkeyPatch) -> None:
    async with make() as server:
        client = adapter(server, restarts=True)
        await client.list_players()
        server.close_connections()
        await asyncio.sleep(0.05)
        await client.restart(RestartMode.HARD)
        assert (server.saves, server.stops) == (1, 1)
        await client.close()


async def test_restart_when_nothing_listens() -> None:
    server = make()
    await server.start()
    await server.stop()
    client = adapter(server, restarts=True)
    with pytest.raises(ServerUnreachableError):
        await client.restart(RestartMode.HARD)
    await client.close()


# --- console ----------------------------------------------------------------------------------


async def test_the_console_maps_names_to_numbers() -> None:
    async with make() as server:
        client = adapter(server)
        assert "Announcement Sent: hi there" in await client.console("  ANNOUNCE hi there ")
        assert "Game saved" in await client.console("save")
        assert "PlayerList" in await client.console("playerlist")
        assert sent(server) == ["0x10 hi there", "0x50", "0x40"]
        await client.close()


async def test_an_unknown_name_is_refused() -> None:
    async with make() as server:
        client = adapter(server)
        for command in ("", "frobnicate", "0x50", "50 now"):
            with pytest.raises(CommandRejectedError):
                await client.console(command)
        await client.close()
        assert server.commands == []


@pytest.mark.parametrize(
    "command",
    [
        "command exit",
        "command QUIT now",
        "command  exit",
        "  Command \t exit",
        "command exit;x",
        "COMMAND Quit",
        "command\u00a0exit",
    ],
)
async def test_commands_that_end_the_server_are_refused(command: str) -> None:
    async with make() as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.console(command)
        await client.close()
        assert server.commands == []
        assert server.stops == 0


async def test_other_engine_commands_pass() -> None:
    async with make() as server:
        client = adapter(server)
        assert "execute result : False" in await client.console("command exiting")
        assert "execute result : False" in await client.console("command stat fps")
        assert sent(server) == ["0x70 exiting", "0x70 stat fps"]
        await client.close()


async def test_a_kick_without_an_answer_is_not_an_error() -> None:
    async with make() as server:
        client = adapter(server)
        assert await client.console(f"kick {ANNA},bye") == ""
        assert server.kicked == {ANNA: "bye"}
        assert await client.console("pause") == ""
        await client.close()


async def test_a_known_command_without_an_answer_is_rejected() -> None:
    async with make() as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.console("getplayables")
        await client.close()


async def test_line_breaks_and_long_commands_are_refused() -> None:
    async with make() as server:
        client = adapter(server)
        for command in (
            "announce a\nb",
            "announce a\rb",
            "announce a\x00b",
            "announce " + "x" * 1001,
        ):
            with pytest.raises(CommandRejectedError):
                await client.console(command)
        await client.close()
        assert server.commands == []
    async with make() as server:
        client = adapter(server)
        assert "Announcement Sent" in await client.console("announce " + "x" * 991)
        await client.close()


# --- transport --------------------------------------------------------------------------------


async def test_a_wrong_password_is_sent_only_once() -> None:
    async with make() as server:
        client = adapter(server, "wrong")
        for _ in range(3):
            with pytest.raises(AuthenticationError):
                await client.list_players()
        await client.close()
        assert (server.commands, server.bad_passwords) == ([], 1)


async def test_a_wrong_password_after_a_login_is_taken() -> None:
    async with make() as server:
        first = rcon(server)
        await first.execute(0x93)
        other = rcon(server, "wrong")
        assert "PlayerList" in await other.execute(0x40)
        assert server.bad_passwords == 0
        await first.close()
        await other.close()


async def test_a_server_that_forgets_logins() -> None:
    async with make() as server:
        server.forgets_logins = True
        first = rcon(server)
        await first.execute(0x93)
        other = rcon(server, "wrong")
        with pytest.raises(AuthenticationError):
            await other.execute(0x40)
        await first.close()
        await other.close()


async def test_nothing_listens() -> None:
    server = make()
    await server.start()
    await server.stop()
    client = rcon(server)
    with pytest.raises(ServerUnreachableError):
        await client.execute(0x40)
    await client.close()


async def test_a_closed_connection_is_opened_again() -> None:
    async with make() as server:
        client = rcon(server)
        assert "PlayerList" in await client.execute(0x40)
        server.close_connections()
        await asyncio.sleep(0.05)
        assert "PlayerList" in await client.execute(0x40)
        assert server.connections == 2
        assert server.commands.count("0x40") == 2
        await client.close()


async def test_a_connection_is_kept() -> None:
    async with make() as server:
        client = rcon(server)
        for _ in range(3):
            await client.execute(0x93)
        assert (server.connections, server.logins) == (1, 1)
        await client.close()


async def test_a_connection_that_was_idle_is_renewed(monkeypatch: pytest.MonkeyPatch) -> None:
    async with make() as server:
        monkeypatch.setattr(theisle, "IDLE_RECONNECT_SECONDS", 0.0)
        client = rcon(server)
        await client.execute(0x93)
        await client.execute(0x93)
        assert server.connections == 2
        await client.close()


@pytest.mark.parametrize("split", [5, 64])
async def test_an_answer_in_pieces(split: int) -> None:
    async with make() as server:
        server.split = split
        client = rcon(server)
        answer = await client.execute(0x12)
        await client.close()
    assert answer.startswith("[") and "ServerDetailsServerName: LANPilot test," in answer
    assert answer.endswith("bEnableGlobalChat: true\n")


@pytest.mark.parametrize("split", [42, 44, 46])
async def test_a_character_cut_in_the_middle(split: int) -> None:
    async with make() as server:
        server.split = split
        client = rcon(server)
        answer = await client.execute(0x10, "ü🦖 ß")
        await client.close()
    assert answer.endswith("Announcement Sent: ü🦖 ß")


@pytest.mark.parametrize(
    "text", [f"{MARKER}\nmore", f"first\n{MARKER}\nlast", f"first {MARKER} last"]
)
async def test_an_answer_that_looks_like_the_marker(
    text: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make() as server:
        say(server, monkeypatch, 0x10, text)
        client = rcon(server)
        assert await client.execute(0x10, "x") == text
        assert "PlayerList" in await client.execute(0x40)
        await client.close()


async def test_a_long_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    async with make() as server:
        say(server, monkeypatch, 0x10, "x" * 200_000)
        client = rcon(server)
        assert await client.execute(0x10, "x") == "x" * 200_000
        await client.close()


async def test_a_too_long_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    async with make() as server:
        monkeypatch.setattr(theisle, "MAX_ANSWER_BYTES", 500)
        say(server, monkeypatch, 0x10, "x" * 2000)
        client = rcon(server)
        with pytest.raises(ProtocolError):
            await client.execute(0x10, "x")
        assert "PlayerList" in await client.execute(0x40)  # on a fresh connection
        assert server.connections == 2
        await client.close()


async def test_an_answer_that_never_ends_is_a_timeout() -> None:
    async with make() as server:
        server.tick = 5.0
        client = IsleRcon("127.0.0.1", server.port, PASSWORD, seconds=0.3)
        with pytest.raises(ServerUnreachableError):
            await client.execute(0x40)
        await client.close()
