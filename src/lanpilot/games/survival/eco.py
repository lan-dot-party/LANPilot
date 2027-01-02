"""Eco, over RCON and the page of its web server. Facts and how they were measured:
docs/games/survival.md.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pydantic import Field, SecretStr

from lanpilot.core.adapters import (
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
    Player,
    ProtocolError,
    ServerStatus,
    ServerUnreachableError,
    answer_lines,
)
from lanpilot.core.transports.eco import read_info
from lanpilot.core.transports.source_rcon import SourceRcon
from lanpilot.games.common import clean_reason, in_ascii, shown
from lanpilot.games.survival.common import WORLD, WorldAdapter, WorldConnection, number
from lanpilot.i18n import M

WEB_PORT = 3001
RCON_PORT = 3002
MAX_PLAYERS = 1000
# A name the server can only take for this player: "," begins the next argument, "?" asks for help,
# a number is looked up as the number of anything in the world, and RCON carries only ASCII.
PLAYER_NAME = re.compile(r"(?!\d+\Z)[A-Za-z0-9_.-][A-Za-z0-9_. -]{0,62}[A-Za-z0-9_.-]|[A-Za-z_.-]")
# The server shuts down at a time of day. It counts down the last seconds for the players.
SHUTDOWN_SECONDS = 10
SHUTDOWN_MESSAGE = "The server restarts"
ENDS_SERVER = re.compile(r"/?\s*(?:manage\s+)?maintenance\b", re.IGNORECASE)

# "/manage -- Shows …", "/help (/?) text text(optional) -- Displays …" in the answer to "help", and
# "ban (/ban) text nameOrID(optional), … -- Shows …" in the answer to "manage".
COMMAND_LINE = re.compile(
    r"/?(?P<name>[a-z]{1,40})(?: \(/(?P<short>[^)]{1,40})\))? "
    r"(?P<arguments>.{0,400}?)-- (?P<text>.*)"
)
MAX_GROUPS = 60


class EcoConnection(WorldConnection):
    port: int = Field(
        default=WEB_PORT,
        title=M("Web port"),
        description=M("The value of WebServerPort in Network.eco. The status comes from there."),
        ge=1,
        le=65535,
    )
    rcon_port: int = Field(
        default=RCON_PORT,
        title=M("RCON port"),
        description=M("The value of RconServerPort in Network.eco."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"),
        description=M(
            "The value of RconPassword in Network.eco. Without one the server refuses RCON."
        ),
        min_length=1,
    )


@dataclass(frozen=True)
class Command:
    name: str
    short: str  # "ban" for "manage ban"; "" if it has none
    arguments: str
    text: str


def parse_commands(answer: str) -> list[Command]:
    """The commands in an answer to ``help`` or to the name of a group."""
    found = (COMMAND_LINE.fullmatch(line.rstrip()) for line in answer_lines(answer))
    return [
        Command(item["name"], item["short"] or "", item["arguments"].strip(), item["text"])
        for item in found
        if item is not None
    ]


class EcoAdapter(WorldAdapter):
    id = "eco"
    name = "Eco"
    connection_schema = EcoConnection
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
        assert isinstance(connection, EcoConnection)  # noqa: S101 - see base class
        self._web = (connection.host, connection.port)
        self._rcon = self._new_rcon()

    def _new_rcon(self) -> SourceRcon:
        assert isinstance(self.connection, EcoConnection)  # noqa: S101 - see base class
        return SourceRcon(
            self.connection.host,
            self.connection.rcon_port,
            self.connection.rcon_password.get_secret_value(),
            single_packet_answers=True,
        )

    async def close(self) -> None:
        await self._rcon.close()

    async def query(self) -> ServerStatus:
        info, _ = await read_info(*self._web)
        details = {
            M("Version"): shown(info.get("Version") or ""),
            M("Day in the game"): str(int(number(info.get("DaysRunning"))) + 1),
        }
        if info.get("HasMeteor") is True:
            details[M("Days until the meteor")] = str(int(number(info.get("DaysUntilMeteor"))))
        locked = info.get("HasPassword")
        return ServerStatus(
            name=shown(info.get("Description") or "", self.name),
            players=int(number(info.get("OnlinePlayers"))),
            max_players=0,
            map=WORLD,
            password_protected=locked if isinstance(locked, bool) else None,
            details={label: value for label, value in details.items() if value},
        )

    async def _check_console(self) -> None:
        if not (await self._rcon.execute("manage players")).startswith("Online:"):
            raise ProtocolError(M("The server's list of players could not be read."))

    async def list_players(self) -> Sequence[Player]:
        info, _ = await read_info(*self._web)
        names = info.get("OnlinePlayersNames")
        if not isinstance(names, list) or len(names) > MAX_PLAYERS:
            raise ProtocolError(M("The server's list of players could not be read."))
        players = []
        for index, name in enumerate(names):
            if not isinstance(name, str):
                continue
            # The server compares names without their case.
            known = bool(PLAYER_NAME.fullmatch(name)) and (
                [str(other).casefold() for other in names].count(name.casefold()) == 1
            )
            players.append(
                Player(
                    id=name if known else f"?{index}",
                    name=shown(name, "?"),
                    can_kick=known,
                    can_ban=known,
                )
            )
        return players

    async def kick(self, player: Player, reason: str = "") -> None:
        answer = await self._order("manage kick", player, reason)
        if not answer.startswith("You have kicked ") or " is not online." in answer:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))

    async def ban(self, player: Player, reason: str = "") -> None:
        answer = await self._order("manage ban", player, reason)
        if not answer.startswith("You have added ") or " is already in " in answer:
            raise CommandRejectedError(M("The server did not ban {name}.", name=player.name))

    async def _order(self, command: str, player: Player, reason: str) -> str:
        if not PLAYER_NAME.fullmatch(player.id):
            raise CommandRejectedError(M("This player name cannot be sent to the server."))
        text = clean_reason(in_ascii(reason), ",<>").strip("? ")
        return await self._rcon.execute(f"{command} {player.id}" + (f",{text}" if text else ""))

    async def say(self, message: str) -> None:
        # "<" begins a tag, a "," in front an empty argument, and "?" alone asks for help.
        text = " ".join(in_ascii(message).translate({60: "(", 62: ")"}).split()).lstrip(", ")
        if not text.strip("?"):
            raise CommandRejectedError(M("The game cannot show any character of this message."))
        answer = await self._rcon.execute(f"manage announce {text}")
        if answer.strip():
            raise CommandRejectedError(M("The server did not take the message."))

    async def console(self, command: str) -> str:
        command = command.strip()
        if ENDS_SERVER.match(command):
            raise CommandRejectedError(
                M(
                    "LANPilot does not end this server from the console. Use Restart, "
                    "which is offered only for servers that are started again automatically."
                )
            )
        await self._check_console()
        # A new connection, on which nothing is ever sent twice: the server also closes it when
        # it has carried out the command but cannot send the answer.
        rcon = self._new_rcon()
        try:
            try:
                return await rcon.execute(command)
            except ServerUnreachableError as exc:
                await self._check_console()
                raise CommandRejectedError(
                    M(
                        "The server closed the connection. It does that when its answer is "
                        "longer than 4096 characters; the command may have been carried out."
                    )
                ) from exc
        finally:
            await rcon.close()

    async def list_commands(self) -> CommandList:
        commands: dict[str, ConsoleCommand] = {}
        for group in parse_commands(await self._rcon.execute("help"))[:MAX_GROUPS]:
            members: list[Command] = []
            if group.name not in ("help", "helpful"):  # "helpful" has too long an answer
                members = [
                    item
                    for item in parse_commands(await self._rcon.execute(group.name))
                    if item.name != group.name  # the first line is about the group itself
                    and not ENDS_SERVER.match(item.name)
                ]
            # A command is one word here, so those of a group are what may follow its name. Many
            # have a short name that works alone.
            arguments = " | ".join(item.name for item in members) or group.arguments
            commands[group.name] = ConsoleCommand(group.name, arguments, group.text)
            for item in members:
                if item.short:
                    commands.setdefault(
                        item.short, ConsoleCommand(item.short, item.arguments, item.text)
                    )
        return CommandList(list(commands.values()))

    async def _stop(self) -> None:
        _, clock = await read_info(*self._web)
        at = (clock or datetime.now(UTC)) + timedelta(seconds=SHUTDOWN_SECONDS)
        # The server saves the world while it shuts down. "Restart" is its exit code 3.
        answer = await self._rcon.execute(
            f"manage maintenance {at.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ},{SHUTDOWN_MESSAGE},Restart"
        )
        if "Maintenance scheduled" not in answer:
            raise CommandRejectedError(
                M("The server refused the request: {reason}", reason=shown(answer))
            )
