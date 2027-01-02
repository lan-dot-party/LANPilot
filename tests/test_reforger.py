"""Arma Reforger: the adapter, and BattlEye RCon as its server speaks it.

Protocol: docs/protocols/battleye.md.

The simulator behaves like the measured server (docs/games/arma.md).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from ipaddress import IPv4Network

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
    UnsupportedError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.core.commands import clean_commands
from lanpilot.core.transports import battleye
from lanpilot.core.transports.battleye import BattlEyeRcon, join_parts, packet, payload_of
from lanpilot.games.arma import reforger
from lanpilot.games.arma.reforger import ReforgerAdapter, ReforgerConnection
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.own_rcon import ReforgerSimulator

HERE = [IPv4Network("127.0.0.1/32")]
PASSWORD = "secret-word"
PLAYERS = {"Anna": "id-anna", "Bernd": "id-bernd"}
EVERON = "{ECC61978EDCC2B5A}Missions/23_Campaign.conf"
ARLAND = "{C700DB41F0C546E1}Missions/23_Campaign_Arland.conf"
EDEN = "{59AD59368755F41A}Missions/21_GM_Eden.conf"


def make() -> ReforgerSimulator:
    return ReforgerSimulator(password=PASSWORD, players=PLAYERS)


def adapter(server: ReforgerSimulator, password: str = PASSWORD) -> ReforgerAdapter:
    return ReforgerAdapter(
        ReforgerConnection(
            host="127.0.0.1",
            port=server.port,
            rcon_port=server.rcon_port,
            rcon_password=SecretStr(password),
        )
    )


def rcon(server: ReforgerSimulator, password: str = PASSWORD, seconds: float = 3.0) -> BattlEyeRcon:
    return BattlEyeRcon("127.0.0.1", server.rcon_port, password, seconds=seconds)


def sent(server: ReforgerSimulator) -> list[str]:
    """What the server was told, without LANPilot's marker commands."""
    return [item for item in server.commands if not item.startswith("#lanpilot-")]


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reforger, "QUERY_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr(battleye, "RESEND_SECONDS", 0.05)
    monkeypatch.setattr(battleye, "LOGIN_RESEND_SECONDS", 0.1)


# --- contract and status --------------------------------------------------------------------


async def test_the_contract() -> None:
    async with make() as server:
        client = adapter(server)
        await check_adapter(client)
        await client.close()


def test_it_is_registered() -> None:
    assert load_registry().get("reforger") is ReforgerAdapter


async def test_the_console_offers_no_command_that_ends_the_server() -> None:
    async with make() as server:
        client = adapter(server)
        found = await client.list_commands()
        names = [item.name for item in clean_commands(found).commands]
        assert names == ["ban", "kick", "missions", "players", "reload", "restart"]
        assert len(names) == len(found.commands)
        await client.close()


async def test_status_works_with_a_wrong_password() -> None:
    async with make() as server:
        client = adapter(server, "wrong-word")
        status = await client.query()
        assert (status.name, status.players, status.max_players) == ("LANPilot test", 2, 8)
        assert status.details == {"Version": "1.9.0.42"}
        await client.query()
        # Only the list of scenarios needs the password, and it is not asked again for a minute.
        assert server.bad_passwords == 1
        await client.close()


async def test_status_has_the_title_and_the_kind_of_the_scenario() -> None:
    async with make() as server:
        client = adapter(server)
        status = await client.query()
        assert status.map == MapRef(EVERON, "Everon", "Conflict")
        assert status.game_type == "Conflict"
        await client.close()


async def test_the_scenario_that_was_loaded_is_shown_until_the_program_restarts() -> None:
    async with make() as server:
        client = adapter(server)
        await client.query()
        await client.change_map(MapRef(EDEN))
        shown_now = MapRef(EDEN, "Everon", "Game Master")
        assert (await client.query()).map == shown_now
        assert (await client.query()).map == shown_now
        server.restart_process()
        assert (await client.query()).map == MapRef(EVERON, "Everon", "Conflict")
        await client.close()


async def test_a_scenario_of_a_mod_is_shown_as_the_server_names_it() -> None:
    async with make() as server:
        server.scenarios[0] = (EVERON, "Ruined Harbour")
        client = adapter(server)
        status = await client.query()
        assert status.map == MapRef("Ruined Harbour", "Ruined Harbour")
        assert status.game_type is None
        assert sent(server) == []
        await client.close()


async def test_the_list_of_scenarios_is_asked_once_a_minute_at_most() -> None:
    async with make() as server:
        # A file that is not under Missions/ never gets into the list the status looks in.
        server.scenarios[0] = ("{ECC61978EDCC2B5A}Mods/23_Campaign.conf", server.scenarios[0][1])
        client = adapter(server)
        for _ in range(3):
            status = await client.query()
            assert status.map == MapRef("23_campaign", "Everon", "Conflict")
        assert sent(server) == ["#missions"]
        await client.close()


async def test_status_without_the_list_when_the_console_does_not_answer() -> None:
    async with make() as server:
        server.mangle = lambda data: None
        server.scenarios[0] = ("{ECC61978EDCC2B5A}Mods/23_Campaign.conf", server.scenarios[0][1])
        client = adapter(server)
        client._rcon._seconds = 0.3
        status = await client.query()
        assert status.map == MapRef("23_campaign", "Everon", "Conflict")
        await client.close()


# --- scenarios ------------------------------------------------------------------------------


async def test_scenarios_have_keys_titles_and_kinds() -> None:
    async with make() as server:
        client = adapter(server)
        found = await client.list_maps()
        assert [(item.key, item.name, item.game_type) for item in found] == [
            (EVERON, "Everon", "Conflict"),
            (ARLAND, "Arland", "Conflict"),
            (EDEN, "Everon", "Game Master"),
        ]
        await client.close()


async def test_the_file_of_a_mod_is_listed_with_its_name() -> None:
    async with make() as server:
        mod = "{0123456789ABCDEF}Mods/Ruined_Harbour.conf"
        server.scenarios.append((mod, "#Mod-Name"))
        client = adapter(server)
        found = await client.list_maps()
        assert found[-1] == MapRef(mod, "ruined harbour")
        assert found[-1].game_type is None
        await client.close()


@pytest.mark.parametrize("answer", ["", "nothing here", "No mission(s) matching filter"])
async def test_a_list_without_a_found_line_is_a_protocol_error(
    answer: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make() as server:
        monkeypatch.setattr(server, "run", lambda command: answer)
        client = adapter(server)
        with pytest.raises(ProtocolError):
            await client.list_maps()
        await client.close()


async def test_a_long_list_comes_in_several_messages() -> None:
    async with make() as server:
        keys = [
            f"{{{index:016X}}}Missions/Long_Scenario_Number_{index}.conf" for index in range(150)
        ]
        server.scenarios.extend((key, "#Nothing") for key in keys)
        client = adapter(server)
        found = await client.list_maps()
        assert [item.key for item in found] == [EVERON, ARLAND, EDEN, *keys]
        assert sum(len(key) + 1 for key in keys) > 3 * 1015
        await client.close()


# --- changing the scenario ------------------------------------------------------------------


async def test_the_name_is_sent_in_lower_case() -> None:
    async with make() as server:
        client = adapter(server)
        await client.change_map(MapRef(ARLAND))
        assert sent(server) == ["#reload " + ARLAND.lower()]
        assert server.loaded == ARLAND
        assert (await client.query()).map == MapRef(ARLAND, "Arland", "Conflict")
        await client.close()


async def test_a_scenario_that_loads_refuses_the_next_and_the_shown_one_stays() -> None:
    async with make() as server:
        client = adapter(server)
        server.loading = True
        with pytest.raises(CommandRejectedError, match="loads a scenario"):
            await client.change_map(MapRef(EDEN))
        assert (await client.query()).map == MapRef(EVERON, "Everon", "Conflict")
        assert server.loaded == EVERON
        await client.close()


@pytest.mark.parametrize(
    "key",
    [
        "Everon",
        "",
        EVERON + "; #shutdown",
        "{ECC61978EDCC2B5A}Missions/a\n#shutdown.conf",
        "{ECC61978EDCC2B5}Missions/a.conf",
        "{ecc61978edcc2b5a}Missions/a.conf",
        "{ECC61978EDCC2B5A}Missions/" + "a" * 200 + ".conf",
    ],
)
async def test_odd_names_are_refused_and_nothing_is_sent(key: str) -> None:
    async with make() as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.change_map(MapRef(key))
        assert server.commands == []
        await client.close()


async def test_a_restart_runs_the_scenario_again() -> None:
    async with make() as server:
        client = adapter(server)
        await client.restart(RestartMode.HARD)
        assert (server.restarts, sent(server)) == (1, ["#restart"])
        with pytest.raises(UnsupportedError):
            await client.restart(RestartMode.SOFT)
        server.loading = True
        with pytest.raises(CommandRejectedError):
            await client.restart(RestartMode.HARD)
        assert server.restarts == 1
        await client.close()


# --- players --------------------------------------------------------------------------------


async def test_the_players_are_listed_with_their_numbers() -> None:
    async with make() as server:
        client = adapter(server)
        found = await client.list_players()
        assert [(item.id, item.name, item.can_kick, item.can_ban) for item in found] == [
            ("1", "Anna", True, True),
            ("2", "Bernd", True, True),
        ]
        await client.close()


async def test_a_name_with_the_separator_in_it_is_read_whole() -> None:
    async with make() as server:
        server.players["Cem ; the Third"] = "id-cem"
        client = adapter(server)
        found = await client.list_players()
        assert [(item.id, item.name) for item in found][2:] == [("3", "Cem ; the Third")]
        assert found[2].can_kick
        await client.close()


async def test_a_name_that_forges_a_line_leaves_both_without_a_way_to_remove() -> None:
    async with make() as server:
        server.players["Dora\n1 ; forged ; Anna"] = "id-dora"
        client = adapter(server)
        found = await client.list_players()
        assert [item.name for item in found if item.can_kick] == ["Bernd", "Dora"]
        assert [item.name for item in found if item.can_ban] == ["Bernd", "Dora"]
        assert len(found) == 4
        assert {item.id for item in found}.issuperset({"1", "2", "3"})
        for item in found:
            if item.name == "Anna":
                assert not item.can_kick
                assert not item.can_ban
        forged = next(item for item in found if item.id not in {"1", "2", "3"})
        with pytest.raises(CommandRejectedError):
            await client.kick(forged)
        assert server.kicked == {}
        await client.close()


async def test_a_line_that_cannot_be_read_is_a_protocol_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with make() as server:
        monkeypatch.setattr(
            server, "run", lambda command: "Players on server: [x]\n1 ; id ; Anna\nthis is no line"
        )
        client = adapter(server)
        with pytest.raises(ProtocolError):
            await client.list_players()
        monkeypatch.setattr(server, "run", lambda command: "Something else")
        with pytest.raises(ProtocolError):
            await client.list_players()
        await client.close()


async def test_a_player_is_kicked_by_number() -> None:
    async with make() as server:
        client = adapter(server)
        anna, _ = await client.list_players()
        await client.kick(anna, "ignored")
        assert server.kicked == {"id-anna": ""}
        assert sent(server) == ["#players", "#players", "#kick 1"]
        await client.close()


async def test_a_player_is_banned_by_number_and_the_late_answer_is_waited_for() -> None:
    async with make() as server:
        client = adapter(server)
        _, bernd = await client.list_players()
        await client.ban(bernd, 'too "loud"\nquit')
        assert server.banned == {"id-bernd": "too loud quit"}
        assert sent(server)[-1] == "#ban create 2 0 too loud quit"
        await client.close()


async def test_a_ban_without_a_reason_names_lanpilot() -> None:
    async with make() as server:
        client = adapter(server)
        anna, _ = await client.list_players()
        await client.ban(anna, '"\n"')
        assert server.banned == {"id-anna": "LANPilot"}
        await client.close()


async def test_somebody_else_with_the_number_is_not_removed() -> None:
    async with make() as server:
        client = adapter(server)
        anna, _ = await client.list_players()
        del server.players["Anna"]
        for action in (client.kick, client.ban):
            with pytest.raises(CommandRejectedError, match="Anna"):
                await action(anna)
        assert server.kicked == {}
        assert server.banned == {}
        assert all(not item.startswith(("#kick", "#ban")) for item in sent(server))
        await client.close()


async def test_a_player_who_has_gone_is_not_removed() -> None:
    async with make() as server:
        client = adapter(server)
        _, bernd = await client.list_players()
        server.players.clear()
        with pytest.raises(CommandRejectedError, match="Bernd"):
            await client.kick(bernd)
        assert sent(server) == ["#players", "#players"]
        await client.close()


@pytest.mark.parametrize("number", ["", "0", "-1", "1 ; 2", "?3", "01x", "1234567", " 1"])
async def test_a_number_that_is_none_is_refused_without_a_word_to_the_server(number: str) -> None:
    async with make() as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.kick(Player(id=number, name="Anna"))
        with pytest.raises(CommandRejectedError):
            await client.ban(Player(id=number, name="Anna"))
        assert server.commands == []
        await client.close()


async def test_a_refusal_of_the_server_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    async with make() as server:
        client = adapter(server)
        anna, _ = await client.list_players()
        original = server.run
        monkeypatch.setattr(
            server,
            "run",
            lambda command: "Player not found" if "#kick" in command else original(command),
        )
        with pytest.raises(CommandRejectedError, match="Player not found"):
            await client.kick(anna)
        await client.close()


# --- console --------------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["players", "#players", "  #players  "])
async def test_the_console_takes_commands_with_and_without_the_hash(command: str) -> None:
    async with make() as server:
        client = adapter(server)
        answer = await client.console(command)
        assert answer.startswith("Players on server:")
        assert "Anna" in answer
        assert sent(server) == ["#players"]
        await client.close()


@pytest.mark.parametrize(
    "command", ["shutdown", "#shutdown", "# shutdown", "#Shutdown", "SHUTDOWN", "#  shutdown now"]
)
async def test_the_console_does_not_end_the_server(command: str) -> None:
    async with make() as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.console(command)
        assert server.commands == []
        assert server.stops == 0
        await client.close()


async def test_an_unknown_command_returns_the_servers_text() -> None:
    async with make() as server:
        client = adapter(server)
        assert await client.console("nosuch thing") == "unknown command 'nosuch thing'"
        assert await client.console("#restart") == ""
        await client.close()


async def test_the_list_of_bans_waits_for_its_late_answer() -> None:
    async with make() as server:
        client = adapter(server)
        assert await client.console("ban list") == "Server has no bans to list."
        anna, _ = await client.list_players()
        await client.ban(anna)
        assert await client.console("#ban list 1") == "id-anna"
        await client.close()


@pytest.mark.parametrize("command", ["x" * 900, "players\n#shutdown", "players\r#kick 1", "a\x00b"])
async def test_a_command_that_is_too_long_or_has_lines_is_refused(command: str) -> None:
    async with make() as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.console(command)
        assert server.commands == []
        await client.close()


# --- transport ------------------------------------------------------------------------------


def test_a_packet_is_made_and_read() -> None:
    example = b"BECw\xd6{\xff\x00secret-word"
    assert packet(b"\x00secret-word") == example
    assert payload_of(example) == b"\x00secret-word"
    assert payload_of(packet(b"\x02\x07text")) == b"\x02\x07text"


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"BE",
        b"BECw\xd6{\xff",
        b"BECw\xd6{",
        b"XECw\xd6{\xff\x00secret-word",
        b"BECw\xd6{\xfe\x00secret-word",
        b"BECw\xd6\x7c\xff\x00secret-word",
        b"BECw\xd6{\xff\x00secret-worD",
    ],
)
def test_damaged_data_is_no_packet(data: bytes) -> None:
    assert payload_of(data) is None


def test_the_parts_of_an_answer_are_joined() -> None:
    assert join_parts([]) == b""
    assert join_parts([b"one", b"two", b"three"]) == b"one\ntwo\nthree"
    full = b"x" * battleye.FULL_PART_BYTES
    assert join_parts([full, b"rest"]) == full + b"rest"
    lines = b"a\n" + b"y" * (battleye.FULL_PART_BYTES - 2)
    assert join_parts([lines, b"next"]) == lines + b"\nnext"


async def test_a_wrong_password_is_refused_and_asked_once() -> None:
    async with make() as server:
        link = rcon(server, "wrong-word")
        for _ in range(3):
            with pytest.raises(AuthenticationError):
                await link.execute("#players")
        assert server.bad_passwords == 1
        assert server.logins == 0
        await link.close()


async def test_nothing_that_answers_is_unreachable() -> None:
    async with make() as server:
        server.mangle = lambda data: None
        link = rcon(server, seconds=0.3)
        with pytest.raises(ServerUnreachableError):
            await link.execute("#players")
        await link.close()


async def test_a_closed_port_is_unreachable() -> None:
    async with make() as server:
        link = rcon(server, seconds=0.5)
        await server.stop()
        with pytest.raises(ServerUnreachableError):
            await link.execute("#players")
        await link.close()


async def test_lost_command_datagrams_are_sent_again() -> None:
    async with make() as server:
        link = rcon(server)
        await link.execute("#players")
        server.drop = 3
        assert (await link.execute("#players")).startswith("Players on server:")
        assert sent(server) == ["#players", "#players"]
        assert server.logins == 1
        await link.close()


async def test_lost_messages_are_sent_again_by_the_server() -> None:
    async with make() as server:
        link = rcon(server)
        server.lose = 4
        answer = await link.execute("#players")
        assert answer.count("\n") == 2
        assert sent(server) == ["#players"]
        await link.close()


async def test_repeated_messages_count_once() -> None:
    async with make() as server:
        server.duplicate = True
        server.replay_old = True
        link = rcon(server)
        for _ in range(3):
            answer = await link.execute("#players")
            assert answer.splitlines()[1:] == ["1 ; id-anna ; Anna", "2 ; id-bernd ; Bernd"]
        await link.close()


async def test_noise_and_a_mangled_datagram_do_no_harm() -> None:
    async with make() as server:
        server.noise = [b"", b"BE", b"garbage" * 20, packet(b"\x02"), packet(b"\x07\x01zz")]
        seen = 0

        def mangle(data: bytes) -> bytes | None:
            nonlocal seen
            seen += 1
            return data[:-1] + b"?" if seen % 4 == 3 else data

        server.mangle = mangle
        link = rcon(server)
        for _ in range(3):
            answer = await link.execute("#players")
            assert answer.splitlines()[1:] == ["1 ; id-anna ; Anna", "2 ; id-bernd ; Bernd"]
        assert seen > 6
        await link.close()


async def test_the_numbers_wrap_after_256_commands() -> None:
    async with make() as server:
        link = rcon(server)
        for _ in range(140):
            assert (await link.execute("#restart")) == ""
        assert server.restarts == 140
        assert server.logins == 1
        await link.close()


async def test_a_forgotten_client_logs_in_again_after_the_idle_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with make() as server:
        monkeypatch.setattr(battleye, "IDLE_LOGIN_SECONDS", 0.2)
        link = rcon(server)
        await link.execute("#restart")
        server.restart_process()
        await asyncio.sleep(0.3)
        assert await link.execute("#restart") == ""
        assert server.logins == 2
        await link.close()


async def test_a_forgotten_client_within_the_idle_time_fails_once() -> None:
    async with make() as server:
        link = rcon(server, seconds=0.3)
        await link.execute("#restart")
        server.restart_process()
        with pytest.raises(ServerUnreachableError):
            await link.execute("#restart")
        assert await link.execute("#restart") == ""
        assert server.logins == 2
        await link.close()


async def test_an_answer_that_is_too_long_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    async with make() as server:
        monkeypatch.setattr(battleye, "MAX_ANSWER_BYTES", 500)
        server.scenarios.extend(
            (f"{{{index:016X}}}Missions/Long_Scenario_Number_{index}.conf", "#x")
            for index in range(40)
        )
        link = rcon(server)
        with pytest.raises(ProtocolError):
            await link.execute("#missions")
        assert await link.execute("#restart") == ""
        assert server.logins == 2
        await link.close()


# --- LAN scan -------------------------------------------------------------------------------


async def test_the_scan_finds_it(monkeypatch: pytest.MonkeyPatch) -> None:
    async with make() as server:
        monkeypatch.setattr(reforger, "QUERY_PORT", server.port)
        (found,) = await ReforgerAdapter.discover(HERE, 0.3)
        assert (found.adapter_id, found.host, found.port) == ("reforger", "127.0.0.1", server.port)
        assert found.name == "LANPilot test"


async def test_the_scan_ignores_a_server_with_a_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    async with make() as server:
        monkeypatch.setattr(reforger, "QUERY_PORT", server.port)
        plain: Callable[[], bytes] = server.info
        named = plain().replace(b"\x00\x00ArmaReforger", b"\x00arma3\x00ArmaReforger")
        assert named != plain()
        monkeypatch.setattr(server, "info", lambda: named)
        assert await ReforgerAdapter.discover(HERE, 0.3) == []
