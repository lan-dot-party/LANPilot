"""Day of Defeat: Source, Half-Life 2: Deathmatch, Team Fortress 2, Half-Life Deathmatch: Source and
Black Mesa.

All of them are the Source base class with player control, as on CS:Source: their own id
and images, ``mp_restartgame 1`` as the round restart where it works. Black Mesa runs on an
older engine without the console command ``script``. Measured against real servers:
docs/games/valve.md.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import ClassVar

from lanpilot.core.adapters import BotOptions, Capability, LimitField
from lanpilot.games.valve.common import (
    CAMPAIGN_MAPS,
    FRAG_LIMIT,
    ROUND_LIMIT,
    TIME_LIMIT,
    WIN_LIMIT,
    RconBots,
    quota_options,
)
from lanpilot.games.valve.scripted import ScriptedRotation
from lanpilot.games.valve.source import Source1Players, SourceAdapter
from lanpilot.i18n import M

__all__ = [
    "BlackMesaAdapter",
    "DayOfDefeatSourceAdapter",
    "HalfLife2DeathmatchAdapter",
    "HalfLifeDeathmatchSourceAdapter",
    "TeamFortress2Adapter",
]


class DayOfDefeatSourceAdapter(ScriptedRotation):
    id = "dods"
    name = "Day of Defeat: Source"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "dods", "gamebanana": "10"}
    teams: ClassVar[Mapping[int, str]] = {1: "Spectator", 2: "Allies", 3: "Axis"}


class HalfLife2DeathmatchAdapter(ScriptedRotation):
    id = "hl2dm"
    name = "Half-Life 2: Deathmatch"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl2dm", "gamebanana": "5"}
    # Without mp_teamplay everybody is in team 0.
    teams: ClassVar[Mapping[int, str]] = {1: "Spectator", 2: "Combine", 3: "Rebels"}
    limit_fields = (TIME_LIMIT, FRAG_LIMIT)


class HalfLifeDeathmatchSourceAdapter(ScriptedRotation):
    """Without the round restart: on an empty server nothing showed whether it works."""

    id = "hldms"
    name = "Half-Life Deathmatch: Source"
    family = "valve"
    soft_restart_command = None
    capabilities = ScriptedRotation.capabilities - {Capability.RESTART_SOFT}
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl", "gamebanana": "1378"}
    teams: ClassVar[Mapping[int, str]] = {1: "Spectator"}
    limit_fields = (TIME_LIMIT, FRAG_LIMIT)


class BlackMesaAdapter(Source1Players, SourceAdapter):
    """The time limit is a number of **seconds**, and the game reads it when a match begins,
    after 30 seconds of warm-up. ``nextlevel`` waits for the end of the match, unlike on the
    games in scripted.py. ``mp_restartgame`` exists, but the game does not act on it."""

    id = "blackmesa"
    name = "Black Mesa"
    family = "valve"
    soft_restart_command = None
    capabilities = (Source1Players.capabilities | SourceAdapter.capabilities) - {
        Capability.RESTART_SOFT
    }
    image_lookup: ClassVar[Mapping[str, str]] = {"gamebanana": "12"}
    limit_fields = (
        LimitField("mp_timelimit", M("Time limit"), M("seconds"), most=9999),
        FRAG_LIMIT,
    )
    unplayable_maps = re.compile(rf"{CAMPAIGN_MAPS}|bm_c.*|credits", re.IGNORECASE)


class TeamFortress2Adapter(RconBots, ScriptedRotation):
    """Its bots come by themselves only when a person joins, and only on maps with a
    navigation mesh."""

    id = "tf2"
    name = "Team Fortress 2"
    family = "valve"
    capabilities = ScriptedRotation.capabilities | {Capability.BOTS}
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "tf2", "gamebanana": "297"}
    teams: ClassVar[Mapping[int, str]] = {1: "Spectator", 2: "Red", 3: "Blue"}
    limit_fields = (TIME_LIMIT, ROUND_LIMIT, WIN_LIMIT)
    bot_options: ClassVar[BotOptions | None] = quota_options(
        M(
            "The game's bots wait until a person joins (tf_bot_join_after_player), and play only "
            "on maps with a navigation mesh."
        )
    )
    bot_prefix = "tf_bot_"
    bot_kick_command = "tf_bot_kick all"  # needs the word; the plain command does nothing
