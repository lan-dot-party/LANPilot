"""Soldat against the simulator (docs/games/soldat.md)."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import SecretStr

from lanpilot.core.adapters import (
    AuthenticationError,
    BotMode,
    BotSettings,
    CommandRejectedError,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
    UnsupportedError,
)
from lanpilot.core.transports import textconsole
from lanpilot.core.transports.soldat import REFRESH_BYTES, SoldatConsole, parse_state
from lanpilot.games.soldat import STOCK, SoldatAdapter, SoldatConnection
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.textconsole import SoldatSimulator, Soldier

HUMAN = "192.0.2.10"


def connect(server: SoldatSimulator, given: str = "secret") -> SoldatAdapter:
    return SoldatAdapter(
        SoldatConnection(host="127.0.0.1", port=server.port, password=SecretStr(given))
    )


def bots(count: int) -> BotSettings:
    return BotSettings(count, BotMode.FIXED, "server")


async def test_contract() -> None:
    async with SoldatSimulator() as server:
        server.players = {1: Soldier("Anna", address=HUMAN), 2: Soldier("Sniper", 2)}
        await check_adapter(connect(server))
        assert server.said[:2] == ["hello", 'a "quote"; quit // $x % \\ | aeoeue EUR']
        assert server.logins == 1


# --- the console ------------------------------------------------------------------------------


async def test_the_password_is_sent_once_if_it_is_wrong() -> None:
    async with SoldatSimulator() as server:
        adapter = connect(server, "wrong")
        for _ in range(3):
            with pytest.raises(AuthenticationError) as caught:
                await adapter.query()
            assert "wrong" not in str(caught.value)
        assert server.refused == 1


@pytest.mark.parametrize("password", ["", "  ", "a\nb", "a\0b"])
def test_passwords_that_cannot_be_sent(password: str) -> None:
    with pytest.raises(AuthenticationError):
        SoldatConsole("127.0.0.1", 1, password)


async def test_what_happens_in_the_game_is_not_part_of_an_answer() -> None:
    async with SoldatSimulator() as server:
        # The last one ends like the line LANPilot waits for, as a player's chat can.
        server.news = ["(1) Anna killed (2) Ben with Ak-74", "Map not found (x)", "[Ben] REFRESHX"]
        adapter = connect(server)
        assert await adapter.console("limit") == (
            "Current kill/point/capture limit is 10\n" + "\n".join(server.news)
        )
        assert (await adapter.query()).map == MapRef("ctf_Ash")
        await adapter.close()


async def test_console_adds_the_slash() -> None:
    async with SoldatSimulator() as server:
        adapter = connect(server)
        await adapter.console("limit 7")
        await adapter.console(" /limit 8 ")
        # Without a slash it would end the server.
        assert await adapter.console("SHUTDOWN") == ""
        assert server.commands[::2] == ["/limit 7", "/limit 8", "/SHUTDOWN"]
        for command in ("", "a\nSHUTDOWN", "x" * 500):
            with pytest.raises(CommandRejectedError):
                await adapter.console(command)
        await adapter.close()


async def test_a_lost_connection_is_opened_again() -> None:
    async with SoldatSimulator() as server:
        adapter = connect(server)
        await adapter.query()
        server.hang_up()
        await asyncio.sleep(0.05)
        await adapter.query()
        assert server.logins == 2
        await adapter.close()


async def test_a_connection_is_not_kept_for_long(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody would read what the server goes on sending."""
    monkeypatch.setattr(textconsole, "IDLE_SECONDS", 0.05)
    async with SoldatSimulator() as server:
        adapter = connect(server)
        await adapter.query()
        assert server.connections == 1
        await asyncio.sleep(0.2)
        assert server.connections == 0
        await adapter.query()
        await adapter.close()
        await asyncio.sleep(0.1)


async def test_servers_that_are_silent_or_something_else() -> None:
    async with SoldatSimulator() as server:
        console = SoldatConsole("127.0.0.1", server.port, "secret", seconds=0.2)
        server.deaf = True
        with pytest.raises(ServerUnreachableError):
            await console.state()
        server.deaf = False
        server.raw_state = b"\0" * 10
        with pytest.raises(ServerUnreachableError):
            await console.state()
        server.raw_state = None
        assert (await console.state()).map == "ctf_Ash"
        await console.close()
        server.garbage = b"220 ftp\r\n" * 30
        with pytest.raises(ProtocolError):
            await console.state()
        server.garbage = b"x" * 200_000
        with pytest.raises(ProtocolError):
            await console.state()
        port = server.port
    with pytest.raises(ServerUnreachableError):
        await SoldatConsole("127.0.0.1", port, "secret").state()


def test_state_with_nonsense_lengths() -> None:
    state = parse_state(b"\xff" * REFRESH_BYTES)
    assert len(state.map) == 16
    assert state.players == ()
    with pytest.raises(ProtocolError):
        parse_state(b"\0" * (REFRESH_BYTES - 1))


# --- status and maps --------------------------------------------------------------------------


async def test_status_counts_people() -> None:
    async with SoldatSimulator() as server:
        server.players = {1: Soldier("Sniper"), 4: Soldier("Böller", 2, 7, 31, HUMAN)}
        adapter = connect(server)
        status = await adapter.query()
        assert (status.name, status.players, status.max_players) == ("Soldat", 1, 32)
        assert (status.game_type, status.map) == ("Capture the Flag", MapRef("ctf_Ash"))
        assert status.password_protected is None  # the server always says yes
        assert status.details == {"Next map": "ctf_B2b"}
        assert await adapter.list_players() == [
            Player("1", "Sniper", 0, None, "Alpha", bot=True, can_ban=False),
            Player("4", "Böller", 7, 31, "Bravo"),
        ]
        server.mode = 9
        assert (await adapter.query()).game_type is None
        await adapter.close()


async def test_maps_belong_to_game_types_by_their_names() -> None:
    async with SoldatSimulator() as server:
        adapter = connect(server)
        found = {(item.key, item.game_type) for item in await adapter.list_maps()}
        assert ("ctf_Ash", "Capture the Flag") in found
        assert ("ctf_Ash", "Deathmatch") not in found
        assert {kind for key, kind in found if key == "Arena"} == {
            "Deathmatch",
            "Pointmatch",
            "Teammatch",
            "Rambomatch",
        }
        assert len({key for key, _ in found}) == len(STOCK) == 97
        # Another map is listed once it has been seen, unless its name may be cut off.
        for name in ("My Map", "ctf_A_very_long_name"):
            server.load(name)
            await adapter.query()
        names = {item.key for item in await adapter.list_maps()}
        assert names - set(STOCK) == {"My Map"}
        await adapter.close()


async def test_change_map_with_and_without_another_game_type() -> None:
    async with SoldatSimulator() as server:
        adapter = connect(server)
        await adapter.change_map(MapRef("ctf_Blade", None, "Capture the Flag"))
        assert (server.current, server.mode, server.loads) == ("ctf_Blade", 3, 1)
        await adapter.change_map(MapRef("Arena", None, "Teammatch"))
        assert (server.current, server.mode) == ("Arena", 2)
        server.news = ["Map not found (x has joined the game.", "[Ben] Map not found (ctf_Ash)"]
        await adapter.change_map(MapRef("ctf_Ash"))
        assert (server.current, server.mode) == ("ctf_Ash", 2)
        for target in (
            MapRef("nope"),
            MapRef("x\nSHUTDOWN"),
            MapRef("/../x"),
            MapRef("Arena", None, "Chess"),
        ):
            with pytest.raises(CommandRejectedError):
                await adapter.change_map(target)
        assert (server.current, server.mode) == ("ctf_Ash", 2)
        await adapter.close()


async def test_restart() -> None:
    async with SoldatSimulator() as server:
        adapter = connect(server)
        await adapter.restart(RestartMode.SOFT)
        assert server.loads == 1
        with pytest.raises(UnsupportedError):
            await adapter.restart(RestartMode.HARD)
        await adapter.close()


# --- limits, players, bots --------------------------------------------------------------------


async def test_a_time_limit_waits_for_the_next_map() -> None:
    async with SoldatSimulator() as server:
        adapter = connect(server)
        assert (await adapter.read_limits()).pending is False
        await adapter.set_limits({"score": 5})
        assert (await adapter.read_limits()).pending is False
        await adapter.set_limits({"time": 20})
        limits = await adapter.read_limits()
        assert (limits.values, limits.pending) == ({"score": 5, "time": 20}, True)
        await adapter.restart(RestartMode.SOFT)
        assert (await adapter.read_limits()).pending is False
        # 0 points would end every match at once.
        await adapter.set_limits({"score": 0})
        assert server.score_limit == 1
        server.score_limit = 0
        assert (await adapter.read_limits()).values["score"] is None
        await adapter.close()


async def test_kick_and_ban() -> None:
    async with SoldatSimulator() as server:
        server.players = {
            1: Soldier("Anna", address=HUMAN),
            2: Soldier("Anna", address=HUMAN),
            3: Soldier("2", address=HUMAN),
            4: Soldier("Ben", address=HUMAN),
        }
        adapter = connect(server)
        first, second, _, ben = await adapter.list_players()
        # "/kick 2" would remove the player named 2 as well.
        with pytest.raises(CommandRejectedError):
            await adapter.kick(second)
        await adapter.kick(first)
        await adapter.ban(ben, "why\n/kick 2")
        assert sorted(server.players) == [2, 3]
        assert server.banned == ["Ben"]
        for player in (ben, Player("2", "Somebody else"), Player("2 3", "Anna")):
            with pytest.raises(CommandRejectedError):
                await adapter.kick(player)
        assert sorted(server.players) == [2, 3]
        await adapter.close()


async def test_bots_are_spread_over_two_teams_and_come_back() -> None:
    async with SoldatSimulator() as server:
        server.players = {1: Soldier("Anna", address=HUMAN)}
        adapter = connect(server)
        await adapter.set_bots(bots(5))
        assert await adapter.read_bots() == bots(5)
        teams = [person.team for person in server.players.values()]
        assert teams == [1, 1, 2, 1, 2, 1]
        assert len({person.name for person in server.players.values()}) == 6

        # Another game type makes spectators of them.
        await adapter.change_map(MapRef("Arena", None, "Deathmatch"))
        assert await adapter.read_bots() == bots(0)
        await adapter.set_bots(bots(3))
        assert await adapter.read_bots() == bots(3)
        assert [person.team for person in server.players.values()] == [5, 0, 0, 0]
        await adapter.set_bots(bots(0))
        assert [person.name for person in server.players.values()] == ["Anna"]
        for wrong in (
            BotSettings(1, BotMode.FILL, "server"),
            BotSettings(1, BotMode.FIXED, "hard"),
        ):
            with pytest.raises(CommandRejectedError):
                await adapter.set_bots(wrong)
        await adapter.close()


async def test_nobody_is_kicked_for_a_bot() -> None:
    async with SoldatSimulator() as server:
        server.players = {1: Soldier("Sniper"), 2: Soldier("1", address=HUMAN)}
        adapter = connect(server)
        await adapter.set_bots(bots(0))
        assert sorted(server.players) == [1, 2]
        await adapter.close()
