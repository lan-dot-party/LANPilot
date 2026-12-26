"""One visit of LANPilot to a TOXIKK server, as a spectator over the game connection.

The server replicates objects to the visitor, each on a channel of its own. This module
picks out the four kinds LANPilot needs and forgets the rest:

* the visitor's own controller (nobody else's is ever sent). Its functions are the
  administrator's commands;
* the entries of the player list, LANPilot's own among them;
* the teams;
* LANPilot's own copy of the map vote, which hands out the server's map list.

A class is recognised by the number of its default object, which counts from the start of
the game's own script package. Where that package starts depends on the packages before it,
so it is worked out from three objects whose numbers fit together: controller, player entry
and map vote. Nothing is ever called on an object that only looks like the controller.
"""

from __future__ import annotations

import contextlib
import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

from lanpilot.core.adapters import (
    AdapterError,
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.core.transports.ue3net import (
    BitReader,
    ChannelListener,
    Dialect,
    JoinRefusedError,
    NetClass,
    ObjectRef,
    Ue3Connection,
    read_fields,
    read_object,
    read_vector,
    write_call,
)
from lanpilot.games.toxikk import netfields
from lanpilot.i18n import M

DIALECT = Dialect(
    game_id=uuid.UUID("e4b6af4d-f271-4c00-9443-3982202d33ce"),
    engine_version=12791,
    oldest_version=9188,
    handshake_text="895fcf626f55798667e4e94cb7a636af %d",
)
NAME = "LANPilot"
SETTLE_SECONDS = 5.0  # until the server has sent the controller and the own player entry
# The server sends the player entries one by one within a second of the first (measured with
# six players): how long to wait at least, and without a new one.
LIST_SECONDS = 1.2
LIST_QUIET_SECONDS = 0.5
LOGIN_SECONDS = 3.0
LOGIN_MESSAGE = "logged in as a server administrator."
MAP_LIST_SECONDS = 2.0  # without a further entry; the server sends ten a second
TRAVEL_SECONDS = 2.0
KICK_SECONDS = 6.0  # a removed player's entry goes away after about two
MESSAGE_SECONDS = 0.7
FEW_OBJECTS = 5  # a server that got going sends dozens within a second
MAX_BACKLOG = 32  # bunches kept per object until its class is known
MAX_VOTES = 5000
MAX_MESSAGES = 50
# What a password may consist of to be put into the login's URL options.
URL_SAFE = re.compile(r"[A-Za-z0-9!$&()*+,.;@^_~-]{1,100}")


@dataclass
class Entry:
    """An entry of the server's player list."""

    channel: int
    id: int | None = None
    name: str = ""
    bot: bool = False
    spectator: bool = False
    admin: bool = False
    inactive: bool = False
    score: float = 0.0
    ping: int | None = None
    team: int | None = None  # channel of the team


@dataclass(frozen=True)
class Travel:
    """The server announced that it loads another map or the same one again."""

    url: str
    map_exists: bool


@dataclass
class _Object:
    number: int
    backlog: list[BitReader] = field(default_factory=list)


class Session(ChannelListener):
    def __init__(self) -> None:
        self._connection = Ue3Connection(DIALECT, self)
        self._objects: dict[int, _Object] = {}
        self._classes: dict[int, NetClass] = {}  # default object number -> class
        self._controller: int | None = None  # channel
        self._controller_class = netfields.CONTROLLERS[0]
        self._player_class = netfields.PLAYERS[self._controller_class.name]
        self._own: int | None = None  # channel of LANPilot's player entry
        self._entries: dict[int, Entry] = {}
        self._teams: dict[int, int] = {}
        self._vote: int | None = None  # channel of the own map vote
        self._vote_asked = False
        self._vote_done = False
        self._vote_games: dict[int, str] = {}
        self._vote_rows: list[tuple[str, tuple[int, ...]]] = []
        self._travels: list[Travel] = []
        self._login_sent = False
        self._introduced_at = 0.0
        self._last_entry_at = 0.0
        self.messages: list[str] = []
        self.game_class = ""

    @property
    def alive(self) -> bool:
        return self._connection.alive

    # --- visiting ----------------------------------------------------------------------

    async def open(self, host: str, port: int, options: str, *, source: str | None = None) -> None:
        """Join with the URL ``options`` and wait until the server has introduced itself."""
        try:
            await self._join(host, port, options, source)
            if not await self._connection.wait_for(self._introduced, SETTLE_SECONDS):
                if self._classes or len(self._objects) < FEW_OBJECTS:
                    raise ServerUnreachableError(M("The game server answers too slowly."))
                raise ProtocolError(
                    M(
                        "LANPilot does not know its way around this server: the game type may "
                        "come from a mod, or the game's version is another one."
                    )
                )
            self._introduced_at = time.monotonic()
        except BaseException:
            await self.close()
            raise

    async def _join(self, host: str, port: int, options: str, source: str | None) -> None:
        welcome = await self._connection.connect(host, port, options, source=source)
        self.game_class = welcome.game_class
        for name, guid in netfields.PACKAGES.items():
            if welcome.packages.get(name, b"").hex() != guid:
                raise ProtocolError(
                    M("The server runs a version of TOXIKK LANPilot does not know.")
                )

    def _introduced(self) -> bool:
        own = self._entries.get(self._own) if self._own is not None else None
        return self._controller is not None and own is not None and own.id is not None

    async def close(self) -> None:
        await self._connection.close()

    async def log_in(self, password: str) -> None:
        """Become an administrator. The server does not answer a wrong password. A right one
        shows in LANPilot's own player entry, which can take a while to arrive if a packet is
        lost, and in a message to all, which is repeated until it arrives."""
        own = self._own_entry()
        if own.admin:
            return
        if not password:
            raise AuthenticationError(M("The admin password is empty."))
        if not self._login_sent:  # not again after an interrupted attempt
            self._login_sent = True
            self._call("ServerAdminLogin", password)
        if not await self._connection.flushed(LOGIN_SECONDS):
            raise ServerUnreachableError(M("The game server stopped answering."))
        if not await self._connection.wait_for(lambda: own.admin, LOGIN_SECONDS):
            raise AuthenticationError(M("The server refused the admin password."))

    def _heard(self, sender: object, text: str) -> None:
        own = self._entries.get(self._own) if self._own is not None else None
        if own is not None and sender == ObjectRef(channel=own.channel) and text == LOGIN_MESSAGE:
            own.admin = True
        if len(self.messages) < MAX_MESSAGES:
            self.messages.append(text)

    def _own_entry(self) -> Entry:
        entry = self._entries.get(self._own) if self._own is not None else None
        if entry is None:
            raise ProtocolError(M("The server closed the object LANPilot wanted to use."))
        return entry

    def _call(self, function: str, *arguments: str | bool) -> None:
        if self._controller is None:
            raise ProtocolError(M("The server closed the object LANPilot wanted to use."))
        self._connection.call(
            self._controller, write_call(self._controller_class, function, *arguments)
        )

    # --- commands (after log_in) -------------------------------------------------------

    async def change_map(self, url: str) -> Travel:
        return await self._travel("ServerChangeMap", url)

    async def restart(self) -> Travel:
        return await self._travel("ServerRestartMap")

    async def _travel(self, function: str, *arguments: str) -> Travel:
        self._travels.clear()
        self._call(function, *arguments)
        if not await self._connection.wait_for(lambda: bool(self._travels), TRAVEL_SECONDS):
            raise CommandRejectedError(
                M("The server did not start the change. It may be changing the map already.")
            )
        return self._travels[-1]

    async def kick(self, target: str, entry: Entry) -> bool:
        """Remove a player by number or name; whether the entry is gone afterwards."""
        self._call("ServerKickBan", target, False)
        return await self._connection.wait_for(
            lambda: self._entries.get(entry.channel) is not entry or entry.inactive, KICK_SECONDS
        )

    async def command(self, line: str) -> list[str]:
        """Run a console command; messages the server sent to LANPilot shortly after."""
        self.messages.clear()
        self._call("ServerAdmin", line)
        await self._connection.flushed(LOGIN_SECONDS)
        try:
            await self._connection.wait_for(lambda: False, MESSAGE_SECONDS)
        except ServerUnreachableError:
            if not self.messages:
                raise
        return list(self.messages)

    # --- what the server told ----------------------------------------------------------

    async def entries(self) -> list[Entry]:
        """The player list without LANPilot itself and players who have left. Waits after
        joining until it is complete."""
        while True:
            now = time.monotonic()
            missing = max(
                self._introduced_at + LIST_SECONDS - now,
                self._last_entry_at + LIST_QUIET_SECONDS - now
                if now < self._introduced_at + 2 * LIST_SECONDS
                else 0.0,
            )
            if missing <= 0:
                break
            await self._connection.wait_for(lambda: False, missing)
        return [
            entry
            for entry in self._entries.values()
            if entry.channel != self._own and entry.id is not None and not entry.inactive
        ]

    def team_of(self, entry: Entry) -> int | None:
        return self._teams.get(entry.team) if entry.team is not None else None

    async def map_list(self) -> list[tuple[str, str]]:
        """Map and game type (a class, or the name an entry was given) of every entry of the
        server's map vote. Can be called again after it was interrupted: what the server
        sends in the meantime is kept."""
        if not await self._connection.wait_for(lambda: self._vote is not None, MAP_LIST_SECONDS):
            raise ProtocolError(M("The server did not send its map list."))
        if not self._vote_asked and self._vote is not None:
            self._vote_asked = True
            self._connection.call(self._vote, write_call(netfields.MAP_VOTE, "ServerClientIsReady"))
        while not self._vote_done:
            if not await self._more_votes(len(self._vote_rows)):
                self._vote_asked = False
                raise ProtocolError(M("The server did not send its map list."))
        found: dict[tuple[str, str], None] = {}
        for name, choices in self._vote_rows:
            for number in choices:
                game = self._vote_games.get(number, "")
                if name and game:
                    found[(name, game)] = None
        return list(found)

    async def _more_votes(self, known: int) -> bool:
        return await self._connection.wait_for(
            lambda: self._vote_done or len(self._vote_rows) > known, MAP_LIST_SECONDS
        )

    # --- channels ----------------------------------------------------------------------

    def opened(self, channel: int, data: BitReader) -> None:
        reference = read_object(data)
        if reference.number is None:
            return
        self._objects[channel] = _Object(reference.number, [data])
        if not self._classes:
            self._recognise()
        else:
            self._introduce(channel)

    def received(self, channel: int, data: BitReader) -> None:
        thing = self._objects.get(channel)
        if thing is None:
            return
        net_class = self._class_of(channel)
        if net_class is not None:
            self._read(channel, net_class, data)
        elif not self._classes and len(thing.backlog) < MAX_BACKLOG:
            thing.backlog.append(data)

    def closed(self, channel: int) -> None:
        self._objects.pop(channel, None)
        self._entries.pop(channel, None)
        self._teams.pop(channel, None)
        if channel == self._controller:
            self._controller = None
        if channel == self._vote:
            self._vote = None

    def _class_of(self, channel: int) -> NetClass | None:
        if channel == self._controller:
            return self._controller_class if self._classes else None
        thing = self._objects.get(channel)
        return self._classes.get(thing.number) if thing else None

    def _recognise(self) -> None:
        """Find the start of the game's package: where a controller, a player entry and a map
        vote fit together. Two of them would not be enough, objects of the map have numbers in
        a row; and the order says nothing, as a lost packet lets later objects arrive first."""
        numbers = {thing.number for thing in self._objects.values()}
        for controller in netfields.CONTROLLERS:
            player = netfields.PLAYERS[controller.name]
            for channel, thing in self._objects.items():
                start = thing.number - controller.default_object
                if start < 0 or not numbers.issuperset(
                    (start + player.default_object, start + netfields.MAP_VOTE.default_object)
                ):
                    continue
                self._controller = channel
                self._controller_class, self._player_class = controller, player
                self._classes = {
                    start + known.default_object: known
                    for known in (player, netfields.TEAM, netfields.MAP_VOTE)
                }
                for known_channel in list(self._objects):
                    with contextlib.suppress(ProtocolError):  # one unreadable object, not all
                        self._introduce(known_channel)
                return

    def _introduce(self, channel: int) -> None:
        """Read what was kept for an object, now that its class is known."""
        thing = self._objects[channel]
        backlog, thing.backlog = thing.backlog, []
        net_class = self._class_of(channel)
        if net_class is None:
            return
        first, *others = backlog
        read_vector(first)  # where the object is
        if net_class is self._player_class:
            self._entries[channel] = Entry(channel)
            self._last_entry_at = time.monotonic()
        if channel == self._controller:
            # The first bunch goes on with the orientation; nothing in it matters here.
            first = BitReader(0, 0)
        for data in (first, *others):
            self._read(channel, net_class, data)

    def _read(self, channel: int, net_class: NetClass, data: BitReader) -> None:
        for name, value in read_fields(data, net_class):
            if channel == self._controller:
                self._read_controller(name, value)
            elif net_class is self._player_class:
                self._read_entry(self._entries[channel], name, value)
            elif net_class is netfields.TEAM:
                if name == "TeamIndex" and isinstance(value, int):
                    self._teams[channel] = value
            else:
                self._read_vote(channel, name, value)

    def _read_controller(self, name: str, value: object) -> None:
        match name, value:
            case "PlayerReplicationInfo", ObjectRef(channel=int(channel)):
                self._own = channel
            case "ClientTravel", (url, _, _, package):
                self._travels[:] = [
                    Travel(
                        url if isinstance(url, str) else "",
                        isinstance(package, tuple) and any(package),
                    )
                ]
            case "ClientMessage", (str(text), *_):
                self._heard(None, text)
            case "TeamMessage", (sender, str(text), *_):
                self._heard(sender, text)

    @staticmethod
    def _read_entry(entry: Entry, name: str, value: object) -> None:
        match name, value:
            case "PlayerID", int(number):
                entry.id = number
            case "PlayerName", str(text):
                entry.name = text
            case "bBot", bool(flag):
                entry.bot = flag
            case "bOnlySpectator", bool(flag):
                entry.spectator = flag
            case "bAdmin", bool(flag):
                entry.admin = flag
            case "bIsInactive", bool(flag):
                entry.inactive = flag
            case "Score", float(score):
                entry.score = score
            case "Ping", int(quarter):
                entry.ping = quarter * 4  # sent in units of 4 ms
            case "Team", ObjectRef(channel=channel):
                entry.team = channel

    def _read_vote(self, channel: int, name: str, value: object) -> None:
        match name, value:
            # Every visitor's vote is announced, but only the own one names its owner.
            case "Owner", ObjectRef(channel=owner) if owner == self._controller:
                self._vote = channel
            case "ClientReceiveVoteOptions", (first, _, tuple(games)):
                for index, game in enumerate(games):
                    if isinstance(game, str) and game:
                        self._vote_games[(first if isinstance(first, int) else 0) + index] = game
            case "ClientReceiveMapVoteData", ((str(level), _, tuple(cells)),):
                # A cell is the number of the entry plus one, and its votes.
                choices = tuple(index for index, cell in enumerate(cells) if _entry_number(cell))
                if len(self._vote_rows) < MAX_VOTES:
                    self._vote_rows.append((level, choices))
            case "ClientBeginVoting", _ if self._vote_asked and self._vote_rows:
                self._vote_done = True


async def visit(host: str, port: int, password: str, *, source: str | None = None) -> Session:
    """Join a server as a spectator, with the admin password only if the server asks for a
    game password (it accepts the administrator's in its place)."""
    options = f"?Name={NAME}?SpectatorOnly=1"
    session = Session()
    try:
        await session.open(host, port, options, source=source)
    except JoinRefusedError as exc:
        if not exc.reason.endswith("AccessControl.NeedPassword"):
            raise _explained(exc) from exc
    else:
        return session
    if not password:
        raise AuthenticationError(M("The server refused the admin password."))
    if not URL_SAFE.fullmatch(password):
        raise CommandRejectedError(  # not a refused password: nothing was sent
            M(
                "The server has a game password. LANPilot can only join it if the admin password "
                "has no spaces and none of these characters: {characters}",
                characters='? = # % / : \\ "',
            )
        )
    session = Session()
    try:
        await session.open(host, port, f"{options}?Password={password}", source=source)
    except JoinRefusedError as exc:
        raise _explained(exc) from exc
    return session


def _entry_number(cell: object) -> object:
    return cell[0] if isinstance(cell, Sequence) else 0


def _explained(refusal: JoinRefusedError) -> AdapterError:
    """What a refusal means and what to do about it."""
    reason = refusal.reason
    if reason.endswith("MaxedOutMessage"):
        return CommandRejectedError(
            M(
                "All spectator places of the server are taken. LANPilot needs one "
                "(MaxSpectators in UDKGame.ini)."
            )
        )
    if reason.endswith(("AccessControl.WrongPassword", "AccessControl.NeedPassword")):
        return AuthenticationError(M("The server refused the admin password."))
    if reason.endswith(("AccessControl.IPBanned", "AccessControl.SessionBanned")):
        return CommandRejectedError(M("The server has banned the address of LANPilot."))
    if reason.endswith("SteamClientRequired") or "requires authentication" in reason:
        return CommandRejectedError(
            M(
                "The server runs in internet mode and wants a Steam login, which LANPilot "
                "cannot give. Start it with ?bIsLanMatch=true."
            )
        )
    return refusal
