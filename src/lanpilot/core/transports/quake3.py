"""The out-of-band UDP protocol of the Quake 3 engine and its descendants (Quake 3 Arena,
Call of Duty 1, 4 and World at War, the Wolfenstein games, Soldier of Fortune II, Medal of
Honor): the status query and RCON.

As measured against Quake 3 1.32c, Call of Duty 1.5, CoD4X 1.8 and World at War 1.7
(docs/games/quake3.md):

* Everything is UDP on the game port. Each datagram starts with ``FF FF FF FF``.
* ``getstatus`` is answered without a password by ``statusResponse\\n``, the server's info
  string (``\\key\\value`` pairs) and one line per player: ``<score> <ping> "<name>"``.
* A command is sent as ``rcon "<password>" <command>``. The server runs exactly one command
  per packet: neither ``;`` nor a line break starts a second one. The password travels in
  clear text with every command; there is no challenge.
* Output comes back as ``print\\n`` packets of up to about 1000 bytes each, with no end
  marker. The answer is complete when nothing more arrives for a moment.
* Quake 3 1.32c, Call of Duty 1 and World at War drop every RCON packet that arrives less
  than 500 ms after the previous one, from anyone; such a command gets no answer at all.
  CoD4X has no such limit. Engines that descend from ioquake3 (ET: Legacy, iortcw) take about
  ten packets at once and then one per second, status queries included. ``Pace`` keeps to both.
* Medal of Honor puts one more byte behind the header: ``02`` to the server, ``01`` from it. It
  does not answer without.
* A wrong password is answered with ``Bad rconpassword.`` (Quake 3, Call of Duty 1),
  ``Bad rcon`` (CoD4X) or ``Invalid password.`` (World at War); a server without a
  password says so (``The server must set 'rcon_password' …`` on World at War).
"""

from __future__ import annotations

import asyncio
import re
import socket
import time
from dataclasses import dataclass, field
from typing import ClassVar

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

HEADER = b"\xff\xff\xff\xff"
PRINT = b"print\n"
STATUS_RESPONSE = b"statusResponse\n"
INFO_RESPONSE = b"infoResponse\n"

TO_SERVER, FROM_SERVER = b"\x02", b"\x01"  # Medal of Honor's byte behind the header

MAX_DATAGRAMS = 8192  # Soldier of Fortune II sends every word of a list in a packet of its own
RECEIVE_BUFFER_BYTES = 1024 * 1024  # what the system grants of it; 5000 packets come in 30 ms
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_INFO_KEYS = 256
MAX_STATUS_PLAYERS = 256
MAX_COMMAND_LENGTH = 1000  # the engines read about 1 KB of a packet's command
REFUSED_PREFIXES = (
    "Bad rcon",  # Quake 3, CoD 1: "Bad rconpassword."; CoD4X: "Bad rcon"
    "Invalid password",  # World at War
    "No rconpassword set",
    "No rcon password set",
    "The server must set 'rcon_password'",  # World at War without a password
)
# A player line of getstatus: score, ping, quoted name (which may contain anything but ").
STATUS_PLAYER = re.compile(r'(-?\d{1,9}) (-?\d{1,6}) "([^"]*)"')
COLOR_CODE = re.compile(r"\^[^^]")


def strip_colors(text: str) -> str:
    """Remove the engine's colour codes (``^1Red``) from a name."""
    return COLOR_CODE.sub("", text)


@dataclass(frozen=True)
class StatusPlayer:
    score: int
    ping: int
    name: str  # colour codes removed


@dataclass(frozen=True)
class StatusResponse:
    info: dict[str, str] = field(default_factory=dict)  # keys in lower case
    players: list[StatusPlayer] = field(default_factory=list)


def parse_info_string(text: str) -> dict[str, str]:
    """``\\key\\value\\key\\value`` as a dict with lower-case keys (the engines treat keys
    without regard to case). Bounded; malformed pairs are dropped."""
    parts = text.split("\\")
    if parts and parts[0] == "":
        parts = parts[1:]
    info: dict[str, str] = {}
    for index in range(0, min(len(parts) - 1, 2 * MAX_INFO_KEYS), 2):
        key = parts[index].strip().lower()
        if key and key.isprintable():
            info.setdefault(key, parts[index + 1])
    return info


def parse_status_response(datagram: bytes) -> StatusResponse:
    if not datagram.startswith(HEADER + STATUS_RESPONSE):
        raise ProtocolError(M("The server's status answer could not be read."))
    lines = datagram[len(HEADER + STATUS_RESPONSE) :].decode("utf-8", "replace").split("\n")
    players = []
    for line in lines[1 : MAX_STATUS_PLAYERS + 1]:
        match = STATUS_PLAYER.fullmatch(line.strip())
        if match:
            players.append(StatusPlayer(int(match[1]), int(match[2]), strip_colors(match[3])))
    return StatusResponse(parse_info_string(lines[0]), players)


class Pace:
    """When the next packet may go out: ``burst`` of them at once, after that one every
    ``interval`` seconds. With a burst of 1 that is a pause between any two."""

    def __init__(self, interval: float, burst: int = 1) -> None:
        self._interval = interval
        self._burst = burst
        self._level = 0.0  # packets the server still counts
        self._updated = time.monotonic()

    def _drain(self) -> None:
        now = time.monotonic()
        self._level = max(0.0, self._level - (now - self._updated) / self._interval)
        self._updated = now

    async def wait(self) -> None:
        if self._interval <= 0:
            return
        self._drain()
        over = self._level - (self._burst - 1)
        if over > 0:
            await asyncio.sleep(over * self._interval)
            self._drain()
        self._level += 1


class _Collector(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.datagrams: asyncio.Queue[bytes] = asyncio.Queue()
        self.error: OSError | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        sock = transport.get_extra_info("socket")
        if sock is not None:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, RECEIVE_BUFFER_BYTES)

    def datagram_received(self, data: bytes, addr: object) -> None:
        self.datagrams.put_nowait(data)

    def error_received(self, exc: Exception) -> None:
        # E.g. "connection refused" when nothing listens on the port.
        self.error = exc if isinstance(exc, OSError) else OSError(str(exc))
        self.datagrams.put_nowait(b"")


class Conversation:
    """One UDP socket to a server, for questions that belong together: DarkPlaces accepts an
    answer to its challenge only from the port that asked for it."""

    def __init__(self, transport: asyncio.DatagramTransport, protocol: _Collector) -> None:
        self._transport = transport
        self._protocol = protocol

    @classmethod
    async def open(cls, host: str, port: int) -> Conversation:
        loop = asyncio.get_running_loop()
        try:
            transport, protocol = await loop.create_datagram_endpoint(
                _Collector, remote_addr=(host, port)
            )
        except OSError as exc:
            raise ServerUnreachableError(M("The server's address cannot be reached.")) from exc
        return cls(transport, protocol)

    async def ask(
        self,
        packet: bytes,
        *,
        first_answer_seconds: float,
        quiet_seconds: float,
        single: bool = False,
    ) -> list[bytes]:
        """Send ``packet`` as it is; what comes back, as in ``exchange()``. Empty: nothing."""
        self._transport.sendto(packet)
        datagrams: list[bytes] = []
        size = 0
        wait = first_answer_seconds
        while len(datagrams) < MAX_DATAGRAMS and size < MAX_RESPONSE_BYTES:
            try:
                async with asyncio.timeout(wait):
                    datagram = await self._protocol.datagrams.get()
            except TimeoutError:
                break
            if self._protocol.error is not None:
                raise ServerUnreachableError(M("Nothing answers on the server's port."))
            size += len(datagram)
            datagrams.append(datagram)
            if single:
                break
            wait = quiet_seconds
        return datagrams

    def close(self) -> None:
        self._transport.close()


async def exchange(
    host: str,
    port: int,
    payload: bytes,
    *,
    first_answer_seconds: float,
    quiet_seconds: float,
    single: bool = False,
    direction_byte: bool = False,
) -> list[bytes]:
    """Send one out-of-band packet and collect the answers: until ``quiet_seconds`` pass
    without another datagram, or after the first one with ``single``. Bounded. With
    ``direction_byte`` it speaks Medal of Honor's variant; the byte is taken off the answers."""
    conversation = await Conversation.open(host, port)
    try:
        datagrams = await conversation.ask(
            HEADER + (TO_SERVER if direction_byte else b"") + payload,
            first_answer_seconds=first_answer_seconds,
            quiet_seconds=quiet_seconds,
            single=single,
        )
    finally:
        conversation.close()
    if not datagrams:
        raise ServerUnreachableError(M("The server did not answer."))
    return [without_direction(data) for data in datagrams] if direction_byte else datagrams


def without_direction(datagram: bytes) -> bytes:
    """An answer of Medal of Honor in the form of the other games."""
    prefix = HEADER + FROM_SERVER
    return HEADER + datagram[len(prefix) :] if datagram.startswith(prefix) else datagram


async def get_status(
    host: str, port: int, seconds: float = 3.0, *, direction_byte: bool = False
) -> StatusResponse:
    """The server's ``getstatus`` answer. Needs no password."""
    datagrams = await exchange(
        host,
        port,
        b"getstatus\n",
        first_answer_seconds=seconds,
        quiet_seconds=0,
        single=True,
        direction_byte=direction_byte,
    )
    return parse_status_response(datagrams[0])


def printed_parts(datagrams: list[bytes]) -> list[bytes]:
    """What each print packet holds, in the order they arrived."""
    prefix = HEADER + PRINT
    return [data[len(prefix) :] for data in datagrams if data.startswith(prefix)]


def printed_text(datagrams: list[bytes]) -> str:
    """The text of all print packets, in the order they arrived."""
    return b"".join(printed_parts(datagrams)).decode("utf-8", errors="replace")


class Quake3Rcon:
    """Sends console commands to one server. Not safe for concurrent use; LANPilot calls an
    adapter from one task at a time."""

    def __init__(
        self,
        host: str,
        port: int,
        password: str,
        *,
        first_answer_seconds: float = 3.0,
        quiet_seconds: float = 0.3,
        min_interval_seconds: float = 0.0,
        pace: Pace | None = None,
        direction_byte: bool = False,
    ) -> None:
        """``pace`` replaces ``min_interval_seconds`` where the server counts other packets, too:
        the caller shares it between them."""
        if not password or any(ch.isspace() or ch in '"\x00' for ch in password):
            # Checked here rather than by the server: the engines take the password as one
            # word and cannot quote a quote.
            raise AuthenticationError(
                M(
                    "The RCON password is empty or contains a space or a quote, "
                    "which the protocol cannot carry."
                )
            )
        self._host = host
        self._port = port
        self._password = password
        self._first_answer_seconds = first_answer_seconds
        self._quiet_seconds = quiet_seconds
        self._pace = pace or Pace(min_interval_seconds)
        self._direction_byte = direction_byte
        self._refused = False

    async def execute(self, command: str, *, first_answer_seconds: float | None = None) -> str:
        """Run a console command and return what the server printed.

        ``first_answer_seconds`` overrides how long to wait for the first packet: a server
        prints the answer to ``map`` only once the level is loaded.

        ``command`` is sent as one line. Callers that build it from parts must validate the
        parts; this method only rejects what would break the line itself.
        """
        return self._text(await self._send(command, first_answer_seconds))

    async def execute_packets(self, command: str) -> list[str]:
        """As ``execute()``, packet by packet: Call of Duty 2 and World at War lose a letter
        at every border between two."""
        parts = self._parts(await self._send(command, None))
        return [part.decode("utf-8", errors="replace") for part in parts]

    async def _send(self, command: str, first_answer_seconds: float | None) -> list[bytes]:
        if (
            not command.strip()
            or len(command) > MAX_COMMAND_LENGTH
            or any(ch in command for ch in "\r\n\x00")
        ):
            raise CommandRejectedError(
                M("The command is empty, too long or contains a line break.")
            )
        if self._refused:
            # Do not try again: a wrong password should not be repeated with every poll.
            raise AuthenticationError(
                M("The server refused the RCON password. Edit the server to enter another one.")
            )
        await self._pace.wait()
        datagrams = await self._transmit(
            command, first_answer_seconds or self._first_answer_seconds
        )
        if self._text(datagrams).lstrip().startswith(REFUSED_PREFIXES):
            self._refused = True
            raise AuthenticationError(self.refusal)
        return datagrams

    # What the relatives of the engine do in their own way (transports/quake.py):

    #: Told when the server refuses the password.
    refusal: ClassVar[str] = M("The server refused the RCON password.")

    async def _transmit(self, command: str, first_answer_seconds: float) -> list[bytes]:
        return await exchange(
            self._host,
            self._port,
            self._packet(command),
            first_answer_seconds=first_answer_seconds,
            quiet_seconds=self._quiet_seconds,
            direction_byte=self._direction_byte,
        )

    def _packet(self, command: str) -> bytes:
        return f'rcon "{self._password}" {command}\n'.encode()

    @staticmethod
    def _parts(datagrams: list[bytes]) -> list[bytes]:
        return printed_parts(datagrams)

    def _text(self, datagrams: list[bytes]) -> str:
        return b"".join(self._parts(datagrams)).decode("utf-8", errors="replace")
