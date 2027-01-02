"""Battlefield Vietnam with the WWII Mod (docs/games/battlefield.md)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar

from lanpilot.games.battlefield.common import BattlefieldAdapter
from lanpilot.games.battlefield.maps import STOCK_VIETNAM


class BattlefieldVietnamAdapter(BattlefieldAdapter):
    id = "bfvietnam"
    name = "Battlefield Vietnam"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "bfv"}
    game_types: ClassVar[Mapping[str, str]] = {
        "GPM_CQ": "Conquest",
        "GPM_COOP": "Co-op",
        "GPM_CTF": "Capture the Flag",
        "GPM_TDM": "Team Deathmatch",
        "GPM_CCOMBAT": "Custom Combat",
        "GPM_EVOL": "Evolution",
    }
    status_types: ClassVar[Mapping[str, str]] = {
        "conquest": "Conquest",
        "coop": "Co-op",
        "ctf": "Capture the Flag",
        "tdm": "Team Deathmatch",
        "customcombat": "Custom Combat",
        "evolution": "Evolution",
    }
    stock = STOCK_VIETNAM
    teams: ClassVar[Mapping[str, str]] = {"1": "NVA", "2": "US"}
    mod_key = "map_id"

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        # The title of the game is not in the answer, but only this one has the team.
        return "nva_team_ratio" in info
