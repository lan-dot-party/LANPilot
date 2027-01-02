"""The Isle: Evrima. Facts and how they were measured: docs/games/survival.md. What to know:

* The commands are numbers. LANPilot's console takes the names the server's log gives them.
* **The server ignores a kick without a reason** and answers neither that nor a kick that worked.
* ``serverdetails`` contains the join password: LANPilot does not show it.
* ``command exit`` ends the server, and there is no other way to do that from outside.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pydantic import Field, SecretStr

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
    Player,
    ProtocolError,
    ServerStatus,
)
from lanpilot.core.transports.theisle import IsleRcon
from lanpilot.games.common import clean_reason, shown
from lanpilot.games.survival.common import WORLD, WorldAdapter, WorldConnection
from lanpilot.i18n import M

RCON_PORT = 8888
DETAILS = re.compile(
    r"ServerName: (?P<name>.*), ServerPassword: (?P<password>.*), ServerMap: (?P<map>.*), "
    r"ServerMaxPlayers: (?P<most>\d{1,6}), ServerCurrentPlayers: (?P<players>\d{1,6})(?P<more>.*)",
    re.DOTALL,
)
SWITCH = re.compile(r", (b[A-Za-z]{2,40}): (true|false)")
PLAYER_LIST = "PlayerList"
PLAYER_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
NO_REASON = "Removed by an administrator"


@dataclass(frozen=True)
class IsleCommand:
    number: int
    arguments: str
    description: str
    answers: bool = True


COMMANDS: Mapping[str, IsleCommand] = {
    "announce": IsleCommand(0x10, M("<text>"), M("Message to everyone")),
    "directmessage": IsleCommand(0x11, M("<player id>,<text>"), M("Message to one player")),
    "serverdetails": IsleCommand(0x12, "", M("Settings and number of players")),
    "playerlist": IsleCommand(0x40, "", M("Who is online")),
    "playerdata": IsleCommand(0x77, "", M("Dinosaur, place and health of every player")),
    "queuestatus": IsleCommand(0x93, "", M("How many wait for a place")),
    "save": IsleCommand(0x50, "", M("Save the world")),
    "kick": IsleCommand(
        0x30, M("<player id>,<reason>"), M("Remove a player from the server"), answers=False
    ),
    "ban": IsleCommand(
        0x20, M("<name>,<player id>,<reason>,<hours, 0 for ever>"), M("Ban a player")
    ),
    "unban": IsleCommand(0x24, M("<player id>"), M("Lift a ban")),
    "togglewhitelist": IsleCommand(0x81, "", M("Switch the whitelist on or off")),
    "addwhitelist": IsleCommand(0x82, M("<player id>"), M("Let a player in")),
    "removewhitelist": IsleCommand(0x83, M("<player id>"), M("Take a player off the whitelist")),
    "toggleglobalchat": IsleCommand(0x84, "", M("Switch the chat for everyone on or off")),
    "togglehumans": IsleCommand(0x86, "", M("Switch playing as a human on or off")),
    "toggleai": IsleCommand(0x90, "", M("Switch animals of the server on or off")),
    "aidensity": IsleCommand(0x92, M("<factor>"), M("How many animals there are")),
    "ailimit": IsleCommand(0x95, M("<number, 0 for none>"), M("The most animals at a time")),
    "disableaiclasses": IsleCommand(0x91, M("<class>,<class>"), M("Animals that do not appear")),
    "setgrowthmultiplier": IsleCommand(0x22, M("<factor>"), M("How fast dinosaurs grow")),
    "togglemigrations": IsleCommand(0x19, "", M("Switch the migration of species on or off")),
    "wipecorpses": IsleCommand(0x13, "", M("Remove all corpses")),
    "getplayables": IsleCommand(0x14, "", M("The dinosaurs that can be played")),
    "setplayables": IsleCommand(0x15, M("<class>,<class>"), M("Choose the playable dinosaurs")),
    "addplayable": IsleCommand(0x1A, M("<class>"), M("Allow a dinosaur")),
    "removeplayable": IsleCommand(0x1B, M("<class>"), M("Forbid a dinosaur")),
    "pause": IsleCommand(0x60, "", M("Pause the game"), answers=False),
    "command": IsleCommand(0x70, M("<command>"), M("Run a command of the engine")),
}
ENDS_SERVER = re.compile(r"\s*(?:quit|exit)(?![A-Za-z0-9])", re.IGNORECASE)


class IsleConnection(WorldConnection):
    port: int = Field(
        default=RCON_PORT,
        title=M("RCON port"),
        description=M("The value of RconPort in Game.ini, which also needs bRconEnabled=true."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"),
        description=M("The value of RconPassword in Game.ini."),
        min_length=1,
    )


def parse_details(answer: str) -> ServerStatus:
    found = DETAILS.search(answer)
    if found is None:
        raise ProtocolError(M("The server's status answer could not be read."))
    switches = dict(SWITCH.findall(found["more"]))
    details = {M("Map"): shown(found["map"])}
    return ServerStatus(
        name=shown(found["name"], "The Isle"),
        players=int(found["players"]),
        max_players=int(found["most"]),
        map=WORLD,
        # Settings missing in Game.ini come with random values: the switch alone says little.
        password_protected=switches.get("bServerPassword") == "true" and bool(found["password"]),
        details={label: value for label, value in details.items() if value},
    )


def parse_players(answer: str) -> list[Player]:
    """``PlayerList``, a line of ids and one of names, every entry with a comma behind it.

    The server takes commas out of the names, so the two lines have the same length. If they have
    not, LANPilot shows the ids instead of giving somebody the name of somebody else.
    """
    head, *lines = answer.split("\n")
    if head.strip() != PLAYER_LIST:
        raise ProtocolError(M("The server's list of players could not be read."))
    ids = lines[0].split(",")[:-1] if lines else []
    names = lines[1].split(",")[:-1] if len(lines) > 1 else []
    if len(names) != len(ids):
        names = [""] * len(ids)
    players: dict[str, Player] = {}
    for place, (number, name) in enumerate(zip(ids, names, strict=True)):
        known = PLAYER_ID.fullmatch(number) is not None
        key = number if known and number not in players else f"?{place}"
        players[key] = Player(
            id=key,
            name=discovery.clean_text(name.strip()) or shown(number, "?"),
            can_kick=key == number,
            can_ban=key == number,
        )
    return list(players.values())


class IsleAdapter(WorldAdapter):
    id = "theisle"
    name = "The Isle"
    connection_schema = IsleConnection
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
        assert isinstance(connection, IsleConnection)  # noqa: S101 - see base class
        super().__init__(connection)
        self._settings = connection
        self._rcon = self._new_console()

    def _new_console(self) -> IsleRcon:
        return IsleRcon(
            self._settings.host,
            self._settings.port,
            self._settings.rcon_password.get_secret_value(),
        )

    async def close(self) -> None:
        await self._rcon.close()

    async def _run(self, name: str, data: str = "") -> str:
        return await self._rcon.execute(COMMANDS[name].number, data)

    async def query(self) -> ServerStatus:
        return parse_details(await self._run("serverdetails"))

    async def list_players(self) -> Sequence[Player]:
        return parse_players(await self._run("playerlist"))

    async def kick(self, player: Player, reason: str = "") -> None:
        self._check(player)
        await self._run("kick", f"{player.id},{clean_reason(reason, ',') or NO_REASON}")

    async def ban(self, player: Player, reason: str = "") -> None:
        self._check(player)
        name = clean_reason(player.name, ",") or "?"
        why = clean_reason(reason, ",") or NO_REASON
        answer = await self._run("ban", f"{name},{player.id},{why},0")
        if "banned" not in answer:
            raise CommandRejectedError(M("The server did not accept the ban."))

    @staticmethod
    def _check(player: Player) -> None:
        if not PLAYER_ID.fullmatch(player.id):
            raise CommandRejectedError(M("This player cannot be removed over RCON."))

    async def say(self, message: str) -> None:
        await self._run("announce", message)

    async def _stop(self) -> None:
        await self._run("save")
        # A fresh connection is never tried again, so the command is sent exactly once.
        console = self._new_console()
        try:
            await console.execute(COMMANDS["command"].number, "exit", last=True)
        finally:
            await console.close()
            await self.close()

    async def console(self, command: str) -> str:
        name, _, data = command.strip().partition(" ")
        known = COMMANDS.get(name.lower())
        if known is None:
            raise CommandRejectedError(
                M(
                    "The Isle has no command of this name. The names are LANPilot's, "
                    "because the server itself has only numbers."
                )
            )
        if known is COMMANDS["command"] and ENDS_SERVER.match(data):
            raise CommandRejectedError(
                M(
                    "LANPilot does not end this server from the console. Use Restart, "
                    "which is offered only for servers that are started again automatically."
                )
            )
        answer = await self._rcon.execute(known.number, data.strip())
        if found := DETAILS.search(answer):
            answer = answer[: found.start("password")] + "…" + answer[found.end("password") :]
        if not answer and known.answers:
            raise CommandRejectedError(M("The server did not answer this command."))
        return answer.strip()

    async def list_commands(self) -> CommandList:
        return CommandList(
            tuple(
                ConsoleCommand(name, item.arguments, item.description)
                for name, item in COMMANDS.items()
            )
        )
