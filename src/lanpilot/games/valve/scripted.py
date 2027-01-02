"""The order of the maps on the Source games with a script engine: CS:Source, Team Fortress 2,
Day of Defeat: Source, Half-Life 2: Deathmatch and others.

On these games ``nextlevel`` does more than name the next map: "will trigger a changelevel to
the specified map at the end of the round". The first round that ends, also the one the game
ends when the first person joins, takes everybody to the next map, whatever the limits say.

LANPilot therefore leaves ``nextlevel`` alone and gives the server a map cycle of its own. The
console command ``script`` writes a file into the game's ``scriptdata`` folder (some games have
another one), and ``mapcyclefile`` names it. The match ends as the limits say, and the game then
takes the map that stands behind the running one. Most configurations set ``mapcyclefile`` back
with every map, so LANPilot names the file again after every map change.

How this was measured: docs/games/counter-strike.md, "Map rotation".
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import ClassVar

from lanpilot.core.adapters import CommandRejectedError, MapRef, Rotation
from lanpilot.games.valve.common import MAP_NAME, checked_names, query_status, variable_value
from lanpilot.games.valve.source import NEXT_LEVEL, Source1PlayerControl
from lanpilot.i18n import M

CYCLE_VARIABLE = "mapcyclefile"
DEFAULT_CYCLE = "mapcycle.txt"
SCRIPT_FILE = "lanpilot_mapcycle.txt"
# What LANPilot puts back into mapcyclefile. It came from the server.
CYCLE_FILE = re.compile(r"(?!.*\.\.)[A-Za-z0-9_][A-Za-z0-9_./-]{0,99}")
# The console cuts a command off after 511 characters.
CHUNK = 400


class ScriptedRotation(Source1PlayerControl):
    """Not registered itself."""

    #: Where the game puts the files of its scripts, inside its own folder.
    script_folder: ClassVar[str] = "scriptdata"

    @property
    def _own_cycle(self) -> str:
        return f"{self.script_folder}/{SCRIPT_FILE}"

    async def read_rotation(self) -> Rotation:
        value = variable_value(await self._execute(CYCLE_VARIABLE), CYCLE_VARIABLE) or ""
        if value != self._own_cycle:
            return Rotation("", (), None, value)
        if variable_value(await self._execute(NEXT_LEVEL), NEXT_LEVEL):
            return Rotation("", ())  # it would win, and end the match with the round
        answer = await self._execute(f'script printl(FileToString("{SCRIPT_FILE}"))')
        names = [line.strip() for line in answer.splitlines()]
        names = [name for name in names if MAP_NAME.fullmatch(name)]
        if not names:
            return Rotation("", ())
        current = (await query_status(self._host, self._port)).map
        running = current.key.lower() if current is not None else ""
        # A map that is not in the list is followed by the first one.
        at = next((i for i, name in enumerate(names) if name.lower() == running), -1)
        return Rotation("", (), MapRef(names[(at + 1) % len(names)]))

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        names = checked_names(maps)
        if not names:
            before = source if CYCLE_FILE.fullmatch(source) else DEFAULT_CYCLE
            await self._execute(f"{CYCLE_VARIABLE} {before}")
            return
        await self._write_cycle(await self._cycle(names[first:] + names[:first]))
        await self._execute(f"{CYCLE_VARIABLE} {self._own_cycle}")
        await self._execute(f'{NEXT_LEVEL} ""')

    async def _cycle(self, coming: Sequence[str]) -> list[str]:
        """The file: the running map, then the maps to come. So the server goes on in this order
        by itself as long as its configuration leaves ``mapcyclefile`` alone."""
        current = (await query_status(self._host, self._port)).map
        if current is None:
            return list(coming)
        later = [name for name in coming[1:] if name.lower() != current.key.lower()]
        return [current.key, coming[0], *later]

    async def _write_cycle(self, names: Sequence[str]) -> None:
        # In a script "\n" stands for the line break, which a command cannot contain.
        chunks = [""]
        for name in names:
            if len(chunks[-1]) + len(name) + 2 > CHUNK:
                chunks.append("")
            chunks[-1] += name + r"\n"
        operator = "<-"
        for chunk in chunks:
            answer = await self._execute(f'script ::lanpilot_maps{operator}"{chunk}"')
            if "Unknown command" in answer:
                raise CommandRejectedError(
                    M(
                        "This server is too old for a map order: it does not know the console "
                        "command script. Update the server."
                    )
                )
            operator = "+="
        await self._execute(f'script StringToFile("{SCRIPT_FILE}",::lanpilot_maps)')
