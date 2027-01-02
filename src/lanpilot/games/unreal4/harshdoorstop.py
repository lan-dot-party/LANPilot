"""Operation: Harsh Doorstop. Facts and how they were measured: docs/games/unreal4.md. What to know:

* The Steam query tells the title of the map, commands take its name. Only the console's ``status``
  has both. A server started with ``?bIsLanMatch=1`` has no Steam query; the console is enough.
* **An empty server sleeps** and removes its bots. LANPilot switches that off as long as it is told
  to keep bots.
* The server cannot list its maps. LANPilot knows the ones that come with the game; others show up
  while they are played.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pydantic import Field

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    BotMode,
    BotOptions,
    BotSettings,
    Capability,
    CommandList,
    CommandRejectedError,
    ConsoleCommand,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    ServerStatus,
)
from lanpilot.core.adapters.base import answer_lines
from lanpilot.core.transports.a2s import ServerInfo
from lanpilot.games.common import clean_reason, shown
from lanpilot.games.unreal4.common import UnrealAdapter, UnrealConnection
from lanpilot.i18n import M

QUERY_PORT = 27005
RCON_PORT = 7779
MAP_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
# "Map: Omaha Beach [OmahaBeach]", or only the name if the map has no title
MAP_LINE = re.compile(r"Map: (?:(.*) \[)?([A-Za-z0-9_-]{1,64})\]?")
# The empty map the server goes through on its way to the next one.
TRANSITION = re.compile(r"Untitled(?:_\d+)?$")
COUNT_LINE = re.compile(r"(\d{1,4}) Human Players(?: \(\d+ Traveling\))?, (\d{1,4}) Bots, .*")
PLAYER_LINE = re.compile(r"(\d{1,10})\t(.*?) +(\S{1,100}) *")
MOST_PLAYERS = re.compile(r"\.MaxPlayers = (\d{1,4})\s*$")
SLEEP = "net.AllowServerHibernation"
BOT_LEVEL = "server"
MOST_BOTS = 64

# Loaded one by one on a real server: the name for commands, and the title the server reports.
STOCK_MAPS: Mapping[str, str] = {
    "AAS-TestMap": "Test Map (AAS)",
    "AlDhakir": "Al Dhakir",
    "AlDhakir_Skirmish_AbandonedApartments": "Abandoned Apartments",
    "AlDhakir_Skirmish_DesertSettlement": "Desert Settlement",
    "AlDhakir_Skirmish_WadiFarmstead": "Wadi Farmstead",
    "Argonne": "Argonne",
    "Argonne_Skirmish_Bunker": "Bunker",
    "Argonne_Skirmish_EastTrenches": "East Trenches",
    "Argonne_Skirmish_Ruins": "Ruins",
    "Argonne_Skirmish_WestTrenches": "West Trenches",
    "Carentan": "Carentan",
    "Carentan_Skirmish_Church": "Church",
    "Jaziira": "Jaziira",
    "Jaziira_Skirmish_City": "City Slums",
    "Khafji": "Khafji",
    "Khafji_Skirmish_ConstructionSite": "Construction Site",
    "Khafji_Skirmish_IndustrialSector": "Industrial Sector",
    "KrasnyValley": "Krasny Valley",
    "LamDong": "LamDong",
    "LamDong_Skirmish_Jungle": "Jungle",
    "LamDong_Skirmish_Outpost": "Forward Outpost",
    "LamDong_Skirmish_RiceFields": "Rice Fields",
    "LamDong_Skirmish_Village": "Village",
    "Montecassino": "Monte Cassino",
    "Montecassino_Skirmish_Castle": "Castle",
    "Montecassino_Skirmish_Villa": "Villa",
    "OmahaBeach": "Omaha Beach",
    "OmahaBeach_Skirmish_Beachhead": "Beachhead",
    "OmahaBeach_Skirmish_Town": "Town",
    "Risala": "Risala",
    "Risala_Skirmish_Highway": "Highway Junction",
    "Risala_Skirmish_Shipyard": "Shipping Yard",
    "SaintQuentin": "Saint Quentin",
    "SaintQuentin_Skirmish_NoMansLand": "No Man's Land",
    "TanBinh": "Tan Binh",
    "TanBinh_Skirmish_ScorchedFields": "Scorched Fields",
    "TrainingGrouds_Skirmish_Killhouse": "Killhouse",
    "TrainingGrouds_Skirmish_UrbanComplex": "Urban Training Complex",
    "TrainingGrouds_Training_TargetRange": "Target Range",
}
LEVELS_WITHOUT_TITLE = {"LamDong": "Lam Dong", "TrainingGrouds": "Training Grounds"}


def label(key: str, title: str) -> str:
    """The title, with the level in front of the parts of it: "Carentan: Church"."""
    level, part, _ = key.partition("_")
    whole = LEVELS_WITHOUT_TITLE.get(level) or STOCK_MAPS.get(level, "")
    if not part:
        return whole or title
    return f"{whole}: {title}" if whole else title


@dataclass(frozen=True)
class Report:
    """An answer to ``status``."""

    name: str
    map: MapRef | None
    humans: int
    bots: int
    players: tuple[Player, ...]
    loading: bool


def parse_status(answer: str) -> Report:
    name, current, loading = "", None, False
    counts: tuple[int, int] | None = None
    players: list[Player] = []
    for line in answer_lines(answer):
        # The people come last, so a name cannot pretend to be one of the lines above.
        if counts is None:
            if found := MAP_LINE.fullmatch(line):
                title = discovery.clean_text((found[1] or "").strip())
                current = MapRef(found[2], name=label(found[2], title or "") or None)
            elif found := COUNT_LINE.fullmatch(line):
                counts = int(found[1]), int(found[2])
            elif line.startswith("Server Name: "):
                name = line.removeprefix("Server Name: ")
            elif line == "Match State: EnteringMap":
                loading = True
        elif found := PLAYER_LINE.fullmatch(line):
            bot = found[3] == "BOT"
            text = discovery.clean_text(found[2].strip()) or found[1]
            players.append(Player(id=found[1], name=text, bot=bot, can_ban=not bot))
    if current is not None and TRANSITION.match(current.key):
        current, loading = None, True
    if counts is None:
        raise ProtocolError(M("The server's status answer could not be read."))
    return Report(name, current, *counts, tuple(players), loading)


class HarshDoorstopConnection(UnrealConnection):
    port: int = Field(
        default=QUERY_PORT,
        title=M("Query port"),
        description=M("The value of -QueryPort on the server's command line."),
        ge=1,
        le=65535,
    )
    rcon_port: int = Field(
        default=RCON_PORT,
        title=M("RCON port"),
        description=M(
            "The value of -RCONPort on the server's command line, which also needs -EnableRCON."
        ),
        ge=1,
        le=65535,
    )


class HarshDoorstopAdapter(UnrealAdapter):
    id = "harshdoorstop"
    name = "Operation: Harsh Doorstop"
    connection_schema = HarshDoorstopConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_HARD,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.BAN,
            Capability.BOTS,
            Capability.CHAT,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.DISCOVER,
        }
    )
    marker_command = "Bot.Autofill"
    folder = "Harsh Doorstop"
    query_port = QUERY_PORT
    chat_max_length = 200
    bot_options = BotOptions(
        modes=(BotMode.FIXED,),
        levels={BOT_LEVEL: M("As configured on the server")},
        max_count=MOST_BOTS,
        hint=M(
            "An empty server sleeps and removes its bots. While LANPilot keeps bots, it stays "
            "awake, and they play on their own."
        ),
    )

    async def _report(self) -> Report:
        return parse_status(await self._console.execute("status"))

    def _status_of(self, info: ServerInfo) -> ServerStatus:
        title = info.map.strip()
        known = next((key for key, name in STOCK_MAPS.items() if name == title), None)
        return ServerStatus(
            name=shown(info.name, self.name),
            players=info.players,  # without bots
            max_players=info.max_players,
            map=MapRef(known, name=label(known, title)) if known else None,
        )

    async def _full_status(self, info: ServerInfo | None) -> ServerStatus:
        report = await self._report()
        if info is not None:
            most = info.max_players
        else:
            found = MOST_PLAYERS.search(
                (await self._console.execute("getall DFGameSession MaxPlayers")).rstrip()
            )
            most = int(found[1]) if found else 0
        return ServerStatus(
            name=shown(report.name, self.name),
            players=report.humans + report.bots,
            max_players=most,
            map=report.map,
        )

    async def list_maps(self) -> Sequence[MapRef]:
        running = (await self._report()).map
        maps = [MapRef(key, name=label(key, title)) for key, title in STOCK_MAPS.items()]
        if running is not None and all(item.key != running.key for item in maps):
            maps.append(running)
        return maps

    async def change_map(self, target: MapRef) -> None:
        if not MAP_NAME.fullmatch(target.key):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        if (await self._report()).loading:  # the server would ignore the command without a word
            raise CommandRejectedError(
                M("The server is loading a map. Try again in a few seconds.")
            )
        answer = await self._console.execute(f"servertravel {target.key}")
        if "ERROR" in answer:
            raise CommandRejectedError(M("The server does not have this map."))

    async def restart(self, mode: RestartMode) -> None:
        if mode is not RestartMode.HARD:
            await super().restart(mode)
        report = await self._report()
        if report.map is None and not report.loading:
            raise ProtocolError(M("The server did not report which map is running."))
        await self.change_map(report.map or MapRef("-"))  # which refuses while a map loads

    async def list_players(self) -> Sequence[Player]:
        return (await self._report()).players

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("kickid", player, reason)

    async def ban(self, player: Player, reason: str = "") -> None:
        await self._remove("banid", player, reason)

    async def _remove(self, command: str, player: Player, reason: str) -> None:
        if not player.id.isascii() or not player.id.isdecimal():
            raise CommandRejectedError(M("This player cannot be removed over RCON."))
        why = clean_reason(reason, '"')
        line = f'{command} {player.id} "{why}"' if why else f"{command} {player.id}"
        if "successfully" not in await self._console.execute(line):
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))

    async def read_bots(self) -> BotSettings:
        return BotSettings((await self._report()).bots, BotMode.FIXED, BOT_LEVEL)

    async def set_bots(self, settings: BotSettings) -> None:
        await self._console.execute(f"{SLEEP} {0 if settings.count else 1}")
        bots = [player for player in (await self._report()).players if player.bot]
        for player in bots[settings.count :]:
            await self._console.execute(f"kickid {player.id}")
        if settings.count > len(bots):
            await self._console.execute(f"addbots {settings.count - len(bots)}")

    async def say(self, message: str) -> None:
        await self._console.execute(f"say {message}")

    async def list_commands(self) -> CommandList:
        return COMMANDS


COMMANDS = CommandList(
    (
        ConsoleCommand("status", description=M("Server, map and players")),
        ConsoleCommand("servertravel", M("<map>"), M("Change the map")),
        ConsoleCommand("nextmap", description=M("Next map of MapCycle.cfg")),
        ConsoleCommand("kick", M("<name> [reason]"), M("Remove a player from the server")),
        ConsoleCommand(
            "kickid", M("<number> [reason]"), M("Remove a player, by the number in status")
        ),
        ConsoleCommand("ban", M("<name> [reason] [minutes]"), M("Ban a player")),
        ConsoleCommand("banid", M("<number> [reason] [minutes]"), M("Ban a player")),
        ConsoleCommand(
            "admin",
            M("list, add <name> or remove <name>"),
            M("Show or change who is administrator"),
        ),
        ConsoleCommand("say", M("<text>"), M("Message to everyone")),
        ConsoleCommand("addbots", M("<number>"), M("Add bots")),
        ConsoleCommand("addteambots", M("<team 0 or 1> <number>"), M("Add bots to a team")),
        ConsoleCommand(
            SLEEP, description=M("Whether an empty server sleeps, without bots"), variable=True
        ),
        ConsoleCommand("Bot.Autofill", description=M("Fill up with bots"), variable=True),
        ConsoleCommand("Game.FriendlyFire", description=M("Friendly fire"), variable=True),
    ),
    complete=False,
)
