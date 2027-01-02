"""Palworld's REST API (HTTP, port 8212), the server's way of remote control since its RCON is
deprecated.

Measured on version 1.1.1, request by request in docs/protocols/survival.md; documentation of the
maker: https://docs.palworldgame.com/category/rest-api.

* Basic authentication with the user ``admin`` and the server's ``AdminPassword``, in clear text
  with every request. 401 means that it is wrong.
* Reading is ``GET``, everything else ``POST`` with a JSON object. 200 with an empty body is
  success; 400 "Bad Request" also stands for a player who is not there.
"""

from __future__ import annotations

import base64
import json
from typing import Any

import aiohttp

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

USER = "admin"
BASE = "/v1/api"
MAX_ANSWER_BYTES = 1024 * 1024


class PalworldApi:
    def __init__(self, host: str, port: int, password: str, *, seconds: float = 5.0) -> None:
        self._base = f"http://{host}:{port}{BASE}"
        credentials = base64.b64encode(f"{USER}:{password}".encode()).decode()
        self._headers = {"Authorization": f"Basic {credentials}"}
        self._seconds = seconds
        self._refused = False

    async def get(self, name: str) -> dict[str, Any]:
        """The JSON object behind ``name``: info, metrics, players or settings."""
        body = await self._request("GET", name, None)
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except (ValueError, RecursionError) as exc:
            raise ProtocolError(M("The server's answer could not be read.")) from exc
        if not isinstance(data, dict):
            raise ProtocolError(M("The server's answer could not be read."))
        return data

    async def post(self, name: str, values: dict[str, Any]) -> None:
        await self._request("POST", name, values)

    async def _request(self, method: str, name: str, values: dict[str, Any] | None) -> bytes:
        if self._refused:
            raise AuthenticationError(
                M("The server refused the admin password. Edit the server to enter another one.")
            )
        try:
            async with (
                aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=self._seconds),
                    headers=self._headers,
                    trust_env=False,
                ) as session,
                session.request(
                    method, f"{self._base}/{name}", json=values, allow_redirects=False
                ) as response,
            ):
                body = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    body += chunk
                    if len(body) > MAX_ANSWER_BYTES:
                        raise ProtocolError(M("The server's answer is too long."))
                status = response.status
        except (aiohttp.ClientConnectionError, TimeoutError) as exc:
            raise ServerUnreachableError(M("Nothing answers on the REST API's port.")) from exc
        except aiohttp.ClientError as exc:
            raise ProtocolError(M("The server's answer could not be read.")) from exc
        if status == 401:
            self._refused = True  # do not try again with every poll
            raise AuthenticationError(M("The server refused the admin password."))
        if status == 400 and method == "POST":
            raise CommandRejectedError(M("The server refused the request."))
        if status != 200:
            raise ProtocolError(M("The REST API answered with HTTP {status}.", status=status))
        return bytes(body)
