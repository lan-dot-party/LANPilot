"""Simulator of a Colony Survival server, the way the measured one behaved
(docs/games/survival.md, docs/protocols/colonysurvival.md).

    async with ColonySurvivalSimulator(password="secret") as server:
        adapter = ColonySurvivalAdapter(ColonySurvivalConnection(host="127.0.0.1",
            port=server.port, rcon_password="secret"))

It logs every chat message and every command it knows to everybody who is logged in, never answers
a command, hangs up on who asks before the login, and is there again at once after it was ended.
Announcements are not sent by themselves: :meth:`announcement` makes one and :meth:`announce` sends
it to the local machine.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import struct
from types import TracebackType
from typing import Self

from lanpilot.core.transports.colonysurvival import ANNOUNCE_HEAD, ANNOUNCE_PORT

LOOPBACK = "127.0.0.1"
STAMP = "[2027-01-01_12-28-46][{}]:"
KNOWN = ("/save", "/backup", "/blacklist", "/whitelist", "/time", "/worldseed", "/tps")


def variable(value: int) -> bytes:
    out = b""
    while value > 0x7F:
        out += bytes((value & 0x7F | 0x80,))
        value >>= 7
    return out + bytes((value,))


def text(value: str) -> bytes:
    raw = value.encode()
    return variable(len(raw)) + raw


def stored_block(data: bytes) -> bytes:
    """An LZ4 block that copies nothing."""
    size = len(data)
    if size < 15:
        return bytes((size << 4,)) + data
    rest = size - 15
    return b"\xf0" + b"\xff" * (rest // 255) + bytes((rest % 255,)) + data


class ColonySurvivalSimulator:
    def __init__(self, *, password: str = "secret") -> None:  # noqa: S107 - a test double
        self.password = password
        self.port = 0
        self.name = "Colony simulator"
        self.players: list[str] = []
        self.banned: list[str] = []
        self.chat: list[str] = []
        self.commands: list[str] = []
        #: Logged before every answer, as if something happened just then.
        self.news: list[str] = []
        self.logins = 0
        self.refused = 0
        self.stops = 0
        #: Reads and does not answer any more.
        self.deaf = False
        #: Sent instead of every answer.
        self.garbage: bytes | None = None
        self._server: asyncio.Server | None = None
        self._inside: dict[asyncio.StreamWriter, bool] = {}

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
        for writer in list(self._inside):
            writer.close()

    # --- announcement ----------------------------------------------------------------------

    def announcement(self, block: bytes | None = None) -> bytes:
        inner = struct.pack("<H", self.port) + bytes((0, 18, 0, 11)) + bytes(8) + text(self.name)
        inner += bytes((len(self.players), 8, 1, 0)) + struct.pack("<I", 1) + text("25d4dda1")
        inner += struct.pack("<II", 3, 0)
        packed = stored_block(inner) if block is None else block
        rest = socket.inet_aton(LOOPBACK) + variable(len(packed)) + packed + b"\x00"
        return ANNOUNCE_HEAD + struct.pack("<I", len(rest)) + rest

    def announce(self, data: bytes | None = None) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind((LOOPBACK, 0))
            sock.sendto(data or self.announcement(), (LOOPBACK, ANNOUNCE_PORT))

    # --- RCON ------------------------------------------------------------------------------

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._inside[writer] = False
        try:
            while True:
                size = struct.unpack("<i", await reader.readexactly(4))[0]
                body = await reader.readexactly(size)
                if body[0] != 35 or self.deaf:
                    continue
                if not self._handle(writer, struct.unpack_from("<i", body, 1)[0], body[5:]):
                    break
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            del self._inside[writer]
            with contextlib.suppress(ConnectionError):
                writer.close()

    def _handle(self, writer: asyncio.StreamWriter, kind: int, rest: bytes) -> bool:
        """Whether the connection stays."""
        if not self.password:
            return False
        if kind == 0:
            right = self._text(rest) == self.password
            self.logins += right
            self.refused += not right
            self._inside[writer] = self._inside[writer] or right
            self._send(writer, struct.pack("<i", 0 if right else 1))
            return True
        if not self._inside[writer]:
            return False
        if self.garbage is not None:
            writer.write(self.garbage)
            return True
        for line in self.news:
            self._log(line)
        if kind == 1:
            self._chat(self._text(rest))
        elif kind == 2:
            self._end()
            return False
        elif kind == 3:
            if self.players:
                self._tell(writer, "Connected players -> index: name | id | [x, y, z]")
            else:
                self._tell(writer, "No connected players")
            for number, name in enumerate(self.players):
                self._tell(writer, f"{number} | {name} | Players+PlayerID | [58, 199, -61]")
        return True

    @staticmethod
    def _text(data: bytes) -> str:
        size = shift = at = 0
        while True:
            size |= (data[at] & 0x7F) << shift
            shift += 7
            at += 1
            if data[at - 1] < 0x80:
                return data[at : at + size].decode()

    def _send(self, writer: asyncio.StreamWriter, data: bytes) -> None:
        writer.write(struct.pack("<i", len(data) + 1) + b"\x34" + data)

    def _tell(self, writer: asyncio.StreamWriter, line: str) -> None:
        self._send(writer, struct.pack("<i", 2) + text(line))

    def _log(self, line: str, kind: str = "Log") -> None:
        for writer, inside in self._inside.items():
            if inside:
                self._tell(writer, STAMP.format(kind) + line)

    def _end(self) -> None:
        self.stops += 1
        self._log("Shutting down because of RCON packet", "Warning")
        self.hang_up()

    def _chat(self, message: str) -> None:
        words = message.replace('"', " ").replace("'", " ").split()
        first = words[0] if words else ""
        if first == "/stopserver":
            self._end()
            return
        if not first.startswith("/"):
            self.chat.append(message)
        elif first not in KNOWN:
            return  # told to nobody
        elif not (first == "/time" and words[1:] and words[1].startswith("lanpilot-")):
            self.commands.append(message)
            if words[:2] == ["/blacklist", "add"]:
                self.banned.append(message.split('"')[1] if '"' in message else words[2])
            if first == "/save":
                self._log("Saving in 3 seconds")
        self._log(f"[Player 1]: {message}")
