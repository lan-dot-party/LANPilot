"""The status queries of Minecraft: Java Edition servers. Neither needs a password.

As measured on versions 1.7.10 to 26.4.1 (docs/protocols/minecraft.md):

* **Server list ping**, TCP on the game port: what the game's own server list shows. Every server
  answers it unless ``enable-status=false``. Numbers are "varints" (seven bits per byte, the lowest
  first), a packet is its length, its number and its fields, and the answer is a JSON text.
* **Query** (GameSpy 4), UDP on the game port, only with ``enable-query=true``. It answers
  broadcasts, so it finds servers in the LAN. A handshake returns a number that has to come
  back with the question.

Everything in the answers is untrusted.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import socket
import struct
from collections.abc import Iterator
from dataclasses import dataclass

from lanpilot.core.adapters import ProtocolError, ServerUnreachableError
from lanpilot.core.discovery import clean_text
from lanpilot.i18n import M

STATUS_INTENT = 1
# The answer holds the server's icon, and on modded servers a list of the mods.
MAX_STATUS_BYTES = 1024 * 1024
MAX_TEXT_DEPTH = 8
MAX_TEXT_PARTS = 200
MAX_NAME_LENGTH = 100
MAX_COUNT = 1_000_000
# "§a" colors what follows; "§x§1§2§3§4§5§6" is a color of its own, made of the same pairs.
FORMATTING = re.compile("§.?", re.DOTALL)

QUERY_SESSION = 0x01020304  # only these bits come back: each byte is masked with 0x0F
QUERY_HANDSHAKE = b"\xfe\xfd\x09" + struct.pack(">I", QUERY_SESSION)
QUERY_FULL = b"\xfe\xfd\x00" + struct.pack(">I", QUERY_SESSION)
HANDSHAKE_REPLY = b"\x09" + struct.pack(">I", QUERY_SESSION)
# Behind it stands "splitnum", a relic of the original protocol.
FULL_REPLY = b"\x00" + struct.pack(">I", QUERY_SESSION) + b"splitnum\x00\x80\x00"
MAX_QUERY_FIELDS = 64
CHALLENGE = re.compile(rb"-?[0-9]{1,10}")


@dataclass(frozen=True)
class PingStatus:
    name: str
    version: str
    players: int
    max_players: int


@dataclass(frozen=True)
class QueryStatus:
    name: str
    software: str
    """The version, behind the name of the software if it is not the original server."""
    game_port: int


def without_formatting(text: str) -> str:
    return FORMATTING.sub("", text)


def _parts(component: object, depth: int = 0) -> Iterator[str]:
    """The texts in a "text component": a string, a list of components or an object."""
    if depth > MAX_TEXT_DEPTH:
        return
    if isinstance(component, str):
        yield component
    elif isinstance(component, list):
        for item in component[:MAX_TEXT_PARTS]:
            yield from _parts(item, depth + 1)
    elif isinstance(component, dict):
        yield from _parts(component.get("text") or component.get("translate") or "", depth + 1)
        yield from _parts(component.get("extra") or [], depth + 1)


def plain_text(component: object, limit: int = MAX_NAME_LENGTH) -> str:
    """A text component as one printable line without colors."""
    text = ""
    for count, part in enumerate(_parts(component)):
        text += part[: 4 * limit]
        if count >= MAX_TEXT_PARTS or len(text) > 8 * limit:
            break
    return clean_text(" ".join(without_formatting(text).split()), limit) or ""


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProtocolError(M("The server's status answer could not be read."))
    return min(max(value, 0), MAX_COUNT)


def parse_ping(text: bytes) -> PingStatus:
    try:
        status = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ProtocolError(M("The server's status answer could not be read.")) from exc
    if status == {}:
        raise ServerUnreachableError(M("The server is still starting."))
    players = status.get("players") if isinstance(status, dict) else None
    version = status.get("version") if isinstance(status, dict) else None
    if not isinstance(status, dict) or not isinstance(version, dict):
        raise ProtocolError(M("The server's status answer could not be read."))
    # The game itself treats "players" as optional.
    players = players if isinstance(players, dict) else {}
    return PingStatus(
        name=plain_text(status.get("description")),
        version=plain_text(version.get("name")),
        players=_count(players.get("online", 0)),
        max_players=_count(players.get("max", 0)),
    )


def varint(value: int) -> bytes:
    value &= 0xFFFFFFFF
    out = bytearray()
    while value > 0x7F:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def packet(number: int, fields: bytes = b"") -> bytes:
    body = varint(number) + fields
    return varint(len(body)) + body


def status_request(host: str, port: int) -> bytes:
    """The handshake and the request, which may travel together. -1 stands for the version of a
    client that only asks."""
    name = host.encode("utf-8")[:255]
    fields = varint(-1) + varint(len(name)) + name + struct.pack(">H", port) + varint(STATUS_INTENT)
    return packet(0, fields) + packet(0)


async def _read_varint(reader: asyncio.StreamReader) -> int:
    value = 0
    for shift in range(0, 35, 7):
        (byte,) = await reader.readexactly(1)
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value
    raise ProtocolError(M("The server's status answer could not be read."))


def status_text(body: bytes) -> bytes:
    """The JSON text in the answer: the packet's number 0, the length of the text, the text."""
    length = 0
    for index, byte in enumerate(body[1:4]):  # MAX_STATUS_BYTES fits into three
        length |= (byte & 0x7F) << (7 * index)
        if not byte & 0x80:
            text = body[2 + index :]
            if body[0] == 0 and len(text) == length:
                return text
            break
    raise ProtocolError(M("The server's status answer could not be read."))


async def ping(host: str, port: int, seconds: float) -> PingStatus:
    """Ask one server for its entry in the server list; ``seconds`` bounds the whole exchange."""
    writer: asyncio.StreamWriter | None = None
    try:
        async with asyncio.timeout(seconds):
            reader, writer = await asyncio.open_connection(host, port)
            writer.write(status_request(host, port))
            size = await _read_varint(reader)
            if not 0 < size <= MAX_STATUS_BYTES:
                raise ProtocolError(M("The server's status answer could not be read."))
            return parse_ping(status_text(await reader.readexactly(size)))
    except TimeoutError as exc:
        raise ServerUnreachableError(M("The server did not answer the status query.")) from exc
    except asyncio.IncompleteReadError as exc:
        raise ServerUnreachableError(
            M(
                "The server closed the connection without a status. It may be starting, or "
                "enable-status is off in its server.properties."
            )
        ) from exc
    except OSError as exc:
        raise ServerUnreachableError(M("Nothing answers on the server's port.")) from exc
    finally:
        if writer is not None:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()


def query_request(handshake_reply: bytes) -> bytes | None:
    """The question for the full status, or ``None`` if this is no answer to a handshake."""
    number = handshake_reply[len(HANDSHAKE_REPLY) :].rstrip(b"\x00")
    if not handshake_reply.startswith(HANDSHAKE_REPLY) or not CHALLENGE.fullmatch(number):
        return None
    value = int(number)
    if not -(2**31) <= value < 2**31:
        return None
    return QUERY_FULL + struct.pack(">i", value) + bytes(4)  # without these: the short status


def parse_query(data: bytes) -> QueryStatus | None:
    """The answer to :func:`query_request`; ``None`` for anything else. Its texts are Latin-1."""
    if not data.startswith(FULL_REPLY):
        return None
    words = data[len(FULL_REPLY) :].decode("latin-1").split("\x00", 2 * MAX_QUERY_FIELDS)
    fields: dict[str, str] = {}
    for name, value in zip(words[::2], words[1::2], strict=False):
        if not name:  # the end; the names of the players follow
            break
        fields.setdefault(name, value)
    port = fields.get("hostport", "")
    if fields.get("game_id") != "MINECRAFT" or not re.fullmatch(r"[0-9]{1,5}", port):
        return None
    # "Paper on 26.4.1.build.94-beta: plugin 1.0; another 2.0"; empty on the original server.
    kind, on, _rest = fields.get("plugins", "").partition(" on ")
    version = fields.get("version", "")
    return QueryStatus(
        name=plain_text(fields.get("hostname", "")),
        software=plain_text(f"{kind} {version}" if on else version, 40),
        game_port=int(port) if 0 < int(port) < 65536 else 0,
    )


class _Datagrams(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=8)

    def datagram_received(self, data: bytes, addr: object) -> None:
        with contextlib.suppress(asyncio.QueueFull):
            self.queue.put_nowait(data)

    def error_received(self, exc: Exception) -> None:
        pass  # nothing listens there; the caller's time limit ends the wait


async def query(host: str, port: int) -> QueryStatus | None:
    """Ask one server over UDP. The caller limits the time. A number from a handshake is only good
    for the address and port that asked for it, so the one of a broadcast is of no use here."""
    loop = asyncio.get_running_loop()
    transport, protocol = await loop.create_datagram_endpoint(
        _Datagrams, remote_addr=(host, port), family=socket.AF_INET
    )
    try:
        transport.sendto(QUERY_HANDSHAKE)
        request = query_request(await protocol.queue.get())
        if request is None:
            return None
        transport.sendto(request)
        return parse_query(await protocol.queue.get())
    finally:
        transport.close()
