"""Simulator of a TOXIKK dedicated server: the LAN beacon and the game connection.

It behaves as the real server did when it was measured (docs/games/toxikk.md), its
unfriendly sides included: a wrong password is not answered, console output never comes
back, a kick looks for a name before it looks for a number, several calls share one bunch,
and a map the server does not have ends it (``ended``).

    async with ToxikkSimulator(password="secret", answer_port=port) as server:
        monkeypatch.setattr(udk_beacon, "BEACON_PORT", server.beacon_port)
        adapter = ToxikkAdapter(ToxikkConnection(host="127.0.0.1", port=server.port, …))
"""

from __future__ import annotations

import asyncio
import re
import socket
import struct
from collections.abc import Coroutine, Sequence
from dataclasses import dataclass, field
from itertools import count
from typing import Any

from lanpilot.core.transports.ue3net import BitReader, BitWriter, NetClass
from lanpilot.games.toxikk import netfields
from lanpilot.games.toxikk.session import DIALECT
from lanpilot.testing.ue3net import (
    LOOPBACK,
    Ue3Simulator,
    Visitor,
    write_function,
    write_property,
)

PACKAGE_START = 54493  # where the game's package starts in the numbering of objects
GAME_ID = 0x4D5707DB
CONTROLLER, VOTE, OWN_ENTRY = 2, 3, 12  # channels
FIRST_TEAM, FIRST_ENTRY = 20, 40
CLIENT_GAME_ENDED = 84  # a call LANPilot has no use for, in one bunch with ClientTravel
GAMES = (
    "cruzade.CRZBloodLust",
    "cruzade.CRZTeamGame",
    "cruzade.CRZSquadSurvival",
    "cruzade.CRZCellCapture",
)
DEFAULT_VOTES = (
    ("BL-Foundation", "cruzade.CRZBloodLust"),
    ("BL-Foundation", "cruzade.CRZTeamGame"),
    ("BL-Dekk", "cruzade.CRZBloodLust"),
    ("BL-Dekk", "cruzade.CRZSquadSurvival"),
    ("CC-Citadel", "cruzade.CRZCellCapture"),
)


@dataclass
class SimulatedPlayer:
    name: str
    bot: bool = False
    spectator: bool = False
    admin: bool = False
    inactive: bool = False
    score: float = 0.0
    ping: int = 0  # as sent: a quarter of the milliseconds
    team: int | None = None
    id: int = 0


@dataclass
class _View:
    """What one visitor was shown."""

    entry: SimulatedPlayer
    channels: dict[int, int] = field(default_factory=dict)  # player id -> channel


class ToxikkSimulator(Ue3Simulator):
    def __init__(
        self,
        *,
        password: str = "",
        game_password: str = "",
        answer_port: int = 0,
        answer_address: str = LOOPBACK,
        level: str = "BL-Foundation",
        game_class: str = "cruzade.CRZBloodLust",
        votes: Sequence[tuple[str, str]] = DEFAULT_VOTES,
        maps: Sequence[str] | None = None,
        players: Sequence[SimulatedPlayer] = (),
    ) -> None:
        packages = {name: bytes.fromhex(guid) for name, guid in netfields.PACKAGES.items()}
        packages["enginefonts"] = bytes(range(16))
        super().__init__(DIALECT, packages, level=level, game_class=game_class)
        self.password = password
        self.game_password = game_password
        self.answer = (answer_address, answer_port)
        self.server_name = "Simulated TOXIKK"
        self.max_players = 8
        self.max_spectators = 4
        self.votes = list(votes)
        #: Maps on the server's disk; the vote may name others.
        self.maps = {name.lower() for name in (maps or [name for name, _ in votes])}
        self.countdown = 0.05
        self.loading = 0.05
        self.entry_delay = 0.0  # between the entries of the player list
        self.kick_delay = 0.0
        self.ended = False
        self.beacon_port = 0
        self.beacon_queries = 0
        self.commands: list[str] = []
        self.wrong_passwords = 0
        self.options = "?bIsLanMatch=true?numplay=4"
        self._numbers = count(256)
        self.players: list[SimulatedPlayer] = []
        for player in players:
            self.add(player)
        self._views: dict[tuple[str, int], _View] = {}
        self._beacon: socket.socket | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    def add(self, player: SimulatedPlayer) -> SimulatedPlayer:
        player.id = player.id or next(self._numbers)
        self.players.append(player)
        return player

    # --- beacon ------------------------------------------------------------------------

    async def start(self, port: int = 0, beacon: tuple[str, int] = (LOOPBACK, 0)) -> None:
        await super().start(port)
        self._beacon = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._beacon.setblocking(False)
        self._beacon.bind(beacon)
        self.beacon_port = self._beacon.getsockname()[1]
        asyncio.get_running_loop().add_reader(self._beacon, self._answer_beacon)

    def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        if self._beacon is not None:
            asyncio.get_running_loop().remove_reader(self._beacon)
            self._beacon.close()
            self._beacon = None
        super().stop()

    def _answer_beacon(self) -> None:
        assert self._beacon is not None
        query = self._beacon.recv(2048)
        self.beacon_queries += 1
        if not self.silent and len(query) == 16 and query[6:8] == b"SQ":
            self._beacon.sendto(self.beacon(query[8:16]), self.answer)

    def beacon(self, nonce: bytes) -> bytes:
        def string(data: bytes) -> bytes:
            return struct.pack("!i", len(data)) + data

        humans = sum(not p.bot and not p.spectator and not p.inactive for p in self.players)
        body = struct.pack("!BBI", 7, 1, GAME_ID) + b"SR" + nonce
        body += socket.inet_aton(LOOPBACK) + struct.pack("!I", self.port)
        body += struct.pack("!4I", self.max_players - humans, 4, self.max_players, 8)
        body += bytes([1, 1, 1, 1, 1, 1, 1, 0, 0]) + bytes(8)
        body += string(b"")  # empty after a map change; the name is in the properties too
        body += struct.pack("!I", 1) + struct.pack("!iiB", 7, bool(self.game_password), 1)
        texts = {
            0x40000001: self.level.encode(),
            0x40000002: self.game_class.encode(),
            0x40000003: self.server_name.encode("latin-1"),
        }
        numbers = {
            0x100000F8: 25,
            0x100000F9: 20,
            0x100000F7: sum(player.bot for player in self.players),
        }
        body += struct.pack("!I", len(texts) + len(numbers))
        for number, text in texts.items():
            body += struct.pack("!IB", number, 4) + string(text) + b"\x02"
        for number, value in numbers.items():
            body += struct.pack("!IBi", number, 1, value) + b"\x01"
        return body

    # --- visits ------------------------------------------------------------------------

    @property
    def _controller(self) -> NetClass:
        name = "CRZSSPlayerController" if "Survival" in self.game_class else "CRZPlayerController"
        return next(item for item in netfields.CONTROLLERS if item.name == name)

    @property
    def _player(self) -> NetClass:
        return netfields.PLAYERS[self._controller.name]

    def refuses(self, visitor: Visitor) -> str | None:
        spectators = sum(player.spectator for player in self.players)
        if self.refusal is not None:
            return self.refusal
        if visitor.option("SpectatorOnly") == "1" and spectators >= self.max_spectators:
            return "cruzade.CRZGameMessage.MaxedOutMessage"
        given = visitor.option("Password")
        if self.game_password and given not in (self.game_password, self.password):
            return f"Engine.AccessControl.{'Wrong' if given else 'Need'}Password"
        return None

    def joined(self, visitor: Visitor) -> None:
        name = visitor.option("Name")[:20].upper()
        entry = SimulatedPlayer(name, spectator=visitor.option("SpectatorOnly") == "1")
        view = _View(self.add(entry))
        self._views[visitor.address] = view
        controller = self._controller
        fields = BitWriter().bits(0, 3)  # orientation; LANPilot does not read this bunch on
        self.open_object(visitor, CONTROLLER, PACKAGE_START + controller.default_object, fields)
        # A static object of the map and one of another package: nothing LANPilot knows.
        self.open_object(visitor, 90, 4711, BitWriter())
        self.open_object(visitor, 91, 1_000_000, BitWriter().bits(5, 7))
        vote = netfields.MAP_VOTE
        fields = write_property(BitWriter(), vote, "Owner", CONTROLLER)
        write_function(fields, vote, "ClientBeginVoting", -1)
        self.open_object(visitor, VOTE, PACKAGE_START + vote.default_object, fields)
        for index in (0, 1):
            fields = write_property(BitWriter(), netfields.TEAM, "TeamIndex", index)
            number = PACKAGE_START + netfields.TEAM.default_object
            self.open_object(visitor, FIRST_TEAM + index, number, fields)
        self._show(visitor, entry, OWN_ENTRY)
        own = write_property(BitWriter(), controller, "PlayerReplicationInfo", OWN_ENTRY)
        self.update(visitor, CONTROLLER, own)
        self._later(self._show_others(visitor))
        for address, other in self.visitors.items():
            if address != visitor.address and other.joined:
                self._show(other, entry)

    async def _show_others(self, visitor: Visitor) -> None:
        for player in list(self.players):
            view = self._views.get(visitor.address)
            if view is not None and player.id not in view.channels and player in self.players:
                self._show(visitor, player)
            if self.entry_delay:
                await asyncio.sleep(self.entry_delay)

    def _show(self, visitor: Visitor, player: SimulatedPlayer, channel: int | None = None) -> None:
        view = self._views.get(visitor.address)
        if view is None:
            return
        channel = channel or FIRST_ENTRY + player.id - 256
        view.channels[player.id] = channel
        net_class = self._player
        fields = BitWriter()
        write_property(fields, net_class, "PlayerName", player.name)
        write_property(fields, net_class, "PlayerID", player.id)
        for name, value in (
            ("bBot", player.bot),
            ("bOnlySpectator", player.spectator),
            ("bAdmin", player.admin),
            ("bIsInactive", player.inactive),
        ):
            if value:
                write_property(fields, net_class, name, value)
        if player.score:
            write_property(fields, net_class, "Score", player.score)
        if player.ping:
            write_property(fields, net_class, "Ping", player.ping)
        if player.team is not None:
            write_property(fields, net_class, "Team", FIRST_TEAM + player.team)
        self.open_object(visitor, channel, PACKAGE_START + net_class.default_object, fields)

    def left(self, visitor: Visitor) -> None:
        view = self._views.pop(visitor.address, None)
        if view is not None:
            self.remove(view.entry)

    def remove(self, player: SimulatedPlayer) -> None:
        if player in self.players:
            self.players.remove(player)
        for address, view in self._views.items():
            channel = view.channels.pop(player.id, None)
            if channel is not None and address in self.visitors:
                self.close_object(self.visitors[address], channel)

    def set(self, player: SimulatedPlayer, name: str, value: object) -> None:
        """Tell every visitor about a new value of an entry's property."""
        for address, view in self._views.items():
            channel = view.channels.get(player.id)
            if channel is not None and address in self.visitors:
                fields = write_property(BitWriter(), self._player, name, value)
                self.update(self.visitors[address], channel, fields)

    # --- calls -------------------------------------------------------------------------

    def called(self, visitor: Visitor, channel: int, data: BitReader) -> None:
        view = self._views.get(visitor.address)
        if view is None:
            return
        if channel == VOTE:
            assert data.below(len(netfields.MAP_VOTE.fields)) == netfields.MAP_VOTE.number(
                "ServerClientIsReady"
            )
            self._later(self._send_votes(visitor))
            return
        assert channel == CONTROLLER, "call on an object that is not the controller"
        function = self._controller.fields[data.below(len(self._controller.fields))].name

        def text() -> str:
            return data.string() if data.bit() else ""

        if function == "ServerAdminLogin":
            if text() == self.password and self.password:
                view.entry.admin = True
                # Messages are sent at once, changes of the player list a moment later.
                self.say("logged in as a server administrator.")
                self.set(view.entry, "bAdmin", True)
            else:
                self.wrong_passwords += 1
        elif not view.entry.admin:
            return
        elif function == "ServerAdmin":
            self._command(text())
        elif function == "ServerKickBan":
            target, ban = text(), data.bit()
            assert not ban, "LANPilot does not ban"
            self._later(self._kick(target))
        elif function == "ServerChangeMap":
            self._later(self._travel(text()))
        elif function == "ServerRestartMap":
            self._later(self._travel("?restart"))
        else:
            raise AssertionError(f"unexpected call of {function!r}")

    def say(self, text: str) -> None:
        for visitor in self.visitors.values():
            if visitor.address in self._views:
                message = write_function(
                    BitWriter(), self._controller, "TeamMessage", OWN_ENTRY, text, "Event", None
                )
                self.update(visitor, CONTROLLER, message)

    def _command(self, line: str) -> None:
        self.commands.append(line)
        for part in line.split("|"):
            match = re.match(r"\s*([A-Za-z0-9]*)\s*(.*)", part)
            name, rest = (match.group(1).lower(), match.group(2)) if match else ("", "")
            if name == "admin":
                self._command(rest)
            elif name in ("quit", "exit", "disconnect", "debug"):
                self._end()
            elif name == "say":
                self.say(rest)

    async def _kick(self, target: str) -> None:
        found = [p for p in self.players if p.name.lower() == target.lower()]
        found = found or [p for p in self.players if str(p.id) == target]
        if found and not found[0].admin:
            await asyncio.sleep(self.kick_delay)
            self.remove(found[0])

    async def _send_votes(self, visitor: Visitor) -> None:
        vote = netfields.MAP_VOTE
        games = list(dict.fromkeys(["", *(game for _, game in self.votes)]))
        texts = tuple((games + [""] * 16)[:16])
        options = write_function(
            BitWriter(), vote, "ClientReceiveVoteOptions", None, len(games), texts
        )
        self.update(visitor, VOTE, options)
        # The first entry stands for "play this again" and has neither map nor game type.
        rows: dict[str, dict[int, int]] = {"": {0: 1}}
        for number, (level, game) in enumerate(self.votes, 2):
            rows.setdefault(level, {})[games.index(game)] = number
        for level, cells in rows.items():
            await asyncio.sleep(0)
            row = (level, "Previews.Map", tuple((cells.get(n, 0), 0) for n in range(32)))
            self.update(
                visitor, VOTE, write_function(BitWriter(), vote, "ClientReceiveMapVoteData", row)
            )
        self.update(visitor, VOTE, write_function(BitWriter(), vote, "ClientBeginVoting", -1))

    # --- map change --------------------------------------------------------------------

    async def _travel(self, url: str) -> None:
        level, _, options = url.partition("?")
        restart = options.lower() == "restart"
        exists = restart or level.lower() in self.maps
        for visitor in list(self.visitors.values()):
            if visitor.address in self._views:
                calls = write_function(
                    BitWriter(), self._controller, CLIENT_GAME_ENDED, None, False
                )
                guid = (1, 2, 3, -4) if exists else None
                write_function(calls, self._controller, "ClientTravel", url, 2, False, guid)
                self.update(visitor, CONTROLLER, calls)
        await asyncio.sleep(self.countdown)
        self.silent = True
        self.end_visits()
        self._views.clear()
        self.players = [player for player in self.players if player.bot]
        if not exists:
            self._end()
            return
        await asyncio.sleep(self.loading)
        if not restart:
            self.level = level.upper() if level.islower() else level
            for option in options.split("?"):
                key, _, value = option.partition("=")
                if key.lower() == "game":
                    self.game_class = value
        self.silent = False

    def _end(self) -> None:
        """The server process is gone."""
        self.ended = True
        self.silent = True
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    def _later(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
