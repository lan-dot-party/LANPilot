"""Avorion. Facts and how they were measured: docs/games/survival.md. What to know:

* The status comes from the query of the game's own LAN browser. It has the server's description,
  not its name; the name is not told anywhere.
* ``/status`` writes a file on the server every time, so LANPilot does not use it.
* A backslash starts a color in messages, and quotes hold words together.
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
    Player,
    ProtocolError,
    ServerStatus,
)
from lanpilot.core.adapters.base import answer_lines
from lanpilot.core.transports import avorion
from lanpilot.core.transports.source_rcon import SourceRcon
from lanpilot.games.common import QUERY_TIMEOUT_SECONDS, shown
from lanpilot.games.survival.common import WORLD, ConsoleAdapter, WorldConnection
from lanpilot.i18n import M

RCON_PORT = 27015
ONLINE = re.compile(r"online players \((\d{1,5})\):")
# "/playerinfo -s -i": Steam id, number in the galaxy, name.
PLAYER = re.compile(r"(\d{1,20}) (\d{1,10}) (.+?) ?")
STEAM_ID = re.compile(r"\d{15,20}")
PLAYER_ID = re.compile(r"\d{1,20}")
HELP_LINE = re.compile(r"(/\w{1,40}): ?(.*)")


class AvorionConnection(WorldConnection):
    port: int = Field(
        default=avorion.QUERY_PORT,
        title=M("Query port"),
        description=M("UDP port for the status, 27003 unless the server starts with --query-port."),
        ge=1,
        le=65535,
    )
    rcon_port: int = Field(
        default=RCON_PORT,
        title=M("RCON port"),
        description=M("The value of rconPort in the galaxy's server.ini."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"),
        description=M("The value of rconPassword. Without one the server has no RCON."),
    )


def parse_players(answer: str) -> list[Player]:
    """The players in an answer to ``/playerinfo -s -i``."""
    players = []
    for line in answer_lines(answer):
        found = PLAYER.fullmatch(line)
        name = discovery.clean_text(found[3]) if found else None
        if found is None or name is None:
            continue
        steam = STEAM_ID.fullmatch(found[1]) is not None
        # Without Steam only the number in the galaxy is left, which the ban list does not take.
        players.append(Player(id=found[1] if steam else found[2], name=name, can_ban=steam))
    return players


class AvorionAdapter(ConsoleAdapter):
    id = "avorion"
    name = "Avorion"
    connection_schema = AvorionConnection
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
    stop_command = "/stop"
    ends_server = re.compile(r"[\s/\"']*stop\b", re.IGNORECASE)
    chat_max_length = 200

    def __init__(self, connection: ConnectionSettings) -> None:
        assert isinstance(connection, AvorionConnection)  # noqa: S101 - see base class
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
        info = await avorion.query(self._settings.host, self._settings.port, QUERY_TIMEOUT_SECONDS)
        return ServerStatus(
            name=shown(info.description, self.name),
            players=info.players,
            max_players=info.max_players,
            map=WORLD,
            password_protected=info.password,
        )

    async def _status_by_console(self) -> ServerStatus:
        online = ONLINE.match(await self._console.execute("/players"))
        if online is None:
            raise ProtocolError(M("The server's list of players could not be read."))
        return ServerStatus(name=self.name, players=int(online[1]), max_players=0, map=WORLD)

    async def list_players(self) -> Sequence[Player]:
        return parse_players(await self._console.execute("/playerinfo -s -i"))

    async def kick(self, player: Player, reason: str = "") -> None:
        # The game takes no reason.
        if not PLAYER_ID.fullmatch(player.id):
            raise CommandRejectedError(M("This player name cannot be sent to the server."))
        answer = await self._console.execute(f"/kick {player.id}")
        if "is not online" in answer:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))

    async def ban(self, player: Player, reason: str = "") -> None:
        if not STEAM_ID.fullmatch(player.id):
            raise CommandRejectedError(M("Only players with a Steam account can be banned."))
        # By number, because names in "/ban" may stand for somebody else. The second list counts
        # when the server lets in only the players on it.
        answer = await self._console.execute(f"/blacklist -a --id {player.id}")
        if "Blacklist" not in answer:
            raise CommandRejectedError(M("The server refused the request."))
        await self._console.execute(f"/whitelist -r --id {player.id}")
        await self._console.execute(f"/kick {player.id}")

    async def say(self, message: str) -> None:
        text = message.replace("\\", "/").replace('"', "'")
        await self._console.execute(f'/say "{text}"')

    async def list_commands(self) -> CommandList:
        commands = [
            ConsoleCommand(found[1], description=found[2])
            for line in answer_lines(await self._console.execute("/help"))
            if (found := HELP_LINE.fullmatch(line)) and not self.ends_server.match(line)
        ]
        if not commands:
            raise ProtocolError(M("The server's list of commands could not be read."))
        return CommandList(commands)

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        packets = [(avorion.question(), avorion.QUERY_PORT)]
        found = {}
        for reply in await discovery.broadcast(networks, packets, wait):
            info = avorion.parse(reply.data)
            if info is not None:
                name = discovery.clean_text(info.description)
                found[reply.host, reply.port] = DiscoveredServer(
                    cls.id, reply.host, reply.port, name=name
                )
        return [found[key] for key in sorted(found)]
