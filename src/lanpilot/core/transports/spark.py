"""The web interface of servers on the Spark engine: Natural Selection 2 and NS2: Combat.

Measured request by request in docs/protocols/spark.md. What to know:

* Plain HTTP with Digest authentication (MD5), so the password itself does not travel, but
  everything else does in clear text. 401 means that the user or the password is wrong.
* One address, ``/``; the parameter ``request`` says what is wanted, the answer is JSON. An
  unknown request gets the status.
* A console command goes into ``rcon`` beside any value of ``command``. The answer is the status
  again: what the command prints appears on the server's own console only.
* A command with more than 32 words behind its name is dropped without a word.
* While a map loads, every request gets a small HTML page, "Loading server...".
* The server of NS2: Combat closes the connection after every answer without saying so, also after
  the 401 that carries the challenge. Every request therefore gets a connection of its own.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode

import aiohttp

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

MAX_ANSWER_BYTES = 1024 * 1024
MOST_WORDS = 32  # behind the name of a command
FORM_TYPE = "application/x-www-form-urlencoded"


class LoadingMapError(ServerUnreachableError):
    """The server loads a map and has nothing to tell meanwhile."""


class SparkWeb:
    """Requests to one server's web interface."""

    def __init__(
        self, host: str, port: int, username: str, password: str, *, seconds: float = 5.0
    ) -> None:
        self._url = f"http://{host}:{port}/"
        self._digest = aiohttp.DigestAuthMiddleware(username, password)
        self._timeout = aiohttp.ClientTimeout(total=seconds)
        self._refused = False

    async def get(self, request: str, values: Mapping[str, str] | None = None) -> Any:
        """The JSON behind ``request``: json (the status), getmaplist, getmapcycle …"""
        body = await self._request("GET", {"request": request, **(values or {})})
        if body.lstrip()[:5].lower() == b"<html":
            raise LoadingMapError(M("The server is loading a map and does not answer meanwhile."))
        try:
            return json.loads(body.decode("utf-8", errors="replace"))
        except (ValueError, RecursionError) as exc:
            raise ProtocolError(M("The server's answer could not be read.")) from exc

    async def command(self, line: str) -> None:
        """Run a console command. There is no answer, also not to one the game does not know."""
        # The engine reads a line break as a space, so nothing can start a second command.
        if not line.strip() or not line.isprintable():
            raise CommandRejectedError(M("This command cannot be sent to the server."))
        if len(line.split()) > MOST_WORDS + 1:
            raise CommandRejectedError(
                M("The game ignores commands with more than {most} words.", most=MOST_WORDS)
            )
        await self.get("json", {"command": "Send", "rcon": line})

    async def set_map_cycle(self, cycle: Mapping[str, Any]) -> None:
        """Replace the map cycle; the server also writes it to its MapCycle.json."""
        fields = {"request": "setmapcycle", "data": json.dumps(cycle, separators=(",", ":"))}
        if await self._request("POST", fields):
            raise LoadingMapError(M("The server is loading a map and does not answer meanwhile."))

    async def _request(self, method: str, fields: Mapping[str, str]) -> bytes:
        if self._refused:
            raise AuthenticationError(
                M(
                    "The server refused the user name or password."
                    " Edit the server to enter other ones."
                )
            )
        try:
            status, body = await self._send(method, fields)
        except (aiohttp.ClientConnectionError, TimeoutError) as exc:
            raise ServerUnreachableError(
                M("Nothing answers on the port of the web interface.")
            ) from exc
        except aiohttp.ClientError as exc:
            raise ProtocolError(M("The server's answer could not be read.")) from exc
        if status == 401:
            self._refused = True  # do not try again with every poll
            raise AuthenticationError(
                M("The server refused the user name or password of the web interface.")
            )
        if status == 413:
            raise CommandRejectedError(M("The request is too long for the game's web interface."))
        if status != 200:
            raise ProtocolError(M("The web interface answered with HTTP {status}.", status=status))
        return body

    async def _send(self, method: str, fields: Mapping[str, str]) -> tuple[int, bytes]:
        text = urlencode(fields)
        url, data = (f"{self._url}?{text}", None) if method == "GET" else (self._url, text)
        async with (
            aiohttp.ClientSession(
                timeout=self._timeout,
                trust_env=False,
                middlewares=(self._digest,),
                connector=aiohttp.TCPConnector(force_close=True),
            ) as session,
            session.request(
                method,
                url,
                data=data,
                headers={"Content-Type": FORM_TYPE} if data is not None else None,
                allow_redirects=False,
            ) as response,
        ):
            body = bytearray()
            async for chunk in response.content.iter_chunked(64 * 1024):
                body += chunk
                if len(body) > MAX_ANSWER_BYTES:
                    raise ProtocolError(M("The server's answer is too long."))
            return response.status, bytes(body)
