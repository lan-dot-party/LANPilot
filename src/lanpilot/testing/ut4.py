"""Simulator of an Unreal Tournament 4 server: the game, its beacon and the LAN search.

It behaves as the real server did when it was measured (docs/games/unreal-tournament-4.md),
its unfriendly sides included: a kick removes everybody of a name, options stay for the next
maps, the number of bots only counts during a match, and a change of the map while the server
still reports the result of a match ends it (``ended``).

    async with Ut4Simulator(password="secret", answer_port=port) as server:
        monkeypatch.setattr(ue4lan, "LAN_PORT", server.lan_port)
        adapter = Ut4Adapter(Ut4Connection(host="127.0.0.1", port=server.port, …))
"""

from __future__ import annotations

import asyncio
import socket
import struct
from collections.abc import Coroutine, Sequence
from dataclasses import dataclass
from itertools import count
from typing import Any

from lanpilot.core.transports.ue3net import BitReader, BitWriter
from lanpilot.core.transports.ue4net import read_blocks, read_calls, write_packed
from lanpilot.games.ut4 import session
from lanpilot.games.ut4.adapter import LAN_GAME
from lanpilot.games.ut4.maps import GAME_TYPES, PATHS
from lanpilot.testing.ue3net import LOOPBACK, Visitor
from lanpilot.testing.ue4net import Ue4Simulator, calls, properties

CONTROLLER_CHANNEL, STATE_CHANNEL, FIRST_ENTRY = 2, 3, 20
CONTROLLER_NUMBER = 2
UPDATE_SKILL_RATING = 143  # a call LANPilot has no use for
OWN_LIMITS = {"TimeLimit": 15, "GoalScore": 0}


@dataclass
class SimulatedPlayer:
    name: str
    bot: bool = False
    spectator: bool = False
    inactive: bool = False
    score: float = 0.0
    ping: int = 0  # in units of 4 ms
    channel: int = 0


class _InfoBeacon(Ue4Simulator):
    def __init__(self, server: Ut4Simulator) -> None:
        super().__init__(session.VERSION, beacon=session.BEACON)
        self.server = server
        self.mute = False

    def joined(self, visitor: Visitor) -> None:
        self.appear(visitor, 2, 44, f"Default__{session.BEACON}")

    def called(self, visitor: Visitor, channel: int, data: BitReader) -> None:
        for _, block in read_blocks(data):
            for number, _ in read_calls(block, session.BEACON_FIELDS):
                assert number == session.REQUEST_INFO
                if not self.mute:
                    body = BitWriter().bit(True)
                    for text in self.server.info():
                        body.string(text)
                    self.call(
                        visitor, 2, session.RECEIVE_INFO, session.BEACON_FIELDS, body.bits(0, 1)
                    )


class Ut4Simulator(Ue4Simulator):
    def __init__(
        self,
        *,
        password: str = "",
        game_password: str = "",
        answer_port: int = 0,
        answer_address: str = LOOPBACK,
        path: str = "/Game/RestrictedAssets/Maps/DM-Outpost23",
        game: str = "UTDMGameMode",
        players: Sequence[SimulatedPlayer] = (),
    ) -> None:
        super().__init__(session.VERSION, level=path, game_class=f"/Script/UnrealTournament.{game}")
        self.password = password
        self.game_password = game_password
        self.answer = (answer_address, answer_port)
        self.server_name = "Simulated UT4 "
        self.max_players = 6
        self.max_spectators = 7
        #: Paths of the maps the server has.
        self.maps = {path.lower() for path in PATHS} | {path.lower()}
        self.next_map = ""
        self.match_state = "WaitingToStart"
        self.reporting = False  # the server still tries to tell Epic the result of a match
        self.warm_up = 0  # bots before a match
        self.fill = 0  # players with bots during a match
        self.options: dict[str, str] = {}
        self.countdown = 0.3
        self.loading = 0.7  # long enough for a question without an answer
        self.kick_delay = 0.0
        self.ended = False
        self.refuses_travel = False
        self.lan_port = 0
        self.lan_queries = 0
        self.lan_settings: dict[str, int | str] = {}  # instead of the real ones
        self.commands: list[str] = []
        self.wrong_passwords = 0
        #: What everybody has read.
        self.messages: list[str] = []
        self.travels: list[str] = []
        self.info_beacon = _InfoBeacon(self)
        self.players: list[SimulatedPlayer] = []
        self._channels = count(FIRST_ENTRY)
        self._admins: set[tuple[str, int]] = set()
        self._lan: socket.socket | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        for player in players:
            self.add(player)

    @property
    def beacon_port(self) -> int:
        return self.info_beacon.port

    # --- lifecycle ---------------------------------------------------------------------

    async def start(self, port: int = 0, lan: tuple[str, int] = (LOOPBACK, 0)) -> None:
        await super().start(port)
        await self.info_beacon.start()
        self._lan = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._lan.setblocking(False)
        self._lan.bind(lan)
        self.lan_port = self._lan.getsockname()[1]
        asyncio.get_running_loop().add_reader(self._lan, self._answer_lan)

    def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        if self._lan is not None:
            asyncio.get_running_loop().remove_reader(self._lan)
            self._lan.close()
            self._lan = None
        self.info_beacon.stop()
        super().stop()

    def _later(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # --- status ------------------------------------------------------------------------

    @property
    def game(self) -> str:
        return self.game_class.rpartition(".")[2]

    def limit(self, name: str) -> int:
        return int(self.options.get(name) or OWN_LIMITS[name])

    def info(self) -> tuple[str, ...]:
        """What the beacon says. Bots and people look the same."""
        minutes = self.limit("TimeLimit")
        rules = f"Goal Score\t{self.limit('GoalScore')}\t"
        if "FlagRun" not in self.game:
            rules += f"Time Limit\t{minutes * 30 if 'CTF' in self.game else minutes}\t"
        players = "".join(
            f"{item.name}\t{int(item.score)}\tnone\t"
            for item in self.players
            if not item.spectator and not item.inactive
        )
        level = self.level.rpartition("/")[2]
        return rules, players, self.server_name, level, "/Script/UnrealTournament.UTGameMode"

    def _answer_lan(self) -> None:
        assert self._lan is not None
        query = self._lan.recv(2048)
        self.lan_queries += 1
        if not self.silent and len(query) == 16 and query[6:8] == b"SQ":
            self._lan.sendto(self.lan_answer(query[8:16]), self.answer)

    def lan_answer(self, nonce: bytes) -> bytes:
        def string(text: str) -> bytes:
            data = text.encode()
            return struct.pack(">i", len(data)) + data

        people = [item for item in self.players if not item.bot and not item.inactive]
        settings: dict[str, int | str] = {
            "BeaconPort": self.beacon_port,
            "GameMode": self.game_class,
            "MapName": self.level.rpartition("/")[2],
            "UT_SERVERNAME": self.server_name,
            "UT_PLAYERONLINE": sum(not item.spectator for item in people),
            "UT_SERVERFLAGS": int(bool(self.game_password)),
            "UT_MAXPLAYERS": self.max_players,
            **self.lan_settings,
        }
        body = bytes((10, 1)) + struct.pack(">I", LAN_GAME) + b"SR" + nonce
        body += string("0" * 32) + string("[DS]test-1") + struct.pack(">ii", 0, 10000)
        body += string("1" * 32) + socket.inet_aton(LOOPBACK) + struct.pack(">i", self.port)
        body += struct.pack(">ii", 10000, 0) + bytes(10) + struct.pack(">i", 256652735)
        body += struct.pack(">i", len(settings) + 1) + string("TRAINING") + b"\x09\x00\x03"
        for name, value in settings.items():
            body += string(name)
            body += (
                b"\x06" + string(value)
                if isinstance(value, str)
                else b"\x01" + struct.pack(">i", value)
            )
            body += b"\x03"
        return body

    # --- visits ------------------------------------------------------------------------

    def refuses(self, visitor: Visitor) -> str | None:
        if self.refusal is not None:
            return self.refusal
        if self.game_password and visitor.option("Password") != self.game_password:
            return "NEEDPASS"
        spectators = sum(item.spectator for item in self.players) + len(self.visitors) - 1
        if visitor.option("SpectatorOnly") == "1" and spectators >= self.max_spectators:
            return "Server full."
        return None

    def joined(self, visitor: Visitor) -> None:
        self.appear(visitor, 9, 77, "", BitWriter().bit(True).bit(False))  # a part of the map
        self.appear(visitor, CONTROLLER_CHANNEL, CONTROLLER_NUMBER, session.CONTROLLER)
        prefix = self.game.removesuffix("Mode").removesuffix("Game")
        kind = "Default__UTGameState" if "DM" in prefix else f"Default__{prefix}GameState"
        if self.game not in GAME_TYPES:
            kind = "Default__ModState"
        self.appear(visitor, STATE_CHANNEL, 40, kind, self._state())
        for player in self.players:
            self._show(visitor, player)
        own = SimulatedPlayer(visitor.option("Name"), spectator=True)
        self._show(visitor, own, owner=CONTROLLER_NUMBER, channel=19)

    def left(self, visitor: Visitor) -> None:
        self._admins.discard(visitor.address)

    def _state(self) -> BitWriter:
        return properties(
            {
                16: lambda out: write_packed(out, 117),
                19: lambda out: out.raw(struct.pack("<f", 12.5)),
                20: lambda out: out.bit(False).string(self.match_state).int32(0),
                22: lambda out: out.int32(15),  # of the game type, unknown to LANPilot
            }
        )

    def set_state(self, state: str) -> None:
        self.match_state = state
        if state == "InProgress":
            self._follow()
        for visitor in self.visitors.values():
            if visitor.joined:
                self.send(visitor, STATE_CHANNEL, self._state())

    @staticmethod
    def _entry(player: SimulatedPlayer, owner: int = 0) -> BitWriter:
        values: dict[int, Any] = {5: lambda out: write_packed(out, owner)}
        if player.score:
            values[16] = lambda out: out.raw(struct.pack("<f", player.score))
        if player.ping:
            values[17] = lambda out: out.bits(player.ping, 8)
        values[18] = lambda out: out.string(player.name)
        if not player.bot:
            values[19] = lambda out: out.int32(390)
        for number, flag in ((21, player.bot), (22, player.inactive), (24, player.spectator)):
            if flag:
                values[number] = lambda out: out.bit(True)
        values[46] = lambda out: out.bits(5, 9)
        return properties(values)

    def _show(
        self, visitor: Visitor, player: SimulatedPlayer, owner: int = 30, channel: int = 0
    ) -> None:
        channel = channel or player.channel
        self.appear(
            visitor, channel, 1000 + 2 * channel, session.PLAYER, self._entry(player, owner)
        )

    def add(self, player: SimulatedPlayer) -> SimulatedPlayer:
        player.channel = next(self._channels)
        self.players.append(player)
        for visitor in self.visitors.values():
            if visitor.joined:
                self._show(visitor, player)
        return player

    def update_entry(self, player: SimulatedPlayer) -> None:
        for visitor in self.visitors.values():
            if visitor.joined:
                self.send(visitor, player.channel, self._entry(player))

    def remove(self, player: SimulatedPlayer) -> None:
        self.players.remove(player)
        for visitor in self.visitors.values():
            if visitor.joined:
                self.close_object(visitor, player.channel)

    # --- calls -------------------------------------------------------------------------

    def called(self, visitor: Visitor, channel: int, data: BitReader) -> None:
        assert channel == CONTROLLER_CHANNEL
        for is_properties, block in read_blocks(data):
            assert not is_properties
            for number, parameters in read_calls(block, session.CONTROLLER_FIELDS):
                self._function(visitor, number, parameters)
                assert not parameters.left

    def say_to(self, visitor: Visitor, text: str) -> None:
        arguments = (None, text, BitWriter().bits(5, 9))
        both = ((UPDATE_SKILL_RATING, (None,)), (session.CLIENT_SAY, arguments))
        block = calls(*both, fields=session.CONTROLLER_FIELDS)
        self.send(visitor, CONTROLLER_CHANNEL, block)

    def _function(self, visitor: Visitor, number: int, parameters: BitReader) -> None:
        def text() -> str:
            return parameters.string() if parameters.bit() else ""

        if number == session.RCON_AUTH:
            if self.password and text() == self.password:
                self._admins.add(visitor.address)
                self.say_to(visitor, "Rcon authenticated!")
            else:
                self.wrong_passwords += 1
                self.say_to(visitor, "Rcon password incorrect or unset")
            return
        assert visitor.address in self._admins, "LANPilot logs in first"
        if number == session.RCON_NEXT_MAP:
            path = text()
            if path.lower() in self.maps:
                self.next_map = path
                self.say_to(visitor, f"Next map set to {path}")
            else:
                self.say_to(visitor, f"Rcon {path} doesn't exist")
        elif number == session.RCON_KICK:
            name, ban, _reason = text(), parameters.bit(), text()
            assert not ban
            self._later(self._kick(name.lower()))
        elif number == session.RCON_MESSAGE:
            assert text() == "", "to everybody"
            self.messages.append(text())
        else:
            assert number == session.RCON_EXEC
            self._command(text())

    async def _kick(self, name: str) -> None:
        await asyncio.sleep(self.kick_delay)
        for player in list(self.players):
            if not player.bot and name in (player.name.lower(), "invalid"):
                self.remove(player)

    def _command(self, line: str) -> None:
        self.commands.append(line)
        name, _, rest = line.partition(" ")
        match name.lower():
            case "servertravel":
                if not self.refuses_travel:
                    self._later(self._travel(rest))
            case "setbotcount":
                self.fill = self.people() + int(rest)
                self._follow()
            case "killbots":
                self.fill = 0
                self._follow()
            case "say":
                for visitor in self.visitors.values():
                    self.say_to(visitor, rest)

    def people(self) -> int:
        return sum(not (p.bot or p.spectator or p.inactive) for p in self.players)

    def _follow(self) -> None:
        wanted = self.fill if self.match_state == "InProgress" else self.warm_up
        bots = [item for item in self.players if item.bot]
        for bot in bots[max(0, wanted - self.people()) :]:
            self.remove(bot)
        for number in range(len(bots), wanted - self.people()):
            self.add(SimulatedPlayer(f"Bot {number}", bot=True))

    # --- maps --------------------------------------------------------------------------

    async def _travel(self, url: str) -> None:
        self.travels.append(url)
        for visitor in self.visitors.values():
            self.call(
                visitor, CONTROLLER_CHANNEL, session.CLIENT_TRAVEL, session.CONTROLLER_FIELDS, url
            )
        await asyncio.sleep(self.countdown)
        self.silent = self.info_beacon.silent = True
        self.visitors.clear()
        self._admins.clear()
        await asyncio.sleep(self.loading)
        if self.reporting:
            self.ended = True
            return
        path, *options = url.split("?")
        if path:
            self.level = path
        for option in options:
            key, _, value = option.partition("=")
            self.options[key] = value
        aliases = {item.alias: key for key, item in GAME_TYPES.items()}
        if game := aliases.get(self.options.get("Game", "")):
            self.game_class = f"/Script/UnrealTournament.{game}"
        self.fill = int(self.options.get("BotFill") or 0)
        self.match_state = "WaitingToStart"
        self._follow()
        self.silent = self.info_beacon.silent = False
