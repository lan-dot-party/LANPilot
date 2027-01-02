"""Ricochet, Deathmatch Classic, Sven Co-op and the free Half-Life mods Natural Selection, The
Specialists, Action Half-Life, BrainBread, Base Defense and Vampire Slayer.

All of them are the GoldSrc base class with their own id and images. None offers the round
restart: The Specialists (``restartround``) and Vampire Slayer (``sv_restart``) have a command for
it, but without players nothing showed that it works. Measured against real servers:
docs/games/valve.md, "Half-Life mods".
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import ClassVar

from lanpilot.core.adapters import MapRef
from lanpilot.games.valve.common import (
    CAMPAIGN_MAPS,
    FRAG_LIMIT,
    TIME_LIMIT,
    UNPLAYABLE_IN_MODS,
)
from lanpilot.games.valve.goldsrc import GoldSrcAdapter, GoldSrcEngine

__all__ = [
    "ActionHalfLifeAdapter",
    "BaseDefenseAdapter",
    "BrainBreadAdapter",
    "DeathmatchClassicAdapter",
    "NaturalSelectionAdapter",
    "RicochetAdapter",
    "SvenCoopAdapter",
    "TheSpecialistsAdapter",
    "VampireSlayerAdapter",
]


class RicochetAdapter(GoldSrcAdapter):
    id = "ricochet"
    name = "Ricochet"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl", "gamebanana": "270"}
    limit_fields = (TIME_LIMIT, FRAG_LIMIT)
    unplayable_maps = UNPLAYABLE_IN_MODS


class DeathmatchClassicAdapter(GoldSrcAdapter):
    id = "dmc"
    name = "Deathmatch Classic"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl", "gamebanana": "558"}
    limit_fields = (TIME_LIMIT, FRAG_LIMIT)
    unplayable_maps = UNPLAYABLE_IN_MODS


class SvenCoopAdapter(GoldSrcAdapter):
    """Sven Co-op runs on its own version of the engine. Every map sets its own time limit when it
    loads, and the campaign maps none."""

    id = "svencoop"
    name = "Sven Co-op"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl", "gamebanana": "54"}
    # "_server_start" is the empty map a server without a start map begins with.
    unplayable_maps = re.compile(f"{CAMPAIGN_MAPS}|_server_start", re.IGNORECASE)

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        # The game picks the next map when a map begins, so a new list would count one map late.
        await super().set_rotation(maps, first, source)
        await self._execute(f"mp_nextmap_cycle {maps[first].key}")


class NaturalSelectionAdapter(GoldSrcAdapter):
    """A match that runs goes on when the time is over; the map changes after it."""

    id = "ns"
    name = "Natural Selection"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl", "gamebanana": "152"}
    unplayable_maps = UNPLAYABLE_IN_MODS


class TheSpecialistsAdapter(GoldSrcAdapter):
    id = "ts"
    name = "The Specialists"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl", "gamebanana": "62"}
    limit_fields = (TIME_LIMIT, FRAG_LIMIT)
    unplayable_maps = UNPLAYABLE_IN_MODS


class ActionHalfLifeAdapter(GoldSrcAdapter):
    id = "ahl"
    name = "Action Half-Life"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl", "gamebanana": "1218"}
    limit_fields = (TIME_LIMIT, FRAG_LIMIT)
    unplayable_maps = UNPLAYABLE_IN_MODS


class BrainBreadAdapter(GoldSrcAdapter):
    """The game picks the next map when a map begins and has no way to change it: a new order of
    the maps counts from the map after the next one."""

    id = "brainbread"
    name = "BrainBread"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl", "gamebanana": "39"}
    limit_fields = (TIME_LIMIT, FRAG_LIMIT)
    unplayable_maps = UNPLAYABLE_IN_MODS


class BaseDefenseAdapter(GoldSrcEngine):
    """A co-op game: a map ends when the players win or lose, not by the clock. Neither the time
    limit nor the order of the maps did anything on a server without players."""

    id = "bdef"
    name = "Base Defense"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl", "gamebanana": "6368"}
    unplayable_maps = UNPLAYABLE_IN_MODS


class VampireSlayerAdapter(GoldSrcAdapter):
    id = "vs"
    name = "Vampire Slayer"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl", "gamebanana": "5345"}
    unplayable_maps = UNPLAYABLE_IN_MODS
