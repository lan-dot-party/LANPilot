"""The status answer of an Avorion server (UDP, port 27003 unless ``--query-port`` is given).

It is what the game's own server browser uses in the LAN, and needs no password. Measured on
version 2.6, byte for byte in docs/protocols/survival.md. All numbers are little-endian.

* A packet is a head of five int32 (sender, 0, kind, length of the payload, 0) and the payload.
  The server fills its packets with zeros up to 1024 bytes; questions may be short.
* Question: kind 0, payload int32 6, then an int32 and a float64 the server sends back.
* Answer: payload int32 8, the two numbers from the question, a text ``players/most;description;``,
  the server's Steam id (uint64), the game port (uint16), the **public address of the network** as
  text, the port again and whether there is a password. LANPilot does not read the address.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import socket
import struct
from dataclasses import dataclass

from lanpilot.core.adapters import ProtocolError, ServerUnreachableError
from lanpilot.i18n import M

QUERY_PORT = 27003
HEAD = struct.Struct("<iiiii")
QUESTION = struct.Struct("<iid")
ASK, TELL = 6, 8
MAX_DATAGRAMS = 4
PLAYERS = re.compile(r"(\d{1,5})/(\d{1,5});")


@dataclass(frozen=True)
class AvorionInfo:
    description: str
    players: int
    max_players: int
    game_port: int
    password: bool


def question(number: int = 0) -> bytes:
    payload = QUESTION.pack(ASK, number, 0.0)
    return HEAD.pack(0, 0, 0, len(payload), 0) + payload


def parse(data: bytes, number: int = 0) -> AvorionInfo | None:
    """An answer to ``question(number)``; ``None`` for anything else."""
    try:
        _sender, _zero, kind, length, _more = HEAD.unpack_from(data)
        payload = data[HEAD.size : HEAD.size + length] if length > 0 else b""
        tell, answered, _time = QUESTION.unpack_from(payload)
        if (kind, tell, answered) != (0, TELL, number):
            return None
        text, position = _text(payload, QUESTION.size)
        _steam_id, game_port = struct.unpack_from("<QH", payload, position)
        _address, position = _text(payload, position + 10)
        _port, password = struct.unpack_from("<HB", payload, position)
    except (struct.error, ValueError):
        return None
    counts = PLAYERS.match(text)
    if counts is None:
        return None
    description = text[counts.end() :].removesuffix(";")
    return AvorionInfo(description, int(counts[1]), int(counts[2]), game_port, password != 0)


def _text(payload: bytes, position: int) -> tuple[str, int]:
    (length,) = struct.unpack_from("<i", payload, position)
    end = position + 4 + length
    if length < 0 or end > len(payload):
        raise ValueError("text runs past the packet")
    return payload[position + 4 : end].decode("utf-8", errors="replace"), end


class _Datagrams(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes | OSError] = asyncio.Queue()

    def datagram_received(self, data: bytes, addr: object) -> None:
        self.queue.put_nowait(data)

    def error_received(self, exc: Exception) -> None:
        self.queue.put_nowait(exc if isinstance(exc, OSError) else OSError(str(exc)))


async def query(host: str, port: int, seconds: float) -> AvorionInfo:
    """Ask one server; ``seconds`` bounds the whole exchange."""
    number = secrets.randbelow(2**31)  # an answer to somebody else's question does not count
    loop = asyncio.get_running_loop()
    try:
        transport, protocol = await loop.create_datagram_endpoint(
            _Datagrams, remote_addr=(host, port), family=socket.AF_INET
        )
    except OSError as exc:
        raise ServerUnreachableError(M("The server's address cannot be reached.")) from exc
    try:
        async with asyncio.timeout(seconds):
            transport.sendto(question(number))
            for _ in range(MAX_DATAGRAMS):
                answer = await protocol.queue.get()
                if isinstance(answer, OSError):
                    raise ServerUnreachableError(M("Nothing answers on the server's port."))
                info = parse(answer, number)
                if info is not None:
                    return info
    except TimeoutError as exc:
        raise ServerUnreachableError(M("The server did not answer the status query.")) from exc
    finally:
        transport.close()
    raise ProtocolError(M("The server's status answer could not be read."))
