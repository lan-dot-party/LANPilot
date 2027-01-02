"""Arma Reforger. Facts and how they were measured: docs/games/arma.md. What to know:

* What other games call a map is a **scenario**: a place with its rules. ``#missions`` lists them,
  and ``#reload <name>`` loads one, if the name is written in **lower case**.
* The Steam query answers without a password, but for as long as the server runs it names the
  scenario it **started** with. LANPilot shows the one it loaded itself, until the server is
  started again; the query's game port, a new one with every start, tells when that happens.
* A command that works may have no output; one that the server cannot run now says ``error``.
* There is no command for a message to the players.
"""

from __future__ import annotations

import contextlib
import re
import time
from collections.abc import Mapping, Sequence
from ipaddress import IPv4Network

from pydantic import Field, SecretStr

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    AdapterError,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
    DiscoveredServer,
    GameAdapter,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    ServerStatus,
)
from lanpilot.core.adapters.base import answer_lines
from lanpilot.core.transports import a2s
from lanpilot.core.transports.a2s import ServerInfo
from lanpilot.core.transports.battleye import BattlEyeRcon
from lanpilot.games.common import A2S_ANSWERS, QUERY_TIMEOUT_SECONDS, clean_reason, shown
from lanpilot.i18n import M

QUERY_PORT = 17777
RCON_PORT = 19999
# "{ECC61978EDCC2B5A}Missions/23_Campaign.conf": the number of the file, and where it is.
SCENARIO = re.compile(r"\{[0-9A-F]{16}\}[A-Za-z0-9_./ -]{1,160}\.conf")
PLAYER_LINE = re.compile(r"(\d{1,6}) ; ([^;]{0,80}) ; (.*)")
PLAYERS_HEAD = "Players on server:"
FOUND = re.compile(r"Found (\d{1,6}) mission")
ENDS_SERVER = re.compile(r"#\s*shutdown(?![a-z0-9_])", re.IGNORECASE)
CONSOLE_PAUSE_SECONDS = 60.0
# A ban is entered at an online service, which takes about half a second.
LATE_SECONDS = 8.0
MOD_NAMES = ("ArmaReforger", "RallyDLC")

CONFLICT, HQ, MASTER = "Conflict", "Conflict: HQ Commander", "Game Master"
CAPTURE, COMBAT, RALLY, SCENARIO_TYPE = "Capture & Hold", "Combat Ops", "Rally", "Scenario"
# What a server without mods lists: the file's name in lower case -> the text the Steam query has
# for it, title and kind. Every one was loaded on a real server.
STOCK: Mapping[str, tuple[str, str, str]] = {
    "21_gm_eden": ("#AR-Editor_Mission_GM_Eden_Name", "Everon", MASTER),
    "22_gm_arland": ("#AR-Editor_Mission_GM_Arland_Name", "Arland", MASTER),
    "27_gm_cain": ("#AR-Editor_Mission_GM_Kolguyev_Name", "Kolguyev", MASTER),
    "23_campaign": ("#AR-Campaign_ScenarioName_Everon", "Everon", CONFLICT),
    "23_campaign_arland": ("#AR-MainMenu_ConflictArland_Name", "Arland", CONFLICT),
    "23_campaign_montignac": (
        "#AR-Campaign_SmallScenarioName_Montignac",
        "Montignac",
        CONFLICT,
    ),
    "23_campaign_northcentral": (
        "#AR-Campaign_SmallScenarioName_NorthCentral",
        "Northern Everon",
        CONFLICT,
    ),
    "23_campaign_swcoast": (
        "#AR-Campaign_SmallScenarioName_SWCoast",
        "Southern Everon",
        CONFLICT,
    ),
    "23_campaign_western": (
        "#AR-Campaign_SmallScenarioName_WestCoast",
        "Western Everon",
        CONFLICT,
    ),
    "23_campaign_hqc_everon": ("#AR-Campaign_HQC_ScenarioName_Everon", "Everon", HQ),
    "23_campaign_hqc_arland": ("#AR-Campaign_HQC_ScenarioName_Arland", "Arland", HQ),
    "23_campaign_hqc_cain": ("#AR-Campaign_HQC_ScenarioName_Cain", "Kolguyev", HQ),
    "24_combatops": ("#AR-CombatScenarioArland_Name", "Arland", COMBAT),
    "26_combatopseveron": ("#AR-CombatScenarioEveron_Name", "Everon", COMBAT),
    "combatopscain": ("#AR-COK_Name", "Kolguyev", COMBAT),
    "cah_briars_coast": ("#AR-CAH-Scenario_Name_The_Briars", "Briars", CAPTURE),
    "cah_castle": ("#AR-CAH-Scenario_Name_Montfort_Castle", "Montfort Castle", CAPTURE),
    "cah_concrete_plant": ("#AR-CAH-Scenario_Name_Concrete_Plant", "Concrete Plant", CAPTURE),
    "cah_factory": ("#AR-CAH-Scenario_Name_Almara_Factory", "Almara Factory", CAPTURE),
    "cah_forest": ("#AR-CAH-Scenario_Name_Simons_Wood", "Simon's Wood", CAPTURE),
    "cah_lemoule": ("#AR-CAH-Scenario_Name_Le_Moule", "Le Moule", CAPTURE),
    "cah_military_base": ("#AR-CAH-Scenario_Name_Camp_Blake", "Camp Blake", CAPTURE),
    "cah_morton": ("#AR-CAH-Scenario_Name_Morton", "Morton", CAPTURE),
    "rallyairport": ("#AR-RallyDLC-ScenarioName_AirportRun", "Airport Run (Arland)", RALLY),
    "rallylighthouse": (
        "#AR-RallyDLC-ScenarioName_ArlandLighthouse",
        "Lighthouse Race (Arland)",
        RALLY,
    ),
    "rallycaincoasttocoast": (
        "#AR-RallyDLC-ScenarioName_CoastToCoast",
        "Coast to Coast (Kolguyev)",
        RALLY,
    ),
    "rallycainmineralydescent": (
        "#AR-RallyDLC-ScenarioName_MineralyDescent",
        "Mineraly Descent (Kolguyev)",
        RALLY,
    ),
    "rallymontford": (
        "#AR-RallyDLC-ScenarioName_SouthernSerpentines",
        "Southern Serpentines (Everon)",
        RALLY,
    ),
    "rallynorthernforest": (
        "#AR-RallyDLC-ScenarioName_NorthernForest",
        "Northern Forest (Everon)",
        RALLY,
    ),
    "scenario01_intro": ("#AR-KS01_Name_Medium", "Omega 01: Over The Hills And Far Away", "Omega"),
    "scenario02_steal": ("#AR-KS02_Name_Medium", "Omega 02: Radio Check", "Omega"),
    "scenario03_villa": ("#AR-KS03_Name_Medium", "Omega 03: Light In The Dark", "Omega"),
    "scenario04_sabotage": ("#AR-KS04_Name_Medium", "Omega 04: Red Silence", "Omega"),
    "scenario05_hill": ("#AR-KS05_Name_Medium", "Omega 05: Cliffhanger", "Omega"),
    "sp01_reginav2": ("#AR-SP01_Name", "Elimination", SCENARIO_TYPE),
    "sp02_airsupport": ("#AR-SP02_Name", "Air Support", SCENARIO_TYPE),
    "tutorial": ("#AR-Tutorial_Name", "Training", SCENARIO_TYPE),
}
BY_QUERY = {text: (stem, title, kind) for stem, (text, title, kind) in STOCK.items()}


def stem_of(key: str) -> str:
    return key.rpartition("/")[2].removesuffix(".conf").lower()


def map_ref(key: str) -> MapRef:
    """A scenario by its file, also one that comes with a mod."""
    stem = stem_of(key)
    if stem in STOCK and "}Missions/" in key:
        _, title, kind = STOCK[stem]
        return MapRef(key, title, kind)
    return MapRef(key, stem.replace("_", " ") or None)


def parse_missions(answer: str) -> list[MapRef]:
    lines = answer_lines(answer)
    if FOUND.match(lines[0]) is None:
        raise ProtocolError(M("The server's list of scenarios could not be read."))
    keys = dict.fromkeys(line.strip() for line in lines[1:])
    return [map_ref(key) for key in keys if SCENARIO.fullmatch(key)]


def parse_players(answer: str) -> list[Player]:
    """``<number> ; <identity> ; <name>`` per line; the form is taken from the server's program."""
    lines = answer_lines(answer)
    if not lines[0].startswith(PLAYERS_HEAD):
        raise ProtocolError(M("The server's list of players could not be read."))
    players: dict[str, Player] = {}
    for line in lines[1:]:
        found = PLAYER_LINE.fullmatch(line)
        if found is None:
            if line.strip():
                raise ProtocolError(M("The server's list of players could not be read."))
            continue
        name = discovery.clean_text(found[3].strip()) or shown(found[2], found[1])
        # A number twice would mean that a name forged a line: then neither can be removed.
        safe = found[1] not in players and int(found[1]) > 0
        if not safe and found[1] in players:
            first = players[found[1]]
            players[found[1]] = Player(first.id, first.name, can_kick=False, can_ban=False)
        key = found[1] if safe else f"?{len(players)}"
        players[key] = Player(id=key, name=name, can_kick=safe, can_ban=safe)
    return list(players.values())


class ReforgerConnection(ConnectionSettings):
    port: int = Field(
        default=QUERY_PORT,
        title=M("Query port"),
        description=M("The value of port under a2s in the server's JSON file."),
        ge=1,
        le=65535,
    )
    rcon_port: int = Field(
        default=RCON_PORT,
        title=M("RCON port"),
        description=M("The value of port under rcon in the server's JSON file (UDP)."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"),
        description=M(
            "The value of password under rcon in the server's JSON file, where permission has to "
            "be admin."
        ),
        min_length=3,
    )


class ReforgerAdapter(GameAdapter):
    id = "reforger"
    name = "Arma Reforger"
    family = "arma"
    connection_schema = ReforgerConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_HARD,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.BAN,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.DISCOVER,
        }
    )

    def __init__(self, connection: ConnectionSettings) -> None:
        assert isinstance(connection, ReforgerConnection)  # noqa: S101 - see base class
        super().__init__(connection)
        self._settings = connection
        self._rcon = BattlEyeRcon(
            connection.host, connection.rcon_port, connection.rcon_password.get_secret_value()
        )
        # The game port of the query when LANPilot loaded a scenario, and which one it was.
        self._loaded: tuple[int | None, MapRef] | None = None
        self._files: dict[str, MapRef] = {}  # by the file's name in lower case
        self._list_from = 0.0

    async def close(self) -> None:
        await self._rcon.close()

    # --- status ------------------------------------------------------------------------

    async def _query(self) -> ServerInfo:
        return await a2s.query_info(self._settings.host, self._settings.port, QUERY_TIMEOUT_SECONDS)

    async def _running(self, info: ServerInfo) -> MapRef:
        if self._loaded is not None:
            port, item = self._loaded
            if port == info.port:
                return item
            self._loaded = None
        known = BY_QUERY.get(info.map)
        if known is None:
            title = shown(info.map, "?")
            return MapRef(title, title)
        stem, title, kind = known
        # The query has only the title, a restart needs the file.
        if stem not in self._files and time.monotonic() >= self._list_from:
            self._list_from = time.monotonic() + CONSOLE_PAUSE_SECONDS
            with contextlib.suppress(AdapterError):
                await self.list_maps()
        return self._files.get(stem) or MapRef(stem, title, kind)

    async def query(self) -> ServerStatus:
        info = await self._query()
        running = await self._running(info)
        return ServerStatus(
            name=shown(info.name, self.name),
            players=info.players,
            max_players=info.max_players,
            map=running,
            game_type=running.game_type,
            details={M("Version"): shown(info.version)} if info.version else {},
        )

    # --- scenarios ---------------------------------------------------------------------

    async def list_maps(self) -> Sequence[MapRef]:
        found = parse_missions(await self._rcon.execute("#missions"))
        self._files = {stem_of(item.key): item for item in found if "}Missions/" in item.key}
        return found

    async def change_map(self, target: MapRef) -> None:
        if not SCENARIO.fullmatch(target.key):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        port = (await self._query()).port
        # The server compares with names in lower case, but does not turn this one into it.
        await self._do(f"#reload {target.key.lower()}")
        self._loaded = (port, map_ref(target.key))

    async def restart(self, mode: RestartMode) -> None:
        if mode is not RestartMode.HARD:
            await super().restart(mode)
        await self._do("#restart")

    async def _do(self, command: str) -> None:
        """A command that says nothing when it works."""
        answer = (await self._rcon.execute(command)).strip()
        if answer.startswith("error"):
            raise CommandRejectedError(
                M("The server refuses this now. While it loads a scenario it takes no other one.")
            )
        if answer:
            raise CommandRejectedError(
                M("The server refused the command: {answer}", answer=shown(answer))
            )

    # --- players -----------------------------------------------------------------------

    async def list_players(self) -> Sequence[Player]:
        return parse_players(await self._rcon.execute("#players"))

    async def kick(self, player: Player, reason: str = "") -> None:
        # The command takes no reason.
        await self._remove(player, "#kick", "", "kicked!")

    async def ban(self, player: Player, reason: str = "") -> None:
        why = clean_reason(reason, '"') or "LANPilot"
        await self._remove(player, "#ban create", f" 0 {why}", "banned!")

    async def _remove(self, player: Player, command: str, rest: str, done: str) -> None:
        if not re.fullmatch(r"[1-9]\d{0,5}", player.id):
            raise CommandRejectedError(M("This player cannot be removed over RCON."))
        # The numbers are given again: look who has this one now.
        now = {item.id: item for item in await self.list_players()}
        found = now.get(player.id)
        if found is None or found.name != player.name:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))
        if not found.can_kick:
            raise CommandRejectedError(M("This player cannot be removed over RCON."))
        answer = await self._rcon.execute(f"{command} {player.id}{rest}", late_seconds=LATE_SECONDS)
        if not answer.rstrip().endswith(done):
            raise CommandRejectedError(
                M("The server refused the command: {answer}", answer=shown(answer, "?"))
            )

    # --- console -----------------------------------------------------------------------

    async def console(self, command: str) -> str:
        text = "#" + command.strip().lstrip("# ")
        if ENDS_SERVER.match(text):
            raise CommandRejectedError(M("LANPilot does not end this server from the console."))
        late = LATE_SECONDS if text.startswith("#ban ") else 0.0
        return await self._rcon.execute(text, late_seconds=late)

    async def list_commands(self) -> CommandList:
        return COMMANDS

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        """The query names no game: its folder is empty and its app number 0."""
        replies = await discovery.broadcast(networks, [(a2s.QUERY, QUERY_PORT)], wait)
        senders = {(item.host, item.port) for item in replies if item.data.startswith(A2S_ANSWERS)}

        async def look(host: str, port: int) -> DiscoveredServer | None:
            info = await a2s.query_info(host, port, QUERY_TIMEOUT_SECONDS)
            if info.folder or not (info.map.startswith("#AR-") or info.game in MOD_NAMES):
                return None
            return DiscoveredServer(cls.id, host, port, name=discovery.clean_text(info.name))

        return await discovery.gather_found(look(host, port) for host, port in sorted(senders))


COMMANDS = CommandList(
    (
        ConsoleCommand("players", description=M("Who is online")),
        ConsoleCommand("kick", M("<player number>"), M("Remove a player from the server")),
        ConsoleCommand(
            "ban",
            M(
                "create <player number> <seconds, 0 for ever> <reason>, remove <identity> or "
                "list <page>"
            ),
            M("Ban a player, lift a ban, or see who is banned"),
        ),
        ConsoleCommand("missions", M("<part of the name>"), M("The scenarios of the server")),
        ConsoleCommand("reload", M("<name in lower case>"), M("Load a scenario")),
        ConsoleCommand("restart", description=M("Start the scenario again")),
    ),
    complete=False,
)
