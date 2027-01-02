"""Pavlov VR: the adapter and its own console protocol (docs/games/unreal4.md)."""

from __future__ import annotations

import json
import socket

import pytest
from pydantic import SecretStr

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.core.commands import clean_commands
from lanpilot.core.transports.pavlov import NoAnswerError
from lanpilot.games.unreal4.pavlov import STOCK, PavlovAdapter, PavlovConnection
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.own_rcon import PavlovSimulator

PASSWORD = "secret-word"
PLAYERS = {"Anna": "76561197960265729", "Bernd": "76561197960265730"}


class Scripted(PavlovSimulator):
    """A simulator that answers some commands with what a test wants."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(password=PASSWORD, **kwargs)  # type: ignore[arg-type]
        self.replies: dict[str, bytes] = {}
        self.info_changes: dict[str, object] = {}

    def handle(self, line: str) -> bytes | None:
        words = line.split()
        if words and words[0] in self.replies:
            return self.replies[words[0]]
        return super().handle(line)

    def info(self) -> dict[str, object]:
        info = super().info() | self.info_changes
        return {key: value for key, value in info.items() if value is not None}


def make(players: dict[str, str] | None = None) -> Scripted:
    return Scripted(players=PLAYERS if players is None else players)


def adapter(
    server: PavlovSimulator, password: str = PASSWORD, port: int | None = None
) -> PavlovAdapter:
    settings = PavlovConnection(
        host="127.0.0.1", port=port or server.port, rcon_password=SecretStr(password)
    )
    return PavlovAdapter(settings)


def answer(**fields: object) -> bytes:
    return PavlovSimulator.encode("x", **fields)


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lanpilot.core.transports.pavlov.PAUSE_SECONDS", 0.0)
    monkeypatch.setattr("lanpilot.games.unreal4.pavlov.CHANGE_SECONDS", 0.3)
    monkeypatch.setattr("lanpilot.games.unreal4.pavlov.POLL_SECONDS", 0.02)
    monkeypatch.setattr("lanpilot.games.unreal4.pavlov.CONSOLE_SECONDS", 0.3)


# --- contract -------------------------------------------------------------------------------


async def test_the_contract() -> None:
    async with make() as server:
        client = adapter(server)
        await check_adapter(client)
        await client.close()


def test_it_is_registered() -> None:
    assert load_registry().get("pavlov") is PavlovAdapter


async def test_the_command_list_is_clean_and_cannot_end_the_server() -> None:
    async with make() as server:
        client = adapter(server)
        found = await client.list_commands()
        names = [item.name for item in found.commands]
        assert len(clean_commands(found).commands) == len(found.commands) > 1
        assert "ShutdownServer" not in names
        assert "SwitchMap" in names
        await client.close()


async def test_a_help_without_lines_is_a_protocol_error() -> None:
    async with make() as server:
        server.replies["Help"] = answer(Help=["!!", 3])
        client = adapter(server)
        with pytest.raises(ProtocolError):
            await client.list_commands()
        await client.close()


# --- status ---------------------------------------------------------------------------------


async def test_the_status() -> None:
    async with make() as server:
        client = adapter(server)
        status = await client.query()
        assert status.name == "LANPilot test"
        assert (status.players, status.max_players) == (2, 8)
        assert status.map == MapRef("datacenter", "Datacenter", "Search and Destroy")
        assert status.game_type == "Search and Destroy"
        assert status.details == {"Score": "0 : 1"}
        await client.close()


async def test_a_game_type_without_teams_has_no_score() -> None:
    async with make() as server:
        server.mode = "DM"
        client = adapter(server)
        status = await client.query()
        assert status.game_type == "Deathmatch"
        assert status.details == {}
        await client.close()


async def test_ww2tdm_is_shown_as_tank_team_deathmatch() -> None:
    async with make() as server:
        server.mode = "WW2TDM"
        client = adapter(server)
        assert (await client.query()).game_type == "Tank Team Deathmatch"
        await client.close()


async def test_an_unknown_map_gets_the_title_of_the_server() -> None:
    async with make() as server:
        server.map = "UGC123"
        client = adapter(server)
        status = await client.query()
        assert status.map == MapRef("UGC123", "Ugc123", "Search and Destroy")
        await client.close()


@pytest.mark.parametrize(
    "changes",
    [
        {"PlayerCount": "many"},
        {"PlayerCount": None},
        {"PlayerCount": 3},
        {"MapLabel": None},
        {"MapLabel": ""},
        {"MapLabel": 7},
    ],
)
async def test_odd_or_missing_fields_are_a_protocol_error(changes: dict[str, object]) -> None:
    async with make() as server:
        server.info_changes = changes
        client = adapter(server)
        with pytest.raises(ProtocolError):
            await client.query()
        await client.close()


async def test_odd_scores_are_left_out() -> None:
    async with make() as server:
        server.info_changes = {"Team0Score": "lots", "Team1Score": True}
        client = adapter(server)
        assert (await client.query()).details == {}
        await client.close()


async def test_an_answer_without_server_info_is_a_protocol_error() -> None:
    async with make() as server:
        server.replies["ServerInfo"] = answer(ServerInfo=["no"])
        client = adapter(server)
        with pytest.raises(ProtocolError):
            await client.query()
        await client.close()


async def test_loading_is_a_rejected_command() -> None:
    async with make() as server:
        server.loading = True
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.query()
        await client.close()


# --- maps -----------------------------------------------------------------------------------


async def test_the_stock_list_has_28_maps() -> None:
    assert len({item.key for item in STOCK}) == 28
    async with make() as server:
        client = adapter(server)
        found = await client.list_maps()
        assert len({item.key for item in found}) == 28
        assert MapRef("sand_night", "Sand Night", "The Hidden") in found
        assert MapRef("stalingrad", "Stalingrad", "Tank Team Deathmatch") in found
        await client.close()


async def test_maps_of_the_rotation_are_added() -> None:
    async with make() as server:
        server.rotation = [("UGC123", "DM"), ("bunker", "SND"), ("bad name", "DM"), ("x;y", "TDM")]
        client = adapter(server)
        found = await client.list_maps()
        assert MapRef("UGC123", None, "Deathmatch") in found
        assert MapRef("bunker", "Bunker", "Search and Destroy") in found
        assert not any(" " in item.key or ";" in item.key for item in found)
        assert len(found) == len({(item.key, item.game_type) for item in found})
        await client.close()


async def test_remembered_maps_are_listed_and_odd_ones_dropped() -> None:
    async with make() as server:
        client = adapter(server)
        client.remember_maps(
            [MapRef("UGC9", "Mod map", "Deathmatch"), MapRef("a b", "Odd", "DM"), MapRef("ok;")]
        )
        found = await client.list_maps()
        assert MapRef("UGC9", "Mod map", "Deathmatch") in found
        assert all(item.key not in ("a b", "ok;") for item in found)
        await client.close()


# --- map change -----------------------------------------------------------------------------


async def test_a_map_change_is_sent_and_waited_for() -> None:
    async with make() as server:
        server.load_polls = 3
        client = adapter(server)
        await client.change_map(MapRef("sand", "Sand", "Deathmatch"))
        assert "SwitchMap sand DM" in server.commands
        assert (server.map, server.mode) == ("sand", "DM")
        await client.close()


async def test_a_map_change_that_does_not_happen_is_said() -> None:
    async with make() as server:
        server.ignore_switches = True
        client = adapter(server)
        with pytest.raises(CommandRejectedError, match="stayed"):
            await client.change_map(MapRef("sand", "Sand", "Deathmatch"))
        await client.close()


@pytest.mark.parametrize("key", ["a b", "a\nb", "x;y", "", "a" * 65])
async def test_odd_map_names_are_refused_and_nothing_is_sent(key: str) -> None:
    async with make() as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.change_map(MapRef(key, None, "DM"))
        with pytest.raises(CommandRejectedError):
            await client.change_map(MapRef("sand", None, "D M"))
        assert server.commands == []
        await client.close()


async def test_a_map_that_names_another_game_type_counts_as_changed() -> None:
    async with make() as server:
        client = adapter(server)
        await client.change_map(MapRef("sand", "Sand", "NOSUCH"))
        assert (server.map, server.mode) == ("sand", "TDM")
        await client.close()


async def test_the_server_refusing_a_switch_is_a_rejected_command() -> None:
    async with make() as server:
        server.replies["SwitchMap"] = answer(SwitchMap=False)
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.change_map(MapRef("sand", "Sand", "Deathmatch"))
        await client.close()


async def test_a_restart_loads_the_same_map_and_type() -> None:
    async with make() as server:
        server.map, server.mode = "sand", "DM"
        client = adapter(server)
        await client.restart(RestartMode.HARD)
        assert "SwitchMap sand DM" in server.commands
        assert (server.map, server.mode) == ("sand", "DM")
        await client.close()


# --- rotation -------------------------------------------------------------------------------


async def test_the_rotation_is_read() -> None:
    async with make() as server:
        client = adapter(server)
        rotation = await client.read_rotation()
        assert rotation.maps == (
            MapRef("datacenter", "Datacenter", "Search and Destroy"),
            MapRef("bunker", "Bunker", "Team Deathmatch"),
        )
        await client.close()


async def test_a_new_rotation_starts_at_the_first_map_given() -> None:
    async with make() as server:
        client = adapter(server)
        wanted = [
            MapRef("sand", None, "Deathmatch"),
            MapRef("harbor", None, "Push"),
            MapRef("UGC5", None, "ZWV"),
        ]
        await client.set_rotation(wanted, first=1)
        assert server.rotation == [("harbor", "PUSH"), ("UGC5", "ZWV"), ("sand", "DM")]
        await client.close()


async def test_old_and_new_lists_may_share_entries() -> None:
    async with make() as server:
        client = adapter(server)
        wanted = [MapRef("bunker", None, "TDM"), MapRef("datacenter", None, "SND")]
        await client.set_rotation(wanted)
        assert server.rotation == [("bunker", "TDM"), ("datacenter", "SND")]
        await client.close()


async def test_duplicates_in_the_old_list_are_removed() -> None:
    async with make() as server:
        server.rotation = [("sand", "DM"), ("sand", "DM"), ("bunker", "TDM"), ("sand", "DM")]
        client = adapter(server)
        await client.set_rotation([MapRef("sand", None, "DM"), MapRef("sand", None, "DM")])
        assert server.rotation == [("sand", "DM"), ("sand", "DM")]
        await client.close()


async def test_a_rotation_of_one_entry() -> None:
    async with make() as server:
        client = adapter(server)
        await client.set_rotation([MapRef("sand", None, "DM")])
        assert server.rotation == [("sand", "DM")]
        await client.set_rotation([MapRef("sand", None, "DM")])
        assert server.rotation == [("sand", "DM")]
        await client.close()


async def test_an_empty_rotation_is_refused() -> None:
    async with make() as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.set_rotation([])
        with pytest.raises(CommandRejectedError):
            await client.set_rotation([MapRef("a b", None, "DM")])
        assert server.commands == []
        await client.close()


async def test_the_rotation_file() -> None:
    async with make() as server:
        client = adapter(server)
        found = await client.rotation_file(
            [
                MapRef("sand", None, "Deathmatch"),
                MapRef("a b", None, "DM"),
                MapRef("UGC5", None, "ZWV"),
            ],
            "",
        )
        assert found.name == "Game.ini"
        assert found.text == (
            'MapRotation=(MapId="sand", GameMode="DM")\n'
            'MapRotation=(MapId="UGC5", GameMode="ZWV")\n'
        )
        await client.close()


# --- players --------------------------------------------------------------------------------


async def test_the_players() -> None:
    async with make() as server:
        client = adapter(server)
        found = await client.list_players()
        assert found == [
            Player("76561197960265729", "Anna", score=50, ping=40),
            Player("76561197960265730", "Bernd", score=50, ping=40),
        ]
        await client.close()


async def test_duplicate_and_odd_ids_cannot_be_removed() -> None:
    async with make({"A": "x1", "B": "x1", "C": "bad id", "D": ""}) as server:
        client = adapter(server)
        found = await client.list_players()
        assert [item.id for item in found] == ["x1", "?1", "?2", "?3"]
        assert [item.can_kick for item in found] == [True, False, False, False]
        assert [item.can_ban for item in found] == [True, False, False, False]
        with pytest.raises(CommandRejectedError):
            await client.kick(found[1])
        with pytest.raises(CommandRejectedError):
            await client.ban(found[2])
        assert not any(line.startswith(("Kick", "Ban")) for line in server.commands)
        await client.close()


async def test_players_that_are_not_a_list_are_a_protocol_error() -> None:
    async with make() as server:
        server.replies["InspectAll"] = answer(InspectList={"a": 1})
        client = adapter(server)
        with pytest.raises(ProtocolError):
            await client.list_players()
        await client.close()


async def test_kick_and_ban() -> None:
    async with make() as server:
        client = adapter(server)
        await client.kick(Player(PLAYERS["Anna"], "Anna"), "reason")
        await client.ban(Player(PLAYERS["Bernd"], "Bernd"))
        assert list(server.kicked) == [PLAYERS["Anna"]]
        assert list(server.banned) == [PLAYERS["Bernd"]]
        assert server.commands[-2:] == [f"Kick {PLAYERS['Anna']}", f"Ban {PLAYERS['Bernd']}"]
        assert await client.list_players() == []
        await client.close()


async def test_somebody_who_is_gone_cannot_be_kicked_or_banned() -> None:
    async with make() as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError, match="Gone"):
            await client.kick(Player("12345", "Gone"))
        with pytest.raises(CommandRejectedError, match="Gone"):
            await client.ban(Player("12345", "Gone"))
        await client.close()


# --- console --------------------------------------------------------------------------------


async def test_the_console_returns_the_raw_answer() -> None:
    async with make() as server:
        client = adapter(server)
        text = await client.console("  MapList ")
        assert json.loads(text)["MapList"][0] == {"MapId": "datacenter", "GameMode": "SND"}
        assert server.commands == ["MapList"]
        await client.close()


@pytest.mark.parametrize("command", ["ShutdownServer", " shutdownserver", "SHUTDOWNSERVER now"])
async def test_the_console_does_not_end_the_server(command: str) -> None:
    async with make() as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.console(command)
        assert server.commands == [] and server.stops == 0
        await client.close()


async def test_an_unknown_command_has_no_answer_and_the_next_one_works() -> None:
    async with make() as server:
        client = adapter(server)
        with pytest.raises(NoAnswerError):
            await client.console("Frobnicate 1")
        assert "MapList" in await client.console("MapList")
        assert server.connections == 2
        await client.close()


@pytest.mark.parametrize("command", ["MapList\nShutdownServer", "a\rb", "", "  ", "x" * 1001])
async def test_odd_console_lines_are_refused(command: str) -> None:
    async with make() as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.console(command)
        assert server.commands == []
        await client.close()


# --- transport ------------------------------------------------------------------------------


async def test_the_login_is_the_md5_of_the_password() -> None:
    async with make() as server:
        client = adapter(server)
        await client.query()
        assert (server.logins, server.bad_passwords) == (1, 0)
        await client.close()


async def test_a_wrong_password_is_tried_once() -> None:
    async with make() as server:
        client = adapter(server, "wrong")
        for _ in range(3):
            with pytest.raises(AuthenticationError):
                await client.query()
        assert (server.logins, server.bad_passwords, server.connections) == (0, 1, 1)
        await client.close()


@pytest.mark.parametrize("reply", [b"Hello\r\n", b"Authenticated=2\r\n", b"\r\n"])
async def test_a_malformed_login_answer_is_a_protocol_error(reply: bytes) -> None:
    async with make() as server:
        server.auth_reply = reply
        client = adapter(server)
        with pytest.raises(ProtocolError):
            await client.query()
        await client.close()


async def test_nothing_listening_is_unreachable() -> None:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    client = adapter(make(), port=port)
    with pytest.raises(ServerUnreachableError):
        await client.query()
    await client.close()


async def test_a_closed_kept_connection_is_opened_again() -> None:
    async with make() as server:
        client = adapter(server)
        await client.query()
        server.drop_connections()
        assert (await client.query()).name == "LANPilot test"
        assert server.connections == 2
        await client.close()


async def test_a_server_that_closes_after_every_answer_still_works() -> None:
    async with make() as server:
        server.close_after_answer = True
        client = adapter(server)
        for _ in range(3):
            assert (await client.query()).players == 2
        await client.close()


@pytest.mark.parametrize(
    "reply",
    [b"not json\r\n", b"[1, 2]\r\n", b'"text"\r\n', b"[" * 100000 + b"]" * 100000 + b"\r\n"],
)
async def test_an_answer_that_is_not_a_json_object_is_a_protocol_error(reply: bytes) -> None:
    async with make() as server:
        server.replies["ServerInfo"] = reply
        client = adapter(server)
        with pytest.raises(ProtocolError):
            await client.query()
        await client.close()


async def test_a_too_long_answer_is_a_protocol_error() -> None:
    async with make() as server:
        server.replies["ServerInfo"] = b"x" * (1024 * 1024 + 10) + b"\r\n"
        client = adapter(server)
        with pytest.raises(ProtocolError):
            await client.query()
        await client.close()


async def test_a_sign_of_life_does_not_shift_the_answers() -> None:
    async with make() as server:
        server.sign_of_life = True
        client = adapter(server)
        assert (await client.query()).players == 2
        assert [item.name for item in await client.list_players()] == ["Anna", "Bernd"]
        assert len((await client.read_rotation()).maps) == 2
        await client.close()
