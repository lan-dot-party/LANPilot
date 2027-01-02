"""HYPERCHARGE: Unboxed and its console socket (docs/games/hypercharge.md)."""

from __future__ import annotations

import asyncio

import pytest

from lanpilot.core.adapters import (
    CommandRejectedError,
    MapRef,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
    UnsupportedError,
)
from lanpilot.core.transports import consolesocket
from lanpilot.core.transports.consolesocket import ConsoleSocket
from lanpilot.games.unreal4.hypercharge import (
    CODES,
    STOCK,
    HyperchargeAdapter,
    HyperchargeConnection,
)
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.hypercharge import HyperchargeSimulator, Toy


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """The simulator's frames are much shorter than the server's."""
    monkeypatch.setattr(consolesocket, "FRAME_SECONDS", 0.05)
    monkeypatch.setattr(consolesocket, "VALUE_SECONDS", 0.2)
    monkeypatch.setattr(consolesocket, "MARK_AGAIN_SECONDS", 0.2)


def connect(server: HyperchargeSimulator) -> HyperchargeAdapter:
    return HyperchargeAdapter(HyperchargeConnection(host="127.0.0.1", port=server.port))


async def test_contract() -> None:
    async with HyperchargeSimulator() as server:
        server.players = [Toy("Anna", score=3, ping=8), Toy("Scout", bot=True)]
        await check_adapter(connect(server))
        await asyncio.sleep(0.05)
        assert server.connections == 0


# --- the console ------------------------------------------------------------------------------


async def test_answers_of_others_and_news_do_not_end_up_in_a_value() -> None:
    async with HyperchargeSimulator() as server:
        server.news = [
            ("LogUnboxed", "0) UBGameState /Game/Maps/X/X.X:PersistentLevel.Y_1.CurrentMode = Lie"),
            ("None", "0) UBGameState /Game/Maps/X/X.X:PersistentLevel.Y_1.MatchState = InProgress"),
        ]
        status = await connect(server).query()
    assert (status.map, status.game_type) == (MapRef("Garden", "Garden"), "Co-op")


async def test_an_end_that_is_swallowed_by_a_slow_server_is_sent_again() -> None:
    async with (
        HyperchargeSimulator(frame=0.15) as server,
        ConsoleSocket("127.0.0.1", server.port) as console,
    ):
        # Nobody plays, so nothing but the end tells that there is no more.
        assert await console.values("UBPlayerState", "PlayerNamePrivate") == []


async def test_two_connections_at_once() -> None:
    async with HyperchargeSimulator() as server:
        server.players = [Toy("Anna")]
        adapter = connect(server)
        answers = await asyncio.gather(
            adapter.query(), adapter.list_players(), adapter.console("getall Nothing x")
        )
    assert answers[0].players == 1
    assert [player.name for player in answers[1]] == ["Anna"]
    assert "Unrecognized class Nothing" in answers[2]


@pytest.mark.parametrize("command", ["", "  ", "a\nb", "a\0b", "Grüße", "x" * 1001])
async def test_the_console_takes_one_printable_command(command: str) -> None:
    async with HyperchargeSimulator() as server:
        with pytest.raises(CommandRejectedError):
            await connect(server).console(command)
        assert server.commands == []


async def test_quit_ends_the_server_without_an_error() -> None:
    async with HyperchargeSimulator() as server:
        assert await connect(server).console("quit") == ""
        assert server.stopped


async def test_nobody_listens() -> None:
    async with HyperchargeSimulator() as server:
        adapter = connect(server)
    with pytest.raises(ServerUnreachableError):
        await adapter.query()


async def test_a_server_that_hangs() -> None:
    async with HyperchargeSimulator() as server:
        server.deaf = True
        with pytest.raises(ServerUnreachableError):
            async with ConsoleSocket("127.0.0.1", server.port, seconds=0.5) as console:
                await console.value("UBGameState", "CurrentMode")


@pytest.mark.parametrize(
    "garbage",
    [
        b"HTTP/1.1 400 Bad Request\0",
        b"[]\0",
        b'{"D":1}\0',
        b"\xff\0",
        b"[" * 60000 + b"\0",
        b"x" * 70000,
    ],
)
async def test_something_else_on_the_port(garbage: bytes) -> None:
    async with HyperchargeSimulator() as server:
        server.garbage = garbage
        with pytest.raises(ProtocolError):
            await connect(server).query()


async def test_an_endless_answer_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(consolesocket, "MAX_LINES", 50)
    async with HyperchargeSimulator() as server:
        server.news = [("LogAI", "noise")] * 60
        with pytest.raises(ProtocolError):
            await connect(server).console("getall Nothing x")


# --- status and players -----------------------------------------------------------------------


async def test_status() -> None:
    async with HyperchargeSimulator() as server:
        server.players = [Toy("Anna"), Toy("Bernd"), Toy("Scout", bot=True)]
        status = await connect(server).query()
        assert (status.players, status.max_players) == (2, 4)
        assert status.details == {"Difficulty": "Normal", "Wave": "1"}
        server.options |= {"Game": "TDM", "TeamPlay": ""}
        status = await connect(server).query()
        assert (status.game_type, dict(status.details)) == (
            "Team Deathmatch",
            {"Difficulty": "Normal"},
        )


async def test_no_map_is_shown_while_one_is_loading() -> None:
    async with HyperchargeSimulator() as server:
        server.loading = 20
        adapter = connect(server)
        assert (await adapter.query()).map is None
        with pytest.raises(CommandRejectedError):
            await adapter.restart(RestartMode.HARD)


async def test_a_server_without_the_properties() -> None:
    async with HyperchargeSimulator() as server:
        server.missing = {"MaxPlayers"}
        with pytest.raises(ProtocolError):
            await connect(server).query()
        server.missing = {"Difficulty", "CurrentWave"}
        assert (await connect(server).query()).details == {}


async def test_players() -> None:
    async with HyperchargeSimulator() as server:
        server.players = [
            Toy("Anna = 1", score=7, ping=9, team="Enemy"),
            Toy("Gone", gone=True),
            Toy("Line\nbreak", score=-1),
            Toy("Scout", bot=True, ping=2),
        ]
        anna, line, scout = await connect(server).list_players()
        assert anna.team is None  # a name that was left over from a game with teams
        server.options["Game"] = "CTB"
        anna, line, scout = await connect(server).list_players()
    assert (anna.name, anna.score, anna.ping, anna.team) == ("Anna = 1", 7, 36, "Team 2")
    assert (anna.can_kick, anna.can_ban, anna.bot) == (False, False, False)
    assert "\n" not in line.name and line.score == -1
    assert (scout.bot, scout.ping, scout.team) == (True, None, None)
    assert len({anna.id, line.id, scout.id}) == 3


# --- maps -------------------------------------------------------------------------------------


async def test_the_map_list_has_every_map_with_its_modes() -> None:
    async with HyperchargeSimulator() as server:
        maps = await connect(server).list_maps()
    assert len(maps) == len({(item.key, item.game_type) for item in maps})
    assert {item.key for item in maps} == set(STOCK)
    assert {item.game_type for item in maps} == set(CODES)
    # This one crashes the server.
    assert not any(item.key == "Playground" and item.game_type == "Plague" for item in maps)


async def test_change_map_uses_the_full_name() -> None:
    async with HyperchargeSimulator() as server:
        adapter = connect(server)
        await adapter.change_map(MapRef("ToyPalace", game_type="King of the Hill"))
        await adapter.change_map(MapRef("Kitchen"))  # the mode stays
        await adapter.change_map(MapRef("Garage", game_type="Team Deathmatch"))
        await adapter.restart(RestartMode.HARD)
        assert server.commands == [
            "servertravel /Game/Maps/Toystore/ToyPalace?Game=ZO",
            "servertravel /Game/Maps/Kitchen/Kitchen?Game=ZO",
            "servertravel /Game/Maps/Garage/Garage?Game=TDM?TeamPlay",
            "servertravel /Game/Maps/Garage/Garage",
        ]
        assert server.options["MaxPlayers"] == "4"
        with pytest.raises(UnsupportedError):
            await adapter.restart(RestartMode.SOFT)


@pytest.mark.parametrize(
    "target",
    [
        MapRef("Gone"),
        MapRef("Garden?Game=DM"),
        MapRef("../Garden"),
        MapRef("Garden", game_type="Chess"),
        MapRef("Playground", game_type="Plague"),
    ],
)
async def test_maps_and_modes_that_are_not_sent(target: MapRef) -> None:
    async with HyperchargeSimulator() as server:
        with pytest.raises(CommandRejectedError):
            await connect(server).change_map(target)
        assert server.commands == []


async def test_a_map_the_running_mode_does_not_have() -> None:
    async with HyperchargeSimulator() as server:
        server.options["Game"] = "PL"
        with pytest.raises(CommandRejectedError):
            await connect(server).change_map(MapRef("Playground"))
        assert server.commands == []


async def test_a_map_the_server_does_not_have(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(STOCK, "Gone", ("Gone", "Gone", ("Co-op",)))
    async with HyperchargeSimulator() as server:
        with pytest.raises(CommandRejectedError):
            await connect(server).change_map(MapRef("Gone"))


async def test_teams_are_switched_off_only_when_nobody_is_connected() -> None:
    target = MapRef("Garden", game_type="Deathmatch")
    async with HyperchargeSimulator() as server:
        adapter = connect(server)
        await adapter.change_map(target)
        assert server.commands.pop() == "servertravel /Game/Maps/Garden/Garden?Game=DM"
        await adapter.change_map(MapRef("Garden", game_type="Team Deathmatch"))
        server.commands.clear()
        server.players = [Toy("Anna")]
        with pytest.raises(CommandRejectedError, match="while people are connected"):
            await adapter.change_map(target)
        assert server.commands == []
        server.players = [Toy("Scout", bot=True)]
        await adapter.change_map(target)
        assert server.commands == [
            "open /Game/Maps/Garden/Garden?Game=DM?Difficulty=1?MaxPlayers=4"
        ]
        assert (await adapter.query()).game_type == "Deathmatch"


async def test_options_that_could_be_something_else_are_not_repeated() -> None:
    async with HyperchargeSimulator() as server:
        server.options |= {"TeamPlay": "", "Motd": "a b | quit"}
        with pytest.raises(CommandRejectedError):
            await connect(server).change_map(MapRef("Garden", game_type="Deathmatch"))
        assert server.commands == []


async def test_commands_are_described() -> None:
    async with HyperchargeSimulator() as server:
        found = await connect(server).list_commands()
    assert not found.complete
    assert {"servertravel", "AddBot"} <= {item.name for item in found.commands}


async def test_the_simulator_makes_one_command_of_two() -> None:
    """As measured; the transport has to live with it."""
    async with HyperchargeSimulator(frame=0.1) as server:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
        writer.write(b"getall UBGameState CurrentMode\n")
        await writer.drain()
        writer.write(b"getall UBGameState Difficulty\n")
        await writer.drain()
        assert b"CurrentMode = Waves" in await reader.readuntil(b"\0")
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(reader.readuntil(b"\0"), 0.3)
        writer.close()
