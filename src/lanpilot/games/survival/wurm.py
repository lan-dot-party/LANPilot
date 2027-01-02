"""Wurm Unlimited, over the Java RMI interface of its server. Facts and how they were measured:
docs/games/survival.md.

* The registry (``rmiport``) tells where the interface is (``rmiregport``). Every method takes the
  "intra server password" first, which is empty until somebody writes it into the database.
* Nobody can be thrown out. A ban counts when the player comes back.
* The interface has methods and no console, so LANPilot offers none.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from ipaddress import IPv4Network

from pydantic import Field, SecretStr

from lanpilot.core.adapters import (
    AuthenticationError,
    Capability,
    CommandRejectedError,
    ConnectionSettings,
    DiscoveredServer,
    Player,
    ProtocolError,
    ServerStatus,
)
from lanpilot.core.transports import a2s, javarmi
from lanpilot.games.common import QUERY_TIMEOUT_SECONDS, clean_reason, find_by_a2s, shown
from lanpilot.games.survival.common import WORLD, WorldAdapter, WorldConnection
from lanpilot.i18n import M

QUERY_PORT = 27016
FOLDER = "wurmunlimitedserver"
INTERFACE = "wuinterface"
TEXT, MAP = "Ljava/lang/String;", "Ljava/util/Map;"
PLAYER_NAME = re.compile(r"[A-Za-z]{1,40}")
KINGDOMS = range(5)  # those of the game; players can found more
BAN_DAYS = 30  # LANPilot cannot lift a ban, so it ends by itself
SHUTDOWN_SECONDS = 20
REFUSED = "java.rmi.AccessException"


class WurmConnection(WorldConnection):
    port: int = Field(
        default=7221,
        title=M("RMI port"),
        description=M(
            "rmiport of the server (TCP). LANPilot also has to reach rmiregport, 7220 by default. "
            "USE_INCOMING_RMI=true in the world's wurm.ini switches the interface on."
        ),
        ge=1,
        le=65535,
    )
    password: SecretStr = Field(
        default=SecretStr(""),
        title=M("Intra server password"),
        description=M(
            "INTRASERVERPASSWORD of the local server in the world's database wurmlogin.db. It is "
            "empty at first, so that everybody who reaches the port can do everything."
        ),
    )
    query_port: int = Field(
        default=QUERY_PORT,
        title=M("Query port"),
        description=M("queryport of the server (UDP), for the Steam query."),
        ge=1,
        le=65535,
    )


class WurmAdapter(WorldAdapter):
    id = "wurm"
    name = "Wurm Unlimited"
    connection_schema = WurmConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.PLAYERS,
            Capability.BAN,
            Capability.CHAT,
            Capability.RESTART_HARD,
            Capability.DISCOVER,
        }
    )
    chat_max_length = 200

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, WurmConnection)  # noqa: S101 - see base class
        self._settings = connection
        self._object: javarmi.RemoteObject | None = None
        self._refused = False

    async def _call(
        self, method: str, takes: str, gives: str, *arguments: bytes
    ) -> tuple[bytes, javarmi.JavaReader]:
        if self._refused:
            raise AuthenticationError(
                M("The server refused the password. Edit the server to enter another one.")
            )
        if self._object is None:
            self._object = await javarmi.look_up(
                self._settings.host, self._settings.port, INTERFACE
            )
        password = javarmi.text(self._settings.password.get_secret_value())
        try:
            return await javarmi.call(
                self._object, f"{method}({TEXT}{takes}){gives}", password, *arguments
            )
        except javarmi.JavaError as exc:
            if REFUSED in exc.names:
                self._refused = True
                raise AuthenticationError(M("The server refused the password.")) from None
            self._object = None
            raise
        except BaseException:
            self._object = None  # it has another number when the server was started again
            raise

    async def _map(self, method: str, takes: str = "", *arguments: bytes) -> dict[object, object]:
        _, reader = await self._call(method, takes, MAP, *arguments)
        found = reader.value()
        if not isinstance(found, dict):
            raise ProtocolError(M("The server's answer could not be read."))
        return found

    async def _text(self, method: str, takes: str = "", *arguments: bytes) -> str:
        _, reader = await self._call(method, takes, TEXT, *arguments)
        found = reader.value()
        return found if isinstance(found, str) else ""

    # --- status and players ------------------------------------------------------------------

    async def query(self) -> ServerStatus:
        info = await a2s.query_info(
            self._settings.host, self._settings.query_port, QUERY_TIMEOUT_SECONDS
        )
        details: dict[str, str] = {}
        if version := re.search(r"(?:^|;)version=([^;]+)", info.keywords):
            details[M("Version")] = shown(version[1])
        return ServerStatus(
            name=shown(info.name, self.name),
            players=info.players,
            max_players=info.max_players,
            map=WORLD,
            password_protected=info.password,
            details=details,
        )

    async def list_players(self) -> Sequence[Player]:
        """The server lists people only without its staff, or those of one kingdom."""
        names = set(await self._map("getPlayerIPAddresses"))
        for kingdom in KINGDOMS:
            members = await self._map("getPlayersForKingdom", "I", javarmi.integer(kingdom))
            names.update(members.values())
        known = {name for name in names if isinstance(name, str) and PLAYER_NAME.fullmatch(name)}
        return [Player(id=name, name=name) for name in sorted(known)]

    async def ban(self, player: Player, reason: str = "") -> None:
        if player.id not in {item.id for item in await self.list_players()}:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))
        answer = await self._text(
            "ban",
            f"{TEXT}{TEXT}I",
            javarmi.text(player.id),
            javarmi.text(clean_reason(reason) or "LANPilot"),
            javarmi.integer(BAN_DAYS),
        )
        if not answer.startswith("Login server banned "):
            raise CommandRejectedError(shown(answer) or M("The server refused the request."))

    async def say(self, message: str) -> None:
        if message.strip():
            await self._call("broadcastMessage", TEXT, "V", javarmi.text(message))

    async def _stop(self) -> None:
        """The server warns the players, saves and ends."""
        await self._call(
            "startShutdown",
            f"{TEXT}I{TEXT}",
            "V",
            javarmi.text("LANPilot"),
            javarmi.integer(SHUTDOWN_SECONDS),
            javarmi.text("Restart"),
        )

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        found = await find_by_a2s(cls.id, FOLDER, networks, wait, (QUERY_PORT,))
        return [
            DiscoveredServer(
                cls.id, item.host, None, name=item.name, values={"query_port": str(item.port)}
            )
            for item in found
        ]
