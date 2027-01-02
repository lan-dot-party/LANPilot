"""Multi Theft Auto: San Andreas (1.6).

Protocol facts and how they were measured: docs/games/sanandreas.md. What to know:

* The server has no remote console. Its HTTP server calls functions of the resources (scripts) that
  come with it, and those do everything LANPilot needs: ``mapmanager`` changes game mode and map,
  ``scoreboard`` lists the players, ``webadmin`` kicks and bans, ``runcode`` runs Lua code for the
  console and for messages.
* A map belongs to the game modes it names. Game modes without maps, such as ``play``, are listed
  with their own name as the map.
* The status query leaves the colours out of the names (``#RRGGBB``), but kicking needs the name
  with them, so the players come from ``scoreboard``.
* The status query answers five times within six seconds and then not at all for some seconds.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from ipaddress import IPv4Network
from typing import Any

from opengsq.protocols import ASE
from pydantic import Field, SecretStr, field_validator

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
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
from lanpilot.core.transports.mta import (
    RESOURCE,
    MissingFunctionError,
    MtaWeb,
    lua_text,
    parse_short_status,
    resource_name,
)
from lanpilot.games.common import QUERY_TIMEOUT_SECONDS, clean_reason, shown
from lanpilot.i18n import M

MAPS = "mapmanager"
SHORT_STATUS = b"r"
# What the game's client sends to find servers in the LAN; the answer names the query port.
LAN_QUESTION = (b"MTA-CLIENT 1.6\0", 34219)
LAN_ANSWER = re.compile(rb"MTA-SERVER ([1-9][0-9]{0,4})\0?")
QUERY_PORT = 22126
COLOUR = re.compile(r"#[0-9A-Fa-f]{6}")
NO_MAP = "None"
MOST_REASON = 64
# A change stops one resource and starts the other, each in a frame of its own; measured: 1.5 s.
CHANGE_SECONDS = 8.0
LOOK_AGAIN_SECONDS = 0.25
RESULTS = "Command results: "
DENIED = "Error: Permission denied"
NO_LOADSTRING = re.compile(r"Error: \S*runcode/server\.lua:\d+: attempt to call a nil value")

COMMANDS = (
    ConsoleCommand("outputChatBox", '("<text>")', M("Write a message to everybody")),
    ConsoleCommand("getPlayerCount", "()", M("Number of players")),
    ConsoleCommand("getMaxPlayers", "()", M("Number of places")),
    ConsoleCommand("getPlayerFromName", '("<name>")', M("A player, for the other functions")),
    ConsoleCommand("getPlayerPing", "(<player>)", M("Ping of a player")),
    ConsoleCommand("setPlayerMoney", "(<player>, <amount>)", M("Give a player money")),
    ConsoleCommand("givePlayerMoney", "(<player>, <amount>)", M("Give a player more money")),
    ConsoleCommand("giveWeapon", "(<player>, <weapon>, <shots>)", M("Give a player a weapon")),
    ConsoleCommand("killPed", "(<player>)", M("Kill a player")),
    ConsoleCommand("setElementHealth", "(<player>, <health>)", M("Health of a player")),
    ConsoleCommand("setElementPosition", "(<player>, <x>, <y>, <z>)", M("Move a player")),
    ConsoleCommand("setPlayerTeam", "(<player>, <team>)", M("Put a player into a team")),
    ConsoleCommand("getTeamFromName", '("<name>")', M("A team, for the other functions")),
    ConsoleCommand("setTime", "(<hour>, <minute>)", M("Time in the game")),
    ConsoleCommand("setWeather", "(<number>)", M("Number of the weather")),
    ConsoleCommand("setGravity", "(<value>)", M("Gravity, normally 0.008")),
    ConsoleCommand("setGameSpeed", "(<value>)", M("Speed of the game, normally 1")),
    ConsoleCommand("getResourceFromName", '("<name>")', M("A resource, for the other functions")),
    ConsoleCommand("getResourceState", "(<resource>)", M("Whether a resource runs")),
)


class MtaConnection(ConnectionSettings):
    port: int = Field(
        default=22005,
        title=M("HTTP port"),
        description=M("The value of httpport in mtaserver.conf; httpserver must be 1."),
        ge=1,
        le=65535,
    )
    username: str = Field(
        title=M("User name"),
        description=M(
            "An account of the server with the right general.http, but not in the group Admin: "
            "addaccount <name> <password> in the server's console, then acl.xml."
        ),
        min_length=1,
        max_length=64,
    )
    password: SecretStr = Field(
        title=M("Password"),
        description=M("The account's password. It crosses the network in plain text."),
    )
    query_port: int = Field(
        default=QUERY_PORT,
        title=M("Query port"),
        description=M("The game port (serverport) plus 123."),
        ge=1,
        le=65535,
    )

    @field_validator("username")
    @classmethod
    def _check_username(cls, value: str) -> str:
        if ":" in value or not value.isprintable():
            raise ValueError(M("must not contain a colon"))
        return value


def whole(value: object) -> int | None:
    """A number of the scoreboard; what a game mode puts there may be a text."""
    text = str(value).removesuffix(".0")
    return int(text) if re.fullmatch(r"-?\d{1,9}", text) else None


def first(values: list[Any]) -> Any:
    return values[0] if values else None


class MtaAdapter(GameAdapter):
    id = "mta"
    name = "Multi Theft Auto: San Andreas"
    family = "sanandreas"
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_HARD,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.BAN,
            Capability.CHAT,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.DISCOVER,
        }
    )
    connection_schema = MtaConnection
    chat_max_length = 120

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, MtaConnection)  # noqa: S101 - see base class
        self._query_address = (connection.host, connection.query_port)
        self._web = MtaWeb(
            connection.host,
            connection.port,
            connection.username,
            connection.password.get_secret_value(),
        )

    async def close(self) -> None:
        await self._web.close()

    # --- status ----------------------------------------------------------------------------

    async def _status(self) -> Any:
        host, port = self._query_address
        try:
            # opengsq's timeout is per packet; a server that keeps sending would extend it.
            async with asyncio.timeout(QUERY_TIMEOUT_SECONDS):
                status = await ASE(host, port, QUERY_TIMEOUT_SECONDS).get_status()
        except (TimeoutError, OSError) as exc:
            raise ServerUnreachableError(M("The server did not answer the status query.")) from exc
        except Exception as exc:
            raise ProtocolError(M("The server's status answer could not be read.")) from exc
        if status.game_name != "mta":
            raise ProtocolError(
                M("Another game answers on the query port, not {game}.", game=self.name)
            )
        return status

    async def query(self) -> ServerStatus:
        status = await self._status()
        running: MapRef | None
        game_type: str | None
        try:
            mode, level = await self._running()
        except (ServerUnreachableError, MissingFunctionError):
            # Only the titles are known then, not the names of the resources.
            mode = level = None
        if mode:
            running, game_type = MapRef(level or mode, None, mode), mode
        else:
            title = shown(status.map)
            running = MapRef(title) if title and title != NO_MAP else None
            game_type = shown(status.game_type) or None
        version = shown(status.version)
        return ServerStatus(
            name=shown(status.hostname, self.name),
            players=max(0, status.num_players),
            max_players=max(0, status.max_players),
            map=running,
            game_type=game_type,
            password_protected=bool(status.password),
            details={M("Version"): version} if version else {},
        )

    async def _running(self) -> tuple[str | None, str | None]:
        """The resources of the running game mode and map."""
        mode = resource_name(first(await self._web.call(MAPS, "getRunningGamemode")))
        level = resource_name(first(await self._web.call(MAPS, "getRunningGamemodeMap")))
        return mode, level

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        packets = [LAN_QUESTION, (SHORT_STATUS, QUERY_PORT)]
        places = set()
        for reply in await discovery.broadcast(networks, packets, wait):
            if answer := LAN_ANSWER.fullmatch(reply.data):
                if int(answer[1]) <= 65535:
                    places.add((reply.host, int(answer[1])))
            elif parse_short_status(reply.data):
                places.add((reply.host, reply.port))

        async def look(host: str, port: int) -> DiscoveredServer | None:
            replies = await discovery.broadcast(
                [IPv4Network(host)], [(SHORT_STATUS, port)], min(wait, 1.0)
            )
            for reply in replies:
                if reply.port == port and (found := parse_short_status(reply.data)):
                    return DiscoveredServer(
                        cls.id,
                        host,
                        found.http_port,
                        name=discovery.clean_text(found.name),
                        game_type=discovery.clean_text(found.game_type),
                        values={"query_port": str(port)},
                    )
            return None

        return await discovery.gather_found(look(host, port) for host, port in sorted(places))

    # --- maps ------------------------------------------------------------------------------

    async def _resources(self, function: str, *arguments: object) -> list[str]:
        values = await self._web.call(MAPS, function, *arguments)
        if not values:
            # The server gives up on results of more than 65535 characters.
            raise ProtocolError(M("The server's list of maps is too long for its HTTP interface."))
        listed = values[0] if isinstance(values[0], list) else []
        return [name for name in map(resource_name, listed) if name]

    async def _maps_of(self, mode: str) -> list[MapRef]:
        names = await self._resources("getMapsCompatibleWithGamemode", RESOURCE + mode)
        # A game mode without maps is listed with its own name.
        return [MapRef(name, None, mode) for name in names or [mode]]

    async def list_maps(self) -> Sequence[MapRef]:
        refs: list[MapRef] = []
        for mode in await self._resources("getCachedGamemodeList"):
            refs += await self._maps_of(mode)
        return list({(ref.key, ref.game_type): ref for ref in refs}.values())

    async def change_map(self, target: MapRef) -> None:
        offered = (
            await self._maps_of(target.game_type) if target.game_type else await self.list_maps()
        )
        ref = next((item for item in offered if item.key == target.key), None)
        if ref is None or ref.game_type is None:
            raise CommandRejectedError(M("The server does not have this map."))
        await self._load(ref.game_type, ref.key if ref.key != ref.game_type else None)

    async def _load(self, mode: str, level: str | None) -> None:
        # The last argument: also if the map wants more or fewer players than there are.
        arguments = (mode, level or False, True)
        if first(await self._web.order(MAPS, "changeGamemodeByName", *arguments)) is not True:
            raise CommandRejectedError(M("The server refused to load this map."))
        loop = asyncio.get_running_loop()
        end = loop.time() + CHANGE_SECONDS
        while loop.time() < end:
            await asyncio.sleep(LOOK_AGAIN_SECONDS)
            running = await self._running()
            if running[0] == mode and level in (None, running[1]):
                return
        raise CommandRejectedError(
            M("The server did not load the map. Its log in logs/server.log says why.")
        )

    async def restart(self, mode: RestartMode) -> None:
        if mode is not RestartMode.HARD:
            raise UnsupportedError(M("This game cannot restart a match without loading it again."))
        game_mode, level = await self._running()
        if game_mode is None:
            raise UnsupportedError(M("No game mode is running on the server."))
        await self._load(game_mode, level)

    # --- players ---------------------------------------------------------------------------

    async def list_players(self) -> Sequence[Player]:
        try:
            # The first call makes the server gather what the second one returns.
            columns = first(await self._web.call("scoreboard", "getScoreboardColumns"))
            rows = first(await self._web.call("scoreboard", "getScoreboardRows"))
        except MissingFunctionError:
            return await self._players_of_status()
        if not isinstance(columns, list) or not isinstance(rows, list):
            raise ProtocolError(M("The server's list of players could not be read."))
        names = [item.get("name") if isinstance(item, dict) else None for item in columns]
        if "name" not in names:
            return await self._players_of_status()
        players: list[Player] = []
        team: str | None = None
        for row in rows:
            if not isinstance(row, list) or len(row) != len(names) + 1:
                continue
            values = dict(zip(names, row[1:], strict=True))
            name = str(values["name"])
            if row[0] == "team":  # its players follow
                team = self._plain(name) or None
            elif row[0] == "player" and name:
                score, ping = whole(values.get("score")), whole(values.get("ping"))
                players.append(Player(name, self._plain(name) or "?", score, ping, team))
        return players

    async def _players_of_status(self) -> list[Player]:
        """Without ``scoreboard``. Names with colours cannot be kicked then."""
        return [
            Player(
                item.name, shown(item.name) or "?", item.score, item.ping, shown(item.team) or None
            )
            for item in (await self._status()).players
            if item.name
        ]

    @staticmethod
    def _plain(name: str) -> str:
        return shown(COLOUR.sub("", name))

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("serverKickPlayer", player, reason)

    async def ban(self, player: Player, reason: str = "") -> None:
        """By the serial of the game's installation and for good."""
        await self._remove("serverBanPlayer", player, reason)

    async def _remove(self, function: str, player: Player, reason: str) -> None:
        if player.id not in {item.id for item in await self.list_players()}:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))
        why = clean_reason(reason)[:MOST_REASON].strip()
        if first(await self._web.order("webadmin", function, player.id, why)) is not True:
            raise CommandRejectedError(M("The server refused to remove {name}.", name=player.name))

    # --- chat and console --------------------------------------------------------------------

    async def _run(self, code: str) -> str:
        try:
            answer = str(first(await self._web.order("runcode", "httpRun", code)) or "")
        except MissingFunctionError as exc:
            raise CommandRejectedError(
                M(
                    "The resource runcode does not run on the server. Messages and the console "
                    "need it: add it to mtaserver.conf."
                )
            ) from exc
        if answer == DENIED:
            raise CommandRejectedError(
                M("The account lacks the right command.srun, which messages and the console need.")
            )
        if NO_LOADSTRING.match(answer.replace("\\/", "/")):
            raise CommandRejectedError(
                M(
                    "The resource runcode may not run code yet. Type this into the server's own "
                    "console once: aclrequest allow runcode all"
                )
            )
        return answer

    async def say(self, message: str) -> None:
        answer = await self._run(f"outputChatBox({lua_text(message)})")
        if not answer.startswith(RESULTS + "true"):
            raise CommandRejectedError(M("The server refused: {answer}", answer=shown(answer)))

    async def console(self, command: str) -> str:
        code = command.strip()
        if not code:
            raise CommandRejectedError(M("This cannot be sent to the server as one command."))
        return (await self._run(code)).removeprefix(RESULTS)

    async def list_commands(self) -> CommandList:
        return CommandList(COMMANDS, complete=False)
