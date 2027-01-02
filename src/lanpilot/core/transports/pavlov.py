"""The remote console of Pavlov VR (TCP, set up in RconSettings.txt).

Measured on the server of December 2026, byte for byte in docs/protocols/unreal4.md. What to know:

* The server asks with ``Password: ``; the answer is the MD5 of the password as 32 lower-case hex
  digits, without a line break. It says ``Authenticated=1`` or ``Authenticated=0`` and, for the
  latter, closes the connection.
* A command is one line. The answer is one JSON object, ended by a line break of two characters
  (CR LF) that its text does not contain otherwise. Every 30 seconds the server sends an empty line
  of its own accord.
* A command the server does not know has no answer.
* While a map loads the answer comes late: up to nine seconds were measured.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import time

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

QUESTION = b"Password: "
ACCEPTED, REFUSED = b"Authenticated=1", b"Authenticated=0"
END = b"\r\n"
# The game's maker asks for a pause between commands; without one some were lost.
PAUSE_SECONDS = 0.1
IDLE_RECONNECT_SECONDS = 60.0
MAX_COMMAND_LENGTH = 1000
MAX_ANSWER_BYTES = 1024 * 1024


class NoAnswerError(CommandRejectedError):
    """The server did not answer the command, but the one after it."""


class _ClosedError(Exception):
    pass


class PavlovRcon:
    """One connection to one server, opened on first use and kept. Not safe for concurrent use;
    LANPilot calls an adapter from one task at a time."""

    def __init__(self, host: str, port: int, password: str, *, seconds: float = 14.0) -> None:
        self._address = (host, port)
        self._password = password
        self._seconds = seconds
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._last_used = 0.0
        self._refused = False

    async def close(self) -> None:
        writer, self._reader, self._writer = self._writer, None, None
        if writer is not None:
            writer.close()
            with contextlib.suppress(OSError, TimeoutError):
                async with asyncio.timeout(1.0):
                    await writer.wait_closed()

    async def execute(self, command: str) -> dict[str, object]:
        """Run a command and return its answer.

        Callers that build ``command`` from parts must validate the parts; this method only
        rejects what cannot be one command.
        """
        return _parse(await self.raw(command))

    async def raw(self, command: str, *, seconds: float | None = None) -> str:
        """The answer as text. ``seconds``: how long to wait for a command that may be unknown."""
        if (
            not command.strip()
            or len(command) > MAX_COMMAND_LENGTH
            or any(ch in command for ch in "\r\n\x00")
        ):
            raise CommandRejectedError(
                M("The command is empty, too long or contains a line break.")
            )
        if self._writer is not None and time.monotonic() - self._last_used > IDLE_RECONNECT_SECONDS:
            await self.close()
        kept = self._writer is not None
        try:
            if not kept:
                await self._connect()
            try:
                answer = await self._exchange(command, seconds or self._seconds)
            except _ClosedError:
                if not kept:
                    raise
                # The kept connection was closed in the meantime: try a fresh one.
                await self.close()
                await self._connect()
                answer = await self._exchange(command, seconds or self._seconds)
        except TimeoutError as exc:
            await self.close()
            if seconds is not None:
                raise NoAnswerError(
                    M("The server did not answer this command. It probably does not know it.")
                ) from exc
            raise ServerUnreachableError(M("The server stopped answering over RCON.")) from exc
        except (_ClosedError, OSError) as exc:
            await self.close()
            raise ServerUnreachableError(
                M("The RCON connection was closed by the server.")
            ) from exc
        except BaseException:
            await self.close()
            raise
        self._last_used = time.monotonic()
        return answer.decode("utf-8", errors="replace").strip()

    async def _connect(self) -> None:
        if self._refused:
            # Never sent again: many servers ban addresses that keep trying.
            raise AuthenticationError(
                M("The server refused the RCON password. Edit the server to enter another one.")
            )
        try:
            async with asyncio.timeout(self._seconds):
                self._reader, self._writer = await asyncio.open_connection(
                    *self._address, limit=MAX_ANSWER_BYTES
                )
        except (OSError, TimeoutError) as exc:
            raise ServerUnreachableError(
                M("Nothing accepts RCON connections on that port.")
            ) from exc
        async with asyncio.timeout(self._seconds):
            await self._read_until(QUESTION)
            # What the protocol asks for. It protects nothing: whoever sees it can log in with it.
            digest = hashlib.md5(self._password.encode(), usedforsecurity=False)
            await self._send(digest.hexdigest().encode())
            answer = (await self._read_until(END)).strip()
        if answer == REFUSED:
            self._refused = True
            raise AuthenticationError(M("The server refused the RCON password."))
        if answer != ACCEPTED:
            raise ProtocolError(M("The server sent a malformed RCON answer."))

    async def _exchange(self, command: str, seconds: float) -> bytes:
        await asyncio.sleep(max(0.0, self._last_used + PAUSE_SECONDS - time.monotonic()))
        async with asyncio.timeout(seconds):
            await self._send(command.encode() + b"\n")
            while (answer := await self._read_until(END)) == END:
                pass  # the server's sign of life
            return answer

    async def _send(self, data: bytes) -> None:
        assert self._writer is not None  # noqa: S101 - _connect() succeeded
        try:
            self._writer.write(data)
            await self._writer.drain()
        except ConnectionError as exc:
            raise _ClosedError from exc

    async def _read_until(self, end: bytes) -> bytes:
        assert self._reader is not None  # noqa: S101 - _connect() succeeded
        try:
            return await self._reader.readuntil(end)
        except (asyncio.IncompleteReadError, ConnectionError) as exc:
            raise _ClosedError from exc
        except asyncio.LimitOverrunError as exc:
            raise ProtocolError(M("The server's answer is too long.")) from exc


def _parse(text: str) -> dict[str, object]:
    try:
        answer = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ProtocolError(M("The server sent a malformed RCON answer.")) from exc
    if not isinstance(answer, dict):
        raise ProtocolError(M("The server sent a malformed RCON answer."))
    return answer
