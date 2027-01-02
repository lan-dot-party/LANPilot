"""The commands of a server's console: reading each game's list, and the overview in the web
interface that feeds the suggestions."""

import dataclasses

import pytest
from fastapi.testclient import TestClient

from lanpilot.core import actions
from lanpilot.core.adapters import CommandList, ConsoleCommand, ServerUnreachableError
from lanpilot.core.adapters.registry import load_registry
from lanpilot.core.commands import MAX_COMMANDS, clean_commands, ends_server
from lanpilot.games.demo import DemoAdapter
from lanpilot.games.eldewrito import parse_help as parse_eldewrito_help
from lanpilot.games.factorio.adapter import parse_help as parse_factorio_help
from lanpilot.games.quake3.commands import parse_commands, parse_variables, reported_total
from lanpilot.games.unreal import commands as unreal
from lanpilot.games.valve.commands import parse_goldsrc_lists, parse_source_list
from lanpilot.testing import command_lists as lists
from tests.conftest import ClientFactory, Query
from tests.test_live import post, switch_user
from tests.test_players import demo
from tests.test_players import users as users  # the fixture

Commands = dict[str, ConsoleCommand]


def by_name(commands: list[ConsoleCommand]) -> Commands:
    found = {item.name: item for item in commands}
    assert len(found) == len(commands)
    assert "hunter2" not in repr(commands)
    return found


# --- the lists of the games ----------------------------------------------------------------


def test_source_list() -> None:
    found = by_name(parse_source_list(lists.SOURCE_CVARLIST))

    assert len(found) == 9
    assert found["changelevel"] == ConsoleCommand(
        "changelevel", "", "Change server to the specified map"
    )
    assert found["sv_gravity"].variable and found["sv_gravity"].description == "World gravity."
    assert found["sv_infinite_ammo"].cheat and not found["sv_gravity"].cheat
    assert found["ai_block_damage"].description == ""
    assert found["host_thread_mode"].description.startswith("Run the host in threaded mode, (0")
    assert found["rcon_password"].description == "remote console password."


def test_cs2_list() -> None:
    found = by_name(parse_source_list(lists.CS2_CVARLIST))

    assert list(found) == ["_record", "adsp_debug", "mp_timelimit"]
    assert found["_record"].cheat and not found["_record"].variable
    assert found["mp_timelimit"].variable and not found["mp_timelimit"].cheat


def test_goldsrc_lists() -> None:
    found = by_name(parse_goldsrc_lists(lists.GOLDSRC_CMDLIST, lists.GOLDSRC_CVARLIST))

    # The server cuts names off after 16 characters: known ones are completed.
    assert "richpresence_gamemode" in found
    assert {"bot_nav_toggle_place_mode", "bot_nav_toggle_place_painting"} <= set(found)
    assert "16 characters" in found["plugin_with_a_lo"].description
    assert found["changelevel"].arguments == "<map>" and not found["changelevel"].variable
    assert found["mp_timelimit"].variable and found["mp_timelimit"].description
    assert found["sv_allow_shaders"].variable
    assert not {"--------------", "Command", "CVar"} & set(found)


def test_sven_coop_does_not_shorten_names() -> None:
    found = by_name(parse_goldsrc_lists(lists.SVENCOOP_CMDLIST, lists.GOLDSRC_CVARLIST))

    assert {"as_fs_validate_file_usage", "rebuildsoundcachefile", "changelevel"} <= set(found)
    assert not any("16 characters" in str(command.description) for command in found.values())


def test_quake3_lists() -> None:
    commands = by_name(parse_commands(lists.QUAKE3_CMDLIST))
    variables = by_name(parse_variables([lists.quake3_variable_list("cvar")]))

    assert list(commands) == ["cmdlist", "status", "set", "touchFile", "map", "kick", "quit"]
    assert commands["kick"].arguments and commands["kick"].description
    assert list(variables) == [name for _, name, _ in lists.QUAKE3_VARIABLES]
    assert variables["g_speed"].cheat and not variables["sv_cheats"].cheat
    assert reported_total([lists.quake3_variable_list("dvar")]) == 5


@pytest.mark.parametrize("style", ["rtcw", "etlegacy"])
def test_variable_lists_of_the_wolfenstein_games(style: str) -> None:
    listing = lists.quake3_variable_list("cvar", style=style, user=(("d6", "map x"),))
    variables = by_name(parse_variables([listing]))

    names = [name for _, name, _ in lists.QUAKE3_VARIABLES]
    assert list(variables) == names + (["d6"] if style == "rtcw" else [])
    assert variables["g_speed"].cheat and not variables["sv_cheats"].cheat
    assert "hunter2" not in repr(variables)  # values are never kept
    assert reported_total([listing]) == len(variables)


def test_et_legacy_describes_its_commands() -> None:
    commands = by_name(parse_commands(lists.ETLEGACY_CMDLIST))

    assert str(commands["weapalt"].description) == "Switches to the alternative weapon."
    assert {"cmdlist", "map_restart", "kick"} <= set(commands)
    assert commands["map_restart"].description


def test_a_total_that_counts_all_variables() -> None:
    listing = lists.quake3_variable_list("cvar", "g_*", whole_total=True)

    assert [item.name for item in parse_variables([listing])] == ["g_gametype", "g_speed"]
    assert reported_total([listing]) == len(lists.QUAKE3_VARIABLES)


def test_names_that_lost_a_letter_between_packets_are_left_out() -> None:
    # As World at War sends it: the "m" of "timelimit" is gone.
    packets = [
        '        scr_dm_scorelimit "10"\n        scr_dm_ti',
        'elimit "5"\n        scr_dom_timelimit "0"\n',
        '     sv_fps "20"\n        sv_maxrate "0"\n\n5 total dvars\n',
    ]

    kept = [item.name for item in parse_variables(packets, loses_letters=True)]

    assert kept == ["scr_dm_scorelimit", "scr_dom_timelimit", "sv_maxrate"]


def test_a_name_across_two_packets_is_put_together() -> None:
    packets = ["        sv_host", 'name "x"\n        sv_fps "20"\n']

    assert [item.name for item in parse_variables(packets)] == ["sv_hostname", "sv_fps"]


def test_eldewrito_help_without_values() -> None:
    found = by_name(
        parse_eldewrito_help(
            "Game.Map - Loads a map or map variant\n"
            "Server.Name My - server - The name of the server\n"
            "Server.Password hunter2 - x - The server password\n"
            "Debug.Acrophobia 0 - \n"
            "Command/Variable not found\n"
        )
    )

    assert list(found) == ["Game.Map", "Server.Name", "Server.Password", "Debug.Acrophobia"]
    assert not found["Game.Map"].variable and found["Server.Name"].variable
    assert found["Server.Password"].description == "The server password"


def test_factorio_help() -> None:
    found = by_name(parse_factorio_help(lists.factorio_help("help")))

    assert found["/save"].arguments == "<name>"
    assert found["/h"].description == found["/help"].description != ""
    assert found["/help"].arguments == "<command>"
    tips = by_name(parse_factorio_help(lists.factorio_help("unlock-tips")))["/unlock-tips"]
    assert tips.description == "Unlocks all tips and trick entries."
    assert len(parse_factorio_help(lists.factorio_help("nonsense"))) == 2


def test_every_game_with_a_console_can_list_its_commands() -> None:
    adapters = load_registry().all()

    assert adapters
    for adapter in adapters:
        assert ("console" in adapter.capabilities) == ("command_list" in adapter.capabilities)


@pytest.mark.parametrize(
    "found",
    [unreal.UT99_COMMANDS, unreal.UT2004_COMMANDS, unreal.UT3_COMMANDS, unreal.TOXIKK_COMMANDS],
)
def test_bundled_lists(found: CommandList) -> None:
    assert not found.complete
    assert all(item.description for item in found.commands)
    assert len(clean_commands(found).commands) == len(found.commands)


# --- cleaning ------------------------------------------------------------------------------


def test_lists_are_cleaned_and_sorted() -> None:
    cleaned = clean_commands(
        CommandList(
            [
                ConsoleCommand("say", "<text>\x00", "Two\nlines \x1b[31m" + "x" * 1000),
                ConsoleCommand("kick", variable=True),
                ConsoleCommand("Kick"),
                ConsoleCommand("KICK", variable=True),
                ConsoleCommand("/ban"),
                ConsoleCommand("two words"),
                ConsoleCommand("quit;say"),
                ConsoleCommand('"'),
                ConsoleCommand(""),
                ConsoleCommand("x" * 101),
            ],
            complete=False,
        )
    )

    assert [item.name for item in cleaned.commands] == ["/ban", "Kick", "say"]
    assert not cleaned.complete
    assert cleaned.commands[-1].arguments == "<text>"
    text = cleaned.commands[-1].description
    assert text.startswith("Two lines [31mxxx") and len(text) == 400


def test_lists_are_bounded() -> None:
    many = [ConsoleCommand(f"c{number}") for number in range(MAX_COMMANDS + 10)]

    assert len(clean_commands(CommandList(many)).commands) == MAX_COMMANDS


def test_what_ends_the_server() -> None:
    assert ends_server("quit") and ends_server("Game.Exit")
    assert not ends_server("say") and not ends_server("restart")


# --- web interface -------------------------------------------------------------------------


def commands_page(client: TestClient, server_id: int) -> str:
    answer = client.get(f"/servers/{server_id}/console/commands")
    assert answer.status_code == 200
    return answer.text


def test_overview_for_administrators(users: None, make_client: ClientFactory, query: Query) -> None:
    client, server_id = demo(make_client, query, LANPILOT_ENABLE_CONSOLE="true")

    page = client.get(f"/servers/{server_id}/console").text
    assert f'hx-get="/servers/{server_id}/console/commands"' in page
    assert 'id="command-suggestions"' in page

    fragment = commands_page(client, server_id)
    assert "All commands (4)" in fragment and "<html" not in fragment
    assert '<tr data-name="echo" data-kind="command">' in fragment
    assert "&lt;text&gt;" in fragment and "End the match and load the next map" in fragment
    assert "cannot list all" not in fragment
    # Looking at the list is not an action.
    assert query("SELECT count(*) FROM audit_log WHERE action = 'server.console'") == [(0,)]

    switch_user(client, "olga")
    assert client.get(f"/servers/{server_id}/console/commands").status_code == 403


def test_no_overview_while_the_console_is_off(
    users: None, make_client: ClientFactory, query: Query
) -> None:
    client, server_id = demo(make_client, query)

    assert "console/commands" not in client.get(f"/servers/{server_id}/console").text
    assert client.get(f"/servers/{server_id}/console/commands").status_code == 404


def test_what_a_server_lists_is_escaped_and_marked(
    users: None, make_client: ClientFactory, query: Query, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def list_commands(self: DemoAdapter) -> CommandList:
        return CommandList(
            [
                ConsoleCommand("quit", "<b>", "<script>alert(1)</script>"),
                ConsoleCommand("sv_gravity", variable=True, cheat=True),
            ],
            complete=False,
        )

    monkeypatch.setattr(DemoAdapter, "list_commands", list_commands)
    client, server_id = demo(make_client, query, LANPILOT_ENABLE_CONSOLE="true")

    fragment = commands_page(client, server_id)

    assert "<script>" not in fragment and "&lt;script&gt;" in fragment
    assert "cannot list all of its commands" in fragment
    quits, gravity = fragment.split("<tr ")[1:3]
    assert "ends the server" in quits and "only with cheats" not in quits
    assert 'data-kind="setting"' in gravity and "only with cheats" in gravity
    assert "Project-Id-Version" not in gravity  # an empty description is not translated


def test_the_list_is_kept_for_a_while(
    users: None, make_client: ClientFactory, query: Query, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = 0
    original = DemoAdapter.list_commands

    async def list_commands(self: DemoAdapter) -> CommandList:
        nonlocal asked
        asked += 1
        if asked == 1:
            raise ServerUnreachableError("The server did not answer.")
        return dataclasses.replace(await original(self))

    monkeypatch.setattr(DemoAdapter, "list_commands", list_commands)
    client, server_id = demo(make_client, query, LANPILOT_ENABLE_CONSOLE="true")

    failed = commands_page(client, server_id)
    assert "could not be read: The server did not answer." in failed and "<table" not in failed
    assert "All commands (4)" in commands_page(client, server_id)
    assert "All commands (4)" in commands_page(client, server_id)
    assert asked == 2  # a failure is not kept, an answer is

    monkeypatch.setattr(actions, "COMMAND_LIST_MAX_AGE_SECONDS", 0.0)
    commands_page(client, server_id)
    assert asked == 3


def test_sending_a_command_still_works(
    users: None, make_client: ClientFactory, query: Query
) -> None:
    client, server_id = demo(make_client, query, LANPILOT_ENABLE_CONSOLE="true")

    # Taking a suggestion leaves a space behind the name.
    status, page = post(client, f"/servers/{server_id}/console", command="status ")

    assert status == 200 and "players: 3" in page
