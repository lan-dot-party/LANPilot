"""What LANPilot says to an Unreal Tournament 4 server over the game's own connections.

* :func:`query_info` asks the server's beacon, as the game's server browser does. That needs
  no visit to the game and no password.
* :class:`Session` is one visit as a spectator. The functions of its own controller are the
  game's remote console ("Rcon"), which only exists inside the game.

Functions have numbers that follow from the whole class, so they belong to one version of the
game. There has been none after 3525360, and a server of another version refuses the visit.
Protocol facts: docs/protocols/unreal-tournament-4.md.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from lanpilot.core.adapters import (
    AdapterError,
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.core.transports.ue3net import BitReader, JoinRefusedError
from lanpilot.core.transports.ue4net import (
    Appearance,
    ObjectListener,
    Ue4Connection,
    read_blocks,
    read_calls,
    read_packed,
    read_properties,
    write_call,
)
from lanpilot.i18n import M

VERSION = 3525360
NAME = "LANPilot"

BEACON = "UTServerBeaconClient"
BEACON_FIELDS = 27
REQUEST_INFO, RECEIVE_INFO = 22, 16

CONTROLLER = "Default__UTPlayerController"
CONTROLLER_FIELDS = 189
CLIENT_TRAVEL = 56
CLIENT_SAY = 93
RCON_AUTH, RCON_EXEC, RCON_KICK, RCON_MESSAGE, RCON_NEXT_MAP = 100, 102, 103, 104, 162

# Properties by number, as far as they can be told. Before these come those every object has,
# of which only the owner (5) was ever sent for a player or the state of the game.
PLAYER = "Default__UTPlayerState"
OWNER, SCORE, PING, PLAYER_NAME, IS_BOT, IS_INACTIVE, IS_SPECTATOR = 5, 16, 17, 18, 21, 22, 24
PLAYER_KINDS = {
    OWNER: "object",
    SCORE: "float",
    PING: "byte",
    PLAYER_NAME: "string",
    19: "int",  # a number the server gave the player; bots have none
    20: "bool",  # from the level before
    IS_BOT: "bool",
    IS_INACTIVE: "bool",  # has left
    23: "bool",  # watches at the moment
    IS_SPECTATOR: "bool",  # came to watch
    25: "int",
}
GAME_STATE = re.compile(r"Default__\w*GameState(?:_C)?")  # every game type has its own
MATCH_STATE = 20
GAME_KINDS = {
    OWNER: "object",
    16: "object",
    17: "object",
    18: "bool",
    19: "float",
    MATCH_STATE: "name",
    21: "int",
}

INFO_SECONDS = 2.0
GOODBYE_SECONDS = 0.3  # to the beacon, where nobody waits for the place
SETTLE_SECONDS = 4.0  # until the server has sent the controller
STATE_SECONDS = 1.0  # and the state of the game, which a mod can have replaced
# The server sends the player entries within half a second: how long to wait at least, and
# without a new one.
LIST_SECONDS = 1.0
LIST_QUIET_SECONDS = 0.4
ANSWER_SECONDS = 3.0
TRAVEL_SECONDS = 2.0
KICK_SECONDS = 6.0  # a removed player is gone after two or three
MESSAGE_SECONDS = 0.5
MAX_MESSAGES = 50
MAX_ENTRIES = 1000
RULE_TEXT = 4000
# What a game password may consist of to be put into the options of the login.
URL_SAFE = re.compile(r"[A-Za-z0-9!$&()*+,.;@^_~-]{1,100}")


@dataclass(frozen=True)
class Info:
    """What the beacon tells."""

    rules: dict[str, str]
    players: tuple[str, ...]  # with bots, without spectators
    name: str
    level: str


@dataclass
class Entry:
    """An entry of the server's player list."""

    name: str = ""
    bot: bool = False
    spectator: bool = False
    inactive: bool = False
    score: float = 0.0
    ping: int | None = None  # milliseconds
    owner: int = 0


class _Beacon(ObjectListener):
    def __init__(self) -> None:
        self.channel: int | None = None
        self.answer: BitReader | None = None

    def appeared(self, channel: int, thing: Appearance, data: BitReader) -> None:
        if self.channel is None:
            self.channel = channel

    def received(self, channel: int, data: BitReader) -> None:
        if channel != self.channel:
            return
        for properties, block in read_blocks(data):
            if properties:
                continue
            for number, parameters in read_calls(block, BEACON_FIELDS):
                if number == RECEIVE_INFO and self.answer is None:
                    self.answer = parameters


async def query_info(host: str, port: int) -> Info:
    """Ask the beacon on ``port``, which is not the game's own port."""
    listener = _Beacon()
    connection = Ue4Connection(VERSION, listener, beacon=BEACON, timeout_seconds=INFO_SECONDS)
    try:
        await connection.connect(host, port, "")
        if not await connection.wait_for(lambda: listener.channel is not None, INFO_SECONDS):
            raise ServerUnreachableError(M("The game server did not answer."))
        assert listener.channel is not None  # noqa: S101 - just waited for
        connection.call(listener.channel, write_call(REQUEST_INFO, BEACON_FIELDS))
        if not await connection.wait_for(lambda: listener.answer is not None, INFO_SECONDS):
            raise ServerUnreachableError(M("The game server did not answer."))
    finally:
        await connection.close(GOODBYE_SECONDS)
    assert listener.answer is not None  # noqa: S101 - just waited for
    return read_info(listener.answer)


def read_info(answer: BitReader) -> Info:
    if not answer.bit():
        return Info({}, (), "", "")
    rules, players, name, level = (answer.string()[:RULE_TEXT] for _ in range(4))
    words = rules.split("\t")
    columns = players.split("\t")  # name, score, number of the account
    return Info(
        dict(zip(words[::2], words[1::2], strict=False)),
        tuple(columns[: len(columns) // 3 * 3 : 3]),
        name.strip(),
        level,
    )


class Session(ObjectListener):
    def __init__(self) -> None:
        self._connection = Ue4Connection(VERSION, self)
        self._controller: int | None = None  # channel
        self._controller_number = 0
        self._state: int | None = None  # channel of the state of the game
        self._entries: dict[int, Entry] = {}  # by channel
        self._travels: list[str] = []
        self._opened_at = 0.0
        self._last_entry_at = 0.0
        self._admin = False
        self.messages: list[str] = []
        self.level = ""  # path, e.g. /Game/RestrictedAssets/Maps/DM-Chill
        self.game_class = ""  # e.g. UTDMGameMode
        self.match_state = ""

    @property
    def alive(self) -> bool:
        return self._connection.alive

    # --- visiting ----------------------------------------------------------------------

    async def open(self, host: str, port: int, options: str) -> None:
        """Join with the URL ``options`` and wait until the server has introduced itself."""
        try:
            welcome = await self._connection.connect(host, port, options)
            self.level = welcome.level
            self.game_class = welcome.game_class.rpartition(".")[2]
            if not await self._connection.wait_for(
                lambda: self._controller is not None, SETTLE_SECONDS
            ):
                raise ServerUnreachableError(M("The game server answers too slowly."))
            await self._connection.wait_for(lambda: bool(self.match_state), STATE_SECONDS)
            self._opened_at = time.monotonic()
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        await self._connection.close()

    async def log_in(self, password: str) -> None:
        if self._admin:
            return
        if not password:
            raise AuthenticationError(M("The Rcon password is empty."))
        answer = await self._ask(RCON_AUTH, password, answers=("Rcon ",))
        if "authenticated" not in answer or "not authenticated" in answer:
            raise AuthenticationError(M("The server refused the Rcon password."))
        self._admin = True

    # --- commands (after log_in) -------------------------------------------------------

    async def has_map(self, path: str) -> bool:
        """Whether the server has this map. Asking makes it the next one after this match."""
        answer = await self._ask(RCON_NEXT_MAP, path, answers=("Next map set to", "exist"))
        return answer.startswith("Next map set to")

    async def travel(self, url: str) -> None:
        """Load ``url``. The server tells its visitors and starts four seconds later."""
        self._travels.clear()
        self._call(RCON_EXEC, f"servertravel {url}")
        if not await self._connection.wait_for(lambda: bool(self._travels), TRAVEL_SECONDS):
            raise CommandRejectedError(
                M("The server did not start the change. It may be changing the map already.")
            )

    async def kick(self, entry: Entry) -> bool:
        """Remove everybody called like ``entry``; whether the entry is gone afterwards."""
        self._call(RCON_KICK, entry.name, False, "Removed by an administrator")
        return await self._connection.wait_for(
            lambda: entry.inactive or all(item is not entry for item in self._entries.values()),
            KICK_SECONDS,
        )

    async def message(self, text: str) -> None:
        self._call(RCON_MESSAGE, "", text)
        await self._delivered()

    async def command(self, line: str) -> list[str]:
        """Run a console command; what the server wrote to LANPilot shortly after."""
        self.messages.clear()
        self._call(RCON_EXEC, line)
        await self._delivered()
        await self._connection.wait_for(lambda: False, MESSAGE_SECONDS)
        return list(self.messages)

    async def _delivered(self) -> None:
        if not await self._connection.flushed(ANSWER_SECONDS):
            raise ServerUnreachableError(M("The game server stopped answering."))

    async def _ask(self, function: int, argument: str, *, answers: tuple[str, ...]) -> str:
        self.messages.clear()

        def answer() -> str | None:
            found = (text for text in self.messages if any(part in text for part in answers))
            return next(found, None)

        self._call(function, argument)
        if not await self._connection.wait_for(lambda: answer() is not None, ANSWER_SECONDS):
            raise ServerUnreachableError(M("The game server did not answer."))
        return answer() or ""

    def _call(self, function: int, *arguments: str | bool) -> None:
        if self._controller is None:
            raise ProtocolError(M("The server closed the object LANPilot wanted to use."))
        self._connection.call(self._controller, write_call(function, CONTROLLER_FIELDS, *arguments))

    # --- what the server told ----------------------------------------------------------

    async def entries(self) -> list[Entry]:
        """The player list without LANPilot itself. Waits after joining until it is complete."""
        while True:
            now = time.monotonic()
            missing = max(
                self._opened_at + LIST_SECONDS - now,
                self._last_entry_at + LIST_QUIET_SECONDS - now
                if now < self._opened_at + 2 * LIST_SECONDS
                else 0.0,
            )
            if missing <= 0:
                break
            await self._connection.wait_for(lambda: False, missing)
        return [
            entry
            for entry in self._entries.values()
            if entry.name and not entry.inactive and entry.owner != self._controller_number
        ]

    # --- channels ----------------------------------------------------------------------

    def appeared(self, channel: int, thing: Appearance, data: BitReader) -> None:
        if thing.kind == CONTROLLER and self._controller is None:
            self._controller, self._controller_number = channel, thing.number
        elif GAME_STATE.fullmatch(thing.kind):
            self._state = channel
        elif thing.kind == PLAYER and len(self._entries) < MAX_ENTRIES:
            self._entries[channel] = Entry()
            self._last_entry_at = time.monotonic()
        self.received(channel, data)

    def received(self, channel: int, data: BitReader) -> None:
        entry = self._entries.get(channel)
        if entry is None and channel not in (self._controller, self._state):
            return
        for properties, block in read_blocks(data):
            if entry is not None and properties:
                _update(entry, read_properties(block, PLAYER_KINDS))
            elif channel == self._state and properties:
                state = read_properties(block, GAME_KINDS).get(MATCH_STATE)
                if isinstance(state, str):
                    self.match_state = state
            elif channel == self._controller and not properties:
                for number, parameters in read_calls(block, CONTROLLER_FIELDS):
                    self._called(number, parameters)

    def _called(self, number: int, parameters: BitReader) -> None:
        if number == CLIENT_SAY:
            if parameters.bit():
                read_packed(parameters)  # who speaks; nobody for answers of the console
            text = parameters.string() if parameters.bit() else ""
            if len(self.messages) < MAX_MESSAGES:
                self.messages.append(text)
        elif number == CLIENT_TRAVEL:
            self._travels.append(parameters.string() if parameters.bit() else "")

    def closed(self, channel: int) -> None:
        self._entries.pop(channel, None)
        if channel == self._controller:
            self._controller = None


def _update(entry: Entry, values: dict[int, object]) -> None:
    for number, value in values.items():
        match number, value:
            case _, str(text) if number == PLAYER_NAME:
                entry.name = text
            case _, bool(flag) if number == IS_BOT:
                entry.bot = flag
            case _, bool(flag) if number == IS_INACTIVE:
                entry.inactive = flag
            case _, bool(flag) if number == IS_SPECTATOR:
                entry.spectator = flag
            case _, float(score) if number == SCORE:
                entry.score = score
            case _, int(quarter) if number == PING:
                entry.ping = quarter * 4  # sent in units of 4 ms
            case _, int(owner) if number == OWNER:
                entry.owner = owner


async def visit(host: str, port: int, password: str = "") -> Session:
    """Join a server as a spectator, with the password for players if it has one."""
    options = f"?Name={NAME}?VersionCheck=1?SpectatorOnly=1"
    if password:
        if not URL_SAFE.fullmatch(password):
            raise CommandRejectedError(
                M(
                    "The game password must have no spaces and none of these characters: "
                    "{characters}",
                    characters='? = # % / : \\ "',
                )
            )
        options += f"?Password={password}"
    session = Session()
    try:
        await session.open(host, port, options)
    except JoinRefusedError as exc:
        raise _explained(exc) from exc
    return session


def _explained(refusal: JoinRefusedError) -> AdapterError:
    """What a refusal means and what to do about it."""
    match refusal.reason:
        case "NOTLOGGEDIN":
            return CommandRejectedError(
                M(
                    "The server wants an Epic account, which LANPilot does not have. Start it "
                    "with -Lan."
                )
            )
        case "NEEDPASS":
            return AuthenticationError(
                M("The server has a password for players. LANPilot needs it as well.")
            )
        case "BANNED":
            return CommandRejectedError(M("The server has banned the address of LANPilot."))
        case reason if "full" in reason.lower():
            return CommandRejectedError(
                M(
                    "All spectator places of the server are taken. LANPilot needs one "
                    "(?MaxSpectators= on the server's command line)."
                )
            )
    return refusal
