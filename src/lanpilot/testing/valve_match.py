"""Limits, game modes and chat of the simulated GoldSrc and Source servers, as the real ones
were measured (docs/games/counter-strike.md and docs/games/valve.md).

* ``mp_timelimit`` and its relatives count at once and stay for the next map, except on CS:GO
  and CS2: there every map loads them from the configuration of the game mode;
* ``game_type`` and ``game_mode`` count for the next map that is loaded;
* ``say`` shows the rest of the line in the chat, quotation marks included.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

OWN_CYCLE = "mapcycle.txt"
LIMITS = ("mp_timelimit", "mp_fraglimit", "mp_maxrounds", "mp_winlimit")
# (game_type, game_mode) -> time limit and rounds of gamemode_*.cfg on CS:GO.
MODE_LIMITS = {
    ("0", "0"): ("0", "15"),
    ("0", "1"): ("0", "30"),
    ("0", "2"): ("0", "16"),
    ("1", "0"): ("30", "1"),
    ("1", "1"): ("0", "20"),
    ("1", "2"): ("10", "1"),
}


@dataclass
class MatchCommands:
    #: How the console prints a variable.
    variable: str = '"{name}" = "{value}" ( def. "0" )\n game notify replicated\n - What it does.\n'
    #: How the console answers ``say``.
    chat: str = "Console: {text}\n"
    #: Whether the game has game modes (CS:GO, CS2).
    modes: bool = False
    #: Whether ``nextlevel`` names the next map (the Source games).
    steered: bool = False
    #: Whether ``mapcyclefile`` is a variable whose file the server's scripts can write.
    scripted: bool = False
    values: dict[str, str] = field(default_factory=lambda: dict.fromkeys(LIMITS, "0"))
    #: Variables that take no number below this one.
    least: dict[str, int] = field(default_factory=dict)
    #: What the players have read.
    messages: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.steered:
            self.values["nextlevel"] = ""
        if self.scripted:
            self.values["mapcyclefile"] = OWN_CYCLE
        if self.modes:
            self.values.update(game_type="0", game_mode="0", mp_endmatch_votenextmap="1")
            self.map_loaded()

    def run(self, name: str, argument: str) -> str | None:
        """The answer to a command about the match; ``None`` if it is another command."""
        if name == "say":
            self.messages.append(argument)
            return self.chat.format(text=argument)
        if name not in self.values:
            return None
        if argument:
            value = argument.strip('"')
            if value.isdecimal():
                value = str(max(int(value), self.least.get(name, 0)))
            self.values[name] = value
            return ""
        return self.variable.format(name=name, value=self.values[name])

    def map_loaded(self) -> None:
        if self.modes:
            mode = (self.values["game_type"], self.values["game_mode"])
            time, rounds = MODE_LIMITS.get(mode, ("0", "15"))
            self.values.update(mp_timelimit=time, mp_maxrounds=rounds)
            self.values["mp_endmatch_votenextmap"] = "1"
        if "nextlevel" in self.values:
            self.values["nextlevel"] = ""
        if self.scripted:
            self.values["mapcyclefile"] = OWN_CYCLE  # server.cfg runs with every map


def console_commands(line: str) -> list[str]:
    """What the console of a Source game makes of a line: ``;`` starts another command and
    ``//`` a comment, both only outside quotation marks."""
    line = re.split(r'//(?=(?:[^"]*"[^"]*")*[^"]*$)', line, maxsplit=1)[0]
    parts = re.split(r';(?=(?:[^"]*"[^"]*")*[^"]*$)', line)
    return [part.strip() for part in parts if part.strip()]
