"""HumanitZ. Facts and how they were measured: docs/games/survival.md. What to know:

* The server registers with Epic's service and has no status query. ``info`` over RCON tells
  everything there is: name, players, season, weather, time.
* RCON reads one packet at a time, answers with ids of its own and **does not answer a command it
  does not know**.
* An empty server stands still, and then ``RestartNow`` does nothing although it is answered.
  ``shutdown`` works always.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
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
    ServerUnreachableError,
)
from lanpilot.core.adapters.base import answer_lines
from lanpilot.core.transports.source_rcon import SourceRcon
from lanpilot.games.common import shown
from lanpilot.games.survival.common import WORLD, ConsoleAdapter, WorldConnection, number
from lanpilot.i18n import M

RCON_PORT = 8888
SAVE_TIMEOUT_SECONDS = 30.0
NAME_LINE = re.compile(r"Name: (.*) \(Uptime: -?\d+ minutes\)")
COUNT_LINE = re.compile(r"(\d{1,4}) connected\.")
TIME = re.compile(r"(\d{1,2}):(\d{1,2})")
FPS = re.compile(r"\d{1,9}")
NOBODY = "No players connected"
NO_WEATHER = "Select Preset"  # until somebody sets one
# "Anna (76561197960265729) Lv:3 Clan:Foxes DPassed:12"; read from the server's own program.
PLAYER_LINE = re.compile(r"(.*) \(([A-Za-z0-9_-]{1,80})\) Lv:[^ ]{0,12} Clan:.* DPassed:[^ ]{0,12}")
ID_IN_LINE = re.compile(r" \([A-Za-z0-9_-]{1,80}\) Lv:")
NET_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")


class HumanitzConnection(WorldConnection):
    port: int = Field(
        default=RCON_PORT,
        title=M("RCON port"),
        description=M("The value of RConPort in GameServerSettings.ini."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"),
        description=M(
            "The value of RCONPass in GameServerSettings.ini, which also needs RCONEnabled=true."
        ),
    )


@dataclass(frozen=True)
class Report:
    """An answer to ``info``."""

    name: str
    count: int
    facts: dict[str, str]
    players: tuple[Player, ...]


def parse_info(answer: str) -> Report:
    first, *lines = answer_lines(answer)
    named = NAME_LINE.fullmatch(first.rstrip())
    counted = COUNT_LINE.fullmatch(lines[0].rstrip()) if lines else None
    if named is None or counted is None:
        raise ProtocolError(M("The server's status answer could not be read."))
    facts: dict[str, str] = {}
    players: list[Player] | None = None
    for line in lines[1:]:
        text = line.strip()
        if players is None:
            key, _, value = text.partition(":")
            if key == "Players":
                players = []
            else:
                facts[key] = value.strip()
        elif text and text != NOBODY:
            found = PLAYER_LINE.fullmatch(text)
            if found is None:
                raise ProtocolError(M("The server's list of players could not be read."))
            name = discovery.clean_text(found[1].strip()) or found[2]
            # Names and clans are free texts: with two ids in a line, one of them is made up.
            safe = len(ID_IN_LINE.findall(text)) == 1
            players.append(Player(id=found[2], name=name, can_kick=safe, can_ban=safe))
    return Report(named[1], int(counted[1]), facts, tuple(players or ()))


class HumanitzAdapter(ConsoleAdapter):
    id = "humanitz"
    name = "HumanitZ"
    connection_schema = HumanitzConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.LOAD_STATS,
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
    stop_command = "shutdown"
    ends_server = re.compile(r"(?:shutdown|restart|restartnow|quickrestart)(?![a-z])", re.I)
    chat_max_length = 200

    def __init__(self, connection: ConnectionSettings) -> None:
        assert isinstance(connection, HumanitzConnection)  # noqa: S101 - see base class
        self._settings = connection
        super().__init__(connection)

    def _new_console(self, timeout: float = 5.0) -> SourceRcon:
        return SourceRcon(
            self._settings.host,
            self._settings.port,
            self._settings.rcon_password.get_secret_value(),
            timeout_seconds=timeout,
            ignores_ids=True,
        )

    async def _report(self) -> Report:
        return parse_info(await self._console.execute("info"))

    async def query(self) -> ServerStatus:
        return await self._status_by_console()

    async def _status_by_query(self) -> ServerStatus:  # there is none
        return await self._status_by_console()

    async def _status_by_console(self) -> ServerStatus:
        report = await self._report()
        facts = report.facts
        weather = facts.get("Weather", "")
        details = {
            M("Season"): shown(facts.get("Season", "")),
            M("Weather"): "" if weather == NO_WEATHER else shown(weather),
        }
        if found := TIME.fullmatch(facts.get("Time", "")):
            details[M("Time in the game")] = f"{found[1]}:{found[2]:0>2}"
        fps = facts.get("FPS", "")
        return ServerStatus(
            name=shown(report.name, self.name),
            players=report.count,
            max_players=0,  # the server does not tell
            map=WORLD,
            load={"FPS": number(int(fps)) if FPS.fullmatch(fps) else 0.0},
            details={key: value for key, value in details.items() if value},
        )

    async def list_players(self) -> Sequence[Player]:
        return (await self._report()).players

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("kick", player)

    async def ban(self, player: Player, reason: str = "") -> None:
        await self._remove("ban", player)

    async def _remove(self, command: str, player: Player) -> None:
        """Neither command takes a reason."""
        if not NET_ID.fullmatch(player.id):
            raise CommandRejectedError(M("This player cannot be removed over RCON."))
        answer = await self._console.execute(f"{command} {player.id}")
        if answer.startswith(("Player not found", "Invalid NetID")):
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))

    async def say(self, message: str) -> None:
        # The chat reads <SP>…</> as formatting.
        text = message.replace("<", "(").replace(">", ")")
        await self._console.execute(f"admin {text}")

    async def _stop(self) -> None:
        # More patience than for a command that may be unknown: "save" took over five seconds.
        console = self._new_console(SAVE_TIMEOUT_SECONDS)
        try:
            await console.execute("save")
        finally:
            await console.close()
        await super()._stop()

    async def console(self, command: str) -> str:
        try:
            return await super().console(command)
        except ServerUnreachableError:
            await self._report()  # raises if the server is really gone
            raise CommandRejectedError(
                M("The server did not answer. It ignores commands it does not know.")
            ) from None

    async def list_commands(self) -> CommandList:
        return COMMANDS


COMMANDS = CommandList(
    (
        ConsoleCommand("info", description=M("Server, season, weather and players")),
        ConsoleCommand("Players", description=M("Who is online")),
        ConsoleCommand("save", description=M("Save the world")),
        ConsoleCommand("admin", M("<text>"), M("Message to everyone")),
        ConsoleCommand("sendadminmsgto", M("<player id> <text>"), M("Message to one player")),
        ConsoleCommand("fetchchat", description=M("The latest messages of the chat")),
        ConsoleCommand("kick", M("<player id>"), M("Remove a player from the server")),
        ConsoleCommand("ban", M("<player id>"), M("Ban a player")),
        ConsoleCommand("unban", M("<player id>"), M("Lift a ban")),
        ConsoleCommand("fetchbanned", description=M("Who is banned")),
        ConsoleCommand("teleport", M("<player id>"), M("Move a player to the nearest start")),
        ConsoleCommand("unstuck", M("<player id>"), M("Free a player who is stuck")),
        ConsoleCommand("fullhealth", M("<player id>"), M("Heal a player")),
        ConsoleCommand("givexp", M("<player id> <number>"), M("Give a player experience")),
        ConsoleCommand("fetchplayerdata", M("<player id>"), M("What a player has with them")),
        ConsoleCommand(
            "season", M("spring, summer, autumn or winter"), M("Change the time of the year")
        ),
        ConsoleCommand(
            "weather",
            M(
                "clear, partly_cloudy, overcast, foggy, light_rain, rain, thunder, light_snow, "
                "snow or blizzard"
            ),
            M("Change the weather"),
        ),
        ConsoleCommand("settime", M("<time, 2300 is 11 pm>"), M("Change the time of the day")),
        ConsoleCommand("suspendspawners", M("true or false"), M("Stop zombies and animals")),
    ),
    complete=False,
)
