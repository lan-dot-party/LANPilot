"""The maps that come with the servers, with the game types they have files for.

The servers load them whether they are in ``maplist.con`` or not. Every one was loaded once in each
of its game types (docs/games/battlefield.md).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Level:
    """A map as the servers' commands want it, for example in a line of ``maplist.con``."""

    name: str
    mod: str
    code: str  # of the game type

    @property
    def words(self) -> str:
        return f"{self.name} {self.code} {self.mod}"


_ALL = "GPM_CQ GPM_COOP GPM_CTF GPM_TDM"
_ONE = "GPM_CQ"
_TWO = "GPM_CQ GPM_COOP"

_1942: Mapping[str, Mapping[str, str]] = {
    "bf1942": {
        _ONE: "aberdeen coral_sea invasion_of_the_philippines liberation_of_caen",
        _TWO: "battle_of_the_bulge iwo_jima market_garden",
        f"{_TWO} GPM_OBJECTIVEMODE": "battle_of_britain",
        f"{_TWO} GPM_CTF": "wake",
        f"{_TWO} GPM_TDM": "midway omaha_beach tobruk",
        _ALL: ("battleaxe berlin bocage el_alamein gazala guadalcanal kharkov kursk stalingrad"),
    },
    "xpack1": {_TWO: "cassino husky", _ALL: "anzio baytown salerno santo_croce"},
    "xpack2": {
        _ONE: "raid_on_agheila",
        f"{_TWO} GPM_OBJECTIVEMODE": "essen mimoyecques",
        _ALL: "gothic_line peenemunde",
        f"{_ALL} GPM_OBJECTIVEMODE": "eagles_nest hellendoorn kbely_airfield telemark",
    },
}
_VIETNAM: Mapping[str, Mapping[str, str]] = {
    "bfvietnam": {
        _ONE: "defense_of_con_thien fall_of_saigon operation_cedar_falls saigon68",
        _TWO: (
            "ho_chi_minh_trail ho_chi_minh_trail_alt hue hue_alt ia_drang khe_sahn "
            "landing_zone_albany lang_vei operation_flaming_dart operation_game_warden "
            "operation_hastings operation_irving quang_tri quang_tri_alt"
        ),
    },
    "bfv_ww2mod": {_TWO: "invasion_of_the_philippines iwo_jima wake"},
}


def _levels(mods: Mapping[str, Mapping[str, str]]) -> Iterator[Level]:
    for mod, groups in mods.items():
        maps = {name: codes for codes, names in groups.items() for name in names.split()}
        for name in sorted(maps):
            yield from (Level(name, mod, code) for code in maps[name].split())


STOCK_1942 = tuple(_levels(_1942))
STOCK_VIETNAM = tuple(_levels(_VIETNAM))
