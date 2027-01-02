"""Minecraft: status, query, RCON one packet at a time and the adapter (docs/games/minecraft.md)."""

from __future__ import annotations

import json
import struct
from collections.abc import AsyncIterator
from ipaddress import IPv4Network

import pytest
from pydantic import SecretStr

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    DiscoveredServer,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.core.commands import clean_commands
from lanpilot.core.transports import minecraft
from lanpilot.core.transports.source_rcon import SourceRcon
from lanpilot.games.minecraft import adapter as minecraft_adapter
from lanpilot.games.minecraft.adapter import (
    MinecraftAdapter,
    MinecraftConnection,
    clean_reason,
    command_name,
    parse_load,
    parse_players,
)
from lanpilot.games.minecraft.commands import parse_help
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.minecraft import SPLIT_AT, MinecraftSimulator

PASSWORD = "minecraft-s3cret"
UUID = "724ad266-8660-3a08-bd73-7604f9fd7785"


@pytest.fixture
async def server() -> AsyncIterator[MinecraftSimulator]:
    async with MinecraftSimulator(password=PASSWORD, players=("Anna", "Bernd_2")) as simulator:
        yield simulator


def rcon(server: MinecraftSimulator, password: str = PASSWORD) -> SourceRcon:
    return SourceRcon(
        "127.0.0.1", server.rcon_port, password, timeout_seconds=0.5, one_at_a_time=True
    )


def adapter(
    server: MinecraftSimulator, password: str = PASSWORD, *, restarts: bool = False
) -> MinecraftAdapter:
    return MinecraftAdapter(
        MinecraftConnection(
            host="127.0.0.1",
            port=server.port,
            rcon_port=server.rcon_port,
            rcon_password=SecretStr(password),
            restarts_itself=restarts,
        )
    )


# --- RCON ----------------------------------------------------------------------------------


async def test_short_answers_take_one_packet_on_one_connection(server: MinecraftSimulator) -> None:
    client = rcon(server)
    assert await client.execute("difficulty") == "The difficulty is Easy"
    assert (await client.execute("nonsense")).startswith("Unknown or incomplete command")
    await client.close()
    assert server.connections == 1
    assert server.commands == ["difficulty", "nonsense"]


async def test_the_usual_end_marker_makes_the_server_hang_up(server: MinecraftSimulator) -> None:
    client = SourceRcon("127.0.0.1", server.rcon_port, PASSWORD, timeout_seconds=0.5)
    with pytest.raises(ServerUnreachableError):
        await client.execute("difficulty")


@pytest.mark.parametrize("length", [SPLIT_AT - 1, SPLIT_AT, SPLIT_AT + 1, 3 * SPLIT_AT])
async def test_long_answers_arrive_complete(
    server: MinecraftSimulator, monkeypatch: pytest.MonkeyPatch, length: int
) -> None:
    text = "ä" * length
    monkeypatch.setattr(server, "run", lambda command: text if command == "long" else "short")
    client = rcon(server)
    assert await client.execute("long") == text
    assert await client.execute("next") == "short"  # nothing of the first answer is left over
    await client.close()
    assert server.connections == 1


async def test_commands_the_server_could_not_read_are_refused(server: MinecraftSimulator) -> None:
    client = rcon(server)
    with pytest.raises(CommandRejectedError):
        await client.execute("say " + "€" * 500)  # 504 characters, but 1504 bytes
    await client.close()
    assert server.commands == []


async def test_a_wrong_password_is_sent_only_once(server: MinecraftSimulator) -> None:
    client = rcon(server, "wrong")
    for _ in range(3):
        with pytest.raises(AuthenticationError):
            await client.execute("list")
    assert server.bad_passwords == 1


# --- status --------------------------------------------------------------------------------


def test_the_status_request_is_the_measured_one() -> None:
    request = minecraft.status_request("192.0.2.10", 25565)
    assert request.hex(" ") == (
        "14 00 ff ff ff ff 0f 0a 31 39 32 2e 30 2e 32 2e 31 30 63 dd 01 01 00"
    )


@pytest.mark.parametrize(
    ("component", "text"),
    [
        ("A Minecraft Server", "A Minecraft Server"),
        ("§aOld §lserver\nsecond line", "Old server second line"),
        ({"text": "§aOld"}, "Old"),
        ({"text": "", "extra": ["A ", {"text": "B", "extra": [{"text": "C"}]}]}, "A BC"),
        (["A", {"text": "B"}], "AB"),
        ({"translate": "multiplayer.title"}, "multiplayer.title"),
        ("§x§3§4§9§f§d§aName", "Name"),
        ("bell\x07 and\u2028line", "bell and line"),
        (None, ""),
        (17, ""),
    ],
)
def test_text_components(component: object, text: str) -> None:
    assert minecraft.plain_text(component) == text


def test_huge_text_components_are_cut() -> None:
    deep: object = "x"
    for _ in range(50):
        deep = {"extra": [deep]}
    assert minecraft.plain_text(deep) == ""
    assert len(minecraft.plain_text({"extra": ["y" * 1000] * 10_000})) == 100


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"[]",
        b"null",
        b"not json",
        b"\xff\xfe",
        b'{"description": "x"}',
        b'{"version": {"name": "1"}, "players": {"online": "3"}}',
        b'{"version": {"name": "1"}, "players": {"online": true}}',
        b"[" * 100_000,
    ],
)
async def test_odd_status_answers_are_protocol_errors(
    server: MinecraftSimulator, raw: bytes
) -> None:
    server.raw_status = raw
    with pytest.raises(ProtocolError):
        await adapter(server).query()


async def test_a_starting_server_is_not_ready(server: MinecraftSimulator) -> None:
    server.raw_status = b"{}"
    with pytest.raises(ServerUnreachableError, match="still starting"):
        await adapter(server).query()


async def test_a_status_without_players(server: MinecraftSimulator) -> None:
    server.raw_status = b'{"version": {"name": "26.4.1"}, "description": "x"}'
    status = await adapter(server).query()
    assert (status.players, status.max_players) == (0, 0)


async def test_status(server: MinecraftSimulator) -> None:
    server.motd = {"text": "§bLAN §lparty"}
    client = adapter(server)
    status = await client.query()
    await client.close()
    assert status.name == "LAN party"
    assert (status.players, status.max_players) == (2, 20)
    assert status.map == MapRef("world", name="World")
    assert status.load == {"TPS": 20.0, "ms/tick": 12.5}
    assert status.details == {"Version": "26.4.1", "Difficulty": "Easy"}


async def test_status_works_without_rcon(server: MinecraftSimulator) -> None:
    client = adapter(server, "wrong")
    for _ in range(3):
        status = await client.query()
        assert status.details == {"Version": "26.4.1"}
        assert status.load == {}
    assert server.bad_passwords == 1
    with pytest.raises(AuthenticationError):  # which is how operators learn about it
        await client.list_maps()


async def test_a_slow_console_does_not_hold_up_the_status(
    server: MinecraftSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def never(self: SourceRcon, command: str) -> str:
        raise TimeoutError

    monkeypatch.setattr(SourceRcon, "execute", never)
    assert (await adapter(server).query()).players == 2


@pytest.mark.parametrize(
    ("answer", "load"),
    [
        (
            "The game is running, but can't keep up with the target tick rate"
            "Target tick rate: 20.0 per second.\nAverage time per tick: 100.0ms (Target: 50.0ms)",
            {"TPS": 10.0, "ms/tick": 100.0},
        ),
        ("Target tick rate: 20.0 per second.\nAverage time per tick: 0.0ms", {"TPS": 20.0}),
        ("Unknown command. Try /help for a list of commands", {}),
        ("", {}),
    ],
)
def test_load(answer: str, load: dict[str, float]) -> None:
    found = parse_load(answer)
    assert {name: found[name] for name in load} == load
    assert bool(found) == bool(load)


# --- adapter -------------------------------------------------------------------------------


@pytest.mark.parametrize("paper", [False, True])
async def test_minecraft_fulfils_the_contract(paper: bool) -> None:
    async with MinecraftSimulator(password=PASSWORD, paper=paper, players=("Anna",)) as server:
        await check_adapter(adapter(server, restarts=True))
        assert server.stops == 1
        assert server.messages[0] == "[Server] hello"
        assert server.messages[1] == '[Server] a "quote"; quit // $x % \\ | äöü €'


def test_minecraft_is_registered() -> None:
    assert load_registry().get("minecraft") is MinecraftAdapter


async def test_players_are_listed_without_the_prefix_of_their_team(
    server: MinecraftSimulator,
) -> None:
    server.prefixes["Anna"] = "[Red, 1] "
    client = adapter(server)
    assert await client.list_players() == [
        Player(id="Anna", name="Anna"),
        Player(id="Bernd_2", name="Bernd_2"),
    ]
    await client.close()


async def test_a_plugin_with_a_list_of_its_own() -> None:
    async with MinecraftSimulator(
        password=PASSWORD, paper=True, players=("Anna",), list_plugin=True
    ) as server:
        client = adapter(server)
        assert [player.name for player in await client.list_players()] == ["Anna"]
        await client.close()


async def test_a_list_nobody_can_read_is_an_error() -> None:
    async with MinecraftSimulator(password=PASSWORD, list_plugin=True) as server:
        client = adapter(server)
        with pytest.raises(ProtocolError):
            await client.list_players()
        await client.close()


@pytest.mark.parametrize(
    "answer",
    [
        f"There are 1 of a max of 5 players online: Alt_1 ({UUID})",
        f"There are 1 of a max 5 players online: Alt_1 ({UUID})",
        f"There are 1/5 players online:Alt_1 ({UUID})",  # before 1.13
        f"§6There are 1/5 players online:\nAlt_1 ({UUID})\n",
    ],
)
def test_the_wordings_of_the_player_list(answer: str) -> None:
    assert parse_players(answer) == [Player(id="Alt_1", name="Alt_1")]


def test_names_that_cannot_go_into_a_command_get_no_buttons() -> None:
    players = parse_players(f"There are 1 of a max of 5 players online: @a[x=1] ({UUID})")
    assert players == [Player(id="@a[x=1]", name="@a[x=1]", can_kick=False, can_ban=False)]


async def test_kick_and_ban_never_name_other_players(server: MinecraftSimulator) -> None:
    client = adapter(server)
    await client.kick(Player(id="Anna", name="Anna"), 'too loud @a "ä" §4\u2028x')
    await client.ban(Player(id="Bernd_2", name="Bernd_2"))
    await client.close()
    assert server.commands == ['kick Anna too loud a "ä" 4 x', "ban Bernd_2"]
    assert server.kicked["Anna"] == 'too loud a "ä" 4 x'
    assert list(server.banned) == ["Bernd_2"]


@pytest.mark.parametrize("old", [False, True])
async def test_kicking_somebody_who_left(old: bool) -> None:
    async with MinecraftSimulator(password=PASSWORD, old=old) as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError, match="Anna"):
            await client.kick(Player(id="Anna", name="Anna"))
        await client.close()


@pytest.mark.parametrize("name", ["@a", "Anna reason", "a\nstop", "", 'x"', "ä"])
async def test_names_that_would_change_the_command(server: MinecraftSimulator, name: str) -> None:
    client = adapter(server)
    for remove in (client.kick, client.ban):
        with pytest.raises(CommandRejectedError):
            await remove(Player(id=name, name=name))
    assert server.commands == []


def test_reasons_are_short_and_plain() -> None:
    assert clean_reason("  a\tb\n@e[type=cow] ") == "a b e[type=cow]"
    assert len(clean_reason("x" * 500)) == 100


async def test_messages_are_taken_literally(server: MinecraftSimulator) -> None:
    client = adapter(server)
    text = 'mail @peter "q" \\ äöü 😀 {"x":1}'
    await client.say(text)
    server.players.clear()
    await client.say("nobody is there")  # no error
    await client.close()
    assert server.messages == [f"[Server] {text}"]


async def test_the_longest_message_fits(server: MinecraftSimulator) -> None:
    client = adapter(server)
    await client.say("😀" * client.chat_max_length)
    await client.close()
    assert len(server.messages) == 1


async def test_a_server_without_tellraw(
    server: MinecraftSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "run", lambda command: "Unknown command. Try /help")
    client = adapter(server)
    with pytest.raises(CommandRejectedError, match="tellraw"):
        await client.say("hello")
    await client.close()


@pytest.mark.parametrize("line", ["stop", "/stop", " STOP now", "minecraft:stop", "/restart"])
async def test_the_console_does_not_stop_the_server(server: MinecraftSimulator, line: str) -> None:
    with pytest.raises(CommandRejectedError):
        await adapter(server).console(line)
    assert server.commands == []


async def test_the_console_shows_no_formatting_codes(
    server: MinecraftSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "run", lambda command: "§6TPS: §a20.0§r\n")
    client = adapter(server)
    assert await client.console("/tps") == "TPS: 20.0\n"
    await client.close()


def test_command_names() -> None:
    assert command_name("/minecraft:Kick Anna") == "kick"
    assert command_name("  ") == ""


async def test_restart_needs_to_be_switched_on(server: MinecraftSimulator) -> None:
    client = adapter(server)
    with pytest.raises(CommandRejectedError):
        await client.restart(RestartMode.HARD)
    assert server.commands == []


async def test_restart_reports_a_wrong_password(server: MinecraftSimulator) -> None:
    with pytest.raises(AuthenticationError):
        await adapter(server, "wrong", restarts=True).restart(RestartMode.HARD)
    assert server.stops == 0


# --- command list --------------------------------------------------------------------------


@pytest.mark.parametrize("paper", [False, True])
async def test_command_list(paper: bool) -> None:
    async with MinecraftSimulator(password=PASSWORD, paper=paper) as server:
        client = adapter(server)
        found = {item.name: item for item in clean_commands(await client.list_commands()).commands}
        await client.close()
    assert found["kick"].arguments == "<targets> [<reason>]"
    assert found["kick"].description == "Remove a player from the server"
    assert found["xp"].description == "Same as experience"
    assert len(found["gamerule"].arguments) == 160
    assert ("tps" in found) is paper
    assert not {"stop", "restart", "minecraft:kick", "bukkit:plugins"} & set(found)


async def test_command_list_in_pages() -> None:
    async with MinecraftSimulator(password=PASSWORD, old=True) as server:
        client = adapter(server)
        found = {item.name: item.arguments for item in (await client.list_commands()).commands}
        await client.close()
    assert found == {
        "ban": "<name> [reason ...]",
        "kill": "<player>",
        "kick": "<player> [reason ...]",
        "list": "",
    }


async def test_no_command_list(server: MinecraftSimulator, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "run", lambda command: "")
    client = adapter(server)
    with pytest.raises(ProtocolError):
        await client.list_commands()
    await client.close()


def test_help_without_commands() -> None:
    assert parse_help("") == []


# --- LAN scan ------------------------------------------------------------------------------


async def test_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    async with (
        MinecraftSimulator(motd="§aFirst", version="1.20.1") as first,
        MinecraftSimulator(motd="Second", paper=True) as second,
    ):
        monkeypatch.setattr(minecraft_adapter, "SCAN_PORTS", (first.query_port, second.query_port))
        found = await MinecraftAdapter.discover([IPv4Network("127.0.0.1/32")], 0.2)
    assert sorted(found, key=lambda item: item.name or "") == [
        DiscoveredServer("minecraft", "127.0.0.1", first.port, "First", "1.20.1"),
        DiscoveredServer("minecraft", "127.0.0.1", second.port, "Second", "Paper 26.4.1"),
    ]


def test_the_query_number_may_be_negative() -> None:
    session = struct.pack(">I", minecraft.QUERY_SESSION)
    assert minecraft.query_request(b"\x09" + session + b"-5\x00") == (
        b"\xfe\xfd\x00" + session + b"\xff\xff\xff\xfb" + bytes(4)
    )


@pytest.mark.parametrize("number", [b"", b"x", b"99999999999", b"4000000000", b"1 2"])
def test_odd_query_numbers(number: bytes) -> None:
    session = struct.pack(">I", minecraft.QUERY_SESSION)
    assert minecraft.query_request(b"\x09" + session + number + b"\x00") is None


@pytest.mark.parametrize(
    "fields",
    [
        b"",
        b"hostname\x00x\x00\x00",
        b"game_id\x00MINECRAFT\x00hostport\x00x\x00\x00",
        b"\x00" * 900,
    ],
)
def test_odd_query_answers(fields: bytes) -> None:
    assert minecraft.parse_query(minecraft.FULL_REPLY + fields) is None
    assert minecraft.parse_query(fields) is None


def test_simulator_status_is_json(server: MinecraftSimulator) -> None:
    assert json.loads(server.status())["version"]["name"] == "26.4.1"
