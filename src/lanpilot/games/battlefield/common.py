"""What Battlefield 1942 and Battlefield Vietnam share: status over the GameSpy query, control over
the servers' remote console.

Protocol facts and how they were measured: docs/games/battlefield.md. What to know:

* A map is a name, a game type and the mod it belongs to. The server tells those of its
  ``maplist.con``, but loads others as well, so LANPilot adds the maps that come with the game.
* The server ignores a change to a map it does not have without a word. Whether it obeys shows in
  the status, where the round has ended.
* The status names maps by their title, which in Battlefield Vietnam differs from the name.
* The server cannot be asked for the map it was told to play next. The adapter remembers it for as
  long as the connection lasts: the server closes all connections when it loads a map.
* Changes of the limits last until the next map.
* Bots are only in the game type Co-op, and no command removes them.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Mapping, Sequence
from ipaddress import IPv4Network
from typing import ClassVar

from opengsq.protocols import GameSpy1
from pydantic import Field, SecretStr

from lanpilot.core import catalog, discovery
from lanpilot.core.adapters import (
    AdapterError,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    DiscoveredServer,
    GameAdapter,
    LimitField,
    Limits,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    Rotation,
    RotationFile,
    RotationScope,
    RotationStorage,
    ServerStatus,
    ServerUnreachableError,
    UnsupportedError,
)
from lanpilot.core.adapters.base import answer_lines
from lanpilot.core.transports.refractor import ENCODING, RefractorConsole
from lanpilot.games.battlefield.commands import COMMANDS, LOCKS_OUT
from lanpilot.games.battlefield.maps import Level
from lanpilot.games.common import QUERY_TIMEOUT_SECONDS, shown
from lanpilot.i18n import M

STATUS_QUERY = b"\\status\\"
# The games' clients look for LAN servers on these ports.
LAN_PORTS = tuple(range(23000, 23010))
# A map or a mod as it may stand in a command, without quotation marks around it.
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]{0,63}")
LISTED_MAP = re.compile(r"Map:\d+ '([^']*)' Mod:(\S+) GPM:(\S+)")
# A name may contain anything, so the part behind it is looked for from the end.
LISTED_PLAYER = re.compile(r"Id:(\d{1,3}) - (.*) is (?:remote|local)\b(.*)")
TEAM = re.compile(r"\bon team (\d)\b")
BOT = "is an AI bot"
TIME_LIMIT = LimitField("time", M("Time limit per round"), M("minutes"), most=600)
SECONDS = 60
# The status says "end" a tenth of a second after the order to load a map, for about ten seconds.
OBEY_SECONDS = 2.0
OBEY_PAUSE_SECONDS = 0.2


class BattlefieldConnection(ConnectionSettings):
    port: int = Field(
        default=4711,
        title=M("Port of the remote console"),
        description=M("The last value of admin.enableRemoteConsole in the server's settings."),
        ge=1,
        le=65535,
    )
    user: str = Field(
        title=M("User name"),
        description=M("The first value of admin.enableRemoteConsole."),
        min_length=1,
        max_length=31,
    )
    password: SecretStr = Field(
        title=M("Password"),
        description=M(
            "The second value of admin.enableRemoteConsole, at most 31 characters. It crosses the "
            "network almost in plain text, so use it for nothing else."
        ),
    )
    query_port: int = Field(
        default=23000,
        title=M("Query port"),
        description=M("The value of game.gameSpyPort in serversettings.con."),
        ge=1,
        le=65535,
    )


def simplified(text: str) -> str:
    return " ".join(text.replace("_", " ").lower().split())


def parse_levels(answer: str) -> list[Level]:
    found = (LISTED_MAP.fullmatch(line.strip()) for line in answer_lines(answer))
    levels = [Level(*item.groups()) for item in found if item]
    return [
        level
        for level in dict.fromkeys(levels)
        if all(NAME.fullmatch(part) for part in (level.name, level.mod, level.code))
    ]


async def ask(host: str, port: int) -> tuple[dict[str, str], list[dict[str, str]]]:
    """The answer of the GameSpy query: the server's values and its players, without bots."""
    try:
        # opengsq's timeout is per packet; a server that keeps sending would extend it.
        async with asyncio.timeout(QUERY_TIMEOUT_SECONDS):
            status = await GameSpy1(host, port, QUERY_TIMEOUT_SECONDS).get_status(False)
    except (TimeoutError, OSError) as exc:
        raise ServerUnreachableError(
            M("The server did not answer the status query. It is silent while it loads a map.")
        ) from exc
    except Exception as exc:
        raise ProtocolError(M("The server's status answer could not be read.")) from exc
    info = {str(key).lower(): str(value) for key, value in dict(status.info).items()}
    return info, [{str(k): str(v) for k, v in dict(item).items()} for item in status.players]


def _count(value: str | None) -> int:
    return int(value) if value and re.fullmatch(r"\d{1,4}", value) else 0


def _number(value: str | None) -> int | None:
    return int(value) if value and re.fullmatch(r"-?\d{1,6}", value) else None


class BattlefieldAdapter(GameAdapter):
    """Not registered itself."""

    family = "battlefield"
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_SOFT,
            Capability.RESTART_HARD,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.BAN,
            Capability.LIMITS,
            Capability.ROTATION,
            Capability.CHAT,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.DISCOVER,
        }
    )
    connection_schema = BattlefieldConnection
    chat_max_length = 150
    rotation_storage = RotationStorage.STEERED
    rotation_scope = RotationScope.MIXED
    rotation_hint = M(
        "The server plays several rounds on a map before the next one comes: "
        "game.serverNumberOfRounds in serversettings.con. Players can vote for another map, unless "
        "admin.enableMapVote forbids it."
    )

    #: Game types by the word the map list has for them.
    game_types: ClassVar[Mapping[str, str]]
    #: The same by the word of the status.
    status_types: ClassVar[Mapping[str, str]]
    #: The maps that come with the game. Those of other mods are listed with the mod's name.
    stock: ClassVar[tuple[Level, ...]]
    #: The names of the two teams, by their number.
    teams: ClassVar[Mapping[str, str]]
    #: The key of the status that names the running mod.
    mod_key: ClassVar[str]

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, BattlefieldConnection)  # noqa: S101 - see base class
        self._settings = connection
        self._console = RefractorConsole(
            connection.host,
            connection.port,
            connection.user,
            connection.password.get_secret_value(),
        )
        self._listed: list[Level] = []  # the server's own list
        # The map the server was told to play next, and the connection that is known from.
        self._next: tuple[MapRef, int] | None = None

    async def close(self) -> None:
        await self._console.close()

    # --- status --------------------------------------------------------------------------

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        raise NotImplementedError

    async def _status(self) -> tuple[dict[str, str], list[dict[str, str]]]:
        info, players = await ask(self._settings.host, self._settings.query_port)
        if not self._is_mine(info):
            raise ProtocolError(
                M("Another game answers on the query port, not {game}.", game=self.name)
            )
        return info, players

    async def query(self) -> ServerStatus:
        info, _ = await self._status()
        if not self._listed:
            # The console is closed while a map is loaded; the maps of the game are known anyway.
            with contextlib.suppress(ServerUnreachableError):
                await self._read_levels()
        running = self._running(info)
        title = shown(info.get("mapname", ""))
        return ServerStatus(
            name=shown(info.get("hostname", ""), self.name),
            players=_count(info.get("numplayers")),
            max_players=_count(info.get("maxplayers")),
            map=self._ref(running) if running else MapRef(title) if title else None,
            game_type=self._status_type(info),
            password_protected={"1": True, "0": False}.get(info.get("password", "")),
            details={M("Version"): version} if (version := shown(info.get("gamever", ""))) else {},
        )

    def _status_type(self, info: Mapping[str, str]) -> str | None:
        word = info.get("gametype", "")
        return self.status_types.get(word.lower()) or shown(word) or None

    def _running(self, info: Mapping[str, str]) -> Level | None:
        """The map the status is about."""
        title, mod = simplified(info.get("mapname", "")), info.get(self.mod_key, "").lower()
        game_type = self._status_type(info)
        if not title:
            return None
        names = catalog.load()
        fitting = [
            level
            for level in self._levels
            if title in (simplified(level.name), simplified(names.name(self.id, level.name) or ""))
            and level.mod.lower() == mod
        ]
        same_type = [level for level in fitting if self._type(level.code) == game_type]
        return next(iter(same_type or fitting), None)

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        packets = [(STATUS_QUERY, port) for port in LAN_PORTS]
        replies = await discovery.broadcast(networks, packets, wait)
        senders = {(item.host, item.port) for item in replies if item.data.startswith(b"\\")}

        async def look(host: str, port: int) -> DiscoveredServer | None:
            info, _ = await ask(host, port)
            if not cls._is_mine(info):
                return None
            return DiscoveredServer(
                cls.id,
                host,
                name=discovery.clean_text(info.get("hostname", "")),
                values={"query_port": str(port)},
            )

        return await discovery.gather_found(look(host, port) for host, port in sorted(senders))

    # --- maps ----------------------------------------------------------------------------

    async def _read_levels(self) -> None:
        self._listed = parse_levels(await self._console.execute("game.listMaps"))

    @property
    def _levels(self) -> list[Level]:
        """The server's own list, and behind it what comes with the game."""
        known = {level.words.lower(): level for level in (*self.stock, *self._listed)}
        order = dict.fromkeys(level.words.lower() for level in (*self._listed, *self.stock))
        return [known[words] for words in order]

    def _type(self, code: str) -> str:
        return self.game_types.get(code.upper(), code)

    def _ref(self, level: Level) -> MapRef:
        game_type = self._type(level.code)
        if any(level.mod.lower() == own.mod for own in self.stock):
            return MapRef(level.name, None, game_type)
        return MapRef(f"{level.mod}/{level.name}", f"{level.name} ({level.mod})", game_type)

    async def list_maps(self) -> Sequence[MapRef]:
        await self._read_levels()
        refs = {(ref.key.lower(), ref.game_type): ref for ref in map(self._ref, self._levels)}
        return list(refs.values())

    async def _level(self, target: MapRef) -> Level:
        """What to send to the server for a map."""
        await self._read_levels()
        for level in self._levels:
            ref = self._ref(level)
            if ref.key.lower() == target.key.lower() and target.game_type in (None, ref.game_type):
                return level
        raise CommandRejectedError(
            M("This map with this game type is not in the server's maplist.con.")
        )

    async def change_map(self, target: MapRef) -> None:
        await self._load(await self._level(target))

    async def _load(self, level: Level) -> None:
        await self._order(f"admin.changeMap {level.words}")
        loop = asyncio.get_running_loop()
        end = loop.time() + OBEY_SECONDS
        while loop.time() < end:
            try:
                info, _ = await self._status()
            except ServerUnreachableError:
                return  # it is loading already
            if info.get("gamemode") == "end":
                return
            await asyncio.sleep(OBEY_PAUSE_SECONDS)
        raise CommandRejectedError(
            M("The server did not begin to load the map. It may not have it with this game type.")
        )

    async def _order(self, command: str) -> None:
        """Run a command that has no output unless something is wrong."""
        if answer := (await self._console.execute(command)).strip():
            raise CommandRejectedError(M("The server refused: {answer}", answer=shown(answer)))

    async def restart(self, mode: RestartMode) -> None:
        if mode is RestartMode.SOFT:
            await self._order("admin.restartMap")
            return
        info, _ = await self._status()
        await self._read_levels()
        level = self._running(info)
        if level is None:
            raise UnsupportedError(
                M("LANPilot does not know the name of the running map, so it cannot load it again.")
            )
        await self._load(level)

    # --- the next map ----------------------------------------------------------------------

    async def read_rotation(self) -> Rotation:
        if self._next is not None:
            # A closed connection shows only when it is used.
            await self._console.execute("admin.votingTime")
            if self._next[1] != self._console.connections:
                self._next = None
        return Rotation("", (), self._next[0] if self._next else None)

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        if maps:
            level = await self._level(maps[first])
            await self._order(f"admin.setNextLevel {level.words}")
            self._next = self._ref(level), self._console.connections
            return
        # There is no command to forget the map; name the one that would have come.
        self._next = None
        await self._read_levels()
        if not self._listed:
            return
        info, _ = await self._status()
        running = self._running(info)
        # Behind a map that is not in the list the server begins with the first one.
        place = self._listed.index(running) + 1 if running in self._listed else 0
        following = self._listed[place % len(self._listed)]
        await self._order(f"admin.setNextLevel {following.words}")

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        levels = [await self._level(item) for item in maps]
        lines = [f"game.addLevel {level.words}" for level in levels]
        if levels:
            lines.append(f"game.setCurrentLevel {levels[0].words}")
        return RotationFile(
            "maplist.con",
            "".join(f"{line}\n" for line in lines),
            M(
                "Replace maplist.con in the settings folder of the server's mod while the server "
                "is stopped."
            ),
        )

    # --- limits ----------------------------------------------------------------------------

    async def read_limits(self) -> Limits:
        answer = (await self._console.execute("admin.timeLimit")).strip()
        if not re.fullmatch(r"\d{1,10}", answer):
            raise ProtocolError(
                M("The server did not tell the value of {name}.", name="admin.timeLimit")
            )
        minutes, rest = divmod(int(answer), SECONDS)
        info, _ = await self._status()
        fits = not rest and minutes <= TIME_LIMIT.most
        return Limits(
            self._status_type(info) or "",
            (TIME_LIMIT,),
            {TIME_LIMIT.key: minutes if fits else None},
        )

    async def set_limits(self, values: Mapping[str, int]) -> None:
        if TIME_LIMIT.key in values:
            await self._order(f"admin.timeLimit {values[TIME_LIMIT.key] * SECONDS}")

    # --- players ---------------------------------------------------------------------------

    async def list_players(self) -> Sequence[Player]:
        rows = []
        for line in answer_lines(await self._console.execute("game.listPlayers")):
            if not line.strip():
                continue
            row = LISTED_PLAYER.fullmatch(line)
            if row is None:
                raise ProtocolError(M("The server's list of players could not be read."))
            rows.append((row[1], row[2], row[3]))
        # Points and ping are only in the status, which does not tell the numbers of the players.
        scores: dict[str, dict[str, str]] = {}
        if any(BOT not in rest for _, _, rest in rows):
            try:
                _, people = await self._status()
            except AdapterError:
                people = []
            scores = {_plain(item.get("player", "")): item for item in people}
        names = [_plain(name) for _, name, _ in rows]
        players = []
        for (number, name, rest), plain in zip(rows, names, strict=True):
            bot = BOT in rest
            score = {} if bot or names.count(plain) > 1 else scores.get(plain, {})
            team = TEAM.search(rest)
            players.append(
                Player(
                    id=number,
                    name=shown(name) or number,
                    score=_number(score.get("score")),
                    ping=_number(score.get("ping")),
                    team=self.teams.get(team[1] if team else score.get("team", "")),
                    bot=bot,
                    can_kick=not bot,
                    can_ban=not bot,
                )
            )
        return players

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("admin.kickPlayer", player)

    async def ban(self, player: Player, reason: str = "") -> None:
        """By address and for good. The other way, by CD key, would hit everybody who shares one."""
        await self._remove("admin.banPlayer", player)

    async def _remove(self, command: str, player: Player) -> None:
        same = [item for item in await self.list_players() if item.id == player.id]
        if len(same) != 1 or same[0].name != player.name or not same[0].can_kick:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))
        await self._order(f"{command} {same[0].id}")

    # --- chat and console ------------------------------------------------------------------

    async def say(self, message: str) -> None:
        text = message.replace('"', "'").encode(ENCODING, "replace").decode(ENCODING)
        await self._order(f'game.sayAll "{text}"')

    async def console(self, command: str) -> str:
        if LOCKS_OUT.match(command.strip()):
            raise CommandRejectedError(
                M("This command would lock LANPilot out. Change it in the server's settings.")
            )
        return await self._console.execute(command)

    async def list_commands(self) -> CommandList:
        return CommandList(COMMANDS, complete=False)


def _plain(name: str) -> str:
    """A name as far as both answers have it alike: the status is read as another encoding."""
    return "".join(letter for letter in name if letter.isascii() and letter.isprintable()).strip()
