"""MORDHAU. Facts and how they were measured: docs/games/unreal4.md. What to know:

* RCON reads one packet at a time and closes the connection when a second one arrives with it.
* A map's file name says the game type too (``TDM_Grad``). ``info`` and the Steam query
  tell only the **titles**, some of them German on any system, so LANPilot has a table of them.
* The maps to come are a list in Game.ini, which ``addmap`` and ``removemap`` change for good. The
  players vote on some of them, or the server picks one: the order does not count.
* Bots leave when the map changes; LANPilot sends them again.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import ClassVar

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
    Rotation,
    RotationFile,
    RotationScope,
    RotationStorage,
    ServerStatus,
)
from lanpilot.core.adapters.base import answer_lines
from lanpilot.core.transports.a2s import ServerInfo
from lanpilot.core.transports.source_rcon import SourceRcon
from lanpilot.games.common import clean_reason, shown
from lanpilot.games.unreal4.common import UnrealAdapter, UnrealConnection
from lanpilot.i18n import M

QUERY_PORT = 27015
# The answer to a map change comes when the map has loaded: after 20 seconds on a slow machine.
TIMEOUT_SECONDS = 30.0
TAGGED_GAME_TYPE = re.compile(r"(?:^|,)N:([^,]{1,60})")
MAP_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAP_ENTRY = re.compile(r"\d{1,4}: ([A-Za-z0-9_-]{1,64})")
# "A1B2C3D4E5F60718, Anna, 35 ms, team 1"; the form is taken from the server's own program.
PLAYER_LINE = re.compile(r"([0-9A-F]{8,20}), (.*), -?\d{1,9} ms, team -?\d{1,9}")
BOTS_LINE = re.compile(r"There are (\d{1,4}) bots\.")
NOBODY = "There are currently no players present"
PLAYFAB_ID = re.compile(r"[0-9A-F]{8,20}")
EXTRA = re.compile(r" *\((\d*)[^()]*\)$")
BOT_LEVEL = "server"
MOST_BOTS = 64

GAME_TYPES: Mapping[str, str] = {
    "BR": "Battle Royale",
    "DIH": "Demon Horde",
    "DU": "Duel",
    "FFA": "Deathmatch",
    "FL": "Frontline",
    "HRD": "Horde",
    "INV": "Invasion",
    "SG": "Swordgame",
    "SKM": "Skirmish",
    "TDM": "Team Deathmatch",
    "TF": "Teamfight",
}
# Loaded one by one on a real server: what follows the game type in the file name -> the title, and
# the game types there are.
STOCK_MAPS: Mapping[str, tuple[str, str]] = {
    "Arena": ("Arena", "DU FFA SKM TDM TF"),
    "Arid": ("Arid", "FL HRD SG"),
    "Arid_1": ("Arid", "INV"),
    "Arid_New": ("Arid", "FFA SKM TDM"),
    "Camp": ("Camp", "FFA FL HRD SG SKM TDM"),
    "Camp_1": ("Camp", "INV"),
    "Camp_64": ("Camp (64 players)", "SKM TDM"),
    "CampAlt": ("Camp (alternative)", "FL"),
    "Castello": ("Castello", "DIH FL HRD SG"),
    "Castello_0": ("Castello", "INV"),
    "Castello_64": ("Castello (64 players)", "FFA SKM TDM"),
    "Castello_New": ("Castello", "FFA SKM TDM"),
    "CastelloLegacy": ("CastelloLegacy", "FFA FL HRD SKM TDM"),
    "CastelloLegacy_0": ("CastelloLegacy_0", "INV"),
    "CastelloLegacy_64": ("CastelloLegacy_64", "FFA SKM TDM"),
    "Contraband": ("Contraband", "DIH DU FFA SKM TDM"),
    "Cortile": ("Cortile", "DU FFA SG SKM TDM TF"),
    "Crossroads": ("Crossroads", "FFA FL HRD SG SKM TDM"),
    "Crossroads_0": ("Crossroads", "INV"),
    "Dungeon": ("Dungeon", "FFA FL HRD INV SG SKM"),
    "Dungeon32": ("Dungeon", "TDM"),
    "Dungeon64": ("Dungeon (64 players)", "TDM"),
    "DungeonAlt": ("Dungeon (alternative)", "FFA FL SKM TDM"),
    "Feitoria": ("Feitoria", "BR DIH FFA FL HRD SKM TDM"),
    "Feitoria_0": ("Feitoria", "INV"),
    "Feitoria_64": ("Feitoria (64 players)", "FFA SKM TDM"),
    "FeitoriaAlt": ("Feitoria (alternative)", "FL"),
    "Grad": ("Grad", "BR DIH FFA FL HRD SG SKM TDM"),
    "Grad_0": ("Grad", "INV"),
    "Grad_64": ("Grad (64 players)", "SKM TDM"),
    "Highlands": ("Highlands", "DU FFA SKM TDM TF"),
    "Moshpit": ("Moshpit", "FFA SKM TDM"),
    "MountainPeak": ("Mountain Peak", "DIH FFA FL HRD SG SKM TDM"),
    "MountainPeak_1": ("Mountain Peak", "INV"),
    "MountainPeak_64": ("Mountain Peak (64 players)", "SKM TDM"),
    "Noria": ("Noria", "FFA FL HRD SG SKM TDM"),
    "Noria_1": ("Noria", "INV"),
    "Taiga": ("Taiga", "BR DIH FFA FL HRD SKM TDM"),
    "Taiga_0": ("Taiga", "INV"),
    "Taiga_64": ("Taiga (64 players)", "SKM TDM"),
    "ThePit": ("The Pit", "FFA HRD SG SKM TDM"),
    "Totenwald": ("Totenwald", "DIH FL HRD"),
    "Totenwald_1": ("Totenwald", "INV"),
    "Totenwald_Alt": ("Totenwald (alternative)", "FL"),
    "Tourney": ("Tourney", "DU FFA SG SKM TDM"),
    "Truce": ("Truce", "DU FFA SKM TDM TF"),
}
# German titles, which the server tells whatever language it runs in.
TRANSLATED: Mapping[str, str] = {
    "berggipfel": "mountain peak",
    "hochland": "highlands",
    "kortil": "cortile",
}


def plain(title: str) -> str:
    """A title for comparing: "Camp (64 Spieler)" and "Camp (64 players)" are the same."""
    text = title.strip().casefold()
    extra = EXTRA.search(text)
    base = text[: extra.start()] if extra else text
    base = TRANSLATED.get(base, base)
    if extra is None:
        return base
    return f"{base} #{extra[1] or 'alt'}"


def _stock() -> list[MapRef]:
    maps = [
        MapRef(f"{code}_{rest}", name=title, game_type=GAME_TYPES[code])
        for rest, (title, codes) in STOCK_MAPS.items()
        for code in codes.split()
    ]
    # The only two with the same title.
    maps.append(MapRef("INV_Grad_1", name="Grad (1)", game_type=GAME_TYPES["INV"]))
    return maps


STOCK = {item.key: item for item in _stock()}
BY_TITLE: dict[tuple[str, str], str] = {}
for _item in STOCK.values():
    BY_TITLE.setdefault(((_item.game_type or "").casefold(), plain(_item.name or "")), _item.key)


def map_ref(key: str) -> MapRef:
    """A map by the name of its file, also one that does not come with the game."""
    if key in STOCK:
        return STOCK[key]
    code, _, rest = key.partition("_")
    if code in GAME_TYPES and rest:
        return MapRef(key, name=rest.replace("_", " "), game_type=GAME_TYPES[code])
    return MapRef(key)


@dataclass(frozen=True)
class Report:
    """An answer to ``info``."""

    name: str
    game_type: str
    title: str


def parse_info(answer: str) -> Report:
    found: dict[str, str] = {}
    for line in answer_lines(answer):
        key, colon, value = line.partition(": ")
        if colon:
            found.setdefault(key, value.strip())
    if "GameMode" not in found or "Map" not in found:
        raise ProtocolError(M("The server's status answer could not be read."))
    return Report(found.get("ServerName", ""), found["GameMode"], found["Map"])


def parse_players(answer: str) -> tuple[list[Player], int]:
    """The people in an answer to ``playerlist``, and the number of bots."""
    players: list[Player] = []
    bots = 0
    for line in answer_lines(answer):
        text = line.strip()
        if not text or text.startswith(NOBODY):
            continue
        if found := BOTS_LINE.fullmatch(text):
            bots = int(found[1])
        elif found := PLAYER_LINE.fullmatch(text):
            name = discovery.clean_text(found[2].strip()) or found[1]
            players.append(Player(id=found[1], name=name))
        else:
            raise ProtocolError(M("The server's list of players could not be read."))
    return players, bots


class MordhauConnection(UnrealConnection):
    port: int = Field(
        default=QUERY_PORT,
        title=M("Query port"),
        description=M(
            "The value of -QueryPort on the server's command line. The server answers there only "
            "with bAdvertiseServerViaSteam=True in Game.ini; without it LANPilot uses RCON alone."
        ),
        ge=1,
        le=65535,
    )
    rcon_port: int = Field(
        title=M("RCON port"),
        description=M("The value of RconPort in Game.ini, which also needs RconPassword."),
        ge=1,
        le=65535,
    )


class MordhauAdapter(UnrealAdapter):
    id = "mordhau"
    name = "MORDHAU"
    connection_schema = MordhauConnection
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
            Capability.ROTATION,
            Capability.CHAT,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.DISCOVER,
        }
    )
    folder = "mordhau"
    query_port = QUERY_PORT
    ends_server = re.compile(r"(?:shutdown|quit|exit)(?![a-z0-9_])", re.IGNORECASE)
    chat_max_length = 200
    rotation_storage = RotationStorage.FILE
    rotation_scope: ClassVar[RotationScope] = RotationScope.MIXED
    rotation_takes_next = False
    rotation_hint = M(
        "The order does not count: at the end of a match the players vote on some maps of this "
        "list, or the server takes one of them."
    )
    bot_options = BotOptions(
        modes=(BotMode.FIXED,),
        levels={BOT_LEVEL: M("As configured on the server")},
        max_count=MOST_BOTS,
        hint=M("The bots leave with every map change. LANPilot then sends as many again."),
    )

    def __init__(self, connection: UnrealConnection) -> None:
        super().__init__(connection)
        self._learned: dict[tuple[str, str], str] = {}
        self._remembered: dict[str, MapRef] = {}

    def _new_console(self) -> SourceRcon:
        return SourceRcon(
            self._settings.host,
            self._settings.rcon_port,
            self._settings.rcon_password.get_secret_value(),
            timeout_seconds=TIMEOUT_SECONDS,
            single_packet_answers=True,
        )

    # --- status ------------------------------------------------------------------------

    async def _report(self) -> Report:
        return parse_info(await self._console.execute("info"))

    def _key(self, report: Report) -> str | None:
        """The file behind the titles; LANPilot remembers those it has loaded itself."""
        own = self._learned.get((report.game_type, report.title))
        return own or BY_TITLE.get((report.game_type.casefold(), plain(report.title)))

    def _running(self, report: Report) -> MapRef:
        key = self._key(report)
        if key is not None:
            return map_ref(key)
        title = shown(report.title, "?")
        return MapRef(title, name=title, game_type=shown(report.game_type) or None)

    def _status_of(self, info: ServerInfo) -> ServerStatus:
        """The query has the titles of ``info``: the map's, and the game type's in its tags."""
        tagged = TAGGED_GAME_TYPE.search(info.keywords)
        running = self._running(Report(info.name, tagged[1] if tagged else "", info.map))
        return ServerStatus(
            name=shown(info.name, self.name),
            players=info.players,
            max_players=info.max_players,
            map=running,
            game_type=running.game_type,
            password_protected=info.password,
        )

    async def _full_status(self, info: ServerInfo | None) -> ServerStatus:
        report = await self._report()
        players, bots = parse_players(await self._console.execute("playerlist"))
        running = self._running(report)
        return ServerStatus(
            name=shown(report.name, self.name),
            players=len(players) + bots,
            max_players=info.max_players if info else 0,  # the console does not tell
            map=running,
            game_type=running.game_type,
            password_protected=info.password if info else None,
        )

    # --- maps --------------------------------------------------------------------------

    async def _listed(self) -> list[MapRef]:
        """The order of the maps in Game.ini."""
        found = (
            MAP_ENTRY.fullmatch(line.strip())
            for line in answer_lines(await self._console.execute("maplist"))
        )
        return [map_ref(item[1]) for item in found if item]

    async def list_maps(self) -> Sequence[MapRef]:
        extra = {item.key: item for item in await self._listed()} | self._remembered
        return [*STOCK.values(), *(item for key, item in extra.items() if key not in STOCK)]

    def remember_maps(self, maps: Sequence[MapRef]) -> None:
        self._remembered = {
            item.key: map_ref(item.key) for item in maps if MAP_NAME.fullmatch(item.key)
        }

    async def change_map(self, target: MapRef) -> None:
        if not MAP_NAME.fullmatch(target.key):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        if not (await self._console.execute(f"changelevel {target.key}")).startswith("Success"):
            raise CommandRejectedError(M("The server does not have this map."))
        report = await self._report()
        self._learned[report.game_type, report.title] = target.key

    async def restart(self, mode: RestartMode) -> None:
        if mode is not RestartMode.HARD:
            await super().restart(mode)
        key = self._key(await self._report())
        if key is None:
            raise CommandRejectedError(
                M("LANPilot does not know the file of this map. Choose it in the map list.")
            )
        await self.change_map(map_ref(key))

    # --- the order of the maps ---------------------------------------------------------

    async def read_rotation(self) -> Rotation:
        return Rotation("", tuple(await self._listed()))

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        wanted = [item.key for item in (*maps[first:], *maps[:first])]
        if not all(MAP_NAME.fullmatch(key) for key in wanted):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        before = [item.key for item in await self._listed()]
        if before == wanted:
            return
        for key in dict.fromkeys(before):  # which takes out every entry of that name
            await self._console.execute(f"removemap {key} true")
        for place, key in enumerate(wanted):
            await self._console.execute(f"addmap {key} {place} true")

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        lines = "".join(f"MapRotation={item.key}\n" for item in maps)
        return RotationFile(
            "Game.ini",
            lines,
            M(
                "Put these lines under [/Script/Mordhau.MordhauGameMode] in Game.ini, in place of "
                "the ones there, while the server is stopped."
            ),
        )

    # --- players and bots --------------------------------------------------------------

    async def list_players(self) -> Sequence[Player]:
        return parse_players(await self._console.execute("playerlist"))[0]

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("kick", player, reason)

    async def ban(self, player: Player, reason: str = "") -> None:
        await self._remove("ban", player, reason)

    async def _remove(self, command: str, player: Player, reason: str) -> None:
        if not PLAYFAB_ID.fullmatch(player.id):
            raise CommandRejectedError(M("This player cannot be removed over RCON."))
        # 0 minutes are forever.
        line = f"{command} {player.id}" + (" 0 " if command == "ban" else " ")
        answer = await self._console.execute(line + (clean_reason(reason, '"') or "LANPilot"))
        if answer.startswith("Invalid"):
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))

    async def read_bots(self) -> BotSettings:
        _, bots = parse_players(await self._console.execute("playerlist"))
        return BotSettings(bots, BotMode.FIXED, BOT_LEVEL)

    async def set_bots(self, settings: BotSettings) -> None:
        missing = settings.count - (await self.read_bots()).count
        if missing:
            command = "addbots" if missing > 0 else "removebots"
            await self._console.execute(f"{command} {abs(missing)}")

    # --- chat and console --------------------------------------------------------------

    async def say(self, message: str) -> None:
        await self._console.execute(f"say {message}")

    async def list_commands(self) -> CommandList:
        """``help`` lists the commands with their arguments, with explanations in between."""
        commands = []
        for line in answer_lines(await self._console.execute("help")):
            found = re.fullmatch(r"([a-z]{2,40})((?: [<\[].*)?)", line.split(" - ")[0].rstrip())
            if found and not self.ends_server.fullmatch(found[1]):
                commands.append(ConsoleCommand(found[1], found[2].strip()))
        if not commands:
            raise ProtocolError(M("The server's list of commands could not be read."))
        return CommandList(commands)
