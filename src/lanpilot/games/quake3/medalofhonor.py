"""Medal of Honor: Allied Assault (1.11).

Quake 3's protocol with one more byte behind the header of every packet. ``dir`` does not exist
and ``fdir`` does not look into the folders of the multiplayer maps, so the list is the stock maps
from the catalogue plus the maps of ``sv_maplist``. Maps in the folder ``obj`` are played as
Objective-Match, all others in the three other game types; the server refuses anything else.

``sv_maplist`` is the order of the maps, ``nextmap`` a map to play before it goes on.
**The server stops for good when one of them names a map it does not have** (measured): it answers
nothing until it is started again. Facts: docs/games/quake3.md, "Medal of Honor".
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import ClassVar

from pydantic import Field

from lanpilot.core import catalog
from lanpilot.core.adapters import (
    Capability,
    CommandRejectedError,
    ConnectionSettings,
    LimitField,
    MapRef,
    ProtocolError,
    Rotation,
    RotationFile,
    RotationScope,
    RotationStorage,
)
from lanpilot.games.quake3.common import (
    MAP_NAME,
    Quake3Connection,
    Quake3FamilyAdapter,
    bounded_rotation,
    cvar_value,
)
from lanpilot.i18n import M

TIME_LIMIT = LimitField("timelimit", M("Time limit"), M("minutes"))
FRAG_LIMIT = LimitField("fraglimit", M("Frag limit"))
ROUND_LIMIT = LimitField("roundlimit", M("Round limit"))
OBJECTIVE, OBJECTIVE_FOLDER = "4", "obj/"
ROUND_GAME_TYPES = frozenset({"3", OBJECTIVE})
ROTATION, COMING = "sv_maplist", "nextmap"
MAX_ROTATION_LENGTH = 255  # the server empties the list if it is longer
WRONG_FOLDER = "Can't load "


class MedalOfHonorConnection(Quake3Connection):
    port: int = Field(
        default=12203,
        title=M("Port"),
        description=M("The game port; status and RCON use it too."),
        ge=1,
        le=65535,
    )


class MedalOfHonorAdapter(Quake3FamilyAdapter):
    id = "mohaa"
    name = "Medal of Honor: Allied Assault"
    connection_schema: ClassVar[type[ConnectionSettings]] = MedalOfHonorConnection
    # Under the names of the game's own menu.
    game_types: ClassVar[Mapping[str, str]] = {
        "1": "Free-For-All",
        "2": "Team-Match",
        "3": "Round-Based-Match",
        "4": "Objective-Match",
    }
    capabilities = Quake3FamilyAdapter.capabilities | {Capability.ROTATION}
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "mohaa"}
    direction_byte = True
    rcon_interval_seconds = 0.2
    soft_restart = "restart"
    limits_shared = True
    rotation_storage = RotationStorage.MEMORY
    rotation_scope = RotationScope.PLAIN
    rotation_hint = M(
        "The game type stays the same over the whole list. A map the server does not have stops "
        "this game's server until somebody restarts it."
    )

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        self._rotation_maps: tuple[str, ...] = ()

    # --- maps --------------------------------------------------------------------------

    def remember_maps(self, maps: Sequence[MapRef]) -> None:
        self._rotation_maps = tuple(item.key for item in maps)

    async def _rotation(self) -> list[str]:
        value = cvar_value(await self._execute(ROTATION), ROTATION)
        if value is None:
            raise ProtocolError(M("The server did not tell the value of {name}.", name=ROTATION))
        return [name for name in value.split() if MAP_NAME.fullmatch(name)]

    async def _reported_maps(self) -> list[str]:
        names = dict.fromkeys(catalog.load().keys(self.id))
        names.update(dict.fromkeys(await self._rotation()))
        names.update(dict.fromkeys(self._rotation_maps))
        return [name for name in names if MAP_NAME.fullmatch(name)]

    def _fits(self, name: str, code: str) -> bool:
        return name.lower().startswith(OBJECTIVE_FOLDER) == (code == OBJECTIVE)

    def _check_loaded(self, answer: str, name: str) -> None:
        super()._check_loaded(answer, name)
        if answer.lstrip().startswith(WRONG_FOLDER):
            raise CommandRejectedError(
                M(
                    "The server does not load {key} in this game type: maps in the folder obj are "
                    "played as Objective-Match, all others are not.",
                    key=name,
                )
            )

    # --- the order of the maps ----------------------------------------------------------

    async def read_rotation(self) -> Rotation:
        """The server looks for the running map in the list and takes the one behind it, or the
        first one."""
        names = await self._rotation()
        coming = cvar_value(await self._execute(COMING), COMING) or ""
        if not MAP_NAME.fullmatch(coming):
            running = (await self._running()).get("mapname", "").lower()
            places = [index for index, name in enumerate(names) if name.lower() == running]
            following = (places[0] + 1) % len(names) if places else 0
            coming = names[following] if names else ""
        return Rotation(
            "", tuple(MapRef(name) for name in names), MapRef(coming) if coming else None
        )

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        names = [name for _, name in self._checked_entries(maps)]
        value = bounded_rotation(" ".join(names), MAX_ROTATION_LENGTH)
        await self._execute(f'set {ROTATION} "{value}"')
        await self._execute(f'set {COMING} "{names[first] if names else ""}"')

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        names = [name for _, name in self._checked_entries(maps)]
        return RotationFile(
            "maplist.cfg",
            f'set {ROTATION} "{" ".join(names)}"\n',
            M(
                "Put this line into the server's configuration (e.g. server.cfg) in place of its "
                "own sv_maplist line."
            ),
        )

    # --- limits ------------------------------------------------------------------------

    def _limit_fields(self, code: str) -> dict[str, LimitField]:
        score = ROUND_LIMIT if code in ROUND_GAME_TYPES else FRAG_LIMIT
        return {field.key: field for field in (TIME_LIMIT, score)}

    async def _limit_values(
        self, cvars: Iterable[str], info: Mapping[str, str]
    ) -> dict[str, str | None]:
        return {cvar: info.get(cvar) for cvar in cvars}  # the status has them, without RCON

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        return info.get("version", "").lower().startswith("medal of honor allied assault")
