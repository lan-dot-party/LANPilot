"""TOXIKK: status from the LAN beacon, control over the game connection.

TOXIKK has no RCON, WebAdmin or other remote control. Its administrators join the game, log
in and use the game's console, so LANPilot does the same as a spectator
(``session.Session``). Protocol facts and how they were measured: docs/games/toxikk.md.

* LANPilot visits the server only while it is needed and leaves after a short idle time.
  Looking at the player list needs no login; the other players see the message about an
  administrator only when a command is sent.
* The map list is the one of the server's map vote: one entry per map and game type.
  **A map the server does not have ends the server process**, so before every change the
  map is looked up in the server's current list.
* The server looks a player up by name first and by number second. A player who takes
  another's number as a name would be kicked instead of them; the kick avoids that.
* Console commands run, but their output stays in the server's log: the game throws it away
  before it could be sent. Commands that end the server are refused.
* There is no ban: it would block an IP address LANPilot cannot see, possibly its own.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from ipaddress import IPv4Network
from typing import Any

from opengsq.protocols.toxikk import Toxikk
from pydantic import Field, SecretStr

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    AuthenticationError,
    Capability,
    CommandRejectedError,
    ConnectionSettings,
    DiscoveredServer,
    GameAdapter,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    ServerStatus,
    ServerUnreachableError,
    UnsupportedError,
)
from lanpilot.core.transports.udk_beacon import query_beacon
from lanpilot.games.toxikk.session import Entry, Session, visit
from lanpilot.games.unreal.common import GAME_CLASS, MAP_NAME
from lanpilot.games.unreal.discovery import find_beacons
from lanpilot.i18n import M

GAME_CLASS_KEY = "game_class"  # MapRef.extra: the game type to load with the map
GAME_TYPES = {
    "cruzade.CRZBloodLust": "Bloodlust",
    "cruzade.CRZTeamGame": "Squad Assault",
    "cruzade.CRZSquadSurvival": "Squad Survival",
    "cruzade.CRZCellCapture": "Cell Capture",
    "cruzade.CRZAreaDomination": "Area Domination",
    "cruzade.CRZArchRivals": "Arch Rivals",
}
_NAMES = {game_class.lower(): name for game_class, name in GAME_TYPES.items()}
_CLASSES = {name.lower(): game_class for game_class, name in GAME_TYPES.items()}
TEAMS = {0: "Red", 1: "Blue"}
SERVER_NAME_PROPERTY = 0x40000003  # of the beacon
IDLE_SECONDS = 20.0  # longer than the polling interval, so an open server page is one visit
# A map change is over once the beacon names the new map: four seconds of countdown, then
# loading. The action has to end within 15 seconds, so LANPilot does not wait for slow ones.
CHANGE_SECONDS = 11.0
COUNTDOWN_SECONDS = 4.5
LOADING_SECONDS = 60.0
POLL_SECONDS = 0.5
MAX_NAME_LENGTH = 100
MAX_COMMAND_LENGTH = 400
# Commands that end the server process (measured: exit, quit, disconnect, debug), load a map
# without the check of change_map(), or run another command (admin, exec). ``|`` chains
# commands, and the engine reads a command's name up to the first character that is no
# letter or digit.
COMMAND_NAME = re.compile(r"[^A-Za-z0-9]*([A-Za-z0-9]*)")
REFUSED_COMMANDS = frozenset(
    {
        "admin",
        "adminchangemap",
        "cancel",
        "changelevel",
        "connect",
        "crash",
        "debug",
        "demoplay",
        "disconnect",
        "exec",
        "exit",
        "localtravel",
        "open",
        "quit",
        "reconnect",
        "reconnectgame",
        "relaunch",
        "restartlevel",
        "seamlesstravel",
        "servertravel",
        "shutdown",
        "start",
        "streammap",
        "switchlevel",
        "travel",
    }
)


class ToxikkBeacon(Toxikk):  # type: ignore[misc]  # opengsq has no type hints
    """opengsq's beacon, but a server name outside UTF-8 does not make it unreadable."""

    def _read_string(self, br: Any) -> str:
        length = int.from_bytes(br.read_bytes(4), "big", signed=True)
        if length <= 0:
            return ""
        data = bytes(br.read_bytes(length))
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data.decode("latin-1")


class ToxikkConnection(ConnectionSettings):
    port: int = Field(
        default=7777,
        title=M("Game port"),
        description=M(
            "The server must run in LAN mode (?bIsLanMatch=true) in the same network as LANPilot."
        ),
        ge=1,
        le=65535,
    )
    password: SecretStr = Field(
        title=M("Admin password"),
        description=M("AdminPassword in [Engine.AccessControl] of UDKGame.ini."),
    )


class ToxikkAdapter(GameAdapter):
    id = "toxikk"
    name = "TOXIKK"
    family = "toxikk"
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_HARD,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.CONSOLE,
            Capability.DISCOVER,
        }
    )
    connection_schema = ToxikkConnection

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, ToxikkConnection)  # noqa: S101 - see base class
        self._settings = connection
        self._session: Session | None = None
        self._refused = False
        self._idle: asyncio.TimerHandle | None = None
        self._leaving: asyncio.Task[None] | None = None
        self._spelling: dict[str, str] = {}  # map in lower case -> as the server lists it
        self._loading_until = 0.0
        self._running: tuple[str, str] | None = None  # map and game type, in lower case

    # --- status ------------------------------------------------------------------------

    async def query(self) -> ServerStatus:
        try:
            raw = await self._beacon()
        except ServerUnreachableError as exc:
            if time.monotonic() < self._loading_until:
                raise ServerUnreachableError(
                    M("The server is loading a map and does not answer meanwhile.")
                ) from exc
            raise
        self._loading_until = 0.0
        self._running = _running(raw)
        level = str(raw["map"])
        return ServerStatus(
            name=_server_name(raw) or "",
            players=max(0, int(raw["num_players"])),
            max_players=max(0, int(raw["max_players"])),
            map=(
                MapRef(self._spelling.get(level.lower(), level))
                if MAP_NAME.fullmatch(level)
                else None
            ),
            game_type=_game_name(str(raw["game_type"])),
            password_protected=bool(raw["password_protected"]),
            details=_details(raw["raw"]),
        )

    async def _beacon(self) -> dict[str, Any]:
        beacon = ToxikkBeacon(self._settings.host)
        return await query_beacon(beacon, self._settings.host, self._settings.port)

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        return [
            DiscoveredServer(
                cls.id,
                host,
                port=parsed["raw"]["hostport"],
                name=_server_name(parsed),
                game_type=_game_name(str(parsed["game_type"])),
            )
            for host, parsed in await find_beacons(ToxikkBeacon("255.255.255.255"), networks, wait)
            if 0 < parsed["raw"]["hostport"] < 65536
        ]

    # --- visits ------------------------------------------------------------------------

    @contextlib.asynccontextmanager
    async def _visit(self, *, admin: bool) -> AsyncIterator[Session]:
        """The session with the server, new or still open, and logged in if ``admin``."""
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        if admin and self._refused:
            # Do not try again: the players would see nothing but a visitor coming and going.
            raise AuthenticationError(
                M("The server refused the admin password. Edit the server to enter another one.")
            )
        # A refused password is not sent again, not even in place of a game password.
        password = "" if self._refused else self._settings.password.get_secret_value()
        try:
            if self._session is None or not self._session.alive:
                await self._leave()
                self._session = await visit(self._settings.host, self._settings.port, password)
            if admin:
                await self._session.log_in(password)
            yield self._session
        except AuthenticationError:
            self._refused = True
            await self._leave()
            raise
        finally:
            if self._session is not None:
                self._idle = asyncio.get_running_loop().call_later(IDLE_SECONDS, self._go)

    def _go(self) -> None:
        self._idle = None
        session, self._session = self._session, None
        if session is not None:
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
        # Logging in is not needed for the list; it shows at once whether the password works.
        async with self._visit(admin=True) as session:
            maps = _maps(await session.map_list())
        if not maps:
            raise ProtocolError(M("The server did not send its map list."))
        self._spelling = {item.key.lower(): item.key for item in maps}
        return maps

    async def change_map(self, target: MapRef) -> None:
        wanted = target.extra.get(GAME_CLASS_KEY, "")
        if not MAP_NAME.fullmatch(target.key) or not GAME_CLASS.fullmatch(wanted):
            raise CommandRejectedError(M("This map or game type cannot be sent to the server."))
        started = time.monotonic()
        await self._look()
        async with self._visit(admin=True) as session:
            offered = {
                (item.key.lower(), item.extra[GAME_CLASS_KEY].lower()): item
                for item in _maps(await session.map_list())
            }
            found = offered.get((target.key.lower(), wanted.lower()))
            if found is None:
                raise CommandRejectedError(
                    M(
                        "The server's map list does not have this map any more. A TOXIKK server "
                        "crashes when it is told to load a map it does not have, so LANPilot "
                        "does not try. Refresh the map list."
                    )
                )
            game_class = found.extra[GAME_CLASS_KEY]
            travel = await session.change_map(f"{found.key}?Game={game_class}")
            await self._leave()
        if not travel.map_exists:
            raise CommandRejectedError(
                M(
                    "The server's map list names a map it does not have. A TOXIKK server crashes "
                    "because of that."
                )
            )
        await self._await_map(started, (found.key.lower(), game_class.lower()))

    async def restart(self, mode: RestartMode) -> None:
        if mode is RestartMode.SOFT:
            raise UnsupportedError(M("{game} cannot restart only the round", game=self.name))
        started = time.monotonic()
        async with self._visit(admin=True) as session:
            await session.restart()
            await self._leave()
        await self._await_map(started, None)

    async def _await_map(self, started: float, wanted: tuple[str, str] | None) -> None:
        """Wait until the server is back with the ``wanted`` map and game type (``None``: the
        same again), as long as the time for an action allows. Until the countdown is over the
        beacon still names the old map; while the server loads it does not answer."""
        announced = time.monotonic()
        self._loading_until = announced + LOADING_SECONDS
        before = self._running
        again = wanted is None or wanted == before
        was_away = still_there = False
        while time.monotonic() - started < CHANGE_SECONDS:
            try:
                raw = await self._beacon()
            except ServerUnreachableError:
                # A busy server can miss a query during the countdown as well.
                was_away = was_away or time.monotonic() - announced > COUNTDOWN_SECONDS
                still_there = False
            else:
                now = _running(raw)
                if was_away if again else now == wanted:
                    self._loading_until = 0.0
                    return
                if wanted is not None and before is not None and now not in (before, wanted):
                    self._loading_until = 0.0
                    raise CommandRejectedError(
                        M("The server loaded {map} instead.", map=str(raw["map"])[:64])
                    )
                still_there = True
            await asyncio.sleep(POLL_SECONDS)
        if still_there and not again:
            self._loading_until = 0.0
            raise CommandRejectedError(M("The server announced the change but did not make it."))
        # Still loading: the next status tells.

    async def _look(self) -> None:
        """Learn what runs before a change, to recognise the change afterwards."""
        with contextlib.suppress(ServerUnreachableError):
            self._running = _running(await self._beacon())

    # --- players -----------------------------------------------------------------------

    async def list_players(self) -> Sequence[Player]:
        async with self._visit(admin=False) as session:
            return [_player(entry, session.team_of(entry)) for entry in await session.entries()]

    async def kick(self, player: Player, reason: str = "") -> None:
        async with self._visit(admin=True) as session:
            entries = await session.entries()
            entry = next((item for item in entries if str(item.id) == player.id), None)
            if entry is None or _shown_name(entry) != player.name:
                raise CommandRejectedError(M("The player has left the server."))
            if entry.admin:
                raise CommandRejectedError(M("TOXIKK does not kick administrators."))
            if not await session.kick(_kick_target(entry, entries), entry):
                raise CommandRejectedError(M("The server did not remove the player."))

    # --- console -----------------------------------------------------------------------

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
        return M(
            "The command was sent. TOXIKK writes the output only to its own log "
            "(UDKGame/Logs/Launch.log)."
        )


def _server_name(raw: Mapping[str, Any]) -> str | None:
    """The beacon has the name twice; after a map change only the property still has it."""
    for item in raw["raw"]["settings_properties"]:
        if item["id"] == SERVER_NAME_PROPERTY and isinstance(item["data"], str) and item["data"]:
            return discovery.clean_text(item["data"], MAX_NAME_LENGTH)
    return discovery.clean_text(raw["name"], MAX_NAME_LENGTH)


def _running(raw: Mapping[str, Any]) -> tuple[str, str]:
    return str(raw["map"]).lower(), str(raw["game_type"]).lower()


def _game_name(game_class: str) -> str | None:
    known = _NAMES.get(game_class.lower())
    return known or discovery.clean_text(game_class.rpartition(".")[2], MAX_NAME_LENGTH)


def _maps(votes: Sequence[tuple[str, str]]) -> list[MapRef]:
    """The entries of the map vote LANPilot can load. An entry with a name of its own hides
    its game type (the server sends the name instead), unless it is a game type's name."""
    maps: dict[tuple[str, str], MapRef] = {}
    for level, game in votes:
        game_class = _CLASSES.get(game.strip().lower(), game)
        if not MAP_NAME.fullmatch(level) or not GAME_CLASS.fullmatch(game_class):
            continue
        maps.setdefault(
            (level.lower(), game_class.lower()),
            MapRef(level, None, _game_name(game_class), {GAME_CLASS_KEY: game_class}),
        )
    return list(maps.values())


def _shown_name(entry: Entry) -> str:
    return discovery.clean_text(entry.name) or "(no name)"


def _player(entry: Entry, team: int | None) -> Player:
    side = TEAMS.get(team) if team is not None else None
    if entry.spectator:
        side = "Spectator"
    return Player(
        id=str(entry.id),
        name=_shown_name(entry),
        score=int(entry.score) if abs(entry.score) < 1e9 else None,
        ping=None if entry.bot else entry.ping,
        team=side,
        bot=entry.bot,
        can_kick=not entry.admin,
        can_ban=False,
    )


def _kick_target(entry: Entry, entries: Sequence[Entry]) -> str:
    """What to call a player so that the server finds this one and no other: it compares
    with all names first, and only then with the numbers."""
    names = [item.name.casefold() for item in entries]
    number = str(entry.id)
    if number not in names or entry.name.casefold() == number:
        return number
    if names.count(entry.name.casefold()) == 1:
        return entry.name
    raise CommandRejectedError(
        M(
            "Another player uses this player's number as a name, and the server would remove "
            "that one instead."
        )
    )


def _details(raw: Mapping[str, Any]) -> dict[str, str]:
    details: dict[str, str] = {}
    for label, key in (
        (M("Bots"), "numbots"),
        (M("Score limit"), "frag_limit"),
        (M("Time limit"), "time_limit"),
    ):
        value = raw.get(key)
        if isinstance(value, int) and 0 < value < 100_000:
            details[label] = (
                M("{minutes} min", minutes=value) if key == "time_limit" else str(value)
            )
    mutators = [discovery.clean_text(item) for item in raw.get("mutators") or []]
    if listed := [item for item in mutators if item]:
        details[M("Mutators")] = "\n".join(listed[:16])
    return details
