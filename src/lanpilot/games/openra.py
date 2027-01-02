"""OpenRA: Red Alert, Tiberian Dawn and Dune 2000. Facts and how they were measured:
docs/games/openra.md. What to know:

* LANPilot waits in the lobby as a spectator. It joins first, so the server makes it the host: it
  chooses the map, sets options and bots, removes players, and **starts the match as soon as
  everybody is ready**.
* It is never part of a match. Every client that is in one has to send something for each moment of
  it, or the game stops for all. The server removes clients without the map when a match starts, and
  LANPilot always says that it has none.
* While a match runs, the server takes no connections, and LANPilot knows what the LAN beacon tells.
* After a match the server begins anew, with its first map and standard options. LANPilot tries to
  be there first again, and then puts map, options and bots back.
* Some malformed commands end the server, so the console only passes on those it can check.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from ipaddress import IPv4Network
from typing import ClassVar

from pydantic import Field, SecretStr, field_validator

from lanpilot.core import catalog, discovery
from lanpilot.core.adapters import (
    AdapterError,
    AuthenticationError,
    BotMode,
    BotOptions,
    BotSettings,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
    DiscoveredServer,
    GameAdapter,
    MapRef,
    Player,
    Rotation,
    RotationFile,
    RotationStorage,
    ServerStatus,
    ServerUnreachableError,
)
from lanpilot.core.transports import openra
from lanpilot.core.transports.openra import (
    GAME_PORT,
    INVALID,
    KEY,
    ORDERS_PROTOCOLS,
    READY,
    WRONG_PROTOCOL,
    Client,
    Lobby,
    Note,
    Seen,
    Visit,
    check_command,
    order,
    refusal,
)
from lanpilot.games.common import shown
from lanpilot.i18n import M

MAP_KEY = re.compile(r"[0-9a-f]{40}")
WORD = re.compile(r"[A-Za-z0-9_.-]{1,64}")
NAME = "LANPilot"

FIRST_KNOWN_RELEASE = 20250303
ANSWER_SECONDS = 6.0
START_SECONDS = 2.0  # how long the server still answers the door when a match has started
RETURN_SECONDS = 1.0  # between two attempts to be the first after a match
LOADING_SECONDS = 15.0  # at most, between a match and the next lobby
REMOVED_SECONDS = 600.0  # how long LANPilot stays away after a host has removed it

TOO_MUCH_CHAT = KEY + "chat-temp-disabled"
SEARCHES_MAP = KEY + "searching-map"


class MatchRunsError(ServerUnreachableError):
    """The lobby is closed."""


@dataclass(frozen=True)
class Kept:
    """What the next lobby gets from the last one."""

    map: str
    options: Mapping[str, str]


class Host:
    """LANPilot's place in the lobby of one server."""

    def __init__(self, host: str, port: int, mod: str, password: str) -> None:
        self._address = (host, port)
        self._mod = mod
        self._password = password
        self.seconds = ANSWER_SECONDS
        self.return_seconds = RETURN_SECONDS
        self.bots: BotSettings | None = None  # as an operator set them
        self.next_map = ""
        self.titles: dict[str, str] = {}
        self._visit: Visit | None = None
        self._door = asyncio.Lock()
        self._work = asyncio.Lock()  # for what takes several commands
        self._watcher: asyncio.Task[None] | None = None
        self._kept: Kept | None = None
        self._tried: object = None  # the lobby whose match could not be started
        self._stay_away_until = 0.0
        self._refused: AdapterError | None = None
        self._protocol = ORDERS_PROTOCOLS[0]

    async def close(self) -> None:
        watcher, self._watcher = self._watcher, None
        if watcher is not None:
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher
        if self._visit is not None:
            self._visit.end()
            self._visit = None

    @property
    def away(self) -> bool:
        """Whether a host has removed LANPilot, which then does not force its way back in."""
        return time.monotonic() < self._stay_away_until

    async def seen(self) -> Seen | None:
        return await openra.look(*self._address)

    # --- being there ---

    async def lobby(self) -> Visit:
        """LANPilot's visit; joins if need be."""
        if self._refused is not None:
            raise self._refused  # do not try again with every poll
        async with self._door:
            visit = self._visit
            if visit is not None and visit.open:
                if not visit.silent:
                    return visit
                visit.end()
            if visit is not None and visit.match and time.monotonic() - visit.heard < START_SECONDS:
                raise MatchRunsError(M("A match is running."))
            if self.away:
                raise CommandRejectedError(
                    M("The host has removed LANPilot from the lobby. It comes back later.")
                )
            self._visit = await self._join()
            await self._arrange(self._visit)
            if self._watcher is None or self._watcher.done():
                self._watcher = asyncio.create_task(self._watch())
            return self._visit

    async def _join(self) -> Visit:
        host, port = self._address
        for protocol in (self._protocol, *(n for n in ORDERS_PROTOCOLS if n != self._protocol)):
            visit = await Visit.join(
                host, port, self._mod, NAME, self._password, protocol, self.seconds
            )
            check_mod(self._mod, visit.mod)
            if visit.open:
                self._protocol = protocol
                return visit
            if visit.reason != WRONG_PROTOCOL:
                break
        if visit.reason == openra.MATCH_RUNS:
            raise MatchRunsError(M("A match is running."))
        if visit.reason == WRONG_PROTOCOL:
            raise CommandRejectedError(M("This version of the game is not supported."))
        error = refusal(visit.reason)
        if isinstance(error, AuthenticationError):
            self._refused = error
        raise error

    async def _arrange(self, visit: Visit) -> None:
        """Take a spectator's place, and give a new lobby what the last one had."""
        lobby, me = visit.lobby, visit.me
        if me is None:
            return
        if me.slot and not me.admin and not lobby.spectators:
            visit.end()
            raise refusal(KEY + "game-full")
        if me.slot:
            await self.ask(visit, "spectate")
        kept, self._kept = self._kept, None
        if not visit.host:
            return
        new_map = self.next_map or (kept.map if kept else "")
        if new_map and new_map != lobby.map:
            await self.ask(visit, f"map {new_map}")
        if self.next_map and visit.lobby.map == self.next_map:
            self.next_map = ""
        for name, value in (kept.options if kept else {}).items():
            now = visit.lobby.options.get(name)
            if now is not None and not now.locked and now.value != value:
                await self.ask(visit, f"option {name} {value}")
        if self.bots is not None and self.bots.count:
            with contextlib.suppress(CommandRejectedError):
                await self.place_bots(visit, self.bots)

    async def _watch(self) -> None:
        """Keep LANPilot's place for as long as the server is configured."""
        while True:
            visit = self._visit
            if visit is not None and visit.open:
                await self._look_after(visit)
                continue
            if visit is not None and visit.removed:
                self._stay_away_until = time.monotonic() + REMOVED_SECONDS
                visit.removed = False
            await asyncio.sleep(self.return_seconds)
            with contextlib.suppress(AdapterError):
                await self.lobby()

    async def _look_after(self, visit: Visit) -> None:
        """Do what the lobby needs, and wait until something in it changes."""
        before = visit.changes
        with contextlib.suppress(AdapterError):
            await self._attend(visit)
        await visit.until(lambda: visit.changes != before, openra.SILENT_SECONDS)
        if visit.silent:
            visit.end()

    async def _attend(self, visit: Visit) -> None:
        me, lobby = visit.me, visit.lobby
        if me is None:
            return
        self.titles.update(visit.titles)
        if me.state != INVALID:
            visit.command(f"state {INVALID}")
        if not me.admin:
            return
        people = lobby.people
        ready = (
            len(people) >= (1 if lobby.alone else 2)
            and all(item.state == READY for item in people)
            and all(not slot.required or lobby.holder(slot.name) for slot in lobby.slots)
        )
        now = (lobby.map, people)
        if ready and now != self._tried:
            self._tried = now
            await self.start(visit)
        elif not ready:
            self._tried = None

    # --- what only the host can do ---

    async def hosted(self) -> Visit:
        visit = await self.lobby()
        if not visit.host:
            name = next((item.name for item in visit.lobby.clients if item.admin), "?")
            raise CommandRejectedError(
                M(
                    "{name} is the host of the lobby, and only the host can do this. LANPilot is "
                    "the host again when the host leaves or hands over, or after the next match.",
                    name=shown(name, "?"),
                )
            )
        return visit

    async def ask(self, visit: Visit, *lines: str) -> list[Note]:
        for line in lines:
            check_command(line)
        orders = [order("Command", line) for line in lines]
        return await visit.ask(*orders, seconds=self.seconds)

    async def start(self, visit: Visit) -> list[Note]:
        """Start the match. The server removes LANPilot before it does."""
        async with self._work:
            people = {item.index for item in visit.lobby.people}
            if people:
                # Every bot is played by somebody's computer.
                for bot in visit.lobby.bots:
                    if bot.controller not in people and _is_slot(visit.lobby, bot.slot):
                        again = f"slot_bot {bot.slot} {min(people)} {bot.bot}"
                        if WORD.fullmatch(bot.bot):
                            await self.ask(visit, f"slot_open {bot.slot}", again)
            lobby = visit.lobby
            self._kept = Kept(
                lobby.map,
                {
                    name: option.value
                    for name, option in lobby.options.items()
                    if not option.locked and WORD.fullmatch(name) and WORD.fullmatch(option.value)
                },
            )
            try:
                notes = await self.ask(visit, f"state {INVALID}", "startgame")
            except ServerUnreachableError:
                if visit.open or visit.reason != openra.KICKED:
                    raise
                return []
            self._kept = None  # it did not start
            return notes

    async def place_bots(self, visit: Visit, settings: BotSettings) -> None:
        """Place as many as there is room for; the others wait for a larger map."""
        async with self._work:
            lobby = visit.lobby
            level = settings.level or ""
            count = min(settings.count, room_for_bots(lobby))
            controller = min((item.index for item in lobby.people), default=visit.index)
            commands = [f"slot_open {bot.slot}" for bot in lobby.bots[count:]]
            commands += [
                f"slot_bot {bot.slot} {controller} {level}"
                for bot in lobby.bots[:count]
                if bot.bot != level
            ]
            missing = max(0, count - len(lobby.bots))
            commands += [
                f"slot_bot {slot} {controller} {level}" for slot in _free_for_bots(lobby)[:missing]
            ]
            if commands:
                await self.ask(visit, *commands)
            if len(visit.lobby.bots) != count:
                raise CommandRejectedError(M("The server did not place the bots."))


def check_mod(wanted: str, found: str) -> None:
    if found != wanted:
        raise CommandRejectedError(
            M(
                "This is a server of another game of OpenRA: {name}. Add it under that game.",
                name=shown(NAMES.get(found, found), "?"),
            )
        )


def _free_for_bots(lobby: Lobby) -> list[str]:
    return [
        slot.name
        for slot in lobby.slots
        if slot.bots
        and not slot.closed
        and WORD.fullmatch(slot.name)
        and lobby.holder(slot.name) is None
    ]


def room_for_bots(lobby: Lobby) -> int:
    """How many bots fit in. Without a place for at least one person there is no match."""
    places = lobby.places - max(1, len(lobby.people))
    return max(0, min(places, len(lobby.bots) + len(_free_for_bots(lobby))))


def _is_slot(lobby: Lobby, name: str) -> bool:
    return bool(WORD.fullmatch(name)) and any(slot.name == name for slot in lobby.slots)


class OpenRAConnection(ConnectionSettings):
    port: int = Field(
        default=GAME_PORT,
        title=M("Game port"),
        description=M("The value of Server.ListenPort (TCP)."),
        ge=1,
        le=65535,
    )
    password: SecretStr = Field(
        default=SecretStr(""),
        title=M("Server password"),
        description=M(
            "The value of Server.Password, if the server has one. The game knows no password for "
            "administrators: LANPilot joins as the first and is the host."
        ),
    )

    @field_validator("password")
    @classmethod
    def _check_password(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().isprintable():
            raise ValueError(M("must not contain line breaks"))
        return value


PEOPLE_HINT = M(
    "Bots take places in the lobby, so leave enough for people. One place always stays free. The "
    "computer of one of the players plays the bots."
)


class OpenRAAdapter(GameAdapter):
    """Common parts; one class per game."""

    family = "openra"
    mod: ClassVar[str]
    connection_schema = OpenRAConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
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
    rotation_storage = RotationStorage.STEERED
    rotation_hint = M(
        "The game goes back to its first map after every match. LANPilot loads the next map of the "
        "list instead, as long as it is the host of the lobby."
    )

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, OpenRAConnection)  # noqa: S101 - see base class
        self._host = Host(
            connection.host, connection.port, self.mod, connection.password.get_secret_value()
        )
        self._last: Seen | None = None
        self._last_at = 0.0

    async def close(self) -> None:
        await self._host.close()

    async def _look(self) -> Visit | Seen:
        """The lobby, or what the beacon says while there is none."""
        try:
            visit = await self._host.lobby()
        except (ServerUnreachableError, CommandRejectedError):
            seen = await self._host.seen()
            if seen is not None and (seen.playing or self._host.away):
                check_mod(self.mod, seen.mod)
                self._last, self._last_at = seen, time.monotonic()
                return seen
            if self._last is not None and time.monotonic() - self._last_at < LOADING_SECONDS:
                return self._last  # the match is over, and the next lobby is not open yet
            raise
        self._last = None
        return visit

    async def _hosted(self) -> Visit:
        try:
            visit = await self._host.hosted()
        except ServerUnreachableError:
            seen = await self._host.seen()
            if seen is None or not seen.playing:
                raise
            raise CommandRejectedError(
                M("A match is running. LANPilot can do this only when it is over.")
            ) from None
        return visit

    def _map(self, key: str) -> MapRef | None:
        if not MAP_KEY.fullmatch(key):
            return None
        if catalog.load().name(self.id, key) is not None:
            return MapRef(key)  # LANPilot adds the name, which also has the number of places
        return MapRef(key, name=shown(self._host.titles.get(key, "")) or None)

    async def query(self) -> ServerStatus:
        now = await self._look()
        if isinstance(now, Seen):
            bots = sum(bool(item.bot) for item in now.clients)
            playing = M("A match is running") if now.playing else M("In the lobby")
            return ServerStatus(
                name=shown(now.name, self.name),
                players=sum(bool(item.slot) for item in now.clients),
                max_players=now.places + bots,
                map=self._map(now.map),
                password_protected=now.protected,
                details=self._details(now.version, playing, now.clients),
            )
        lobby = now.lobby
        others = [item for item in lobby.clients if item.index != now.index]
        details = self._details(now.version, M("In the lobby"), others)
        if not now.host:
            details[M("Host")] = next((shown(item.name) for item in others if item.admin), "")
        return ServerStatus(
            name=shown(lobby.name, self.name),
            players=sum(bool(item.slot) for item in others),
            max_players=lobby.places,
            map=self._map(lobby.map),
            details={title: value for title, value in details.items() if value},
        )

    @staticmethod
    def _details(version: str, state: str, clients: Sequence[Client]) -> dict[str, str]:
        details: dict[str, str] = {M("Version"): shown(version), M("State"): state}
        spectators = sum(not item.slot for item in clients)
        if spectators:
            details[M("Spectators")] = str(spectators)
        return details

    # --- maps ---

    async def list_maps(self) -> Sequence[MapRef]:
        now = await self._look()
        pool = now.pool if isinstance(now, Visit) else ()
        current = now.lobby.map if isinstance(now, Visit) else now.map
        if not pool and not _is_old(now.version):
            # The server takes every map it has, and does not name them.
            pool = tuple(catalog.load().keys(self.id))
        keys = dict.fromkeys((*pool, current))
        return [item for key in keys if (item := self._map(key)) is not None]

    async def change_map(self, target: MapRef) -> None:
        if not MAP_KEY.fullmatch(target.key):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        visit = await self._hosted()
        if visit.lobby.map == target.key:
            return
        notes = await self._host.ask(visit, f"map {target.key}")
        self._host.titles.update(visit.titles)
        if visit.lobby.map != target.key:
            if any(note.key == SEARCHES_MAP for note in notes):
                raise CommandRejectedError(
                    M(
                        "The server does not have this map and is looking for it on the internet. "
                        "If it finds the map, it loads it."
                    )
                )
            raise CommandRejectedError(M("The server does not have this map."))

    async def read_rotation(self) -> Rotation:
        return Rotation("", (), self._map(self._host.next_map))

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        if not all(MAP_KEY.fullmatch(item.key) for item in maps):
            raise CommandRejectedError(M("This rotation cannot be sent to the server."))
        self._host.next_map = maps[first].key if maps else ""

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        names = "".join(f"# {item.key}  {item.label}\n" for item in maps)
        pool = ",".join(item.key for item in maps)
        return RotationFile(
            "openra-map-pool.txt",
            f"{names}Server.MapPool={pool}\n",
            M(
                "The game itself knows no order. Start the server with the last line as an option "
                "to allow only these maps."
            ),
        )

    # --- players ---

    def _bot_name(self, client: Client) -> str:
        assert self.bot_options is not None  # noqa: S101 - every game here has bots
        return self.bot_options.levels.get(client.bot, M("Bot"))

    async def list_players(self) -> Sequence[Player]:
        now = await self._look()
        here = isinstance(now, Visit)
        clients = now.lobby.clients if isinstance(now, Visit) else now.clients
        return [
            Player(
                # The beacon gives no numbers, and nobody can be removed from a match.
                id=str(item.index) if here else f"match-{number}",
                name=self._bot_name(item) if item.bot else shown(item.name, "?"),
                team=_team(item),
                bot=bool(item.bot),
                can_kick=here and not item.bot,
                can_ban=here and not item.bot,
            )
            for number, item in enumerate(clients)
            if not (isinstance(now, Visit) and item.index == now.index)
        ]

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove(player, ban=False)

    async def ban(self, player: Player, reason: str = "") -> None:
        """For the address, until the next match is over: the server then forgets its bans."""
        await self._remove(player, ban=True)

    async def _remove(self, player: Player, *, ban: bool) -> None:
        visit = await self._hosted()
        found = next(
            (item for item in visit.lobby.clients if str(item.index) == player.id and not item.bot),
            None,
        )
        if found is None or found.index == visit.index or shown(found.name, "?") != player.name:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))
        await self._host.ask(visit, f"kick {found.index} {ban}")
        if visit.lobby.client(found.index) is not None:
            raise CommandRejectedError(M("The server did not remove the player."))

    # --- bots ---

    async def read_bots(self) -> BotSettings:
        assert self.bot_options is not None  # noqa: S101 - every game here has bots
        now = await self._look()
        wanted = self._host.bots
        if isinstance(now, Seen):  # it does not tell which bots
            if wanted is not None:
                return replace(wanted, pending=True)
            return BotSettings(sum(bool(item.bot) for item in now.clients), BotMode.FIXED, None)
        bots = now.lobby.bots
        kinds = {item.bot for item in bots}
        if not kinds:
            kinds = {(wanted and wanted.level) or next(iter(self.bot_options.levels))}
        kind = kinds.pop() if len(kinds) == 1 else ""
        level = kind if kind in self.bot_options.levels else None
        if (
            wanted is not None
            and len(bots) < wanted.count
            and len(bots) == min(wanted.count, room_for_bots(now.lobby))
        ):
            return BotSettings(wanted.count, BotMode.FIXED, level, pending=True)
        return BotSettings(len(bots), BotMode.FIXED, level)

    async def set_bots(self, settings: BotSettings) -> None:
        await self._host.place_bots(await self._hosted(), settings)
        self._host.bots = settings

    def forget_bots(self) -> None:
        self._host.bots = None

    # --- chat and console ---

    async def say(self, message: str) -> None:
        text = message.strip()
        if not text:
            return
        try:
            visit = await self._host.lobby()
        except ServerUnreachableError:
            visit = await self._hosted()  # has the better message
        notes = await visit.ask(order("Chat", text), seconds=self._host.seconds)
        if any(note.key == TOO_MUCH_CHAT for note in notes):
            raise CommandRejectedError(
                M("The server limits the number of messages. Try again in a few seconds.")
            )

    async def console(self, command: str) -> str:
        line = " ".join(command.split())
        check_command(line)
        visit = await self._hosted()
        if line == "option":
            options = visit.lobby.options.items()
            return "\n".join(
                f"{name} = {option.value}" + (" (locked)" if option.locked else "")
                for name, option in sorted(options)
            )
        name, *rest = line.split(" ")
        known = COMMANDS.get(name)
        if known is None:
            raise CommandRejectedError(
                M("LANPilot passes on these commands: {names}", names=", ".join(sorted(COMMANDS)))
            )
        # The server ends on some commands that lack a part or have an odd one.
        if not known.parts.fullmatch(" ".join(rest)):
            raise CommandRejectedError(M("Write it like this: {example}", example=known.example))
        notes = (
            await self._host.start(visit)
            if name == "startgame"
            else await self._host.ask(visit, line)
        )
        return "\n".join(str(note) for note in notes)

    async def list_commands(self) -> CommandList:
        return CommandList(
            [
                ConsoleCommand(name, known.arguments, known.description)
                for name, known in COMMANDS.items()
            ]
        )

    # --- finding servers ---

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        replies = await discovery.broadcast(networks, [(openra.PROBE, openra.BEACON_PORT)], wait)
        found = {}
        for reply in replies:
            seen = openra.read_beacon(reply.data)
            if seen is not None and seen.mod == cls.mod and 0 < seen.port < 65536:
                found[reply.host, seen.port] = DiscoveredServer(
                    cls.id, reply.host, seen.port, name=discovery.clean_text(seen.name)
                )
        return list(found.values())


def _is_old(version: str) -> bool:
    """Whether the maps of a release have other keys than those LANPilot knows."""
    found = re.search(r"\d{8}", version)
    return found is not None and int(found[0]) < FIRST_KNOWN_RELEASE


def _team(client: Client) -> str | None:
    if not client.slot:
        return M("Spectators")
    return M("Team {number}", number=client.team) if client.team > 0 else None


@dataclass(frozen=True)
class Command:
    parts: re.Pattern[str]
    arguments: str
    description: str
    example: str


_NUMBER, _WORD, _YES = r"\d{1,6}", r"[A-Za-z0-9_.-]{1,64}", r"(?:True|False)"
COMMANDS: dict[str, Command] = {
    "allow_spectators": Command(
        re.compile(_YES), "True|False", M("Admit spectators"), "allow_spectators False"
    ),
    "assignteams": Command(
        re.compile(r"\d{1,2}"),
        M("<number of teams>"),
        M("Divide the players into teams (0: none, 1: people against bots)"),
        "assignteams 2",
    ),
    "kick": Command(
        re.compile(f"{_NUMBER} {_YES}"),
        M("<number> <True: also ban>"),
        M("Remove a player"),
        "kick 3 False",
    ),
    "make_admin": Command(
        re.compile(_NUMBER),
        M("<number>"),
        M("Make a player the host instead of LANPilot"),
        "make_admin 3",
    ),
    "make_spectator": Command(
        re.compile(_NUMBER), M("<number>"), M("Move a player to the spectators"), "make_spectator 3"
    ),
    "map": Command(MAP_KEY, M("<key of the map>"), M("Load a map"), f"map {'0' * 40}"),
    "option": Command(
        re.compile(f"{_WORD} {_WORD}"),
        M("<name> <value>"),
        M("Set an option of the match; without a name: show all options"),
        "option gamespeed fast",
    ),
    "reset_options": Command(
        re.compile(""), "", M("Set all options back to those of the map"), "reset_options"
    ),
    "slot_bot": Command(
        re.compile(f"{_WORD} {_NUMBER} {_WORD}"),
        M("<place> <number of the player whose computer plays it> <kind>"),
        M("Put a bot on a place"),
        "slot_bot Multi3 2 normal",
    ),
    "slot_close": Command(
        re.compile(_WORD),
        M("<place>"),
        M("Close a place; removes who is on it"),
        "slot_close Multi3",
    ),
    "slot_open": Command(re.compile(_WORD), M("<place>"), M("Open a place"), "slot_open Multi3"),
    "startgame": Command(
        re.compile(""),
        "",
        M("Start the match without waiting until everybody is ready"),
        "startgame",
    ),
}


class RedAlertAdapter(OpenRAAdapter):
    id = "openra_ra"
    name = "OpenRA: Red Alert"
    mod = "ra"
    bot_options = BotOptions(
        modes=(BotMode.FIXED,),
        levels={
            "rush": M("Rush"),
            "normal": M("Normal"),
            "turtle": M("Turtle"),
            "naval": M("Naval"),
        },
        max_count=15,
        hint=PEOPLE_HINT,
    )


class TiberianDawnAdapter(OpenRAAdapter):
    id = "openra_cnc"
    name = "OpenRA: Tiberian Dawn"
    mod = "cnc"
    bot_options = BotOptions(
        modes=(BotMode.FIXED,),
        levels={"cabal": "Cabal", "watson": "Watson", "hal9001": "HAL 9001"},
        max_count=15,
        hint=PEOPLE_HINT,
    )


class Dune2000Adapter(OpenRAAdapter):
    id = "openra_d2k"
    name = "OpenRA: Dune 2000"
    mod = "d2k"
    bot_options = BotOptions(
        modes=(BotMode.FIXED,),
        levels={"omnius": "Omnius", "vidious": "Vidious", "gladius": "Gladius"},
        max_count=15,
        hint=PEOPLE_HINT,
    )


NAMES = {item.mod: item.name for item in (RedAlertAdapter, TiberianDawnAdapter, Dune2000Adapter)}
