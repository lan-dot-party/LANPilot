"""Counter-Strike 1.5 and Half-Life Deathmatch on the last server from before Steam (HLDS
3.1.1.1 from 2003, network protocol 46), which LAN parties without Steam still run.

They differ from the later versions in two places: the server only answers the older status query
``details``, and a kick needs a space before the user id. Measured against real servers:
docs/games/valve.md, "Half-Life and Counter-Strike without Steam".
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar

from lanpilot.core.adapters import Capability
from lanpilot.core.transports import a2s
from lanpilot.games.valve.common import FRAG_LIMIT, ROUND_LIMIT, TIME_LIMIT, WIN_LIMIT
from lanpilot.games.valve.goldsrc import (
    COUNTER_STRIKE_MODELS,
    GOLDSRC_CAPABILITIES,
    GoldSrcAdapter,
)

__all__ = ["CounterStrike15Adapter", "HalfLifeWonAdapter", "WonAdapter"]


class WonAdapter(GoldSrcAdapter):
    """What the old server does differently. Not registered itself."""

    status_query = a2s.DETAILS_QUERY

    def _kick_command(self, user_id: str, message: str) -> str:
        # "kick #5" does nothing here, and the server does not say so.
        return f"kick # {user_id} {message}".rstrip()


class CounterStrike15Adapter(WonAdapter):
    id = "cs15"
    name = "Counter-Strike 1.5"
    family = "counterstrike"
    capabilities = GOLDSRC_CAPABILITIES | {Capability.RESTART_SOFT}
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "cs", "gamebanana": "4254"}
    soft_restart_command = "sv_restart 1"
    limit_fields = (TIME_LIMIT, ROUND_LIMIT, WIN_LIMIT)
    team_models = COUNTER_STRIKE_MODELS


class HalfLifeWonAdapter(WonAdapter):
    """No round restart, as on the later Half-Life."""

    id = "hlwon"
    name = "Half-Life Deathmatch (WON)"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl", "gamebanana": "34"}
    limit_fields = (TIME_LIMIT, FRAG_LIMIT)
