"""The service port of The Front (TCP, ``-ShutDownServicePort`` or ``-OperationAddr``).

Not documented by the game's maker; found in the server's program and measured on version 1.5.10,
described in docs/protocols/survival.md. What to know:

* Lines of text without a login. Every answer ends with an empty line (CR LF CR LF), the greeting
  included. Some commands have no answer.
* **The server talks to one connection at a time**, the others wait without a greeting. So LANPilot
  opens one for every command and closes it at once.
* An empty line makes the server hang up, and a long one leaves the port dead until the server is
  started again. This client only sends short lines of printable ASCII.
"""

from __future__ import annotations

import asyncio
import contextlib

from lanpilot.core.adapters import CommandRejectedError, ProtocolError, ServerUnreachableError
from lanpilot.i18n import M

GREETING = "Welcome to server"
END = b"\r\n\r\n"
# A command of the engine that does not exist: the server repeats it, behind every answer before.
MARKER, MARKER_ANSWER = "exec lanpilot-end", "lanpilot-end  failed!"
MAX_COMMAND_LENGTH = 200
MAX_ANSWER_BYTES = 256 * 1024


class FrontConsole:
    """The service port of one server. Holds no connection."""

    def __init__(self, host: str, port: int, *, seconds: float = 12.0) -> None:
        self._address = (host, port)
        self._seconds = seconds

    async def execute(self, command: str) -> str:
        """Run a command and return its answer, "" if it has none.

        Callers that build ``command`` from parts must validate the parts; this method only
        rejects what cannot be one command.
        """
        return await self._exchange(command, last=False)

    async def finish(self, command: str) -> None:
        """Run a command that ends the server, and wait until the connection closes."""
        await self._exchange(command, last=True)

    async def _exchange(self, command: str, *, last: bool) -> str:
        text = command.strip()
        if (
            not text
            or len(text) > MAX_COMMAND_LENGTH
            or not (text.isascii() and text.isprintable())
        ):
            raise CommandRejectedError(
                M(
                    "This server takes only commands of up to {count} letters, digits and signs "
                    "of the English alphabet.",
                    count=MAX_COMMAND_LENGTH,
                )
            )
        try:
            async with asyncio.timeout(self._seconds):
                reader, writer = await asyncio.open_connection(
                    *self._address, limit=MAX_ANSWER_BYTES
                )
        except (OSError, TimeoutError) as exc:
            raise ServerUnreachableError(M("Nothing answers on the server's port.")) from exc
        try:
            try:
                async with asyncio.timeout(self._seconds):
                    greeting = await self._answer(reader)
            except TimeoutError as exc:
                raise ServerUnreachableError(
                    M(
                        "The server accepts the connection, but says nothing. It serves one "
                        "connection at a time, so another program may be holding it."
                    )
                ) from exc
            async with asyncio.timeout(self._seconds):
                if greeting != GREETING:
                    raise ProtocolError(M("The server sent a malformed answer."))
                lines = text if last else f"{text}\n{MARKER}"
                writer.write(f"{lines}\n".encode())
                await writer.drain()
                if last:
                    with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
                        while True:
                            await self._answer(reader)
                answers: list[str] = []
                while not last and (answer := await self._answer(reader)) != MARKER_ANSWER:
                    answers.append(answer)
                    if sum(map(len, answers)) > MAX_ANSWER_BYTES:
                        raise ProtocolError(M("The server's answer is too long."))
                return "\n".join(answers)
        except (OSError, asyncio.IncompleteReadError) as exc:  # a TimeoutError is an OSError
            raise ServerUnreachableError(M("The server stopped answering.")) from exc
        finally:
            writer.close()
            with contextlib.suppress(OSError, TimeoutError):
                async with asyncio.timeout(1.0):
                    await writer.wait_closed()

    @staticmethod
    async def _answer(reader: asyncio.StreamReader) -> str:
        try:
            data = await reader.readuntil(END)
        except asyncio.LimitOverrunError as exc:
            raise ProtocolError(M("The server's answer is too long.")) from exc
        return data.removesuffix(END).decode("utf-8", errors="replace")
