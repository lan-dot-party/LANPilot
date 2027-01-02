"""HYPERCHARGE: Unboxed over the console socket of its dedicated server.

Protocol facts and how they were measured: docs/games/hypercharge.md. What to know:

* The socket has no password, and the server opens it for its own machine only, unless it is
  started with ``ConsoleSocketIP=``.
* There are no commands for the status; LANPilot reads the properties of the game's objects.
* The server cannot list its maps, so LANPilot has the list of those that come with it, each with
  the modes it is made for. Plague on "Playground" crashes the server.
* ``servertravel`` keeps all options of the map before, and has no way to take one out. So teams
  stay on once they were. Only ``open`` begins anew, and that one throws everybody out.
* There is no command to kick or ban.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from pydantic import Field

from lanpilot.core.adapters import (
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
    GameAdapter,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    ServerStatus,
    UnsupportedError,
)
from lanpilot.core.transports.consolesocket import ConsoleSocket, Value
from lanpilot.games.common import shown
from lanpilot.games.unreal4.common import ENDS_SERVER
from lanpilot.i18n import M

COOP, SURVIVAL, DEATHMATCH, TEAMS = "Co-op", "Survival", "Deathmatch", "Team Deathmatch"
PLAGUE, ZONES, BATTERY, ROAM = "Plague", "King of the Hill", "Capture the Battery", "Free Roam"
SPINNERS, TANKS = "Spinner Arena", "Tank Battle"
# What the option "Game" takes.
CODES = {
    COOP: "WV",
    SURVIVAL: "SV",
    DEATHMATCH: "DM",
    TEAMS: "TDM",
    PLAGUE: "PL",
    ZONES: "ZO",
    BATTERY: "CTB",
    ROAM: "FR",
    SPINNERS: "SA",
    TANKS: "TB",
}
# What the server calls the mode that runs (UBGameState.CurrentMode).
RUNNING = {
    "Waves": COOP,
    "Survival": SURVIVAL,
    "Deathmatch": DEATHMATCH,
    "Plague": PLAGUE,
    "Zones": ZONES,
    "CTB": BATTERY,
    "FreeRoam": ROAM,
    "SpinnerArena": SPINNERS,
    "TankBattle": TANKS,
}
# In these, waves of toys attack. The server counts from 0.
WAVES = (COOP, SURVIVAL)
NO_WAVE = 255
_FIGHTS = (DEATHMATCH, TEAMS, ZONES)
_MOST = (COOP, ROAM, SURVIVAL, *_FIGHTS, PLAGUE)
_ALL = (*_MOST, BATTERY)
# Folder, title and modes of the maps of version 4.26.2-0. A map has a mode if the server loads a
# part of the map made for it; it starts every mode on every map, but then with nothing in it.
STOCK: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "Airhockey_Shuffle": ("Arcade", "Airhockey Shuffle", (COOP, ROAM, SPINNERS)),
    "Attic_Daytime": ("Attic", "Attic Daytime", _ALL),
    "Bathroom": ("Bathroom", "Bathroom", _MOST),
    "Garage": ("Garage", "Garage", _ALL),
    "Garden": ("Garden", "Garden", (*_ALL, SPINNERS, TANKS)),
    "Hallway_Hard": ("Hallway", "Hallway Hard", _ALL),
    "Hallway_Simple": ("Hallway", "Hallway Simple", _MOST),
    "KidsBedroom": ("KidsBedroom", "Kids Bedroom", _MOST),
    "Kitchen": ("Kitchen", "Kitchen", _ALL),
    "NYApartment": ("NYApartment", "NY Apartment", _ALL),
    # Plague has such a part here as well, and crashes the server.
    "Playground": ("Playground", "Playground", (COOP, ROAM, SURVIVAL, *_FIGHTS)),
    "Shed": ("Shed", "Shed", (COOP, ROAM, *_FIGHTS, PLAGUE)),
    "Shed_Arena": ("Shed", "Shed Arena", (SPINNERS, TANKS)),
    "ToyPalace": ("Toystore", "Toy Palace", _MOST),
}
MAP_PATH = re.compile(r"/Game/Maps/(?:\w{1,64}/)?(\w{1,64})\.\1:PersistentLevel\.\w{1,100}")
SCORE = re.compile(r"\(Score=(-?\d{1,9})[,)]")
OPTION = re.compile(r"\w{1,40}(?:=[\w,.\-]{0,400})?")
TEAM_OPTION = "teamplay"
# What the server calls the two teams; both can be people or bots.
SIDES = {"Player": M("Team 1"), "Enemy": M("Team 2")}
BETWEEN_MAPS = "Transition"


class HyperchargeConnection(ConnectionSettings):
    port: int = Field(
        default=37015,
        title=M("Console port"),
        description=M(
            "The value of ConsoleSocketPort on the server's command line, which also needs "
            "-UseConsoleSocket and ConsoleSocketIP with the server's address. There is no "
            "password: let only LANPilot's address reach this port."
        ),
        ge=1,
        le=65535,
    )


class HyperchargeAdapter(GameAdapter):
    id = "hypercharge"
    name = "HYPERCHARGE: Unboxed"
    family = "unreal4"
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_HARD,
            Capability.PLAYERS,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
        }
    )
    connection_schema = HyperchargeConnection

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, HyperchargeConnection)  # noqa: S101 - see base class
        self._settings = connection

    def _console(self) -> ConsoleSocket:
        return ConsoleSocket(self._settings.host, self._settings.port)

    # --- status --------------------------------------------------------------------------

    @staticmethod
    async def _needed(console: ConsoleSocket, class_name: str, name: str) -> Value:
        value = await console.value(class_name, name)
        if value is None:
            raise ProtocolError(M("The server's status answer could not be read."))
        return value

    async def _count(self, console: ConsoleSocket, class_name: str, name: str) -> int:
        value = (await self._needed(console, class_name, name)).value
        if not value.isdecimal() or len(value) > 9:
            raise ProtocolError(M("The server's status answer could not be read."))
        return int(value)

    async def _mode(self, console: ConsoleSocket) -> str | None:
        mode = RUNNING.get((await self._needed(console, "UBGameState", "CurrentMode")).value)
        if mode == DEATHMATCH:
            teams = await self._needed(console, "UBGameState", "bIsTeamPlay")
            return TEAMS if teams.value == "True" else DEATHMATCH
        return mode

    async def query(self) -> ServerStatus:
        async with self._console() as console:
            people = await self._needed(console, "UBGameMode", "NumPlayers")
            count = int(people.value) if people.value.isdecimal() else 0
            places = await self._count(console, "UBGameSession", "MaxPlayers")
            mode = await self._mode(console)
            level = await console.value("UBGameState", "Difficulty")
            wave = await console.value("UBGameState", "CurrentWave") if mode in WAVES else None
        running = _map_of(people.path)
        details: dict[str, str] = {}
        if level and (difficulty := shown(level.value)):
            details[M("Difficulty")] = difficulty
        if wave and wave.value.isdecimal() and int(wave.value[:4]) < NO_WAVE:
            details[M("Wave")] = str(int(wave.value[:4]) + 1)
        return ServerStatus(
            name=self.name,  # the server does not tell its own
            players=count,
            max_players=places,
            map=_ref(running) if running else None,
            game_type=mode,
            details=details,
        )

    # --- maps ----------------------------------------------------------------------------

    async def list_maps(self) -> Sequence[MapRef]:
        return [
            MapRef(key, title, mode) for key, (_, title, modes) in STOCK.items() for mode in modes
        ]

    async def change_map(self, target: MapRef) -> None:
        if target.key not in STOCK:
            raise CommandRejectedError(M("The server does not have this map."))
        folder, _, modes = STOCK[target.key]
        if target.game_type and target.game_type not in modes:
            # Asked for anyway, the server loads the map without what the mode needs, or crashes.
            raise CommandRejectedError(M("This map does not have this game type."))
        path = f"/Game/Maps/{folder}/{target.key}"
        async with self._console() as console:
            mode = target.game_type or await self._mode(console)
            if mode not in modes:
                raise CommandRejectedError(M("This map does not have this game type."))
            options = await self._options(console)
            teams_on = any(_option_name(item) == TEAM_OPTION for item in options)
            if mode != DEATHMATCH or not teams_on:
                added = "?TeamPlay" if mode == TEAMS else ""
                await self._travel(console, f"servertravel {path}?Game={CODES[mode]}{added}")
                return
            if await self._count(console, "UBGameMode", "NumPlayers"):
                raise CommandRejectedError(
                    M(
                        "The server cannot switch teams off while people are connected. Change "
                        "to Deathmatch when nobody is, or start the server again."
                    )
                )
            kept = [f"Game={CODES[mode]}"]
            for item in options:
                if _option_name(item) in {TEAM_OPTION, "game", "name"}:
                    continue
                if not OPTION.fullmatch(item):
                    raise CommandRejectedError(
                        M("The server was started with options LANPilot cannot repeat.")
                    )
                kept.append(item)
            await self._travel(console, f"open {path}?{'?'.join(kept)}")

    async def _options(self, console: ConsoleSocket) -> list[str]:
        """The options the map was loaded with, without their question marks."""
        text = (await self._needed(console, "UBGameMode", "OptionsString")).value
        return [item for item in text.split("?") if item]

    @staticmethod
    async def _travel(console: ConsoleSocket, command: str) -> None:
        for line in await console.execute(command):
            if line.startswith("ERROR: The map "):
                raise CommandRejectedError(M("The server does not have this map."))

    async def restart(self, mode: RestartMode) -> None:
        """Load the running map again; the server keeps all options."""
        if mode is not RestartMode.HARD:
            raise UnsupportedError(M("This server can only reload the map."))
        async with self._console() as console:
            running = _map_of((await self._needed(console, "UBGameMode", "NumPlayers")).path)
            if running not in STOCK:
                raise CommandRejectedError(M("The server is loading a map."))
            await self._travel(console, f"servertravel /Game/Maps/{STOCK[running][0]}/{running}")

    # --- players ---------------------------------------------------------------------------

    async def list_players(self) -> Sequence[Player]:
        async with self._console() as console:
            names = {
                item.path: item.value
                for item in await console.values("UBPlayerState", "PlayerNamePrivate")
            }
            if not names:
                return []
            # After a team game, the others still name the teams of then.
            teams = await console.value("UBGameState", "bIsTeamPlay")
            with_teams = teams is not None and teams.value == "True"
            facts = {
                name: {
                    item.path: item.value
                    for item in await console.values("UBPlayerState", name, expected=len(names))
                }
                for name in ("bIsABot", "Scores", "Ping", "Team", "Owner")
            }
        players = []
        for path, name in names.items():
            if facts["Owner"].get(path, "None") == "None":
                continue  # has left, or was a bot of a map with more places
            number = path.rpartition("_")[2]
            bot = facts["bIsABot"].get(path) == "True"
            score = SCORE.match(facts["Scores"].get(path, ""))
            ping = facts["Ping"].get(path, "")
            players.append(
                Player(
                    id=number,
                    name=shown(name) or number,
                    score=int(score[1]) if score else None,
                    # The engine keeps a quarter of the time.
                    ping=int(ping) * 4 if ping.isdecimal() and len(ping) < 4 and not bot else None,
                    team=SIDES.get(facts["Team"].get(path, "")) if with_teams else None,
                    bot=bot,
                    can_kick=False,
                    can_ban=False,
                )
            )
        return players

    # --- console ---------------------------------------------------------------------------

    async def console(self, command: str) -> str:
        line = command.strip()
        async with self._console() as console:
            if ENDS_SERVER.match(line):
                await console.last(line)
                return ""
            return "\n".join(await console.execute(line))

    async def list_commands(self) -> CommandList:
        return CommandList(COMMANDS, complete=False)


def _map_of(path: str) -> str | None:
    match = MAP_PATH.fullmatch(path)
    return match[1] if match and match[1] != BETWEEN_MAPS else None


def _ref(name: str) -> MapRef:
    return MapRef(name, STOCK[name][1] if name in STOCK else None)


def _option_name(item: str) -> str:
    return item.partition("=")[0].strip().lower()


COMMANDS = (
    ConsoleCommand(
        "servertravel",
        M("<map>[?option=value…]"),
        M("Load a map by its full name; options of the map before stay"),
    ),
    ConsoleCommand(
        "open",
        M("<map>[?option=value…]"),
        M("Load a map without the options of the map before; may throw everybody out"),
    ),
    ConsoleCommand("AddBot", M("<number>"), M("Raise the number of bots")),
    ConsoleCommand("RemoveBot", M("<number>"), M("Lower the number of bots")),
    ConsoleCommand(
        "getall", M("<class> <property>"), M("Show a property of all objects of a class")
    ),
    ConsoleCommand("listprops", M("<class> <pattern>"), M("List the properties of a class")),
    ConsoleCommand("quit", "", M("End the server")),
)
