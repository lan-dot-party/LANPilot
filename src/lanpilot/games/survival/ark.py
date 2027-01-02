"""ARK: Survival Evolved. Facts and how they were measured: docs/games/survival.md. What to know:

* RCON reads one packet at a time and ignores what arrives together with it. Every answer is one
  packet, however long, and a command without an answer gets a sentence that says so.
* ``KickPlayer`` and ``BanPlayer`` say "Kicked" and "Banned" for anybody, so LANPilot looks into
  the list of players first.
* Letters outside ASCII arrive broken, so messages are written without them.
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
from lanpilot.games.common import QUERY_TIMEOUT_SECONDS, find_by_a2s, in_ascii, shown
from lanpilot.games.survival.common import WORLD, ConsoleAdapter, WorldConnection
from lanpilot.i18n import M

QUERY_PORT = 27015
RCON_PORT = 27020
FOLDER = "ark_survival_evolved"
NOBODY = "No Players Connected"
NO_ANSWER = "Server received, But no response!!"
PLAYER_LINE = re.compile(r"\d{1,5}\. (.*), ([A-Za-z0-9]{1,64})")
PLAYER_ID = re.compile(r"[A-Za-z0-9]{1,64}")
# The server puts its version behind its name: "My ARK - (v361.7)"
NAME = re.compile(r"(.*) - \(v([0-9.]{1,20})\)")


class ArkConnection(WorldConnection):
    port: int = Field(
        default=QUERY_PORT,
        title=M("Query port"),
        description=M("The value of -QueryPort on the server's command line."),
        ge=1,
        le=65535,
    )
    rcon_port: int = Field(
        default=RCON_PORT,
        title=M("RCON port"),
        description=M("The value of RCONPort in GameUserSettings.ini."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("Admin password"),
        description=M("The value of ServerAdminPassword in GameUserSettings.ini."),
    )


def parse_players(answer: str) -> list[Player]:
    """The players in an answer to ``ListPlayers``: ``0. <name>, <id>`` each."""
    lines = [line.strip() for line in answer_lines(answer) if line.strip()]
    if lines == [NOBODY]:
        return []
    players = []
    for line in lines:
        found = PLAYER_LINE.fullmatch(line)
        if found is None:
            raise ProtocolError(M("The server's list of players could not be read."))
        name = discovery.clean_text(found[1].strip()) or found[2]
        players.append(Player(id=found[2], name=name))
    if not players:
        raise ProtocolError(M("The server's list of players could not be read."))
    return players


class ArkAdapter(ConsoleAdapter):
    id = "ark"
    name = "ARK: Survival Evolved"
    connection_schema = ArkConnection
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
    stop_command = "DoExit"
    ends_server = re.compile(r"(?:doexit|quit|exit)(?![a-z0-9])", re.IGNORECASE)
    chat_max_length = 200

    def __init__(self, connection: ConnectionSettings) -> None:
        assert isinstance(connection, ArkConnection)  # noqa: S101 - see base class
        self._settings = connection
        super().__init__(connection)

    def _new_console(self) -> SourceRcon:
        return SourceRcon(
            self._settings.host,
            self._settings.rcon_port,
            self._settings.rcon_password.get_secret_value(),
            timeout_seconds=10.0,  # saving the world takes seconds
            single_packet_answers=True,
        )

    async def _status_by_query(self) -> ServerStatus:
        info = await a2s.query_info(self._settings.host, self._settings.port, QUERY_TIMEOUT_SECONDS)
        named = NAME.fullmatch(info.name)
        return ServerStatus(
            name=shown(named[1] if named else info.name, self.name),
            players=info.players,
            max_players=info.max_players,
            map=_map(info.map),
            password_protected=info.password,
            details={M("Version"): named[2]} if named else {},
        )

    async def _status_by_console(self) -> ServerStatus:
        # The console tells neither the name nor how many may play.
        players = await self.list_players()
        return ServerStatus(name=self.name, players=len(players), max_players=0, map=WORLD)

    async def list_maps(self) -> Sequence[MapRef]:
        await self.list_players()
        return [(await self.query()).map or WORLD]

    async def list_players(self) -> Sequence[Player]:
        return parse_players(await self._console.execute("ListPlayers"))

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("KickPlayer", player)

    async def ban(self, player: Player, reason: str = "") -> None:
        await self._remove("BanPlayer", player)

    async def _remove(self, command: str, player: Player) -> None:
        if not PLAYER_ID.fullmatch(player.id):
            raise CommandRejectedError(M("This player cannot be removed over RCON."))
        if all(item.id != player.id for item in await self.list_players()):
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))
        await self._console.execute(f"{command} {player.id}")

    async def say(self, message: str) -> None:
        text = " ".join(in_ascii(message).split())
        if not text:
            raise CommandRejectedError(M("This game can only show messages in Latin letters."))
        await self._console.execute(f"ServerChat {text}")

    async def console(self, command: str) -> str:
        answer = await super().console(command)
        return "" if answer.strip() == NO_ANSWER else answer

    async def _stop(self) -> None:
        await self._console.execute("SaveWorld")
        await super()._stop()

    async def list_commands(self) -> CommandList:
        return COMMANDS

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        return await find_by_a2s(cls.id, FOLDER, networks, wait, (QUERY_PORT,))


def _map(name: str) -> MapRef:
    """The world, called after its map ("TheIsland")."""
    return MapRef("world", name=shown(name, "World"))


COMMANDS = CommandList(
    (
        ConsoleCommand("ListPlayers", description=M("Players on the server with their ids")),
        ConsoleCommand("KickPlayer", M("<id>"), M("Remove a player from the server")),
        ConsoleCommand("BanPlayer", M("<id>"), M("Ban a player")),
        ConsoleCommand("UnbanPlayer", M("<id>"), M("Lift a ban")),
        ConsoleCommand("ServerChat", M("<text>"), M("Message to everyone")),
        ConsoleCommand("Broadcast", M("<text>"), M("Message in a window everyone has to close")),
        ConsoleCommand("GetChat", description=M("What was said since the last question")),
        ConsoleCommand("SaveWorld", description=M("Save the world")),
        ConsoleCommand("SetMessageOfTheDay", M("<text>"), M("Message people see when they join")),
        ConsoleCommand("ShowMessageOfTheDay", description=M("Show that message to everyone")),
        ConsoleCommand("SetTimeOfDay", M("<hour>:<minute>"), M("Set the time of day")),
        ConsoleCommand(
            "DestroyWildDinos", description=M("Remove all wild creatures; new ones come")
        ),
    ),
    complete=False,
)
