"""Helpers for games of different families: texts of a server, and the Steam query in the LAN."""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from ipaddress import IPv4Network

from lanpilot.core import discovery
from lanpilot.core.adapters import DiscoveredServer
from lanpilot.core.transports import a2s

MAX_NAME_LENGTH = 100
MAX_REASON_LENGTH = 100
QUERY_TIMEOUT_SECONDS = 2.0
# How the letters are written that have a usual spelling in ASCII.
SPELLED = str.maketrans(
    {"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss", "€": "EUR"}
)
A2S_ANSWERS = (b"\xff\xff\xff\xffA", b"\xff\xff\xff\xffI")


def in_ascii(text: str) -> str:
    """``text`` in letters the server can show."""
    plain = unicodedata.normalize("NFKD", text.translate(SPELLED))
    return plain.encode("ascii", "ignore").decode()


def clean_reason(text: str, dropped: str = "") -> str:
    """A reason as one short printable line without the characters in ``dropped``."""
    kept = "".join(ch if ch.isprintable() else " " for ch in text if ch not in dropped)
    return " ".join(kept.split())[:MAX_REASON_LENGTH].strip()


def shown(text: object, fallback: str = "") -> str:
    """A text of the server for the user interface: printable and short."""
    return discovery.clean_text(text, MAX_NAME_LENGTH) or fallback


async def find_by_a2s(
    adapter_id: str,
    folder: str,
    networks: Sequence[IPv4Network],
    wait: float,
    ports: Sequence[int],
    *,
    game: str | None = None,
) -> list[DiscoveredServer]:
    """Servers that answer the Steam query with the given folder, and the game's title if given."""
    replies = await discovery.broadcast(networks, [(a2s.QUERY, port) for port in ports], wait)
    senders = {(item.host, item.port) for item in replies if item.data.startswith(A2S_ANSWERS)}

    async def look(host: str, port: int) -> DiscoveredServer | None:
        info = await a2s.query_info(host, port, QUERY_TIMEOUT_SECONDS)
        if info.folder != folder or game not in (None, info.game):
            return None
        return DiscoveredServer(adapter_id, host, port, name=discovery.clean_text(info.name))

    return await discovery.gather_found(look(host, port) for host, port in sorted(senders))
