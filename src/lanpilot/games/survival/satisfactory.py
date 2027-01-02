"""Satisfactory, over the HTTPS API of its server. Facts and how they were measured:
docs/games/survival.md.

The map list holds the saved games ("sessions") of the server; loading one goes on at its newest
save. The game that runs is saved first, because loading another one drops what was built since the
last save. The server tells how many people play, but not who, and takes no messages.
"""

from __future__ import annotations

import asyncio
import re
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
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
    MapRef,
    ServerStatus,
)
from lanpilot.core.transports import satisfactory as protocol
from lanpilot.games.common import shown
from lanpilot.games.survival.common import WorldAdapter, WorldConnection, number
from lanpilot.i18n import M

PORT = 7777
QUERY_SECONDS = 1.0
MAX_SESSION_NAME = 200
SAVE_ATTEMPTS = 8
SAVE_PAUSE_SECONDS = 2.0
MAX_ANSWER = 20_000
ENDS_SERVER = re.compile(r"(?:quit|exit)\b", re.IGNORECASE)

# What the console of the API answered on a real server. It has no command that lists them.
COMMANDS = (
    ConsoleCommand("server.SaveGame", "<name>", M("Saves the game under a name.")),
    ConsoleCommand("server.GenerateAPIToken", "", M("Makes a token for the HTTPS API.")),
    ConsoleCommand(
        "server.InvalidateAPITokens", "", M("Makes all tokens of the HTTPS API invalid.")
    ),
    ConsoleCommand("FG.NetworkQuality", "0-3", M("How much the server sends."), variable=True),
    ConsoleCommand(
        "FG.AutosaveInterval", "<seconds>", M("Seconds between two automatic saves."), variable=True
    ),
    ConsoleCommand("FG.DSAutoPause", "0|1", M("Pause the game while nobody plays."), variable=True),
    ConsoleCommand(
        "FG.DSAutoSaveOnDisconnect", "0|1", M("Save when somebody leaves."), variable=True
    ),
)


class SatisfactoryConnection(WorldConnection):
    port: int = Field(
        default=PORT,
        title=M("Port"),
        description=M("The game port. The API and the query use it too."),
        ge=1,
        le=65535,
    )
    admin_password: SecretStr = Field(
        title=M("Admin password"),
        description=M("The one chosen when the server was claimed in the game's server manager."),
        min_length=1,
    )


@dataclass(frozen=True)
class Session:
    name: str
    newest: str  # the name of its newest save


def parse_sessions(answer: dict[str, object]) -> list[Session]:
    """The saved games in an answer to ``EnumerateSessions``, without what cannot be used."""
    items = answer.get("sessions")
    sessions: dict[str, Session] = {}
    for item in items if isinstance(items, list) else []:
        name = item.get("sessionName") if isinstance(item, dict) else None
        headers = item.get("saveHeaders") if isinstance(item, dict) else None
        if not isinstance(name, str) or not isinstance(headers, list):
            continue
        saves = [
            # "2027.01.01-02.10.23": sorts like the time it stands for.
            (str(save.get("saveDateTime") or ""), str(save["saveName"]))
            for save in headers
            if isinstance(save, dict) and isinstance(save.get("saveName"), str) and save["saveName"]
        ]
        if saves and name.strip() and name.isprintable() and len(name) <= MAX_SESSION_NAME:
            sessions.setdefault(name, Session(name, max(saves)[1]))
    return list(sessions.values())


def save_name(session: str) -> str:
    """One save per session that LANPilot writes again and again. The name becomes a file name."""
    plain = re.sub(r"[^A-Za-z0-9]+", "_", session).strip("_")[:40]
    return f"LANPilot_{plain}_{zlib.crc32(session.encode()):08x}"


class SatisfactoryAdapter(WorldAdapter):
    id = "satisfactory"
    name = "Satisfactory"
    connection_schema = SatisfactoryConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.LOAD_STATS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_HARD,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.DISCOVER,
        }
    )

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, SatisfactoryConnection)  # noqa: S101 - see base class
        self._address = (connection.host, connection.port)
        self._api = protocol.SatisfactoryApi(
            *self._address, connection.admin_password.get_secret_value()
        )
        self._shown_as = self.name  # the query is the only source, and may get no answer

    async def _state(self) -> dict[str, object]:
        state = (await self._api.call("QueryServerState")).get("serverGameState")
        return state if isinstance(state, dict) else {}

    async def query(self) -> ServerStatus:
        state = await self._state()
        answer = await protocol.query(*self._address, QUERY_SECONDS)
        if answer is not None:
            self._shown_as = shown(answer.name, self.name)
        session = str(state.get("activeSessionName") or "")
        running = state.get("isGameRunning") is True and session.isprintable() and session.strip()
        details: dict[str, str] = {}
        if running:
            minutes = int(number(state.get("totalGameDuration"))) // 60
            details[M("Play time")] = f"{minutes // 60}:{minutes % 60:02} h"
            details[M("Tier")] = str(int(number(state.get("techTier"))))
        if answer is not None and answer.build:
            details[M("Version")] = str(answer.build)
        return ServerStatus(
            name=self._shown_as,
            players=int(number(state.get("numConnectedPlayers"))),
            max_players=int(number(state.get("playerLimit"))),
            map=MapRef(session) if running and len(session) <= MAX_SESSION_NAME else None,
            load={"FPS": round(number(state.get("averageTickRate")), 1)},
            details=details,
        )

    async def _sessions(self) -> list[Session]:
        return parse_sessions(await self._api.call("EnumerateSessions"))

    async def _check_console(self) -> None:
        await self._state()

    async def list_maps(self) -> Sequence[MapRef]:
        return [MapRef(session.name) for session in await self._sessions()]

    async def change_map(self, target: MapRef) -> None:
        if all(session.name != target.key for session in await self._sessions()):
            raise CommandRejectedError(M("The server has no saved game {name}.", name=target.key))
        await self._save()
        # Again, because the save just made may be the newest one of this very session.
        newest = {session.name: session.newest for session in await self._sessions()}
        if target.key not in newest:
            raise CommandRejectedError(M("The server has no saved game {name}.", name=target.key))
        await self._api.call(
            "LoadGame",
            {"SaveName": newest[target.key], "EnableAdvancedGameSettings": False},
            long=True,
        )

    async def _save(self) -> None:
        """Save the game that runs, if there is one. Raises if that is not possible."""
        state = await self._state()
        if state.get("isGameRunning") is not True:
            return
        name = save_name(str(state.get("activeSessionName") or ""))
        for attempt in range(SAVE_ATTEMPTS):
            try:
                await self._api.call("SaveGame", {"SaveName": name})
                return
            except protocol.BusyError:  # it is saving already
                if attempt == SAVE_ATTEMPTS - 1:
                    raise
                await asyncio.sleep(SAVE_PAUSE_SECONDS)

    async def _stop(self) -> None:
        await self._save()
        await self._api.call("Shutdown", long=True)

    async def console(self, command: str) -> str:
        command = command.strip()
        if ENDS_SERVER.match(command):
            raise CommandRejectedError(
                M(
                    "LANPilot does not end this server from the console. Use Restart, "
                    "which is offered only for servers that are started again automatically."
                )
            )
        answer = await self._api.call("RunCommand", {"Command": command})
        return str(answer.get("commandResult") or "")[:MAX_ANSWER]

    async def list_commands(self) -> CommandList:
        return CommandList(COMMANDS, complete=False)

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        return await find_servers(cls.id, networks, wait, (PORT,))


async def find_servers(
    adapter_id: str, networks: Sequence[IPv4Network], wait: float, ports: Sequence[int]
) -> list[DiscoveredServer]:
    cookie = b"LANPilot"
    packets = [(protocol.encode_query(cookie), port) for port in ports]
    found: dict[tuple[str, int], DiscoveredServer] = {}
    for reply in await discovery.broadcast(networks, packets, wait):
        answer = protocol.parse_query(reply.data, cookie)
        if answer is not None:
            found[reply.host, reply.port] = DiscoveredServer(
                adapter_id, reply.host, reply.port, name=discovery.clean_text(answer.name)
            )
    return list(found.values())
