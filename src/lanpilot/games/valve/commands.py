"""Reading ``cvarlist`` and ``cmdlist`` of the Valve games.

Source and Source 2 print commands and variables in one list with a help text. GoldSrc
prints two lists of bare names, and (except on Sven Co-op) cuts the names of commands off after
16 characters. The values in the lists are never kept: ``rcon_password`` is among them. Facts and
how they were measured: docs/games/valve.md, "Command lists".
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from lanpilot.core.adapters import ConsoleCommand
from lanpilot.core.commands import Descriptions, described, unique
from lanpilot.i18n import M

# "sv_gravity   : 800   : , "sv", "nf", "rep" : World gravity."; CS2 writes the flags plainly.
SOURCE_LINE = re.compile(
    r"^(?P<name>[^\s:]+)\s+: (?P<value>.*?)\s*:(?P<flags>[\w\", ]*): ?(?P<text>.*)$"
)
# "mp_timelimit    :       20, sv"
GOLDSRC_VARIABLE = re.compile(r"^(?P<name>[^\s:]+)\s*: ")
GOLDSRC_COMMAND = re.compile(r"^(?P<name>\S+)\s*$")
GOLDSRC_NAME_LENGTH = 16
CUT_OFF = M("The server shortens this name to 16 characters; the full name is not known.")

# The full names of what GoldSrc cuts off, from the games' libraries. A name with exactly 16
# characters stands for itself.
FULL_NAMES: Mapping[str, tuple[str, ...]] = {
    name[:GOLDSRC_NAME_LENGTH]: (name,)
    for name in (
        "bot_memory_usage",
        "bot_nav_begin_area",
        "bot_nav_check_consistency",
        "bot_nav_corner_lower",
        "bot_nav_corner_raise",
        "bot_nav_corner_select",
        "bot_nav_disconnect",
        "bot_nav_end_area",
        "bot_nav_mark_unnamed",
        "bot_nav_place_floodfill",
        "bot_nav_place_pick",
        "bot_nav_use_place",
        "bot_pistols_only",
        "bot_snipers_only",
        "career_endround",
        "career_matchlimit",
        "richpresence_gamemode",
        "richpresence_nicemap",
        "richpresence_override",
        "richpresence_update",
        "weaponrestriction",
    )
} | {"bot_nav_toggle_p": ("bot_nav_toggle_place_mode", "bot_nav_toggle_place_painting")}

ON_OFF = "<0|1>"

GOLDSRC_TEXTS: Descriptions = {
    "addip": (M("<minutes> <IP address>"), M("Ban an IP address; 0 minutes: for good")),
    "alias": (M("<name> <commands>"), M("Make a new command out of others")),
    "allow_spectators": (ON_OFF, M("Whether people may watch")),
    "banid": (M("<minutes> <player id> [kick]"), M("Ban a player; 0 minutes: for good")),
    "bot_add": ("", M("Add a bot")),
    "bot_add_ct": ("", M("Add a bot to the Counter-Terrorists")),
    "bot_add_t": ("", M("Add a bot to the Terrorists")),
    "bot_kick": (M("[name]"), M("Remove one bot, or all of them")),
    "bot_kill": (M("[name]"), M("Kill one bot, or all of them")),
    "bot_knives_only": ("", M("Bots use knives only")),
    "bot_pistols_only": ("", M("Bots use pistols only")),
    "bot_snipers_only": ("", M("Bots use sniper rifles only")),
    "bot_all_weapons": ("", M("Bots use all weapons")),
    "bot_quota": (M("<number>"), M("How many bots play")),
    "bot_difficulty": ("<0-3>", M("How strong the bots are")),
    "changelevel": (M("<map>"), M("Load another map; players stay connected")),
    "cmdlist": (M("[beginning]"), M("List the commands")),
    "cvarlist": (M("[beginning]"), M("List the settings with their values")),
    "echo": (M("<text>"), M("Print a text")),
    "exec": (M("<file.cfg>"), M("Run the commands in a configuration file")),
    "exit": ("", M("End the server")),
    "fps_max": (M("<number>"), M("Highest frame rate of the server")),
    "heartbeat": ("", M("Report to the master server at once")),
    "hostname": (M("<name>"), M("Name of the server")),
    "kick": (M("<name or #user id> [reason]"), M("Remove a player from the server")),
    "listid": ("", M("List the banned players")),
    "listip": ("", M("List the banned IP addresses")),
    "log": ("<on|off>", M("Switch the server's log file on or off")),
    "logaddress_add": (M("<IP address> <port>"), M("Send the log to another address as well")),
    "logaddress_del": (M("<IP address> <port>"), M("No longer send the log to this address")),
    "map": (M("<map>"), M("Start a map from scratch; players are disconnected")),
    "mapcyclefile": (M("<file>"), M("File with the order of the maps")),
    "maps": (M("<* or part of a name>"), M("List the maps on the server")),
    "motd": ("", M("Show the message of the day")),
    "mp_autoteambalance": (ON_OFF, M("Keep the teams at the same size")),
    "mp_buytime": (M("<minutes>"), M("How long players can buy at the start of a round")),
    "mp_c4timer": (M("<seconds>"), M("Time until the bomb goes off")),
    "mp_chattime": (M("<seconds>"), M("Pause for chatting before the next map")),
    "mp_falldamage": (ON_OFF, M("Whether falling hurts more from a greater height")),
    "mp_flashlight": (ON_OFF, M("Whether players may use the flashlight")),
    "mp_forcerespawn": (ON_OFF, M("Bring dead players back without a key press")),
    "mp_fraglimit": (M("<number>"), M("Frags that end the map; 0: no limit")),
    "mp_freezetime": (M("<seconds>"), M("Time players stand still at the start of a round")),
    "mp_friendlyfire": (ON_OFF, M("Whether players can hurt their team")),
    "mp_limitteams": (M("<number>"), M("By how many players the teams may differ")),
    "mp_maxrounds": (M("<number>"), M("Rounds until the map changes; 0: no limit")),
    "mp_roundtime": (M("<minutes>"), M("How long a round takes")),
    "mp_startmoney": (M("<amount>"), M("Money players start with")),
    "mp_teamplay": (M("<number>"), M("Team game; the number sets its rules")),
    "mp_timelimit": (M("<minutes>"), M("Time until the map changes; 0: no limit")),
    "mp_weaponstay": (ON_OFF, M("Weapons stay when somebody picks them up")),
    "mp_winlimit": (M("<number>"), M("Rounds a team has to win; 0: no limit")),
    "pausable": (ON_OFF, M("Whether players may pause the game")),
    "quit": ("", M("End the server")),
    "rcon_password": (M("<password>"), M("Password for the remote console")),
    "removeid": (M("<player id>"), M("Lift the ban of a player")),
    "removeip": (M("<IP address>"), M("Lift the ban of an IP address")),
    "restart": ("", M("Load the running map again")),
    "say": (M("<text>"), M("Write a message into the chat")),
    "serverinfo": ("", M("Show what the server tells about itself")),
    "shutdownserver": ("", M("End the running game")),
    "stats": ("", M("Show the load of the server")),
    "status": ("", M("Show the map and the players with their ids")),
    "sv_accelerate": (M("<number>"), M("How quickly players reach their speed")),
    "sv_airaccelerate": (M("<number>"), M("How well players can steer in the air")),
    "sv_allowdownload": (ON_OFF, M("Whether players may download files from the server")),
    "sv_allowupload": (ON_OFF, M("Whether players may upload their spray")),
    "sv_alltalk": (ON_OFF, M("Whether everybody hears both teams")),
    "sv_cheats": (ON_OFF, M("Allow cheats")),
    "sv_contact": (M("<e-mail address>"), M("How to reach the administrator")),
    "sv_downloadurl": (M("<address>"), M("Web server players download maps from")),
    "sv_gravity": (M("<number>"), M("Gravity; 800 is normal")),
    "sv_lan": (ON_OFF, M("LAN server: not listed on the internet")),
    "sv_maxrate": (M("<bytes per second>"), M("Most data a player may receive; 0: no limit")),
    "sv_maxspeed": (M("<number>"), M("Highest speed of the players")),
    "sv_maxupdaterate": (M("<number>"), M("Most updates a player gets per second")),
    "sv_minrate": (M("<bytes per second>"), M("Least data a player receives")),
    "sv_password": (M("<password>"), M("Password for joining; empty: none")),
    "sv_restart": (M("<seconds>"), M("Restart the match after this time")),
    "sv_restartround": (M("<seconds>"), M("Restart the match after this time")),
    "sv_voiceenable": (ON_OFF, M("Whether players can talk to each other")),
    "users": ("", M("List the players with their user ids")),
    "version": ("", M("Show the version of the server")),
    "writeid": ("", M("Save the banned players to a file")),
    "writeip": ("", M("Save the banned IP addresses to a file")),
}


def parse_source_list(listing: str) -> list[ConsoleCommand]:
    """The answer to ``cvarlist`` of a Source or Source 2 game."""
    found = []
    for line in listing.splitlines():
        match = SOURCE_LINE.match(line)
        # Black Mesa has variables with quotation marks in their names; nobody can type them.
        if match and '"' not in match["name"]:
            variable = match["value"].strip() != "cmd"
            cheat = "cheat" in re.findall(r"\w+", match["flags"])
            text = match["text"].strip()
            found.append(ConsoleCommand(match["name"], "", text, variable, cheat))
    return unique(found)


def parse_goldsrc_lists(commands: str, variables: str) -> list[ConsoleCommand]:
    """The answers to ``cmdlist`` and ``cvarlist`` of a GoldSrc game."""
    found = []
    names = [
        match["name"]
        for match in map(GOLDSRC_COMMAND.match, commands.splitlines())
        if match and not match["name"].startswith("---")
    ]
    cuts = all(len(name) <= GOLDSRC_NAME_LENGTH for name in names)  # Sven Co-op does not
    for name in names:
        if not cuts:
            found.append(described(name, GOLDSRC_TEXTS))
            continue
        if len(name) >= GOLDSRC_NAME_LENGTH and name not in FULL_NAMES:
            found.append(ConsoleCommand(name, "", CUT_OFF))
            continue
        found += [described(full, GOLDSRC_TEXTS) for full in FULL_NAMES.get(name, (name,))]
    for line in variables.splitlines():
        match = GOLDSRC_VARIABLE.match(line)
        if match:
            found.append(described(match["name"], GOLDSRC_TEXTS, variable=True))
    return unique(found)
