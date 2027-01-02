"""Unreal Tournament 4: status from the beacon and the LAN search, control from inside the game.

The game's remote console ("Rcon") only exists inside the game: a player enters the password
and then has commands. LANPilot does the same as a spectator (``session.Session``). Protocol
facts and how they were measured: docs/games/unreal-tournament-4.md.

* The server has to run with ``-Lan``. Otherwise it wants an Epic account from everybody.
* LANPilot visits the server while it is needed and leaves after a short idle time.
* **A map change within half a minute after a match ends the server**: it then still tries to
  tell Epic the result, and crashes if the match is gone when that fails. LANPilot does not
  change the map during that time, unless the server is configured not to report.
* The server finds a map only by its full path (a short name stops it for seconds), and it
  cannot list them. So the list is the one of the maps that come with the game, and others
  are added by hand with their path. Before every change the server is asked for the map.
* Bots fill the server up, but only during a match; the warm-up has a number of its own. The
  difficulty, time and score limit are options for the next map.
* A player without an account has nothing but a name, so a kick removes everybody of that
  name, and a ban would have no effect.
* Console commands run, but their output stays on the server.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from ipaddress import IPv4Network

from pydantic import Field, SecretStr

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    AuthenticationError,
    BotMode,
    BotOptions,
    BotSettings,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    DiscoveredServer,
    GameAdapter,
    MapRef,
    Player,
    RestartMode,
    ServerStatus,
    ServerUnreachableError,
    UnsupportedError,
)
from lanpilot.core.transports import ue4lan
from lanpilot.games.unreal.commands import UT4_COMMANDS
from lanpilot.games.unreal.common import BOT_LEVELS, MAP_NAME
from lanpilot.games.unreal.limits import (
    CAPTURE_LIMIT,
    SCORE_LIMIT,
    TIME_LIMIT,
    UrlLimit,
    UrlLimits,
    as_url,
)
from lanpilot.games.ut4.maps import GAME_TYPES, PATHS, GameType
from lanpilot.games.ut4.session import Entry, Info, Session, query_info, visit
from lanpilot.i18n import M

LAN_GAME = 1337  # the game's number in the LAN search
LAN_SECONDS = 0.4
PATH_KEY = "path"  # MapRef.extra
MAP_PATH = re.compile(r"/Game(?:/[A-Za-z0-9_\-.\[\]]{1,64}){1,8}")
# A map added by hand: its path, and the game type if it is not the usual one of its prefix.
ENTERED_MAP = re.compile(rf"({MAP_PATH.pattern})(?:\?Game=([A-Za-z]{{1,20}}))?", re.IGNORECASE)
_TIME = UrlLimit(TIME_LIMIT, "TimeLimit")
_SCORE = UrlLimit(SCORE_LIMIT, "GoalScore")
LIMITS = {
    "UTDMGameMode": (_TIME, _SCORE),
    "UTTeamDMGameMode": (_TIME, _SCORE),
    "UTDuelGame": (_TIME, _SCORE),
    "UTShowdownGame": (_TIME, _SCORE),  # of a round; rounds to win
    "UTTeamShowdownGame": (_TIME, _SCORE),
    "UTCTFGameMode": (_TIME, UrlLimit(CAPTURE_LIMIT, "GoalScore")),
}
NEEDS_PASSWORD = 1  # a flag in the answer of the LAN search
MOST_BOTS = 16
IDLE_SECONDS = 20.0  # longer than the polling interval, so an open server page is one visit
# The beacon names the map, but not the game type. LANPilot knows it from its visits; the LAN
# search can be a minute behind.
GAME_TYPE_SECONDS = 90.0
# A map change is over once the beacon names the new map: four seconds of countdown, then
# loading. The action has to end within 15 seconds, so LANPilot does not wait for slow ones.
CHANGE_SECONDS = 11.0
COUNTDOWN_SECONDS = 4.5
LOADING_SECONDS = 60.0
POLL_SECONDS = 0.5
# After a match the server tries for 30 seconds to report the result.
MATCH_OVER = frozenset({"WaitingPostMatch", "MapVoteHappening", "LeavingMap"})
REPORT_SECONDS = 33.0
REPORT_MEMORY_SECONDS = 60.0
WORTH_WAITING_SECONDS = 2.0
WARM_UP = frozenset({"EnteringMap", "WaitingToStart", "PlayerIntro", "CountdownToBegin"})
BOTS_SECONDS = 30.0  # the server removes bots one at a time
MAX_NAME_LENGTH = 100
MAX_COMMAND_LENGTH = 400
# What the server calls the number of every player without an account. A kick compares it with
# the name it is given, and would remove all of them.
NO_ACCOUNT = "invalid"
ACCOUNT = re.compile(r"[0-9a-f]{32}")
# Commands that end the server process, load a map without the checks of change_map(), or run
# another command. The engine reads a command's name up to the first character that is no
# letter or digit, and ``|`` chains commands.
COMMAND_NAME = re.compile(r"[^A-Za-z0-9]*([A-Za-z0-9]*)")
REFUSED_COMMANDS = frozenset(
    {
        "adminmenu",
        "cancel",
        "ce",
        "connect",
        "crash",
        "debug",
        "demoplay",
        "disconnect",
        "exec",
        "exit",
        "ke",
        "localtravel",
        "open",
        "quit",
        "reconnect",
        "restartlevel",
        "servertravel",
        "start",
        "streammap",
        "switchlevel",
        "travel",
    }
)


class Ut4Connection(ConnectionSettings):
    port: int = Field(
        default=7777,
        title=M("Game port"),
        description=M("The server must run with -Lan."),
        ge=1,
        le=65535,
    )
    beacon_port: int = Field(
        default=7787,
        title=M("Beacon port"),
        description=M(
            "For the status. ListenPort in [/Script/OnlineSubsystemUtils.OnlineBeaconHost] of "
            "Engine.ini."
        ),
        ge=1,
        le=65535,
    )
    password: SecretStr = Field(
        title=M("Rcon password"),
        description=M(
            "RconPassword in [/Script/UnrealTournament.UTGameEngine] of Engine.ini. The game "
            "sends it unencrypted."
        ),
    )
    game_password: SecretStr = Field(
        default=SecretStr(""),
        title=M("Password for players"),
        description=M("If the server has one (?ServerPassword= on its command line)."),
    )
    skips_report: bool = Field(
        default=False,
        title=M("The server does not report results"),
        description=M(
            "Choose this if Game.ini has bSkipReportingMatchResults=True in "
            "[/Script/UnrealTournament.UTGameMode], which is recommended. Without it the server "
            "crashes if the map changes within half a minute after a match, and LANPilot waits."
        ),
    )


class Ut4Adapter(UrlLimits, GameAdapter):
    id = "ut4"
    name = "Unreal Tournament 4"
    family = "unreal"
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.MANUAL_MAPS,
            Capability.RESTART_HARD,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.DISCOVER,
            Capability.BOTS,
            Capability.LIMITS,
            Capability.CHAT,
        }
    )
    connection_schema = Ut4Connection
    bot_options = BotOptions(
        modes=(BotMode.FILL,),
        levels=BOT_LEVELS,
        max_count=MOST_BOTS,
        hint=M(
            "The number counts during a match; before it starts, the game uses a number of its "
            "own. A new difficulty takes effect when LANPilot changes the map or reloads the "
            "level."
        ),
    )

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, Ut4Connection)  # noqa: S101 - see base class
        self._settings = connection
        self._session: Session | None = None
        self._refused = False
        self._idle: asyncio.TimerHandle | None = None
        self._leaving: asyncio.Task[None] | None = None
        self._loading_until = 0.0
        self._seen: tuple[str, str, float] | None = None  # map, class of the game type, when
        self._over: tuple[float, float] | None = None  # the match is over: first and last seen
        self._bots: BotSettings | None = None  # as LANPilot set them
        self._bots_until = 0.0  # so long the server may take to follow
        self._level_loaded: str | None = None  # difficulty the running map was loaded with

    # --- status ------------------------------------------------------------------------

    async def query(self) -> ServerStatus:
        info, lan = await asyncio.gather(self._info(), self._lan())
        people = _count(lan.get("UT_PLAYERONLINE"))
        bots = None if people is None else max(0, len(info.players) - people)
        flags = _count(lan.get("UT_SERVERFLAGS"))
        # Until somebody joins, the LAN search can go on describing the map before.
        same_map = str(lan.get("MapName", "")).lower() == info.level.lower()
        told = str(lan.get("GameMode", "")) if same_map else ""
        return ServerStatus(
            name=discovery.clean_text(info.name, MAX_NAME_LENGTH) or "",
            players=len(info.players) if people is None else people,
            max_players=_count(lan.get("UT_MAXPLAYERS")) or 0,
            map=MapRef(info.level) if MAP_NAME.fullmatch(info.level) else None,
            game_type=self._game_type(info.level, told),
            password_protected=None if flags is None else bool(flags & NEEDS_PASSWORD),
            details={M("Bots"): str(bots)} if bots else {},
        )

    async def _info(self) -> Info:
        try:
            info = await query_info(self._settings.host, self._settings.beacon_port)
        except ServerUnreachableError as exc:
            if time.monotonic() < self._loading_until:
                raise ServerUnreachableError(
                    M("The server is loading a map and does not answer meanwhile.")
                ) from exc
            raise
        return info

    async def _lan(self) -> Mapping[str, int | str]:
        found = await ue4lan.ask_one(
            self._settings.host, self._settings.port, LAN_GAME, LAN_SECONDS
        )
        return found.settings if found is not None else {}

    def _game_type(self, level: str, told: str) -> str | None:
        """The game type's name; ``told`` is the class the LAN search names."""
        game_class = told.rpartition(".")[2]
        if self._seen is not None:
            seen_level, seen_class, at = self._seen
            fresh = time.monotonic() - at < GAME_TYPE_SECONDS
            if seen_level.lower() == level.lower() and (fresh or not game_class):
                game_class = seen_class
        return _game_name(game_class)

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        found = []
        for host, server in await ue4lan.search(networks, LAN_GAME, wait):
            game_class = str(server.settings.get("GameMode", ""))
            beacon = _count(server.settings.get("BeaconPort")) or 0
            # The number belongs to nobody, so the class tells whether it is this game.
            if "UnrealTournament" not in game_class or not 0 < server.port < 65536:
                continue
            found.append(
                DiscoveredServer(
                    cls.id,
                    host,
                    port=server.port,
                    name=discovery.clean_text(server.settings.get("UT_SERVERNAME", "")),
                    game_type=_game_name(game_class.rpartition(".")[2]),
                    values={"beacon_port": str(beacon)} if 0 < beacon < 65536 else {},
                )
            )
        return found

    # --- visits ------------------------------------------------------------------------

    @contextlib.asynccontextmanager
    async def _visit(self, *, admin: bool) -> AsyncIterator[Session]:
        """The session with the server, new or still open, and logged in if ``admin``."""
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        if admin and self._refused:
            raise AuthenticationError(
                M("The server refused the Rcon password. Edit the server to enter another one.")
            )
        try:
            if self._session is None or not self._session.alive:
                await self._leave()
                self._session = await visit(
                    self._settings.host,
                    self._settings.port,
                    self._settings.game_password.get_secret_value(),
                )
            self._look(self._session)
            if admin:
                try:
                    await self._session.log_in(self._settings.password.get_secret_value())
                except AuthenticationError:
                    self._refused = True
                    await self._leave()
                    raise
            yield self._session
        finally:
            if self._session is not None:
                self._look(self._session)
                self._idle = asyncio.get_running_loop().call_later(IDLE_SECONDS, self._go)

    def _look(self, session: Session) -> None:
        """Remember what a visit tells: the game type, and whether a match has just ended."""
        now = time.monotonic()
        self._seen = (session.level.rpartition("/")[2], session.game_class, now)
        if session.match_state not in MATCH_OVER:
            self._over = None
        elif self._over is None or now - self._over[1] > REPORT_MEMORY_SECONDS:
            self._over = (now, now)
        else:
            self._over = (self._over[0], now)

    def _go(self) -> None:
        self._idle = None
        session, self._session = self._session, None
        if session is not None:
            self._look(session)
            self._leaving = asyncio.get_running_loop().create_task(session.close())

    async def _leave(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            await session.close()

    async def close(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        if self._leaving is not None:
            await self._leaving
            self._leaving = None
        await self._leave()

    # --- maps --------------------------------------------------------------------------

    async def list_maps(self) -> Sequence[MapRef]:
        # The server is not asked for the list; the visit shows at once whether the version
        # and the password are right.
        async with self._visit(admin=True):
            pass
        return [
            MapRef(name, None, game.name, {PATH_KEY: path})
            for path in PATHS
            for name in (path.rpartition("/")[2],)
            for game in GAME_TYPES.values()
            if name.startswith(f"{game.prefix}-")
        ]

    async def look_up_map(self, key: str) -> MapRef:
        entered = ENTERED_MAP.fullmatch(key.strip())
        if entered is None:
            raise CommandRejectedError(
                M(
                    "Enter the map's path as the server knows it, e.g. /Game/Maps/DM-Example. "
                    "For another game type add it: /Game/Maps/DM-Example?Game=TDM."
                )
            )
        path, alias = entered[1], (entered[2] or "").upper()
        name = path.rpartition("/")[2]
        prefix = name.partition("-")[0].upper()
        game = next(
            (
                item
                for item in GAME_TYPES.values()
                if (item.alias == alias if alias else item.prefix == prefix)
            ),
            None,
        )
        if game is None:
            raise CommandRejectedError(
                M(
                    "LANPilot does not know this game type. Choose one of these: {names}",
                    names=", ".join(item.alias for item in GAME_TYPES.values()),
                )
            )
        async with self._visit(admin=True) as session:
            found = await session.has_map(path)
            # Asking has made it the next map.
            if found and MAP_PATH.fullmatch(session.level):
                await session.has_map(session.level)
        if not found:
            raise CommandRejectedError(M("The server does not have this map."))
        return MapRef(name, None, game.name, {PATH_KEY: path})

    async def change_map(self, target: MapRef) -> None:
        path = target.extra.get(PATH_KEY, "")
        game = next((item for item in GAME_TYPES.values() if item.name == target.game_type), None)
        if not MAP_PATH.fullmatch(path) or game is None:
            raise CommandRejectedError(M("This map or game type cannot be sent to the server."))
        started = time.monotonic()
        async with self._visit(admin=True) as session:
            await self._let_it_report(session)
            if not await session.has_map(path):
                raise CommandRejectedError(M("The server does not have this map."))
            before = session.level
            await session.travel(self._url(path, game))
        await self._await_map(started, before, path, game)

    def _url(self, path: str, game: GameType) -> str:
        """What to load, with bots and limits LANPilot was told to set. The server keeps
        options it is not given, so these stay for the maps after this one."""
        url = f"{path}?Game={game.alias}"
        if self._bots is not None:
            url += f"?BotFill={self._bots.count:d}?Difficulty={self._bots.level}"
        game_class = next(key for key, item in GAME_TYPES.items() if item is game)
        return url + as_url(self._limit_options(game.name, LIMITS.get(game_class, ())))

    async def _let_it_report(self, session: Session) -> None:
        """Do not change the map while the server reports the result of a match."""
        if self._over is None or self._settings.skips_report:
            return
        left = self._over[0] + REPORT_SECONDS - time.monotonic()
        if left > WORTH_WAITING_SECONDS:
            raise CommandRejectedError(
                M(
                    "A match has just ended. The server crashes if the map changes within half "
                    "a minute after that. Try it again in {seconds} seconds.",
                    seconds=int(left) + 1,
                )
            )
        if left > 0:
            await asyncio.sleep(left)

    async def restart(self, mode: RestartMode) -> None:
        if mode is RestartMode.SOFT:
            raise UnsupportedError(M("{game} cannot restart only the round", game=self.name))
        started = time.monotonic()
        async with self._visit(admin=True) as session:
            await self._let_it_report(session)
            before = session.level
            game = GAME_TYPES.get(session.game_class)
            if game is not None and MAP_PATH.fullmatch(session.level):
                await session.travel(self._url(session.level, game))
            else:  # of a mod: the same again, with the options it has
                await session.travel("?Restart")
        await self._await_map(started, before, before, game)

    async def _await_map(
        self, started: float, before: str, path: str, game: GameType | None
    ) -> None:
        """Wait until the server is back with the map at ``path``, as long as the time for an
        action allows. Until the countdown is over the beacon still names the map ``before``;
        while the server loads it does not answer."""
        if self._idle is not None:
            self._idle.cancel()
        self._go()  # without waiting for the goodbye
        old, wanted = (item.rpartition("/")[2].lower() for item in (before, path))
        announced = time.monotonic()
        self._loading_until = announced + LOADING_SECONDS
        self._bots_until = self._loading_until
        self._over = None
        if self._bots is not None and game is not None:
            self._level_loaded = self._bots.level
        was_away = old_map = False
        while time.monotonic() - started < CHANGE_SECONDS:
            try:
                info = await query_info(self._settings.host, self._settings.beacon_port)
            except ServerUnreachableError:
                # A single lost answer during the countdown is not the server loading.
                was_away = was_away or time.monotonic() - announced > COUNTDOWN_SECONDS
                old_map = False
            else:
                if info.level.lower() == wanted and (was_away or old != wanted):
                    self._loading_until = 0.0
                    break
                old_map = True
            await asyncio.sleep(POLL_SECONDS)
        if old_map and not was_away and self._loading_until:
            self._loading_until = 0.0
            raise CommandRejectedError(M("The server announced the change but did not make it."))
        # If it is still loading, the next status tells.
        if game is not None:
            game_class = next(key for key, item in GAME_TYPES.items() if item is game)
            self._seen = (wanted, game_class, time.monotonic())

    # --- players -----------------------------------------------------------------------

    async def list_players(self) -> Sequence[Player]:
        async with self._visit(admin=False) as session:
            entries = await session.entries()
        return [
            _player(number, entry, _can_kick(entry, entries))
            for number, entry in enumerate(entries, 1)
        ]

    async def kick(self, player: Player, reason: str = "") -> None:
        async with self._visit(admin=True) as session:
            entries = await session.entries()
            found = [item for item in entries if not item.bot and _shown_name(item) == player.name]
            if not found:
                raise CommandRejectedError(M("The player has left the server."))
            if len(found) > 1 or not _can_kick(found[0], entries):
                raise CommandRejectedError(
                    M(
                        "The game finds players by name, and a kick with this one would remove "
                        "others, too."
                    )
                )
            if not await session.kick(found[0]):
                raise CommandRejectedError(M("The server did not remove the player."))

    # --- bots --------------------------------------------------------------------------

    async def read_bots(self) -> BotSettings:
        """The visit tells the bots on the server, not up to how many players it fills, and
        nothing tells their difficulty."""
        async with self._visit(admin=False) as session:
            entries = [item for item in await session.entries() if not item.spectator]
            state = session.match_state
        playing = sum(item.bot for item in entries)
        people = len(entries) - playing
        if self._bots is None:
            return BotSettings(len(entries), BotMode.FILL, None)
        count = self._bots.count
        follows = (
            state in WARM_UP
            or time.monotonic() < self._bots_until
            or (playing == 0 if people >= count else len(entries) == count)
        )
        return BotSettings(
            count if follows else len(entries),
            BotMode.FILL,
            self._bots.level,
            pending=self._bots.level != self._level_loaded,
        )

    async def set_bots(self, settings: BotSettings) -> None:
        count = settings.count
        if settings.level not in BOT_LEVELS or not 0 <= count <= MOST_BOTS:
            raise CommandRejectedError(M("These bot settings cannot be sent to the server."))
        async with self._visit(admin=True) as session:
            people = sum(not item.bot and not item.spectator for item in await session.entries())
            # SetBotCount adds the players who are there now, and fills up to that sum.
            more = count - people
            await session.command(f"SetBotCount {more:d}" if more > 0 else "KillBots")
        self._bots = settings
        self._bots_until = time.monotonic() + BOTS_SECONDS

    def forget_bots(self) -> None:
        self._bots = None

    # --- limits and chat ---------------------------------------------------------------

    async def _url_limits(self) -> tuple[str, Sequence[UrlLimit], Mapping[str, int | None]]:
        info = await self._info()
        async with self._visit(admin=False) as session:
            game_class = session.game_class
        score = _count(info.rules.get("Goal Score"))
        minutes = _count(info.rules.get("Time Limit"))
        if game_class == "UTCTFGameMode" and minutes is not None:
            minutes = minutes * 2 // 60  # the server tells the seconds of one half
        return (
            _game_name(game_class) or "",
            LIMITS.get(game_class, ()),
            {TIME_LIMIT.key: minutes, SCORE_LIMIT.key: score},
        )

    async def say(self, message: str) -> None:
        async with self._visit(admin=True) as session:
            await session.message(message)

    # --- console -----------------------------------------------------------------------

    async def list_commands(self) -> CommandList:
        return UT4_COMMANDS

    async def console(self, command: str) -> str:
        if (
            not command.strip()
            or len(command) > MAX_COMMAND_LENGTH
            or not all(ch.isprintable() for ch in command)
        ):
            raise CommandRejectedError(
                M("The command is empty, too long or contains a line break.")
            )
        for part in command.split("|"):
            match = COMMAND_NAME.match(part)
            name = match.group(1).lower() if match else ""
            if name in REFUSED_COMMANDS:
                raise CommandRejectedError(
                    M(
                        "LANPilot does not send {command}: it can end the server. Change the map "
                        "on the server page.",
                        command=name,
                    )
                )
        async with self._visit(admin=True) as session:
            messages = await session.command(command)
        if messages:
            return "\n".join(messages)
        return M("The command was sent. Unreal Tournament 4 keeps the output to itself.")


def _count(value: object) -> int | None:
    """A number from the server that can be one of players or minutes."""
    if isinstance(value, str) and re.fullmatch(r"\d{1,6}", value):
        value = int(value)
    return value if isinstance(value, int) and 0 <= value < 1_000_000 else None


def _game_name(game_class: str) -> str | None:
    known = GAME_TYPES.get(game_class)
    return known.name if known else discovery.clean_text(game_class, MAX_NAME_LENGTH)


def _shown_name(entry: Entry) -> str:
    return discovery.clean_text(entry.name) or "(no name)"


def _can_kick(entry: Entry, entries: Sequence[Entry]) -> bool:
    """The server removes everybody whose name or account number is the one it gets."""
    name = entry.name.lower()
    if entry.bot or name in (NO_ACCOUNT, "lanpilot") or ACCOUNT.fullmatch(name):
        return False
    return sum(not item.bot and item.name.lower() == name for item in entries) == 1


def _player(number: int, entry: Entry, can_kick: bool) -> Player:
    return Player(
        # Of its own only if the name is; the number changes when others leave.
        id=f"name:{entry.name}" if can_kick else f"{number}:{entry.name}",
        name=_shown_name(entry),
        score=int(entry.score) if abs(entry.score) < 1e9 else None,
        # Not sent while it is 0, as it is for most people on a LAN.
        ping=None if entry.bot else entry.ping or 0,
        team="Spectator" if entry.spectator else None,
        bot=entry.bot,
        can_kick=can_kick,
        can_ban=False,
    )
