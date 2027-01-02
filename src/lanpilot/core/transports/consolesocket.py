"""The console socket of HYPERCHARGE: Unboxed (TCP, ``-UseConsoleSocket``).

Not documented beyond its existence; measured on version 4.26.2-0 (Unreal Engine 4), described in
docs/protocols/hypercharge.md. What to know:

* **There is no login.** Whoever reaches the port controls the server.
* What arrives in one piece is one command, whatever line ends it contains, and the server looks
  once per frame: 20 times per second, 5 times while nobody plays. Two commands in quick succession
  become one. So this client sends the next one only after an answer.
* The answers are what the server logs while it carries out a command, as JSON, each followed by a
  NUL: ``{"D": text, "C": category, "V": verbosity}``. Every connection gets those of all others.
* There is no end of an answer, and many commands have none. ``getall`` with the name of a class
  that does not exist is always answered with that name, which marks the end.
* One answer line is sent per frame, so long lists take long, and hold up everybody else.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass
from types import TracebackType
from typing import Self

from lanpilot.core.adapters import CommandRejectedError, ProtocolError, ServerUnreachableError
from lanpilot.i18n import M

MAX_COMMAND_LENGTH = 1000
MAX_LINE_BYTES = 64 * 1024
MAX_LINES = 2000
MAX_ANSWER_LENGTH = 256 * 1024
MARK = "LANPilotEnd"
UNKNOWN_CLASS = "Unrecognized class "
# A mark that was sent too soon is lost, because the server took it for a part of the command.
MARK_AGAIN_SECONDS = 1.0
# Longer than a frame of an empty server.
FRAME_SECONDS = 0.5
# How long the value of an object that should be there may take.
VALUE_SECONDS = 1.5
# The category of what commands print. Lines about the game have another one.
PRINTED = "None"

# ``0) UBGameState /Game/Maps/Garden/Garden.Garden:PersistentLevel.UBGameState_214.MatchState = X``
VALUE = re.compile(
    r"\d{1,6}\) (?P<kind>\w{1,100}) (?P<path>[\w/.:]{1,400})\.(?P<name>\w{1,100}) = (?P<value>.*)",
    re.DOTALL,
)


@dataclass(frozen=True, slots=True)
class Value:
    """One line of ``getall``: a property of one object."""

    kind: str
    path: str
    value: str


class ConsoleSocket:
    """One connection, for a few commands behind each other::

    async with ConsoleSocket(host, port) as console:
        lines = await console.execute("…")
    """

    def __init__(self, host: str, port: int, *, seconds: float = 14.0) -> None:
        self._address = (host, port)
        self._seconds = seconds
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None

    async def __aenter__(self) -> Self:
        try:
            async with asyncio.timeout(self._seconds):
                self._reader, self._writer = await asyncio.open_connection(
                    *self._address, limit=MAX_LINE_BYTES
                )
        except (OSError, UnicodeError) as exc:  # a TimeoutError is an OSError
            raise ServerUnreachableError(M("Nothing answers on the server's port.")) from exc
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if self._writer is not None:
            self._writer.close()
            with contextlib.suppress(OSError, TimeoutError):
                async with asyncio.timeout(1.0):
                    await self._writer.wait_closed()

    async def execute(self, command: str) -> list[str]:
        """Carry out a command and return what it printed.

        Callers that build ``command`` from parts must validate the parts; this method only
        rejects what cannot be one command.
        """
        self._check(command)
        async with self._limit():
            await self._until_mark([])  # what came before belongs to somebody else
            await self._send(command)
            await asyncio.sleep(FRAME_SECONDS)
            lines: list[tuple[str, str]] = []
            await self._until_mark(lines)
        return [text for _, text in lines]

    async def last(self, command: str) -> None:
        """Carry out a command that ends the server, and wait until the connection closes."""
        self._check(command)
        with contextlib.suppress(ServerUnreachableError):
            async with self._limit():
                await self._send(command)
                while True:
                    await self._line()

    async def value(self, class_name: str, name: str) -> Value | None:
        """The property of the one object there is of a class."""
        found = await self.values(class_name, name, expected=1)
        return found[0] if found else None

    async def values(self, class_name: str, name: str, *, expected: int = 0) -> list[Value]:
        """The property ``name`` of all objects of a class; empty if there are none.

        With ``expected`` it does not wait for more than that many, which is quicker.
        """
        found: dict[str, Value] = {}
        async with self._limit():
            await self._send(f"getall {class_name} {name}")
            waiting = VALUE_SECONDS if expected else FRAME_SECONDS
            with contextlib.suppress(TimeoutError):
                while len(found) < max(1, expected):
                    self._note(found, name, [await asyncio.wait_for(self._line(), waiting)])
            if not expected or len(found) < expected:
                lines: list[tuple[str, str]] = []
                await self._until_mark(lines)
                self._note(found, name, lines)
        return list(found.values())

    @staticmethod
    def _note(found: dict[str, Value], name: str, lines: list[tuple[str, str]]) -> None:
        for category, text in lines:
            match = VALUE.fullmatch(text) if category == PRINTED else None
            if match and match["name"] == name:
                found[match["path"]] = Value(match["kind"], match["path"], match["value"])

    # --- the connection --------------------------------------------------------------------

    @staticmethod
    def _check(command: str) -> None:
        if (
            not command.strip()
            or len(command) > MAX_COMMAND_LENGTH
            or not (command.isascii() and command.isprintable())
        ):
            raise CommandRejectedError(
                M(
                    "This server takes only commands of up to {count} letters, digits and signs "
                    "of the English alphabet.",
                    count=MAX_COMMAND_LENGTH,
                )
            )

    @contextlib.asynccontextmanager
    async def _limit(self) -> AsyncIterator[None]:
        try:
            async with asyncio.timeout(self._seconds):
                yield
        except (OSError, asyncio.IncompleteReadError) as exc:  # a TimeoutError is an OSError
            raise ServerUnreachableError(M("The server stopped answering.")) from exc

    async def _send(self, command: str) -> None:
        assert self._writer is not None  # noqa: S101 - only used inside "async with"
        self._writer.write(command.encode("ascii"))
        await self._writer.drain()

    async def _until_mark(self, lines: list[tuple[str, str]]) -> None:
        """Mark the end of what was asked so far, and collect everything up to there."""
        mark = MARK + secrets.token_hex(6)
        size = 0
        while True:
            await self._send(f"getall {mark}")
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(MARK_AGAIN_SECONDS):
                    while (line := await self._line())[1] != UNKNOWN_CLASS + mark:
                        if line[1].startswith(UNKNOWN_CLASS + MARK):
                            continue  # of another connection, or sent twice
                        lines.append(line)
                        size += len(line[1])
                        if len(lines) > MAX_LINES or size > MAX_ANSWER_LENGTH:
                            raise ProtocolError(M("The server's answer is too long."))
                    return

    async def _line(self) -> tuple[str, str]:
        """Category and text of the next line."""
        assert self._reader is not None  # noqa: S101 - only used inside "async with"
        try:
            data = json.loads((await self._reader.readuntil(b"\0"))[:-1].decode("utf-8", "replace"))
            return str(data["C"]), str(data["D"])
        except asyncio.LimitOverrunError as exc:
            raise ProtocolError(M("The server's answer is too long.")) from exc
        except (ValueError, KeyError, TypeError, RecursionError) as exc:
            raise ProtocolError(M("The server sent a malformed answer.")) from exc
