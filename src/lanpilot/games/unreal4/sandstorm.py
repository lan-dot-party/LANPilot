"""Insurgency: Sandstorm. Facts and how they were measured: docs/games/unreal4.md. What to know:

* The server plays *scenarios*: a level with a game type and often a side or a part of the level.
  ``scenarios`` lists them all with level and game type. LANPilot shows the level as the map and
  makes the game type from the rest, so that a map list of 20 levels stays readable.
* Levels have other names in the game than in commands ("Hideout" is ``Town``). The scenarios are
  called after the names in the game.
* While a level loads there is no game to ask, and the server says so (``BUSY``).
* The third wrong password bans the address for 30 minutes, also from logging in with the right one.
* The server never ends the thread of a closed RCON connection, so one connection is kept.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import ClassVar

from pydantic import Field, SecretStr

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    Capability,
    CommandList,
    CommandRejectedError,
    ConsoleCommand,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    ServerStatus,
    ServerUnreachableError,
)
from lanpilot.core.adapters.base import answer_lines
from lanpilot.core.transports.a2s import ServerInfo
from lanpilot.games.common import clean_reason, shown
from lanpilot.games.unreal4.common import UnrealAdapter, UnrealConnection
from lanpilot.i18n import M

QUERY_PORT = 27131
RCON_PORT = 27015
SCENARIO = re.compile(
    r"([A-Za-z0-9_-]{1,100}) \(level: ([A-Za-z0-9_-]{1,64}), "
    r"gamemode: \w{0,40}Class'[^']{0,200}\.([A-Za-z0-9_-]{1,100})'\)"
)
RUNNING = re.compile(r'MultiplayerScenario = ".*?\.([A-Za-z0-9_-]{1,100})\'?"')
LEVEL = re.compile(r"[A-Za-z0-9_-]{1,64}")
BUSY = ("Invalid gamestate", "No active gamemode", "No available world")
COLUMNS = 5  # of "listplayers": number, name, id, address, score
TABS = re.compile(r"\t+")
NUMBER = re.compile(r"\d{1,6}")
SCORE = re.compile(r"-?\d{1,9}")
NET_ID = re.compile(r"(?:[A-Za-z]{1,20}:)?[A-Za-z0-9_-]{4,80}")
NO_PERSON = "None:INVALID"
VERSION = re.compile(r"(?:^|,)V:(\d{1,12})")
HELP = re.compile(r"\t(\w{1,60})(?: (.*))?")
WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")

GAME_TYPES: Mapping[str, str] = {
    "INSAmbushGameMode": "Ambush",
    "INSCheckpointGameMode": "Checkpoint",
    "INSDefuseGameMode": "Defusal",
    "DominationGameMode": "Domination",
    "INSFirefightGameMode": "Firefight",
    "INSFreeForAllMode": "Free for All",
    "INSFrontlineGameMode": "Frontline",
    "INSOutpostGameMode": "Outpost",
    "INSPushGameMode": "Push",
    "BP_SkirmishGameMode_C": "Skirmish",
    "INSSurvivalGameMode": "Survival",
    "BP_SurvivalGameMode_Hold_C": "Survival",
    "INSTeamDeathmatchGameMode": "Team Deathmatch",
}
# What the names of scenarios say behind level and game type: the side of the players or a part of
# the level.
VARIANTS = frozenset(
    ("Security", "Insurgents", "North", "South", "East", "West", "Small", "Large", "A", "B", "C")
)
# The shooting range, the tutorial and a leftover of the makers.
NOT_FOR_SERVERS = re.compile(r"INSRangeMode|BP_CheckpointTutorial_C")
TEST = re.compile(r"_Test$", re.IGNORECASE)
# Misspelled by the makers; the server crashes when it loads it (2 of 2).
CRASHES = frozenset({"Scneario_Citadel_TDM_Small"})


@dataclass(frozen=True)
class Scenario:
    key: str
    map: MapRef


def _spaced(name: str) -> str:
    return " ".join(WORDS.findall(name)) or name


def parse_scenarios(answer: str) -> list[Scenario]:
    """The scenarios people play on servers, each with its level and a game type of its own."""
    found: list[Scenario] = []
    taken: set[tuple[str, str]] = set()
    for line in answer_lines(answer):
        parts = SCENARIO.fullmatch(line.strip())
        if parts is None or parts[1] in CRASHES:
            continue
        if NOT_FOR_SERVERS.fullmatch(parts[3]) or TEST.search(parts[1]):
            continue
        key, level, mode = parts[1], parts[2], parts[3]
        # "Scenario_Hideout_Push_Security": the name in the game, the game type and the side
        _, _, rest = key.partition("_")
        place, _, kind = rest.partition("_")
        variant = kind.rpartition("_")[2]
        name = GAME_TYPES.get(mode) or _spaced(kind) or key
        if mode in GAME_TYPES and variant in VARIANTS:
            name = f"{name} ({variant})"
        if (level, name) in taken:
            name = key
        taken.add((level, name))
        found.append(Scenario(key, MapRef(level, name=_spaced(place or level), game_type=name)))
    return found


def parse_players(answer: str) -> list[Player]:
    """The people in an answer to ``listplayers``; the computer's soldiers are left out.

    Every column ends with tabs and a bar, and the rows stand behind each other on one line."""
    head, line, rows = answer.partition("====")
    unreadable = ProtocolError(M("The server's list of players could not be read."))
    if not line or "NetID" not in head:
        raise unreadable
    cells = [cell.strip().removeprefix("|").strip() for cell in TABS.split(rows.lstrip("="))]
    if any(cells[len(cells) // COLUMNS * COLUMNS :]):
        raise unreadable  # a tab in a name moves the ids
    players = []
    for start in range(0, len(cells) - COLUMNS + 1, COLUMNS):
        number, name, net_id, _address, score = cells[start : start + COLUMNS]
        if not NUMBER.fullmatch(number) or not SCORE.fullmatch(score):
            raise unreadable
        if net_id == NO_PERSON:
            continue
        safe = NET_ID.fullmatch(net_id) is not None
        players.append(
            Player(
                id=net_id if safe else number,
                name=discovery.clean_text(name) or number,
                score=int(score),
                can_kick=safe,
                can_ban=safe,
            )
        )
    return players


class SandstormConnection(UnrealConnection):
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
        description=M("The value of -RconListenPort on the server's command line."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"),
        description=M(
            "The value of -RconPassword on the server's command line. After three wrong passwords "
            "the server refuses LANPilot for 30 minutes."
        ),
    )


class SandstormAdapter(UnrealAdapter):
    id = "sandstorm"
    name = "Insurgency: Sandstorm"
    connection_schema = SandstormConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_SOFT,
            Capability.RESTART_HARD,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.BAN,
            Capability.CHAT,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.DISCOVER,
        }
    )
    marker_command = "gamemodeproperty NumPlayers"
    folder = "sandstorm"
    query_port = QUERY_PORT
    chat_max_length: ClassVar[int] = 200

    _scenarios: Sequence[Scenario] = ()

    async def _ask(self, command: str) -> str:
        answer = (await self._console.execute(command)).strip()
        if answer.startswith(BUSY):
            raise self._loading()
        return answer

    @staticmethod
    def _loading() -> CommandRejectedError:
        return CommandRejectedError(M("The server is loading a map. Try again in a few seconds."))

    async def _known(self) -> Sequence[Scenario]:
        if not self._scenarios:
            self._scenarios = parse_scenarios(await self._ask("scenarios"))
        return self._scenarios

    async def _running(self) -> str:
        """The scenario that is played."""
        answer = await self._ask("gamemodeproperty MultiplayerScenario")
        if answer == 'MultiplayerScenario = "None"':  # the level is there, its game is not yet
            raise self._loading()
        found = RUNNING.match(answer)
        if found is None:
            raise ProtocolError(M("The server did not report which map is running."))
        return found[1]

    def _status_of(self, info: ServerInfo) -> ServerStatus:
        version = VERSION.search(info.keywords)
        return ServerStatus(
            name=shown(info.name, self.name),
            players=info.players,
            max_players=info.max_players,
            map=MapRef(info.map) if LEVEL.fullmatch(info.map) else None,
            password_protected=info.password,
            details={M("Version"): version[1]} if version else {},
        )

    async def _full_status(self, info: ServerInfo | None) -> ServerStatus:
        if info is None:  # the console knows neither the name nor how many may play
            raise ServerUnreachableError(M("The server did not answer the status query."))
        status = self._status_of(info)
        running = await self._running()
        now = next((item.map for item in await self._known() if item.key == running), None)
        # During a map change one side may already tell the new map.
        if now is None or status.map is None or now.key != status.map.key:
            return status
        return replace(status, map=MapRef(now.key, name=now.name), game_type=now.game_type)

    async def list_maps(self) -> Sequence[MapRef]:
        self._scenarios = ()
        found = [item.map for item in await self._known()]
        if not found:
            raise ProtocolError(M("The server's map list could not be read."))
        return found

    async def change_map(self, target: MapRef) -> None:
        fitting = [item for item in await self._known() if item.map.key == target.key]
        chosen = next(
            (item for item in fitting if target.game_type in (None, item.map.game_type)), None
        )
        if chosen is None:
            raise CommandRejectedError(M("The server does not have this map with this game type."))
        await self._travel(chosen.key)

    async def _travel(self, scenario: str) -> None:
        answer = await self._ask(f"travelscenario {scenario}")
        if not answer.startswith("Travelling to"):
            raise CommandRejectedError(M("The server does not have this map."))

    async def restart(self, mode: RestartMode) -> None:
        if mode is RestartMode.HARD:
            await self._travel(await self._running())
            return
        await self._running()  # raises while a level loads, when the command does nothing
        await self._ask("restartround 0")

    async def list_players(self) -> Sequence[Player]:
        return parse_players(await self._ask("listplayers"))

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("kick", player, reason)

    async def ban(self, player: Player, reason: str = "") -> None:
        await self._remove("permban", player, reason)

    async def _remove(self, command: str, player: Player, reason: str) -> None:
        if not NET_ID.fullmatch(player.id) or player.id == NO_PERSON:
            raise CommandRejectedError(M("This player cannot be removed over RCON."))
        why = clean_reason(reason, '"')
        answer = await self._ask(f"{command} {player.id} {why}".rstrip())
        if answer.startswith("Could not find player"):
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))

    async def say(self, message: str) -> None:
        await self._ask(f"say {message}")

    async def list_commands(self) -> CommandList:
        commands: list[ConsoleCommand] = []
        for line in answer_lines(await self._ask("help")):
            if found := HELP.fullmatch(line):
                commands.append(ConsoleCommand(found[1], (found[2] or "").strip()))
            elif commands and line.startswith("\t\t"):
                commands[-1] = replace(commands[-1], description=line.strip())
        if not commands:
            raise ProtocolError(M("The server's list of commands could not be read."))
        return CommandList(commands, complete=False)
