"""The status of one Unreal Engine 3 (UDK) server from its LAN beacon.

A server in LAN mode answers a 16-byte query on UDP 14001 with its name, map, game type,
players and game port, without a password. As measured against TOXIKK
(docs/games/toxikk.md):

* The answer always goes to the broadcast address 255.255.255.255, port 14001, never to
  the sender; it carries the query's nonce. So LANPilot must be in the same network segment.
* The receiving socket is bound to exactly that broadcast address. It then leaves alone what
  is sent to the machine's own address, and works on a machine that runs a server itself.
* When several servers run on one machine, a query sent to its address reaches only one of
  them; a broadcast reaches all. The answers tell them apart by the game port.

The packets and their parser come from opengsq; the protocol object holds the game's id.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
from typing import Any

from opengsq.protocols.udk import UDK

from lanpilot.core.adapters import ServerUnreachableError
from lanpilot.i18n import M

BEACON_PORT = 14001  # where servers listen
# Where they answer to, and where a query reaches every server.
BROADCAST = "255.255.255.255"
ANSWER_PORT = 14001
MAX_ANSWERS = 256  # looked at per query; other queries' answers arrive here too
MAX_ANSWER_BYTES = 8192


class _Answers(asyncio.DatagramProtocol):
    def __init__(self, beacon: UDK) -> None:
        self._beacon = beacon
        self._count = 0
        self.queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()

    def datagram_received(self, data: bytes, addr: tuple[str | int, int]) -> None:
        if len(data) > MAX_ANSWER_BYTES or not self._beacon._is_valid_response(data):
            return
        self._count += 1
        if self._count > MAX_ANSWERS:
            return
        with contextlib.suppress(Exception):  # a malformed answer is no answer
            self.queue.put_nowait((str(addr[0]), self._beacon._parse_response(data)))


def _is_own(address: str) -> bool:
    """Whether ``address`` belongs to this machine."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.bind((address, 0))
        except OSError:
            return False
    return True


async def query_beacon(
    beacon: UDK, host: str, port: int, *, wait_seconds: float = 0.8
) -> dict[str, Any]:
    """What the server with the game port ``port`` on ``host`` reports, as opengsq parses it.

    Asks the host first; only if that brings no answer from the right server, everybody in
    the network segment is asked and the answer picked by address and port.
    """
    loop = asyncio.get_running_loop()
    try:
        info = await loop.getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_DGRAM)
        address = str(info[0][4][0])
        listener = _socket(BROADCAST, ANSWER_PORT)
    except (OSError, UnicodeError) as exc:  # the latter: a name like "a..b"
        raise ServerUnreachableError(
            M("The game server's address cannot be used, or UDP port 14001 is taken here.")
        ) from exc
    transport, answers = await loop.create_datagram_endpoint(
        lambda: _Answers(beacon), sock=listener
    )
    other_ports: set[int] = set()
    try:
        with _socket("", 0) as sender:
            query = beacon._build_query_packet()
            for target in dict.fromkeys((address, BROADCAST)):
                try:
                    sender.sendto(query, (target, BEACON_PORT))
                except OSError:
                    continue  # no route
                deadline = loop.time() + wait_seconds
                while (left := deadline - loop.time()) > 0:
                    try:
                        source, status = await asyncio.wait_for(answers.queue.get(), left)
                    except TimeoutError:
                        break
                    # A server on this machine answers from the network address, also when
                    # it is configured as 127.0.0.1.
                    if (
                        target == BROADCAST
                        and source != address
                        and not (_is_own(address) and _is_own(source))
                    ):
                        continue
                    if status["raw"]["hostport"] == port:
                        return status
                    other_ports.add(status["raw"]["hostport"])
                    if target != BROADCAST:
                        break  # the machine runs several servers: ask them all
    finally:
        transport.close()
    if other_ports:
        raise ServerUnreachableError(
            M(
                "No server on game port {port} answers, but one on {others} does.",
                port=port,
                others=", ".join(map(str, sorted(other_ports)[:8])),
            )
        )
    raise ServerUnreachableError(M("The game server did not answer."))


def _socket(address: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # Shared, because a game server on this machine and other queries use the port too.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setblocking(False)
        sock.bind((address, port))
    except OSError:
        sock.close()
        raise
    return sock
