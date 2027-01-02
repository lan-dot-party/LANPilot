"""Vintage Story, by joining the game as a player with the right privileges. Facts and how they
were measured: docs/games/survival.md. What to know:

* It needs a server that does not ask the game's account server who a player is
  (``VerifyPlayerAuth``). On such a server everybody can pass themselves off as anybody whose UID
  they know, and the game tells players the UIDs of others, LANPilot's included.
* LANPilot is admitted, but never enters the world. It counts as a player, so it is left out of
  the list and of the number of places.
* Names are not unique here. A kick or ban by name hits everybody who has it.
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import Field, SecretStr, field_validator

from lanpilot.core.adapters import (
    AuthenticationError,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
    Player,
    ProtocolError,
    ServerStatus,
)
from lanpilot.core.transports.vintagestory import GAME_PORT, VintageStoryServer
from lanpilot.games.common import clean_reason, shown
from lanpilot.games.survival.common import WORLD, WorldAdapter, WorldConnection
from lanpilot.i18n import M

# The rule of the game.
NAME = re.compile(r"[\w-]{1,16}")
UID = re.compile(r"[A-Za-z0-9+/=_-]{16,64}")
NEEDED = ("readlists", "kick", "ban")
CONTROL = "controlserver"
# "Playing [10] ben [::ffff:192.0.2.7]:47282 (36ms) (179s inactive)". Who is waiting for a place
# is "Queued", and who has not said their name yet "Connecting". Versions 1.20 and 1.21 only list
# who is in the world: "[10] ben [::ffff:192.0.2.7]:47282".
CLIENT = re.compile(
    r"(?:(Admitted|Connected|Playing) )?\[(\d{1,9})\] ([\w-]{1,16}) \S{1,80}(?: \((\d{1,9})ms\).*)?"
)
PLACES = re.compile(r"Players online: \d{1,5} / (\d{1,5})(?: .*)?")
# "/ban <player name> <duration> <reason>  :  Ban a player from the server"
HELP_ENTRY = re.compile(r"/([^\s/]{1,40})((?: [<\[][^<>\[\]]*[>\]])*)\s+:\s*(.*)")
ENDS_SERVER = {"stop", "hardstop"}
DETAILS_SECONDS = 60.0
# The game's account server is asked about names nobody has used on this server.
PATIENCE_SECONDS = 2.0


class VintageStoryConnection(WorldConnection):
    port: int = Field(
        default=GAME_PORT,
        title=M("Game port"),
        description=M("The value of Port in serverconfig.json (TCP)."),
        ge=1,
        le=65535,
    )
    player_name: str = Field(
        default="LANPilot",
        title=M("Name of LANPilot's player"),
        description=M(
            "Nobody else should use this name. After LANPilot's first visit, give the player its "
            "rights on the server's console: /player LANPilot role sumod"
        ),
    )
    player_uid: SecretStr = Field(
        title=M("UID of LANPilot's player"),
        description=M(
            "Make one up: 16 to 64 random letters and digits. It works like a password, because "
            "LANPilot can only join servers with VerifyPlayerAuth set to false in "
            "serverconfig.json, and these believe every UID."
        ),
    )
    password: SecretStr = Field(
        default=SecretStr(""),
        title=M("Server password"),
        description=M("The password players need to join. Leave it empty if there is none."),
    )

    @field_validator("player_name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        if not NAME.fullmatch(value):
            raise ValueError(M("must be 1 to 16 letters, digits, - or _"))
        return value

    @field_validator("player_uid")
    @classmethod
    def _check_uid(cls, value: SecretStr) -> SecretStr:
        if not UID.fullmatch(value.get_secret_value()):
            raise ValueError(M("must be 16 to 64 letters and digits"))
        return value


@dataclass(frozen=True)
class Client:
    number: str
    name: str
    ping: int | None


def ends_server(line: str) -> bool:
    """The game drops every slash in the name of a command, and can run one command by another:
    /executeas <player> <command>."""
    words = line.replace("/", "").lower().split()
    return (words[:1] == ["executeas"] and not ENDS_SERVER.isdisjoint(words)) or (
        bool(words) and words[0] in ENDS_SERVER
    )


class VintageStoryAdapter(WorldAdapter):
    id = "vintagestory"
    name = "Vintage Story"
    connection_schema = VintageStoryConnection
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
        }
    )
    chat_max_length = 200

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, VintageStoryConnection)  # noqa: S101 - see base class
        self._own_name = connection.player_name
        self._server = VintageStoryServer(
            connection.host,
            connection.port,
            connection.player_name,
            connection.player_uid.get_secret_value(),
            connection.password.get_secret_value(),
        )
        self._places = 0
        self._places_until = 0.0

    async def close(self) -> None:
        await self._server.close()

    async def _privileges(self) -> frozenset[str]:
        """In every language of the server the names stand behind the last colon."""
        answer = " ".join(await self._server.command("self privileges"))
        return frozenset(name.strip() for name in answer.rpartition(":")[2].split(","))

    def _lacks(self, names: Sequence[str]) -> AuthenticationError:
        return AuthenticationError(
            M(
                "LANPilot's player lacks privileges on this server: {names}. On the server's "
                "console, enter: /player {player} role sumod, and /player {player} privilege "
                "grant controlserver",
                names=", ".join(names),
                player=self._own_name,
            )
        )

    async def _check_console(self) -> None:
        given = await self._privileges()
        if missing := [name for name in NEEDED if name not in given]:
            raise self._lacks(missing)

    async def _clients(self) -> list[Client]:
        """Everybody but LANPilot, who is the one under its name that never gets further than
        being admitted."""
        answer = "\n".join(await self._server.command("list clients"))
        found = [match for line in answer.split("\n") if (match := CLIENT.fullmatch(line.strip()))]
        if not found:
            await self._check_console()
        own = next(
            (match for match in found if match[1] == "Admitted" and match[3] == self._own_name),
            None,
        )
        return [
            Client(match[2], match[3], int(match[4]) if match[4] else None)
            for match in found
            if match is not own
        ]

    async def _read_places(self) -> int:
        """0 if LANPilot's player may not ask for it. LANPilot takes one of the places."""
        if time.monotonic() >= self._places_until:
            answer = "\n".join(await self._server.command("stats"))
            lines = (PLACES.fullmatch(line.strip()) for line in answer.split("\n"))
            self._places = next((int(line[1]) - 1 for line in lines if line), 0)
            self._places_until = time.monotonic() + DETAILS_SECONDS
        return self._places

    async def query(self) -> ServerStatus:
        name, version = await self._server.describe()
        players = await self._clients()
        return ServerStatus(
            name=shown(name, self.name),
            players=len(players),
            max_players=max(0, await self._read_places()),
            map=WORLD,
            details={M("Version"): shown(version)} if version else {},
        )

    async def list_players(self) -> Sequence[Player]:
        return [
            Player(id=client.number, name=client.name, ping=client.ping)
            for client in await self._clients()
        ]

    async def _named(self, player: Player) -> str:
        """The player's name, as the server has it now. Numbers are never used twice."""
        for client in await self._clients():
            if (client.number, client.name) == (player.id, player.name):
                if client.name == self._own_name:
                    raise CommandRejectedError(
                        M(
                            "This player has the same name as LANPilot's, and the game tells them "
                            "apart by name only."
                        )
                    )
                return client.name
        raise CommandRejectedError(M("No player named {name} is online.", name=player.name))

    async def _remove(self, player: Player, command: str) -> None:
        answer = await self._server.command(command)
        if any(client.number == player.id for client in await self._clients()):
            raise CommandRejectedError(
                shown(" ".join(answer)) or M("The server did not remove the player.")
            )

    async def kick(self, player: Player, reason: str = "") -> None:
        name = await self._named(player)
        await self._remove(player, f"kick {name} {clean_reason(reason, '<>')}".strip())

    async def ban(self, player: Player, reason: str = "") -> None:
        name = await self._named(player)
        why = clean_reason(reason, "<>")
        await self._remove(player, f"ban {name} 100 year {why}" if why else f"hardban {name}")

    async def say(self, message: str) -> None:
        text = message.strip()
        if text:
            await self._server.chat(f'"{text}"' if text.startswith(("/", ".")) else text)

    async def console(self, command: str) -> str:
        line = command.strip()
        if ends_server(line):
            raise CommandRejectedError(
                M(
                    "LANPilot does not end this server from the console. Use Restart, "
                    "which is offered only for servers that are started again automatically."
                )
            )
        self._places_until = 0.0  # the command may change them
        answer = await self._server.command(
            line.removeprefix("/").strip(), patience=PATIENCE_SECONDS
        )
        return "\n".join(answer).strip()

    async def list_commands(self) -> CommandList:
        """All commands of the server and of its mods that LANPilot may use."""
        answer = "\n".join(await self._server.command("help"))
        commands = [
            ConsoleCommand(found[1], description=found[3].strip(), arguments=found[2].strip())
            for line in answer.split("\n")
            if (found := HELP_ENTRY.fullmatch(line.strip()))
        ]
        if not commands:
            raise ProtocolError(M("The server's list of commands could not be read."))
        return CommandList(commands)

    async def _stop(self) -> None:
        if CONTROL not in await self._privileges():
            raise self._lacks([CONTROL])
        await self._server.end("stop")
