"""Source games whose maps are loaded with a game type, which the status query then tells.

A game has a table of its game types and of the stock maps made for each. ``maps *`` lists only the
maps, so the table decides what is offered; maps it does not know, such as ones people have
added, are offered with every game type. Measured facts: docs/games/valve.md.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import ClassVar

from lanpilot.core.adapters import CommandRejectedError, MapRef, ServerStatus
from lanpilot.core.transports.a2s import ServerInfo, query_info
from lanpilot.games.valve.common import MAP_NAME, QUERY_TIMEOUT_SECONDS, status_of
from lanpilot.games.valve.source import SourceBase
from lanpilot.i18n import M

# A game type LANPilot does not know, as the server names it.
FOREIGN_TYPE = re.compile(r"[A-Za-z0-9_-]{1,40}")


@dataclass(frozen=True)
class GameType:
    key: str  # what the server calls it
    name: str
    maps: frozenset[str]
    #: Whether the people play together against the game.
    coop: bool = False


def game_type(key: str, name: str, maps: str, *, coop: bool = False) -> GameType:
    return GameType(key, name, frozenset(maps.split()), coop)


class GameTypesInStatus(SourceBase):
    """Not registered itself."""

    game_types: ClassVar[tuple[GameType, ...]] = ()

    @classmethod
    def running_key(cls, info: ServerInfo) -> str:
        """What the server calls the game type that runs, from its status answer; "" if the
        answer does not say."""
        raise NotImplementedError

    @classmethod
    def table_name(cls, map_name: str) -> str:
        """The name under which the table has a map."""
        return map_name.lower()

    @classmethod
    def by_key(cls, key: str) -> GameType | None:
        return next((item for item in cls.game_types if item.key == key.lower()), None)

    def chosen(self, target: MapRef) -> GameType | None:
        """The game type to load ``target`` with; ``None`` for the one the server takes."""
        if not MAP_NAME.fullmatch(target.key):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        if not target.game_type:
            return None
        found = next((item for item in self.game_types if item.name == target.game_type), None)
        if found is None:
            raise CommandRejectedError(M("This map or game type cannot be sent to the server."))
        return found

    async def _status(self) -> ServerStatus:
        info = await query_info(self._host, self._port, QUERY_TIMEOUT_SECONDS)
        key = self.running_key(info)
        known = self.by_key(key)
        name = known.name if known else key if FOREIGN_TYPE.fullmatch(key) else None
        return dataclasses.replace(status_of(info), game_type=name)

    async def _listed_maps(self) -> Sequence[MapRef]:
        """What the server lists, without game types."""
        return await super().list_maps()

    async def list_maps(self) -> Sequence[MapRef]:
        listed = await self._listed_maps()
        found = [
            MapRef(item.key, game_type=kind.name)
            for kind in self.game_types
            for item in listed
            if self.table_name(item.key) in kind.maps
        ]
        sorted_in = {item.key for item in found}
        return [*found, *(item for item in listed if item.key not in sorted_in)]
