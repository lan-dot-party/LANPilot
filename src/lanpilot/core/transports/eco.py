"""Eco: what the web server tells everybody, and the peculiarities of its RCON.

Measured request by request in docs/protocols/eco.md. RCON itself is the one of Source
(``source_rcon.py``), with two limits that matter here:

* The server reads and writes through one buffer of 4096 bytes. It takes one packet at a time,
  answers with exactly one, and **closes the connection instead of sending a longer answer**,
  although it has carried out the command.
* Everything is ASCII: other characters arrive as question marks, in both directions. The web
  server has the names of the players as they are.
"""

from __future__ import annotations

import json
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

import aiohttp

from lanpilot.core.adapters import ProtocolError, ServerUnreachableError
from lanpilot.i18n import M

MAX_INFO_BYTES = 1024 * 1024
LONGEST_ANSWER = 4096


async def read_info(
    host: str, port: int, seconds: float = 5.0
) -> tuple[dict[str, Any], datetime | None]:
    """The object behind ``/info``, and the time on the server's clock."""
    try:
        async with (
            aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=seconds), trust_env=False
            ) as session,
            session.get(f"http://{host}:{port}/info", allow_redirects=False) as response,
        ):
            body = bytearray()
            async for chunk in response.content.iter_chunked(64 * 1024):
                body += chunk
                if len(body) > MAX_INFO_BYTES:
                    raise ProtocolError(M("The server's answer is too long."))
            status, date = response.status, response.headers.get("Date", "")
    except (aiohttp.ClientConnectionError, TimeoutError) as exc:
        raise ServerUnreachableError(M("Nothing answers on the web server's port.")) from exc
    except aiohttp.ClientError as exc:
        raise ProtocolError(M("The server's answer could not be read.")) from exc
    try:
        data = json.loads(body.decode("utf-8", errors="replace")) if status == 200 else None
    except (ValueError, RecursionError) as exc:
        raise ProtocolError(M("The server's answer could not be read.")) from exc
    if not isinstance(data, dict) or "OnlinePlayers" not in data:
        raise ProtocolError(M("The server's answer could not be read."))
    try:
        clock = parsedate_to_datetime(date)
    except ValueError:
        clock = None
    return data, clock if clock is not None and clock.tzinfo is not None else None
