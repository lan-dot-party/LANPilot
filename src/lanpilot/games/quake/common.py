"""What the relatives of Quake 3 share on top of its family (games/quake3/common.py).

Each of them answers a status query of its own; the adapters bring the answer into Quake 3's form
(``sv_hostname``, ``mapname``, ``g_gametype``, ...), so that everything built on it works unchanged.
Facts: docs/games/quake.md.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from ipaddress import IPv4Network
from typing import ClassVar

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    CommandRejectedError,
    ConnectionSettings,
    DiscoveredServer,
    MapRef,
    ProtocolError,
    Rotation,
)
from lanpilot.core.transports.quake3 import HEADER, StatusResponse, strip_colors
from lanpilot.games.quake3.common import (
    MISSING_MAP,
    Quake3FamilyAdapter,
    bounded_rotation,
)
from lanpilot.i18n import M

MAX_LIST_LENGTH = 900  # of a list of maps in one variable; a command may have 1000 characters


class QuakeAdapter(Quake3FamilyAdapter):
    """Base of the five games. Not registered itself."""

    family = "quake"
    #: What the server says when it does not have the map.
    missing_map: ClassVar[str] = MISSING_MAP
    #: The port players use, and the ones next to it where more servers of a machine are.
    scan_ports: ClassVar[tuple[int, ...]]
    scan_query: ClassVar[bytes] = b"getstatus\n"

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        self._titles: dict[str, str] = {}  # map -> name, where the server's list has names

    async def list_maps(self) -> Sequence[MapRef]:
        maps = await super().list_maps()
        return [replace(item, name=self._titles.get(item.key)) for item in maps]

    def _check_loaded(self, answer: str, name: str) -> None:
        if self.missing_map in answer:
            raise CommandRejectedError(M("The server does not have the map {key}.", key=name))

    async def say(self, message: str) -> None:
        # Quake II and QuakeWorld put the value of a setting in place of "$rcon_password".
        await super().say(message.replace("$", ""))

    # --- an order of maps in one variable ------------------------------------------------

    def _map_list(self, maps: Sequence[MapRef], separator: str) -> str:
        names = [name for _, name in self._checked_entries(maps)]
        return bounded_rotation(separator.join(names), MAX_LIST_LENGTH)

    async def _order(self, names: Sequence[str], source: str) -> Rotation:
        """``names`` as a rotation; the game goes on behind the map that runs, or with the first
        one if that is not in the list."""
        running = (await self._running()).get("mapname", "").lower()
        lower = [name.lower() for name in names]
        place = next((n + 1 for n, name in enumerate(lower) if self._is_running(name, running)), 0)
        maps = tuple(MapRef(name) for name in names)
        return Rotation("", maps, maps[place % len(maps)] if maps else None, source)

    @staticmethod
    def _is_running(name: str, running: str) -> bool:
        """Whether the game takes ``name`` of its list for the map that runs."""
        return name == running

    # --- LAN scan ------------------------------------------------------------------------

    @classmethod
    def _parse_scan(cls, data: bytes) -> StatusResponse:
        raise NotImplementedError

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        packets = [(HEADER + cls.scan_query, port) for port in cls.scan_ports]
        found: dict[tuple[str, int], Mapping[str, str]] = {}
        for reply in await discovery.broadcast(networks, packets, wait):
            try:
                info = cls._parse_scan(reply.data).info
            except ProtocolError:
                continue  # not a status answer
            if cls._is_mine(info):
                found.setdefault((reply.host, reply.port), info)
        return [
            DiscoveredServer(
                cls.id,
                host,
                port,
                name=discovery.clean_text(strip_colors(info.get("sv_hostname", ""))),
                game_type=discovery.clean_text(
                    cls.game_types.get(info.get("g_gametype", "").lower(), "")
                ),
            )
            for (host, port), info in found.items()
        ]


def renamed(status: StatusResponse, names: Mapping[str, str]) -> StatusResponse:
    """``status`` with Quake 3's keys: ``names`` maps the game's key to Quake 3's."""
    info = dict(status.info)
    for own, common in names.items():
        if own in info:
            info[common] = info[own]
    return replace(status, info=info)
