"""SCP: Secret Laboratory over the encrypted query of its dedicated server.

Protocol facts and how they were measured: docs/games/scpsl.md. What to know:

* The game builds its one level anew for every round, so there are no maps to choose.
* Commands that begin with "/" are those of the "remote admin" panel, the others belong to the
  server's console.
* ``/ban`` with a duration of 0 only kicks. It takes a number or a name; LANPilot sends the number.
* The server takes "<" and ">" out of players' names, line breaks and square brackets too, so a
  name cannot forge a line of the player list.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from pydantic import Field, SecretStr

from lanpilot.core.adapters import (
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
    GameAdapter,
    Player,
    ProtocolError,
    RestartMode,
    ServerStatus,
)
from lanpilot.core.adapters.base import answer_lines
from lanpilot.core.transports.scpsl import Reply, ScpslConsole
from lanpilot.games.common import clean_reason, shown
from lanpilot.i18n import M

SETTINGS, PLAYERS, ROUND_TIME = "/srvcfg", "/players", "/roundtime"
SERVER_NAME = re.compile(r"^Server name: (.*?)\nServer IP: ", re.DOTALL | re.MULTILINE)
MAX_PLAYERS = re.compile(r"^Server max players: (\d{1,5})$", re.MULTILINE)
WHITELIST = re.compile(r"^Whitelist: True$", re.MULTILINE)
PLAYER_COUNT = re.compile(r"List of players \(\d+\):")
PLAYER = re.compile(r"- (.*): (\S+|\(no UserID\)) \[(\d{1,9})\]")
PLAYED = re.compile(r"Round time: (\d\d:\d\d:\d\d)")
NOT_STARTED = "The round has not started yet!"
REMOVED = re.compile(r"Done! (?:Kicked|Banned) (\d+) player")
# Names of colours and sizes, as Unity reads them.
MARKUP = re.compile(r"</?[A-Za-z#][^<>\n]{0,100}>")
WIDE = str.maketrans({"<": "\uff1c", ">": "\uff1e"})
COMMAND = re.compile(r"(\S{1,64}) - (.*?)(?: - Aliases: .*)?", re.DOTALL)

BAN_TIME = "50y"  # the longest the game's own panel offers
MESSAGE_SECONDS = 10


class ScpslConnection(ConnectionSettings):
    port: int = Field(
        default=7777,
        title=M("Query port"),
        description=M("TCP. The game port plus query_port_shift, which is 0 by default."),
        ge=1,
        le=65535,
    )
    password: SecretStr = Field(
        title=M("Query password"),
        description=M(
            "The value of query_administrator_password in config_gameplay.txt, at least 8 "
            "characters; enable_query has to be true. The connection is encrypted with it."
        ),
    )


def without_markup(text: str) -> str:
    return MARKUP.sub("", text)


class ScpslAdapter(GameAdapter):
    id = "scpsl"
    name = "SCP: Secret Laboratory"
    family = "scpsl"
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.RESTART_SOFT,
            Capability.RESTART_HARD,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.BAN,
            Capability.CHAT,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
        }
    )
    connection_schema = ScpslConnection

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, ScpslConnection)  # noqa: S101 - see base class
        self._console = ScpslConsole(
            connection.host, connection.port, connection.password.get_secret_value()
        )

    async def close(self) -> None:
        await self._console.close()

    # --- status and players ------------------------------------------------------------------

    async def _answers(self, *commands: str) -> list[Reply]:
        """One answer to each command of the admin panel."""
        replies = await self._console.execute(*commands)
        found = []
        for command in commands:
            # Something the server says meanwhile has no command's name in front.
            head = f"{command[1:].split()[0].upper()}#"
            match = [reply for reply in replies if reply.text.startswith(head)]
            if not match:
                raise ProtocolError(M("The server's status could not be read."))
            found.append(match[0])
        return found

    async def query(self) -> ServerStatus:
        settings, players, played = await self._answers(SETTINGS, PLAYERS, ROUND_TIME)
        name, most = SERVER_NAME.search(settings.plain), MAX_PLAYERS.search(settings.plain)
        if name is None or most is None:
            raise self._denied(settings)
        since = PLAYED.match(played.plain)
        details: dict[str, str] = {}
        if since:
            details[M("Round time")] = since[1]
        elif played.plain == NOT_STARTED:
            details[M("Round")] = M("Not started yet")
        if WHITELIST.search(settings.plain):
            details[M("Whitelist")] = M("on")
        return ServerStatus(
            name=shown(without_markup(name[1]), self.name),
            players=len(self._read_players(players)),
            max_players=int(most[1]),
            details=details,
        )

    @staticmethod
    def _denied(reply: Reply) -> Exception:
        if reply.refused:  # the server's owner has taken permissions from the query
            return CommandRejectedError(shown(reply.plain))
        return ProtocolError(M("The server's status could not be read."))

    def _read_players(self, reply: Reply) -> list[Player]:
        head, *lines = answer_lines(without_markup(reply.plain))
        if not PLAYER_COUNT.fullmatch(head):
            raise self._denied(reply)
        # The number in the first line also counts dummies, which are not listed.
        found = [PLAYER.fullmatch(line) for line in lines]
        return [
            Player(id=line[3], name=shown(line[1]) or line[3], can_ban=not line[2].startswith("("))
            for line in found
            if line
        ]

    async def list_players(self) -> Sequence[Player]:
        return self._read_players((await self._answers(PLAYERS))[0])

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove(player, "0", reason)

    async def ban(self, player: Player, reason: str = "") -> None:
        """For 50 years, by account and by address."""
        await self._remove(player, BAN_TIME, reason)

    async def _remove(self, player: Player, time: str, reason: str) -> None:
        same = [item for item in await self.list_players() if item.id == player.id]
        if len(same) != 1 or same[0].name != player.name:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))
        # Without a reason the server refuses the command. The player gets to read it.
        text = clean_reason(reason, "<>") or "LANPilot"
        (reply,) = await self._answers(f"/ban {int(same[0].id):d} {time} {text}")
        done = REMOVED.match(reply.plain)
        if reply.refused or done is None or int(done[1]) != 1:
            raise CommandRejectedError(shown(reply.plain))

    # --- restart, chat and console -------------------------------------------------------------

    async def restart(self, mode: RestartMode) -> None:
        """``HARD`` starts the server's program anew; the players are told to come back."""
        command = "/softrestart" if mode is RestartMode.HARD else "/roundrestart"
        reply = await self._console.execute_last(command)
        if reply.refused:
            raise CommandRejectedError(shown(reply.plain))

    async def say(self, message: str) -> None:
        # The game replaces these itself in names, so that they are not read as markup.
        text = " ".join(message.translate(WIDE).split())
        if not text:
            return
        # "Normal" has to be there: the server would take such a word at the beginning of the
        # message for its kind.
        await self._answers(f"/broadcast {MESSAGE_SECONDS:d} Normal {text}")

    async def console(self, command: str) -> str:
        replies = await self._console.execute(command.strip())
        return "\n".join(without_markup(reply.plain).strip("\n") for reply in replies)

    async def list_commands(self) -> CommandList:
        """Of the panel, with the slash, and those only the server's console has."""
        panel: dict[str, str] = {}
        console: dict[str, str] = {}
        for reply in await self._console.execute("/help", "help"):
            into = console if reply.plain == reply.text else panel
            for line in answer_lines(reply.plain)[1:]:
                if found := COMMAND.fullmatch(line):
                    into[found[1]] = shown(found[2])
        commands = [ConsoleCommand(f"/{name}", "", text) for name, text in panel.items()]
        commands += [
            ConsoleCommand(name, "", text) for name, text in console.items() if name not in panel
        ]
        return CommandList(sorted(commands, key=lambda item: item.name.lower()))
