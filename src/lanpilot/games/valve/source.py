"""Games on the Source and Source 2 engines (srcds, Source RCON): what they share.

Status comes from the server query, which needs no password; everything else goes through
RCON over TCP. Protocol facts and how they were measured: docs/games/counter-strike.md (the
engine, measured with CS:Source, CS:GO and CS2) and docs/games/valve.md (the other games).

Player control reads ``status`` and kicks with ``kickid``. The Source 1 games name neither
teams nor scores there; a line of script tells them. CS2 prints its players in another format
and has no such script (games/counterstrike/source.py).
"""

from __future__ import annotations

import dataclasses
import re
import time
from collections.abc import Mapping, Sequence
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
from lanpilot.core.transports.source_rcon import SourceRcon
from lanpilot.games.valve.commands import parse_source_list
from lanpilot.games.valve.common import (
    MAP_NAME,
    MAX_NAME_LENGTH,
    STATS_INTERVAL_SECONDS,
    UNPLAYABLE,
    DiscoverValve,
    RconChat,
    RconCommands,
    RconLimits,
    RconPlayerControl,
    checked_names,
    ip_of,
    one_command,
    parse_stats,
    query_status,
    variable_value,
)
from lanpilot.i18n import M

# Answers for a map the server does not have: CS2, CS:Source, CS:GO, "map" on Left 4 Dead.
UNKNOWN_MAP_ANSWERS = (
    "invalid map name",
    "Failed to find map",
    "changelevel failed",
    "map load failed",
)
# CS2 drops a change that arrives while it is still loading the previous map.
LOADING_ANSWER = "server not in a map"
# A map in the Source 1 answer to "maps *": "PENDING:   (fs) de_dust2" on CS:Source,
# "PENDING:   (fs) de_dust2.bsp" on CS:GO, "PENDING: de_dust2.bsp" on Jabroni Brawl.
SOURCE1_MAP_LINE = re.compile(r"\S+:\s+(?:\(\w+\)\s+)?(\S+?)(?:\.bsp)?", re.IGNORECASE)
# Resources that "maps *" lists next to the playable maps (CS2; CS:GO has lobby_mapveto).
NON_MAPS = frozenset({"error", "graphics_settings", "lobby_mapveto"})
WORKSHOP = "workshop"
NEXT_LEVEL = "nextlevel"
# A player in the answer to "status":
#   CS:Source  #      3 "Ada" STEAM_0:1:23 01:23 25 0 active 10.0.0.5:27005
#   CS:GO      #  3 2 "Ada" STEAM_1:1:23 01:23 25 0 active 196608 10.0.0.5:27005
#   bots       #      2 "Bot01" BOT active  (CS:GO: #  2 1 "Bot01" BOT active 64)
# user id (CS:GO: then the slot), quoted name (matched greedily), unique id, the rest.
STATUS_PLAYER = re.compile(
    r'#\s*(?P<userid>[0-9]{1,9})\s+(?:[0-9]{1,4}\s+)?"(?P<name>.*)"\s+(?P<uniqueid>\S+)'
    r"(?P<rest>(?:\s+\S+)*)\s*"
)
CONNECTED = re.compile(r"[0-9]{1,4}(?::[0-9]{2}){1,2}")
# One line per player: number of the entity, team and, where the game's scripts can read it,
# the score. CS:GO has a class of its own for bots. The console ends a command at ";" also in
# a script, so there is none in it.
PLAYER_SCRIPT = (
    'script foreach(c in ["player","cs_bot"])(function(e,c)'
    "{while(e=Entities.FindByClassname(e,c))"
    'printl("LANPilot "+e.entindex()+" "+e.GetTeam()%s)})(null,c)'
)
SCORE_SCRIPT = '+" "+NetProps.GetPropInt(e,"m_iFrags")'
# What the scoreboard takes off a person's ping, see scoreboard_ping(): the packets per second
# the person's game sends, and the length of a tick. The value comes from the person's game, so
# only a number is printed. "try" keeps the others when one of them has none.
RATE_SCRIPT = (
    'script foreach(i in [%s])try printl("LANPilot rate "+i+" "+%s+" "+FrameTime())catch(e)0'
)
CLIENT_RATE = 'Convars.GetClientConvarValue("cl_cmdrate",i).tointeger()'
RATE_LINE = re.compile(r"LANPilot rate ([0-9]{1,3}) (-?[0-9]{1,20}) (0\.[0-9]{1,9})")
SCRIPT_LINE = re.compile(r"LANPilot ([0-9]{1,3}) ([0-9]{1,2})(?: (-?[0-9]{1,9}))?")
# A player in the answer to "users": 0:66:"Ada". The slot is the number of the entity less one.
USERS_LINE = re.compile(r'([0-9]{1,3}):([0-9]{1,9}):"(.*)"')


class SourceConnection(ConnectionSettings):
    port: int = Field(
        default=27015,
        title=M("Port"),
        description=M("The game port. RCON uses the same port over TCP."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"),
        description=M("The value of rcon_password in the server's configuration (server.cfg)."),
    )


class SourceBase(DiscoverValve, RconChat, RconCommands, GameAdapter):
    """What works even if the server's console answers nothing to a command. Not registered
    itself; a game sets ``id``, ``name``, ``family``, ``image_lookup`` and, where it
    differs, ``soft_restart_command``."""

    connection_schema = SourceConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_SOFT,
            Capability.RESTART_HARD,
            Capability.CONSOLE,
            Capability.DISCOVER,
            Capability.CHAT,
        }
    )
    unplayable_maps = UNPLAYABLE
    #: Whether ``maps *`` answers in the CS2 format (bare names) instead of the Source 1 one.
    cs2_listing: ClassVar[bool] = False
    #: The command that restarts the round or match; ``None`` when the game has none.
    soft_restart_command: ClassVar[str | None] = "mp_restartgame 1"
    #: Whether the server refuses packets that begin like a TLS connection (Garry's Mod).
    avoid_tls_byte: ClassVar[bool] = False

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, SourceConnection)  # noqa: S101 - see base class
        self._host = connection.host
        self._port = connection.port
        self._password = connection.rcon_password.get_secret_value()
        self._rcon_client: SourceRcon | None = None
        self._load: dict[str, float] = {}
        self._load_checked_at: float | None = None

    def _rcon(self) -> SourceRcon:
        # Created on first use: an unusable password must not keep the status from working.
        if self._rcon_client is None:
            self._rcon_client = SourceRcon(
                self._host, self._port, self._password, avoid_tls_byte=self.avoid_tls_byte
            )
        return self._rcon_client

    async def close(self) -> None:
        if self._rcon_client is not None:
            await self._rcon_client.close()

    async def query(self) -> ServerStatus:
        status = await self._status()
        if self.supports(Capability.LOAD_STATS):
            status = dataclasses.replace(status, load=await self._current_load())
        return status

    async def _status(self) -> ServerStatus:
        return await query_status(self._host, self._port)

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
        listing = await self._rcon().execute("maps *")
        return [MapRef(name) for name in parse_maps(listing, cs2=self.cs2_listing)]

    async def change_map(self, target: MapRef) -> None:
        await self._change_level(target.key, workshop=target.extra.get(WORKSHOP) == "1")

    async def _change_level(
        self, name: str, *, workshop: bool = False, command: str = "changelevel", mode: str = ""
    ) -> None:
        """``mode`` is an argument of the command and comes from LANPilot's own tables."""
        if not MAP_NAME.fullmatch(name):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        if workshop:
            command = "ds_workshop_changelevel"
        answer = await self._rcon().execute(f"{command} {name} {mode}".rstrip())
        if any(text in answer for text in UNKNOWN_MAP_ANSWERS):
            raise CommandRejectedError(M("The server does not have the map {name}.", name=name))
        if LOADING_ANSWER in answer:
            raise CommandRejectedError(
                M(
                    "The server is still loading a map and ignored the change. "
                    "Try again in a few seconds."
                )
            )

    async def restart(self, mode: RestartMode) -> None:
        if mode is RestartMode.SOFT:
            # mp_restartgame restarts the match after one second; scores are reset,
            # players stay.
            if self.soft_restart_command is None:
                raise UnsupportedError(M("{game} cannot restart only the round", game=self.name))
            await self._rcon().execute(self.soft_restart_command)
            return
        # "restart" is a cheat command on CS2, so the level is reloaded by changing to it.
        current = (await query_status(self._host, self._port)).map
        if current is None:
            raise ProtocolError(M("The server did not report which map is running."))
        await self._change_level(current.key, workshop=await self._is_workshop_map(current.key))

    async def _is_workshop_map(self, name: str) -> bool:
        return False

    def _chat_text(self, message: str) -> str:
        return one_command(message)

    async def console(self, command: str) -> str:
        return await self._rcon().execute(command)

    async def _execute(self, command: str) -> str:
        return await self._rcon().execute(command)


class SourceEngine(SourceBase):
    """What the engine can do in every game: all but limits and the order of the maps. Not
    registered itself."""

    capabilities = SourceBase.capabilities | {Capability.COMMAND_LIST}

    async def list_commands(self) -> CommandList:
        return CommandList(parse_source_list(await self._execute("cvarlist")))


class SourceAdapter(RconLimits, SourceEngine):
    """A game with matches: it also has limits, and ``nextlevel`` names the next map. Not
    registered itself."""

    capabilities = SourceEngine.capabilities | {Capability.LIMITS, Capability.ROTATION}
    rotation_storage = RotationStorage.STEERED

    async def read_rotation(self) -> Rotation:
        """``nextlevel`` wins over the server's map cycle, once: every map change empties it.
        On CS:GO and CS2 it waits for the end of the match; the other games are in scripted.py."""
        value = variable_value(await self._execute(NEXT_LEVEL), NEXT_LEVEL)
        coming = MapRef(value) if value and MAP_NAME.fullmatch(value) else None
        return Rotation("", (), coming)

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        names = checked_names(maps)
        await self._execute(f"{NEXT_LEVEL} {names[first]}" if names else f'{NEXT_LEVEL} ""')

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        return RotationFile(
            "mapcycle.txt",
            "\n".join(checked_names(maps)) + "\n",
            M(
                "Put this file into the game's cfg folder on the server "
                "(e.g. cstrike/cfg/mapcycle.txt)."
            ),
        )


class Source1Players(RconPlayerControl, SourceEngine):
    """Players over RCON for the Source 1 games, with neither teams nor scores. Not registered
    itself."""

    capabilities = SourceEngine.capabilities | {
        Capability.LOAD_STATS,
        Capability.PLAYERS,
        Capability.KICK,
        Capability.BAN,
    }

    def _parse_status(self, answer: str) -> list[tuple[Player, str | None]]:
        return parse_status(answer)

    def _kick_command(self, user_id: str, message: str) -> str:
        return f"kickid {user_id} {message}".rstrip()


class Source1PlayerControl(Source1Players, SourceAdapter):
    """The games with the console command ``script``, which tells teams and scores. Not
    registered itself."""

    #: The number of a team in the game -> its name.
    teams: ClassVar[Mapping[int, str]] = {}
    #: Whether a script can read the scores (not on CS:GO).
    scores: ClassVar[bool] = True
    #: How a script gets the packets per second of the person ``i``.
    client_rate: ClassVar[str] = CLIENT_RATE

    capabilities = SourceAdapter.capabilities | Source1Players.capabilities

    async def list_players(self) -> Sequence[Player]:
        players = await super().list_players()
        if not players:
            return players
        try:
            script = PLAYER_SCRIPT % (SCORE_SCRIPT if self.scores else "")
            standings = parse_standings(await self._execute(script))
            if not standings:
                return players
            entities = parse_users(await self._execute("users"))
            people = [
                str(entities[player.id])
                for player in players
                if player.ping is not None and player.id in entities
            ]
            rates = {}
            if people:
                script = RATE_SCRIPT % (",".join(people), self.client_rate)
                rates = parse_rates(await self._execute(script))
        except AdapterError:
            return players  # an older server without scripts still has its list
        found = []
        for player in players:
            entity = entities.get(player.id, 0)
            team, score = standings.get(entity, (0, None))
            ping = player.ping
            if ping is not None and entity in rates:
                ping = scoreboard_ping(ping, *rates[entity])
            found.append(
                dataclasses.replace(player, team=self.teams.get(team), score=score, ping=ping)
            )
        return found


def parse_status(answer: str) -> list[tuple[Player, str | None]]:
    """Players and their IP addresses from a Source 1 answer to ``status``. It has neither
    scores nor teams."""
    players = []
    for line in answer_lines(answer):
        match = STATUS_PLAYER.fullmatch(line.strip())
        if match is None:
            continue
        rest = match["rest"].split()
        bot = match["uniqueid"] == "BOT"
        # Players: connected time, ping, loss, state, (CS:GO: rate,) address.
        human = len(rest) >= 5 and CONNECTED.fullmatch(rest[0]) is not None
        address = ip_of(rest[-1]) if human and not bot else None
        player = Player(
            id=match["userid"],
            name=match["name"][:MAX_NAME_LENGTH],
            ping=int(rest[1]) if human and rest[1].isdecimal() and len(rest[1]) < 6 else None,
            bot=bot,
            can_ban=address is not None,
        )
        players.append((player, address))
    return players


def parse_standings(answer: str) -> dict[int, tuple[int, int | None]]:
    """Number of the entity -> team and score, from the answer to :data:`PLAYER_SCRIPT`."""
    found = (SCRIPT_LINE.fullmatch(line.strip()) for line in answer_lines(answer))
    return {
        int(match[1]): (int(match[2]), int(match[3]) if match[3] else None)
        for match in found
        if match is not None
    }


def parse_rates(answer: str) -> dict[int, tuple[int, float]]:
    """Number of the entity -> packets per second and seconds per tick, from the answer to
    :data:`RATE_SCRIPT`."""
    found = (RATE_LINE.fullmatch(line.strip()) for line in answer_lines(answer))
    return {int(m[1]): (int(m[2]), float(m[3])) for m in found if m is not None}


def scoreboard_ping(ping: int, rate: int, tick: float) -> int:
    """The ping the scoreboard of the game shows. ``status`` prints the whole delay of the
    connection; the game takes off half the time between two packets of the player and one
    and a half ticks, and never shows less than 5 ms."""
    return min(max(int(ping - 500 / max(rate, 1) - 1500 * tick), 5), 1000)


def parse_users(answer: str) -> dict[str, int]:
    """User id -> number of the entity, from the answer to ``users``."""
    found = (USERS_LINE.fullmatch(line.strip()) for line in answer_lines(answer))
    return {match[2]: int(match[1]) + 1 for match in found if match is not None}


def parse_maps(listing: str, *, cs2: bool) -> list[str]:
    """Map names from the answer to ``maps *``, without duplicates, in the server's order.

    Source 1 prints ``PENDING:   (fs) de_dust2`` (CS:GO: ``de_dust2.bsp``) per map. CS2
    prints one bare name per line and lists other resources too (``prefabs/…``, ``ui/…``,
    ``*_vanity`` scenes, workshop previews); those are left out.
    """
    names: dict[str, None] = {}
    for line in listing.splitlines():
        if cs2:
            name = line.strip()
            if _cs2_resource(name):
                continue
        else:
            match = SOURCE1_MAP_LINE.fullmatch(line.strip())
            if match is None:
                continue
            name = match.group(1)
            if name in NON_MAPS:
                continue
        if MAP_NAME.fullmatch(name):
            names.setdefault(name)
    return list(names)


def _cs2_resource(name: str) -> bool:
    return name in NON_MAPS or name.endswith("_vanity") or name.startswith("workshop_preview_")
