"""Insurgency (2014) and Day of Infamy, which is made from it.

``changelevel <map> <game type>`` loads a map with a game type, ``nextlevel "<map> <game type>"``
names the next one. The table comes from the games' own map scripts: a server asked for a game
type a map does not have takes another one without a word.

A server can have a **playlist** (``sv_playlist``, set in LinuxGSM's configuration for
Insurgency). It lets only its own maps and game types through; asked for another one, the
server loads some map of the playlist. LANPilot therefore empties ``sv_playlist`` before it
changes the map or names the next one. The server's configuration sets it again with every map.

Measured against real servers: docs/games/valve.md, "Insurgency and Day of Infamy".
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import ClassVar

from lanpilot.core.adapters import (
    CommandRejectedError,
    LimitField,
    MapRef,
    ProtocolError,
    RestartMode,
    Rotation,
    RotationFile,
    RotationScope,
)
from lanpilot.core.transports.a2s import ServerInfo
from lanpilot.games.valve.common import (
    CAMPAIGN_MAPS,
    ROUND_LIMIT,
    TIME_LIMIT,
    WIN_LIMIT,
    variable_value,
)
from lanpilot.games.valve.gametypes import GameTypesInStatus, game_type
from lanpilot.games.valve.source import NEXT_LEVEL, Source1Players, SourceAdapter
from lanpilot.i18n import M

__all__ = ["DayOfInfamyAdapter", "InsurgencyAdapter"]

PLAYLIST = "sv_playlist"
PLAYLIST_NAME = re.compile(r"[A-Za-z0-9_./-]{1,100}")
NEXT_MAP = re.compile(r"([A-Za-z0-9_-]{1,64})(?:\s+([A-Za-z0-9_]{1,40}))?")


class PlaylistGame(GameTypesInStatus, Source1Players, SourceAdapter):
    """Not registered itself."""

    capabilities = Source1Players.capabilities | SourceAdapter.capabilities
    rotation_scope = RotationScope.MIXED
    # The game types set the number of rounds with every map; the other limits stay.
    limits_shared = True

    @classmethod
    def running_key(cls, info: ServerInfo) -> str:
        # Tags: "g:checkpoint,p:nwi/coop,t:classic,v:2424,pure:-1,battleye,"
        tags = (tag.partition(":") for tag in info.keywords.split(","))
        return next((value for name, _, value in tags if name == "g"), "")

    @classmethod
    def table_name(cls, map_name: str) -> str:
        return super().table_name(map_name).removesuffix("_night")

    async def _leave_playlist(self) -> str:
        """Let every map through until the server reads its configuration again. Returns the
        playlist it had."""
        value = variable_value(await self._execute(PLAYLIST), PLAYLIST) or ""
        if value:
            await self._execute(f'{PLAYLIST} ""')
        return value

    async def _back_to_playlist(self, playlist: str) -> None:
        if PLAYLIST_NAME.fullmatch(playlist):
            await self._execute(f"{PLAYLIST} {playlist}")

    async def change_map(self, target: MapRef) -> None:
        kind = self.chosen(target)
        playlist = await self._leave_playlist()
        try:
            await self._change_level(target.key, mode=kind.key if kind else "")
        except CommandRejectedError:
            await self._back_to_playlist(playlist)
            raise

    async def restart(self, mode: RestartMode) -> None:
        if mode is RestartMode.SOFT:
            await super().restart(mode)
            return
        # Without its game type the map would start with another one.
        status = await self._status()
        if status.map is None:
            raise ProtocolError(M("The server did not report which map is running."))
        known = any(kind.name == status.game_type for kind in self.game_types)
        await self.change_map(MapRef(status.map.key, game_type=status.game_type if known else None))

    # --- limits ---------------------------------------------------------------------------

    async def _game_type(self) -> str:
        return (await self._status()).game_type or ""

    def _fields(self, game_type: str) -> tuple[LimitField, ...]:
        kind = next((item for item in self.game_types if item.name == game_type), None)
        # When the people play together, other variables decide about winning.
        if kind is not None and kind.coop:
            return (TIME_LIMIT, ROUND_LIMIT)
        return (TIME_LIMIT, ROUND_LIMIT, WIN_LIMIT)

    # --- the order of the maps ------------------------------------------------------------

    async def read_rotation(self) -> Rotation:
        value = variable_value(await self._execute(NEXT_LEVEL), NEXT_LEVEL) or ""
        named = NEXT_MAP.fullmatch(value.strip())
        if named is None:
            return Rotation("", ())
        kind = self.by_key(named[2] or "")
        return Rotation("", (), MapRef(named[1], game_type=kind.name if kind else None))

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        lines = self._lines(maps)
        if not lines:
            await self._execute(f'{NEXT_LEVEL} ""')
            return
        await self._leave_playlist()
        await self._execute(f'{NEXT_LEVEL} "{lines[first]}"')

    def _lines(self, maps: Sequence[MapRef]) -> list[str]:
        kinds = [self.chosen(item) for item in maps]
        return [
            f"{item.key} {kind.key}" if kind else item.key
            for item, kind in zip(maps, kinds, strict=True)
        ]

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        return RotationFile(
            "mapcycle.txt",
            "\n".join(self._lines(maps)) + "\n",
            M(
                "Put this file into the game's folder on the server (insurgency or doi) and leave "
                "sv_playlist empty in server.cfg: a playlist lets only its own maps through."
            ),
        )


# Every map there is a day version of.
_INS_MAPS = (
    "buhriz contact district drycanal embassy heights kandagal market ministry panj peak revolt "
    "siege sinjar station tell uprising verticality"
)


class InsurgencyAdapter(PlaylistGame):
    id = "insurgency"
    name = "Insurgency"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {
        "gametracker": "insurgency2014",
        "gamebanana": "5237",
    }
    unplayable_maps = re.compile(CAMPAIGN_MAPS, re.IGNORECASE)
    game_types = (
        game_type(
            "ambush",
            "Ambush",
            "contact district drycanal embassy heights kandagal market ministry revolt siege "
            "sinjar station tell uprising verticality",
        ),
        game_type(
            "checkpoint",
            "Checkpoint",
            "buhriz_coop contact_coop district_coop drycanal_coop embassy_coop heights_coop "
            "market_coop ministry_coop revolt_coop siege_coop sinjar_coop tell_coop "
            "verticality_coop",
            coop=True,
        ),
        game_type("conquer", "Conquer", _INS_MAPS, coop=True),
        game_type(
            "elimination",
            "Elimination",
            "buhriz contact district drycanal embassy heights market panj peak revolt siege "
            "sinjar station tell verticality",
        ),
        game_type(
            "firefight",
            "Firefight",
            "contact district drycanal embassy heights kandagal market ministry panj peak revolt "
            "siege sinjar station uprising verticality",
        ),
        game_type("flashpoint", "Flashpoint", "heights peak revolt"),
        game_type("hunt", "Hunt", _INS_MAPS, coop=True),
        game_type(
            "infiltrate",
            "Infiltrate",
            "district market ministry revolt uprising verticality",
        ),
        game_type(
            "occupy",
            "Occupy",
            "buhriz contact district drycanal embassy heights kandagal market ministry panj peak "
            "revolt siege station tell uprising verticality",
        ),
        game_type("outpost", "Outpost", _INS_MAPS, coop=True),
        game_type(
            "push",
            "Push",
            "buhriz contact district drycanal embassy heights kandagal market panj peak revolt "
            "siege sinjar station tell verticality",
        ),
        game_type(
            "skirmish",
            "Skirmish",
            "contact district drycanal embassy heights kandagal market ministry panj peak revolt "
            "siege verticality",
        ),
        game_type(
            "strike",
            "Strike",
            "buhriz contact district drycanal embassy heights market panj revolt verticality",
        ),
        game_type(
            "survival",
            "Survival",
            "contact district drycanal embassy heights kandagal market ministry panj revolt siege "
            "sinjar station tell uprising verticality",
            coop=True,
        ),
    )
    common_game_types = tuple(item.name for item in game_types)


_DOI_MAPS = (
    "bastogne breville brittany comacchio crete dog_red dunkirk flakturm foy ortona reichswald "
    "rhineland saint_lo salerno sicily"
)


class DayOfInfamyAdapter(PlaylistGame):
    id = "doi"
    name = "Day of Infamy"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gamebanana": "5531"}
    unplayable_maps = re.compile(rf"{CAMPAIGN_MAPS}|shooting_range", re.IGNORECASE)
    game_types = (
        game_type("assassination", "Assassination", "ortona salerno"),
        game_type("entrenchment", "Entrenchment", _DOI_MAPS, coop=True),
        game_type(
            "firefight",
            "Firefight",
            "bastogne breville brittany comacchio crete foy ortona reichswald rhineland saint_lo "
            "salerno sicily",
        ),
        game_type(
            "frontline",
            "Frontline",
            "bastogne breville comacchio crete flakturm foy ortona reichswald rhineland saint_lo "
            "salerno sicily",
        ),
        game_type(
            "intel",
            "Intel",
            "bastogne breville brittany ortona reichswald rhineland saint_lo salerno",
        ),
        game_type(
            "invasion",
            "Invasion",
            "bastogne breville brittany crete dog_red dunkirk flakturm foy ortona sicily",
        ),
        game_type(
            "liberation",
            "Liberation",
            "bastogne breville brittany comacchio crete dunkirk foy ortona reichswald rhineland "
            "saint_lo salerno sicily",
        ),
        game_type("offensive", "Offensive", _DOI_MAPS),
        game_type("patrol", "Patrol", "bastogne sicily", coop=True),
        game_type(
            "raid",
            "Raid",
            "bastogne comacchio crete dog_red foy ortona reichswald rhineland saint_lo salerno "
            "sicily",
            coop=True,
        ),
        game_type(
            "sabotage",
            "Sabotage",
            "breville comacchio foy ortona reichswald rhineland saint_lo salerno sicily",
        ),
        game_type("stronghold", "Stronghold", _DOI_MAPS, coop=True),
    )
    common_game_types = tuple(item.name for item in game_types)
