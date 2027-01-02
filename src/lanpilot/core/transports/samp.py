"""The query protocol of San Andreas Multiplayer and open.mp, which also carries RCON (UDP).

Measured packet by packet in docs/protocols/sanandreas.md. What to know:

* A question is ``SAMP``, the server's address and port, and a letter. The servers do not read the
  address; zeros do as well. The answer repeats the question.
* An RCON command gets a packet for every line it prints, and **nothing at all if it prints
  nothing** or does not exist. There is no end mark either, so every command is followed by a
  ``p`` packet, which the server sends back behind the last line.
* The password travels in clear text with every command. A wrong one is answered with a sentence.
* The server writes everything it prints into its log as well, settings with their values.
* SA-MP is silent for twelve seconds while it changes the game mode; open.mp goes on answering.
"""

from __future__ import annotations

import asyncio
import os
import struct
from dataclasses import dataclass

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

HEADER = b"SAMP" + bytes(6)
INFO = b"i"
RULES = b"r"
CLIENTS = b"c"
PING = b"p"
RCON = b"x"
#: What the game's clients in Western Europe write in.
ENCODING = "cp1252"
WRONG_PASSWORD = "Invalid RCON password."  # noqa: S105 - what the server says
#: SA-MP cuts off what is longer.
MAX_COMMAND_BYTES = 250
MAX_LINES = 5000
TRIES = 3
SHORT = struct.Struct("<H")
LONG = struct.Struct("<I")


@dataclass(frozen=True)
class Info:
    name: str
    mode: str  # a title the running game mode gives itself
    players: int  # without bots
    places: int  # without those that bots take
    password: bool


class _Reader:
    """Numbers and texts one after the other; what is missing ends in ``ProtocolError``."""

    def __init__(self, data: bytes) -> None:
        self._data = data

    def take(self, length: int) -> bytes:
        if length > len(self._data):
            raise ProtocolError(M("The server's status answer could not be read."))
        part, self._data = self._data[:length], self._data[length:]
        return part

    def byte(self) -> int:
        return self.take(1)[0]

    def short(self) -> int:
        return int.from_bytes(self.take(2), "little")

    def long(self) -> int:
        return int.from_bytes(self.take(4), "little")

    def text(self, length: int) -> str:
        return self.take(length).decode(ENCODING, errors="replace")


def parse_info(body: bytes) -> Info:
    """What follows the letter ``i``."""
    data = _Reader(body)
    password, players, places = data.byte() != 0, data.short(), data.short()
    name, mode = data.text(data.long()), data.text(data.long())
    return Info(name, mode, players, places, password)


def parse_rules(body: bytes) -> dict[str, str]:
    data = _Reader(body)
    rules = {}
    for _ in range(data.short()):
        name = data.text(data.byte())
        rules[name] = data.text(data.byte())
    return rules


def parse_clients(body: bytes) -> dict[str, int]:
    """Name and score of the people on the server; bots are not in this list."""
    data = _Reader(body)
    clients = {}
    for _ in range(data.short()):
        name = data.text(data.byte())
        score = data.long()
        clients[name] = score - (1 << 32) if score >> 31 else score
    return clients


class _Answers(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    def datagram_received(self, data: bytes, addr: object) -> None:
        if data.startswith(b"SAMP") and len(data) > len(HEADER):
            self.queue.put_nowait(data[len(HEADER) :])

    def error_received(self, exc: Exception) -> None:
        self.queue.put_nowait(None)  # nothing listens on the port


class SampServer:
    """Questions and commands to one server; every call uses a socket of its own."""

    def __init__(self, host: str, port: int, password: str, *, seconds: float = 1.0) -> None:
        self._address = (host, port)
        self._password = password
        self._seconds = seconds  # until the answer to one packet
        self._refused = False

    async def info(self) -> Info:
        body = await self._question(INFO)
        if body is None:
            raise ServerUnreachableError(
                M(
                    "The server does not answer. It is silent for some seconds while it changes the"
                    " game mode, and always with query 0 in server.cfg."
                )
            )
        return parse_info(body)

    async def rules(self) -> dict[str, str]:
        body = await self._question(RULES)
        return {} if body is None else parse_rules(body)

    async def clients(self) -> dict[str, int] | None:
        """``None`` if the server does not tell, as with more than a hundred players."""
        body = await self._question(CLIENTS, tries=1)
        return None if body is None else parse_clients(body)

    async def answers(self, seconds: float) -> bool:
        """Whether the server answers a single question within this time."""
        return await self._question(INFO, tries=1, seconds=seconds) is not None

    async def execute(self, *commands: str) -> list[str]:
        """Run commands and return the lines they print, all in one list.

        Callers that build a command from parts must validate the parts.
        """
        if self._refused:
            raise AuthenticationError(
                M("The server refused the RCON password. Edit the server to enter another one.")
            )
        packets = [self._packet(command) for command in commands]
        answers, transport = await self._open()
        mark = PING + os.urandom(4)
        lines: list[str] = []
        try:
            for packet in packets:
                transport.sendto(packet)
            for _ in range(TRIES):
                # Only the mark is repeated: a command must not run twice.
                transport.sendto(HEADER + mark)
                if await self._collect(answers, mark, lines):
                    break
            else:
                raise ServerUnreachableError(
                    M(
                        "The server does not answer. It is silent for some seconds while it "
                        "changes the game mode, and always with query 0 in server.cfg."
                    )
                )
        finally:
            transport.close()
        if WRONG_PASSWORD in lines:
            self._refused = True  # do not try again with every poll
            raise AuthenticationError(M("The server refused the RCON password."))
        # Some commands end their output with an empty line.
        while lines and not lines[-1]:
            lines.pop()
        return lines

    async def _collect(self, answers: _Answers, mark: bytes, lines: list[str]) -> bool:
        """Gather printed lines until the mark comes; ``False`` if it does not."""
        while True:
            try:
                async with asyncio.timeout(self._seconds):
                    body = await answers.queue.get()
            except TimeoutError:
                return False
            if body is None:
                raise ServerUnreachableError(M("Nothing answers on the server's port."))
            if body == mark:
                return True
            if body.startswith(RCON) and len(lines) < MAX_LINES:
                data = _Reader(body[1:])
                lines.append(data.text(data.short()))

    async def _question(
        self, letter: bytes, *, tries: int = TRIES, seconds: float | None = None
    ) -> bytes | None:
        answers, transport = await self._open()
        try:
            for _ in range(tries):
                transport.sendto(HEADER + letter)
                try:
                    async with asyncio.timeout(seconds or self._seconds):
                        while (body := await answers.queue.get()) is not None:
                            if body.startswith(letter):
                                return body[1:]
                except TimeoutError:
                    continue
                raise ServerUnreachableError(M("Nothing answers on the server's port."))
        finally:
            transport.close()
        return None

    async def _open(self) -> tuple[_Answers, asyncio.DatagramTransport]:
        loop = asyncio.get_running_loop()
        try:
            transport, answers = await loop.create_datagram_endpoint(
                _Answers, remote_addr=self._address
            )
        except OSError as exc:
            raise ServerUnreachableError(M("The server's address cannot be reached.")) from exc
        return answers, transport

    def _packet(self, command: str) -> bytes:
        text = command.strip()
        if not text or not text.isprintable():
            raise CommandRejectedError(M("This cannot be sent to the server as one command."))
        data = text.encode(ENCODING, errors="replace")
        if len(data) > MAX_COMMAND_BYTES:
            raise CommandRejectedError(M("The command is too long for the game's protocol."))
        password = self._password.encode(ENCODING, errors="replace")
        return b"".join(
            (HEADER, RCON, SHORT.pack(len(password)), password, SHORT.pack(len(data)), data)
        )
