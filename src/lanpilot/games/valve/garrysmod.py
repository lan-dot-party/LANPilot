"""Garry's Mod.

A server has game modes: Sandbox and Trouble in Terrorist Town come with the game, others are
added. The console command ``gamemode <name>`` chooses the one the next map is loaded with, and
people stay. The console command ``lua_run`` runs a line of Lua, which tells what the engine's
commands do not: the game modes, teams and scores.

The game changes maps only where a game mode asks for it, and every game mode has settings of its
own for that, so LANPilot offers neither limits nor an order of the maps. Measured against a real
server: docs/games/valve.md, "Garry's Mod".
"""

from __future__ import annotations

import contextlib
import dataclasses
import re
import time
from collections.abc import Mapping, Sequence
from typing import ClassVar

from lanpilot.core.adapters import (
    AdapterError,
    Capability,
    CommandRejectedError,
    ConnectionSettings,
    MapRef,
    Player,
    ServerStatus,
    answer_lines,
)
from lanpilot.core.discovery import clean_text
from lanpilot.core.transports.a2s import query_info
from lanpilot.games.valve.common import (
    MAP_NAME,
    QUERY_TIMEOUT_SECONDS,
    STATS_INTERVAL_SECONDS,
    status_of,
    variable_value,
)
from lanpilot.games.valve.source import Source1Players
from lanpilot.i18n import M

__all__ = ["GarrysModAdapter"]

GAME_MODE = "gamemode"
# "base" is what the others are made from; it is not shown in the game's own menu either.
MODES_SCRIPT = (
    "lua_run for _,g in ipairs(engine.GetGamemodes()) do if g.menusystem then "
    'print("LANPilot gamemode "..g.name.." "..g.title) end end'
)
PLAYERS_SCRIPT = (
    "lua_run for _,p in ipairs(player.GetAll()) do "
    'print("LANPilot player "..p:UserID().." "..p:Team().." "..p:Frags().." "..p:Ping()'
    '.." "..team.GetName(p:Team())) end'
)
MODE_NAME = r"[A-Za-z0-9_-]{1,40}"
MODE_LINE = re.compile(rf"LANPilot gamemode ({MODE_NAME}) (.{{1,200}})")
MODE_TAG = re.compile(rf"(?:^|\s)gm:({MODE_NAME})(?:\s|$)")
PLAYER_LINE = re.compile(
    r"LANPilot player ([0-9]{1,9}) ([0-9]{1,5}) (-?[0-9]{1,9}) ([0-9]{1,5}) (.{1,200})"
)
NO_TEAM = ("0", "1001")  # joining, unassigned
MAX_MODES = 50
MAX_TEXT = 50


class GarrysModAdapter(Source1Players):
    id = "gmod"
    name = "Garry's Mod"
    family = "valve"
    soft_restart_command = None
    capabilities = Source1Players.capabilities - {Capability.RESTART_SOFT}
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "garrysmod", "gamebanana": "73"}
    avoid_tls_byte = True

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        self._modes: dict[str, str] = {}  # what the server calls a game mode -> its title
        self._modes_checked_at: float | None = None

    async def _status(self) -> ServerStatus:
        info = await query_info(self._host, self._port, QUERY_TIMEOUT_SECONDS)
        tag = MODE_TAG.search(info.keywords)
        now = time.monotonic()
        due = self._modes_checked_at is None or (
            now - self._modes_checked_at >= STATS_INTERVAL_SECONDS
        )
        if tag and tag[1] not in self._modes and due:
            self._modes_checked_at = now
            with contextlib.suppress(AdapterError):  # the status must work without RCON
                await self._game_modes()
        title = self._modes.get(tag[1]) if tag else None
        title = title or clean_text(info.game, MAX_TEXT)
        return dataclasses.replace(status_of(info), game_type=title)

    async def _game_modes(self) -> dict[str, str]:
        """The titles by name. A title that two game modes share gets the name behind it."""
        modes: dict[str, str] = {}
        for line in answer_lines(await self._execute(MODES_SCRIPT)):
            match = MODE_LINE.fullmatch(line.strip())
            if match is None or len(modes) >= MAX_MODES:
                continue
            title = clean_text(match[2], MAX_TEXT) or match[1]
            if title in modes.values():
                title = f"{title} ({match[1]})"
            modes[match[1]] = title
        self._modes = modes
        return modes

    async def list_maps(self) -> Sequence[MapRef]:
        listed = await super().list_maps()
        titles = (await self._game_modes()).values()
        if not titles:
            return listed  # lua_run is switched off
        return [MapRef(item.key, game_type=title) for title in titles for item in listed]

    async def change_map(self, target: MapRef) -> None:
        if not target.game_type:
            await self._change_level(target.key)
            return
        if not MAP_NAME.fullmatch(target.key):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        modes = await self._game_modes()
        mode = next((name for name, title in modes.items() if title == target.game_type), None)
        if mode is None:
            raise CommandRejectedError(M("This map or game type cannot be sent to the server."))
        before = variable_value(await self._execute(GAME_MODE), GAME_MODE)
        if before == mode:
            await self._change_level(target.key)
            return
        await self._execute(f"{GAME_MODE} {mode}")
        try:
            await self._change_level(target.key)
        except CommandRejectedError:
            # Otherwise the server would load its next map with the new game mode.
            if before in modes:
                await self._execute(f"{GAME_MODE} {before}")
            raise

    async def list_players(self) -> Sequence[Player]:
        players = await super().list_players()
        if not players:
            return players
        try:
            answer = await self._execute(PLAYERS_SCRIPT)
        except AdapterError:
            return players
        found = (PLAYER_LINE.fullmatch(line.strip()) for line in answer_lines(answer))
        standings = {match[1]: match for match in found if match is not None}
        return [
            _with_standing(player, standings[player.id]) if player.id in standings else player
            for player in players
        ]


def _with_standing(player: Player, line: re.Match[str]) -> Player:
    return dataclasses.replace(
        player,
        team=None if line[2] in NO_TEAM else clean_text(line[5], MAX_TEXT),
        score=int(line[3]),
        ping=None if player.bot else int(line[4]),
    )
