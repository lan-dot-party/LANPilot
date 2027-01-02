"""Project CARS against the simulator (docs/games/projectcars.md)."""

from __future__ import annotations

from ipaddress import IPv4Network

import pytest
from pydantic import SecretStr

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    MapRef,
    Player,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.games import projectcars
from lanpilot.games.projectcars import LAPS, MINUTES, ProjectCarsAdapter, ProjectCarsConnection
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.projectcars import ProjectCarsSimulator

INDY = MapRef("1300627020", "Brands Hatch Indy")
WILLOW = MapRef("-103312908", "Willow Springs International Raceway")


def connect(
    server: ProjectCarsSimulator, given: str = "secret", user: str = "lanpilot"
) -> ProjectCarsAdapter:
    return ProjectCarsAdapter(
        ProjectCarsConnection(
            host="127.0.0.1",
            port=server.port,
            query_port=server.query_port,
            user=user,
            password=SecretStr(given),
        )
    )


@pytest.mark.parametrize("people", [0, 2])
async def test_contract(people: int) -> None:
    async with ProjectCarsSimulator() as server:
        for number in range(people):
            server.join(f"Player {number}", 100 + number)
        await check_adapter(connect(server))
        assert server.messages[:1] == (["hello"] if people else [])


# --- connection -------------------------------------------------------------------------------


@pytest.mark.parametrize(("user", "password"), [("lanpilot", "wrong"), ("somebody", "secret")])
async def test_a_wrong_password_is_sent_once(user: str, password: str) -> None:
    async with ProjectCarsSimulator() as server:
        adapter = connect(server, password, user)
        for _ in range(3):
            with pytest.raises(AuthenticationError) as caught:
                await adapter.query()
            assert password not in str(caught.value)
        assert server.refused == 1


async def test_a_user_without_admin_rights_still_sees_the_status() -> None:
    async with ProjectCarsSimulator() as server:
        server.admin = False
        adapter = connect(server)
        with pytest.raises(AuthenticationError, match="no admin"):
            await adapter.change_map(WILLOW)
        assert (await adapter.query()).map == INDY


def test_a_user_name_that_cannot_be_sent() -> None:
    with pytest.raises(AuthenticationError):
        ProjectCarsAdapter(
            ProjectCarsConnection(host="127.0.0.1", user="a:b", password=SecretStr("x"))
        )


@pytest.mark.parametrize(
    "garbage", [b"", b"<html>", b"[]", b'{"result": "error"}', b"[" * 100_000, b"x" * 2_000_000]
)
async def test_answers_that_make_no_sense(garbage: bytes) -> None:
    async with ProjectCarsSimulator() as server:
        server.garbage = garbage
        with pytest.raises(ProtocolError):
            await connect(server).query()


async def test_nobody_listens() -> None:
    async with ProjectCarsSimulator() as server:
        adapter = connect(server)
    with pytest.raises(ServerUnreachableError):
        await adapter.query()


# --- status and tracks ------------------------------------------------------------------------


async def test_status_without_and_with_a_session() -> None:
    async with ProjectCarsSimulator() as server:
        adapter = connect(server)
        status = await adapter.query()
        assert (status.name, status.players, status.max_players) == ("LAN race", 0, 16)
        assert (status.map, status.password_protected) == (INDY, True)
        assert status.details == {"Session": "Begins when somebody joins", "Version": "1.0.1.37"}
        server.join("Anna", 7)
        server.now |= {"SessionState": "Race", "TrackId": -103312908}
        status = await adapter.query()
        assert (status.players, status.map) == (1, WILLOW)
        assert status.details["Session"] == "Race"


async def test_a_track_is_for_the_next_session() -> None:
    async with ProjectCarsSimulator() as server:
        adapter = connect(server)
        server.join("Anna", 7)
        server.now["SessionState"] = "Race"
        await adapter.change_map(WILLOW)
        assert server.next["TrackId"] == -103312908
        assert (await adapter.query()).map == INDY
        server.now["SessionState"] = "Lobby"
        await adapter.change_map(WILLOW)
        assert (await adapter.query()).map == WILLOW


async def test_tracks_the_server_does_not_have_or_take() -> None:
    async with ProjectCarsSimulator() as server:
        adapter = connect(server)
        for key in ("5", "Zolder", "5&session_Flags=0"):
            with pytest.raises(CommandRejectedError):
                await adapter.change_map(MapRef(key))
        assert "session/set_next_attributes" not in server.requests
        server.forgetful = True
        with pytest.raises(CommandRejectedError, match="take over"):
            await adapter.change_map(WILLOW)


async def test_the_length_of_a_race_is_laps_or_minutes() -> None:
    async with ProjectCarsSimulator() as server:
        adapter = connect(server)
        limits = await adapter.read_limits()
        assert (limits.fields, limits.values, limits.pending) == ((LAPS,), {"race": 3}, False)
        server.join("Anna", 7)
        server.now["SessionState"] = "Race"
        await adapter.set_limits({"race": 9})
        limits = await adapter.read_limits()
        assert (limits.values, limits.pending) == ({"race": 9}, True)
        server.next |= {"Flags": 1 << 20, "Race1Length": 40000}
        limits = await adapter.read_limits()
        assert (limits.fields, limits.values) == ((MINUTES,), {"race": None})


# --- players ------------------------------------------------------------------------------------


async def test_kick_and_ban() -> None:
    async with ProjectCarsSimulator() as server:
        adapter = connect(server)
        for number, name in enumerate(("Anna", "Ben\n<b>", "Cleo")):
            server.join(name, 7 + number)
        server.players.append({"refid": "x"})
        players = await adapter.list_players()
        assert [(item.id, item.name, item.ping) for item in players] == [
            ("7", "Anna", 20),
            ("8", "Ben<b>", 20),
            ("9", "Cleo", 20),
        ]
        await adapter.kick(players[0])
        await adapter.ban(players[1])
        assert server.kicked == [(7, 0), (8, projectcars.BAN_SECONDS)]
        for gone in (players[0], Player("9", "Anna")):
            with pytest.raises(CommandRejectedError):
                await adapter.kick(gone)


async def test_messages_need_somebody_who_reads_them() -> None:
    async with ProjectCarsSimulator() as server:
        adapter = connect(server)
        await adapter.say("hello?")
        server.join("Anna", 7)
        await adapter.say("a & b=c #1 äöü")
        assert server.messages == ["a & b=c #1 äöü"]


async def test_search_in_the_lan(monkeypatch: pytest.MonkeyPatch) -> None:
    async with ProjectCarsSimulator() as server:
        monkeypatch.setattr(projectcars, "QUERY_PORT", server.query_port)
        (found,) = await ProjectCarsAdapter.discover([IPv4Network("127.0.0.1/32")], 0.5)
        assert (found.name, found.port) == ("LAN race", None)
        assert found.values == {"query_port": str(server.query_port)}
