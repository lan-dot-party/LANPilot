"""The Wolfenstein games: Return to Castle Wolfenstein (iortcw), Wolfenstein: Enemy Territory
(2.60b) and its open successor ET: Legacy.

What differs from Quake 3 (facts: docs/games/quake3.md, "Wolfenstein"):

* **Every map sets its own time limit**, again with every restart of the match and when the
  warmup ends. ``g_userTimeLimit`` replaces it. LANPilot sets both, so that the limit counts at
  once and stays. In Stopwatch ``timelimit`` holds the time of the first round while the second
  one runs, so LANPilot leaves it alone there.
* **A campaign** (Enemy Territory) starts only with its first map, and only if game type and map
  change in the same moment: a moment later the game finds that the map that still runs is no
  such map and takes the game type back. LANPilot therefore stores both commands in a variable
  and runs that. While a campaign runs, ``nextcampaign`` takes the place of ``nextmap``.
* ET: Legacy comes with **Omni-bot**. It fills the server up to ``bot maxbots`` players and prints
  its answers only to the server's own console, so LANPilot notes in a variable of its own what
  it has set.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Iterable, Mapping
from typing import ClassVar

from lanpilot.core.adapters import (
    BotMode,
    BotOptions,
    BotSettings,
    Capability,
    CommandRejectedError,
    LimitField,
    MapRef,
    RestartMode,
    ServerUnreachableError,
)
from lanpilot.games.quake3.common import (
    GAME_TYPE_KEY,
    LEVEL_LOAD_SECONDS,
    MAP_NAME,
    IpBanAdapter,
    NextMapRotation,
    cvar_value,
    directory_maps,
)
from lanpilot.i18n import M

TIME_LIMIT = LimitField("timelimit", M("Time limit"), M("minutes"), least=1)
# The game takes less than three minutes for three.
ROUND_TIME_LIMIT = LimitField("timelimit", M("Time limit per round"), M("minutes"), least=3)
USER_TIME_LIMIT = "g_userTimeLimit"
MAP_VARIABLE, BOT_VARIABLE = "lanpilot_map", "lanpilot_bots"
BOT_NOTE = re.compile(r"(?P<count>[0-9]{1,3}) (?P<level>[0-9])")


class WolfensteinAdapter(NextMapRotation, IpBanAdapter):
    """What the three games share. Not registered itself."""

    capabilities = NextMapRotation.capabilities | IpBanAdapter.capabilities
    #: The game type in which the second round has the time of the first one as its limit.
    stopwatch: ClassVar[str]

    def __init__(self, connection: object) -> None:
        super().__init__(connection)  # type: ignore[arg-type]
        self._kept_times: dict[str, int] = {}  # game type code -> minutes, set by an operator

    async def _reported_maps(self) -> list[str]:
        return directory_maps(await self._execute("dir maps bsp"))

    # --- the time limit ----------------------------------------------------------------

    def _limit_fields(self, code: str) -> dict[str, LimitField]:
        return {"timelimit": TIME_LIMIT}

    async def _limit_values(
        self, cvars: Iterable[str], info: Mapping[str, str]
    ) -> dict[str, str | None]:
        user = cvar_value(await self._execute(USER_TIME_LIMIT), USER_TIME_LIMIT)
        if user is not None and user.strip() not in ("", "0"):
            return {"timelimit": user}
        return {"timelimit": info.get("timelimit")}

    async def set_limits(self, values: Mapping[str, int]) -> None:
        code = (await self._running()).get("g_gametype", "").lower()
        fields = self._limit_fields(code) if code in self.game_types else {}
        if not values.keys() <= fields.keys():
            raise CommandRejectedError(M("These limits cannot be sent to the server."))
        for minutes in values.values():
            await self._execute(f"{USER_TIME_LIMIT} {minutes:d}")
            if code != self.stopwatch:
                await self._execute(f"timelimit {minutes:d}")

    def keep_limits(self, kept: Mapping[str, Mapping[str, int]]) -> None:
        codes = {name: code for code, name in self.game_types.items()}
        self._kept_times = {
            codes[name]: values["timelimit"]
            for name, values in kept.items()
            if name in codes and "timelimit" in values
        }

    def _time_command(self, code: str | None) -> str:
        """``g_userTimeLimit`` counts for all game types: the one that comes gets its own time,
        or the one of the map. Empty while no operator has set any."""
        if not self._kept_times or code is None:
            return ""
        return f"{USER_TIME_LIMIT} {self._kept_times.get(code, 0):d}"

    def _before_next(self, code: str | None) -> str:
        command = self._time_command(code)
        return f"{command}; " if command else ""

    async def change_map(self, target: MapRef) -> None:
        code = target.extra.get(GAME_TYPE_KEY)
        command = self._time_command(code if code in self.game_types else None)
        if command and MAP_NAME.fullmatch(target.key):
            await self._execute(command)
        await super().change_map(target)


class CastleWolfensteinAdapter(WolfensteinAdapter):
    id = "rtcw"
    name = "Return to Castle Wolfenstein"
    game_types: ClassVar[Mapping[str, str]] = {
        "5": "Objective",
        "6": "Stopwatch",
        "7": "Checkpoint",
    }
    stopwatch = "6"
    config_folder = "main"
    rcon_burst = 6
    rcon_interval_seconds = 1.1
    # From the game's arena scripts. The server loads other combinations, too, and goes on as
    # Objective when the warmup is over.
    map_game_types: ClassVar[Mapping[str, str]] = {
        "mp_beach": "5 6",
        "mp_castle": "5 6",
        "mp_chateau": "5 6",
        "mp_depot": "5 7",
        "mp_destruction": "7",
        "mp_keep": "5 6",
        "mp_rocket": "5 6",
        "mp_tram": "5 6",
        "mp_trenchtoast": "7",
    }
    # The chapters of the single-player game, which come with the same archives.
    unplayable_maps = re.compile(
        r"(?:assault|baseout|boss[12]|castle|chateau|church|crypt[12]|cutscene\d+|dam|dark|dig|end"
        r"|escape[12]|factory|forest|norway|rocket|sfm|swf|trainyard|tram|village[12]|xlabs)"
    )

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        return info.get("version", "").lower().startswith(("iortcw ", "wolf ", "rtcw "))


class EnemyTerritoryAdapter(WolfensteinAdapter):
    id = "et"
    name = "Wolfenstein: Enemy Territory"
    # Under the names of the game's own menu.
    game_types: ClassVar[Mapping[str, str]] = {
        "2": "Single-Map Objective",
        "3": "Stopwatch",
        "4": "Campaign",
        "5": "Last Man Standing",
    }
    stopwatch = "3"
    campaign: ClassVar[str] = "4"
    #: Game types that choose the next map themselves.
    own_order: ClassVar[frozenset[str]] = frozenset({"4"})
    last_man_standing: ClassVar[str] = "5"
    config_folder = "etmain"
    # The stock campaigns begin with Siwa Oasis and Würzburg Radar.
    map_game_types: ClassVar[Mapping[str, str]] = dict.fromkeys(
        ("battery", "fueldump", "goldrush", "railgun"), "2 3 5 6"
    )
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "et"}
    rotation_hint = M(
        "While a campaign runs, its maps follow each other; the list goes on when it is over."
    )

    def _limit_fields(self, code: str) -> dict[str, LimitField]:
        return {"timelimit": ROUND_TIME_LIMIT if code == self.last_man_standing else TIME_LIMIT}

    @classmethod
    def in_rotation(cls, item: MapRef) -> bool:
        return item.game_type not in {cls.game_types[code] for code in cls.own_order}

    async def _next_variable(self) -> str:
        running = (await self._running()).get("g_gametype")
        return "nextcampaign" if running == self.campaign else "nextmap"

    async def change_map(self, target: MapRef) -> None:
        if target.extra.get(GAME_TYPE_KEY) != self.campaign:
            await super().change_map(target)
            return
        # The command runs a moment later and answers nothing, so the map is looked up before.
        if not MAP_NAME.fullmatch(target.key):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        known = {name.lower() for name in await self._reported_maps()}
        if target.key.lower() not in known:
            raise CommandRejectedError(M("The server does not have the map {key}.", key=target.key))
        commands = f"{self._before_next(self.campaign)}g_gametype {self.campaign}; map {target.key}"
        await self._execute(f'set {MAP_VARIABLE} "{commands}"')
        await self._execute(f"vstr {MAP_VARIABLE}")
        running = await self._after_load(target.key)
        self._check_game_type(running.get("g_gametype", ""), self.campaign, target.key)

    async def _after_load(self, name: str) -> Mapping[str, str]:
        deadline = time.monotonic() + LEVEL_LOAD_SECONDS
        while True:
            await asyncio.sleep(0.5)
            try:
                running = await self._running()
            except ServerUnreachableError:  # it answers nothing while it loads
                running = {}
            if running.get("mapname", "").lower() == name.lower():
                return running
            if time.monotonic() > deadline:
                raise CommandRejectedError(M("The server did not load the map {key}.", key=name))

    async def restart(self, mode: RestartMode) -> None:
        running = await self._running() if mode is RestartMode.HARD else {}
        if running.get("g_gametype") == self.campaign:
            # Loading the map again would end the campaign, unless it is its first one.
            await self._execute("map_restart", loads_level=True)
            return
        await super().restart(mode)

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        return re.match(r"ET \d", info.get("version", "")) is not None


class ETLegacyAdapter(EnemyTerritoryAdapter):
    id = "etlegacy"
    name = "ET: Legacy"
    game_types: ClassVar[Mapping[str, str]] = {
        **EnemyTerritoryAdapter.game_types,
        "6": "Map Voting",
    }
    own_order = EnemyTerritoryAdapter.own_order | {"6"}
    rcon_burst = 6
    rcon_interval_seconds = 1.1
    capabilities = EnemyTerritoryAdapter.capabilities | {Capability.BOTS}
    rotation_hint = M(
        "While a campaign runs, its maps follow each other; the list goes on when it is over. In "
        "the game type Map Voting the players choose the next map, and the list does not count."
    )
    bot_options = BotOptions(
        modes=(BotMode.FILL,),
        levels={
            "1": M("1 (easiest)"),
            "2": "2",
            "3": "3",
            "4": M("4 (normal)"),
            "5": "5",
            "6": M("6 (hardest)"),
        },
        max_count=63,
        hint=M(
            "The bots are Omni-bots, which come with ET: Legacy but have to be switched on when "
            "the server starts (omnibot_enable 1). Omni-bot saves the number and the difficulty in "
            "its own configuration."
        ),
    )

    async def read_bots(self) -> BotSettings:
        note = cvar_value(await self._execute(BOT_VARIABLE), BOT_VARIABLE)
        found = BOT_NOTE.fullmatch(note or "")
        if found and found["level"] in self.bot_options.levels:
            return BotSettings(int(found["count"]), BotMode.FILL, found["level"])
        # The server has been started since, or LANPilot has never set any.
        bots = sum(entry.address.lower() == "bot" for entry in await self._entries())
        return BotSettings(bots, BotMode.FILL, None)

    async def set_bots(self, settings: BotSettings) -> None:
        if settings.level not in self.bot_options.levels:
            raise CommandRejectedError(M("These bot settings cannot be sent to the server."))
        if settings.count and await self._cvar("omnibot_enable") != "1":
            raise CommandRejectedError(M("The server was started without bots (omnibot_enable 0)."))
        before = await self.read_bots()
        await self._execute(f"bot difficulty {settings.level}")
        await self._execute("bot minbots -1")  # so that bots leave when people join
        await self._execute(f"bot maxbots {settings.count:d}")
        if before.level != settings.level or not settings.count:
            await self._execute("bot kickall")  # the ones that play keep their skill
        await self._execute(f'set {BOT_VARIABLE} "{settings.count:d} {settings.level}"')

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        return info.get("version", "").lower().startswith("et legacy")
