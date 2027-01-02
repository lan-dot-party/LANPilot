"""Teeworlds against the simulator (docs/games/teeworlds.md)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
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
from lanpilot.core.transports.teeworlds import (
    TeeworldsConsole,
    _read_number,
    parse_info,
    query_info,
    quoted,
)
from lanpilot.games import teeworlds
from lanpilot.games.teeworlds import TeeworldsAdapter, TeeworldsConnection
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.textconsole import Tee, TeeworldsSimulator

LOCAL = [IPv4Network("127.0.0.1/32")]


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(teeworlds, "QUERY_TIMEOUT_SECONDS", 0.5)
    yield


def connect(server: TeeworldsSimulator, given: str = "secret") -> TeeworldsAdapter:
    return TeeworldsAdapter(
        TeeworldsConnection(
            host="127.0.0.1",
            port=server.port,
            query_port=server.query_port,
            password=SecretStr(given),
        )
    )


async def test_contract() -> None:
    async with TeeworldsSimulator() as server:
        server.players = {0: Tee("Anna", 3), 5: Tee("", joining=True)}
        await check_adapter(connect(server))
        assert server.said[:2] == ["hello", "a 'quote'; quit // $x % / | äöü €"]
        assert server.logins == 1


# --- the information --------------------------------------------------------------------------


async def test_status() -> None:
    async with TeeworldsSimulator(name="Löwen\x1b[1m") as server:
        server.players = {i: Tee(f"Tee {i}") for i in range(3)}
        status = await connect(server).query()
        assert (status.name, status.players, status.max_players) == ("Löwen[1m", 3, 64)
        assert (status.map, status.game_type) == (MapRef("ctf1"), "CTF")
        assert status.password_protected is True
        assert status.details == {"Version": "0.7.5"}
        assert server.forged == 0


async def test_information_that_does_not_come_or_cannot_be_read() -> None:
    async with TeeworldsSimulator() as server:
        adapter = connect(server)
        for broken in (b"", b"0.7.5\0name\0", b"a\0b\0c\0d\0e\0\x80"):
            server.raw_info = broken
            with pytest.raises(ProtocolError):
                await adapter.query()
        server.informs = False
        with pytest.raises(ServerUnreachableError):
            await adapter.query()
        port = server.query_port
    with pytest.raises(ServerUnreachableError):
        await query_info("127.0.0.1", port, 0.3)


def test_numbers() -> None:
    for value in (0, 1, 63, 64, 1000, 2**30, -1, -64, -100000):
        data = TeeworldsSimulator.number(value)
        assert _read_number(data + b"\x7f", 0) == (value, len(data))


def test_information_for_somebody_else_is_ignored() -> None:
    server = TeeworldsSimulator()
    packet = b"\x21MINEtokn\xff\xff\xff\xffinf3\x05" + server.info()
    assert parse_info(packet, b"MINE", 5) is not None
    assert parse_info(packet, b"THEI", 5) is None
    assert parse_info(packet, b"MINE", 6) is None
    assert parse_info(b"", b"MINE", 5) is None


async def test_lan_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    async with TeeworldsSimulator(name="LAN") as server:
        monkeypatch.setattr(teeworlds, "LAN_PORTS", (server.query_port,))
        assert await TeeworldsAdapter.discover(LOCAL, 0.2) == [
            DiscoveredServer(
                "teeworlds",
                "127.0.0.1",
                name="LAN",
                game_type="CTF",
                values={"query_port": str(server.query_port)},
            )
        ]
        server.raw_info = b"x"
        assert await TeeworldsAdapter.discover(LOCAL, 0.2) == []


# --- the console ------------------------------------------------------------------------------


async def test_the_password_is_sent_once_if_it_is_wrong() -> None:
    async with TeeworldsSimulator() as server:
        adapter = connect(server, "wrong")
        for _ in range(3):
            with pytest.raises(AuthenticationError) as caught:
                await adapter.list_maps()
            assert "wrong" not in str(caught.value)
        assert server.refused == 1


async def test_the_answer_ends_at_lanpilots_own_word_only() -> None:
    async with TeeworldsSimulator() as server:
        server.news = [server.printed("chat", "0:0:Anna: lanpilot"), "no such line", ""]
        adapter = connect(server)
        assert await adapter.console("sv_scorelimit") == "\n".join(
            ["0:0:Anna: lanpilot", "Value: 20", "0:0:Anna: lanpilot"]
        )
        # Somebody writes what a value looks like.
        server.news = [server.printed("chat", "Value: 77")]
        assert (await adapter.read_limits()).values["sv_scorelimit"] == 20
        await adapter.close()


async def test_console_does_not_lock_lanpilot_out() -> None:
    async with TeeworldsSimulator() as server:
        adapter = connect(server)
        for command in (
            "ec_password x",
            "say hi; EC_PASSWORD x",
            "shutdown",
            "sv_map dm1;shutdown now",
            "ec_port 1",
        ):
            with pytest.raises(CommandRejectedError):
                await adapter.console(command)
        assert server.commands == []
        assert await adapter.console("foo") == "No such command: foo."
        await adapter.close()


async def test_servers_that_are_silent_or_something_else() -> None:
    async with TeeworldsSimulator() as server:
        console = TeeworldsConsole("127.0.0.1", server.port, "secret", seconds=0.2)
        server.deaf = True
        with pytest.raises(ServerUnreachableError):
            await console.execute("status")
        server.deaf = False
        server.garbage = b"220 ftp\r\n" * 30
        with pytest.raises(ProtocolError):
            await console.execute("status")


async def test_a_lost_connection_is_opened_again() -> None:
    async with TeeworldsSimulator() as server:
        adapter = connect(server)
        await adapter.list_players()
        server.hang_up()
        await asyncio.sleep(0.05)
        await adapter.list_players()
        assert server.logins == 2
        await adapter.close()


def test_quoted() -> None:
    assert quoted('a"; shutdown "b\\') == "\"a'; shutdown 'b/\""
    with pytest.raises(CommandRejectedError):
        quoted("a\nshutdown")


# --- maps -------------------------------------------------------------------------------------


async def test_change_map() -> None:
    async with TeeworldsSimulator() as server:
        adapter = connect(server)
        await adapter.change_map(MapRef("ctf2"))
        assert ((await adapter.query()).map, server.loads) == (MapRef("ctf2"), 1)
        await adapter.change_map(MapRef("dm1", None, "LMS"))
        status = await adapter.query()
        assert (status.map, status.game_type, server.loads) == (MapRef("dm1"), "LMS", 2)
        # The same map with another game type.
        await adapter.change_map(MapRef("dm1", None, "DM"))
        await adapter.list_players()
        assert (await adapter.query()).game_type == "DM"
        await adapter.change_map(MapRef("My Map"))
        assert server.current == "My Map"
        await adapter.close()


async def test_a_map_the_server_does_not_have_changes_nothing() -> None:
    async with TeeworldsSimulator() as server:
        adapter = connect(server)
        for target in (
            MapRef("nope", None, "DM"),
            MapRef('x"; shutdown'),
            MapRef("../x"),
            MapRef("dm1", None, "CTF"),
            MapRef("dm1", None, "Chess"),
        ):
            with pytest.raises(CommandRejectedError):
                await adapter.change_map(target)
        assert server.values["sv_gametype"] == "ctf"
        assert (server.values["sv_map"], server.loads) == ("ctf1", 0)
        await adapter.close()


async def test_restart() -> None:
    async with TeeworldsSimulator() as server:
        adapter = connect(server)
        await adapter.restart(RestartMode.SOFT)
        assert (server.restarts, server.loads) == (1, 0)
        await adapter.restart(RestartMode.HARD)
        await adapter.list_players()
        assert (server.restarts, server.loads) == (1, 1)
        await adapter.close()


async def test_rotation() -> None:
    async with TeeworldsSimulator() as server:
        adapter = connect(server)
        server.values["sv_maprotation"] = " ctf2, ctf1;mymap\tdm1 "
        found = await adapter.read_rotation()
        assert [item.key for item in found.maps] == ["ctf2", "ctf1", "mymap", "dm1"]
        assert found.next == MapRef("mymap")
        adapter.remember_maps([MapRef("old")])
        names = [item.key for item in await adapter.list_maps()]
        assert {"mymap", "old", "ctf8", "lms1"} <= set(names)
        assert len(names) == len(set(names))

        for maps in ([MapRef("My Map")], [MapRef("a;b")], [MapRef("a" * 60)] * 13):
            with pytest.raises(CommandRejectedError):
                await adapter.set_rotation(maps)
        await adapter.set_rotation([])
        assert server.values["sv_maprotation"] == ""
        assert (await adapter.read_rotation()).next is None
        file = await adapter.rotation_file([MapRef("dm1"), MapRef("dm2")], "")
        assert file.text == 'sv_maprotation "dm1 dm2"\n'
        await adapter.close()


# --- players ----------------------------------------------------------------------------------


async def test_players_cannot_pass_for_somebody_else() -> None:
    async with TeeworldsSimulator() as server:
        server.players = {
            0: Tee("x' score=99 "),
            1: Tee("id=7 addr=1"),
            2: Tee("Zoë", -4),
            3: Tee("", joining=True),
        }
        adapter = connect(server)
        assert await adapter.list_players() == [
            Player("0", "x' score=99", 0),
            Player("1", "id=7 addr=1", 0),
            Player("2", "Zoë", -4),
            Player("3", "(joining)"),
        ]
        await adapter.close()


async def test_kick_and_ban() -> None:
    async with TeeworldsSimulator() as server:
        server.players = {0: Tee("Anna"), 1: Tee("Ben"), 2: Tee("Carl"), 3: Tee("", joining=True)}
        adapter = connect(server)
        anna, ben, carl, joining = await adapter.list_players()
        await adapter.kick(anna, 'so"; shutdown\n')
        await adapter.ban(ben)
        await adapter.kick(carl)
        assert server.kicked == [("Anna", "so'; shutdown"), ("Carl", "")]
        assert server.banned == [("Ben", "0", "Banned")]
        # Meanwhile somebody else may have the number.
        server.joined(3)
        for player in (anna, joining, Player("3 1", "x")):
            with pytest.raises(CommandRejectedError):
                await adapter.kick(player)
        await adapter.close()
