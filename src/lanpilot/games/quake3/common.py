"""What the games of the Quake 3 engine family share: status from ``getstatus``, control
over RCON, maps per game type, players from ``status`` and the LAN scan.

Protocol facts and how they were measured: docs/games/quake3.md. Each game sets:

* ``game_types``: game type code (the value of ``g_gametype``) -> display name. The map
  list holds every map once per game type, like the Unreal adapters, and a change sets
  ``g_gametype`` before loading the map;
* ``_reported_maps()``: the maps the server has (``dir`` where the engine has it, the
  catalogue and the map rotation where it does not);
* ``_limit_fields()``: the limits of a game type and the cvars behind them;
* the restart commands and the kick command; ``BAN`` only where the game can ban by IP
  address.
"""

from __future__ import annotations

import asyncio
import ipaddress
import itertools
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from ipaddress import IPv4Network
from typing import ClassVar

from pydantic import Field, SecretStr

from lanpilot.core import discovery
from lanpilot.core.adapters import (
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
    answer_lines,
)
from lanpilot.core.transports.quake3 import (
    HEADER,
    TO_SERVER,
    Pace,
    Quake3Rcon,
    StatusResponse,
    get_status,
    parse_status_response,
    strip_colors,
    without_direction,
)
from lanpilot.games.quake3.commands import VARIABLE, parse_commands, parse_variables, reported_total
from lanpilot.i18n import M

# Map names as they occur in practice ("q3dm17", "pro-q3dm6", "mp_crash_snow", Medal of Honor's
# "dm/mohdm1"). Everything that goes into a console command is checked against this.
MAP_NAME = re.compile(r"(?:[A-Za-z0-9_-]{1,32}/){0,2}[A-Za-z0-9_-]{1,64}")
GAME_TYPE_CODE = re.compile(r"[A-Za-z0-9_]{1,32}")
SLOT = re.compile(r"[0-9]{1,3}", re.ASCII)
GAME_TYPE_KEY = "gametype"  # MapRef.extra: the g_gametype value to set
QUERY_TIMEOUT_SECONDS = 3.0
LEVEL_LOAD_SECONDS = 15.0
MAX_NAME_LENGTH = 100
MAX_MAPS = 2000
MAX_STATUS_COLUMNS = 8  # fields on either side of the name in a status row (CoD4X: 5 and 4)
# What a kick reason may contain: it becomes part of a console command. CoD4X itself
# forbids " ; % / \ in reasons.
UNSAFE_IN_MESSAGE = re.compile(r"[^A-Za-z0-9 .,!?()_-]")
MAX_MESSAGE_LENGTH = 64
# "Can't find map maps/nosuchmap.bsp" (Quake 3, CoD 1); "^1Error: Can't find map x" (CoD4X).
# Where Call of Duty 2 and World at War keep the settings people look for.
LETTER_LOSS_PATTERNS = ("g_*", "scr_*", "sv_*")
MISSING_MAP = "Can't find map"
# A cvar as the console prints it: "name" is:"value^7" default:"..." (Quake 3, CoD 1) or
# "name" is: "value^7" default: "..." (CoD4X); the older and newer engines leave out the colon.
CVAR_VALUE = re.compile(r'"(?P<name>[A-Za-z0-9_]{1,64})" is:? ?"(?P<value>[^"]*)"')

# What LANPilot puts into "nextmap", which the game runs when the match is over.
NEXT_MAP = re.compile(
    r"(?P<before>(?:kick allbots; )?(?:g_userTimeLimit [0-9]{1,6}; )?)"
    r"(?:g_gametype (?P<code>[A-Za-z0-9_]{1,32}); )?"
    r"map (?P<map>[A-Za-z0-9_/-]{1,130})"
)
# A value of "nextmap" that can be put back: it travels between quotation marks.
NEXT_COMMAND = re.compile(r'[^"\r\n\x00]{0,250}')


class Quake3Connection(ConnectionSettings):
    port: int = Field(
        default=27960,
        title=M("Port"),
        description=M("The game port; status and RCON use it too."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"),
        description=M("The value of rconpassword (rcon_password on CoD4) in the server's config."),
    )


@dataclass(frozen=True)
class StatusEntry:
    """One row of the answer to ``status``."""

    slot: str
    name: str  # colour codes removed
    score: int | None
    ping: int | None
    address: str


def parse_status(answer: str) -> list[StatusEntry]:
    """The player rows of ``status``.

    The engines differ in their columns (Quake 3: num score ping name lastmsg address qport
    rate; CoD 1 adds guid before the name, CoD4X playerid and steamid; Return to Castle
    Wolfenstein: cl score ping name address rate), so the header line says how many fields come
    before and after the name and which one is the address. The name itself may contain spaces;
    the fields around it never do.
    """
    before = after = address = None
    rows: list[StatusEntry] = []
    for line in answer_lines(answer):
        words = line.split()
        if words[:3] in (["num", "score", "ping"], ["cl", "score", "ping"]) and "name" in words:
            before = words.index("name")
            after = len(words) - before - 1
            address = words.index("address") - before - 1 if "address" in words[before:] else None
            if before > MAX_STATUS_COLUMNS or after > MAX_STATUS_COLUMNS:
                before = after = None  # not a header any engine prints
            continue
        if before is None or after is None or not words or not SLOT.fullmatch(words[0]):
            continue
        if len(words) < before + after:
            continue
        match = re.fullmatch(
            r"\s*" + r"(\S+)\s+" * before + r"(.*?)" + r"\s+(\S+)" * after + r"\s*", line
        )
        if match is None:
            continue
        fields = match.groups()
        head, name, tail = fields[:before], fields[before], fields[before + 1 :]
        rows.append(
            StatusEntry(
                slot=head[0],
                name=strip_colors(name).strip()[:MAX_NAME_LENGTH],
                score=_int(head[1]),
                ping=_int(head[2]),  # "CNCT" or "ZMBI" while connecting or leaving
                # iortcw prints a colour code in front of the address.
                address="" if address is None else strip_colors(tail[address]),
            )
        )
    return rows


def cvar_value(answer: str, name: str) -> str | None:
    """The value of a cvar from the console's answer to its name."""
    for match in CVAR_VALUE.finditer(answer):
        if match["name"].lower() == name.lower():
            value = match["value"]
            return value[:-2] if value.endswith("^7") else value
    return None


def rotation_maps(rotation: str) -> list[str]:
    """Map names from a ``sv_mapRotation`` value: ``gametype war map mp_crash map ...``."""
    words = rotation.split()
    names: dict[str, None] = {}
    for word, following in itertools.pairwise(words):
        if word.lower() == "map" and MAP_NAME.fullmatch(following):
            names.setdefault(following)
    return list(names)


def rotation_entries(rotation: str) -> list[tuple[str | None, str]]:
    """Game type code and map of every entry of a ``sv_mapRotation`` value: ``gametype war map
    mp_crash map mp_vacant ...``. The code is ``None`` where the rotation names none before the
    first map: such a map keeps the game type that runs."""
    entries: list[tuple[str | None, str]] = []
    code: str | None = None
    words = iter(rotation.split())
    for word in words:  # like the game, which passes over words it does not know
        if word.lower() == "gametype" and GAME_TYPE_CODE.fullmatch(following := next(words, "")):
            code = following.lower()
        elif word.lower() == "map" and MAP_NAME.fullmatch(following := next(words, "")):
            entries.append((code, following))
    return entries


def bounded_rotation(value: str, most: int) -> str:
    if len(value) > most:
        raise CommandRejectedError(
            M(
                "The rotation is too long for this game's remote control ({length} of at most "
                "{most} characters). Take out some maps, or sort the maps by game type.",
                length=len(value),
                most=most,
            )
        )
    return value


def rotation_text(entries: Sequence[tuple[str | None, str]], *, short: bool = False) -> str:
    """The value of ``sv_mapRotation``. Every entry names its game type, so that a map change by
    hand to another one does not carry over; ``short`` names it only where it changes."""
    parts: list[str] = []
    before: str | None = None
    for code, name in entries:
        if code is not None and not (short and code == before):
            parts.append(f"gametype {code}")
        parts.append(f"map {name}")
        before = code
    return " ".join(parts)


def directory_maps(listing: str, extension: str = "bsp") -> list[str]:
    """Map names from the answer to ``dir <folder> <extension>``, in the server's order."""
    names: dict[str, None] = {}
    for line in listing.splitlines():
        name, dot, found = line.strip().rpartition(".")
        if dot and found.lower() == extension and MAP_NAME.fullmatch(name):
            names.setdefault(name)
    return list(names)


def ip_of(address: str) -> str | None:
    """The IPv4 address in "10.0.0.5:27960"; ``None`` for "bot", "localhost" and the like."""
    host, _, _ = address.rpartition(":")
    try:
        return str(ipaddress.IPv4Address(host or address))
    except ValueError:
        return None


def safe_message(text: str) -> str:
    """A kick reason reduced to characters that cannot change the command."""
    return " ".join(UNSAFE_IN_MESSAGE.sub("", text).split())[:MAX_MESSAGE_LENGTH]


# German letters have two-letter spellings; what else is not ASCII loses its accents.
ASCII_SPELLING = str.maketrans(
    {"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss", "€": "EUR"}
)


def chat_text(text: str) -> str:
    """A chat message in the characters all of these engines show (Quake 3 prints a dot for
    anything beyond ASCII). The console drops what follows ``//``, and the message travels
    between quotation marks."""
    text = unicodedata.normalize("NFKD", text.translate(ASCII_SPELLING))
    text = text.encode("ascii", "ignore").decode()
    text = re.sub(r"\bhttps?://", "", text, flags=re.IGNORECASE)
    text = text.translate({ord('"'): "'", ord(";"): ",", ord("\\"): "/", ord("%"): None})
    return re.sub(r"/[/*]+", "/", text).strip()


def _int(value: str) -> int | None:
    return int(value) if re.fullmatch(r"-?[0-9]{1,9}", value) else None


class Quake3FamilyAdapter(GameAdapter):
    """Everything is in here; the games set their attributes and ``_reported_maps()``."""

    family = "quake3"
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_SOFT,
            Capability.RESTART_HARD,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.DISCOVER,
            Capability.LIMITS,
            Capability.CHAT,
        }
    )
    connection_schema: ClassVar[type[ConnectionSettings]] = Quake3Connection
    rcon_class: ClassVar[type[Quake3Rcon]] = Quake3Rcon
    #: g_gametype value -> display name; empty for a game that has no game types. The first one is
    #: used when the status names none.
    game_types: ClassVar[Mapping[str, str]]
    #: Restarts: the console command, or None for "load the current map again".
    soft_restart: ClassVar[str | None] = "map_restart"
    hard_restart: ClassVar[str | None] = None
    #: The command that lists the variables.
    variable_list: ClassVar[str] = "cvarlist"
    #: What one of its lines looks like.
    variable_line: ClassVar[re.Pattern[str]] = VARIABLE
    #: Whether an answer in several packets lacks a letter at every border between them.
    loses_letters: ClassVar[bool] = False
    #: What a player is named by in commands.
    player_number: ClassVar[re.Pattern[str]] = SLOT
    #: Whether the kick command takes a reason after the slot (CoD4X).
    kick_takes_reason: ClassVar[bool] = False
    #: The password flag when getstatus names none: CoD4X sends "pswrd" only when it is 1.
    open_without_flag: ClassVar[str | None] = None
    #: Pause between RCON commands: Quake 3, CoD 1 and WaW drop commands less than 500 ms
    #: apart (measured: 550 ms was enough, 500 ms not always).
    rcon_interval_seconds: ClassVar[float] = 0.7
    #: How many packets the server takes at once before it wants the pause. Above 1 it counts
    #: status queries, too.
    rcon_burst: ClassVar[int] = 1
    #: How long to wait for more output after the last packet (there is no end marker).
    rcon_quiet_seconds: ClassVar[float] = 0.3
    #: Medal of Honor marks the direction of every packet with a byte of its own.
    direction_byte: ClassVar[bool] = False
    #: The game types (g_gametype values, separated by spaces) of stock maps that are not made for
    #: all of them. Other maps are offered with every game type.
    map_game_types: ClassVar[Mapping[str, str]] = {}
    #: Beginnings to ask for one by one where the list of all variables is too long to arrive.
    variable_patterns: ClassVar[tuple[str, ...]] = ()

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, Quake3Connection)  # noqa: S101 - see base class
        self._host = connection.host
        self._port = connection.port
        self._password = connection.rcon_password.get_secret_value()
        self._rcon_client: Quake3Rcon | None = None
        self._pace = Pace(self.rcon_interval_seconds, self.rcon_burst)

    def _rcon(self) -> Quake3Rcon:
        # Created on first use: an unusable password must not keep the status from working.
        if self._rcon_client is None:
            self._rcon_client = self.rcon_class(
                self._host,
                self._port,
                self._password,
                quiet_seconds=self.rcon_quiet_seconds,
                pace=self._pace,
                direction_byte=self.direction_byte,
            )
        return self._rcon_client

    async def _execute(self, command: str, *, loads_level: bool = False) -> str:
        # A level load answers only once it is done (United Offensive: 2-3 s and more).
        wait = LEVEL_LOAD_SECONDS if loads_level else None
        return await self._rcon().execute(command, first_answer_seconds=wait)

    # --- status ------------------------------------------------------------------------

    async def _status(self) -> StatusResponse:
        if self.rcon_burst == 1:
            return await self._ask_status(QUERY_TIMEOUT_SECONDS)
        # The server counts what comes from this computer, whichever program sent it, and drops
        # what is too much without a word. A second try is worth it.
        await self._pace.wait()
        try:
            return await self._ask_status(QUERY_TIMEOUT_SECONDS / 2)
        except ServerUnreachableError:
            await self._pace.wait()
            return await self._ask_status(QUERY_TIMEOUT_SECONDS)

    async def _ask_status(self, seconds: float) -> StatusResponse:
        return await get_status(self._host, self._port, seconds, direction_byte=self.direction_byte)

    async def query(self) -> ServerStatus:
        return self._server_status(await self._status())

    def _server_status(self, status: StatusResponse) -> ServerStatus:
        info = status.info
        map_name = info.get("mapname", "")
        code = info.get("g_gametype", "")
        needpass_flag = info.get("g_needpass", info.get("pswrd", self.open_without_flag))
        return ServerStatus(
            name=strip_colors(info.get("sv_hostname", "")).strip()[:MAX_NAME_LENGTH],
            players=len(status.players),
            max_players=_int(info.get("sv_maxclients", "")) or 0,
            map=MapRef(map_name) if MAP_NAME.fullmatch(map_name) else None,
            game_type=self._game_type_name(code) if code else None,
            password_protected=None if needpass_flag is None else needpass_flag == "1",
        )

    def _game_type_name(self, code: str) -> str:
        name = self.game_types.get(code.lower())
        if name:
            return name
        return strip_colors(code)[:MAX_NAME_LENGTH] if code.isprintable() else "?"

    # --- maps --------------------------------------------------------------------------

    async def _reported_maps(self) -> list[str]:
        raise NotImplementedError

    def _fits(self, name: str, code: str) -> bool:
        """Whether a map is made for a game type, as far as LANPilot knows."""
        codes = self.map_game_types.get(name.lower())
        return codes is None or code in codes.split()

    async def list_maps(self) -> Sequence[MapRef]:
        names = (await self._reported_maps())[:MAX_MAPS]
        if not self.game_types:
            return [MapRef(name) for name in names]
        return [
            MapRef(name, None, label, {GAME_TYPE_KEY: code})
            for code, label in self.game_types.items()
            for name in names
            if self._fits(name, code)
        ]

    async def change_map(self, target: MapRef) -> None:
        code = target.extra.get(GAME_TYPE_KEY)
        if not MAP_NAME.fullmatch(target.key) or (code is not None and code not in self.game_types):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        if code is None:
            await self._load(target.key)
            return
        previous = (await self._running()).get("g_gametype", "")
        # Latched: takes effect with the map command that follows. Also set when it is the
        # running one, which clears a value someone else left pending (not on CoD4X).
        await self._choose_game_type(code)
        try:
            await self._load(target.key)
        except CommandRejectedError:
            if code != previous.lower() and GAME_TYPE_CODE.fullmatch(previous):
                # Not left for the next restart. CoD4X keeps it pending nonetheless.
                await self._choose_game_type(previous)
            raise
        # The map command loads the level before it answers, so the status is current.
        self._check_game_type((await self._running()).get("g_gametype", ""), code, target.key)

    async def _choose_game_type(self, code: str) -> None:
        """Set the game type for the map that is loaded next."""
        await self._execute(f"g_gametype {code}")

    def _check_game_type(self, running: str, code: str, key: str) -> None:
        """A map made without that game type falls back to another one (United Offensive's
        mp_sicily and Base Assault became Deathmatch)."""
        if running and running.lower() != code:
            raise CommandRejectedError(
                M(
                    "The map {key} was loaded, but not as {wanted}: the server runs "
                    "{running}, probably because the map is not made for that game type.",
                    key=key,
                    wanted=self.game_types[code],
                    running=self._game_type_name(running),
                )
            )

    async def _load(self, name: str) -> None:
        self._check_loaded(await self._execute(f"map {name}", loads_level=True), name)

    def _check_loaded(self, answer: str, name: str) -> None:
        if MISSING_MAP in answer:
            raise CommandRejectedError(M("The server does not have the map {key}.", key=name))

    async def restart(self, mode: RestartMode) -> None:
        if mode is RestartMode.SOFT and Capability.RESTART_SOFT not in self.capabilities:
            raise UnsupportedError(M("{game} cannot restart", game=self.name))
        command = self.soft_restart if mode is RestartMode.SOFT else self.hard_restart
        if command is not None:
            await self._execute(command, loads_level=True)
            return
        current = (await self.query()).map
        if current is None:
            raise CommandRejectedError(M("The server did not report its current map."))
        await self._load(current.key)

    # --- players -----------------------------------------------------------------------

    async def _entries(self) -> list[StatusEntry]:
        return parse_status(await self._execute("status"))

    def _player(self, entry: StatusEntry) -> Player:
        bot = entry.address.lower() == "bot"
        return Player(
            id=entry.slot,
            name=entry.name,
            score=entry.score,
            ping=None if bot else entry.ping,
            bot=bot,
            can_ban=Capability.BAN in self.capabilities and ip_of(entry.address) is not None,
        )

    async def list_players(self) -> Sequence[Player]:
        # A client that has just left keeps its row for some seconds, without a name.
        entries = [item for item in await self._entries() if item.name or item.ping is not None]
        return [self._player(entry) for entry in entries]

    async def _still_there(self, player: Player) -> StatusEntry:
        """The status row of ``player``. Slots are reused when players leave, so the name
        must still match before a slot number goes into a command."""
        if not self.player_number.fullmatch(player.id):
            raise CommandRejectedError(M("This player cannot be named in a command."))
        entries = [entry for entry in await self._entries() if entry.slot == player.id]
        if len(entries) > 1:
            # A forged status line can repeat another player's slot and name with an address
            # of its choice; acting on the first match could then ban someone else.
            raise CommandRejectedError(
                M("The server reported this player more than once, so LANPilot does not act on it.")
            )
        if entries and entries[0].name == player.name:
            return entries[0]
        raise CommandRejectedError(M("The player is no longer on the server."))

    def _kick_command(self, slot: str, reason: str) -> str:
        message = safe_message(reason) if self.kick_takes_reason else ""
        return f"clientkick {slot} {message}".rstrip()

    async def kick(self, player: Player, reason: str = "") -> None:
        entry = await self._still_there(player)
        await self._execute(self._kick_command(entry.slot, reason))

    # --- limits and chat ---------------------------------------------------------------

    def _fields(self, code: str) -> dict[str, LimitField]:
        known = not self.game_types or code in self.game_types
        return self._limit_fields(code) if known else {}

    def _limit_fields(self, code: str) -> dict[str, LimitField]:
        """The cvars behind the limits of a game type, and how they are shown."""
        raise NotImplementedError

    async def _limit_values(
        self, cvars: Iterable[str], info: Mapping[str, str]
    ) -> dict[str, str | None]:
        return {cvar: cvar_value(await self._execute(cvar), cvar) for cvar in cvars}

    async def _running(self) -> Mapping[str, str]:
        return (await self._status()).info

    async def read_limits(self) -> Limits:
        info = await self._running()
        code = info.get("g_gametype", "").lower()
        fields = self._fields(code)
        values: dict[str, int | None] = {}
        for cvar, text in (await self._limit_values(fields, info)).items():
            number = re.fullmatch(r"([0-9]{1,6})(?:\.0*)?", (text or "").strip())
            values[fields[cvar].key] = int(number[1]) if number else None
        name = self._game_type_name(code) if code else ""
        return Limits(name, tuple(fields.values()), values)

    async def set_limits(self, values: Mapping[str, int]) -> None:
        fields = self._fields((await self._running()).get("g_gametype", "").lower())
        cvars = {field.key: cvar for cvar, field in fields.items()}
        if not values.keys() <= cvars.keys():
            raise CommandRejectedError(M("These limits cannot be sent to the server."))
        for key, value in values.items():
            await self._execute(f"{cvars[key]} {value:d}")

    async def say(self, message: str) -> None:
        text = chat_text(message)
        if not text:
            raise CommandRejectedError(M("The game cannot show any character of this message."))
        await self._execute(f"say {text}")

    # --- the order of the maps ----------------------------------------------------------

    def _code_of(self, item: MapRef) -> str | None:
        """The g_gametype value of a rotation's entry; one LANPilot has no name for (of a mod)
        is its own name. Checked, because it goes into a command."""
        if item.game_type is None:
            return None
        code = next(
            (code for code, name in self.game_types.items() if name == item.game_type),
            item.game_type,
        )
        if not GAME_TYPE_CODE.fullmatch(code):
            raise CommandRejectedError(M("This map or game type cannot be sent to the server."))
        return code

    def _checked_entries(self, maps: Sequence[MapRef]) -> list[tuple[str | None, str]]:
        if not all(MAP_NAME.fullmatch(item.key) for item in maps):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        return [(self._code_of(item), item.key) for item in maps]

    def _entry_refs(self, entries: Sequence[tuple[str | None, str]]) -> tuple[MapRef, ...]:
        return tuple(
            MapRef(name, None, self.game_types.get(code, code) if code else None)
            for code, name in entries
        )

    # --- console -----------------------------------------------------------------------

    async def console(self, command: str) -> str:
        return await self._execute(command)

    async def list_commands(self) -> CommandList:
        found = {item.name.lower(): item for item in parse_commands(await self._execute("cmdlist"))}
        total = 0
        # What was cut in two in the long answer is whole in one of the shorter ones.
        patterns = ("", *(LETTER_LOSS_PATTERNS if self.loses_letters else ()))
        for pattern in self.variable_patterns or patterns:
            packets = await self._rcon().execute_packets(f"{self.variable_list} {pattern}".strip())
            total = max(total, reported_total(packets))
            for item in parse_variables(
                packets, loses_letters=self.loses_letters, line=self.variable_line
            ):
                found.setdefault(item.name.lower(), item)
        variables = sum(item.variable for item in found.values())
        partial = self.loses_letters or bool(self.variable_patterns)
        return CommandList(list(found.values()), complete=not partial or variables >= total)

    # --- LAN scan ----------------------------------------------------------------------

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        raise NotImplementedError

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        found = []
        for host, port, info in await find_servers(networks, wait):
            if cls._is_mine(info):
                found.append(
                    DiscoveredServer(
                        cls.id,
                        host,
                        port,
                        name=discovery.clean_text(strip_colors(info.get("sv_hostname", ""))),
                        game_type=discovery.clean_text(
                            cls.game_types.get(info.get("g_gametype", "").lower(), "")
                        ),
                    )
                )
        return found


class NextMapRotation(Quake3FamilyAdapter):
    """For games that run the command in ``nextmap`` when a match is over. Every map sets it to
    ``map_restart 0``, so LANPilot names the next map after every change."""

    capabilities = Quake3FamilyAdapter.capabilities | {Capability.ROTATION}
    rotation_storage = RotationStorage.STEERED
    rotation_scope = RotationScope.MIXED
    #: The folder of the game's configuration, for the text that comes with the file.
    config_folder: ClassVar[str]

    async def _cvar(self, name: str) -> str:
        value = cvar_value(await self._execute(name), name)
        if value is None:
            raise ProtocolError(M("The server did not tell the value of {name}.", name=name))
        return value.strip()

    async def _next_variable(self) -> str:
        return "nextmap"

    def _before_next(self, code: str | None) -> str:
        """Commands to run before the next map is loaded, each with "; " behind it."""
        return ""

    async def read_rotation(self) -> Rotation:
        value = await self._cvar(await self._next_variable())
        found = NEXT_MAP.fullmatch(value)
        if found and found["before"] != self._before_next(found["code"]):
            found = None  # not from LANPilot, or not as it would name the map now
        coming = self._entry_refs([(found["code"], found["map"])])[0] if found else None
        return Rotation("", (), coming, "" if found else value)

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        if maps:
            ((code, name),) = self._checked_entries([maps[first]])
            game_type = f"g_gametype {code}; " if code is not None else ""
            value = f"{self._before_next(code)}{game_type}map {name}"
        else:
            value = source if NEXT_COMMAND.fullmatch(source) else ""
        await self._execute(f'set {await self._next_variable()} "{value}"')

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        entries = self._checked_entries(maps)
        lines = []
        for number, (code, name) in enumerate(entries, 1):
            following = number % len(entries) + 1
            mode = f"g_gametype {code}; " if code is not None else ""
            lines.append(f'set m{number} "{mode}map {name}; set nextmap vstr m{following}"')
        return RotationFile(
            "maprotation.cfg",
            "\n".join([*lines, "vstr m1"]) + "\n",
            M(
                "Put this file next to server.cfg (in {folder}) and end server.cfg with "
                "'exec maprotation.cfg' in place of its own map command.",
                folder=self.config_folder,
            ),
        )


class IpBanAdapter(Quake3FamilyAdapter):
    """For engines whose game code filters addresses: ``BAN`` is ``addip`` and a kick. The
    ban lives in the ``g_banIPs`` cvar, so it lasts until the server is restarted."""

    capabilities = Quake3FamilyAdapter.capabilities | {Capability.BAN}
    ban_command: ClassVar[str] = "addip"

    async def ban(self, player: Player, reason: str = "") -> None:
        entry = await self._still_there(player)
        address = ip_of(entry.address)
        if address is None:
            raise CommandRejectedError(
                M("The server did not report this player's IP address, so it cannot ban it.")
            )
        await self._execute(f"{self.ban_command} {address}")
        await self._execute(self._kick_command(entry.slot, reason))


# --- discovery: one getstatus broadcast for all games of the family ----------------------

# The in-game LAN browsers ask the first four ports from the default one. 20100: Soldier of
# Fortune II; the others: Quake 3 and the Wolfenstein games, Call of Duty.
SCAN_PORTS = (*range(20100, 20104), *range(27960, 27964), *range(28960, 28964))
MOHAA_SCAN_PORTS = tuple(range(12203, 12207))  # with the byte for the direction
_scans: dict[
    tuple[tuple[IPv4Network, ...], float],
    asyncio.Task[list[tuple[str, int, dict[str, str]]]],
] = {}


async def find_servers(
    networks: Sequence[IPv4Network], wait: float
) -> list[tuple[str, int, dict[str, str]]]:
    """Every server of the family that answered: host, port and its info string. The
    adapters of one scan ask together, so they share one broadcast."""
    key = (tuple(networks), wait)
    task = _scans.get(key)
    if task is None:
        task = asyncio.ensure_future(_find_servers(networks, wait))
        _scans[key] = task
        task.add_done_callback(lambda _: _scans.pop(key, None))
    return await asyncio.shield(task)


async def _find_servers(
    networks: Sequence[IPv4Network], wait: float
) -> list[tuple[str, int, dict[str, str]]]:
    packets = [(HEADER + b"getstatus\n", port) for port in SCAN_PORTS]
    packets += [(HEADER + TO_SERVER + b"getstatus\n", port) for port in MOHAA_SCAN_PORTS]
    found: dict[tuple[str, int], dict[str, str]] = {}
    for reply in await discovery.broadcast(networks, packets, wait):
        try:
            status = parse_status_response(without_direction(reply.data))
        except ProtocolError:
            continue  # not a status answer
        found.setdefault((reply.host, reply.port), status.info)
    return [(host, port, info) for (host, port), info in found.items()]
