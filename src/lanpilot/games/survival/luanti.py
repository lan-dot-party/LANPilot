"""Luanti (formerly Minetest), by joining the game as a player with the right privileges. Facts
and how they were measured: docs/games/survival.md. What to know:

* LANPilot stays on the server while it watches it, because every visit is announced to all
  players. Its player is left out of the list and of the number of places.
* There is no ban. The game bans addresses, not names, and throws out everybody who has the
  address at once. LANPilot is not told the address of a player before, so a ban could lock out
  LANPilot itself for good (measured).
* Every game and mod can add commands and change the built-in ones, so results are checked by
  what the server does, not by what it says, wherever that is possible.
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from ipaddress import IPv4Network

from pydantic import Field, SecretStr, field_validator

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    AuthenticationError,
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
from lanpilot.core.transports import luanti
from lanpilot.core.transports.luanti import GAME_PORT, LuantiServer
from lanpilot.games.common import clean_reason, shown
from lanpilot.games.survival.common import WORLD, WorldAdapter, WorldConnection
from lanpilot.i18n import M

NAME = re.compile(r"[A-Za-z0-9_-]{1,20}")
NEEDED = ("server", "kick")
STATUS = re.compile(
    r"# Server: version: (?P<version>.*?) \| game: (?P<game>.*?) \| uptime: .*", re.DOTALL
)
HELP_ENTRY = re.compile(r"/([^ :]{1,60})(?: (.*?))?(?:: (.*))?")
HELP_HEAD = "Available commands:"
# The first is the server's own (-1 calls off one that was announced), the second Mineclonia's.
ENDS_SERVER = re.compile(r"/?\s*(?:shutdown(?!\S)(?!\s+-1\s*$)|stop(?!\S))")
# The help opens as a window in the game unless the option t is given.
HELP = re.compile(r"/help(?!\S)(?!.*\s-[a-z]*t)")
DETAILS_SECONDS = 60.0
KICK_SECONDS = 5.0


class LuantiConnection(WorldConnection):
    port: int = Field(
        default=GAME_PORT,
        title=M("Game port"),
        description=M("The value of port in minetest.conf (UDP)."),
        ge=1,
        le=65535,
    )
    player_name: str = Field(
        default="lanpilot",
        title=M("Name of LANPilot's player"),
        description=M(
            "The value of name in minetest.conf, which gives a player all privileges, or a player "
            "with the privileges server and kick. Nobody else can play under this name."
        ),
    )
    password: SecretStr = Field(
        title=M("Password of LANPilot's player"),
        description=M(
            "If the server does not know the name yet, LANPilot creates the player with this "
            "password. Do so before others can reach the server: whoever comes first under the "
            "name owns it."
        ),
    )

    @field_validator("player_name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        if not NAME.fullmatch(value) or value.lower() == "singleplayer":
            raise ValueError(M("must be 1 to 20 letters, digits, - or _"))
        return value

    @field_validator("password")
    @classmethod
    def _check_password(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value():
            raise ValueError(M("must not be empty"))
        return value


@dataclass(frozen=True)
class Details:
    """What hardly ever changes."""

    name: str
    version: str
    game: str
    places: int  # 0: not known


def setting(lines: Sequence[str], name: str) -> str:
    """The value in an answer to ``/set name``, "" if there is none."""
    start = f"{name} = "
    return next((line[len(start) :] for line in lines if line.startswith(start)), "")


class LuantiAdapter(WorldAdapter):
    id = "luanti"
    name = "Luanti"
    connection_schema = LuantiConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.CHAT,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.RESTART_HARD,
            Capability.DISCOVER,
        }
    )
    chat_max_length = 200

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, LuantiConnection)  # noqa: S101 - see base class
        self._server = LuantiServer(
            connection.host,
            connection.port,
            connection.player_name,
            connection.password.get_secret_value(),
        )
        self._details: Details | None = None
        self._details_until = 0.0

    async def close(self) -> None:
        await self._server.close()

    async def _read_details(self) -> Details:
        """Three chat lines, which the server counts; so not with every look at the status."""
        if self._details is not None and time.monotonic() < self._details_until:
            return self._details
        found = next(
            (
                match
                for line in await self._server.say("/status")
                if (match := STATUS.fullmatch(line))
            ),
            None,
        )
        places, name = "", ""
        if "server" in await self._server.privileges():
            places = setting(await self._server.say("/set max_users"), "max_users")
            name = setting(await self._server.say("/set server_name"), "server_name")
        self._details = Details(
            name=shown(name, self.name),
            version=shown(found["version"]) if found else "",  # a mod can replace the answer
            game=shown(found["game"]) if found else "",
            # LANPilot's player counts like any other.
            places=int(places) - 1 if re.fullmatch(r"[1-9]\d{0,4}", places) else 0,
        )
        self._details_until = time.monotonic() + DETAILS_SECONDS
        return self._details

    async def query(self) -> ServerStatus:
        players = await self._server.players()
        try:
            known = await self._read_details()
        except CommandRejectedError:  # too many chat lines: the next look will do
            known = self._details or Details(self.name, "", "", 0)
        details = {M("Version"): known.version, M("Game"): known.game}
        return ServerStatus(
            name=known.name,
            players=len(players),
            max_players=known.places,
            map=WORLD,
            details={title: value for title, value in details.items() if value},
        )

    async def _check_console(self) -> None:
        missing = [name for name in NEEDED if name not in await self._server.privileges()]
        if missing:
            raise AuthenticationError(
                M(
                    "LANPilot's player lacks privileges on this server: {names}. Set name in "
                    "minetest.conf to the player, or grant them on the server's console.",
                    names=", ".join(missing),
                )
            )

    async def list_players(self) -> Sequence[Player]:
        return [
            Player(id=name, name=name, can_ban=False)
            for name in await self._server.players()
            if NAME.fullmatch(name)
        ]

    async def kick(self, player: Player, reason: str = "") -> None:
        if not NAME.fullmatch(player.id) or player.id not in await self._server.players():
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))
        answer = await self._server.say(f"/kick {player.id} {clean_reason(reason)}".strip())
        if not await self._server.gone(player.id, KICK_SECONDS):
            raise CommandRejectedError(
                shown(" ".join(answer)) or M("The server did not remove the player.")
            )

    async def say(self, message: str) -> None:
        text = message.strip()
        if text:
            # Behind a quotation mark it is not a command.
            await self._server.say(f'"{text}"' if text.startswith("/") else text)

    async def console(self, command: str) -> str:
        line = command.strip()
        if ENDS_SERVER.match(line):
            raise CommandRejectedError(
                M(
                    "LANPilot does not end this server from the console. Use Restart, "
                    "which is offered only for servers that are started again automatically."
                )
            )
        line = "/" + line.removeprefix("/").strip()
        if HELP.match(line):
            line += " -t"
        self._details = None  # the command may change them
        return "\n".join(await self._server.say(line))

    async def list_commands(self) -> CommandList:
        """All commands of the server, of its game and of its mods that LANPilot may use."""
        for answer in await self._server.say("/help all -t"):
            head, *lines = answer.split("\n")
            if head != HELP_HEAD:
                continue
            return CommandList(
                [
                    ConsoleCommand(
                        found[1], description=(found[3] or "").strip(), arguments=found[2] or ""
                    )
                    for line in lines
                    if (found := HELP_ENTRY.fullmatch(line))
                ]
            )
        raise ProtocolError(M("The server's list of commands could not be read."))

    async def _stop(self) -> None:
        # Without the option -r the game does not offer players to join again.
        await self._server.end("/shutdown 0 -r")

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        """Servers give a number to everybody who knocks, and forget it after half a minute."""
        replies = await discovery.broadcast(networks, [(luanti.KNOCK, GAME_PORT)], wait)
        found = {
            (reply.host, reply.port): DiscoveredServer(cls.id, reply.host, reply.port)
            for reply in replies
            if luanti.peer_given(reply.data) is not None
        }
        return list(found.values())
