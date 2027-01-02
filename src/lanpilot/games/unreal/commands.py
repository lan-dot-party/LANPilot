"""Console commands of the Unreal Engine games.

These engines have no command that lists the others, so the lists come with LANPilot and are
not complete. What was tried on a server and what was taken from the games' files:
docs/games/unreal-tournament.md, unreal-tournament-4.md and toxikk.md, "Command list".
"""

from __future__ import annotations

from lanpilot.core.adapters import CommandList, ConsoleCommand
from lanpilot.i18n import M

SAY = ConsoleCommand("say", M("<text>"), M("Write a message into the chat"))
GET = ConsoleCommand("get", M("<class> <variable>"), M("Show the default of a variable of a class"))
GETALL = ConsoleCommand(
    "getall", M("<class> <variable>"), M("Show a variable of all objects of a class")
)
SET = ConsoleCommand(
    "set", M("<class> <variable> <value>"), M("Change a variable of a class and its objects")
)
MAX_TICK_RATE = ConsoleCommand(
    "getmaxtickrate", "", M("Show how often the server computes per second at most")
)
TICK_RATE = ConsoleCommand(
    "getcurrenttickrate", "", M("Show how often the server computes per second now")
)
SOCKETS = ConsoleCommand("sockets", "", M("List the network connections"))
OBJ = ConsoleCommand("obj", "<list|classes|linkers|hash>", M("Show what is loaded in memory"))
OBJ_UE3 = ConsoleCommand("obj", "<list|linkers|hash>", M("Show what is loaded in memory"))
SERVER_TRAVEL = ConsoleCommand(
    "servertravel",
    M("<map>?game=<class>"),
    M("Load another map. Better on the server page: a wrong name can end the server"),
)
EXEC = ConsoleCommand("exec", M("<file>"), M("Run the commands in a file"))
EXIT = ConsoleCommand("exit", "", M("End the server"))
QUIT = ConsoleCommand("quit", "", M("End the server"))
CONFIG_HASH = ConsoleCommand("confighash", "", M("List the loaded configuration files"))
ADD_BOTS = ConsoleCommand("AddBots", M("<number>"), M("Add bots"))
KILL_BOTS = ConsoleCommand("KillBots", "", M("Remove all bots"))

ENGINE = (GET, SET, OBJ, SOCKETS, TICK_RATE, MAX_TICK_RATE, SERVER_TRAVEL, EXEC, EXIT, QUIT)

UT99_COMMANDS = CommandList(
    (
        SAY,
        *ENGINE,
        CONFIG_HASH,
        ConsoleCommand("demorec", M("<file>"), M("Start recording the match")),
        ConsoleCommand("stopdemo", "", M("Stop recording the match")),
    ),
    complete=False,
)

UT2004_COMMANDS = CommandList(
    (
        SAY,
        *ENGINE,
        GETALL,
        ADD_BOTS,
        KILL_BOTS,
        ConsoleCommand("AddNamedBot", M("<name>"), M("Add a certain bot")),
        ConsoleCommand("AdminSay", M("<text>"), M("Show a message in the middle of the screen")),
        ConsoleCommand("pause", "", M("Pause the match, or go on")),
        ConsoleCommand("dumpcache", "", M("Show what the engine's cache holds")),
    ),
    complete=False,
)

UT3_COMMANDS = CommandList(
    (
        SAY,
        GET,
        GETALL,
        SET,
        ADD_BOTS,
        KILL_BOTS,
        ConsoleCommand("getallstate", M("<class>"), M("Show the state of all objects of a class")),
        OBJ_UE3,
        SOCKETS,
        MAX_TICK_RATE,
        ConsoleCommand("mem", "", M("Show how much memory is in use")),
        ConsoleCommand("configmem", "", M("Show how much memory the configuration takes")),
        EXIT,
        QUIT,
    ),
    complete=False,
)

# "say" and "set" are left out: the game's own configuration forbids them (denyConsoleCommands).
KF2_COMMANDS = CommandList(
    (
        GET,
        GETALL,
        ConsoleCommand("getallstate", M("<class>"), M("Show the state of all objects of a class")),
        ConsoleCommand("RestartMap", "", M("Load the running map again")),
        ConsoleCommand("Kick", M("<name>"), M("Remove a player")),
        ConsoleCommand("KickBan", M("<name>"), M("Remove a player and ban them")),
        ConsoleCommand("SessionBan", M("<name>"), M("Ban a player until the server is restarted")),
        SOCKETS,
        MAX_TICK_RATE,
        ConsoleCommand("configmem", "", M("Show how much memory the configuration takes")),
        EXIT,
        QUIT,
    ),
    complete=False,
)

# Only what LANPilot's console sends; the answers end up in the server's log.
TOXIKK_COMMANDS = CommandList((SAY, ADD_BOTS, KILL_BOTS, GETALL, GET, SET), complete=False)

# Only what LANPilot's console sends; the server keeps the answers to itself.
UT4_COMMANDS = CommandList(
    (
        ConsoleCommand(
            "SetBotCount", M("<number>"), M("Fill up to the players who are there and this many")
        ),
        ADD_BOTS,
        ConsoleCommand("AddNamedBot", M("<name>"), M("Add a certain bot")),
        KILL_BOTS,
    ),
    complete=False,
)
