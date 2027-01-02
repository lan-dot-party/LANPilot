"""Military Conflict: Vietnam, which runs on a branch of the engine of CS:GO.

**The server for Linux answers no command.** It takes the password, does what a command says, and
shows the output on its own console only. LANPilot therefore offers what can be done without an
answer, and what the status query tells: neither players nor limits, bots or the order of the maps.
The maps are the ones the game ships with, sorted by its own ``gamemodes.txt``; should a server
answer ``maps *``, that list counts. Measured against a real server: docs/games/valve.md,
"Military Conflict: Vietnam".
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import ClassVar

from lanpilot.core.adapters import Capability, CommandList, ConsoleCommand, MapRef
from lanpilot.core.commands import described
from lanpilot.core.transports.a2s import ServerInfo
from lanpilot.games.valve.commands import GOLDSRC_TEXTS
from lanpilot.games.valve.gametypes import GameType, GameTypesInStatus, game_type
from lanpilot.games.valve.source import SourceBase
from lanpilot.i18n import M

__all__ = ["MilitaryConflictVietnamAdapter"]

_MAPS = (
    "mcv_camp mcv_church mcv_depot mcv_embassy mcv_hospital mcv_outpost mcv_post mcv_saigon "
    "mcv_siege mcv_slums mcv_usns_card"
)
_FLAG_MAPS = (
    "mcv_camp mcv_depot mcv_hospital mcv_outpost mcv_post mcv_siege mcv_slums mcv_usns_card"
)
_BOMB_MAPS = (
    "mcv_camp mcv_church mcv_depot mcv_hospital mcv_outpost mcv_saigon mcv_slums mcv_usns_card"
)
_ZOMBIE_MAPS = "mcv_bridge mcv_mansion mcv_notre_dam mcv_ruins mcv_tower"
# game_type, game_mode, title and maps. The keys are what the status answer shows for them.
_MODES: tuple[tuple[int, int, GameType], ...] = (
    (0, 0, game_type("classic | teamdeathmatch", "Team Deathmatch", _MAPS)),
    (0, 4, game_type("classic | deathmatch", "Deathmatch", _MAPS)),
    (0, 3, game_type("classic | conquest", "Conquest", _MAPS)),
    (0, 2, game_type("classic | capturetheflag", "Capture the Flag", _FLAG_MAPS)),
    (0, 8, game_type("classic | demolition", "Demolition", _BOMB_MAPS)),
    (0, 9, game_type("classic | domination", "Domination", _MAPS)),
    (0, 5, game_type("classic | firefight", "Firefight", _MAPS)),
    (0, 7, game_type("classic | gungame", "Gun Game", _MAPS)),
    (0, 10, game_type("classic | gungamedeathmatch", "Gun Game Deathmatch", _MAPS)),
    (0, 13, game_type("classic | killconfirmed", "Kill Confirmed", _MAPS)),
    (0, 6, game_type("classic | lastmanstanding", "Last Man Standing", _MAPS)),
    (0, 11, game_type("classic | lastteamstanding", "Last Team Standing", _MAPS)),
    (0, 14, game_type("classic | oddball", "Oddball", _MAPS)),
    (0, 15, game_type("classic | flyingshotsmen", "Flying Shotsmen", _MAPS)),
    (4, 0, game_type("zombies | zombies", "Zombies", _ZOMBIE_MAPS, coop=True)),
    (3, 0, game_type("pve | teamdeathmatch", "PvE: Team Deathmatch", _MAPS, coop=True)),
    (3, 2, game_type("pve | capturetheflag", "PvE: Capture the Flag", _FLAG_MAPS, coop=True)),
    (3, 3, game_type("pve | conquest", "PvE: Conquest", _MAPS, coop=True)),
    (5, 0, game_type("dayofvictory | teamdeathmatch", "Day of Victory: Team Deathmatch", _MAPS)),
    (5, 1, game_type("dayofvictory | dov_firefight", "Day of Victory: Firefight", _MAPS)),
    (5, 2, game_type("dayofvictory | demolition", "Day of Victory: Demolition", _BOMB_MAPS)),
)

# Commands and settings the server has (measured), without the ones that only show something.
_COMMANDS = "addip banid bot_add bot_kick changelevel exec kick log map quit removeid removeip say"
_VARIABLES = (
    "bot_difficulty bot_quota hostname mapcyclefile mp_autoteambalance mp_forcerespawn "
    "mp_freezetime mp_friendlyfire mp_limitteams mp_maxrounds mp_roundtime mp_timelimit "
    "mp_winlimit sv_alltalk sv_cheats sv_gravity sv_password"
)
COMMANDS = CommandList(
    (
        *(described(name, GOLDSRC_TEXTS) for name in _COMMANDS.split()),
        *(described(name, GOLDSRC_TEXTS, variable=True) for name in _VARIABLES.split()),
        ConsoleCommand("mp_restartgame", M("<seconds>"), M("Restart the match after this time")),
        ConsoleCommand("nextlevel", M("<map>"), M("Map that is played next"), variable=True),
    ),
    complete=False,
)


class MilitaryConflictVietnamAdapter(GameTypesInStatus):
    id = "mcv"
    name = "Military Conflict: Vietnam"
    family = "valve"
    capabilities = SourceBase.capabilities | {Capability.COMMAND_LIST}
    image_lookup: ClassVar[Mapping[str, str]] = {"gamebanana": "17687"}
    game_types = tuple(kind for _, _, kind in _MODES)
    common_game_types = tuple(kind.name for kind in game_types)
    numbers: ClassVar[Mapping[str, tuple[int, int]]] = {
        kind.key: (first, second) for first, second, kind in _MODES
    }

    @classmethod
    def running_key(cls, info: ServerInfo) -> str:
        return info.game.lower()  # "Classic | TeamDeathmatch"

    async def _listed_maps(self) -> Sequence[MapRef]:
        stock = sorted(frozenset().union(*(kind.maps for kind in self.game_types)))
        return await super()._listed_maps() or [MapRef(name) for name in stock]

    async def change_map(self, target: MapRef) -> None:
        kind = self.chosen(target)
        if kind is not None:
            first, second = self.numbers[kind.key]
            await self._execute(f"game_type {first:d}")
            await self._execute(f"game_mode {second:d}")
        await self._change_level(target.key)

    async def list_commands(self) -> CommandList:
        return COMMANDS  # cvarlist answers nothing
