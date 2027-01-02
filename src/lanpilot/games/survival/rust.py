"""Rust. Facts and how they were measured: docs/games/survival.md. What to know:

* The status comes from the Steam query, which has a port of its own; ``serverinfo`` over WebRcon
  adds the frame rate and replaces the query where it does not answer.
* ``find .`` lists every variable **with its value**, keys for other services included. LANPilot
  keeps the text up to the first parenthesis, never what is behind it.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Sequence
from dataclasses import replace
from ipaddress import IPv4Network
from typing import Any

from pydantic import Field, SecretStr

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    AdapterError,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
    DiscoveredServer,
    MapRef,
    Player,
    ProtocolError,
    ServerStatus,
)
from lanpilot.core.adapters.base import answer_lines
from lanpilot.core.transports import a2s
from lanpilot.core.transports.webrcon import WebRcon
from lanpilot.games.common import QUERY_TIMEOUT_SECONDS, clean_reason, find_by_a2s, shown
from lanpilot.games.survival.common import ConsoleAdapter, WorldConnection, number
from lanpilot.i18n import M

QUERY_PORT = 28017
RCON_PORT = 28016
# The game port and the two behind it: the query port is 28017 unless it is set, and the game port
# if it is set to 0.
SCAN_PORTS = (28015, 28016, QUERY_PORT)
FOLDER = "rust"
STEAM_ID = re.compile(r"\d{1,20}")
VARIABLE = re.compile(r" ([a-z0-9_]{1,60}\.[a-z0-9_]{1,80}) +(.*)", re.IGNORECASE)
COMMAND = re.compile(r" ([a-z0-9_]{1,60}\.[a-z0-9_]{1,80})\([^)]*\) ?(.*)", re.IGNORECASE)
GENERATED = "(Generated) "
MAX_PLAYERS = 1000
# The status goes on without WebRcon: a short wait, and a pause after it did not work.
EXTRAS_TIMEOUT_SECONDS = 2.5
EXTRAS_PAUSE_SECONDS = 60.0


class RustConnection(WorldConnection):
    port: int = Field(
        default=QUERY_PORT,
        title=M("Query port"),
        description=M("The value of server.queryport, 28017 unless it is set."),
        ge=1,
        le=65535,
    )
    rcon_port: int = Field(
        default=RCON_PORT,
        title=M("RCON port"),
        description=M("The value of rcon.port. RCON needs rcon.web 1."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"), description=M("The value of rcon.password.")
    )


def parse_json(answer: str, kind: type) -> Any:
    try:
        data = json.loads(answer)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, kind):
        raise ProtocolError(M("The server's answer could not be read."))
    return data


def parse_players(answer: str) -> list[Player]:
    """The players in an answer to ``playerlist``."""
    players = []
    for item in parse_json(answer, list)[:MAX_PLAYERS]:
        if not isinstance(item, dict):
            continue
        steam_id, name = item.get("SteamID"), discovery.clean_text(item.get("DisplayName") or "")
        if not isinstance(steam_id, str) or not STEAM_ID.fullmatch(steam_id):
            continue
        players.append(
            Player(id=steam_id, name=name or steam_id, ping=int(number(item.get("Ping"))))
        )
    return players


def parse_commands(answer: str) -> list[ConsoleCommand]:
    """The answer to ``find .`` without the values of the variables."""
    variables, _, commands = answer.partition("\nCommands:\n")
    found = []
    for line in answer_lines(variables):
        if item := VARIABLE.fullmatch(line):
            text = item[2].removeprefix(GENERATED).partition("(")[0].strip()
            found.append(ConsoleCommand(_short(item[1]), description=text, variable=True))
    for line in answer_lines(commands):
        if item := COMMAND.fullmatch(line):
            text = item[2].removeprefix(GENERATED).strip()
            found.append(ConsoleCommand(_short(item[1]), description=text))
    return found


def _short(name: str) -> str:
    return name.removeprefix("global.")


class RustAdapter(ConsoleAdapter):
    id = "rust"
    name = "Rust"
    connection_schema = RustConnection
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
            Capability.DISCOVER,
        }
    )
    stop_command = "quit"
    ends_server = re.compile(r"(?:global\.)?(?:quit|restart)\b", re.IGNORECASE)
    chat_max_length = 200

    def __init__(self, connection: ConnectionSettings) -> None:
        assert isinstance(connection, RustConnection)  # noqa: S101 - see base class
        self._settings = connection
        self._extras_from = 0.0
        super().__init__(connection)

    def _new_console(self) -> WebRcon:
        return WebRcon(
            self._settings.host,
            self._settings.rcon_port,
            self._settings.rcon_password.get_secret_value(),
        )

    async def _status_by_query(self) -> ServerStatus:
        info = await a2s.query_info(self._settings.host, self._settings.port, QUERY_TIMEOUT_SECONDS)
        status = ServerStatus(
            name=shown(info.name, self.name),
            players=info.players,
            max_players=info.max_players,
            map=_map(info.map),
            details={M("Version"): shown(info.version)} if info.version else {},
        )
        if time.monotonic() >= self._extras_from:
            try:
                async with asyncio.timeout(EXTRAS_TIMEOUT_SECONDS):
                    status = replace(status, load=(await self._status_by_console()).load)
            except (AdapterError, TimeoutError):
                self._extras_from = time.monotonic() + EXTRAS_PAUSE_SECONDS
        return status

    async def _status_by_console(self) -> ServerStatus:
        info = parse_json(await self._console.execute("serverinfo"), dict)
        return ServerStatus(
            name=shown(info.get("Hostname") or "", self.name),
            players=int(number(info.get("Players"))),
            max_players=int(number(info.get("MaxPlayers"))),
            map=_map(str(info.get("Map") or "")),
            load={"FPS": number(info.get("Framerate"))},
        )

    async def list_maps(self) -> Sequence[MapRef]:
        await self.list_players()
        return [(await self.query()).map or _map("")]

    async def list_players(self) -> Sequence[Player]:
        return parse_players(await self._console.execute("playerlist"))

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("kick", player, reason)

    async def ban(self, player: Player, reason: str = "") -> None:
        await self._remove("ban", player, reason)

    async def _remove(self, command: str, player: Player, reason: str) -> None:
        if not STEAM_ID.fullmatch(player.id):
            raise CommandRejectedError(M("This player name cannot be sent to the server."))
        line = f"{command} {player.id}"
        why = clean_reason(reason, '"\\')
        answer = await self._console.execute(f'{line} "{why}"' if why else line)
        if "Player not found" in answer:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))

    async def say(self, message: str) -> None:
        await self._console.execute(f"say {message}")

    async def list_commands(self) -> CommandList:
        commands = [
            item
            for item in parse_commands(await self._console.execute("find ."))
            if not self.ends_server.fullmatch(item.name)
        ]
        if not commands:
            raise ProtocolError(M("The server's list of commands could not be read."))
        return CommandList(commands)

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        return await find_by_a2s(cls.id, FOLDER, networks, wait, SCAN_PORTS)


def _map(name: str) -> MapRef:
    return MapRef("world", name=shown(name, "World"))
