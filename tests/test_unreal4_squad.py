"""MORDHAU, Squad and Squad 44 (docs/games/unreal4.md); the shared tests are in test_unreal4.py."""

from __future__ import annotations

import asyncio
import json
import struct

import pytest

from lanpilot.core.adapters import CommandRejectedError, MapRef, Player, ProtocolError, RestartMode
from lanpilot.core.transports.source_rcon import AUTH, EXECCOMMAND, encode
from lanpilot.games.unreal4 import mordhau, squad
from lanpilot.games.unreal4.mordhau import BY_TITLE, STOCK, plain
from lanpilot.testing.unreal4 import MordhauSimulator, Squad44Simulator, SquadSimulator
from tests.test_unreal4 import PASSWORD, PLAYERS, adapter, make

ANNA = "76561197960265729"


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lanpilot.games.unreal4.common.QUERY_TIMEOUT_SECONDS", 0.2)


async def read_packet(reader: asyncio.StreamReader) -> tuple[int, int, bytes]:
    (size,) = struct.unpack("<i", await reader.readexactly(4))
    data = await reader.readexactly(size)
    packet_id, packet_type = struct.unpack_from("<ii", data)
    return packet_id, packet_type, data[8:-2]


# --- MORDHAU --------------------------------------------------------------------------------


async def test_mordhau_login_and_two_packets_together() -> None:
    async with make("mordhau") as server:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.rcon_port)
        writer.write(encode(7, AUTH, PASSWORD))
        assert await read_packet(reader) == (7, 2, b"")  # nothing before it
        writer.write(encode(8, EXECCOMMAND, ""))
        assert await read_packet(reader) == (8, 0, b'Unknown command ""\n')
        writer.write(encode(9, EXECCOMMAND, "alive") + encode(10, EXECCOMMAND, "alive"))
        assert await reader.read() == b""  # the server closed the connection
        writer.close()


@pytest.mark.parametrize(
    "key", ["TDM_MountainPeak", "FFA_Highlands", "DU_Cortile", "SKM_Camp_64", "FL_DungeonAlt"]
)
async def test_mordhau_german_titles_lead_to_the_file(key: str) -> None:
    async with MordhauSimulator(password=PASSWORD, players=PLAYERS, german=True) as server:
        client = adapter(server)
        server.map = key
        status = await client.query()
        assert status.map == STOCK[key]
        assert server.title("TDM_MountainPeak") == "Berggipfel"
        assert server.title("SKM_Camp_64") == "Camp (64 Spieler)"
        await client.close()


async def test_mordhau_a_map_without_a_known_title() -> None:
    async with make("mordhau") as server:
        client = adapter(server)
        server.extra = {"FFA_Zeta": "Zeta Town"}
        server.map = "FFA_Zeta"
        status = await client.query()
        assert status.map == MapRef("Zeta Town", name="Zeta Town", game_type="Deathmatch")
        with pytest.raises(CommandRejectedError, match="does not know the file"):
            await client.restart(RestartMode.HARD)
        assert server.travels == []
        # LANPilot loads it itself, and knows the file from then on
        await client.change_map(MapRef("FFA_Zeta"))
        assert (await client.query()).map == MapRef("FFA_Zeta", name="Zeta", game_type="Deathmatch")
        await client.restart(RestartMode.HARD)
        assert server.travels == ["FFA_Zeta"] * 2
        await client.close()


async def test_mordhau_bots_in_the_status_and_up_and_down() -> None:
    async with make("mordhau") as server:
        client = adapter(server)
        server.bots = 3
        assert (await client.query()).players == 5
        assert len(await client.list_players()) == 2
        wanted = await client.read_bots()
        assert wanted.count == 3
        server.commands.clear()
        await client.set_bots(wanted)
        assert server.commands == ["playerlist"]
        for count in (5, 1, 0):
            await client.set_bots(type(wanted)(count, wanted.mode, wanted.level))
            assert server.bots == count
        assert [c for c in server.commands if "bots" in c] == [
            "addbots 2",
            "removebots 4",
            "removebots 1",
        ]
        await client.close()


async def test_mordhau_rotation() -> None:
    async with make("mordhau") as server:
        client = adapter(server)
        server.rotation = server.config = ["FFA_Camp", "TDM_Camp", "FFA_Camp"]
        maps = [MapRef("FFA_Camp"), MapRef("TDM_Camp"), MapRef("FFA_Grad")]
        server.commands.clear()
        await client.set_rotation(maps, first=1)
        assert server.commands == [
            "maplist",
            "removemap FFA_Camp true",  # once, though it was in twice
            "removemap TDM_Camp true",
            "addmap TDM_Camp 0 true",
            "addmap FFA_Grad 1 true",
            "addmap FFA_Camp 2 true",
        ]
        assert server.config == ["TDM_Camp", "FFA_Grad", "FFA_Camp"]
        assert [item.key for item in (await client.read_rotation()).maps] == server.config
        server.commands.clear()
        await client.set_rotation([MapRef(key) for key in server.config])
        assert server.commands == ["maplist"]  # nothing to change
        file = await client.rotation_file(maps, "")
        assert file.name == "Game.ini"
        assert file.text == "MapRotation=FFA_Camp\nMapRotation=TDM_Camp\nMapRotation=FFA_Grad\n"
        await client.close()


async def test_mordhau_a_change_that_is_not_kept() -> None:
    async with make("mordhau") as server:
        assert server.run("addmap X 0 false") == "Added X to map rotation at index 0."
        assert server.rotation[0] == "X" and "X" not in server.config
        assert server.run("changelevel FFA_Camp") == "Successfully changed level"
        assert "X" not in server.rotation
        assert server.run("addmap Y 0 true").endswith(
            "\nConfig: Added Y to map rotation at index 0."
        )
        assert server.run("removemap Y true").startswith("Removed all entries of Y")
        assert server.run("removebots 1") == "There are now 0 bots."


@pytest.mark.parametrize("key", ["a b", "x;quit", "", "x" * 70])
async def test_mordhau_map_names_that_cannot_be_sent(key: str) -> None:
    async with make("mordhau") as server:
        client = adapter(server)
        with pytest.raises(CommandRejectedError):
            await client.set_rotation([MapRef(key)])
        assert server.commands == []
        await client.close()


async def test_mordhau_without_a_steam_query() -> None:
    async with make("mordhau") as server:
        server.query = False
        client = adapter(server)
        for _ in range(3):
            status = await client.query()
            assert (status.name, status.players, status.max_players) == ("My MORDHAU", 2, 0)
            assert status.map == STOCK["FFA_ThePit"]
        assert server.queries == 1  # the next try is a minute away
        await client.close()


def test_mordhau_the_table_of_maps() -> None:
    assert len(mordhau._stock()) == len(STOCK)  # no key twice
    found: dict[tuple[str, str], list[str]] = {}
    for item in STOCK.values():
        found.setdefault(((item.game_type or "").casefold(), plain(item.name or "")), []).append(
            item.key
        )
    assert [keys for keys in found.values() if len(keys) > 1] == []
    for item in STOCK.values():
        key = BY_TITLE[(item.game_type or "").casefold(), plain(item.name or "")]
        assert STOCK[key].name == item.name


async def test_mordhau_the_list_of_commands() -> None:
    async with make("mordhau") as server:
        client = adapter(server)
        found = {item.name: item for item in (await client.list_commands()).commands}
        assert found["kick"].arguments == "<PlayerName|PlayFabID> <Reason>"
        assert "shutdown" not in found and "listen" in found
        assert "This" not in found
        await client.close()


# --- Squad ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "name", "kind"),
    [
        ("AlBasrah_RAAS_v2", "Al Basrah v2", "Random Advance and Secure"),
        ("Sumari_AAS_v1", "Sumari Bala v1", "Advance and Secure"),
        ("Sanxian_RAAS_v2_CL", "Sanxian v2 CL", "Random Advance and Secure"),
        ("Gorodok_Seed_v1", "Gorodok v1", "Seed"),
        ("Foo_Bar_TC_v10", "Foo Bar v10", "Territory Control"),
    ],
)
def test_squad_layers_are_split(key: str, name: str, kind: str) -> None:
    assert squad.layer_ref(key) == MapRef(key, name=name, game_type=kind)


def test_squad_a_layer_of_an_odd_name() -> None:
    assert squad.layer_ref("Odd") == MapRef("Odd")


async def test_squad_hidden_layers_and_long_lists() -> None:
    layers = (*(f"Level{at}_AAS_v1" for at in range(400)), "Automation_Test_AAS_v1")
    async with SquadSimulator(password=PASSWORD, players=PLAYERS, layers=layers) as server:
        client = adapter(server)
        found = await client.list_maps()  # more than a packet of 4080 bytes
        assert len(found) == 401
        assert len(json.dumps(layers)) > 4080
        assert not client.playable("Automation_Test_AAS_v1")
        assert client.playable("Level1_AAS_v1")
        await client.close()


async def test_squad_the_login_and_an_empty_packet() -> None:
    async with make("squad") as server:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.rcon_port)
        writer.write(encode(7, AUTH, PASSWORD))
        assert await read_packet(reader) == (7, 0, b"")
        assert await read_packet(reader) == (7, 2, b"")
        writer.write(encode(8, EXECCOMMAND, ""))
        assert await read_packet(reader) == (8, 0, b"")
        assert await read_packet(reader) == (8, 0, b"")
        assert await reader.readexactly(7) == b"\x00\x00\x00\x01\x00\x00\x00"
        writer.write(encode(9, EXECCOMMAND, "Nonsense"))  # no answer at all
        writer.write(encode(10, EXECCOMMAND, "AdminClearNextLayer"))
        assert await read_packet(reader) == (10, 0, b"")
        writer.close()
        # a wrong password: closed without a byte
        reader, writer = await asyncio.open_connection("127.0.0.1", server.rcon_port)
        writer.write(encode(1, AUTH, "wrong"))
        assert await reader.read() == b""
        writer.close()


async def test_squad_the_status_and_a_state_that_lags() -> None:
    async with make("squad") as server:
        client = adapter(server)
        status = await client.query()
        assert (status.name, status.players, status.max_players) == ("My Squad", 2, 10)
        assert status.password_protected is True
        assert status.map == squad.layer_ref("AlBasrah_AAS_v1")
        await client.change_map(MapRef("Fallujah_AAS_v1"))
        server.lagging = "AlBasrah_AAS_v1"  # ShowServerInfo names the map before
        assert (await client.query()).map == squad.layer_ref("Fallujah_AAS_v1")
        await client.close()


@pytest.mark.parametrize("text", ["not json", "[1]", "", "null"])
async def test_squad_a_status_that_cannot_be_read(text: str) -> None:
    async with make("squad") as server:
        client = adapter(server)
        server.info = text
        with pytest.raises(ProtocolError):
            await client.query()
        await client.close()


async def test_squad_odd_values_in_the_status() -> None:
    odd = {"PlayerCount_I": "x", "MaxPlayers": None, "Password_b": "yes", "MapName_s": "Q"}
    async with make("squad") as server:
        client = adapter(server)
        server.info = json.dumps(odd)
        status = await client.query()
        assert (status.players, status.max_players) == (0, 0)
        assert status.password_protected is None
        server.info = json.dumps({"PlayerCount_I": 7, "MaxPlayers": "99999999"})
        status = await client.query()
        assert (status.players, status.max_players) == (7, 0)
        await client.close()


async def test_squad_chat_and_errors_in_between() -> None:
    async with make("squad") as server:
        client = adapter(server)
        server.chatter = ["[ChatAll] [Online IDs:EOS: 1] Anna : hello", "[ChatTeam] x"]
        assert [item.name for item in await client.list_players()] == ["Anna", "Bernd | B"]
        # an error comes once more as a packet of type 1
        assert await client.console("AdminKickById 99 x") == (
            "ERROR: Unable to find player with id (99)"
        )
        assert len(await client.list_players()) == 2
        await client.close()


async def test_squad_numbers_change_and_kicks_follow() -> None:
    async with make("squad") as server:
        client = adapter(server)
        anna, bernd = await client.list_players()
        await client.kick(anna, "bye")
        await client.ban(bernd, "never")  # who is number 0 now
        assert [c for c in server.commands if c.startswith("Admin")] == [
            "AdminKickById 0 bye",
            'AdminBanById 0 "0" never',
        ]
        assert server.kicked == {"Anna": "bye", "Bernd | B": "never"}
        await client.close()


async def test_squad_a_name_that_looks_like_the_rest_of_the_line() -> None:
    name = "x | Team ID: 2 | Squad ID: 1"
    async with SquadSimulator(password=PASSWORD, players={name: ANNA, "Bernd": "2"}) as server:
        client = adapter(server)
        found = await client.list_players()
        assert [(item.name, item.team) for item in found] == [(name, "1"), ("Bernd", "1")]
        await client.kick(found[0])
        assert list(server.kicked) == [name]
        await client.close()


async def test_squad_a_player_without_an_id() -> None:
    async with SquadSimulator(password=PASSWORD, players={"Ghost": ""}) as server:
        client = adapter(server)
        (ghost,) = await client.list_players()
        assert (ghost.id, ghost.can_kick, ghost.can_ban) == ("#0", False, False)
        server.commands.clear()
        for call in (client.kick, client.ban):
            with pytest.raises(CommandRejectedError, match="Ghost"):
                await call(ghost)
        assert server.commands == ["ListPlayers", "ShowNextMap"] * 2
        await client.close()


async def test_squad_broadcast_with_quotes() -> None:
    async with make("squad") as server:
        client = adapter(server)
        await client.say('a "b" "c"')
        assert server.messages == ["a 'b' 'c'"]
        assert server.run('AdminBroadcast x"') == "Message broadcasted x"
        assert (await client.console("AdminBroadcast")).startswith("Missing argument 0")
        await client.close()


async def test_squad_the_next_layer() -> None:
    async with make("squad") as server:
        client = adapter(server)
        assert (await client.read_rotation()).next is None
        one, two = (MapRef(key) for key in ("Fallujah_AAS_v1", "Sumari_AAS_v1"))
        await client.set_rotation([one, two], first=1)
        assert (await client.read_rotation()).next == squad.layer_ref("Sumari_AAS_v1")
        await client.set_rotation([])
        assert (await client.read_rotation()).next is None
        with pytest.raises(CommandRejectedError):
            await client.set_rotation([MapRef("zzz")])
        await client.set_rotation([one])
        await client.restart(RestartMode.HARD)  # forgets it
        assert server.restarts == 1 and (await client.read_rotation()).next is None
        await client.set_rotation([one])
        await client.change_map(two)
        assert server.travels == ["Sumari_AAS_v1"]
        assert (await client.read_rotation()).next is None
        await client.close()


async def test_squad_the_list_of_commands() -> None:
    async with make("squad") as server:
        client = adapter(server)
        found = {item.name: item for item in (await client.list_commands()).commands}
        kick = found["AdminKickById"]
        assert kick.arguments == "<PlayerId> <KickReason>"
        assert kick.description == "Kicks a player with Id from the server"
        assert "AdminKillServer" not in found and "ShowNextMap" in found
        assert found["AdminSetServerPassword"].description.endswith("to remove it)") is False
        await client.close()


async def test_squad_more_connections_than_the_server_keeps() -> None:
    async with make("squad") as server:
        clients = [adapter(server) for _ in range(7)]
        for client in clients:
            assert len(await client.list_players()) == 2
        for client in clients:  # the oldest ones were closed
            assert len(await client.list_players()) == 2
            await client.close()
        assert server.connections > 7


# --- Squad 44 -------------------------------------------------------------------------------


async def test_squad44_a_change_needs_people() -> None:
    async with make("squad44") as server:
        client = adapter(server)
        target = MapRef("Best Frontline 01")
        server.players.clear()
        with pytest.raises(CommandRejectedError, match="next one"):
            await client.change_map(target)
        assert server.next == target.key and server.travels == []
        assert (await client.read_rotation()).next == squad.squad44_ref(target.key)
        server.players.update(PLAYERS)
        await client.change_map(target)
        assert server.map == target.key and server.travels == [target.key]
        assert (await client.read_rotation()).next is None
        await client.set_rotation([MapRef("Foy RAAS")])
        assert (await client.read_rotation()).next == MapRef(
            "Foy RAAS", name="Foy", game_type="Random Advance and Secure"
        )
        await client.restart(RestartMode.HARD)
        assert server.restarts == 1 and (await client.read_rotation()).next is None
        with pytest.raises(CommandRejectedError):
            await client.set_rotation([MapRef("zzz")])
        await client.close()


def test_squad44_the_table_of_maps() -> None:
    keys = [item.key for item in squad._squad44_maps()]
    assert len(keys) == len(set(keys)) > 100
    assert squad.squad44_ref("Veghel Offensive Random 01") == MapRef(
        "Veghel Offensive Random 01", name="Veghel (Random 01)", game_type="Offensive"
    )


async def test_squad44_maps_the_table_does_not_have() -> None:
    async with make("squad44") as server:
        client = adapter(server)
        server.map = "Brand New Offensive Random 01"
        found = await client.list_maps()
        assert found[-1].key == "Brand New Offensive Random 01"
        assert (await client.query()).map == found[-1]
        client.remember_maps([MapRef("Mod Map Z"), MapRef("x;y")])
        keys = [item.key for item in await client.list_maps()]
        assert "Mod Map Z" in keys and "x;y" not in keys
        client.remember_maps([])
        assert "Mod Map Z" not in [item.key for item in await client.list_maps()]
        await client.close()


@pytest.mark.parametrize("with_team", [False, True])
async def test_squad44_the_end_of_a_player_line(with_team: bool) -> None:
    async with make("squad44") as server:
        client = adapter(server)
        server.with_team = with_team
        found = await client.list_players()
        assert [(item.id, item.name) for item in found] == [
            (ANNA, "Anna"),
            ("76561197960265730", "Bernd | B"),
        ]
        assert [item.team for item in found] == (["1", "1"] if with_team else [None, None])
        await client.close()


async def test_squad44_without_a_steam_query() -> None:
    async with make("squad44") as server:
        server.query = False
        client = adapter(server)
        status = await client.query()
        assert (status.name, status.players, status.max_players) == ("Squad 44", 2, 0)
        assert status.map == squad.squad44_ref("Veghel Offensive Random 01")
        assert status.password_protected is None
        await client.close()


async def test_squad44_the_query_has_a_challenge() -> None:
    async with make("squad44") as server:
        client = adapter(server)
        status = await client.query()
        assert (status.name, status.players, status.max_players) == ("My Squad 44", 2, 10)
        assert isinstance(server, Squad44Simulator)
        assert status.password_protected is None
        await client.close()


def test_the_players_of_the_adapters_are_players() -> None:
    assert Player(id="1", name="x").can_kick
