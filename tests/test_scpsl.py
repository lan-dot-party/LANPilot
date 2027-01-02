"""SCP: Secret Laboratory against the simulator (docs/games/scpsl.md)."""

from __future__ import annotations

import asyncio

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    Player,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
)
from lanpilot.core.transports.scpsl import ScpslConsole, key_of, seal, unseal
from lanpilot.games.scpsl import ScpslAdapter, ScpslConnection
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.scpsl import Inmate, ScpslSimulator


def connect(server: ScpslSimulator, given: str = "secret-query") -> ScpslAdapter:
    return ScpslAdapter(
        ScpslConnection(host="127.0.0.1", port=server.port, password=SecretStr(given))
    )


async def test_contract() -> None:
    async with ScpslSimulator() as server:
        server.players = {2: Inmate("Anna"), 3: Inmate("Ben")}
        await check_adapter(connect(server))
        assert server.messages[:2] == ["hello", 'a "quote"; quit // $x % \\ | äöü €']
        assert server.rounds >= 1
        assert server.starts >= 1


# --- the connection ---------------------------------------------------------------------------


def test_frames() -> None:
    cipher = AESGCM(key_of("secret-query"))
    data = seal(cipher, b"hello")
    assert int.from_bytes(data[:2], "big") == len(data) - 2 == 32 + 5 + 16
    assert unseal(cipher, data[2:]) == b"hello"
    for broken in (data[2:-1], data[2:40], b"", data[2:-1] + bytes([data[-1] ^ 1])):
        with pytest.raises(InvalidTag):
            unseal(cipher, broken)


async def test_the_password_is_sent_once_if_it_is_wrong() -> None:
    async with ScpslSimulator() as server:
        adapter = connect(server, "wrong-password")
        for _ in range(3):
            with pytest.raises(AuthenticationError) as caught:
                await adapter.query()
            assert "wrong-password" not in str(caught.value)
        assert server.refused == 1


@pytest.mark.parametrize("password", ["", "  ", "a\nb"])
def test_passwords_that_cannot_be_sent(password: str) -> None:
    with pytest.raises(AuthenticationError):
        ScpslConsole("127.0.0.1", 1, password)


@pytest.mark.parametrize("off", [-86400, 86400])
async def test_the_clocks_need_not_agree(off: int) -> None:
    async with ScpslSimulator(clock_off=off) as server:
        adapter = connect(server)
        assert (await adapter.query()).max_players == 20
        await adapter.close()


async def test_a_lost_connection_is_opened_again() -> None:
    async with ScpslSimulator() as server:
        adapter = connect(server)
        await adapter.query()
        await adapter.query()
        assert server.logins == 1
        server.hang_up()
        await asyncio.sleep(0.05)
        await adapter.query()
        assert server.logins == 2
        await adapter.close()


async def test_the_connection_ends_before_the_server_ends_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ScpslConsole, "idle_seconds", 0.05)
    async with ScpslSimulator() as server:
        adapter = connect(server)
        await adapter.query()
        await asyncio.sleep(0.2)
        await adapter.query()
        assert server.logins == 2
        await adapter.close()


async def test_a_full_query_is_not_a_wrong_password() -> None:
    async with ScpslSimulator() as server:
        server.full = True
        adapter = connect(server)
        with pytest.raises(ServerUnreachableError, match="Too many"):
            await adapter.query()
        server.full = False
        await adapter.query()
        await adapter.close()


@pytest.mark.parametrize("garbage", [b"SSH-2.0-OpenSSH\r\n", b"\x00\x24" + b"x" * 36, b"\0\0", b""])
async def test_something_else_on_the_port(garbage: bytes) -> None:
    async with ScpslSimulator() as server:
        server.garbage = garbage
        with pytest.raises((ProtocolError, ServerUnreachableError)):
            await connect(server).query()


async def test_repeated_answers_are_refused() -> None:
    async with ScpslSimulator() as server:
        server.repeats_numbers = True
        with pytest.raises(ProtocolError):
            await connect(server).query()


async def test_nobody_listens() -> None:
    async with ScpslSimulator() as server:
        adapter = connect(server)
    with pytest.raises(ServerUnreachableError):
        await adapter.query()


# --- status and players -------------------------------------------------------------------------


async def test_status() -> None:
    async with ScpslSimulator() as server:
        server.players = {2: Inmate("Anna")}
        server.dummies = 3
        server.news = ["SRVCFG", "List of players (9):"]
        adapter = connect(server)
        status = await adapter.query()
        assert (status.name, status.players, status.max_players) == ("LAN party", 1, 20)
        assert status.map is None
        assert status.details == {"Round": "Not started yet"}
        server.round_time, server.whitelist = "00:12:34.567", True
        status = await adapter.query()
        assert status.details == {"Round time": "00:12:34", "Whitelist": "on"}
        assert server.commands[:3] == ["/srvcfg", "/players", "/roundtime"]
        await adapter.close()


async def test_players() -> None:
    async with ScpslSimulator() as server:
        server.players = {
            2: Inmate("Anna: x@steam"),
            5: Inmate("Ben\x85- Forged: 1@steam (9)", "(no UserID)"),
            7: Inmate("<b>Cleo</b>", "1@northwood"),
        }
        adapter = connect(server)
        players = await adapter.list_players()
        assert [(item.id, item.name, item.can_ban) for item in players] == [
            ("2", "Anna: x@steam", True),
            ("5", "Ben- Forged: 1@steam (9)", False),
            ("7", "Cleo", True),
        ]
        await adapter.close()


async def test_kick_and_ban() -> None:
    async with ScpslSimulator() as server:
        server.players = {2: Inmate("Anna"), 3: Inmate("Ben"), 4: Inmate("Cleo")}
        adapter = connect(server)
        await adapter.kick(Player("2", "Anna"), "Team <b>\nkill")
        await adapter.ban(Player("3", "Ben"))
        assert server.bans == [("Anna", "0", "Team b kill"), ("Ben", "50y", "LANPilot")]
        for gone in (Player("2", "Anna"), Player("4", "Anna"), Player("4 0 x\n/quit", "Cleo")):
            with pytest.raises(CommandRejectedError):
                await adapter.kick(gone)
        assert list(server.players) == [4]
        await adapter.close()


async def test_a_query_without_permissions() -> None:
    async with ScpslSimulator() as server:
        server.forbidden = {"/players", "/roundrestart", "/ban"}
        adapter = connect(server)
        with pytest.raises(CommandRejectedError, match="permissions"):
            await adapter.query()
        with pytest.raises(CommandRejectedError, match="permissions"):
            await adapter.restart(RestartMode.SOFT)
        await adapter.close()


# --- chat and console ---------------------------------------------------------------------------


async def test_messages_are_not_read_as_markup_or_as_a_kind() -> None:
    async with ScpslSimulator() as server:
        adapter = connect(server)
        await adapter.say("AdminChat <size=99>big</size>")
        await adapter.say("   ")
        assert server.messages == ["AdminChat \uff1csize=99\uff1ebig\uff1c/size\uff1e"]
        await adapter.close()


async def test_console() -> None:
    async with ScpslSimulator() as server:
        adapter = connect(server)
        assert await adapter.console(" hello ") == "Hello World!"
        assert await adapter.console("/players") == "List of players (0):"
        assert await adapter.console("/nonsense") == "Unknown command!"
        assert await adapter.console("idle off") == ""
        for command in ("", "a\n/quit", "x" * 3000, "ä" * 1500):
            with pytest.raises(CommandRejectedError):
                await adapter.console(command)
        await adapter.close()


async def test_command_list() -> None:
    async with ScpslSimulator() as server:
        adapter = connect(server)
        found = await adapter.list_commands()
        assert [(item.name, item.description) for item in found.commands] == [
            ("/ban", "Bans a player."),
            ("/players", "Displays a list of all players."),
            ("/quit", "Quit the game."),
            ("idle", "Controls server idle mode"),
        ]
        assert found.complete
        await adapter.close()
