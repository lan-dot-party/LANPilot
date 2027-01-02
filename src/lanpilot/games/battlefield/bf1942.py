"""Battlefield 1942 with The Road to Rome and Secret Weapons (docs/games/battlefield.md)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar

from lanpilot.games.battlefield.common import BattlefieldAdapter
from lanpilot.games.battlefield.maps import STOCK_1942


class Battlefield1942Adapter(BattlefieldAdapter):
    id = "bf1942"
    name = "Battlefield 1942"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "bf1942"}
    game_types: ClassVar[Mapping[str, str]] = {
        "GPM_CQ": "Conquest",
        "GPM_COOP": "Co-op",
        "GPM_CTF": "Capture the Flag",
        "GPM_TDM": "Team Deathmatch",
        "GPM_OBJECTIVEMODE": "Objective Mode",
    }
    status_types: ClassVar[Mapping[str, str]] = {
        "conquest": "Conquest",
        "coop": "Co-op",
        "ctf": "Capture the Flag",
        "tdm": "Team Deathmatch",
        "objectivemode": "Objective Mode",
    }
    stock = STOCK_1942
    teams: ClassVar[Mapping[str, str]] = {"1": "Axis", "2": "Allies"}
    mod_key = "mapid"

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        return info.get("gamename") == "bfield1942"
