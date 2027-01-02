"""Reading ``cmdlist`` and ``cvarlist`` (``dvarlist``) of the Quake 3 engine family.

Both print bare names, except ET: Legacy, whose commands come with a description. Call of Duty 2
and World at War lose the letter at every border between two packets of a long answer, so a name
that touches one is not used. The values are never kept: passwords are among them. Facts and how
they were measured: docs/games/quake3.md, "Command lists".
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace

from lanpilot.core.adapters import ConsoleCommand
from lanpilot.core.commands import Descriptions, described
from lanpilot.i18n import M

# ET: Legacy: "map_restart        : Restarts given map."
COMMAND = re.compile(r"^(?P<name>[A-Za-z_]\w*)(?:\s*: (?P<text>.*))?$")
# "S    A L sv_hostname "noname"": eight columns with flags, C for cheats. Engines that descend from
# ioquake3 have up to 13, and ET: Legacy fills the names up with spaces.
VARIABLE = re.compile(r'^(?P<flags>[ A-Z?]{8,13}?)(?P<name>[A-Za-z_]\w*) +"')
TOTAL = re.compile(r"^(\d{1,6}) total [cd]vars", re.MULTILINE)

ON_OFF = "<0|1>"

TEXTS: Descriptions = {
    "addcommand": (M("<name> <commands>"), M("Make a new command out of others")),
    "banclient": (M("<number>"), M("Ban a player for good, by the number in status")),
    "banuser": (M("<name>"), M("Ban a player for good, by name")),
    "bot_enable": (ON_OFF, M("Whether bots can play")),
    "bot_minplayers": (M("<number>"), M("Fill the server up to this many players with bots")),
    "capturelimit": (M("<number>"), M("Captures that end the match; 0: no limit")),
    "clientkick": (M("<number>"), M("Remove a player, by the number in status")),
    "cmdlist": (M("[beginning]"), M("List the commands")),
    "cvarlist": (M("[beginning]"), M("List the settings with their values")),
    "devmap": (M("<map>"), M("Load a map with cheats allowed")),
    "dir": (M("<folder> [extension]"), M("List the files in a folder of the game")),
    "dumpuser": (M("<name>"), M("Show what a player's game tells about itself")),
    "dvarlist": (M("[beginning]"), M("List the settings with their values")),
    "echo": (M("<text>"), M("Print a text")),
    "exec": (M("<file.cfg>"), M("Run the commands in a configuration file")),
    "fast_restart": ("", M("Restart the match without loading the map again")),
    "fdir": (M("<pattern>"), M("Search the files of the game")),
    "fraglimit": (M("<number>"), M("Frags that end the match; 0: no limit")),
    "g_allowvote": (ON_OFF, M("Whether players may start votes")),
    "g_friendlyfire": (ON_OFF, M("Whether players can hurt their team")),
    "g_gametype": (M("<game type>"), M("Game type; counts from the next map")),
    "g_gravity": (M("<number>"), M("Gravity; 800 is normal")),
    "g_inactivity": (M("<seconds>"), M("Remove players who do nothing for so long; 0: never")),
    "g_password": (M("<password>"), M("Password for joining; empty: none")),
    "g_speed": (M("<number>"), M("Speed of the players")),
    "heartbeat": ("", M("Report to the master server at once")),
    "kick": (M("<name>"), M("Remove a player from the server")),
    "killserver": ("", M("End the running game")),
    "map": (M("<map>"), M("Load a map")),
    "map_restart": ("", M("Restart the running map")),
    "map_rotate": ("", M("Go on to the next map of the rotation")),
    "onlykick": (M("<name>"), M("Remove a player from the server")),
    "path": ("", M("Show the folders and files the game reads")),
    "permban": (M("<number> <reason>"), M("Ban a player for good, by the number in status")),
    "plugins": ("", M("List the loaded plugins")),
    "quit": ("", M("End the server")),
    "rcon_password": (M("<password>"), M("Password for the remote console")),
    "rconpassword": (M("<password>"), M("Password for the remote console")),
    "reset": (M("<setting>"), M("Set a setting back to its default")),
    "say": (M("<text>"), M("Write a message into the chat")),
    "scr_drawfriend": (ON_OFF, M("Show an icon above the own team")),
    "scr_friendlyfire": ("<0-3>", M("Whether players can hurt their team")),
    "scr_hardcore": (ON_OFF, M("Hardcore mode")),
    "scr_killcam": (ON_OFF, M("Show players how they were killed")),
    "serverinfo": ("", M("Show what the server tells about itself")),
    "set": (M("<setting> <value>"), M("Change a setting")),
    "seta": (M("<setting> <value>"), M("Change a setting and save it in the configuration")),
    "sets": (M("<setting> <value>"), M("Change a setting and show it in the server info")),
    "status": ("", M("Show the map and the players with their numbers")),
    "sv_cheats": (ON_OFF, M("Allow cheats")),
    "sv_fps": (M("<number>"), M("Steps the server computes per second")),
    "sv_hostname": (M("<name>"), M("Name of the server")),
    "sv_maprotation": (
        "[gametype <game type>] map <map> …",
        M("Order of the maps"),
    ),
    "sv_maxclients": (M("<number>"), M("Places on the server; counts from the next start")),
    "sv_maxping": (M("<number>"), M("Highest ping for joining; 0: no limit")),
    "sv_maxrate": (M("<bytes per second>"), M("Most data a player may receive; 0: no limit")),
    "sv_minping": (M("<number>"), M("Lowest ping for joining; 0: no limit")),
    "sv_privateclients": (M("<number>"), M("Places kept for players with the private password")),
    "sv_privatepassword": (M("<password>"), M("Password for the places that are kept free")),
    "sv_pure": (ON_OFF, M("Players need the same game files as the server")),
    "systeminfo": ("", M("Show the settings the server passes on to players")),
    "tell": (M("<number> <text>"), M("Write a message to one player")),
    "tempban": (M("<number> <duration> <reason>"), M("Ban a player for some time")),
    "tempbanclient": (M("<number>"), M("Ban a player for some time, by the number in status")),
    "tempbanuser": (M("<name>"), M("Ban a player for some time, by name")),
    "timelimit": (M("<minutes>"), M("Time that ends the match; 0: no limit")),
    "toggle": (M("<setting>"), M("Switch a setting between 0 and 1")),
    "unbanuser": (M("<name>"), M("Lift the ban of a player")),
    "vstr": (M("<setting>"), M("Run the commands stored in a setting")),
    "writeconfig": (M("<file.cfg>"), M("Save the settings to a file")),
}


def parse_commands(listing: str) -> list[ConsoleCommand]:
    """The answer to ``cmdlist``."""
    matches = (COMMAND.match(line.strip()) for line in listing.splitlines())
    found = ((described(match["name"], TEXTS), match["text"]) for match in matches if match)
    return [replace(item, description=item.description or text or "") for item, text in found]


def parse_variables(
    packets: Sequence[str], *, loses_letters: bool = False, line: re.Pattern[str] = VARIABLE
) -> list[ConsoleCommand]:
    """The answer to ``cvarlist``, packet by packet. ``line`` has the groups ``name`` and, where the
    engine marks cheats, ``flags``."""
    blocks = [packet.split("\n") for packet in packets]
    if loses_letters:
        # Leave out the line that is cut in two: the end of a packet and the start of the next.
        blocks = [
            block[index > 0 : len(block) - (index < len(blocks) - 1)]
            for index, block in enumerate(blocks)
        ]
        lines = [text for block in blocks for text in block]
    else:
        lines = "".join(packets).split("\n")
    matches = (line.match(text) for text in lines)
    flagged = "flags" in line.groupindex
    return [
        described(match["name"], TEXTS, variable=True, cheat=flagged and "C" in match["flags"])
        for match in matches
        if match
    ]


def reported_total(packets: Sequence[str]) -> int:
    """How many variables the server says it has listed."""
    match = TOTAL.search("".join(packets))
    return int(match[1]) if match else 0
