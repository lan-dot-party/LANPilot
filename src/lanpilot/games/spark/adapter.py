"""Natural Selection 2 and NS2: Combat. Protocol facts: docs/games/natural-selection-2.md.

Both have the same web interface (:mod:`lanpilot.games.spark.common`). Where they differ:

* After a round, Natural Selection 2 always loads the *first* map of its cycle, also when that map
  has just been played (measured on build 347; only the command ``cyclemap`` goes on behind the
  running map). LANPilot therefore turns the list after every map change, so that the next map
  stands in front. NS2: Combat goes on behind the running map.
* Natural Selection 2 keeps bots that were added by hand, also without people. NS2: Combat removes
  every bot as long as nobody plays, and tells nowhere up to how many players it fills.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any, ClassVar

from lanpilot.core.adapters import (
    BotMode,
    BotOptions,
    BotSettings,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
)
from lanpilot.games.spark.common import SparkAdapter, whole
from lanpilot.i18n import M

BOT_LEVEL = "server"
MOST_BOTS = 32
# How far the clock of the game may run behind: this much, or this part of the time.
CLOCK_SECONDS = 6.0
CLOCK_PART = 0.05


class NaturalSelection2Adapter(SparkAdapter):
    id = "ns2"
    name = "Natural Selection 2"
    folder = "Natural Selection 2"
    capabilities = SparkAdapter.capabilities | {Capability.BOTS}
    cycle_starts_over = True
    rotation_hint = M(
        "The server changes the map when a round ends, but not before the map has run for the "
        "time on a map that is set under the limits. Without LANPilot this game begins with the "
        "first map of its list again after every round."
    )
    bot_options = BotOptions(
        modes=(BotMode.FIXED,),
        levels={BOT_LEVEL: M("As configured on the server")},
        max_count=MOST_BOTS,
        hint=M(
            "The bots leave with every map change; LANPilot then sends as many again. The server "
            "itself stops filling up with bots meanwhile (filler_bots in ServerConfig.json)."
        ),
    )
    image_lookup: ClassVar[Mapping[str, str]] = {"steam_app": "4920"}

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        #: When LANPilot took the bots over: the age of the map, and our own clock.
        self._bots_taken: tuple[int, float] | None = None

    @staticmethod
    def _count_bots(state: Mapping[str, Any]) -> int:
        entries = state["player_list"]
        return sum(isinstance(item, dict) and item.get("isbot") == "true" for item in entries)

    async def read_bots(self) -> BotSettings:
        state = await self._state()
        # With every map the server fills up with bots of its own again, as people join.
        mode = BotMode.FIXED if self._same_map_since_taken(state) else None
        return BotSettings(self._count_bots(state), mode, BOT_LEVEL)

    def _same_map_since_taken(self, state: Mapping[str, Any]) -> bool:
        if self._bots_taken is None:
            return False
        age, taken = self._bots_taken
        passed = time.monotonic() - taken
        behind = passed - ((whole(state.get("uptime")) or 0) - age)
        return behind < max(CLOCK_SECONDS, passed * CLOCK_PART)

    async def set_bots(self, settings: BotSettings) -> None:
        state = await self._state()
        present = self._count_bots(state)
        more = settings.count - present
        if settings.count == 0:
            await self._web.command("sv_maxbots 0")
        elif more == 0:
            # Only a command about bots ends the filling up.
            await self._web.command("removebots 1")
            more = 1
        if more > 0:
            await self._web.command(f"addbots {more}")
        elif more < 0:
            await self._web.command(f"removebots {-more}")
        if self._count_bots(await self._state()) != settings.count:
            raise CommandRejectedError(M("The server did not take the bot settings over."))
        self._bots_taken = (whole(state.get("uptime")) or 0, time.monotonic())

    async def list_commands(self) -> CommandList:
        return NS2_COMMANDS


class Ns2CombatAdapter(SparkAdapter):
    id = "ns2combat"
    name = "NS2: Combat"
    folder = "ns2combat"
    rotation_takes_next = False
    rotation_hint = M(
        "The server changes the map when a round ends, but not before the map has run for the "
        "time on a map that is set under the limits."
    )
    image_lookup: ClassVar[Mapping[str, str]] = {"steam_app": "310110"}

    async def list_commands(self) -> CommandList:
        return COMBAT_COMMANDS


SHARED_COMMANDS = (
    ConsoleCommand("sv_changemap", M("<map>"), M("Change the map")),
    ConsoleCommand("cyclemap", "", M("Next map of MapCycle.json")),
    ConsoleCommand("sv_reset", "", M("Restart the round")),
    ConsoleCommand("sv_say", M("<text>"), M("Message to everyone")),
    ConsoleCommand("sv_tsay", M("<team> <text>"), M("Message to one team: 1 marines, 2 aliens")),
    ConsoleCommand("sv_psay", M("<account> <text>"), M("Message to one player")),
    ConsoleCommand("sv_kick", M("<account> [reason]"), M("Remove a player from the server")),
    ConsoleCommand(
        "sv_ban", M("<account> <minutes> [reason]"), M("Ban a player; 0 minutes: for good")
    ),
    ConsoleCommand("sv_unban", M("<account>"), M("Take a ban back")),
    ConsoleCommand("sv_slay", M("<account>"), M("Kill a player")),
    ConsoleCommand(
        "sv_switchteam",
        M("<account> <team>"),
        M("Move a player: 0 ready room, 1 marines, 2 aliens, 3 spectators"),
    ),
    ConsoleCommand("sv_eject", M("<account>"), M("Remove the commander from the chair")),
    ConsoleCommand("sv_rrall", "", M("Send everyone to the ready room")),
    ConsoleCommand("sv_randomall", "", M("Put everyone into a random team")),
    ConsoleCommand("sv_forceeventeams", "", M("Balance the teams")),
    ConsoleCommand("sv_alltalk", "<true|false>", M("Let both teams hear each other")),
    ConsoleCommand(
        "sv_pregamealltalk", "<true|false>", M("Let both teams hear each other before the round")
    ),
    ConsoleCommand(
        "sv_autobalance",
        M("<true|false> [players] [seconds]"),
        M("Balance the teams during the round"),
    ),
    ConsoleCommand(
        "sv_password", M("[password]"), M("Set the password for joining, or take it away")
    ),
    ConsoleCommand("sv_reserved_slots", M("<number>"), M("Keep places free for certain players")),
    ConsoleCommand(
        "sv_add_reserved_slot", M("<name> <account>"), M("Add a player to the reserved places")
    ),
    ConsoleCommand(
        "sv_remove_reserved_slot", M("<account>"), M("Take a player off the reserved places")
    ),
    ConsoleCommand("sv_maxbots", M("<number>"), M("Fill up with bots to this many players")),
    ConsoleCommand("addbots", M("<number> [team]"), M("Add bots")),
    ConsoleCommand("removebots", M("<number> [team]"), M("Remove bots")),
    ConsoleCommand("sv_cheats", "<true|false>", M("Allow cheats")),
)
NS2_COMMANDS = CommandList(
    (
        *SHARED_COMMANDS,
        ConsoleCommand(
            "sv_rookieonly", "[true|false]", M("Let only beginners play, with bots as commanders")
        ),
        ConsoleCommand("sv_installmod", M("<number>"), M("Load a mod from the Steam Workshop")),
    ),
    complete=False,
)
COMBAT_COMMANDS = CommandList(SHARED_COMMANDS, complete=False)
