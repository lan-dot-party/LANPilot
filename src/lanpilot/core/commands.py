"""The commands of a server's console: cleaning what an adapter reports, and the bundled
descriptions of commands their games list without one."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import replace

from lanpilot.core.adapters.base import CommandList, ConsoleCommand
from lanpilot.i18n import Message

MAX_COMMANDS = 6000  # CS2, the longest list measured, has 1941
MAX_DESCRIPTION = 400
# What fits into one word of a console line. The names come from the server, end up in the
# command field and are sent from there when an administrator presses "Send".
COMMAND_NAME = re.compile(r"[A-Za-z0-9_+/-][A-Za-z0-9_.:+/@-]{0,99}")
# End the server's process, or leave it without a game until somebody restarts it by hand.
ENDS_SERVER = frozenset(
    {
        "_restart",
        "crash",
        "exit",
        "game.exit",
        "killserver",
        "quit",
        "relaunch",
        "shutdownserver",
    }
)

#: Lower-case name -> arguments and description.
Descriptions = Mapping[str, tuple[str, str]]


def ends_server(name: str) -> bool:
    return name.lower().removeprefix("/") in ENDS_SERVER


def _one_line(text: str, limit: int) -> str:
    if isinstance(text, Message):  # a text of LANPilot, to be translated later
        return text
    return " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())[:limit]


def clean_commands(found: CommandList) -> CommandList:
    """Bounded, printable, each name once whatever its case, in alphabetical order. A command
    wins over a setting of the same name."""
    kept: dict[str, ConsoleCommand] = {}
    for item in found.commands:
        key = item.name.lower()
        if not COMMAND_NAME.fullmatch(item.name) or (key in kept and not kept[key].variable):
            continue
        kept[key] = replace(
            item,
            arguments=_one_line(item.arguments, MAX_DESCRIPTION),
            description=_one_line(item.description, MAX_DESCRIPTION),
        )
        if len(kept) >= MAX_COMMANDS:
            break
    # "/kick" and "_restart" among the letters they are looked for under.
    ordered = sorted(kept.values(), key=lambda item: (item.name.lower().lstrip("/_+-"), item.name))
    return CommandList(ordered, found.complete)


def described(
    name: str, texts: Descriptions, *, variable: bool = False, cheat: bool = False
) -> ConsoleCommand:
    """A command the server listed by its name only, with the bundled text if there is one."""
    arguments, description = texts.get(name.lower(), ("", ""))
    return ConsoleCommand(name, arguments, description, variable, cheat)


def unique(commands: Iterable[ConsoleCommand]) -> list[ConsoleCommand]:
    """Each name once; the first one counts."""
    return list({item.name: item for item in reversed(list(commands))}.values())[::-1]
