"""The search in the LAN of Unreal Engine 4 servers (the engine's ``FLanSession``).

A server in LAN mode answers a 16-byte question on UDP 14808 with its game port and a list of
named settings, without a password. Measured with Unreal Tournament 4
(docs/protocols/unreal-tournament-4.md):

* The answer always goes to the broadcast address 255.255.255.255, port 14808, never to the
  sender. So LANPilot must be in the same network segment.
* The question carries the number of the game and eight bytes that come back in the answer.
* All numbers have the most significant byte first.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import struct
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from ipaddress import IPv4Network

from lanpilot.core import discovery
from lanpilot.core.adapters import ProtocolError
from lanpilot.core.transports.udk_beacon import is_own
from lanpilot.i18n import M

LAN_PORT = 14808  # where servers listen
# Where they answer to. A socket bound to exactly this address leaves alone what is sent to
# the machine's own address, and works next to a server on the same machine.
BROADCAST = "255.255.255.255"
ANSWER_PORT = 14808
VERSION = 10
ANY_PLATFORM = 255
MAX_ANSWERS = 256  # looked at per question; those to other questions arrive here too
MAX_ANSWER_BYTES = 8192
MAX_SETTINGS = 200


@dataclass(frozen=True)
class LanServer:
    port: int  # of the game
    settings: Mapping[str, int | str]


def question(game: int, nonce: bytes) -> bytes:
    return bytes((VERSION, ANY_PLATFORM)) + struct.pack(">I", game) + b"SQ" + nonce


class _Reader:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._at = 0

    def raw(self, count: int) -> bytes:
        if not 0 <= count <= len(self._data) - self._at:
            raise ProtocolError(M("The server sent an incomplete message."))
        self._at += count
        return self._data[self._at - count : self._at]

    def byte(self) -> int:
        return self.raw(1)[0]

    def int32(self) -> int:
        return int.from_bytes(self.raw(4), "big", signed=True)

    def string(self) -> str:
        return self.raw(self.int32()).decode("utf-8", errors="replace")


def read_answer(data: bytes, game: int, nonce: bytes) -> LanServer | None:
    """The answer to :func:`question`, ``None`` for anything else. Raises ``ProtocolError``."""
    if len(data) < 16 or data[2:8] != struct.pack(">I", game) + b"SR" or data[8:16] != nonce:
        return None
    reader = _Reader(data[16:])
    reader.string()  # id of the owner
    reader.string()  # the machine's name with the number of the process
    reader.raw(8)  # free places, which say nothing
    reader.string()  # id of the session
    reader.raw(4)  # address of the server as it sees itself
    port = reader.int32()
    reader.raw(8 + 10 + 4)  # places, ten flags, version
    settings: dict[str, int | str] = {}
    for _ in range(min(reader.int32(), MAX_SETTINGS)):
        name, kind = reader.string(), reader.byte()
        match kind:
            case 1 | 2:
                settings[name] = reader.int32()
            case 6:
                settings[name] = reader.string()
            case 9:
                settings[name] = reader.byte()
            case _:  # of unknown length
                return LanServer(port, settings)
        reader.byte()  # how the setting is advertised
    return LanServer(port, settings)


class _Answers(asyncio.DatagramProtocol):
    def __init__(self, game: int, nonce: bytes) -> None:
        self._game, self._nonce = game, nonce
        self._left = MAX_ANSWERS
        self.queue: asyncio.Queue[tuple[str, LanServer]] = asyncio.Queue()

    def datagram_received(self, data: bytes, addr: tuple[str | int, int]) -> None:
        if len(data) > MAX_ANSWER_BYTES or self._left <= 0:
            return
        with contextlib.suppress(ProtocolError):
            found = read_answer(data, self._game, self._nonce)
            if found is not None:
                self._left -= 1
                self.queue.put_nowait((str(addr[0]), found))


async def ask(
    targets: Sequence[str],
    game: int,
    wait_seconds: float,
    *,
    wanted: tuple[str, int] | None = None,
) -> list[tuple[str, LanServer]]:
    """Address and answer of the servers behind ``targets``, addresses or broadcast
    addresses. Waits ``wait_seconds``, but not longer than until the ``wanted`` server
    (address and game port) has answered. Raises ``OSError`` if the port for the answers is
    not free."""
    nonce = os.urandom(8)
    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # Shared, because a server on this machine and other questions use the port too.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setblocking(False)
        sock.bind((BROADCAST, ANSWER_PORT))
    except OSError:
        sock.close()
        raise
    transport, answers = await loop.create_datagram_endpoint(
        lambda: _Answers(game, nonce), sock=sock
    )
    found: list[tuple[str, LanServer]] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            sender.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sender.setblocking(False)
            for target in targets:
                with contextlib.suppress(OSError):  # no route
                    sender.sendto(question(game, nonce), (target, LAN_PORT))
        deadline = loop.time() + wait_seconds
        while (left := deadline - loop.time()) > 0:
            try:
                item = await asyncio.wait_for(answers.queue.get(), left)
            except TimeoutError:
                break
            found.append(item)
            if wanted is not None and _same(item[0], wanted[0], item[1], wanted[1]):
                break
    finally:
        transport.close()
    return found


async def ask_one(host: str, port: int, game: int, wait_seconds: float) -> LanServer | None:
    """The answer of the server with the game port ``port`` on ``host``. A question to the
    address reaches only one of several servers on a machine, a broadcast reaches all."""
    loop = asyncio.get_running_loop()
    try:
        info = await loop.getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_DGRAM)
        address = str(info[0][4][0])
        found = await ask((address, BROADCAST), game, wait_seconds, wanted=(address, port))
    except (OSError, UnicodeError):  # the latter: a name like "a..b"
        return None
    return next((server for source, server in found if _same(source, address, server, port)), None)


def _same(source: str, address: str, server: LanServer, port: int) -> bool:
    # A server on this machine answers from the network address, also when it is configured
    # as 127.0.0.1.
    return server.port == port and (source == address or (is_own(address) and is_own(source)))


async def search(
    networks: Sequence[IPv4Network], game: int, wait: float
) -> list[tuple[str, LanServer]]:
    """All servers of a game inside ``networks``, for the LAN scan."""
    found = await ask(discovery.targets(networks), game, wait)
    unique = {
        (host, server.port): server for host, server in found if discovery.inside(host, networks)
    }
    return [(host, server) for (host, _), server in unique.items()]
