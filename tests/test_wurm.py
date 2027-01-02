"""Wurm Unlimited and the Java RMI transport against the simulator (docs/games/survival.md)."""

from __future__ import annotations

from ipaddress import IPv4Network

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
from lanpilot.core.transports import javarmi
from lanpilot.core.transports.javarmi import JavaObject, JavaReader
from lanpilot.games.survival import wurm
from lanpilot.games.survival.wurm import WurmAdapter, WurmConnection
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.wurm import WurmSimulator, java_error, java_map


def connect(server: WurmSimulator, given: str = "secret", *, restarts: bool = True) -> WurmAdapter:
    return WurmAdapter(
        WurmConnection(
            host="127.0.0.1",
            port=server.port,
            query_port=server.query_port,
            password=SecretStr(given),
            restarts_itself=restarts,
        )
    )


async def test_contract() -> None:
    async with WurmSimulator() as server:
        server.players = {"Anna": 4, "Ben": 1}
        await check_adapter(connect(server))
        assert server.messages[:2] == ["hello", 'a "quote"; quit // $x % \\ | äöü €']
        assert server.stops
        assert server.lookups == 1


# --- the stream ---------------------------------------------------------------------------------


def test_numbers_of_methods() -> None:
    # Taken by a real server.
    assert javarmi.method_hash("getPlayerCount(Ljava/lang/String;)I") == 889386702544156865


def test_maps_and_references() -> None:
    assert JavaReader(java_map({7: "Anna", 9: "Ben", -1: ""})).value() == {
        7: "Anna",
        9: "Ben",
        -1: "",
    }
    # One text twice: the second time only its number is there.
    data = b"\x75\x72" + b"\x00\x02[L" + bytes(8) + b"\x02\x00\x00\x78\x70" + b"\x00\x00\x00\x03"
    data += b"\x74\x00\x01a" + b"\x71\x00\x7e\x00\x02" + b"\x70"
    assert JavaReader(data).value() == ["a", "a", None]


def test_an_answer_of_a_real_server() -> None:
    data = bytes.fromhex(
        "737200116a6176612e7574696c2e486173684d61700507dac1c31660d103000246000a6c6f6164466163746f72"
        "4900097468726573686f6c6470 78703f4000000000000c7708000000100000000174000c526573706f6e7365"
        "436f64657400024f4b78".replace(" ", "")
    )
    assert JavaReader(data).value() == {"ResponseCode": "OK"}


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x73",
        b"\x42",
        b"\x71\x00\x7e\x00\x00",
        b"\x71\xff\xff\xff\xff",
        b"\x74\xff\xffa",
        b"\x7c" + b"\x7f" * 8,
        b"\x7c" + b"\xff" * 8,
        b"\x73\x71\x00\x7e\x00\x00",
        b"\x75\x72\x00\x02[B" + bytes(8) + b"\x02\x00\x00\x78\x70\x7f\xff\xff\xff",
        b"\x75\x72\x00\x02[B" + bytes(8) + b"\x02\x00\x00\x78\x70\xff\xff\xff\xff",
        b"\x73\x7d\x7f\xff\xff\xff",
        # A class that is its own parent.
        b"\x73\x72\x00\x01A" + bytes(8) + b"\x02\x00\x00\x78\x71\x00\x7e\x00\x00",
        # Classes within classes without an end.
        (b"\x73\x72\x00\x01A" + bytes(8) + b"\x02\x00\x00") * 5000,
        b"\x73\x72\x00\x01A" + bytes(8) + b"\x02\x00\x01?\x00\x01x",
    ],
)
def test_streams_that_make_no_sense(data: bytes) -> None:
    with pytest.raises(ProtocolError):
        JavaReader(data).value()


def test_an_object_keeps_its_fields() -> None:
    found = JavaReader(java_error("java.rmi.AccessException")).value()
    assert isinstance(found, JavaObject)
    assert found.name == "java.rmi.ServerException"
    assert isinstance(found.fields["detail"], JavaObject)


def test_texts_as_java_writes_them() -> None:
    assert javarmi.text("aä") == b"\x74\x00\x03a\xc3\xa4"
    assert javarmi.text("\U0001f600") == b"\x74\x00\x06\xed\xa0\xbd\xed\xb8\x80"
    for bad in ("a\0b", "x" * 70_000):
        with pytest.raises(CommandRejectedError):
            javarmi.text(bad)


# --- the connection -------------------------------------------------------------------------------


async def test_a_wrong_password_is_sent_once() -> None:
    async with WurmSimulator() as server:
        adapter = connect(server, "wrong")
        for _ in range(3):
            with pytest.raises(AuthenticationError) as caught:
                await adapter.list_players()
            assert "wrong" not in str(caught.value)
        assert server.calls == 1


async def test_a_server_without_a_password() -> None:
    async with WurmSimulator(password="") as server:
        assert await connect(server, "").list_players() == []


async def test_the_object_is_looked_up_again_after_a_start_of_the_server() -> None:
    async with WurmSimulator() as server:
        adapter = connect(server)
        await adapter.list_players()
        server.number = b"\x07" * 22
        with pytest.raises(CommandRejectedError, match="NoSuchObjectException"):
            await adapter.list_players()
        assert await adapter.list_players() == []
        assert server.lookups == 2


@pytest.mark.parametrize(
    "garbage", [b"", b"HTTP/1.1 400 Bad Request\r\n\r\n", b"\x51\xac\xed\x00\x05", b"\x51" * 50]
)
async def test_answers_that_make_no_sense(garbage: bytes) -> None:
    async with WurmSimulator() as server:
        server.garbage = garbage
        with pytest.raises((ProtocolError, ServerUnreachableError)):
            await connect(server).list_players()


async def test_nobody_listens() -> None:
    async with WurmSimulator() as server:
        adapter = connect(server)
    with pytest.raises(ServerUnreachableError):
        await adapter.list_players()


# --- the adapter --------------------------------------------------------------------------------


async def test_status() -> None:
    async with WurmSimulator() as server:
        server.players = {"Anna": 4}
        status = await connect(server).query()
        assert (status.name, status.players, status.max_players) == ("LAN world", 1, 10)
        assert (status.password_protected, status.details) == (True, {"Version": "1.9.1.5"})


async def test_players_include_the_staff() -> None:
    async with WurmSimulator() as server:
        server.players = {"Ben": 1, "Anna": 4, "Cleo": 77, "x; <b>": 1}
        server.staff = {"Ben"}
        assert await connect(server).list_players() == [
            Player("Anna", "Anna"),
            Player("Ben", "Ben"),
            Player("Cleo", "Cleo"),
        ]


async def test_ban() -> None:
    async with WurmSimulator() as server:
        server.players = {"Anna": 4}
        adapter = connect(server)
        await adapter.ban(Player("Anna", "Anna"), "being\nrude")
        assert server.banned == {"Anna": ("being rude", 30)}
        with pytest.raises(CommandRejectedError):
            await adapter.ban(Player("Ben", "Ben"))
        server.login_server = False
        with pytest.raises(CommandRejectedError, match="not login server"):
            await adapter.ban(Player("Anna", "Anna"))


async def test_restart_only_if_the_server_comes_back() -> None:
    async with WurmSimulator() as server:
        with pytest.raises(CommandRejectedError):
            await connect(server, restarts=False).restart(RestartMode.HARD)
        assert not server.stops
        await connect(server).restart(RestartMode.HARD)
        assert server.stops == [("LANPilot", 20, "Restart")]


async def test_search_in_the_lan(monkeypatch: pytest.MonkeyPatch) -> None:
    async with WurmSimulator() as server:
        monkeypatch.setattr(wurm, "QUERY_PORT", server.query_port)
        (found,) = await WurmAdapter.discover([IPv4Network("127.0.0.1/32")], 0.5)
        assert (found.name, found.port) == ("LAN world", None)
        assert found.values == {"query_port": str(server.query_port)}
