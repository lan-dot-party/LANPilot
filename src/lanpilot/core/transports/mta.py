"""Multi Theft Auto: San Andreas: calling functions of the server's resources over HTTP.

Measured request by request in docs/protocols/sanandreas.md. What to know:

* ``POST /<resource>/call/<function>`` with a JSON list of arguments; the answer is a JSON list of
  what the function returns. Resources are written ``^R^name``. HTTP Basic authentication with an
  account of the server, unencrypted.
* **Twenty new connections within ten seconds make the server ignore an address for a minute**, so
  one connection is kept open for everything.
* A resource that does not run gives 404, a function it does not have the text ``error: not found``
  with HTTP 200, and a result of more than 65535 characters an empty list.
* An account of the group Admin is refused over HTTP unless its owner has lately played from the
  same address ("authorized serial").
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import aiohttp

from lanpilot.core.adapters import (
    AuthenticationError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

MAX_ANSWER_BYTES = 1024 * 1024
KEEP_OPEN_SECONDS = 120.0
RESOURCE = "^R^"
NOT_FOUND = "error: not found"
UNKNOWN_ADDRESS = b"authorized serial"
ASE_ANSWER = b"EYE2"


class MissingFunctionError(ProtocolError):
    """The resource does not run, or does not have the function."""


class MtaWeb:
    """The HTTP server of one game server."""

    def __init__(
        self, host: str, port: int, username: str, password: str, *, seconds: float = 8.0
    ) -> None:
        self._base = f"http://{host}:{port}"
        login = base64.b64encode(f"{username}:{password}".encode()).decode()
        self._headers = {"Authorization": f"Basic {login}", "Content-Type": "application/json"}
        self._timeout = aiohttp.ClientTimeout(total=seconds)
        self._session: aiohttp.ClientSession | None = None
        self._lock = asyncio.Lock()
        self._refused = False

    async def call(self, resource: str, function: str, *arguments: object) -> list[Any]:
        """What the function returns. It must not matter if it is called twice: a connection the
        server has closed meanwhile shows only when it is used."""
        try:
            return await self.order(resource, function, *arguments)
        except _ClosedError:
            return await self.order(resource, function, *arguments)

    async def order(self, resource: str, function: str, *arguments: object) -> list[Any]:
        """The same for functions that change something, called once in any case."""
        if self._refused:
            raise AuthenticationError(
                M(
                    "The server refused the user name or password."
                    " Edit the server to enter other ones."
                )
            )
        path = f"/{quote(resource, safe='')}/call/{quote(function, safe='')}"
        data = json.dumps(arguments, ensure_ascii=False).encode("utf-8", errors="replace")
        async with self._lock:
            status, body = await self._send(path, data)
        if status == 401:
            if UNKNOWN_ADDRESS in body:
                raise AuthenticationError(
                    M(
                        "The server does not let accounts of the group Admin in from this address. "
                        "Use an account that is not in that group."
                    )
                )
            self._refused = True  # do not try again with every poll
            raise AuthenticationError(
                M(
                    "The server refused the user name or password, or the account lacks the "
                    "right general.http."
                )
            )
        text = body.decode("utf-8", errors="replace")
        if status == 404 or text.strip() == NOT_FOUND:
            raise MissingFunctionError(
                M("The resource {name} does not run on the server.", name=resource)
            )
        if status != 200:
            raise ProtocolError(M("The server answered with HTTP {status}.", status=status))
        try:
            values = json.loads(text)
        except (ValueError, RecursionError) as exc:
            raise ProtocolError(M("The server's answer could not be read.")) from exc
        if not isinstance(values, list):
            raise ProtocolError(M("The server's answer could not be read."))
        return values

    async def _send(self, path: str, data: bytes) -> tuple[int, bytes]:
        if self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=self._timeout,
                trust_env=False,
                cookie_jar=aiohttp.DummyCookieJar(),
                connector=aiohttp.TCPConnector(limit=1, keepalive_timeout=KEEP_OPEN_SECONDS),
            )
        try:
            async with self._session.post(
                self._base + path, data=data, headers=self._headers, allow_redirects=False
            ) as response:
                body = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    body += chunk
                    if len(body) > MAX_ANSWER_BYTES:
                        raise ProtocolError(M("The server's answer is too long."))
                return response.status, bytes(body)
        except aiohttp.ServerDisconnectedError as exc:
            raise _ClosedError(M("The server closed the connection.")) from exc
        except (aiohttp.ClientConnectionError, TimeoutError) as exc:
            raise ServerUnreachableError(
                M("Nothing answers on the HTTP port of the server.")
            ) from exc
        except aiohttp.ClientError as exc:
            raise ProtocolError(M("The server's answer could not be read.")) from exc

    async def close(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            await session.close()


class _ClosedError(ServerUnreachableError):
    """The server closed the connection without an answer."""


def resource_name(value: object) -> str | None:
    """The name behind ``^R^``; ``None`` for anything else, such as the 0 for "none"."""
    if not isinstance(value, str) or not value.startswith(RESOURCE):
        return None
    name = value[len(RESOURCE) :]
    return name if 0 < len(name) <= 100 and name.isprintable() else None


def lua_text(text: str) -> str:
    """``text`` as a Lua string that cannot end early: every byte as a number."""
    return '"' + "".join(f"\\{byte:03d}" for byte in text.encode("utf-8", "replace")) + '"'


@dataclass(frozen=True)
class LanAnswer:
    """What the short status ("r") tells, as far as a search in the LAN needs it."""

    name: str
    game_type: str
    http_port: int | None


def parse_short_status(data: bytes) -> LanAnswer | None:
    """``None`` if this is not the short status of a Multi Theft Auto server."""
    if not data.startswith(ASE_ANSWER):
        return None
    texts: list[bytes] = []
    place = len(ASE_ANSWER)
    while place < len(data) and len(texts) < 5:
        length = data[place]  # counts itself
        if not length or place + length > len(data):
            return None
        texts.append(data[place + 1 : place + length])
        place += length
    if len(texts) < 5 or texts[0] != b"mta":
        return None
    # The fifth text carries more behind the map, separated by zeros; the HTTP port is the last.
    port = re.fullmatch(rb"[1-9][0-9]{0,4}", texts[4].split(b"\0")[-1])
    http_port = int(port[0]) if port and int(port[0]) <= 65535 else None
    return LanAnswer(
        texts[2].decode("utf-8", "replace"), texts[3].decode("utf-8", "replace"), http_port
    )
