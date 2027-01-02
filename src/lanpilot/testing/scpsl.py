"""Simulator of the query port of a SCP: Secret Laboratory server, the way the measured server
answered (docs/games/scpsl.md).

    async with ScpslSimulator(password="secret-query") as server:
        adapter = ScpslAdapter(ScpslConnection(host="127.0.0.1", port=server.port,
            password="secret-query"))

It hangs up on messages with a wrong clock or number, tells about a wrong password in clear text
without a length, and goes away while it restarts. ``news`` are lines of the console that come
before every answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import struct
import time
from dataclasses import dataclass
from types import TracebackType
from typing import Self

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from lanpilot.core.transports.scpsl import (
    ACCEPTED,
    ADMIN,
    ADMIN_REFUSED,
    CONSOLE,
    FULL,
    GREETING,
    HEAD,
    LOGIN,
    NOTICE,
    WRONG_PASSWORD,
    key_of,
    seal,
    unseal,
)

LOOPBACK = "127.0.0.1"
CLOCK_TOLERANCE = 120


@dataclass
class Inmate:
    name: str
    user_id: str = "76561190000000000@steam"


class ScpslSimulator:
    def __init__(
        self,
        *,
        password: str = "secret-query",  # noqa: S107 - default of a test double
        clock_off: int = 0,
    ) -> None:
        self.port = 0
        self.clock_off = clock_off
        self.name = "<color=red>LAN</color> party"
        self.max_players = 20
        self.whitelist = False
        self.round_time: str | None = None
        self.players: dict[int, Inmate] = {}
        self.dummies = 0
        self.news: list[str] = []
        self.commands: list[str] = []
        self.messages: list[str] = []
        self.bans: list[tuple[str, str, str]] = []
        self.rounds = 0
        self.starts = 0
        self.logins = 0
        self.refused = 0
        self.full = False
        #: Commands the query has no permission for.
        self.forbidden: set[str] = set()
        #: Sent instead of the greeting.
        self.garbage: bytes | None = None
        #: The next answers carry the number of the one before.
        self.repeats_numbers = False
        self._cipher = AESGCM(key_of(password))
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._client, LOOPBACK, 0)
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if self._server is not None:
            self._server.close()
        self.hang_up()

    def hang_up(self) -> None:
        for writer in list(self._writers):
            writer.close()

    @property
    def clock(self) -> int:
        return int(time.time()) + self.clock_off

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        try:
            await self._talk(reader, writer)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self._writers.discard(writer)
            with contextlib.suppress(ConnectionError):
                writer.close()

    async def _talk(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.garbage is not None or self.full:
            writer.write(FULL if self.garbage is None else self.garbage)
            return
        challenge = secrets.token_bytes(24)
        greeting = GREETING.pack(4096, self.clock, challenge, 10000)
        writer.write(struct.pack(">H", len(greeting)) + greeting)
        sent = received = 0
        inside = False

        async def message() -> bytes | None:
            (size,) = struct.unpack(">H", await reader.readexactly(2))
            try:
                return unseal(self._cipher, await reader.readexactly(size))
            except InvalidTag:
                self.refused += 1
                writer.write(WRONG_PASSWORD)
                return None

        def tell(kind: int, text: str) -> None:
            nonlocal sent
            sent += 0 if self.repeats_numbers and sent else 1
            data = HEAD.pack(sent, self.clock, kind) + text.encode()
            writer.write(seal(self._cipher, data))

        while (data := await message()) is not None:
            if not inside:
                _most, clock, answered, _flags = LOGIN.unpack_from(data)
                if answered != challenge or abs(clock - self.clock) > CLOCK_TOLERANCE:
                    return
                inside = True
                self.logins += 1
                tell(NOTICE, ACCEPTED)
                continue
            number, clock, _kind = HEAD.unpack_from(data)
            if number != received + 1 or abs(clock - self.clock) > CLOCK_TOLERANCE:
                tell(NOTICE, "Message failed validation!")
                return
            received = number
            command = data[HEAD.size :].decode()
            if not command.startswith("help lanpilot"):
                self.commands.append(command)
                for line in self.news:
                    tell(CONSOLE, line)
            for kind, text in self.answer(command):
                tell(kind, text)
            await writer.drain()
            if command == "/softrestart":
                return

    # --- commands --------------------------------------------------------------------------

    def answer(self, command: str) -> list[tuple[int, str]]:
        name, _, rest = command.partition(" ")
        if not name.startswith("/"):
            return [(CONSOLE, text) for text in self._console(name, rest)]
        if name in self.forbidden:
            good, text = False, "You don't have permissions to execute this command."
        else:
            good, text = self._admin(name[1:], rest)
            if text == "Unknown command!":
                name = "/system"
        return [(ADMIN if good else ADMIN_REFUSED, f"{name[1:].upper()}#{text}")]

    def _console(self, name: str, rest: str) -> list[str]:
        if name == "help" and rest:
            return [f"Help for {rest} isn't available!"]
        if name == "help":
            return [
                "Command list:\nplayers - Displays a list of all players. - Aliases: pl, list\n"
                "idle - Controls server idle mode - Aliases: i\nquit - Quit the game."
            ]
        if name == "hello":
            return ["Hello <i>World</i>!"]
        return []  # some commands have no answer

    def _admin(self, name: str, rest: str) -> tuple[bool, str]:
        words = rest.split()
        match name:
            case "srvcfg":
                return True, (
                    f"Extended server configuration:\nServer name: {self.name}\nServer IP: auto\n"
                    f"Current Server IP: 192.0.2.1\nServer port: 7777\n"
                    f"Server max players: {self.max_players}\nOnline mode: True\n"
                    f"Whitelist: {self.whitelist}\nMap seed: -1\n"
                )
            case "players":
                count = len(self.players) + self.dummies
                return True, f"<color=cyan>List of players ({count}):</color>\n" + "".join(
                    f"- {person.name}: {person.user_id} [{number}]\n"
                    for number, person in self.players.items()
                )
            case "roundtime":
                if self.round_time is None:
                    return False, "The round has not started yet!"
                return True, f"Round time: {self.round_time}"
            case "help":
                return True, (
                    "Command list:\nplayers - Displays a list of all players. - Aliases: pl, list\n"
                    "ban - Bans a player.\nquit - Quit the game. - Aliases: exit, stop"
                )
            case "ban":
                return self._ban(words)
            case "broadcast":
                if len(words) < 3 or words[1] != "Normal":
                    return False, "To execute this command provide at least 2 arguments!"
                self.messages.append(rest.split(" ", 2)[2])
                return True, "Global broadcast sent."
            case "roundrestart":
                self.rounds += 1
                self.round_time = None
                return True, "Round restart forced."
            case "softrestart":
                self.starts += 1
                return True, "Server will softly restart in a couple of seconds."
            case _:
                return False, "Unknown command!"

    def _ban(self, words: list[str]) -> tuple[bool, str]:
        if len(words) < 3:
            return False, "To execute this command provide at least 2 arguments!"
        person = self.players.pop(int(words[0]), None)
        if person is not None:
            self.bans.append((person.name, words[1], " ".join(words[2:])))
        kicked = words[1] == "0"
        number = int(person is not None)
        plural = "" if number == 1 else "s"
        return True, f"Done! {'Kicked' if kicked else 'Banned'} {number} player{plural}!"
