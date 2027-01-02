"""SA-MP, open.mp and Multi Theft Auto against the simulators (docs/games/sanandreas.md)."""

from __future__ import annotations

import asyncio
import re
import socket
import struct
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from ipaddress import IPv4Network
from typing import Any, cast

import pytest
from pydantic import SecretStr, ValidationError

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
from lanpilot.core.transports import mta as mta_transport
from lanpilot.core.transports.mta import (
    LanAnswer,
    MtaWeb,
    lua_text,
    parse_short_status,
    resource_name,
)
from lanpilot.core.transports.samp import SampServer
from lanpilot.games.sanandreas import mta, samp
from lanpilot.games.sanandreas.mta import MtaAdapter, MtaConnection
from lanpilot.games.sanandreas.samp import SampAdapter, SampConnection, parse_modes
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.sanandreas import (
    MTA_LAN_QUESTION,
    MtaPlayer,
    MtaSimulator,
    SampSimulator,
    short_status,
)

PASSWORD = "secret"
SAID = ["hello", 'a "quote"; quit // $x % \\ | äöü €', "x" * 120]


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(SampServer.__init__, "__kwdefaults__", {"seconds": 0.1})
    monkeypatch.setattr(samp, "OBEY_SECONDS", 1.2)
    monkeypatch.setattr(samp, "OBEY_ANSWER_SECONDS", 0.3)
    monkeypatch.setattr(samp, "OBEY_PAUSE_SECONDS", 0.02)
    monkeypatch.setattr(mta, "QUERY_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr(mta, "CHANGE_SECONDS", 1.0)
    monkeypatch.setattr(mta, "LOOK_AGAIN_SECONDS", 0.05)
    yield


@asynccontextmanager
async def samp_pair(
    omp: bool = False, connection: dict[str, object] | None = None, **options: Any
) -> AsyncIterator[tuple[SampServer, SampAdapter, SampSimulator]]:
    # SA-MP must be silent for a while after changemode, or LANPilot takes the mode for missing:
    # the order is over after two missed answers (0.6 s), and the silence must end after that.
    options.setdefault("loading", 0.0 if omp else 0.5)
    own = {
        key: options.pop(key) for key in ("password", "loading", "rcon", "modes") if key in options
    }
    async with SampSimulator(omp=omp, **own) as server:
        for key, value in options.items():
            setattr(server, key, value)
        values: dict[str, object] = {
            "host": "127.0.0.1",
            "port": server.port,
            "rcon_password": SecretStr(PASSWORD),
        }
        adapter = SampAdapter(SampConnection.model_validate(values | (connection or {})))
        try:
            yield SampServer("127.0.0.1", server.port, PASSWORD), adapter, server
        finally:
            await adapter.close()


@asynccontextmanager
async def mta_pair(
    connection: dict[str, object] | None = None, **options: Any
) -> AsyncIterator[tuple[MtaAdapter, MtaSimulator]]:
    async with MtaSimulator(**options) as server:
        values: dict[str, object] = {
            "host": "127.0.0.1",
            "port": server.http_port,
            "query_port": server.query_port,
            "username": "lanpilot",
            "password": SecretStr(PASSWORD),
        }
        adapter = MtaAdapter(MtaConnection.model_validate(values | (connection or {})))
        try:
            yield adapter, server
        finally:
            await adapter.close()


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _Babbler(asyncio.DatagramProtocol):
    """Something else on the port, answering every packet with the same bytes."""

    def __init__(self, answer: bytes) -> None:
        self.answer = answer
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = cast(asyncio.DatagramTransport, transport)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        assert self.transport is not None
        self.transport.sendto(self.answer, addr)


@asynccontextmanager
async def babbler(answer: bytes) -> AsyncIterator[int]:
    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: _Babbler(answer), local_addr=("127.0.0.1", 0), family=socket.AF_INET
    )
    try:
        yield int(transport.get_extra_info("sockname")[1])
    finally:
        transport.close()


# === SA-MP and open.mp ===========================================================================


@pytest.mark.parametrize("omp", [False, True])
async def test_samp_contract(omp: bool) -> None:
    async with samp_pair(omp) as (_, adapter, server):
        await check_adapter(adapter)
    assert SAID[1] in server.said
    assert server.said[-3:] == SAID


@pytest.mark.parametrize("omp", [False, True])
async def test_status_shows_the_server_and_the_mode_by_its_title(omp: bool) -> None:
    async with samp_pair(omp) as (_, adapter, server):
        server.locked = True
        server.join("Ann")
        server.join("Bot", bot=True)
        status = await adapter.query()
    assert (status.name, status.players, status.max_players) == ("LANPilot Test SA-MP", 1, 49)
    assert status.map == MapRef("grandlarc", "Grand Larceny")
    assert status.password_protected is True
    assert dict(status.details) == {"Version": "omp 1.6.7.3218" if omp else "0.3.7-R2"}


async def test_an_unknown_title_is_the_map_unless_the_list_has_one_mode() -> None:
    async with samp_pair() as (_, adapter, server):
        server.current = "roleplay"
        assert (await adapter.query()).map == MapRef("My RP v1")
    async with samp_pair(modes=("roleplay",)) as (_, adapter, server):
        assert (await adapter.query()).map == MapRef("roleplay", "My RP v1")


@pytest.mark.parametrize("omp", [False, True])
async def test_the_title_of_a_loaded_mode_is_learned(omp: bool) -> None:
    async with samp_pair(omp) as (_, adapter, server):
        await adapter.change_map(MapRef("roleplay"))
        assert (await adapter.query()).map == MapRef("roleplay", "My RP v1")
        assert "changemode roleplay" in server.commands


async def test_an_order_for_a_missing_mode_on_openmp_teaches_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(samp, "LOADED_SECONDS", 0.2)
    async with samp_pair(True) as (_, adapter, server):
        await adapter.change_map(MapRef("nothere"))  # open.mp says nothing
        assert (await adapter.query()).map == MapRef("grandlarc", "Grand Larceny")
        await asyncio.sleep(0.3)
        for _ in range(2):
            assert (await adapter.query()).map == MapRef("grandlarc", "Grand Larceny")
        assert server.loads == 0


async def test_a_missing_mode_is_refused_on_samp() -> None:
    async with samp_pair() as (_, adapter, server):
        with pytest.raises(CommandRejectedError, match="nothere"):
            await adapter.change_map(MapRef("nothere"))
        assert server.commands == ["changemode nothere"]


@pytest.mark.parametrize("name", ["a b", "x;y", "../x", "", "a\nb", "-x", "x" * 65])
async def test_mode_names_that_cannot_be_a_command_are_not_sent(name: str) -> None:
    async with samp_pair(True) as (_, adapter, server):
        with pytest.raises(CommandRejectedError):
            await adapter.change_map(MapRef(name))
        assert server.commands == []


async def test_the_order_to_change_is_sent_once_whatever_is_lost() -> None:
    async with samp_pair(True, drop_pings=2) as (_, adapter, server):
        await adapter.change_map(MapRef("roleplay"))
        assert server.commands.count("changemode roleplay") == 1
    async with samp_pair(True, drop_pings=99) as (_, adapter, server):
        with pytest.raises(ServerUnreachableError):
            await adapter.change_map(MapRef("roleplay"))
        assert server.commands == ["changemode roleplay"]


async def test_samp_is_unreachable_while_it_loads_and_shows_the_new_mode_after() -> None:
    async with samp_pair(loading=1.2) as (_, adapter, _server):
        await adapter.change_map(MapRef("lvdm"))
        with pytest.raises(ServerUnreachableError):
            await adapter.query()
        await asyncio.sleep(0.7)
        assert (await adapter.query()).map == MapRef("lvdm", "Ventura's DM~MG")


@pytest.mark.parametrize("omp", [False, True])
async def test_a_hard_restart_loads_the_running_mode_again(omp: bool) -> None:
    async with samp_pair(omp) as (_, adapter, server):
        await adapter.restart(RestartMode.HARD)
        assert (server.loads, server.commands[-1]) == (1, "changemode grandlarc")
        with pytest.raises(UnsupportedError):
            await adapter.restart(RestartMode.SOFT)


async def test_a_restart_needs_the_file_of_the_running_mode() -> None:
    async with samp_pair(True) as (_, adapter, server):
        server.current = "roleplay"
        with pytest.raises(UnsupportedError):
            await adapter.restart(RestartMode.HARD)
        assert server.loads == 0


async def test_players_with_their_numbers_scores_and_bots() -> None:
    async with samp_pair(True) as (_, adapter, server):
        server.join("Ann", score=5, ping=30)
        server.join("Neg", score=-4)
        server.join("Bot", ping=7, bot=True)  # open.mp answers with no ping
        server.join("A\tB", score=9)
        server.extra_lines = ["junk", "5\tx", "abc\tdef\t1\t2", ""]
        assert await adapter.list_players() == [
            Player("0", "Ann", 5, 30),
            Player("1", "Neg", -4, 20),
            Player("2", "Bot", None, None, bot=True),
            Player("3", "AB", 9, 20),
        ]


async def test_more_than_a_hundred_people_have_no_scores_and_are_no_bots() -> None:
    async with samp_pair() as (_, adapter, server):
        for number in range(101):
            server.join(f"p{number}", score=number)
        players = await adapter.list_players()
    assert len(players) == 101
    assert {(item.score, item.bot) for item in players} == {(None, False)}


@pytest.mark.parametrize("omp", [False, True])
@pytest.mark.parametrize("verb", ["kick", "ban"])
async def test_kick_and_ban_use_the_number_of_the_player(omp: bool, verb: str) -> None:
    async with samp_pair(omp) as (_, adapter, server):
        server.join("Ann")
        server.join("Bob")
        await getattr(adapter, verb)(Player("1", "Bob"))
        assert server.removed == [(verb, 1)]
        assert server.commands[-1] == f"{verb} 1"
        assert server.banned == (["192.0.2.11"] if verb == "ban" else [])


@pytest.mark.parametrize("verb", ["kick", "ban"])
async def test_a_number_that_belongs_to_another_name_is_refused(verb: str) -> None:
    async with samp_pair(True) as (_, adapter, server):
        server.join("Ann")
        server.join("Bob")
        for player in (Player("1", "Ann"), Player("9", "Bob")):
            with pytest.raises(CommandRejectedError):
                await getattr(adapter, verb)(player)
        assert set(server.commands) == {"players"}
        server.refuse_removal = True
        with pytest.raises(CommandRejectedError):
            await getattr(adapter, verb)(Player("1", "Bob"))
        assert server.commands[-1] == f"{verb} 1"


async def test_a_wrong_password_is_sent_once_and_never_shown() -> None:
    async with samp_pair(True, connection={"rcon_password": SecretStr("wrong")}) as (
        _,
        adapter,
        server,
    ):
        for _ in range(3):
            with pytest.raises(AuthenticationError) as caught:
                await adapter.list_maps()
            assert "wrong" not in str(caught.value)
        with pytest.raises(AuthenticationError):
            await adapter.query()
        assert server.rejected == 1


@pytest.mark.parametrize("omp", [False, True])
async def test_a_server_without_rcon_says_so(omp: bool) -> None:
    async with samp_pair(omp, rcon=False) as (_, adapter, _server):
        with pytest.raises(AuthenticationError, match="RCON"):
            await adapter.list_maps()


async def test_a_command_is_never_repeated_when_pings_get_lost() -> None:
    async with samp_pair(True, drop_pings=2) as (transport, _, server):
        assert await transport.execute("echo hi") == ["hi"]
        assert server.commands == ["echo hi"]
    async with samp_pair(True, drop_pings=99) as (transport, _, server):
        with pytest.raises(ServerUnreachableError):
            await transport.execute("echo hi")
        assert server.commands == ["echo hi"]


@pytest.mark.parametrize("command", ["", "  ", "a\nb", "a\0b", "x" * 251])
async def test_commands_the_protocol_cannot_carry_are_not_sent(command: str) -> None:
    async with samp_pair() as (transport, _, server):
        with pytest.raises(CommandRejectedError):
            await transport.execute(command)
        assert server.commands == []
        assert await transport.execute("echo " + "x" * 245) == ["x" * 245]


async def test_malformed_answers_are_protocol_errors_and_ignored_by_the_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lengths = struct.pack("<H", 1) + bytes([200]) + b"ab"  # a name beyond the packet
    for letter, body in ((b"i", b"\0\1\0"), (b"i", bytes(5) + b"\xff" * 4 + b"a"), (b"r", lengths)):
        async with samp_pair(True) as (_, adapter, server):
            server.raw[letter] = body
            with pytest.raises(ProtocolError):
                await adapter.query()
            if letter == b"i":
                monkeypatch.setattr(samp, "LAN_PORTS", (server.port,))
                assert await SampAdapter.discover([IPv4Network("127.0.0.1/32")], 0.1) == []
    async with samp_pair(True) as (_, adapter, server):
        server.join("Ann")
        server.raw[b"c"] = lengths
        with pytest.raises(ProtocolError):
            await adapter.list_players()


async def test_nothing_listening_is_unreachable() -> None:
    async with samp_pair(connection={"port": free_udp_port()}) as (_, adapter, _server):
        with pytest.raises(ServerUnreachableError):
            await adapter.query()
        with pytest.raises(ServerUnreachableError):
            await adapter.console("players")


@pytest.mark.parametrize(
    "command",
    ["exit", "EXIT", " exit", "rcon_password x", "rcon 0", "query 0", "rcon.enable false"],
)
async def test_commands_that_stop_or_lock_out_are_refused(command: str) -> None:
    async with samp_pair(True) as (_, adapter, server):
        with pytest.raises(CommandRejectedError):
            await adapter.console(command)
        assert server.commands == []


@pytest.mark.parametrize("omp", [False, True])
async def test_the_password_in_the_answer_of_the_console_is_covered(omp: bool) -> None:
    async with samp_pair(omp) as (_, adapter, _server):
        answer = await adapter.console("varlist")
    assert 'rcon_password = "***"' in answer
    assert PASSWORD not in answer


def test_the_game_modes_are_read_from_both_formats() -> None:
    assert parse_modes(
        [
            'gamemode0 = "grandlarc"  (string)',
            'gamemode1 = "lvdm 1"',
            'gamemode2 = ""',
            "Unknown command or variable: gamemode3",
            'gamemode4 = "../x 1"',
            'gamemode5 = "lvdm 3"',
            'gamemode6 = "a;b 2"',
            'gamemode7 = "12"',
            ' gamemode8 = "late"',
        ]
    ) == ["grandlarc", "lvdm"]
    assert parse_modes(
        ['pawn.main_scripts = "rivershell 1 grandlarc 2 ..bad 7 lvdm 1 lvdm 1"']
    ) == [
        "rivershell",
        "grandlarc",
        "lvdm",
    ]
    assert parse_modes([]) == []


async def test_samp_lan_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    networks = [IPv4Network("127.0.0.1/32")]
    async with (
        samp_pair(True) as (_, _adapter, server),
        babbler(b"not a samp answer") as foreign,
        babbler(b"SAMP") as short,
    ):
        monkeypatch.setattr(samp, "LAN_PORTS", (foreign, short, server.port))
        (found,) = await SampAdapter.discover(networks, 0.2)
    assert (found.host, found.port, found.name, found.game_type) == (
        "127.0.0.1",
        server.port,
        "LANPilot Test SA-MP",
        "Grand Larceny",
    )


# === Multi Theft Auto ============================================================================


async def test_mta_contract() -> None:
    async with mta_pair() as (adapter, server):
        await check_adapter(adapter)
    assert server.said == SAID


async def test_mta_status_names_the_resources() -> None:
    async with mta_pair() as (adapter, server):
        server.players = [MtaPlayer("Ann"), MtaPlayer("Bob")]
        server.mode, server.level = "ctf", "ctf-canals"
        status = await adapter.query()
        assert status.map == MapRef("ctf-canals", None, "ctf")
        assert (status.name, status.players, status.max_players, status.game_type) == (
            "LANPilot Test Multi Theft Auto",
            2,
            16,
            "ctf",
        )
        assert status.password_protected is True
        assert dict(status.details) == {"Version": "1.6"}
        server.mode, server.level = "play", None
        assert (await adapter.query()).map == MapRef("play", None, "play")


@pytest.mark.parametrize("without", ["http", "mapmanager"])
async def test_mta_status_falls_back_to_the_titles(without: str) -> None:
    async with mta_pair() as (adapter, server):
        server.mode, server.level = "ctf", "ctf-canals"
        await adapter.query()
        if without == "http":
            await server.stop_http()
        else:
            server.resources.discard("mapmanager")
        status = await adapter.query()
        assert (status.map, status.game_type) == (MapRef("ctf-canals"), "ctf")
        server.level = None  # the query says "None" then
        status = await adapter.query()
        assert (status.map, status.game_type) == (None, "ctf")


async def test_mta_status_refuses_other_games_and_bad_answers() -> None:
    async with mta_pair() as (adapter, server):
        server.game = "samp"
        with pytest.raises(ProtocolError):
            await adapter.query()
        server.game = "mta"
        for raw in (b"EYE1\x05", b"garbage", b"EYE1" + bytes([200]) + b"x"):
            server.query_raw = raw
            with pytest.raises(ProtocolError):
                await adapter.query()
        server.query_raw = None
        server.flood = True
        with pytest.raises(ServerUnreachableError):
            await adapter.query()


async def test_mta_nothing_listening_is_unreachable() -> None:
    async with mta_pair(connection={"query_port": free_udp_port()}) as (adapter, server):
        with pytest.raises(ServerUnreachableError):
            await adapter.query()
        await server.stop_http()
        with pytest.raises(ServerUnreachableError):
            await adapter.list_maps()


async def test_mta_lists_every_map_with_its_mode_and_modes_without_maps() -> None:
    async with mta_pair() as (adapter, _server):
        assert await adapter.list_maps() == [
            MapRef("assault", None, "assault"),
            MapRef("ctf-canals", None, "ctf"),
            MapRef("ctf-sewer", None, "ctf"),
            MapRef("play", None, "play"),
        ]


async def test_a_list_the_server_cuts_off_is_an_error() -> None:
    async with mta_pair() as (adapter, server):
        server.modes["ctf"] = [f"map{number:05d}" for number in range(6000)]
        with pytest.raises(ProtocolError):
            await adapter.list_maps()


async def test_a_map_the_server_lacks_is_refused_without_a_call() -> None:
    async with mta_pair() as (adapter, server):
        for target in (
            MapRef("nope"),
            MapRef("nope", None, "ctf"),
            MapRef("ctf-canals", None, "play"),
        ):
            with pytest.raises(CommandRejectedError):
                await adapter.change_map(target)
        assert "changeGamemodeByName" not in [call[1] for call in server.calls]
        assert server.loads == 0


async def test_an_unloadable_and_a_stuck_map_are_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mta, "CHANGE_SECONDS", 0.4)
    async with mta_pair() as (adapter, server):
        server.unloadable = {"ctf"}
        with pytest.raises(CommandRejectedError, match="refused"):
            await adapter.change_map(MapRef("ctf-canals"))
        server.unloadable = set()
        server.stuck = True
        with pytest.raises(CommandRejectedError, match="did not load"):
            await adapter.change_map(MapRef("ctf-canals"))
        assert server.mode == "play"


async def test_the_change_waits_for_the_map_to_come() -> None:
    async with mta_pair(map_gap=0.3) as (adapter, server):
        await adapter.change_map(MapRef("ctf-sewer"))
        assert (server.mode, server.level) == ("ctf", "ctf-sewer")
        assert (await adapter.query()).map == MapRef("ctf-sewer", None, "ctf")


async def test_a_map_in_two_modes_is_loaded_with_the_one_asked_for() -> None:
    async with mta_pair() as (adapter, server):
        server.modes["race"] = ["ctf-canals"]
        await adapter.change_map(MapRef("ctf-canals", None, "race"))
        assert (server.mode, server.level) == ("race", "ctf-canals")
        await adapter.change_map(MapRef("ctf-canals"))  # the first one listed
        assert server.mode == "ctf"
        await adapter.change_map(MapRef("ctf-canals", None, "race"))
        await adapter.restart(RestartMode.HARD)
        assert server.loads == 4
        assert server.calls[-1] == ("mapmanager", "getRunningGamemodeMap", [])
        assert [c for c in server.calls if c[1] == "changeGamemodeByName"][-1][2] == [
            "race",
            "ctf-canals",
            True,
        ]


async def test_mta_restart_needs_a_running_mode_and_is_hard_only() -> None:
    async with mta_pair() as (adapter, server):
        with pytest.raises(UnsupportedError):
            await adapter.restart(RestartMode.SOFT)
        server.mode = None
        with pytest.raises(UnsupportedError):
            await adapter.restart(RestartMode.HARD)
        assert server.loads == 0


class _RaggedRows(MtaSimulator):
    def _rows(self) -> list[Any]:
        return [*super()._rows(), ["player", "short"], "junk", ["player", "Z", 1, 1, 1, 1, 1], []]


PLAYERS = [Player("Bob", "Bob", None, 40), Player("#FF0000Ann", "Ann", 5, 30, "Red")]


@pytest.mark.parametrize(
    ("columns", "ragged"),
    [(["name", "score", "Country", "ping"], False), (["ping", "Country", "name", "score"], True)],
)
async def test_mta_players_come_from_the_scoreboard(columns: list[str], ragged: bool) -> None:
    async with mta_pair() as (adapter, server):
        if ragged:
            server = _RaggedRows()
            await server.__aenter__()
            adapter = MtaAdapter(
                MtaConnection(
                    host="127.0.0.1",
                    port=server.http_port,
                    username="lanpilot",
                    password=SecretStr(PASSWORD),
                )
            )
        server.columns = columns
        server.players = [MtaPlayer("#FF0000Ann", "Red", 5, 30), MtaPlayer("Bob")]
        assert await adapter.list_players() == PLAYERS
        if ragged:
            await adapter.close()
            await server.__aexit__(None, None, None)


async def test_scores_of_a_game_mode_may_be_text_or_missing() -> None:
    async with mta_pair() as (adapter, server):
        server.players = [
            MtaPlayer("Ann", score=cast(Any, "12")),
            MtaPlayer("Bob", score=cast(Any, "many")),
            MtaPlayer("Cy", score=cast(Any, 3.0)),
        ]
        scores = [item.score for item in await adapter.list_players()]
    assert scores == [12, None, 3]


async def test_without_the_scoreboard_the_status_query_lists_the_players() -> None:
    async with mta_pair() as (adapter, server):
        server.players = [MtaPlayer("#FF0000Ann", "Red", 5, 30)]
        server.resources.discard("scoreboard")
        assert await adapter.list_players() == [Player("Ann", "Ann", 5, 30, "Red")]


@pytest.mark.parametrize("verb", ["kick", "ban"])
async def test_mta_kick_and_ban_send_the_exact_name_and_a_short_reason(verb: str) -> None:
    async with mta_pair() as (adapter, server):
        server.players = [MtaPlayer("#FF0000Ann", "Red"), MtaPlayer("Bob")]
        await getattr(adapter, verb)(Player("#FF0000Ann", "Ann"), "bad\n\tmanners " + "x" * 100)
        assert server.removed == [(verb, "#FF0000Ann", ("bad manners " + "x" * 100)[:64])]
        calls = len(server.calls)
        with pytest.raises(CommandRejectedError):
            await getattr(adapter, verb)(Player("Ann", "Ann"))  # without its colour code
        assert "webadmin" not in [call[0] for call in server.calls[calls:]]
        server.refuse_removal = True
        with pytest.raises(CommandRejectedError):
            await getattr(adapter, verb)(Player("Bob", "Bob"))


async def test_chat_reaches_the_server_unchanged_and_as_nothing_but_a_message() -> None:
    texts = ['say "hi" \\ \\n', "\"]] ]=] --[[ 'x'", "ünï ☃ 日本 😀", "a" * 120, "%s %d ${x}"]
    async with mta_pair() as (adapter, server):
        for text in texts:
            await adapter.say(text)
    assert server.said == texts
    assert all(re.fullmatch(r'outputChatBox\("(?:\\\d{3})*"\)', code) for code in server.codes)
    assert lua_text('a"\\]]') == '"\\097\\034\\092\\093\\093"'


async def test_mta_console_runs_code_and_removes_the_prefix() -> None:
    async with mta_pair() as (adapter, server):
        assert await adapter.console("1+2, 'x'") == "3 [number], x [string]"
        assert await adapter.console("return 1+2, 'x'") == "Command executed!"
        assert await adapter.console("  doit()  ") == "Command executed!"
        assert server.codes[-1] == "doit()"
        assert "Error" in await adapter.console("for")
        with pytest.raises(CommandRejectedError):
            await adapter.console("  ")
        assert len(server.codes) == 4


@pytest.mark.parametrize(
    ("change", "text"),
    [
        ({"may_run": False}, "command.srun"),
        ({"runcode_ready": False}, "aclrequest"),
        ({"resources": {"mapmanager"}}, "runcode"),
    ],
)
async def test_mta_console_and_chat_say_what_is_missing(change: dict[str, Any], text: str) -> None:
    async with mta_pair() as (adapter, server):
        for name, value in change.items():
            setattr(server, name, value)
        with pytest.raises(CommandRejectedError, match=text):
            await adapter.console("return 1+2, 'x'")
        with pytest.raises(CommandRejectedError, match=text):
            await adapter.say("hello")
        assert server.said == []


async def test_mta_keeps_one_connection_and_opens_another_if_it_was_closed() -> None:
    async with mta_pair() as (adapter, server):
        for _ in range(3):
            await adapter.query()
            await adapter.list_maps()
            await adapter.list_players()
        assert server.connections == 1
        server.close_connections()
        await asyncio.sleep(0.05)
        await adapter.query()
        assert server.connections == 2


async def test_a_reading_call_is_repeated_after_a_hang_up_an_order_is_not() -> None:
    async with MtaSimulator() as server:
        web = MtaWeb("127.0.0.1", server.http_port, "lanpilot", PASSWORD)
        try:
            server.hang_up_next = True
            assert await web.call("mapmanager", "getRunningGamemode") == ["^R^play"]
            assert server.received == 2
            server.hang_up_next = True
            with pytest.raises(ServerUnreachableError):
                await web.order("webadmin", "serverKickPlayer", "Ann", "")
            assert server.received == 3
            assert [call for call in server.calls if call[0] == "webadmin"] == []
        finally:
            await web.close()


async def test_a_wrong_login_is_sent_once_and_never_shown() -> None:
    async with mta_pair(connection={"password": SecretStr("wrong")}) as (adapter, server):
        for call in (adapter.query, adapter.list_maps, adapter.list_players, adapter.query):
            with pytest.raises(AuthenticationError) as caught:
                await call()
            assert "wrong" not in str(caught.value)
        assert server.refused == 1


async def test_an_account_of_the_group_admin_is_explained() -> None:
    async with mta_pair(admin=True) as (adapter, _server):
        with pytest.raises(AuthenticationError, match="Admin"):
            await adapter.list_maps()


@pytest.mark.parametrize(
    "answer",
    [b"not json", b'{"a": 1}', b'"text"', b"[" * 50000 + b"]" * 50000, b"", b"[1, 2"],
)
async def test_an_answer_that_is_no_list_is_a_protocol_error(answer: bytes) -> None:
    async with mta_pair() as (adapter, server):
        server.reply_with = answer
        with pytest.raises(ProtocolError):
            await adapter.list_maps()


async def test_a_long_answer_and_an_http_error_are_protocol_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mta_transport, "MAX_ANSWER_BYTES", 100)
    async with mta_pair() as (adapter, server):
        server.reply_with = b"[" + b"1," * 100 + b"1]"
        with pytest.raises(ProtocolError, match="too long"):
            await adapter.list_maps()
        server.reply_with, server.reply_status = b"oops", 500
        with pytest.raises(ProtocolError, match="500"):
            await adapter.list_maps()


@pytest.mark.parametrize("username", ["a:b", "a\nb", "a\x00b", ""])
def test_a_user_name_with_a_colon_or_a_control_character_is_refused(username: str) -> None:
    with pytest.raises(ValidationError):
        MtaConnection(host="h", username=username, password=SecretStr("x"))


@pytest.mark.parametrize(
    ("value", "name"),
    [
        (0, None),
        (False, None),
        (None, None),
        ("^R^", None),
        ("ctf", None),
        ("^R^ctf", "ctf"),
        ("^R^" + "x" * 100, "x" * 100),
        ("^R^" + "x" * 101, None),
        ("^R^a\x01b", None),
    ],
)
def test_resource_names(value: object, name: str | None) -> None:
    assert resource_name(value) == name


def test_the_short_status_is_read_or_refused_and_never_raises() -> None:
    full = short_status("My Server", "ctf", "ctf-canals", 3, 16, 22005)
    assert parse_short_status(full) == LanAnswer("My Server", "ctf", 22005)
    for length in range(len(full) + 1):
        assert parse_short_status(full[:length]) in (None, LanAnswer("My Server", "ctf", 22005))
    assert parse_short_status(full[:-5]) is not None  # the tail is of no interest
    assert parse_short_status(short_status("n", "t", "m", 0, 1, 1, game="samp")) is None
    assert parse_short_status(b"") is None
    assert parse_short_status(full.replace(b"EYE2", b"EYE1")) is None
    for port in (0, 99999, 100000):
        assert parse_short_status(short_status("n", "t", "m", 0, 1, port)) == LanAnswer(
            "n", "t", None
        )
    texts = (b"mta", b"22003", b"n", b"t", b"map\0")  # no port behind the map
    assert parse_short_status(
        b"EYE2" + b"".join(bytes([len(t) + 1]) + t for t in texts)
    ) == LanAnswer("n", "t", None)


@pytest.mark.parametrize("ways", ["lan question", "query", "both"])
async def test_mta_lan_scan(ways: str, monkeypatch: pytest.MonkeyPatch) -> None:
    networks = [IPv4Network("127.0.0.1/32")]
    async with MtaSimulator() as server:
        server.mode = "ctf"
        question = (MTA_LAN_QUESTION, server.lan_port if ways != "query" else free_udp_port())
        monkeypatch.setattr(mta, "LAN_QUESTION", question)
        monkeypatch.setattr(mta, "QUERY_PORT", server.query_port if ways != "lan question" else 9)
        (found,) = await MtaAdapter.discover(networks, 0.2)
    assert (found.host, found.port, found.name, found.game_type) == (
        "127.0.0.1",
        server.http_port,
        "LANPilot Test Multi Theft Auto",
        "ctf",
    )
    assert dict(found.values) == {"query_port": str(server.query_port)}


@pytest.mark.parametrize(
    "lie", [b"MTA-SERVER 99999\0", b"MTA-SERVER 0\0", b"garbage", b"MTA-SERVER 1\0"]
)
async def test_a_lying_lan_answer_is_ignored(lie: bytes, monkeypatch: pytest.MonkeyPatch) -> None:
    async with MtaSimulator() as server:
        server.lan_reply = lie
        monkeypatch.setattr(mta, "LAN_QUESTION", (MTA_LAN_QUESTION, server.lan_port))
        monkeypatch.setattr(mta, "QUERY_PORT", free_udp_port())
        assert await MtaAdapter.discover([IPv4Network("127.0.0.1/32")], 0.2) == []
