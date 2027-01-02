"""Colony Survival. Facts and how they were measured: docs/games/survival.md. What to know:

* The status comes from what the server announces in the local network twice a second; it cannot be
  asked for it. Elsewhere only the number of players is left, over RCON.
* The list of players has names and, by a mistake of the game, no Steam numbers. So a ban goes by
  name. It counts when the player comes back; there is no command to throw somebody out.
* A command that the server knows turns up in its log, but its answer is not told over RCON.
"""

from __future__ import annotations

import re
from collections import Counter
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
from lanpilot.core.transports import colonysurvival
from lanpilot.core.transports.colonysurvival import ColonyConsole
from lanpilot.games.common import shown
from lanpilot.games.survival.common import WORLD, ConsoleAdapter, WorldConnection
from lanpilot.i18n import M

GAME_PORT = 27005
NOBODY = "No connected players"
HEAD = "Connected players ->"
# "1 | Ben | Players+PlayerID | [58, 199, 61]"; a name may contain " | ".
PLAYER = re.compile(r"\d{1,5} \| (.*) \| [^|]* \| \[-?\d+, -?\d+, -?\d+\]", re.DOTALL)


class ColonySurvivalConnection(WorldConnection):
    port: int = Field(
        default=GAME_PORT,
        title=M("Game port"),
        description=M("The value of ServerGamePort. RCON uses the same port, over TCP."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"),
        description=M("The value of RCONPassword. Without one the server has no RCON."),
    )


def parse_players(lines: Sequence[str]) -> list[Player]:
    """The players in the answer. Whoever shares a name with another one cannot be banned."""
    if not lines or not lines[0].startswith((NOBODY, HEAD)):
        raise ProtocolError(M("The server's list of players could not be read."))
    found = [PLAYER.fullmatch(line) for line in lines[1:]]
    names = [match[1] for match in found if match is not None]
    count = Counter(name.casefold() for name in names)
    return [
        Player(
            id=name if fits(name) else f"?{number}",
            name=shown(name, "?"),
            can_kick=False,
            can_ban=fits(name) and count[name.casefold()] == 1,
        )
        for number, name in enumerate(names)
    ]


def fits(name: str) -> bool:
    """Whether the server finds somebody by this name. It reads a number as a Steam number, and
    LANPilot sends the name between quotes."""
    return (
        0 < len(name) <= 100
        and name.isprintable()
        and name == name.strip()
        and not name.isdecimal()
        and '"' not in name
    )


class ColonySurvivalAdapter(ConsoleAdapter):
    id = "colonysurvival"
    name = "Colony Survival"
    connection_schema = ColonySurvivalConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.PLAYERS,
            Capability.BAN,
            Capability.CHAT,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.RESTART_HARD,
            Capability.DISCOVER,
        }
    )
    stop_command = "/stopserver"
    ends_server = re.compile(r"[\s\"']*/stopserver", re.IGNORECASE)
    chat_max_length = 200

    def __init__(self, connection: ConnectionSettings) -> None:
        assert isinstance(connection, ColonySurvivalConnection)  # noqa: S101 - see base class
        self._settings = connection
        super().__init__(connection)
        assert isinstance(self._console, ColonyConsole)  # noqa: S101 - made by _new_console()
        self._rcon = self._console

    def _new_console(self) -> ColonyConsole:
        return ColonyConsole(
            self._settings.host,
            self._settings.port,
            self._settings.rcon_password.get_secret_value(),
        )

    async def _status_by_query(self) -> ServerStatus:
        heard = await colonysurvival.listen(self._settings.host, self._settings.port)
        return ServerStatus(
            name=shown(heard.name, self.name),
            players=heard.players,
            max_players=heard.max_players,
            map=WORLD,
            password_protected=heard.password,
            details={
                M("Version"): heard.version,
                M("Colonists"): str(heard.colonists),
                **({M("Mods"): M("Yes")} if heard.modded else {}),
            },
        )

    async def _status_by_console(self) -> ServerStatus:
        online = await self.list_players()
        return ServerStatus(name=self.name, players=len(online), max_players=0, map=WORLD)

    async def list_players(self) -> Sequence[Player]:
        return parse_players(await self._rcon.players())

    async def ban(self, player: Player, reason: str = "") -> None:
        # The game takes no reason.
        now = next((item for item in await self.list_players() if item.id == player.id), None)
        if now is None:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))
        if not now.can_ban or not fits(now.id):
            raise CommandRejectedError(M("This player name cannot be sent to the server."))
        await self.console(f'/blacklist add "{now.id}"')

    async def say(self, message: str) -> None:
        text = " ".join(message.split())
        if not text:
            return
        if text.lstrip(" \"'").startswith("/"):
            text = f"LANPilot: {text}"  # it would be a command
        await self._rcon.execute(text)

    async def console(self, command: str) -> str:
        answer = await super().console(command)
        if command.strip().startswith("/") and f": {command.strip()}" not in answer:
            raise CommandRejectedError(M("The server does not know this command."))
        return answer

    async def _stop(self) -> None:
        # A fresh connection is never tried again, so the command is sent exactly once.
        console = self._new_console()
        try:
            await console.quit()
        finally:
            await console.close()
            await self.close()

    async def list_commands(self) -> CommandList:
        return COMMANDS

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        found = await colonysurvival.listen_for_all(networks, wait)
        return [
            DiscoveredServer(cls.id, host, port, name=discovery.clean_text(item.name))
            for (host, port), item in sorted(found.items(), key=lambda entry: entry[0])
        ]


COMMANDS = CommandList(
    (
        ConsoleCommand("/save", description=M("Save the world")),
        ConsoleCommand("/backup", description=M("Save the world and keep a copy of it")),
        ConsoleCommand("/blacklist", M("add, remove <Steam ID> or clear"), M("Banned players")),
        ConsoleCommand(
            "/whitelist",
            M("add, remove <Steam ID> or clear"),
            M("Who may join; with an entry, nobody else"),
        ),
        ConsoleCommand("/time", M("add <hours>, day or night"), M("Skip time, with cheats only")),
        ConsoleCommand(
            "/setgroup", M("<group> <player>"), M("Give a player the rights of a group")
        ),
    ),
    complete=False,
)
