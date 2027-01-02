"""WebRcon, the remote console of Rust: JSON over a WebSocket.

Measured on version 2638, message by message in docs/protocols/survival.md.

* The password is the path: ``ws://host:28016/<password>``. The server compares it as it was sent,
  without decoding anything. **After five wrong ones it bans the address for five minutes**, so
  LANPilot tries a refused password again only after a long pause. A refusal is a connection that
  is closed without any HTTP answer.
* A command is ``{"Identifier": n, "Message": "...", "Name": "..."}``. Every answer carries the
  number: usually one, for ``save`` four, and **none at all for a command the server does not
  know**. Commands run one after the other, so LANPilot sends ``version`` behind each one; when its
  answer arrives, there is nothing more to wait for.
* Every client also gets the server's log (Identifier 0) and the chat (-1).
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import re
import time

import aiohttp

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

MARKER = "version"
MAX_COMMAND_LENGTH = 1000
MAX_MESSAGE_BYTES = 2 * 1024 * 1024  # "find ." is 290 KB
MAX_EXCHANGE_CHARACTERS = 8 * 1024 * 1024  # log lines included
MAX_MESSAGES = 20_000
IDLE_RECONNECT_SECONDS = 60.0
REFUSED_PAUSE_SECONDS = 600.0
# What stays the same in the path of an address.
PASSWORD = re.compile(r"[A-Za-z0-9._~!$&'()*+,;=:@-]{1,200}")


class NoAnswerError(CommandRejectedError):
    """The server did not answer the command, but the one after it."""


class WebRcon:
    """One connection to one server, opened on first use and kept. Not safe for concurrent use;
    LANPilot calls an adapter from one task at a time."""

    def __init__(self, host: str, port: int, password: str, *, seconds: float = 6.0) -> None:
        if not PASSWORD.fullmatch(password) or password in (".", ".."):
            raise AuthenticationError(
                M(
                    "Rust's RCON password is part of an address. Use one of letters, digits "
                    "and simple punctuation, without spaces, slashes, “?”, “#” and “%”."
                )
            )
        self._url = f"ws://{host}:{port}/{password}"
        self._seconds = seconds
        self._session: aiohttp.ClientSession | None = None
        self._socket: aiohttp.ClientWebSocketResponse | None = None
        self._last_used = 0.0
        self._refused_until = 0.0
        self._ids = itertools.count(1001)

    async def close(self) -> None:
        socket, session = self._socket, self._session
        self._socket = self._session = None
        if socket is not None:
            with contextlib.suppress(aiohttp.ClientError, OSError, TimeoutError):
                await socket.close()
        if session is not None:
            await session.close()

    async def _connect(self) -> None:
        self._session = aiohttp.ClientSession(trust_env=False, middlewares=(_only_once(),))
        try:
            async with asyncio.timeout(self._seconds):
                self._socket = await self._session.ws_connect(
                    self._url, max_msg_size=MAX_MESSAGE_BYTES, autoclose=False
                )
        except aiohttp.ServerDisconnectedError as exc:
            self._refused_until = time.monotonic() + REFUSED_PAUSE_SECONDS
            raise AuthenticationError(M("The server refused the RCON password.")) from exc
        except aiohttp.WSServerHandshakeError as exc:
            raise ProtocolError(M("The server's RCON port does not speak WebRcon.")) from exc
        except (aiohttp.ClientConnectionError, TimeoutError, OSError) as exc:
            raise ServerUnreachableError(
                M("Nothing accepts RCON connections on that port.")
            ) from exc
        except aiohttp.ClientError as exc:
            raise ProtocolError(M("The server's RCON port does not speak WebRcon.")) from exc

    async def execute(self, command: str) -> str:
        """Run a console command and return what the server answered to it.

        Raises ``NoAnswerError`` if that was nothing. Callers that build ``command`` from parts
        must validate the parts; this method only rejects what cannot be one command.
        """
        if (
            not command.strip()
            or len(command) > MAX_COMMAND_LENGTH
            or any(ch in command for ch in "\r\n\x00")
        ):
            raise CommandRejectedError(
                M("The command is empty, too long or contains a line break.")
            )
        if time.monotonic() < self._refused_until:
            raise AuthenticationError(
                M("The server refused the RCON password. Edit the server to enter another one.")
            )
        if self._socket is not None and (
            self._socket.closed or time.monotonic() - self._last_used > IDLE_RECONNECT_SECONDS
        ):
            await self.close()
        kept = self._socket is not None
        try:
            if not kept:
                await self._connect()
            try:
                answers = await self._exchange(command)
            except _ClosedError as closed:
                if not kept or closed.answered:
                    raise
                # The kept connection was closed in the meantime: try a fresh one.
                await self.close()
                await self._connect()
                answers = await self._exchange(command)
        except TimeoutError as exc:
            await self.close()
            raise ServerUnreachableError(M("The server stopped answering over RCON.")) from exc
        except (_ClosedError, aiohttp.ClientError, OSError) as exc:
            await self.close()
            raise ServerUnreachableError(
                M("The RCON connection was closed by the server.")
            ) from exc
        except BaseException:
            await self.close()
            raise
        self._last_used = time.monotonic()
        if not answers:
            raise NoAnswerError(
                M("The server did not answer this command. It probably does not know it.")
            )
        return "\n".join(text for text in answers if text)

    async def _exchange(self, command: str) -> list[str]:
        command_id, marker_id = next(self._ids), next(self._ids)
        answers: list[str] = []
        size = 0
        answered = False
        async with asyncio.timeout(self._seconds):
            await self._send(command_id, command)
            await self._send(marker_id, MARKER)
            for _ in range(MAX_MESSAGES):
                assert self._socket is not None  # noqa: S101 - _connect() succeeded
                message = await self._socket.receive()
                if message.type is aiohttp.WSMsgType.ERROR:
                    raise ProtocolError(M("The server sent a malformed RCON answer."))
                if message.type is not aiohttp.WSMsgType.TEXT:
                    raise _ClosedError(answered=answered)
                size += len(message.data)
                if size > MAX_EXCHANGE_CHARACTERS:
                    break
                number, text = _parse(message.data)
                if number == marker_id:
                    return answers
                if number == command_id:
                    answered = True
                    answers.append(text)
        raise ProtocolError(M("The server's answer is too long."))

    async def _send(self, number: int, command: str) -> None:
        assert self._socket is not None  # noqa: S101 - _connect() succeeded
        try:
            await self._socket.send_str(
                json.dumps({"Identifier": number, "Message": command, "Name": "LANPilot"})
            )
        except ConnectionError as exc:  # also aiohttp's ClientConnectionResetError
            raise _ClosedError(answered=False) from exc


def _only_once() -> aiohttp.ClientMiddlewareType:
    """aiohttp repeats a request whose connection was closed without an answer, and to the server
    that is a second wrong password."""
    tried = False

    async def middleware(
        request: aiohttp.ClientRequest, handler: aiohttp.ClientHandlerType
    ) -> aiohttp.ClientResponse:
        nonlocal tried
        if tried:
            raise aiohttp.ServerDisconnectedError
        tried = True
        return await handler(request)

    return middleware


class _ClosedError(Exception):
    def __init__(self, *, answered: bool) -> None:
        super().__init__("closed")
        self.answered = answered


def _parse(data: str) -> tuple[int, str]:
    try:
        message = json.loads(data)
        number, text = message["Identifier"], message["Message"]
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise ProtocolError(M("The server sent a malformed RCON answer.")) from exc
    if not isinstance(number, int) or not isinstance(text, str | None):
        raise ProtocolError(M("The server sent a malformed RCON answer."))
    return number, text or ""
