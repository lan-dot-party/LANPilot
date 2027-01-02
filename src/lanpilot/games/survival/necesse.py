"""Necesse, by joining the game as the server's owner. Facts and how they were measured:
docs/games/survival.md. What to know:

* **The owner number is the password**, see docs/protocols/necesse.md. LANPilot's own line in the
  list of players contains it, so it is taken out of everything that is shown.
* ``kick`` takes a name and nothing else, and two players can have the same one. The server then
  takes the first, so only that one can be kicked.
* ``ban`` blocks the name of a player who is online and the number of one who is not. LANPilot
  kicks first, so that the ban holds under another name as well.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from ipaddress import IPv4Network

from pydantic import Field, SecretStr, field_validator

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
from lanpilot.core.transports import necesse
from lanpilot.core.transports.necesse import GAME_PORT, LAN_PORTS, LAST_NUMBER, NecesseServer
from lanpilot.games.common import clean_reason, shown
from lanpilot.games.survival.common import WORLD, WorldAdapter, WorldConnection
from lanpilot.i18n import M

SHORTEST_NUMBER = 12
STEAM_ID = re.compile(r"7656119\d{10}")
PLAYERS_HEAD = re.compile(r"Players online: (\d{1,3})/\d{1,3}")
# 'Slot 2: 572151549916377337 "[teleport=Ben]", latency: 12, level: [...],conn: 192.0.2.7:5020'.
# The game allows letters, digits and spaces in names.
PLAYER = re.compile(
    r'Slot (\d{1,3}): (-?\d{1,19}) "\[teleport=([^\]"]*)\]", latency: (\d{1,9}), level: .*'
)
# What LANPilot may put between quotation marks.
NAME = re.compile(r"[\w ]{1,40}")
HELP_HEAD = re.compile(r"Commands page \d+ of (\d{1,2}) \(.*\):")
HELP_ENTRY = re.compile(r"/([a-z0-9]{1,40})(?: (.*))?")
ENDS_SERVER = re.compile(r"/?\s*(?:stop|quit|exit)(?!\S)", re.IGNORECASE)
LIST_TRIES = 3
HIDDEN = "***"


class NecesseConnection(WorldConnection):
    port: int = Field(
        default=GAME_PORT,
        title=M("Game port"),
        description=M("The value of port in server.cfg (UDP)."),
        ge=1,
        le=65535,
    )
    owner_number: SecretStr = Field(
        title=M("Owner number"),
        description=M(
            "The number behind -owner on the server's command line. Choose a random one with 12 to "
            "18 digits. It works like a password: whoever knows it owns the server."
        ),
    )
    password: SecretStr = Field(
        default=SecretStr(""),
        title=M("Password for players"),
        description=M("The value of password in server.cfg, if the server has one."),
    )

    @field_validator("owner_number")
    @classmethod
    def _check_number(cls, value: SecretStr) -> SecretStr:
        text = value.get_secret_value().strip()
        if not (text.isascii() and text.isdigit()) or text.startswith("0"):
            raise ValueError(M("must be a number"))
        if len(text) < SHORTEST_NUMBER or int(text) > LAST_NUMBER:
            raise ValueError(M("must have 12 to 18 digits"))
        if STEAM_ID.fullmatch(text):
            raise ValueError(M("must not be a Steam ID, which is public"))
        return SecretStr(text)


def parse_players(lines: Sequence[str], own: int) -> list[Player]:
    """The players in an answer to ``players``, without LANPilot.

    Any player can make the server print a line that looks like one of these. So there must be one
    head and as many lines as it says, with the slots in order."""
    heads = [found for line in lines if (found := PLAYERS_HEAD.fullmatch(line.strip()))]
    entries = [found for line in lines if (found := PLAYER.fullmatch(line.strip()))]
    slots = [int(entry[1]) for entry in entries]
    if len(heads) != 1 or len(entries) != int(heads[0][1]) or slots != sorted(set(slots)):
        raise ProtocolError(M("The server's list of players could not be read."))
    players, names = [], set()
    for entry in entries:
        number, name = entry[2], entry[3]
        if int(number) == own:
            continue
        # The server looks for a part of the name if none fits, so it has to be exact.
        kickable = name.lower() not in names and bool(NAME.fullmatch(name)) and name == shown(name)
        names.add(name.lower())
        players.append(
            Player(
                id=number,
                name=shown(name, number),
                ping=int(entry[4]) or None,  # 0: not measured yet
                can_kick=kickable,
            )
        )
    return players


def quoted(text: str) -> str:
    """One argument of a command: the server drops quotation marks and apostrophes elsewhere."""
    return '"' + text.replace('"', "'") + '"'


class NecesseAdapter(WorldAdapter):
    id = "necesse"
    name = "Necesse"
    connection_schema = NecesseConnection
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
    chat_max_length = 200

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, NecesseConnection)  # noqa: S101 - see base class
        self._number = int(connection.owner_number.get_secret_value())
        self._server = NecesseServer(
            connection.host,
            connection.port,
            self._number,
            connection.password.get_secret_value(),
        )

    async def query(self) -> ServerStatus:
        status = await self._server.status()
        details: dict[str, str] = {M("Version"): shown(status.version)}
        if status.difficulty:
            details[M("Difficulty")] = status.difficulty
        return ServerStatus(
            name=self.name,  # the servers of this game have no name
            players=status.players,
            max_players=status.places,
            map=WORLD,
            password_protected=status.password,
            details=details,
        )

    async def _check_console(self) -> None:
        await self._server.run()

    async def list_players(self) -> Sequence[Player]:
        if (await self._server.status()).players == 0:
            return []  # do not wake a server that sleeps because it is empty
        for remaining in reversed(range(LIST_TRIES)):
            [lines] = await self._server.run("players")
            try:
                return parse_players(lines, self._number)
            except ProtocolError:
                if not remaining:
                    raise
        raise AssertionError  # pragma: no cover

    async def _find(self, player: Player) -> Player:
        """The player as the server has them now. LANPilot's own number is not in this list."""
        for found in await self.list_players():
            if found.id == player.id:
                return found
        raise CommandRejectedError(M("No player named {name} is online.", name=player.name))

    def _kick_command(self, player: Player, reason: str) -> str:
        if not player.can_kick or not NAME.fullmatch(player.name):
            raise CommandRejectedError(
                M("{name} cannot be kicked on this server.", name=player.name)
            )
        # An empty argument is an error.
        return f"kick {quoted(player.name)} {quoted(clean_reason(reason) or 'LANPilot')}"

    async def kick(self, player: Player, reason: str = "") -> None:
        command = self._kick_command(await self._find(player), reason)
        [answer] = await self._server.run(command)
        if any(item.id == player.id for item in await self.list_players()):
            raise CommandRejectedError(
                self._shown(answer) or M("The server did not remove the player.")
            )

    async def ban(self, player: Player, reason: str = "") -> None:
        found = await self._find(player)
        command = f"ban {int(found.id)}"
        done = (f"Banned {found.id}.", f"{found.id} is already banned.")
        commands = [command]
        if found.can_kick:
            commands.insert(0, self._kick_command(found, reason))
        # Who is still online is thrown out by the ban, which then only blocks the name.
        for _ in range(2):
            answer = (await self._server.run(*commands))[-1]
            if any(line.strip() in done for line in answer):
                return
            commands = [command]
        raise CommandRejectedError(self._shown(answer) or M("The server refused the request."))

    async def say(self, message: str) -> None:
        if message.strip():
            await self._server.run(f"say {quoted(message)}")

    def _shown(self, lines: Sequence[str]) -> str:
        return "\n".join(lines).replace(str(self._number), HIDDEN)

    async def console(self, command: str) -> str:
        if ENDS_SERVER.match(command.strip()):
            raise CommandRejectedError(
                M(
                    "LANPilot does not end this server from the console. Use Restart, "
                    "which is offered only for servers that are started again automatically."
                )
            )
        [answer] = await self._server.run(command.strip().removeprefix("/"))
        return self._shown(answer)

    async def list_commands(self) -> CommandList:
        """The server lists them in pages of five, without those that end it."""
        [first] = await self._server.run("help")
        pages = [found for line in first if (found := HELP_HEAD.fullmatch(line.strip()))]
        if not pages:
            raise ProtocolError(M("The server's list of commands could not be read."))
        more = await self._server.run(
            *(f"help {number}" for number in range(2, int(pages[0][1]) + 1))
        )
        commands = {
            found[1]: ConsoleCommand(found[1], arguments=(found[2] or "").strip())
            for answer in (first, *more)
            for line in answer
            if (found := HELP_ENTRY.fullmatch(line.strip()))
        }
        return CommandList(list(commands.values()))

    async def _stop(self) -> None:
        await self._server.end("stop")

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        """The servers listen for searches on a port of their own, which does not tell the game
        port but takes players as well. It is reported only for servers on an unusual port."""
        question = necesse.packet(necesse.STATUS_REQUEST, necesse.STATUS_QUESTION)
        replies = await discovery.broadcast(
            networks, [(question, port) for port in (GAME_PORT, *LAN_PORTS)], wait
        )
        found: dict[tuple[str, int], DiscoveredServer] = {}
        for reply in sorted(replies, key=lambda item: item.port != GAME_PORT):
            status = necesse.read_status(reply.data)
            if status is not None:
                found.setdefault(
                    (reply.host, status.world), DiscoveredServer(cls.id, reply.host, reply.port)
                )
        return list(found.values())
