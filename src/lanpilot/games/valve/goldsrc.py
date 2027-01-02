"""Games on the GoldSrc engine (Half-Life Dedicated Server): what they share.

Status comes from the server query, which needs no password; everything else goes through
RCON. Every GoldSrc game speaks the same engine commands (``maps *``, ``changelevel``,
``restart``, ``status``, ``kick``, ``addip``, ``stats``); the games differ in whether they
can restart a round. Protocol facts and how they were measured:
docs/games/counter-strike.md (the engine) and docs/games/valve.md (the other games).
"""

from __future__ import annotations

import contextlib
import dataclasses
import re
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import ClassVar

from pydantic import Field, SecretStr

from lanpilot.core.adapters import (
    AdapterError,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    GameAdapter,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    Rotation,
    RotationFile,
    RotationStorage,
    ServerStatus,
    UnsupportedError,
    answer_lines,
)
from lanpilot.core.transports import a2s
from lanpilot.core.transports.goldsrc_rcon import GoldSrcRcon
from lanpilot.games.valve.commands import parse_goldsrc_lists
from lanpilot.games.valve.common import (
    MAP_NAME,
    MAX_NAME_LENGTH,
    STATS_INTERVAL_SECONDS,
    UNPLAYABLE,
    USER_ID,
    DiscoverValve,
    RconChat,
    RconCommands,
    RconLimits,
    RconPlayerControl,
    checked_names,
    ip_of,
    mapcycle_maps,
    parse_stats,
    query_status,
    variable_value,
)
from lanpilot.i18n import M

__all__ = [
    "GoldSrcAdapter",
    "GoldSrcConnection",
    "GoldSrcEngine",
    "parse_maps",
    "parse_stats",
    "parse_status",
]

# A player in the answer to "status" (the engine's format "#%2i %8s %i %s" and so on):
# # 1 "Ada" 2 STEAM_0:1:23   5 01:23   25    0 10.0.0.5:27005
# slot, quoted name, user id, unique id ("BOT" for bots), frags, time, ping, loss, address.
# The name is matched greedily: whatever it contains, the line ends with the real fields.
STATUS_PLAYER = re.compile(
    r'#\s*\d+\s+"(?P<name>.*)"\s+(?P<userid>\d{1,9})\s+(?P<uniqueid>\S+)\s+'
    r"(?P<frags>-?\d{1,9})\s+[\d:]+\s+(?P<ping>\d{1,6})\s+\d+(?:\s+(?P<address>\S+))?\s*",
    re.ASCII,  # user ids go into commands: no other digits than 0-9
)

ENGINE_CAPABILITIES = frozenset(
    {
        Capability.STATUS,
        Capability.MAP_LIST,
        Capability.MAP_CHANGE,
        Capability.RESTART_HARD,
        Capability.LOAD_STATS,
        Capability.PLAYERS,
        Capability.KICK,
        Capability.BAN,
        Capability.CONSOLE,
        Capability.COMMAND_LIST,
        Capability.DISCOVER,
        Capability.CHAT,
    }
)
GOLDSRC_CAPABILITIES = ENGINE_CAPABILITIES | {Capability.LIMITS, Capability.ROTATION}


# In the answer to "user 5", one setting per line: "model               urban".
MODEL_LINE = re.compile(r"^model +([A-Za-z0-9_-]{1,32})[ \r]*$", re.MULTILINE)
# The models of Counter-Strike 1.6 and Condition Zero.
COUNTER_STRIKE_MODELS: Mapping[str, str] = {
    **dict.fromkeys(("terror", "leet", "arctic", "guerilla", "militia"), "T"),
    **dict.fromkeys(("urban", "gsg9", "sas", "gign", "spetsnaz", "vip"), "CT"),
}

MAPCYCLE = "mapcycle.txt"
MOTD = "motd.txt"
MOTD_PREFIX = "motd:"  # before the text in the answer to "motd"
ILLEGAL_NAME = "contains illegal characters"  # what ReHLDS says about every plain file name
CYCLE_FILE = re.compile(r"(?P<dots>(?:\./)*)(?P<name>[A-Za-z0-9_][A-Za-z0-9_-]*\.txt)")
# What may go back into a file as it was: nothing the console would take for a command's end.
PLAIN_LINE = re.compile(r"[A-Za-z0-9 \t_.,:/()'!?+=*#&<>-]*")
MAX_DOTS = 40
# "maps *" reads the head of every map file. On a busy host half a second passed between two parts
# of the answer (docs/games/valve.md), and LANPilot took the first part for the whole list.
MAP_LIST_QUIET_SECONDS = 1.5


class GoldSrcConnection(ConnectionSettings):
    port: int = Field(default=27015, title=M("Port"), ge=1, le=65535)
    rcon_password: SecretStr = Field(
        title=M("RCON password"),
        description=M("The value of rcon_password in the server's configuration (server.cfg)."),
    )


class GoldSrcEngine(DiscoverValve, RconPlayerControl, RconChat, RconCommands, GameAdapter):
    """What the engine itself can do in every GoldSrc game. Not registered itself; a game sets
    ``id``, ``name``, ``family``, ``image_lookup`` and, if it can restart a round,
    ``soft_restart_command`` together with ``Capability.RESTART_SOFT``."""

    capabilities = ENGINE_CAPABILITIES
    unplayable_maps = UNPLAYABLE
    connection_schema = GoldSrcConnection
    #: The command that restarts the round or match; ``None`` when the game has none.
    soft_restart_command: ClassVar[str | None] = None
    #: What the server answers with its status.
    status_query: ClassVar[bytes] = a2s.QUERY
    #: Player model -> name of the team, where the game's models tell it.
    team_models: ClassVar[Mapping[str, str]] = {}

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, GoldSrcConnection)  # noqa: S101 - see base class
        self._host = connection.host
        self._port = connection.port
        self._password = connection.rcon_password.get_secret_value()
        self._rcon_client: GoldSrcRcon | None = None
        self._load: dict[str, float] = {}
        self._load_checked_at: float | None = None

    def _rcon(self) -> GoldSrcRcon:
        # Created on first use: an unusable password must not keep the status from working.
        if self._rcon_client is None:
            self._rcon_client = GoldSrcRcon(self._host, self._port, self._password)
        return self._rcon_client

    async def query(self) -> ServerStatus:
        status = await query_status(self._host, self._port, self.status_query)
        return dataclasses.replace(status, load=await self._current_load())

    async def _current_load(self) -> dict[str, float]:
        now = time.monotonic()
        due = self._load_checked_at is None or now - self._load_checked_at >= STATS_INTERVAL_SECONDS
        if due:
            self._load_checked_at = now
            try:
                self._load = parse_stats(await self._rcon().execute("stats"))
            except AdapterError:
                # Status must keep working when RCON does not, e.g. with a wrong password.
                self._load = {}
        return dict(self._load)

    async def list_maps(self) -> Sequence[MapRef]:
        listing = await self._rcon().execute("maps *", quiet_seconds=MAP_LIST_QUIET_SECONDS)
        return [MapRef(name) for name in parse_maps(listing)]

    async def change_map(self, target: MapRef) -> None:
        if not MAP_NAME.fullmatch(target.key):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        answer = await self._rcon().execute(f"changelevel {target.key}")
        if "changelevel failed" in answer:
            raise CommandRejectedError(M("The server does not have the map {key}.", key=target.key))

    async def restart(self, mode: RestartMode) -> None:
        # "restart" loads the current map again; the soft restart is the game's own.
        if mode is RestartMode.SOFT:
            if self.soft_restart_command is None:
                raise UnsupportedError(M("{game} cannot restart only the round", game=self.name))
            await self._rcon().execute(self.soft_restart_command)
            return
        await self._rcon().execute("restart")

    async def console(self, command: str) -> str:
        return await self._rcon().execute(command)

    async def list_commands(self) -> CommandList:
        commands = await self._rcon().execute("cmdlist")
        return CommandList(parse_goldsrc_lists(commands, await self._rcon().execute("cvarlist")))

    async def _execute(self, command: str) -> str:
        return await self._rcon().execute(command)

    async def list_players(self) -> Sequence[Player]:
        """``status`` names no teams. The Counter-Strike games give every player a model of the
        team, which the engine shows with ``user <user id>``. It does so for people only."""
        players = await super().list_players()
        if not self.team_models:
            return players
        listed = []
        for player in players:
            if not player.bot and USER_ID.fullmatch(player.id):
                model = MODEL_LINE.search(await self._execute(f"user {player.id}"))
                team = self.team_models.get(model[1].lower()) if model else None
                player = dataclasses.replace(player, team=team)
            listed.append(player)
        return listed

    def _parse_status(self, answer: str) -> list[tuple[Player, str | None]]:
        return parse_status(answer)

    def _kick_command(self, user_id: str, message: str) -> str:
        # "kick #<userid> <message>": the player sees "Kicked by Console : <message>".
        return f"kick #{user_id} {message}".rstrip()


class GoldSrcAdapter(RconLimits, GoldSrcEngine):
    """A GoldSrc game whose matches end by its limits and go on with the next map of its list."""

    capabilities = GOLDSRC_CAPABILITIES
    rotation_storage = RotationStorage.FILE

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        self._cycle_file: str | None = None  # mapcyclefile as LANPilot set it last

    # --- the order of the maps ----------------------------------------------------------
    #
    # The rotation is the file that "mapcyclefile" names. The engine can write exactly one
    # file over RCON, the message of the day (motd_write), and "motdfile" says which one that
    # is; "motd" prints it. LANPilot points it at the map cycle for a moment.
    #
    # The game reads the map cycle only when "mapcyclefile" holds another name than before, and
    # then starts with the first map. "./mapcycle.txt" is another name for the same file, and a
    # restarted server is back at "mapcycle.txt".

    async def _cycle(self) -> tuple[str, str]:
        """``mapcyclefile`` as it is, and the name of the file."""
        value = variable_value(await self._execute("mapcyclefile"), "mapcyclefile")
        found = CYCLE_FILE.fullmatch(value or "")
        if value is None or found is None:
            raise ProtocolError(
                M("The server's mapcyclefile is not a plain text file LANPilot can use.")
            )
        return value, found["name"]

    @contextlib.asynccontextmanager
    async def _motd_file(self, name: str) -> AsyncIterator[None]:
        before = variable_value(await self._execute("motdfile"), "motdfile") or MOTD
        if before == name or not CYCLE_FILE.fullmatch(before):
            before = MOTD  # LANPilot was interrupted between the two commands
        try:
            await self._execute(f"motdfile {name}")
            yield
        finally:
            await self._execute(f"motdfile {before}")

    async def _expect_motd_file(self, name: str) -> None:
        """Somebody else on the console, such as a second LANPilot, may have moved it meanwhile:
        then the answer was another file, or the maps would replace the message of the day."""
        if variable_value(await self._execute("motdfile"), "motdfile") != name:
            raise ProtocolError(
                M("Somebody else is using the server's console right now. Please try again.")
            )

    async def _read_file(self, name: str) -> str:
        answer = await self._execute("motd")
        await self._expect_motd_file(name)
        if ILLEGAL_NAME in answer:
            # ReHLDS prints the file only if its name begins with a slash. Writing works under the
            # plain name.
            await self._execute(f"motdfile /{name}")
            answer = await self._execute("motd")
            await self._expect_motd_file(f"/{name}")
            await self._execute(f"motdfile {name}")
        if not answer.startswith(MOTD_PREFIX):
            raise ProtocolError(M("The server did not show its map cycle file."))
        return answer.removeprefix(MOTD_PREFIX).replace("\r\n", "\n")

    async def _write_file(self, lines: Sequence[str], source: str) -> None:
        """Write ``source``, the file as it was, or only the maps if that cannot be sent."""
        original = source.rstrip("\n").split("\n") if source else []
        if original and all(PLAIN_LINE.fullmatch(line) for line in original):
            with contextlib.suppress(CommandRejectedError):  # too long: its comments are lost
                await self._rcon().write_lines("motd_write", original)
                return
        await self._rcon().write_lines("motd_write", lines)

    async def read_rotation(self) -> Rotation:
        value, name = await self._cycle()
        async with self._motd_file(name):
            text = await self._read_file(name)
        maps = tuple(MapRef(key) for key in mapcycle_maps(text))
        # Another name than LANPilot gave it: the game reads the file anew when the match ends,
        # and begins with its first map.
        anew = self._cycle_file is not None and value != self._cycle_file
        return Rotation("", maps, maps[0] if maps and anew else None, text)

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        names = checked_names(maps)
        lines = names[first:] + names[:first]
        if not lines:
            raise CommandRejectedError(M("The server needs at least one map."))
        value, name = await self._cycle()
        async with self._motd_file(name):
            await self._expect_motd_file(name)
            await self._write_file(lines, source)
        dots = (value.count("./") % MAX_DOTS) + 1
        self._cycle_file = "./" * dots + name
        await self._execute(f"mapcyclefile {self._cycle_file}")

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        return RotationFile(
            MAPCYCLE,
            "\n".join(checked_names(maps)) + "\n",
            M(
                "Put this file into the game's folder on the server, next to server.cfg "
                "(e.g. cstrike/mapcycle.txt)."
            ),
        )


def parse_status(answer: str) -> list[tuple[Player, str | None]]:
    """Players and their IP addresses from the answer to ``status`` (HLTV proxies, which
    have no frags, are left out)."""
    players = []
    for line in answer_lines(answer):
        match = STATUS_PLAYER.fullmatch(line.strip())
        if match is None:
            continue
        bot = match["uniqueid"] == "BOT"
        address = None if bot else ip_of(match["address"])
        player = Player(
            id=match["userid"],
            name=match["name"][:MAX_NAME_LENGTH],
            score=int(match["frags"]),
            ping=int(match["ping"]),
            bot=bot,
            can_ban=address is not None,
        )
        players.append((player, address))
    return players


def parse_maps(listing: str) -> list[str]:
    """Map names from the answer to ``maps *``, without duplicates, in the server's order."""
    names: dict[str, None] = {}
    for line in listing.splitlines():
        name, dot, extension = line.strip().rpartition(".")
        if dot and extension.lower() == "bsp" and MAP_NAME.fullmatch(name):
            names.setdefault(name)
    return list(names)
