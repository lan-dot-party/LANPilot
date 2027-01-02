"""Simulator of a Chivalry: Medieval Warfare server: its RCon (TCP), the Steam query and the LAN
beacon (UDP), the way the measured server answered (docs/games/chivalry.md).

    async with ChivalrySimulator(password="secret") as server:
        adapter = ChivalryAdapter(ChivalryConnection(host="127.0.0.1", port=server.game_port,
            query_port=server.query_port, rcon_port=server.port, rcon_password="secret"))

* One connection at a time; another one is closed at once.
* The password has to arrive as one piece of 50 bytes, or the connection ends.
* A login is followed by players, map and rotation in many small packets. The map is the one of the
  start, whatever runs.
* ``lan=True``: the server does not answer the Steam query, only the beacon.
* ``leaves=False``: players whose game ignores that it was kicked.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import socket
import struct
from types import TracebackType
from typing import Self

from lanpilot.testing.own_rcon import A2S_QUERY, _Udp

LOOPBACK = "127.0.0.1"
CHALLENGE = "BAPOOTYZIH"
ROTATION = ("AOCTO-Hillside_P", "AOCLTS-Arena3_p", "AOCFFA-Custom_p")
MOST_CHARACTERS = 50


def string(value: str) -> bytes:
    data = value.encode()
    return struct.pack(">i", len(data)) + data


def message(kind: int, data: bytes = b"") -> bytes:
    return struct.pack(">hi", kind, len(data)) + data


class ChivalrySimulator:
    GAME_ID = 0x4D5707DB

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        lan: bool = False,
        leaves: bool = True,
        answer_port: int = 0,
    ) -> None:
        self.password = password
        self.lan = lan
        self.leaves = leaves
        self.answer_port = answer_port
        self.name = "Simulated Chivalry"
        self.players = [
            (76561197960265729, "Anna"),
            (0, "BOT Tim the Enchanter"),
            (76561197960265730, "Bernd"),
            (0, "Filthy Peasant"),
        ]
        self.rotation = list(ROTATION)
        self.started_with = "AOCTO-Hillside_P"
        self.current = "AOCTO-Hillside_P"
        self.travels: list[str] = []
        self.kicked: list[tuple[int, str]] = []
        self.banned: list[tuple[int, str]] = []
        self.chat: list[str] = []
        self.logins = 0
        self.bad_passwords = 0
        self.turned_away = 0
        #: Close this many connections after the password although it was right.
        self.hiccups = 0
        #: Sent instead of what follows the login.
        self.after_login: bytes | None = None
        self.greeting = message(0, string(CHALLENGE))
        self.port = self.query_port = self.beacon_port = 0
        self.game_port = 7777
        self._busy = False
        self._tcp: asyncio.Server | None = None
        self._udp: list[_Udp] = []
        self._tasks: set[asyncio.Task[None]] = set()

    async def __aenter__(self) -> Self:
        self._tcp = await asyncio.start_server(self._serve, LOOPBACK, 0)
        self.port = self._tcp.sockets[0].getsockname()[1]
        self.query_port = await self._listen(self._query)
        self.beacon_port = await self._listen(self._beacon)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        for endpoint in self._udp:
            if endpoint.transport is not None:
                endpoint.transport.close()
        if self._tcp is not None:
            self._tcp.close()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _listen(self, handler: object) -> int:
        endpoint = _Udp(handler)  # type: ignore[arg-type]
        self._udp.append(endpoint)
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: endpoint, local_addr=(LOOPBACK, 0), family=socket.AF_INET
        )
        return int(transport.get_extra_info("sockname")[1])

    # --- the two queries -----------------------------------------------------------------

    @property
    def people(self) -> int:
        return sum(1 for number, _ in self.players if number)

    def _query(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.lan or not data.startswith(A2S_QUERY):
            return
        texts = (self.name, self.current.lower(), "chivalrymedievalwarfare", "Chivalry")
        answer = b"\xff\xff\xff\xffI\x11" + b"".join(item.encode() + b"\0" for item in texts)
        answer += struct.pack("<HBBB", 0, self.people, 32, 0) + b"dl\0\0" + b"1.0.0.1\0"
        answer += b"\x80" + struct.pack("<H", self.game_port)
        transport = self._udp[0].transport
        assert transport is not None
        transport.sendto(answer, addr)

    def _beacon(self, data: bytes, addr: tuple[str, int]) -> None:
        # Another version than UT3's, and a server on Linux names another platform.
        if not self.lan or data[:8] != struct.pack("!BBI", 7, 1, self.GAME_ID) + b"SQ":
            return
        answer = struct.pack("!BBI", 7, 0, self.GAME_ID) + b"SR" + data[8:16]
        answer += bytes(4) + struct.pack("!I", self.game_port)
        answer += struct.pack("!IIII", 32 - self.people, 0, 32, 0)
        answer += bytes([0, 1, 1, 1, 1, 1, 1, 1, 0]) + bytes(8) + string(self.name)
        answer += struct.pack("!II", 0, 3)
        answer += struct.pack("!IB", 0x50000000, 4) + string(self.current.lower()) + b"\x02"
        answer += bytes(6)
        answer += struct.pack("!IBi", 0x50000001, 1, 5) + b"\x02"
        transport = self._udp[1].transport
        assert transport is not None
        transport.sendto(answer, (addr[0], self.answer_port))

    # --- the remote console --------------------------------------------------------------

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        if self._busy:
            self.turned_away += 1
            writer.close()
            return
        self._busy = True
        try:
            writer.write(self.greeting)
            data = await reader.read(255)
            if not self._accepts(data):
                return
            self.logins += 1
            writer.write(message(1))
            writer.write(self._login_messages() if self.after_login is None else self.after_login)
            while True:
                kind, length = struct.unpack(">hi", await reader.readexactly(6))
                writer.write(self._handle(kind, await reader.readexactly(length)))
        except (asyncio.IncompleteReadError, OSError):
            pass
        finally:
            self._busy = False
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    def _accepts(self, data: bytes) -> bool:
        secret = (self.password + CHALLENGE).encode("latin-1")
        digest = hashlib.sha1(secret, usedforsecurity=False).hexdigest().upper()
        if data != message(2, string(digest)):  # compared with the case of the letters
            self.bad_passwords += 1
            return False
        if self.hiccups:
            self.hiccups -= 1
            return False
        return True

    def _login_messages(self) -> bytes:
        parts = [message(4, struct.pack(">Q", who) + string(name)) for who, name in self.players]
        parts.append(message(9, struct.pack(">i", 0) + string(self.started_with)))
        parts += [message(10, string(name)) for name in self.rotation]
        return b"".join(parts)

    def _handle(self, kind: int, data: bytes) -> bytes:
        if kind == 11:
            self._travel(data[4:].decode())
            return message(9, struct.pack(">i", 0) + string(self.started_with))
        if kind == 6:
            line = data[4:].decode()
            if len(line) <= MOST_CHARACTERS:  # the real server loops for a while
                self.chat.append(line)
        if kind in (17, 19):
            (who,) = struct.unpack_from(">Q", data)
            (self.kicked if kind == 17 else self.banned).append((who, data[12:].decode()))
            if self.leaves and any(number == who for number, _ in self.players):
                self.players = [item for item in self.players if item[0] != who]
                return message(16, struct.pack(">Q", who)) + message(5, struct.pack(">Q", who))
        return b""

    def _travel(self, url: str) -> None:
        self.travels.append(url)
        if url != "?restart":
            self.current = url
