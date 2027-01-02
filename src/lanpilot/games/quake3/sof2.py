"""Soldier of Fortune II: Double Helix (1.02 and 1.03).

Quake 3's protocol and commands with the game types of the Call of Duty kind: names instead of
numbers. The server sends every word of a list in a packet of its own, so ``cvarlist`` is asked
for in parts. It plays its maps from a file (``sv_mapcycle``) that cannot be written from here.
Facts: docs/games/quake3.md, "Soldier of Fortune II".
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import ClassVar

from pydantic import Field

from lanpilot.core.adapters import ConnectionSettings, LimitField
from lanpilot.games.quake3.common import IpBanAdapter, Quake3Connection, directory_maps
from lanpilot.i18n import M

LIMITS = {
    "timelimit": LimitField("timelimit", M("Time limit"), M("minutes")),
    "scorelimit": LimitField("scorelimit", M("Score limit")),
}


class SoldierOfFortuneConnection(Quake3Connection):
    port: int = Field(
        default=20100,
        title=M("Port"),
        description=M("The game port; status and RCON use it too."),
        ge=1,
        le=65535,
    )


class SoldierOfFortune2Adapter(IpBanAdapter):
    id = "sof2"
    name = "Soldier of Fortune II"
    connection_schema: ClassVar[type[ConnectionSettings]] = SoldierOfFortuneConnection
    game_types: ClassVar[Mapping[str, str]] = {
        "dm": "Deathmatch",
        "tdm": "Team Deathmatch",
        "ctf": "Capture the Flag",
        "inf": "Infiltration",
        "elim": "Elimination",
        "dem": "Demolition",
    }
    # From the game's arena scripts; the server falls back to Deathmatch for the others.
    map_game_types: ClassVar[Mapping[str, str]] = {
        "mp_barn": "elim",
        "mp_col1": "dm tdm elim inf ctf",
        "mp_finca": "dm tdm inf",
        "mp_hk1": "dm tdm inf elim",
        "mp_hos1": "dm tdm",
        "mp_hos2": "dm tdm elim dem inf",
        "mp_kam1": "dm tdm elim",
        "mp_kam2": "dm tdm ctf",
        "mp_pra1": "dm tdm elim",
        "mp_raven": "dm tdm elim inf",
        "mp_shop": "dm tdm elim inf",
    }
    # The chapters of the single-player game, and the ground of randomly made maps.
    unplayable_maps = re.compile(
        r"(?:air|arm|cem|col|finca|hk|hos|kam|liner|pra|shop|tut)\d+|inf|arioche/.*"
    )
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "sof2"}
    kick_takes_reason = True
    ban_command = "banip"  # stays in the server's file sof2mp.ban
    variable_patterns = (
        "g_*",
        "sv_*",
        "gt_*",
        "bot_*",
        "com_*",
        "net_*",
        "timelimit",
        "scorelimit",
    )
    limits_shared = True

    async def _reported_maps(self) -> list[str]:
        return directory_maps(await self._execute("dir maps bsp"))

    def _limit_fields(self, code: str) -> dict[str, LimitField]:
        return LIMITS

    async def _limit_values(
        self, cvars: Iterable[str], info: Mapping[str, str]
    ) -> dict[str, str | None]:
        return {cvar: info.get(cvar) for cvar in cvars}  # the status has them, without RCON

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        return info.get("version", "").lower().startswith("sof2mp")
