"""The commands both servers take over the remote console.

The server cannot list them. They were read from the tables of the two programs, where every
command says whether the remote console may use it; those meant for a player's own console (votes,
the display, a profiler) are left out. Settings show their value when they are typed alone.
"""

from __future__ import annotations

import re

from lanpilot.core.adapters import ConsoleCommand
from lanpilot.i18n import M

# They would close the remote console or give it another password.
LOCKS_OUT = re.compile(r"admin\.(?:en|dis)ableRemoteConsole(?![A-Za-z0-9_])", re.IGNORECASE)

_PLAYER = M("<player number> [seconds, round or perm]")
_LEVEL = M("<map> <game type> <mod>")

_ACTIONS = (
    ConsoleCommand("game.listPlayers", "", M("Players on the server with their numbers")),
    ConsoleCommand("game.listMaps", "", M("Maps of maplist.con")),
    ConsoleCommand("game.sayAll", M('"<text>"'), M("Write a message to everybody")),
    ConsoleCommand("admin.serverMessage", M('"<text>"'), M("Write a message of the server")),
    ConsoleCommand("admin.changeMap", _LEVEL, M("Load a map")),
    ConsoleCommand("admin.setNextLevel", _LEVEL, M("Name the map that comes next")),
    ConsoleCommand("admin.runNextLevel", "", M("End the map and load the next one")),
    ConsoleCommand("admin.restartMap", "", M("Start the round again")),
    ConsoleCommand("admin.toggleGamePause", "", M("Pause the game or go on")),
    ConsoleCommand("admin.setNrOfRounds", M("<number>"), M("Rounds on each map")),
    ConsoleCommand("admin.setTicketRatio", M("<percent>"), M("Tickets each team starts with")),
    ConsoleCommand("admin.kickPlayer", M("<player number>"), M("Remove a player")),
    ConsoleCommand("admin.kickPlayerByName", M('"<name>"'), M("Remove a player")),
    ConsoleCommand("admin.banPlayer", _PLAYER, M("Ban a player's address")),
    ConsoleCommand("admin.banPlayerKey", _PLAYER, M("Ban a player's CD key")),
    ConsoleCommand("admin.addAddressToBanList", M("<IP address> [seconds, round or perm]")),
    ConsoleCommand("admin.removeAddressFromBanList", M("<IP address>")),
    ConsoleCommand("admin.addKeyToBanList", M("<key> [seconds, round or perm]")),
    ConsoleCommand("admin.removeKeyFromBanList", M("<key>")),
    ConsoleCommand("admin.listBannedAddresses"),
    ConsoleCommand("admin.listBannedKeys"),
    ConsoleCommand("admin.clearBanList", "", M("Lift all bans")),
    ConsoleCommand("admin.enableRemoteAdmin", M("<password>"), M("Let players use admin commands")),
    ConsoleCommand("admin.disableRemoteAdmin"),
    ConsoleCommand("admin.enableConsoleInfoServer"),
    ConsoleCommand("admin.disableConsoleInfoServer"),
)
_DESCRIBED = {
    "admin.timeLimit": M("Seconds a round lasts"),
    "admin.scoreLimit": "",
    "admin.soldierFFRatio": M("Damage to soldiers of the own team, 1 is all of it"),
    "admin.vehicleFFRatio": M("Damage to vehicles of the own team, 1 is all of it"),
    "admin.autoBalanceTeam": M("Keep the teams at the same size"),
    "admin.spawnWaveTime": "",
    "admin.enableMapVote": M("Players may vote for a map"),
    "admin.enableKickPlayerVote": M("Players may vote to remove somebody"),
}
_SETTINGS = (
    "admin.allowNoseCam",
    "admin.banPlayerOnTKKick",
    "admin.bandwidthChokeLimit",
    "admin.crossHairCenterPoint",
    "admin.delayBeforeStartingGame",
    "admin.enableKickTeamPlayerVote",
    "admin.externalViews",
    "admin.kickBack",
    "admin.kickBackOnSplash",
    "admin.maxAllowedConnectionType",
    "admin.nrOfTKToKick",
    "admin.roundDelayBeforeStartingGame",
    "admin.soldierFFRatioOnSplash",
    "admin.spawnDelayPenaltyForTK",
    "admin.timeBeforeRestartMap",
    "admin.timeToNextWave",
    "admin.TKPunishMode",
    "admin.vehicleFFRatioOnSplash",
    "admin.voteKickPlayerMajority",
    "admin.voteKickTeamPlayerMajority",
    "admin.voteMapMajority",
    "admin.votingTime",
    "game.enableFreeCamera",
)

COMMANDS = (
    *_ACTIONS,
    *(ConsoleCommand(name, "", text, variable=True) for name, text in _DESCRIBED.items()),
    *(ConsoleCommand(name, variable=True) for name in _SETTINGS),
)
