"""Quake II (3.20, the last release of id Software).

What differs from Quake 3 (facts: docs/games/quake.md, "Quake II"):

* The server cannot list the maps in its archives. The list is the eight maps of the last release,
  what lies unpacked in ``maps`` and what the rotation names.
* A command arrives in words, without its quotation marks, so a value cannot contain spaces. The
  game takes commas between the maps of ``sv_maplist`` as well.
* ``map`` checks that the map exists. ``gamemap``, with which the game itself goes on, does not: for
  a map that is missing the server hangs until somebody restarts it. LANPilot only puts maps
  from its list into the rotation.
* There are no game types: Capture the Flag is a game of its own that the server is started with.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import ClassVar

from pydantic import Field

from lanpilot.core import catalog
from lanpilot.core.adapters import (
    Capability,
    ConnectionSettings,
    LimitField,
    MapRef,
    ProtocolError,
    Rotation,
    RotationFile,
    RotationStorage,
)
from lanpilot.core.transports.quake import ask_status, parse_quake2_status
from lanpilot.core.transports.quake3 import StatusResponse
from lanpilot.games.quake.common import QuakeAdapter, renamed
from lanpilot.games.quake3.common import (
    MAP_NAME,
    IpBanAdapter,
    Quake3Connection,
    cvar_value,
    directory_maps,
)
from lanpilot.i18n import M

KEYS = {"hostname": "sv_hostname", "maxclients": "sv_maxclients", "needpass": "g_needpass"}
MAP_LIST = "sv_maplist"
SEPARATORS = re.compile(r"[ ,\r\n]+")
NO_MAPS = ","  # an empty value cannot be sent; the game finds no map in this one either


class Quake2Connection(Quake3Connection):
    port: int = Field(
        default=27910,
        title=M("Port"),
        description=M("The game port; status and RCON use it too."),
        ge=1,
        le=65535,
    )


class Quake2Adapter(QuakeAdapter, IpBanAdapter):
    id = "quake2"
    name = "Quake II"
    connection_schema: ClassVar[type[ConnectionSettings]] = Quake2Connection
    capabilities = (IpBanAdapter.capabilities | {Capability.ROTATION}) - {Capability.RESTART_SOFT}
    game_types: ClassVar[Mapping[str, str]] = {}
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "q2"}
    ban_command = "sv addip"  # until the server is restarted
    rcon_interval_seconds = 0.0  # it answers every command, however close
    # Five columns with flags, none of them for cheats: "* S  hostname "noname""
    variable_line = re.compile(r'^[ *USL-]{5}(?P<name>[A-Za-z_]\w*) "')
    scan_ports = tuple(range(27910, 27914))
    scan_query = b"status\n"
    rotation_storage = RotationStorage.MEMORY
    rotation_takes_next = False
    rotation_hint = M(
        "After a match the game waits on the scoreboard until a player presses a button."
    )

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        self._rotation_maps: tuple[str, ...] = ()

    def remember_maps(self, maps: Sequence[MapRef]) -> None:
        self._rotation_maps = tuple(item.key for item in maps)

    async def _ask_status(self, seconds: float) -> StatusResponse:
        return self._parse_scan(await ask_status(self._host, self._port, seconds))

    @classmethod
    def _parse_scan(cls, data: bytes) -> StatusResponse:
        return renamed(parse_quake2_status(data), KEYS)

    async def _reported_maps(self) -> list[str]:
        names = dict.fromkeys(catalog.load().keys(self.id))
        names.update(dict.fromkeys(directory_maps(await self._execute("dir maps/*.bsp"))))
        names.update(dict.fromkeys(await self._listed()))
        names.update(dict.fromkeys(self._rotation_maps))
        return [name for name in names if MAP_NAME.fullmatch(name)]

    def _kick_command(self, slot: str, reason: str) -> str:
        return f"kick {slot}"  # with a reason it prints its usage and removes nobody

    # --- limits ------------------------------------------------------------------------

    def _limit_fields(self, code: str) -> dict[str, LimitField]:
        return {
            "timelimit": LimitField("timelimit", M("Time limit"), M("minutes")),
            "fraglimit": LimitField("fraglimit", M("Frag limit")),
        }

    async def _limit_values(
        self, cvars: Iterable[str], info: Mapping[str, str]
    ) -> dict[str, str | None]:
        return {cvar: info.get(cvar) for cvar in cvars}  # the status has them, without RCON

    # --- the order of the maps ---------------------------------------------------------

    async def _listed(self) -> list[str]:
        value = cvar_value(await self._execute(MAP_LIST), MAP_LIST)
        if value is None:
            raise ProtocolError(M("The server did not tell the value of {name}.", name=MAP_LIST))
        return [name for name in SEPARATORS.split(value) if MAP_NAME.fullmatch(name)]

    async def read_rotation(self) -> Rotation:
        return await self._order(await self._listed(), "")

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        # In front: the maps that come first when the one that runs is not in the list.
        ordered = [*maps[first:], *maps[:first]]
        await self._execute(f"{MAP_LIST} {self._map_list(ordered, ',') or NO_MAPS}")

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        return RotationFile(
            "maplist.cfg",
            f'set {MAP_LIST} "{self._map_list(maps, " ")}"\n',
            M(
                "Put this line into the server's configuration (e.g. server.cfg in baseq2), above "
                "the command that loads the first map."
            ),
        )

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        return "gamedate" in info and info.get("protocol", "") in ("34", "35", "36")
