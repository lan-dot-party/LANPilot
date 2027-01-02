"""Quake 3 Arena (id Tech 3, 1.32c and engines that kept its console, such as ioquake3).

Maps come from ``dir maps bsp``, which also lists the maps inside the pk3 archives. Game
types are numbers; the soft restart is ``map_restart``, the hard one loads the current map
again. A ban is by IP address (``addip``). Facts: docs/games/quake3.md.

Bots fill the server up to ``bot_minplayers`` players, one every ten seconds. In the team
modes the game counts each team by itself, so LANPilot sends half of the number (rounded up).
``g_spSkill`` is the skill of bots that join from now on; for a new one LANPilot removes the
bots that play, and the server brings others.

A Quake 3 server with bots can hang for good while it loads another map (measured several times
with 1.32c). LANPilot therefore sends the bots away before it changes the map and lets the
server bring new ones afterwards.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import ClassVar

from lanpilot.core.adapters import (
    BotMode,
    BotOptions,
    BotSettings,
    Capability,
    CommandRejectedError,
    ConnectionSettings,
    LimitField,
)
from lanpilot.games.quake3.common import (
    IpBanAdapter,
    NextMapRotation,
    directory_maps,
)
from lanpilot.i18n import M

TEAM_GAME_TYPES = frozenset({"3", "4"})
# g_spSkill and the names of the game's own menu.
BOT_LEVELS = {
    "1": "I Can Win",
    "2": "Bring It On",
    "3": "Hurt Me Plenty",
    "4": "Hardcore",
    "5": "Nightmare!",
}
TIME_LIMIT = LimitField("timelimit", M("Time limit"), M("minutes"))
FRAG_LIMIT = LimitField("fraglimit", M("Frag limit"))
CAPTURE_LIMIT = LimitField("capturelimit", M("Capture limit"))
REMOVE_ALL_BOTS = "kick allbots"


class Quake3ArenaAdapter(NextMapRotation, IpBanAdapter):
    id = "q3a"
    name = "Quake III Arena"
    # 2 is the single-player mode, which a dedicated server cannot run.
    game_types: ClassVar[Mapping[str, str]] = {
        "0": "Free For All",
        "1": "Tournament",
        "3": "Team Deathmatch",
        "4": "Capture the Flag",
    }
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "q3"}
    unplayable_maps = re.compile(r"test_.*")

    capabilities = IpBanAdapter.capabilities | NextMapRotation.capabilities | {Capability.BOTS}
    config_folder = "baseq3"
    rotation_hint = M(
        "On a server without people the game stays on the scoreboard after a match and does not "
        "change the map."
    )
    bot_options = BotOptions(
        modes=(BotMode.FILL,),
        levels=BOT_LEVELS,
        max_count=64,
        hint=M(
            "The server adds or removes one bot every ten seconds. On an empty server whose "
            "time limit is over, bots come only after a restart of the match."
        ),
    )

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        self._bots_count = 0  # as set last: a team mode only keeps half of it, rounded up

    async def _teams(self) -> int:
        """How many times the server counts to ``bot_minplayers``: once per team."""
        info = await self._running()
        return 2 if info.get("g_gametype") in TEAM_GAME_TYPES else 1

    async def read_bots(self) -> BotSettings:
        teams = await self._teams()
        stored = await self._cvar("bot_minplayers")
        each = int(stored) if stored.isascii() and stored.isdecimal() and len(stored) < 4 else 0
        level = await self._cvar("g_spSkill")
        return BotSettings(
            count=self._bots_count if each == _each(self._bots_count, teams) else each * teams,
            mode=BotMode.FILL,
            level=level if level in BOT_LEVELS else None,
        )

    async def set_bots(self, settings: BotSettings) -> None:
        if settings.level not in BOT_LEVELS:
            raise CommandRejectedError(M("These bot settings cannot be sent to the server."))
        teams = await self._teams()
        if settings.count and await self._cvar("bot_enable") == "0":
            raise CommandRejectedError(M("The server was started without bots (bot_enable 0)."))
        new_level = await self._cvar("g_spSkill") != settings.level
        if new_level:
            await self._execute(f"g_spSkill {settings.level}")
        await self._execute(f"bot_minplayers {_each(settings.count, teams):d}")
        if new_level or not settings.count:  # with 0 the server leaves the bots alone
            await self._execute(REMOVE_ALL_BOTS)
        self._bots_count = settings.count

    async def _load(self, name: str) -> None:
        if not any(entry.address.lower() == "bot" for entry in await self._entries()):
            await super()._load(name)
            return
        fill = await self._cvar("bot_minplayers")
        await self._execute("bot_minplayers 0")
        await self._execute(REMOVE_ALL_BOTS)
        try:
            await super()._load(name)
        finally:
            if fill.isascii() and fill.isdecimal() and len(fill) < 4 and int(fill):
                await self._execute(f"bot_minplayers {int(fill):d}")

    def _before_next(self, code: str | None) -> str:
        # The bots go first, because the server can hang if it loads a map with them.
        return f"{REMOVE_ALL_BOTS}; "

    # One timelimit for all game types: LANPilot remembers what the server had.
    limits_shared = True

    def _limit_fields(self, code: str) -> dict[str, LimitField]:
        score = CAPTURE_LIMIT if code == "4" else FRAG_LIMIT
        return {field.key: field for field in (TIME_LIMIT, score)}

    async def _limit_values(
        self, cvars: Iterable[str], info: Mapping[str, str]
    ) -> dict[str, str | None]:
        return {cvar: info.get(cvar) for cvar in cvars}  # the status has them, without RCON

    async def _reported_maps(self) -> list[str]:
        return directory_maps(await self._execute("dir maps bsp"))

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        version = info.get("version", "").lower()
        return "call of duty" not in info.get("gamename", "").lower() and version.startswith(
            ("q3 ", "ioq3", "quake3")
        )


def _each(count: int, teams: int) -> int:
    return -(-count // teams)
