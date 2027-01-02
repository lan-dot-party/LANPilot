"""The two ways to ask a Colony Survival server (docs/protocols/colonysurvival.md).

**Announcement (UDP 27101).** Every half second the server tells the local network its name, its
people and its game port; it cannot be asked for it. ``21 32 BB 8D``, the length of the rest, the
address of the server, then LZ4 blocks. LANPilot believes the sender's address, not the one inside.

**RCON (TCP, the game port).** A packet is its length (u32, little-endian), a byte for its kind, a
number for what it is (u32) and maybe a text. What to know:

* A chat message that begins with ``/`` is a command. What it answers goes to the player who typed
  it, so **nobody gets to see it here**; the log says ``[Player 1]: /command`` if the server knows
  the command, and nothing if it does not.
* Everything the server logs comes in between. A list of players has no end either. So LANPilot
  sends ``/time <random word>`` behind every request, which only prints its help, and reads until
  the log repeats it.
* Without a password in its settings the server hangs up, and so it does for anything that is sent
  before the login. A wrong password is answered, and the connection stays.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import secrets
import socket
import struct
from collections.abc import Sequence
from dataclasses import dataclass
from ipaddress import IPv4Network

from lanpilot.core import discovery
from lanpilot.core.adapters import ProtocolError, ServerUnreachableError
from lanpilot.core.transports.textconsole import MAX_ANSWER_BYTES, TextConsole, check_line
from lanpilot.i18n import M

# --- announcement ---------------------------------------------------------------------------

ANNOUNCE_PORT = 27101
ANNOUNCE_HEAD = bytes.fromhex("2132bb8d")
LISTEN_SECONDS = 1.3  # twice the time between two announcements, and a little
MAX_UNPACKED = 64 * 1024
MAX_TEXT = 200


class _MalformedError(Exception):
    pass


def unpack_block(block: bytes, out: bytearray) -> None:
    """One LZ4 block, written from its public format description, added to ``out``."""
    start, at = len(out), 0

    def length(short: int) -> int:
        nonlocal at
        total = short
        while short == 15:
            total += (more := block[at])
            at += 1
            if more != 255:
                break
        return total

    try:
        while at < len(block):
            token = block[at]
            at += 1
            count = length(token >> 4)
            if at + count > len(block) or len(out) + count > MAX_UNPACKED:
                raise _MalformedError
            out += block[at : at + count]
            at += count
            if at == len(block):  # the last sequence has no copy
                return
            offset = block[at] | block[at + 1] << 8
            at += 2
            count = length(token & 15) + 4
            if not 0 < offset <= len(out) - start or len(out) + count > MAX_UNPACKED:
                raise _MalformedError
            for _ in range(count):  # may reach into what it writes itself
                out.append(out[-offset])
    except IndexError:
        raise _MalformedError from None


class _Reader:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._at = 0

    def take(self, count: int) -> bytes:
        found = self._data[self._at : self._at + count]
        if len(found) != count:
            raise _MalformedError
        self._at += count
        return found

    def uint(self, size: int) -> int:
        return int.from_bytes(self.take(size), "little")

    def variable(self, *, signed: bool = False) -> int:
        """Seven bits per byte, the lowest first; of a signed one the last bit is the sign."""
        value = shift = 0
        while True:
            byte = self.uint(1)
            value |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                break
            if shift > 63:
                raise _MalformedError
        return value - (1 << shift) if signed and byte & 0x40 else value

    def text(self) -> str:
        return self.take(self.variable()).decode("utf-8", "replace")


@dataclass(frozen=True)
class Announcement:
    port: int
    name: str
    version: str
    players: int
    max_players: int
    password: bool
    modded: bool
    colonists: int


def parse_announcement(data: bytes) -> Announcement | None:
    """What a server announces; ``None`` for anything else."""
    if data[:4] != ANNOUNCE_HEAD or len(data) < 12:
        return None
    outer = _Reader(data[4:])
    try:
        if outer.uint(4) != len(data) - 8:
            return None
        outer.take(4)  # the address the server believes to have
        out = bytearray()
        while size := outer.variable():
            unpack_block(outer.take(size), out)
        inner = _Reader(bytes(out))
        port = inner.uint(2)
        version = ".".join(str(inner.variable(signed=True)) for _ in range(4))
        inner.take(8)  # the Steam number of the server
        name = discovery.clean_text(inner.text(), MAX_TEXT) or ""
        players, most = inner.variable(signed=True), inner.variable(signed=True)
        password, modded = inner.uint(1) != 0, inner.uint(1) != 0
        inner.take(4)  # version of what follows
        inner.text()  # a number of the server that stays
        colonists = inner.uint(4)
    except _MalformedError:
        return None
    if not port or players < 0 or most < 0:
        return None
    return Announcement(port, name, version, players, most, password, modded, colonists)


class _Listener(asyncio.DatagramProtocol):
    def __init__(self, hosts: set[str], port: int) -> None:
        self._hosts = hosts
        self._port = port
        self.found: asyncio.Future[Announcement] = asyncio.get_running_loop().create_future()

    def datagram_received(self, data: bytes, addr: tuple[str | int, int]) -> None:
        if str(addr[0]) not in self._hosts or self.found.done():
            return
        heard = parse_announcement(data)
        if heard is not None and heard.port == self._port:
            self.found.set_result(heard)


def _shared_socket() -> socket.socket:
    """Shared, because a game or a server on this machine listens there too."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setblocking(False)
        sock.bind(("0.0.0.0", ANNOUNCE_PORT))  # noqa: S104 - broadcasts need the wildcard
    except OSError:
        sock.close()
        raise
    return sock


async def listen(host: str, port: int, seconds: float = LISTEN_SECONDS) -> Announcement:
    """The next announcement of the server with the game port ``port`` on ``host``."""
    loop = asyncio.get_running_loop()
    try:
        found = await loop.getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_DGRAM)
        sock = _shared_socket()
    except (OSError, UnicodeError) as exc:
        raise ServerUnreachableError(
            M("The game server's address cannot be used, or UDP port 27101 is taken here.")
        ) from exc
    hosts = {str(item[4][0]) for item in found}
    transport, listener = await loop.create_datagram_endpoint(
        lambda: _Listener(hosts, port), sock=sock
    )
    try:
        async with asyncio.timeout(seconds):
            return await listener.found
    except TimeoutError:
        raise ServerUnreachableError(M("The game server did not answer.")) from None
    finally:
        transport.close()


async def listen_for_all(
    networks: Sequence[IPv4Network], wait: float
) -> dict[tuple[str, int], Announcement]:
    """Every server inside ``networks`` that announces itself, by address and game port."""
    replies = await discovery.broadcast(
        networks, [], max(wait, LISTEN_SECONDS), source_port=ANNOUNCE_PORT, share_port=True
    )
    heard = ((item.host, parse_announcement(item.data)) for item in replies)
    return {(host, item.port): item for host, item in heard if item is not None}


# --- RCON -----------------------------------------------------------------------------------

TO_SERVER, TO_CLIENT = 35, 52
PASSWORD, CHAT, QUIT, PLAYERS = range(4)
ACCEPTED, DENIED, LOG = range(3)
MAX_COMMAND = 1000
MAX_PACKET = 64 * 1024
# "[2027-01-01_12-28-46][Log]:[Player 1]: /save"
LOG_LINE = re.compile(r"\[\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d\]\[(\w{1,20})\]:(.*)", re.DOTALL)


def packet(kind: int, text: str | None = None) -> bytes:
    body = struct.pack("<Bi", TO_SERVER, kind)
    if text is not None:
        raw, size = text.encode(), b""
        left = len(raw)
        while left > 0x7F:
            size += bytes((left & 0x7F | 0x80,))
            left >>= 7
        body += size + bytes((left,)) + raw
    return struct.pack("<i", len(body)) + body


class ColonyConsole(TextConsole):
    """One RCON connection."""

    async def _log_in(self) -> None:
        assert self._writer is not None  # noqa: S101 - only called while connected
        self._writer.write(packet(PASSWORD, self._password))
        while True:
            kind, _ = await self._packet()
            if kind == ACCEPTED:
                return
            if kind == DENIED:
                raise self._refuse()

    async def _packet(self) -> tuple[int, str]:
        """The next packet of the remote console: what it is, and its text."""
        while True:
            size = struct.unpack("<i", await self._bytes(4))[0]
            if not 0 < size <= MAX_PACKET:
                raise ProtocolError(M("The server's answer could not be read."))
            body = _Reader(await self._bytes(size))
            try:
                if body.uint(1) != TO_CLIENT:
                    continue
                kind = body.uint(4)
                return kind, body.text() if kind == LOG else ""
            except _MalformedError:
                raise ProtocolError(M("The server's answer could not be read.")) from None

    async def _ask(self, request: bytes) -> list[str]:
        """Send a request and return every text up to the end LANPilot has asked for."""
        assert self._writer is not None  # noqa: S101 - only called while connected
        marker = f"/time lanpilot-{secrets.token_hex(6)}"
        self._writer.write(request + packet(CHAT, marker))
        await self._writer.drain()
        texts: list[str] = []
        size = 0
        while True:
            _, text = await self._packet()
            self._heard = True
            if text.endswith(f": {marker}") and LOG_LINE.fullmatch(text):
                return texts
            size += len(text) + 1
            if size > MAX_ANSWER_BYTES:
                raise ProtocolError(M("The server's answer is too long."))
            texts.append(text)

    async def execute(self, command: str) -> str:
        """Send a chat message or a command; returns what the server logged meanwhile."""
        check_line(command, MAX_COMMAND)
        texts = await self._run(lambda: self._ask(packet(CHAT, command)))
        logged = (LOG_LINE.fullmatch(text) for text in texts)
        return "\n".join(found[2] for found in logged if found is not None)

    async def players(self) -> list[str]:
        """The lines of the list. What the server logs begins with a date, they do not."""
        texts = await self._run(lambda: self._ask(packet(PLAYERS)))
        return [text for text in texts if LOG_LINE.fullmatch(text) is None]

    async def quit(self) -> None:
        """Save the world and end the server, which hangs up at once."""

        async def send() -> None:
            assert self._writer is not None  # noqa: S101 - only called while connected
            self._writer.write(packet(QUIT))
            with contextlib.suppress(OSError, asyncio.IncompleteReadError):
                await self._writer.drain()
                while True:
                    await self._packet()

        await self._run(send)
