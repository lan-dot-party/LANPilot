"""Project Zomboid. Facts and how they were measured: docs/games/survival.md. What to know:

* The status comes from the Steam query on the game port. A server started with ``-nosteam`` has
  none; RCON's ``showoptions`` then tells the name, the maximum and the map.
* Commands and their arguments are split at spaces, except inside double quotes, and there is no
  way to write a quote.
* Answers and help are in the language of the server's system, except the ones LANPilot reads.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from ipaddress import IPv4Network

from pydantic import Field, SecretStr

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
    DiscoveredServer,
    MapRef,
    Player,
    ProtocolError,
    ServerStatus,
)
from lanpilot.core.adapters.base import answer_lines
from lanpilot.core.transports import a2s
from lanpilot.core.transports.source_rcon import SourceRcon
from lanpilot.games.common import QUERY_TIMEOUT_SECONDS, clean_reason, find_by_a2s, shown
from lanpilot.games.survival.common import ConsoleAdapter, WorldConnection
from lanpilot.i18n import M

GAME_PORT = 16261
RCON_PORT = 27015
FOLDER = "zomboid"
CONNECTED = re.compile(r"Players connected \((\d{1,5})\):")
VERSION = re.compile(r"(?:^|;)VERSION:([0-9A-Za-z.+-]{1,30})")
OPTION = re.compile(r"\* (\w{1,60})=(.*)")
HELP_LINE = re.compile(r"\* (\w{1,60}) : (.*)")
NO_TEXT = "UI_"  # a text the server's translation does not have
MAX_NAME = 64


class ZomboidConnection(WorldConnection):
    port: int = Field(
        default=GAME_PORT,
        title=M("Game port"),
        description=M("The value of DefaultPort in the server's ini file."),
        ge=1,
        le=65535,
    )
    rcon_port: int = Field(
        default=RCON_PORT,
        title=M("RCON port"),
        description=M("The value of RCONPort."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"),
        description=M("The value of RCONPassword. Without one the server has no RCON."),
    )


def can_be_sent(name: str) -> bool:
    return bool(name.strip()) and '"' not in name and len(name) <= MAX_NAME and name.isprintable()


def parse_players(answer: str) -> list[Player]:
    """The players in an answer to ``players``."""
    first, *lines = answer_lines(answer)
    if CONNECTED.match(first) is None:
        raise ProtocolError(M("The server's list of players could not be read."))
    players = []
    for line in lines:
        name = line.removeprefix("-")
        text = discovery.clean_text(name)
        if line.startswith("-") and text is not None:
            safe = can_be_sent(name)
            players.append(Player(id=name, name=text, can_kick=safe, can_ban=safe))
    return players


class ZomboidAdapter(ConsoleAdapter):
    id = "zomboid"
    name = "Project Zomboid"
    connection_schema = ZomboidConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.BAN,
            Capability.CHAT,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.RESTART_HARD,
            Capability.DISCOVER,
        }
    )
    stop_command = "quit"
    ends_server = re.compile(r"quit\b", re.IGNORECASE)
    chat_max_length = 200

    def __init__(self, connection: ConnectionSettings) -> None:
        assert isinstance(connection, ZomboidConnection)  # noqa: S101 - see base class
        self._settings = connection
        super().__init__(connection)

    def _new_console(self) -> SourceRcon:
        return SourceRcon(
            self._settings.host,
            self._settings.rcon_port,
            self._settings.rcon_password.get_secret_value(),
            mirrored_marker=True,
        )

    async def _status_by_query(self) -> ServerStatus:
        info = await a2s.query_info(self._settings.host, self._settings.port, QUERY_TIMEOUT_SECONDS)
        version = VERSION.search(info.keywords)
        return ServerStatus(
            name=shown(info.name, self.name),
            players=info.players,
            max_players=info.max_players,
            map=_map(info.map),
            password_protected=info.password,
            details={M("Version"): version[1]} if version else {},
        )

    async def _status_by_console(self) -> ServerStatus:
        players = parse_players(await self._console.execute("players"))
        options = {
            found[1]: found[2]
            for line in answer_lines(await self._console.execute("showoptions"))
            if (found := OPTION.fullmatch(line))
        }
        most = options.get("MaxPlayers", "")
        return ServerStatus(
            name=shown(options.get("PublicName", ""), self.name),
            players=len(players),
            max_players=int(most) if re.fullmatch(r"[0-9]{1,5}", most) else 0,
            map=_map(options.get("Map", "")),
        )

    async def list_maps(self) -> Sequence[MapRef]:
        await self.list_players()
        return [(await self.query()).map or _map("")]

    async def list_players(self) -> Sequence[Player]:
        return parse_players(await self._console.execute("players"))

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("kickuser", player, reason)

    async def ban(self, player: Player, reason: str = "") -> None:
        await self._remove("banuser", player, reason)

    async def _remove(self, command: str, player: Player, reason: str) -> None:
        if not can_be_sent(player.id):
            raise CommandRejectedError(M("This player name cannot be sent to the server."))
        line = f'{command} "{player.id}"'
        why = clean_reason(reason, '"')
        answer = await self._console.execute(f'{line} -r "{why}"' if why else line)
        if "doesn't exist" in answer:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))
        if "can't be" in answer:
            raise CommandRejectedError(M("The server protects this player."))

    async def say(self, message: str) -> None:
        text = message.replace('"', "'")
        await self._console.execute(f'servermsg "{text}"')

    async def list_commands(self) -> CommandList:
        commands = [
            ConsoleCommand(found[1], description="" if found[2].startswith(NO_TEXT) else found[2])
            for line in answer_lines(await self._console.execute("help"))
            if (found := HELP_LINE.fullmatch(line)) and not self.ends_server.fullmatch(found[1])
        ]
        if not commands:
            raise ProtocolError(M("The server's list of commands could not be read."))
        return CommandList(commands)

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        return await find_by_a2s(cls.id, FOLDER, networks, wait, (GAME_PORT,))


def _map(name: str) -> MapRef:
    """The world, called after the map it is made of ("Muldraugh, KY")."""
    return MapRef("world", name=shown(name, "World"))
