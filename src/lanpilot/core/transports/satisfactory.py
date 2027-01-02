"""Satisfactory: the HTTPS API and the "lightweight query" of the dedicated server.

Both use the game port, TCP and UDP. Measured request by request in docs/protocols/satisfactory.md.

* Everything is a ``POST /api/v1`` with ``{"function": …, "data": {…}}``. ``PasswordLogin`` turns
  the admin password into a token that goes with every further request. The token does not expire
  by itself, but a server that was claimed or set up anew refuses it with HTTP 401.
* A failure mostly comes with HTTP 200 and an ``errorCode`` instead of ``data``, so the status
  alone says nothing. Success without an answer is 202 or 204 with an empty body.
* The certificate is one the server made itself, so it is not checked: TLS keeps the password from
  listeners, not from somebody who can pose as the server.
* While the server loads a game, which takes tens of seconds, it answers neither way.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import struct
from dataclasses import dataclass
from typing import Any

import aiohttp

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

PATH = "/api/v1"
MAX_ANSWER_BYTES = 8 * 1024 * 1024  # the list of saved games grows with every save
MAX_ERROR_LENGTH = 200

# The query: magic number, type, protocol version, eight bytes that come back, end mark.
MAGIC = b"\xd5\xf6"
POLL, STATE = 0, 1
VERSION = 1
END = b"\x01"
QUERY_HEADER = struct.Struct("<2sBB8s")
STATE_HEADER = struct.Struct("<BIQB")  # state, build, flags, number of sub states
SUB_STATE_BYTES = 3
LOADING = 2


class BusyError(CommandRejectedError):
    """The server cannot save now, mostly because it is saving already."""


@dataclass(frozen=True)
class QueryAnswer:
    name: str
    state: int  # 0 offline, 1 no game loaded, 2 loading, 3 playing
    build: int


def encode_query(cookie: bytes) -> bytes:
    return QUERY_HEADER.pack(MAGIC, POLL, VERSION, cookie) + END


def parse_query(data: bytes, cookie: bytes) -> QueryAnswer | None:
    """The answer to the query sent with ``cookie``; ``None`` for anything else."""
    try:
        magic, kind, _version, returned = QUERY_HEADER.unpack_from(data)
        if (magic, kind, returned) != (MAGIC, STATE, cookie):
            return None
        state, build, _flags, subs = STATE_HEADER.unpack_from(data, QUERY_HEADER.size)
        at = QUERY_HEADER.size + STATE_HEADER.size + subs * SUB_STATE_BYTES
        (length,) = struct.unpack_from("<H", data, at)
    except struct.error:
        return None
    name = data[at + 2 : at + 2 + length]
    if len(name) != length:
        return None
    return QueryAnswer(name.decode("utf-8", errors="replace"), state, build)


async def query(host: str, port: int, seconds: float = 1.0) -> QueryAnswer | None:
    """Ask one server; ``None`` if it does not answer."""
    loop = asyncio.get_running_loop()
    cookie = os.urandom(8)
    answer: asyncio.Future[QueryAnswer] = loop.create_future()

    class Listener(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, _addr: tuple[str | int, int]) -> None:
            found = parse_query(data, cookie)
            if found is not None and not answer.done():
                answer.set_result(found)

    try:
        transport, _ = await loop.create_datagram_endpoint(
            Listener, remote_addr=(host, port), family=socket.AF_INET
        )
    except OSError:
        return None
    try:
        transport.sendto(encode_query(cookie))
        async with asyncio.timeout(seconds):
            return await answer
    except TimeoutError:
        return None
    finally:
        transport.close()


class SatisfactoryApi:
    def __init__(self, host: str, port: int, password: str, *, seconds: float = 5.0) -> None:
        self._url = f"https://{host}:{port}{PATH}"
        self._password = password
        self._seconds = seconds
        self._token = ""
        self._refused = False

    async def call(
        self, function: str, data: dict[str, Any] | None = None, *, long: bool = False
    ) -> dict[str, Any]:
        """Call ``function`` as administrator and return its ``data``.

        ``long`` is for functions that answer only when a game has been loaded: no answer in time
        then means that the server is at it.
        """
        fresh = not self._token
        if fresh:
            await self._login()
        try:
            status, answer = await self._request(function, data or {}, self._token)
            if status == 401 and not fresh:
                # Never carried out, so it is safe to send it again.
                await self._login()
                status, answer = await self._request(function, data or {}, self._token)
        except TimeoutError as exc:
            if long:
                return {}
            raise ServerUnreachableError(M("The server's API stopped answering.")) from exc
        return self._data(status, answer)

    async def _login(self) -> None:
        if self._refused:
            raise AuthenticationError(
                M("The server refused the admin password. Edit the server to enter another one.")
            )
        self._token = ""
        wanted = {"MinimumPrivilegeLevel": "Administrator", "Password": self._password}
        try:
            status, answer = await self._request("PasswordLogin", wanted, "")
        except TimeoutError as exc:
            raise ServerUnreachableError(M("The server's API stopped answering.")) from exc
        if answer.get("errorCode") == "wrong_password":
            self._refused = True  # do not try again with every poll
            raise AuthenticationError(M("The server refused the admin password."))
        token = self._data(status, answer).get("authenticationToken")
        # Checked because it becomes part of a header.
        if not isinstance(token, str) or not token.isascii() or not token.isprintable():
            raise ProtocolError(M("The server's answer could not be read."))
        self._token = token

    def _data(self, status: int, answer: dict[str, Any]) -> dict[str, Any]:
        code = answer.get("errorCode")
        if status in (401, 403) or code == "insufficient_scope":
            self._token = ""
            raise AuthenticationError(
                M("The password gives no admin rights. Enter the admin password of the server.")
            )
        if code is not None or status >= 400:
            text = " ".join(str(answer.get("errorMessage") or code or status).split())
            text = "".join(ch for ch in text if ch.isprintable())[:MAX_ERROR_LENGTH]
            error = BusyError if code == "save_game_failed" else CommandRejectedError
            raise error(M("The server refused the request: {reason}", reason=text))
        data = answer.get("data")
        return data if isinstance(data, dict) else {}

    async def _request(
        self, function: str, data: dict[str, Any], token: str
    ) -> tuple[int, dict[str, Any]]:
        """HTTP status and JSON object of one request; ``TimeoutError`` if it was not answered."""
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        connected = False

        async def note_connection(*_: object) -> None:
            nonlocal connected
            connected = True

        trace = aiohttp.TraceConfig()
        trace.on_connection_create_end.append(note_connection)
        try:
            async with (
                aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=self._seconds),
                    trust_env=False,
                    trace_configs=[trace],
                ) as session,
                session.post(
                    self._url,
                    json={"function": function, "data": data},
                    headers=headers,
                    ssl=False,
                    allow_redirects=False,
                ) as response,
            ):
                body = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    body += chunk
                    if len(body) > MAX_ANSWER_BYTES:
                        raise ProtocolError(M("The server's answer is too long."))
                status = response.status
        except (aiohttp.ClientConnectionError, TimeoutError) as exc:
            if isinstance(exc, TimeoutError) and connected:
                raise TimeoutError from exc
            raise ServerUnreachableError(
                M("Nothing answers on the server's API port. It does not while it loads a game.")
            ) from exc
        except aiohttp.ClientError as exc:
            raise ProtocolError(M("The server's answer could not be read.")) from exc
        if not body:
            return status, {}
        try:
            answer = json.loads(body.decode("utf-8", errors="replace"))
        except (ValueError, RecursionError) as exc:
            raise ProtocolError(M("The server's answer could not be read.")) from exc
        if not isinstance(answer, dict):
            raise ProtocolError(M("The server's answer could not be read."))
        return status, answer
