"""The relatives of the Quake 3 protocol: QuakeWorld (MVDSV) and DarkPlaces (Xonotic), and the
status answers of Quake II and QuakeWorld.

All of them use UDP on the game port with ``FF FF FF FF`` in front, like Quake 3
(transports/quake3.py). As measured (docs/games/quake.md, docs/protocols/quake.md):

* Quake II and QuakeWorld answer ``status``: the info string and one line per player. Quake II puts
  ``print\\n`` in front, QuakeWorld the letter ``n``.
* QuakeWorld's RCON output comes in packets that begin with ``n`` and end with a zero byte. MVDSV
  does not take the password as it is (``sv_crypt_rcon 1``, the default), but a SHA-1 over the
  command, the password and the time. The clocks may be a minute apart.
* DarkPlaces takes an HMAC-MD4 of the command and a challenge the server has just given out. That
  works with every value of ``rcon_secure``; Xonotic does not take a plain password at all.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
import struct
import time
from collections.abc import Sequence
from typing import ClassVar

from lanpilot.core.adapters import AuthenticationError, ProtocolError, ServerUnreachableError
from lanpilot.core.transports.quake3 import (
    HEADER,
    MAX_STATUS_PLAYERS,
    PRINT,
    STATUS_PLAYER,
    Conversation,
    Quake3Rcon,
    StatusPlayer,
    StatusResponse,
    exchange,
    parse_info_string,
    strip_colors,
)
from lanpilot.i18n import M

QUAKEWORLD_PRINT = b"n"
CHALLENGE = re.compile(rb"challenge ([!-~]{1,64})")  # an answer to getchallenge
RATE_WINDOW_SECONDS = 1.1  # MVDSV counts the commands of a second (sv_rconlim)
DENIED = "server denied rcon access"
# QuakeWorld: user id, frags, minutes, ping, name, skin and two colours. A spectator's name begins
# with "\s\" and its frags are -9999 or its ping is negative.
QUAKEWORLD_PLAYER = re.compile(
    rb'(\d{1,9}) (-?\d{1,9}|S) (-?\d{1,9}) (-?\d{1,9}) "([^"]*)" "[^"]*" -?\d{1,4} -?\d{1,4}.*'
)
SPECTATOR = b"\\s\\"


def quake_text(data: bytes) -> str:
    """Text of the first Quake engine. Its font has every letter a second time, 128 places
    further on and in brown, plus golden digits and brackets."""
    out = []
    for byte in data:
        low = byte & 127
        if byte in (9, 10):  # but not their brown copies: a name could forge a line with them
            out.append(chr(byte))
            continue
        if 18 <= low <= 27:
            out.append(chr(low + 30))  # golden digits
        elif low in (16, 17):
            out.append("[]"[low - 16])
        elif low in (5, 14, 15, 28):
            out.append(".")  # the dots of the font
        elif 32 <= low < 127:
            out.append(chr(low))
        elif low:
            out.append("#" if low == 11 else "_")
    return "".join(out)


def parse_quake2_status(datagram: bytes) -> StatusResponse:
    prefix = HEADER + PRINT + b"\\"
    if not datagram.startswith(prefix):
        raise ProtocolError(M("The server's status answer could not be read."))
    lines = datagram[len(prefix) - 1 :].decode("latin-1").split("\n")
    matches = (STATUS_PLAYER.fullmatch(line.strip()) for line in lines[1 : MAX_STATUS_PLAYERS + 1])
    players = [StatusPlayer(int(m[1]), int(m[2]), m[3]) for m in matches if m]
    return StatusResponse(parse_info_string(lines[0]), players)


def parse_quakeworld_status(datagram: bytes) -> StatusResponse:
    """Players only: spectators are left out."""
    prefix = HEADER + QUAKEWORLD_PRINT + b"\\"
    if not datagram.startswith(prefix):
        raise ProtocolError(M("The server's status answer could not be read."))
    lines = datagram[len(prefix) - 1 :].rstrip(b"\x00").split(b"\n")
    players = []
    for line in lines[1 : MAX_STATUS_PLAYERS + 1]:
        match = QUAKEWORLD_PLAYER.fullmatch(line.strip())
        if match and match[2] != b"S" and not match[5].startswith(SPECTATOR):
            players.append(StatusPlayer(int(match[2]), int(match[4]), quake_text(match[5])))
    return StatusResponse(parse_info_string(quake_text(lines[0])), players)


async def ask_status(host: str, port: int, seconds: float = 3.0) -> bytes:
    """What the server says to ``status``, the query of Quake II and QuakeWorld."""
    answers = await exchange(
        host, port, b"status\n", first_answer_seconds=seconds, quiet_seconds=0, single=True
    )
    return answers[0]


def _join(datagrams: Sequence[bytes]) -> list[bytes]:
    prefix = HEADER + QUAKEWORLD_PRINT
    return [data[len(prefix) :].rstrip(b"\x00") for data in datagrams if data.startswith(prefix)]


class QuakeWorldRcon(Quake3Rcon):
    """``encrypted`` is what the server has in ``sv_crypt_rcon``."""

    refusal: ClassVar[str] = M(
        "The server refused the RCON password. Check also that its clock is right: it only takes "
        "commands that are less than a minute old."
    )
    encrypted = True

    async def _transmit(self, command: str, first_answer_seconds: float) -> list[bytes]:
        datagrams = await super()._transmit(command, first_answer_seconds)
        if self._text(datagrams).startswith("Bad rcon"):
            # Also what the server says when it got too many commands in a second, from anyone.
            await asyncio.sleep(RATE_WINDOW_SECONDS)
            datagrams = await super()._transmit(command, first_answer_seconds)
        return datagrams

    def _packet(self, command: str) -> bytes:
        # The server puts the hash together from the words of the command, so we do as well.
        words = split_words(command)
        if not self.encrypted:
            return f"rcon {self._password} {command}\n".encode()
        stamp = struct.pack("<Q", int(time.time())).hex().upper()
        said = f"rcon {self._password}{stamp} " + "".join(f"{word} " for word in words)
        digest = hashlib.sha1(said.encode(), usedforsecurity=False).hexdigest().upper()
        return f"rcon {digest}{stamp} {command}\n".encode()

    @staticmethod
    def _parts(datagrams: list[bytes]) -> list[bytes]:
        return _join(datagrams)

    def _text(self, datagrams: list[bytes]) -> str:
        return quake_text(b"".join(self._parts(datagrams)))


def split_words(command: str) -> list[str]:
    """A command in words as the engine sees them: quotation marks hold spaces together, and ``//``
    in front of a word ends the line."""
    words = []
    for match in re.finditer(r'"([^"]*)"?|\S+', command):
        if match[0].startswith("//"):
            break
        words.append(match[0] if match[1] is None else match[1])
    return words


class DarkPlacesRcon(Quake3Rcon):
    async def _transmit(self, command: str, first_answer_seconds: float) -> list[bytes]:
        conversation = await Conversation.open(self._host, self._port)
        try:
            answers = await conversation.ask(
                HEADER + b"getchallenge",
                first_answer_seconds=self._first_answer_seconds,
                quiet_seconds=0,
                single=True,
            )
            if not answers:
                raise ServerUnreachableError(M("The server did not answer."))
            match = CHALLENGE.match(answers[0], len(HEADER))
            if match is None:
                raise ProtocolError(M("The server's answer could not be read."))
            said = match[1] + b" " + command.encode()
            digest = hmac_md4(self._password.encode(), said)
            return await conversation.ask(
                HEADER + b"srcon HMAC-MD4 CHALLENGE " + digest + b" " + said,
                first_answer_seconds=first_answer_seconds,
                quiet_seconds=self._quiet_seconds,
            )
        finally:
            conversation.close()

    @staticmethod
    def _parts(datagrams: list[bytes]) -> list[bytes]:
        return _join(datagrams)

    async def _send(self, command: str, first_answer_seconds: float | None) -> list[bytes]:
        datagrams = await super()._send(command, first_answer_seconds)
        if not datagrams and await self._transmit("echo", self._first_answer_seconds):
            # The password is right, and the command got no answer all the same.
            raise ServerUnreachableError(M("The server did not answer."))
        # Every command gets at least an empty packet. A wrong password gets nothing on Xonotic
        # 0.8.6, and a word about it on newer engines.
        if not datagrams or DENIED in strip_colors(self._text(datagrams[:1])):
            self._refused = True
            raise AuthenticationError(self.refusal)
        return datagrams


class WarforkRcon(Quake3Rcon):
    """Quake 3's, but every answer begins with a line that names the sender (``sv_showRcon``)."""

    @staticmethod
    def _parts(datagrams: list[bytes]) -> list[bytes]:
        parts = Quake3Rcon._parts(datagrams)
        if parts and parts[0].startswith(b"Rcon Packet "):
            parts[0] = parts[0].partition(b"\n")[2]
        return parts


# --- MD4 (RFC 1320), which OpenSSL no longer offers ----------------------------------------

_MASK = 0xFFFFFFFF
_ROUNDS = (
    (0x00000000, tuple(range(16)), (3, 7, 11, 19)),
    (0x5A827999, (0, 4, 8, 12, 1, 5, 9, 13, 2, 6, 10, 14, 3, 7, 11, 15), (3, 5, 9, 13)),
    (0x6ED9EBA1, (0, 8, 4, 12, 2, 10, 6, 14, 1, 9, 5, 13, 3, 11, 7, 15), (3, 9, 11, 15)),
)


def md4(data: bytes) -> bytes:
    message = data + b"\x80" + bytes(-(len(data) + 9) % 64) + struct.pack("<Q", 8 * len(data))
    state = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476]
    for start in range(0, len(message), 64):
        block = struct.unpack_from("<16I", message, start)
        a, b, c, d = state
        for number, (constant, order, shifts) in enumerate(_ROUNDS):
            for step, index in enumerate(order):
                if number == 0:
                    mixed = (b & c) | (~b & d)
                elif number == 1:
                    mixed = (b & c) | (b & d) | (c & d)
                else:
                    mixed = b ^ c ^ d
                total = (a + mixed + block[index] + constant) & _MASK
                shift = shifts[step % 4]
                a, b, c, d = d, ((total << shift) | (total >> (32 - shift))) & _MASK, b, c
        state = [(old + new) & _MASK for old, new in zip(state, (a, b, c, d), strict=True)]
    return struct.pack("<4I", *state)


class _Md4:
    """MD4 in the form ``hmac`` asks for."""

    digest_size = 16
    block_size = 64
    name = "md4"

    def __init__(self, data: bytes = b"") -> None:
        self._data = data

    def update(self, data: bytes) -> None:
        self._data += data

    def copy(self) -> _Md4:
        return _Md4(self._data)

    def digest(self) -> bytes:
        return md4(self._data)


def hmac_md4(key: bytes, message: bytes) -> bytes:
    return hmac.new(key, message, _Md4).digest()  # type: ignore[arg-type]
