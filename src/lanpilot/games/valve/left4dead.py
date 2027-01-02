"""Left 4 Dead and Left 4 Dead 2.

Both are played along campaigns: the game itself goes on to the next chapter, so there are
neither limits nor an order of the maps to set. The game type is loaded with the map:

* **Left 4 Dead** has the variable ``mp_gamemode``; after it ``changelevel`` loads the map with
  the new game type.
* **Left 4 Dead 2** hides that variable, and ``changelevel`` keeps the game type that runs. Only
  ``map <map> <game type>`` changes it. That starts the server's game anew, so LANPilot takes it
  for another game type only.

An unknown game type is refused by the first and taken as Co-op by the second. The table comes
from the games' own mission files. Measured against real servers: docs/games/valve.md, "Left 4
Dead".
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import ClassVar

from lanpilot.core.adapters import Capability, CommandRejectedError, MapRef
from lanpilot.core.transports.a2s import ServerInfo
from lanpilot.games.valve.common import CAMPAIGN_MAPS, variable_value
from lanpilot.games.valve.gametypes import GameTypesInStatus, game_type
from lanpilot.games.valve.source import Source1Players

__all__ = ["Left4Dead2Adapter", "Left4DeadAdapter"]

GAME_MODE = "mp_gamemode"
# "L4D - Co-op - Normal", "L4D - Versus"
GAME_NAME = re.compile(r"L4D - ([A-Za-z -]{1,30}?)(?: - .*)?")

_L4D_NEW = (
    "l4d_garage01_alleys l4d_garage02_lots l4d_river01_docks l4d_river02_barge l4d_river03_port "
)
_L4D_CHAPTERS = (
    "airport01_greenhouse airport02_offices airport03_garage airport04_terminal airport05_runway "
    "farm01_hilltop farm02_traintunnel farm03_bridge farm04_barn farm05_cornfield "
    "hospital01_apartment hospital02_subway hospital03_sewers hospital04_interior "
    "hospital05_rooftop smalltown01_caves smalltown02_drainage smalltown03_ranchhouse "
    "smalltown04_mainstreet smalltown05_houseboat"
)


def _with_prefix(prefix: str, names: str) -> str:
    return " ".join(prefix + name for name in names.split())


class Left4DeadAdapter(GameTypesInStatus, Source1Players):
    id = "l4d"
    name = "Left 4 Dead"
    family = "valve"
    soft_restart_command = None
    capabilities = Source1Players.capabilities - {Capability.RESTART_SOFT}
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "l4d", "gamebanana": "222"}
    unplayable_maps = re.compile(rf"{CAMPAIGN_MAPS}|credits|tutorial_.*", re.IGNORECASE)
    game_types = (
        game_type(
            "coop",
            "Co-op",
            _L4D_NEW + _with_prefix("l4d_", _L4D_CHAPTERS),
            coop=True,
        ),
        game_type(
            "versus",
            "Versus",
            _L4D_NEW + _with_prefix("l4d_vs_", _L4D_CHAPTERS),
        ),
        game_type(
            "survival",
            "Survival",
            "l4d_airport02_offices l4d_airport03_garage l4d_airport04_terminal "
            "l4d_farm02_traintunnel l4d_farm03_bridge l4d_garage01_alleys l4d_garage02_lots "
            "l4d_hospital02_subway l4d_hospital03_sewers l4d_hospital04_interior l4d_river01_docks "
            "l4d_river03_port l4d_smalltown02_drainage l4d_smalltown03_ranchhouse "
            "l4d_smalltown04_mainstreet l4d_sv_lighthouse l4d_vs_airport05_runway "
            "l4d_vs_farm05_cornfield l4d_vs_hospital05_rooftop l4d_vs_smalltown05_houseboat",
            coop=True,
        ),
    )
    common_game_types = tuple(item.name for item in game_types)

    @classmethod
    def running_key(cls, info: ServerInfo) -> str:
        match = GAME_NAME.fullmatch(info.game)
        named = match[1] if match else ""
        return next((item.key for item in cls.game_types if item.name == named), "")

    async def change_map(self, target: MapRef) -> None:
        kind = self.chosen(target)
        before = variable_value(await self._execute(GAME_MODE), GAME_MODE) if kind else None
        if kind is None or before == kind.key:
            await self._change_level(target.key)
            return
        await self._execute(f"{GAME_MODE} {kind.key}")
        try:
            await self._change_level(target.key)
        except CommandRejectedError:
            # Otherwise the server would go on with the new game type.
            if before is not None and self.by_key(before) is not None:
                await self._execute(f"{GAME_MODE} {before}")
            raise


_L4D2_CHAPTERS = (
    "c1m1_hotel c1m2_streets c1m3_mall c1m4_atrium c2m1_highway c2m2_fairgrounds c2m3_coaster "
    "c2m4_barns c2m5_concert c3m1_plankcountry c3m2_swamp c3m3_shantytown c3m4_plantation "
    "c4m1_milltown_a c4m2_sugarmill_a c4m3_sugarmill_b c4m4_milltown_b c4m5_milltown_escape "
    "c5m1_waterfront c5m2_park c5m3_cemetery c5m4_quarter c5m5_bridge c6m1_riverbank c6m2_bedlam "
    "c6m3_port c7m1_docks c7m2_barge c7m3_port c8m1_apartment c8m2_subway c8m3_sewers "
    "c8m4_interior c8m5_rooftop c9m1_alleys c9m2_lots c10m1_caves c10m2_drainage c10m3_ranchhouse "
    "c10m4_mainstreet c10m5_houseboat c11m1_greenhouse c11m2_offices c11m3_garage c11m4_terminal "
    "c11m5_runway c12m1_hilltop c12m2_traintunnel c12m3_bridge c12m4_barn c12m5_cornfield "
    "c13m1_alpinecreek c13m2_southpinestream c13m3_memorialbridge c13m4_cutthroatcreek "
    "c14m1_junkyard c14m2_lighthouse"
)


class Left4Dead2Adapter(GameTypesInStatus, Source1Players):
    id = "l4d2"
    name = "Left 4 Dead 2"
    family = "valve"
    soft_restart_command = None
    capabilities = Source1Players.capabilities - {Capability.RESTART_SOFT}
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "left4dead2", "gamebanana": "3456"}
    unplayable_maps = re.compile(
        rf"{CAMPAIGN_MAPS}|credits|tutorial_.*|styleguide_.*|motionprimingtest.*"
        r"|navigationtest_.*|curling_stadium|zoo.*|.*_sndscape",
        re.IGNORECASE,
    )
    game_types = (
        game_type("coop", "Co-op", _L4D2_CHAPTERS, coop=True),
        game_type("realism", "Realism", _L4D2_CHAPTERS, coop=True),
        game_type("versus", "Versus", _L4D2_CHAPTERS),
        game_type(
            "survival",
            "Survival",
            "c1m2_streets c1m4_atrium c2m1_highway c2m4_barns c2m5_concert c3m1_plankcountry "
            "c3m3_shantytown c3m4_plantation c4m1_milltown_a c4m2_sugarmill_a c4m3_sugarmill_b "
            "c5m1_waterfront c5m2_park c5m3_cemetery c5m4_quarter c5m5_bridge c6m1_riverbank "
            "c6m2_bedlam c6m3_port c7m1_docks c7m2_barge c7m3_port c8m2_subway c8m3_sewers "
            "c8m4_interior c8m5_rooftop c9m1_alleys c9m2_lots c10m2_drainage c10m3_ranchhouse "
            "c10m4_mainstreet c10m5_houseboat c11m2_offices c11m3_garage c11m4_terminal "
            "c11m5_runway c12m2_traintunnel c12m3_bridge c12m5_cornfield c13m3_memorialbridge "
            "c13m4_cutthroatcreek c14m1_junkyard c14m2_lighthouse",
            coop=True,
        ),
        game_type(
            "scavenge",
            "Scavenge",
            "c1m4_atrium c2m1_highway c3m1_plankcountry c4m1_milltown_a c4m2_sugarmill_a "
            "c4m3_sugarmill_b c5m2_park c6m1_riverbank c6m2_bedlam c6m3_port c7m1_docks "
            "c7m2_barge c8m1_apartment c8m5_rooftop c9m1_alleys c10m3_ranchhouse c11m4_terminal "
            "c12m5_cornfield c14m1_junkyard c14m2_lighthouse",
        ),
    )
    common_game_types = tuple(item.name for item in game_types)

    @classmethod
    def running_key(cls, info: ServerInfo) -> str:
        # Tags: "versus,empty,insecure". Behind sv_tags the order may differ.
        tags = info.keywords.lower().split(",")
        return next((tag for tag in tags if cls.by_key(tag) is not None), "")

    async def change_map(self, target: MapRef) -> None:
        kind = self.chosen(target)
        if kind is None or (await self._status()).game_type == kind.name:
            await self._change_level(target.key)
        else:
            await self._change_level(target.key, command="map", mode=kind.key)
