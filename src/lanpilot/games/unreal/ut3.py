"""Unreal Tournament 3 (Unreal Engine 3): status and control over Epic's WebAdmin.

UT3's query is the LAN beacon on UDP 14001, which answers only queries sent from that port;
it cannot be used from the machine that runs the server and needs that port free elsewhere.
The status is therefore read from the WebAdmin as well, so it needs the password (as on
TrackMania Forever). Protocol facts and how they were measured:
docs/games/unreal-tournament.md.

The WebAdmin must allow HTTP authentication (``bHttpAuth=true`` in ``[WebAdmin.WebAdmin]``);
otherwise it only offers its login form.

Players: the status page's scoreboard lists everyone with score and a bot flag; the player
page (``current/players``) lists only human players, each with a form that names the player
by a key (player id, unique id and join time) and an action. A ban (by IP address) also
kicks; bots cannot be removed there.

Bots fill the server up to ``DesiredPlayerCount`` players. The WebAdmin's console prints that
number and the difficulty (``getall``) and changes the number (``AddBots``, ``KillBots``). The
difficulty belongs to the level, so LANPilot adds it to the options of the next map it loads.
Bots travel along to that map with the difficulty they had, so for another one LANPilot sends
them away first; the new level brings others.

The console (``/console``) answers on the same page, unless ``bConsoleEnabled=false`` in
``[WebAdmin.WebAdmin]`` switched it off (then the page does not exist).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from ipaddress import IPv4Network
from typing import ClassVar

from pydantic import Field, SecretStr

from lanpilot.core.adapters import (
    BotMode,
    BotOptions,
    BotSettings,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    DiscoveredServer,
    MapRef,
    Player,
    ProtocolError,
    Rotation,
    RotationFile,
    RotationScope,
    RotationStorage,
    ServerStatus,
)
from lanpilot.core.transports.uweb import (
    Page,
    UWebAdmin,
    table,
)
from lanpilot.games.unreal.commands import UT3_COMMANDS
from lanpilot.games.unreal.common import (
    BOT_LEVELS,
    GAME_CLASS,
    MAP_NAME,
    MAX_NAME_LENGTH,
    bot_level,
    one_command,
    parse_count,
    split_options,
)
from lanpilot.games.unreal.discovery import discover_ut3
from lanpilot.games.unreal.limits import (
    CAPTURE_LIMIT,
    FRAG_LIMIT,
    SCORE_LIMIT,
    TIME_LIMIT,
    UrlLimit,
    UrlLimits,
    as_url,
)
from lanpilot.games.unreal.ue3admin import ROOT, Ue3WebAdmin, team_of
from lanpilot.i18n import M

# "DM-Deck (Deck)" -> title "Deck"; "WAR-Avalanche?LinkSetup=Alt (Avalanche Two Fronts)".
_TITLE = re.compile(r".*\(([^()]{1,100})\)\s*")
PLAYERS = re.compile(r"(\d{1,4})\s*\((\d{1,4})\)")
BOT_URL_OPTIONS = re.compile(r"\?(?:NumPlay|Difficulty)=[^?]*", re.IGNORECASE)
LIMIT_URL_OPTIONS = re.compile(r"\?(?:TimeLimit|GoalScore)=[^?]*", re.IGNORECASE)
_TIME = UrlLimit(TIME_LIMIT, "TimeLimit")
_FRAGS = UrlLimit(FRAG_LIMIT, "GoalScore")
_CAPTURES = UrlLimit(CAPTURE_LIMIT, "GoalScore")
_SCORE = UrlLimit(SCORE_LIMIT, "GoalScore")
# The limits of each game type, by its class without the package.
URL_LIMITS: Mapping[str, tuple[UrlLimit, ...]] = {
    "UTDeathmatch": (_TIME, _FRAGS),
    "UTDuelGame": (_TIME, _FRAGS),
    "UTTeamGame": (_TIME, _SCORE),
    "UTCTFGame_Content": (_TIME, _CAPTURES),
    "UTVehicleCTFGame_Content": (_TIME, _CAPTURES),
    "UTOnslaughtGame_Content": (_TIME, _SCORE),
}
# "(GameClassName="UTDeathmatch",Maps=("DM-Arsenal","DM-Deck"))" in GameSpecificMapCycles.
MAP_CYCLE = re.compile(r'\(GameClassName="([A-Za-z0-9_]{1,64})",Maps=\(([^()]*)\)\)')
MOST_PLAYERS = 32  # the game's limit for NumPlay
BOTS_AT_ONCE = 9  # AddBots brings no more; the next one goes on


class UT3Connection(ConnectionSettings):
    port: int = Field(
        default=8075,
        title=M("WebAdmin port"),
        description=M("ListenPort in [IpDrv.WebServer] of UTWeb.ini (the game's default is 8080)."),
        ge=1,
        le=65535,
    )
    username: str = Field(
        default="admin",
        title=M("WebAdmin user"),
        description=M("With the standard access control the user is admin."),
        min_length=1,
        max_length=64,
    )
    password: SecretStr = Field(
        title=M("WebAdmin password"),
        description=M(
            "AdminPassword in [Engine.AccessControl] of UTGame.ini. The WebAdmin needs "
            "bHttpAuth=true in [WebAdmin.WebAdmin]."
        ),
    )


class UT3Adapter(UrlLimits, Ue3WebAdmin):
    id = "ut3"
    name = "Unreal Tournament 3"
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
            Capability.BOTS,
            Capability.LIMITS,
            Capability.CHAT,
            Capability.ROTATION,
        }
    )
    map_title = _TITLE
    ban_action = "banip"
    console_switched_off = M(
        "The WebAdmin's console is switched off (bConsoleEnabled in UTWeb.ini)."
    )
    limits_saved_by_game = True  # when the level ends
    # The WebAdmin keeps its own map lists, but only a server with map voting set up for them
    # uses those. The game's own cycle can be read, not written.
    rotation_storage = RotationStorage.BY_HAND
    rotation_scope = RotationScope.PER_GAME_TYPE
    rotation_takes_next = False
    connection_schema = UT3Connection
    bot_options = BotOptions(
        modes=(BotMode.FILL,),
        levels=BOT_LEVELS,
        max_count=MOST_PLAYERS,
        hint=M(
            "The number changes at once. A new difficulty takes effect when LANPilot changes the "
            "map or reloads the level; on an empty server the bots then wait for the first person."
        ),
    )
    image_lookup: ClassVar[Mapping[str, str]] = {
        "unreal_archive": "Unreal Tournament 3",
        "liandri": "Unreal Tournament 3",
    }

    def __init__(self, connection: ConnectionSettings) -> None:
        assert isinstance(connection, UT3Connection)  # noqa: S101 - see base class
        web = UWebAdmin(
            connection.host,
            connection.port,
            connection.username,
            connection.password.get_secret_value(),
        )
        super().__init__(connection, web)
        self._bots: BotSettings | None = None  # as LANPilot set them

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        return await discover_ut3(cls.id, networks, wait)

    async def query(self) -> ServerStatus:
        page = await self._get(f"{ROOT}/current")
        facts = page.definitions
        name, game, current = facts.get("Server Name"), facts.get("Game type"), facts.get("Map")
        if name is None or game is None or current is None:
            raise ProtocolError(M("The WebAdmin's status page has an unexpected format."))
        key, _ = split_options(current[0]) if current else ("", "")
        players = PLAYERS.fullmatch(" ".join(facts.get("Players (Max)", [])))
        game_class = game[-1] if game else ""
        return ServerStatus(
            name=(name[0] if name else "")[:MAX_NAME_LENGTH],
            players=int(players.group(1)) if players else 0,
            max_players=int(players.group(2)) if players else 0,
            map=MapRef(key, self._titles.get(key.lower())) if MAP_NAME.fullmatch(key) else None,
            game_type=self._game_names.get(game_class, game[0] if game else None),
        )

    async def list_players(self) -> Sequence[Player]:
        scoreboard = self._scoreboard(await self._get(f"{ROOT}/current"))
        humans = self._humans(await self._get(f"{ROOT}/current/players"))
        names = [name for name, _, _, _ in scoreboard]
        players = [
            Player(
                id=key,
                name=name,
                # The scoreboard has no key; a score is matched by a name that is unique.
                score=next((score for other, score, _, _ in scoreboard if other == name), None)
                if names.count(name) == 1
                else None,
                ping=ping,
                team=team,
            )
            for key, name, ping, team in humans
        ]
        players.extend(
            Player(
                id=f"bot-{number}",
                name=name,
                score=score,
                team=team,
                bot=True,
                can_kick=False,
                can_ban=False,
            )
            for number, (name, score, bot, team) in enumerate(scoreboard)
            if bot
        )
        return players

    # --- bots --------------------------------------------------------------------------

    async def _game_value(self, name: str) -> str:
        """A variable of the running game: ``0) UTDeathmatch DM-Deck....DesiredPlayerCount = 1``."""
        answer = await self.console(f"getall UTGame {name}")
        match = re.search(rf"\.{name} = ([A-Za-z0-9.-]{{1,20}})", answer)
        if match is None:
            raise ProtocolError(M("The server did not tell the value of {name}.", name=name))
        return match[1]

    async def _game_number(self, name: str) -> int:
        return parse_count(await self._game_value(name)) or 0

    async def read_bots(self) -> BotSettings:
        desired = await self._game_number("DesiredPlayerCount")
        difficulty = bot_level(await self._game_value("GameDifficulty"))
        # A level starts with 1 at least, which brings no bots: the first player is that one.
        count = desired if desired > 1 else 0
        if self._bots is None:
            return BotSettings(count, BotMode.FILL, difficulty)
        if max(1, self._bots.count) == max(1, desired):
            count = self._bots.count
        waits = difficulty != self._bots.level
        return BotSettings(count, BotMode.FILL, self._bots.level, pending=waits)

    async def set_bots(self, settings: BotSettings) -> None:
        count = settings.count
        if settings.level not in BOT_LEVELS or not 0 <= count <= MOST_PLAYERS:
            raise CommandRejectedError(M("These bot settings cannot be sent to the server."))
        desired = await self._game_number("DesiredPlayerCount")
        people = await self._game_number("NumPlayers")
        playing = await self._game_number("NumBots")
        if max(1, desired) != max(1, count) or (playing and not count):
            await self._fill_up(count, people, max(desired, people + playing))
        self._bots = settings

    async def _fill_up(self, count: int, people: int, reached: int) -> None:
        """``AddBots`` adds to ``reached``, the number the server fills up to or the players it
        has, whichever is more."""
        if count < reached:
            # Bots that are too many would stay until they are killed. KillBots also makes the
            # server fill up only to the people who are there now.
            await self.console("KillBots")
            reached = people
        if count or people:
            await self.console(f"AddBots {count - reached:d}")
        for _ in range(BOTS_AT_ONCE, count - people, BOTS_AT_ONCE):
            await self.console("AddBots 0")

    def forget_bots(self) -> None:
        self._bots = None

    # --- the order of the maps ----------------------------------------------------------

    async def read_rotation(self) -> Rotation:
        page = await self._get(f"{ROOT}/current")
        game = page.definitions.get("Game type")
        if not game or not GAME_CLASS.fullmatch(game[-1]):
            raise ProtocolError(M("The WebAdmin did not tell which game type is running."))
        short = game[-1].rpartition(".")[2]
        cycles = await self.console("get UTGame GameSpecificMapCycles")
        maps: list[MapRef] = []
        for name, listed in MAP_CYCLE.findall(cycles):
            if name.lower() == short.lower():
                keys = (item.strip().strip('"') for item in listed.split(","))
                maps = [MapRef(key) for key in keys if MAP_NAME.fullmatch(split_options(key)[0])]
        return Rotation(self._game_names.get(game[-1], game[0]), tuple(maps))

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        names = {label: game_class for game_class, label in self._game_names.items()}
        if game_type not in names:
            raise CommandRejectedError(M("Read the map list again, then the file can be made."))
        short = names[game_type].rpartition(".")[2]
        listed = ",".join(f'"{item.key}"' for item in maps)
        return RotationFile(
            "UTGame.ini",
            f'[UTGame.UTGame]\nGameSpecificMapCycles=(GameClassName="{short}",Maps=({listed}))\n',
            M(
                "Replace the line with this GameClassName under [UTGame.UTGame] in the "
                "server's UTGame.ini while the server is stopped."
            ),
        )

    # --- limits and chat ---------------------------------------------------------------

    async def _url_limits(self) -> tuple[str, Sequence[UrlLimit], Mapping[str, int | None]]:
        page = await self._get(f"{ROOT}/current")
        game = page.definitions.get("Game type")
        if not game:
            raise ProtocolError(M("The WebAdmin did not tell which game type is running."))
        limits = URL_LIMITS.get(game[-1].rpartition(".")[2], ())
        running = {
            item.field.key: parse_count(await self._game_value(item.option)) for item in limits
        }
        return self._game_names.get(game[-1], game[0]), limits, running

    async def say(self, message: str) -> None:
        await self.console(f"say {one_command(message)}")

    # --- console -----------------------------------------------------------------------

    async def list_commands(self) -> CommandList:
        return UT3_COMMANDS

    @staticmethod
    def _scoreboard(page: Page) -> list[tuple[str, int | None, bool, str | None]]:
        """Name, score, bot flag and team of everyone on the status page's scoreboard."""
        columns, rows = table(page, "player name", "score", "bot")
        if not columns:
            raise ProtocolError(M("The WebAdmin's status page has an unexpected format."))
        return [
            (
                row[columns["player name"]].text[:MAX_NAME_LENGTH],
                parse_count(row[columns["score"]].text, signed=True),
                row[columns["bot"]].text.lower() == "true",
                team_of(row, columns),
            )
            for row in rows
            if row[columns["bot"]].text  # not the "There are no players" row
        ]

    # --- changing the map ----------------------------------------------------------------

    async def _running(self) -> tuple[str, str]:
        facts = (await self._get(f"{ROOT}/current")).definitions
        current, game = facts.get("Map"), facts.get("Game type")
        if not current or not game:
            raise ProtocolError(M("The WebAdmin did not tell which game is running."))
        return split_options(current[0])[0], game[-1]

    def _url_options(self, running: str, game_class: str) -> str:
        extra = running
        if self._bots is not None:
            bots = f"?NumPlay={max(1, self._bots.count)}?Difficulty={self._bots.level}"
            extra = BOT_URL_OPTIONS.sub("", extra) + bots
        short = game_class.rpartition(".")[2]
        limits = self._limit_options(
            self._game_names.get(game_class, short), URL_LIMITS.get(short, ())
        )
        if limits:
            # The new address starts from what is here, so a left out option is gone.
            extra = LIMIT_URL_OPTIONS.sub("", extra)
            extra += as_url({name: value for name, value in limits.items() if value})
        return extra

    async def _before_change(self) -> None:
        if (
            self._bots is not None
            and bot_level(await self._game_value("GameDifficulty")) != self._bots.level
        ):
            await self.console("KillBots")
