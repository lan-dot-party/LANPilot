"""Teeworlds 0.7 over the external console of its server.

Protocol facts and how they were measured: docs/games/teeworlds.md. What to know:

* The server cannot list its maps over this console, so LANPilot knows those that come with it, and
  adds the ones of ``sv_maprotation``.
* ``change_map`` ends the match, shows the result for ten seconds and says nothing about a map it
  does not have. ``sv_map`` loads another map at once, and has its old value back if that failed;
  ``reload`` loads the same one again. The game type (``sv_gametype``) counts from the next load on.
* The server goes on behind the running map in ``sv_maprotation``; what comes next cannot be said.
* Limits count at once. Nothing is written to the configuration.
* A ban is for the address, and keeps it from the console as well.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from ipaddress import IPv4Network
from secrets import token_bytes

from pydantic import Field, SecretStr

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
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
    RotationStorage,
    ServerStatus,
)
from lanpilot.core.transports.teeworlds import (
    Printed,
    TeeworldsConsole,
    query_info,
    quoted,
    read_token,
    token_request,
)
from lanpilot.games.common import QUERY_TIMEOUT_SECONDS, clean_reason, shown
from lanpilot.i18n import M

MAP_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_ .\-]{0,63}")
# What separates the maps in sv_maprotation.
SEPARATORS = re.compile(r"[ ,;\t]+")
MAX_ROTATION_LENGTH = 767
STOCK = (
    *(f"ctf{number}" for number in range(1, 9)),
    *("dm1", "dm2", "dm3", "dm6", "dm7", "dm8", "dm9", "lms1"),
)
CAPTURE = "CTF"
# Maps whose names say that they have no flags.
WITHOUT_FLAGS = re.compile(r"(?:dm|tdm|lms|lts)\d.*", re.IGNORECASE)
# The game's own client looks for servers in the LAN on these ports.
LAN_PORTS = tuple(range(8303, 8311))
PLAYER = re.compile(r"id=(\d{1,3}) addr=\S+ client=[0-9a-f]+ name='(.*)' score=(-?\d+) .*")
JOINING = re.compile(r"id=(\d{1,3}) addr=\S+ connecting")
VALUE = "Value: "
REFUSALS = ("No such command", "Invalid arguments", "invalid client id", "ban error", "ban failed")
# They would close the external console or give it another password, or end the server.
LOCKS_OUT = re.compile(r"(?:^|[;\s])(?:ec_password|ec_port|ec_bindaddr|shutdown)\b", re.IGNORECASE)

SCORE_LIMIT = LimitField("sv_scorelimit", M("Score limit"), M("points"), most=1000)
TIME_LIMIT = LimitField("sv_timelimit", M("Time limit"), M("minutes"), most=1000)


class TeeworldsConnection(ConnectionSettings):
    port: int = Field(
        default=8303,
        title=M("Port of the external console"),
        description=M(
            "The value of ec_port (TCP). The console is off without ec_port and ec_password, and "
            "answers only the server itself unless ec_bindaddr is 0.0.0.0."
        ),
        ge=1,
        le=65535,
    )
    password: SecretStr = Field(
        title=M("Password"),
        description=M(
            "The value of ec_password, not sv_rcon_password. It crosses the network in plain text."
        ),
    )
    query_port: int = Field(
        default=8303,
        title=M("Game port"),
        description=M("The value of sv_port (UDP)."),
        ge=1,
        le=65535,
    )


class TeeworldsAdapter(GameAdapter):
    id = "teeworlds"
    name = "Teeworlds"
    family = "teeworlds"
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
    connection_schema = TeeworldsConnection
    common_game_types = ("DM", "TDM", CAPTURE, "LMS", "LTS")
    limits_shared = True
    rotation_storage = RotationStorage.MEMORY
    rotation_takes_next = False
    rotation_hint = M(
        "The server plays sv_matches_per_map matches on a map before the next one comes. The game "
        "type stays the same. Maps with a blank in the name cannot be in the list."
    )

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, TeeworldsConnection)  # noqa: S101 - see base class
        self._settings = connection
        self._console = TeeworldsConsole(
            connection.host, connection.port, connection.password.get_secret_value()
        )
        self._remembered: tuple[str, ...] = ()

    async def close(self) -> None:
        await self._console.close()

    # --- status --------------------------------------------------------------------------

    async def query(self) -> ServerStatus:
        info = await query_info(
            self._settings.host, self._settings.query_port, QUERY_TIMEOUT_SECONDS
        )
        running, version = shown(info.map), shown(info.version)
        return ServerStatus(
            name=shown(info.name, self.name),
            players=info.clients,
            max_players=info.max_clients,
            map=MapRef(running) if running else None,
            game_type=shown(info.game_type) or None,
            password_protected=info.password,
            details={M("Version"): version} if version else {},
        )

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        mine = token_bytes(4)
        packets = [(token_request(mine), port) for port in LAN_PORTS]
        replies = await discovery.broadcast(networks, packets, wait)
        senders = {(item.host, item.port) for item in replies if read_token(item.data, mine)}

        async def look(host: str, port: int) -> DiscoveredServer:
            info = await query_info(host, port, QUERY_TIMEOUT_SECONDS)
            return DiscoveredServer(
                cls.id,
                host,
                name=discovery.clean_text(info.name),
                game_type=discovery.clean_text(info.game_type),
                values={"query_port": str(port)},
            )

        return await discovery.gather_found(look(host, port) for host, port in sorted(senders))

    # --- the console ---------------------------------------------------------------------

    async def _order(self, command: str) -> list[Printed]:
        answer = await self._console.execute(command)
        for item in answer:
            if item.text.startswith(REFUSALS) and item.system != "chat":
                raise CommandRejectedError(
                    M("The server refused: {answer}", answer=shown(item.text))
                )
        return answer

    async def _value(self, name: str) -> str:
        for item in await self._order(name):
            if item.system == "Console" and item.text.startswith(VALUE):
                return item.text[len(VALUE) :]
        raise ProtocolError(M("The server did not tell the value of {name}.", name=name))

    # --- maps ----------------------------------------------------------------------------

    async def list_maps(self) -> Sequence[MapRef]:
        own = (*await self._listed(), *self._remembered, await self._value("sv_map"))
        return [MapRef(name) for name in dict.fromkeys((*STOCK, *own)) if MAP_NAME.fullmatch(name)]

    def remember_maps(self, maps: Sequence[MapRef]) -> None:
        self._remembered = tuple(item.key for item in maps)

    async def change_map(self, target: MapRef) -> None:
        if not MAP_NAME.fullmatch(target.key):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        running, before = await self._value("sv_map"), None
        if target.game_type:
            if target.game_type not in self.common_game_types:
                raise CommandRejectedError(M("The server does not have this game type."))
            if target.game_type == CAPTURE and WITHOUT_FLAGS.fullmatch(target.key):
                raise CommandRejectedError(M("This map has no flags to capture."))
            before = await self._value("sv_gametype")
            await self._order(f"sv_gametype {target.game_type.lower()}")
        if target.key == running:
            await self._order("reload")
            return
        await self._order(f"sv_map {quoted(target.key)}")
        # The server loads between two commands, so the answer to another one comes behind that.
        if await self._value("sv_map") != target.key:
            if before is not None:
                await self._order(f"sv_gametype {quoted(before)}")
            raise CommandRejectedError(M("The server does not have this map."))

    async def restart(self, mode: RestartMode) -> None:
        await self._order("restart" if mode is RestartMode.SOFT else "reload")

    # --- the order of the maps -------------------------------------------------------------

    async def _listed(self) -> list[str]:
        return [name for name in SEPARATORS.split(await self._value("sv_maprotation")) if name]

    async def read_rotation(self) -> Rotation:
        names = [name for name in await self._listed() if MAP_NAME.fullmatch(name)]
        if not names:
            return Rotation("", ())
        running = await self._value("sv_map")
        place = names.index(running) + 1 if running in names else 0
        return Rotation("", tuple(map(MapRef, names)), MapRef(names[place % len(names)]))

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        await self._order(f"sv_maprotation {quoted(self._joined(maps))}")

    def _joined(self, maps: Sequence[MapRef]) -> str:
        if not all(MAP_NAME.fullmatch(item.key) and self.in_rotation(item) for item in maps):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        text = " ".join(item.key for item in maps)
        if len(text) > MAX_ROTATION_LENGTH:
            raise CommandRejectedError(
                M(
                    "The list is too long for the server, which takes {most} characters.",
                    most=MAX_ROTATION_LENGTH,
                )
            )
        return text

    @classmethod
    def in_rotation(cls, item: MapRef) -> bool:
        return " " not in item.key

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        return RotationFile(
            "maprotation.cfg",
            f"sv_maprotation {quoted(self._joined(maps))}\n",
            M("Replace the line sv_maprotation in the server's configuration file."),
        )

    # --- limits --------------------------------------------------------------------------

    async def read_limits(self) -> Limits:
        fields = (SCORE_LIMIT, TIME_LIMIT)
        values: dict[str, int | None] = {}
        for field in fields:
            text = await self._value(field.key)
            values[field.key] = int(text) if re.fullmatch(r"\d{1,4}", text) else None
        info = await query_info(
            self._settings.host, self._settings.query_port, QUERY_TIMEOUT_SECONDS
        )
        return Limits(shown(info.game_type), fields, values)

    async def set_limits(self, values: Mapping[str, int]) -> None:
        for field in (SCORE_LIMIT, TIME_LIMIT):
            if field.key in values:
                await self._order(f"{field.key} {values[field.key]:d}")

    # --- players ---------------------------------------------------------------------------

    async def list_players(self) -> Sequence[Player]:
        players = []
        for item in await self._order("status"):
            if item.system != "server":
                continue
            if found := PLAYER.fullmatch(item.text):
                number, name, score = found.groups()
                players.append(Player(number, shown(name) or number, int(score)))
            elif found := JOINING.fullmatch(item.text):
                players.append(Player(found[1], M("(joining)")))
        return players

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("kick {}", player, reason)

    async def ban(self, player: Player, reason: str = "") -> None:
        """Until the server is started again; it does not save its bans."""
        await self._remove("ban {} 0", player, reason or "Banned")

    async def _remove(self, command: str, player: Player, reason: str) -> None:
        same = [item for item in await self.list_players() if item.id == player.id]
        if len(same) != 1 or same[0].name != player.name:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))
        text = clean_reason(reason)
        await self._order(command.format(int(same[0].id)) + (f" {quoted(text)}" if text else ""))

    # --- chat and console ------------------------------------------------------------------

    async def say(self, message: str) -> None:
        await self._order(f"say {quoted(message)}")

    async def console(self, command: str) -> str:
        if LOCKS_OUT.search(command):
            raise CommandRejectedError(
                M(
                    "This command would end the server or lock LANPilot out. Use the server's "
                    "own settings for that."
                )
            )
        answer = await self._console.execute(command)
        return "\n".join(item.text for item in answer if item.system != "econ")

    async def list_commands(self) -> CommandList:
        return CommandList(COMMANDS, complete=False)


_ID = M("<player number>")
_ON = "0|1"
COMMANDS = (
    ConsoleCommand("status", "", M("Players on the server with their numbers")),
    ConsoleCommand("change_map", M("[map]"), M("End the match and load a map, or the next one")),
    ConsoleCommand("reload", "", M("Load the running map again")),
    ConsoleCommand("restart", M("[seconds]"), M("Start the match again")),
    ConsoleCommand("pause", M("[seconds]"), M("Pause the game or go on")),
    ConsoleCommand("say", M("<text>"), M("Write a message to everybody")),
    ConsoleCommand("broadcast", M("<text>"), M("Show a text in the middle of the screen")),
    ConsoleCommand("kick", M("<player number> [reason]"), M("Remove a player")),
    ConsoleCommand(
        "ban", M("<player number or IP address> [minutes] [reason]"), M("Ban an address")
    ),
    ConsoleCommand("bans", "", M("Show the bans")),
    ConsoleCommand("unban", M("<IP address or number of the ban>"), M("Lift a ban")),
    ConsoleCommand("unban_all", "", M("Lift all bans")),
    ConsoleCommand("bans_save", M("<file>"), M("Write the bans to a file")),
    ConsoleCommand("set_team", M("<player number> <team> [minutes]"), M("Move a player")),
    ConsoleCommand("set_team_all", M("<team>"), M("Move all players (-1: spectators)")),
    ConsoleCommand("swap_teams", "", M("Let the teams change sides")),
    ConsoleCommand("shuffle_teams", "", M("Mix the teams")),
    ConsoleCommand("lock_teams", "", M("Forbid to change the team, or allow it again")),
    ConsoleCommand("force_teambalance", "", M("Make the teams even")),
    ConsoleCommand("add_vote", M("<name> <command>"), M("Add something players can vote on")),
    ConsoleCommand("remove_vote", M("<name>"), M("Remove something players can vote on")),
    ConsoleCommand("clear_votes", "", M("Remove everything players can vote on")),
    ConsoleCommand("vote", "yes|no", M("Decide the running vote")),
    ConsoleCommand("record", M("[file]"), M("Record the match")),
    ConsoleCommand("stoprecord", "", M("Stop the recording")),
    ConsoleCommand("tune", M("<name> [value]"), M("Show or change a value of the game's physics")),
    ConsoleCommand("tunes", "", M("Show the values of the game's physics")),
    ConsoleCommand("tune_reset", M("[name]"), M("Take back changes of the game's physics")),
    ConsoleCommand("exec", M("<file>"), M("Run the commands in a file")),
    ConsoleCommand("echo", M("<text>"), M("Print a text in the console")),
    ConsoleCommand("sv_name", M("<text>"), M("Name of the server"), variable=True),
    ConsoleCommand("sv_motd", M("<text>"), M("Message for everybody who joins"), variable=True),
    ConsoleCommand("password", M("<text>"), M("Password players need"), variable=True),
    ConsoleCommand(
        "sv_gametype", "dm|tdm|ctf|lms|lts", M("Game type of the next map"), variable=True
    ),
    ConsoleCommand("sv_map", M("<map>"), M("Map that reload loads"), variable=True),
    ConsoleCommand("sv_maprotation", M("<maps>"), M("Order of the maps"), variable=True),
    ConsoleCommand("sv_matches_per_map", "1-100", M("Matches before the next map"), variable=True),
    ConsoleCommand("sv_match_swap", _ON, M("Teams change sides after a match"), variable=True),
    ConsoleCommand("sv_scorelimit", "0-1000", M("Score limit"), variable=True),
    ConsoleCommand("sv_timelimit", "0-1000", M("Time limit in minutes"), variable=True),
    ConsoleCommand(
        "sv_warmup", "-1-1000", M("Seconds of warm-up; -1: until all are ready"), variable=True
    ),
    ConsoleCommand("sv_player_slots", "0-16", M("Places for players"), variable=True),
    ConsoleCommand("sv_teamdamage", _ON, M("Shots hit team mates"), variable=True),
    ConsoleCommand("sv_powerups", _ON, M("Allow the ninja"), variable=True),
    ConsoleCommand(
        "sv_teambalance_time", "0-1000", M("Minutes until uneven teams are balanced"), variable=True
    ),
    ConsoleCommand("sv_tournament_mode", "0-2", M("Players join as spectators"), variable=True),
    ConsoleCommand(
        "sv_player_ready_mode",
        _ON,
        M("Players can pause and say that they are ready"),
        variable=True,
    ),
    ConsoleCommand(
        "sv_inactivekick_time", "0-1000", M("Minutes until idle players are moved"), variable=True
    ),
    ConsoleCommand("sv_vote_kick", _ON, M("Players can vote to kick somebody"), variable=True),
    ConsoleCommand(
        "sv_vote_spectate",
        _ON,
        M("Players can vote to move somebody to the spectators"),
        variable=True,
    ),
    ConsoleCommand("sv_spamprotection", _ON, M("Slow down who writes too much"), variable=True),
    ConsoleCommand("sv_register", _ON, M("Put the server into the public list"), variable=True),
)
