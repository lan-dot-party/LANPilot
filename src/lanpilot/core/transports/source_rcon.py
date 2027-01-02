"""RCON for Source and Source 2 servers (Counter-Strike: Source, CS:GO, CS2 and relatives).

The protocol, as measured against CS2, CS:GO and CS:Source (see docs/games/counter-strike.md):

* TCP on the game port. Every packet is ``size`` (int32, little-endian, counting what
  follows), ``id`` (int32), ``type`` (int32), a body and two null bytes.
* Login: an AUTH packet (type 3) with the password as body. The server answers with an
  AUTH_RESPONSE (type 2) carrying the same id, or id -1 if the password is wrong.
  CS:Source and CS:GO send an empty RESPONSE_VALUE (type 0) first, CS2 does not.
* A command is an EXECCOMMAND packet (type 2). Its output comes back as one or more
  RESPONSE_VALUE packets (type 0). There is no end marker, so LANPilot sends an empty
  EXECCOMMAND right after the command: the server answers it with an empty packet after the
  command's output, which marks the end.
* **Factorio answers every command with exactly one packet and ignores empty commands**, so
  the end marker would never be answered. ``single_packet_answers=True`` sends no end
  marker and returns the first answer that carries the command's id.
* **CS2 labels its answers wrongly.** It executes all packets that arrived together and
  gives every answer the id of the *last* of them. The command's output therefore often
  carries the id of the empty end marker packet. The end is the empty answer with the
  marker's id that comes after at least one other answer.
* **CS:GO adds lines of its server log** (``L 10/14/2026 - 14:18:30: rcon from …``) to the
  answers, the answer to the end marker included. Such lines are not output: they are
  ignored when looking for the empty answer and removed from the text.
* **Garry's Mod closes the connection when a packet begins with the byte 0x16**, which it takes
  for the start of a TLS handshake ("tried to get banned using the HTTP(S) request to RCON"). That
  is every packet of 22 bytes, so every command and every password of 12 characters, and of
  278 bytes. ``avoid_tls_byte=True`` makes such a packet one null byte longer.
* **Minecraft reads one packet at a time** and closes the connection when two arrive together, or
  one in pieces, so the end marker cannot follow the command at once. It cuts long answers after
  4096 characters. ``one_at_a_time=True`` sends the command alone; only if its first packet is
  that long, an end marker follows, a packet of an unknown type, which the server answers with
  "Unknown request 64". Facts: docs/protocols/minecraft.md.
* **Avorion and Project Zomboid call an empty command unknown** and say so in its answer. An empty
  RESPONSE_VALUE packet they send back twice, in turn with the answers to commands.
  ``mirrored_marker=True`` uses it as the end marker. Facts: docs/protocols/survival.md.
* **Insurgency: Sandstorm and Operation: Harsh Doorstop do not answer an empty command**, but
  answer commands in the order they came. ``marker_command="…"`` sends that harmless command, which
  must have an answer, behind every command: its answer marks the end. Facts:
  docs/protocols/unreal4.md.
* **Conan Exiles gives every answer the id of the packet before**: 0 for the login, the login's id
  for the first command. ``previous_id=True`` expects that, and implies ``single_packet_answers``.
  Facts: docs/protocols/survival.md.
* **HumanitZ gives its answers the id 0, some of them 1**, reads one packet at a time and answers a
  wrong password with the packet type -1. ``ignores_ids=True`` takes the next packet for the
  answer, and implies ``single_packet_answers``.
  Commands it does not know get no answer. Facts: docs/protocols/survival.md.
* **Squad and Squad 44 close the connection on a wrong password** without a word.
  ``closes_when_refused=True`` expects that. Facts: docs/protocols/unreal4.md.

The connection is kept open between commands and opened again after a minute of idleness,
so a connection the server dropped silently is never relied on. **CS:GO closes RCON
connections on every map change.** When a connection that was kept open turns out to be
closed before any answer arrived, the server cannot have run the command, so it is sent
once more on a new connection.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import re
import struct
import time

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

AUTH = 3
AUTH_RESPONSE = 2
REFUSED_RESPONSE = -1  # HumanitZ: the type tells a wrong password, not the id
EXECCOMMAND = 2
RESPONSE_VALUE = 0
UNKNOWN_REQUEST = 100  # no server knows it; Minecraft says so, which marks the end of an answer

HEADER = struct.Struct("<iii")
TLS_HANDSHAKE = 0x16
MIN_PACKET_SIZE = 10  # id, type and the two null bytes
# CS2 sends an answer in one packet however long it is: "cvarlist" takes 360 KB.
MAX_PACKET_SIZE = 1024 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024
# Packets one exchange may read, whatever their id: a long answer on CS:Source comes in
# packets of about 4 KB, so this is far above what a real answer needs.
MAX_PACKETS = 4096
PACKET_OVERHEAD = HEADER.size + 2  # counted per packet, so empty ones add up too
MAX_COMMAND_LENGTH = 1000
MAX_AUTH_PACKETS = 4
# Minecraft: the characters in one packet of a long answer, and the longest command it reads.
FULL_PACKET = 4096
MAX_BYTES_ONE_AT_A_TIME = 1446
IDLE_RECONNECT_SECONDS = 60.0
LOG_LINE = re.compile(rb"L \d{2}/\d{2}/\d{4} - \d{2}:\d{2}:\d{2}: ")


def without_log_lines(text: bytes) -> bytes:
    return b"".join(line for line in text.splitlines(keepends=True) if not LOG_LINE.match(line))


def encode(packet_id: int, packet_type: int, body: str, *, avoid_tls_byte: bool = False) -> bytes:
    payload = HEADER.pack(0, packet_id, packet_type)[4:] + body.encode() + b"\x00\x00"
    if avoid_tls_byte and len(payload) & 0xFF == TLS_HANDSHAKE:
        payload += b"\x00"
    return struct.pack("<i", len(payload)) + payload


class SourceRcon:
    """Sends console commands to one server. Not safe for concurrent use; LANPilot calls an
    adapter from one task at a time."""

    def __init__(
        self,
        host: str,
        port: int,
        password: str,
        *,
        timeout_seconds: float = 5.0,
        quiet_seconds: float = 0.3,
        single_packet_answers: bool = False,
        avoid_tls_byte: bool = False,
        one_at_a_time: bool = False,
        mirrored_marker: bool = False,
        marker_command: str = "",
        previous_id: bool = False,
        ignores_ids: bool = False,
        closes_when_refused: bool = False,
    ) -> None:
        if not password or "\x00" in password:
            # Checked here rather than by the server: the body is a null-terminated string.
            raise AuthenticationError(
                M(
                    "The RCON password is empty or contains a null character, "
                    "which the protocol cannot carry."
                )
            )
        self._address = (host, port)
        self._password = password
        self._timeout = timeout_seconds
        self._quiet = quiet_seconds
        self._single_packet = single_packet_answers or previous_id or ignores_ids
        self._ignores_ids = ignores_ids
        self._closes_when_refused = closes_when_refused
        self._previous_id = previous_id
        self._last_sent = 0  # the id of the last packet on this connection
        self._avoid_tls_byte = avoid_tls_byte
        self._one_at_a_time = one_at_a_time
        # An end marker the server answers with its id: packet type and body.
        self._marker: tuple[int, str] | None = None
        if mirrored_marker:
            self._marker = (RESPONSE_VALUE, "")
        elif marker_command:
            self._marker = (EXECCOMMAND, marker_command)
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._last_used = 0.0
        self._ids = itertools.count(1)
        self._refused = False
        self._answered = False  # whether the current exchange received anything yet

    async def close(self) -> None:
        writer, self._reader, self._writer = self._writer, None, None
        if writer is not None:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    def _next_id(self) -> int:
        packet_id = next(self._ids)
        if packet_id >= 2**30:
            self._ids = itertools.count(1)
            packet_id = next(self._ids)
        return packet_id

    def _answer_id(self, packet_id: int) -> int:
        """The id the answer to a packet sent with ``packet_id`` will have."""
        previous, self._last_sent = self._last_sent, packet_id
        return previous if self._previous_id else packet_id

    def _encode(self, packet_id: int, packet_type: int, body: str) -> bytes:
        return encode(packet_id, packet_type, body, avoid_tls_byte=self._avoid_tls_byte)

    async def _read_packet(self, wait: float) -> tuple[int, int, bytes]:
        assert self._reader is not None  # noqa: S101 - only called while connected
        async with asyncio.timeout(wait):
            (size,) = struct.unpack("<i", await self._reader.readexactly(4))
            if not MIN_PACKET_SIZE <= size <= MAX_PACKET_SIZE:
                raise ProtocolError(M("The server sent a malformed RCON packet."))
            data = await self._reader.readexactly(size)
        packet_id, packet_type = struct.unpack_from("<ii", data)
        return packet_id, packet_type, data[8:].rstrip(b"\x00")

    async def _connect(self) -> None:
        try:
            async with asyncio.timeout(self._timeout):
                self._reader, self._writer = await asyncio.open_connection(*self._address)
        except (TimeoutError, OSError) as exc:
            raise ServerUnreachableError(
                M("Nothing accepts RCON connections on that port.")
            ) from exc

        self._last_sent = 0
        auth_id = self._next_id()
        self._writer.write(self._encode(auth_id, AUTH, self._password))
        auth_id = self._answer_id(auth_id)
        for _ in range(MAX_AUTH_PACKETS):
            try:
                packet_id, packet_type, _body = await self._read_packet(self._timeout)
            except (OSError, asyncio.IncompleteReadError) as exc:
                if not self._closes_when_refused or isinstance(exc, TimeoutError):
                    raise
                self._refused = True
                raise AuthenticationError(M("The server refused the RCON password.")) from exc
            if packet_type not in (AUTH_RESPONSE, REFUSED_RESPONSE):
                continue  # older servers send an empty RESPONSE_VALUE first
            if -1 in (packet_id, packet_type):
                self._refused = True
                raise AuthenticationError(M("The server refused the RCON password."))
            if packet_id == auth_id:
                return
            break
        raise ProtocolError(M("The server did not confirm the RCON login."))

    async def execute(self, command: str) -> str:
        """Run a console command and return what the server printed.

        ``command`` is sent as one line. Callers that build it from parts must validate the
        parts; this method only rejects what would break the packet or the line.
        """
        if (
            not command.strip()
            or len(command) > MAX_COMMAND_LENGTH
            or any(ch in command for ch in "\r\n\x00")
            or (self._one_at_a_time and len(command.encode()) > MAX_BYTES_ONE_AT_A_TIME)
        ):
            raise CommandRejectedError(
                M("The command is empty, too long or contains a line break.")
            )
        if self._refused:
            # Do not try again: servers ban addresses that keep sending wrong passwords.
            raise AuthenticationError(
                M("The server refused the RCON password. Edit the server to enter another one.")
            )
        if self._writer is not None and time.monotonic() - self._last_used > IDLE_RECONNECT_SECONDS:
            await self.close()
        try:
            if self._writer is None:
                await self._connect()
                text = await self._exchange(command)
            else:
                try:
                    text = await self._exchange(command)
                except (OSError, asyncio.IncompleteReadError):
                    if self._answered:
                        raise
                    # The kept connection was closed in the meantime: try a fresh one.
                    await self.close()
                    await self._connect()
                    text = await self._exchange(command)
        except TimeoutError as exc:
            await self.close()
            raise ServerUnreachableError(M("The server stopped answering over RCON.")) from exc
        except (OSError, asyncio.IncompleteReadError) as exc:
            await self.close()
            raise ServerUnreachableError(
                M("The RCON connection was closed by the server.")
            ) from exc
        except BaseException:
            # Whatever went wrong, the stream may hold half an answer: start afresh next time.
            await self.close()
            raise
        self._last_used = time.monotonic()
        return text

    async def _exchange(self, command: str) -> str:
        assert self._writer is not None  # noqa: S101 - _connect() succeeded
        if self._single_packet:
            return await self._exchange_single(command)
        if self._one_at_a_time:
            return await self._exchange_in_turn(command)
        if self._marker is not None:
            return await self._exchange_marked(command, *self._marker)
        command_id, marker_id = self._next_id(), self._next_id()
        self._answered = False
        self._writer.write(self._encode(command_id, EXECCOMMAND, command))
        self._writer.write(self._encode(marker_id, EXECCOMMAND, ""))
        await self._writer.drain()

        chunks: list[bytes] = []
        answers = 0
        size = 0
        packets = 0
        timeout = self._timeout
        while True:
            # Every packet counts, skipped and empty ones too, so a server that keeps sending
            # cannot keep the exchange going.
            packets += 1
            if packets > MAX_PACKETS:
                raise ProtocolError(M("The server's answer is too long."))
            try:
                packet_id, packet_type, body = await self._read_packet(timeout)
                self._answered = True
            except TimeoutError:
                if timeout != self._quiet:
                    raise
                # Only the end marker came back and nothing followed it. The wait may have
                # ended inside a packet, so the stream is not trusted any further.
                await self.close()
                break
            if packet_id not in (command_id, marker_id) or packet_type != RESPONSE_VALUE:
                continue  # left over from an earlier exchange
            if packet_id == marker_id and not without_log_lines(body):
                if answers:
                    break
                # The command printed nothing and the server sent no packet for it. Wait a
                # moment in case its answer is still on the way.
                answers += 1
                timeout = self._quiet
                continue
            answers += 1
            timeout = self._timeout
            size += len(body) + PACKET_OVERHEAD
            if size > MAX_RESPONSE_BYTES:
                raise ProtocolError(M("The server's answer is too long."))
            chunks.append(body)
        return without_log_lines(b"".join(chunks)).decode("utf-8", errors="replace")

    async def _exchange_single(self, command: str) -> str:
        """Send ``command`` without an end marker; its answer is exactly one packet."""
        assert self._writer is not None  # noqa: S101 - _connect() succeeded
        command_id = self._next_id()
        self._answered = False
        self._writer.write(self._encode(command_id, EXECCOMMAND, command))
        await self._writer.drain()
        command_id = self._answer_id(command_id)
        for _ in range(MAX_PACKETS):
            packet_id, packet_type, body = await self._read_packet(self._timeout)
            self._answered = True
            if self._ignores_ids:
                command_id = packet_id  # a late answer closes the connection, so none is left over
            if packet_id == command_id and (packet_type == RESPONSE_VALUE or self._previous_id):
                return body.decode("utf-8", errors="replace")
            # left over from an earlier exchange
        raise ProtocolError(M("The server's answer is too long."))

    async def _exchange_in_turn(self, command: str) -> str:
        """Send ``command`` alone, and an end marker only if there may be more of its answer."""
        assert self._writer is not None  # noqa: S101 - _connect() succeeded
        command_id, marker_id = self._next_id(), self._next_id()
        self._answered = False
        self._writer.write(self._encode(command_id, EXECCOMMAND, command))
        await self._writer.drain()
        chunks: list[bytes] = []
        size = 0
        for _ in range(MAX_PACKETS):
            packet_id, _type, body = await self._read_packet(self._timeout)
            self._answered = True
            if packet_id == marker_id:
                break
            if packet_id != command_id:
                continue  # left over from an earlier exchange
            size += len(body) + PACKET_OVERHEAD
            if size > MAX_RESPONSE_BYTES:
                raise ProtocolError(M("The server's answer is too long."))
            chunks.append(body)
            if len(chunks) == 1:
                if len(body) < FULL_PACKET:  # bytes; a full packet has as many characters
                    break
                self._writer.write(self._encode(marker_id, UNKNOWN_REQUEST, ""))
                await self._writer.drain()
        else:
            raise ProtocolError(M("The server's answer is too long."))
        return b"".join(chunks).decode("utf-8", errors="replace")

    async def _exchange_marked(self, command: str, marker_type: int, marker: str) -> str:
        """Send ``command`` and an end marker the server answers with the marker's id. A mirrored
        one arrives twice; the second is skipped by its id during the next exchange."""
        assert self._writer is not None  # noqa: S101 - _connect() succeeded
        command_id, marker_id = self._next_id(), self._next_id()
        self._answered = False
        self._writer.write(self._encode(command_id, EXECCOMMAND, command))
        self._writer.write(self._encode(marker_id, marker_type, marker))
        await self._writer.drain()
        chunks: list[bytes] = []
        size = 0
        for _ in range(MAX_PACKETS):
            packet_id, _type, body = await self._read_packet(self._timeout)
            if packet_id not in (command_id, marker_id):
                continue  # left over from the last exchange, so no sign that this one was read
            self._answered = True
            if packet_id == marker_id:
                return b"".join(chunks).decode("utf-8", errors="replace")
            size += len(body) + PACKET_OVERHEAD
            if size > MAX_RESPONSE_BYTES:
                break
            chunks.append(body)
        raise ProtocolError(M("The server's answer is too long."))
