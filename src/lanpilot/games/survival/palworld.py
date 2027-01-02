"""Palworld, over its REST API. Facts and how they were measured: docs/games/survival.md.

RCON is not used: the maker calls it deprecated, and it cuts messages at the first space.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from pydantic import Field, SecretStr

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    Capability,
    CommandRejectedError,
    ConnectionSettings,
    Player,
    ProtocolError,
    ServerStatus,
)
from lanpilot.core.transports.palworld import PalworldApi
from lanpilot.games.common import clean_reason, shown
from lanpilot.games.survival.common import WORLD, WorldAdapter, WorldConnection, number
from lanpilot.i18n import M

REST_PORT = 8212
USER_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
MAX_PLAYERS = 1000
# The least the server takes is 1. The message reaches the players before they are thrown out.
SHUTDOWN_SECONDS = 3
SHUTDOWN_MESSAGE = "The server restarts."


class PalworldConnection(WorldConnection):
    port: int = Field(
        default=REST_PORT,
        title=M("REST API port"),
        description=M("The value of RESTAPIPort. The API needs RESTAPIEnabled=True."),
        ge=1,
        le=65535,
    )
    admin_password: SecretStr = Field(
        title=M("Admin password"),
        description=M("The value of AdminPassword."),
        min_length=1,
    )


class PalworldAdapter(WorldAdapter):
    id = "palworld"
    name = "Palworld"
    connection_schema = PalworldConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.LOAD_STATS,
            Capability.MAP_LIST,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.BAN,
            Capability.CHAT,
            Capability.RESTART_HARD,
        }
    )
    chat_max_length = 200

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, PalworldConnection)  # noqa: S101 - see base class
        self._api = PalworldApi(
            connection.host, connection.port, connection.admin_password.get_secret_value()
        )

    async def query(self) -> ServerStatus:
        info, metrics = await self._api.get("info"), await self._api.get("metrics")
        details = {M("Version"): shown(info.get("version") or "")}
        if "days" in metrics:
            details[M("Day in the game")] = str(int(number(metrics["days"])))
        return ServerStatus(
            name=shown(info.get("servername") or "", self.name),
            players=int(number(metrics.get("currentplayernum"))),
            max_players=int(number(metrics.get("maxplayernum"))),
            map=WORLD,
            load={
                "FPS": number(metrics.get("serverfps")),
                "ms/frame": number(metrics.get("serverframetime")),
            },
            details={label: value for label, value in details.items() if value},
        )

    async def list_players(self) -> Sequence[Player]:
        items = (await self._api.get("players")).get("players")
        if not isinstance(items, list):
            raise ProtocolError(M("The server's list of players could not be read."))
        players: list[Player] = []
        for item in items[:MAX_PLAYERS]:
            if not isinstance(item, dict):
                continue
            user = str(item.get("userId") or "")
            name = discovery.clean_text(item.get("name") or "")
            if not name and not user:
                continue
            known = USER_ID.fullmatch(user) is not None
            players.append(
                Player(
                    id=user if known else f"?{len(players)}",
                    name=name or shown(user, "?"),
                    ping=round(number(item.get("ping"))),
                    can_kick=known,
                    can_ban=known,
                )
            )
        return players

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("kick", player, reason)

    async def ban(self, player: Player, reason: str = "") -> None:
        await self._remove("ban", player, reason)

    async def _remove(self, action: str, player: Player, reason: str) -> None:
        if not USER_ID.fullmatch(player.id):
            raise CommandRejectedError(M("This player name cannot be sent to the server."))
        values = {"userid": player.id, "message": clean_reason(reason)}
        try:
            await self._api.post(action, values)
        except CommandRejectedError as exc:
            raise CommandRejectedError(
                M("No player named {name} is online.", name=player.name)
            ) from exc

    async def say(self, message: str) -> None:
        await self._api.post("announce", {"message": message})

    async def _stop(self) -> None:
        await self._api.post("save", {})
        await self._api.post(
            "shutdown", {"waittime": SHUTDOWN_SECONDS, "message": SHUTDOWN_MESSAGE}
        )
