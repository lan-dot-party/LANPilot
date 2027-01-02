"""Project CARS: the HTTP API of the dedicated server.

Measured request by request in docs/protocols/projectcars.md. What to know:

* Everything is a ``GET``, also what changes something. Answers are JSON, refusals are a web page
  with the status 400, 401 or 403; for a path it does not know the server closes the connection.
* Basic authentication in clear text. The lists are open to everybody, so they say nothing about
  the password.
* ``set_next_attributes`` says "ok" to every value, also to names and numbers that do not exist.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from typing import Any

import aiohttp

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

MAX_ANSWER_BYTES = 1024 * 1024
STATUS = "session/status"  # asked with every poll, needs the password


def basic_auth(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


class ProjectCarsApi:
    def __init__(
        self, host: str, port: int, user: str, password: str, *, seconds: float = 6.0
    ) -> None:
        self._url = f"http://{host}:{port}/api/"
        self._seconds = seconds
        self._refused = False
        if ":" in user:
            raise AuthenticationError(M("This user name cannot be sent to the server."))
        self._headers = {"Authorization": basic_auth(user, password)}

    async def call(self, path: str, values: Mapping[str, str] | None = None) -> dict[str, Any]:
        """The ``response`` of one call; empty for calls that only say "ok"."""
        if self._refused:
            raise AuthenticationError(
                M("The server refused the password. Edit the server to enter another one.")
            )
        status, body = await self._get(path, values or {})
        if status in (401, 403):
            if path == STATUS:  # anything else can fail for a lack of rights alone
                self._refused = True  # do not try again with every poll
            raise AuthenticationError(
                M("The server refused the user name or the password, or the user is no admin.")
            )
        if status == 400:
            raise CommandRejectedError(M("The server refused the request."))
        try:
            answer = json.loads(body) if status == 200 else None
        except (ValueError, RecursionError):
            answer = None
        if not isinstance(answer, dict) or answer.get("result") != "ok":
            raise ProtocolError(M("The server's answer could not be read."))
        response = answer.get("response")
        return response if isinstance(response, dict) else {}

    async def _get(self, path: str, values: Mapping[str, str]) -> tuple[int, bytes]:
        try:
            async with (
                aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=self._seconds), trust_env=False
                ) as session,
                session.get(
                    self._url + path, params=values, headers=self._headers, allow_redirects=False
                ) as response,
            ):
                body = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    body += chunk
                    if len(body) > MAX_ANSWER_BYTES:
                        raise ProtocolError(M("The server's answer is too long."))
                return response.status, bytes(body)
        except (aiohttp.ClientConnectionError, TimeoutError) as exc:
            raise ServerUnreachableError(M("Nothing answers on the port of the HTTP API.")) from exc
        except aiohttp.ClientError as exc:
            raise ProtocolError(M("The server's answer could not be read.")) from exc
