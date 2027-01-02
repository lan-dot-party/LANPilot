"""Teeworlds 0.7: the external console ("econ", TCP) and the server's information (UDP).

Measured on server 0.7.5, byte for byte in docs/protocols/teeworlds.md. What to know:

**Console.** Lines of UTF-8 text in clear text. The server asks "Enter password:" and answers
"Authentication successful. …" or "Wrong password 1/3."; after the third it hangs up, and bans the
address if ``ec_bantime`` says so. What is printed on the server comes as
``[time][system]: text``, to everybody who is logged in. A command has no mark at its end, so
LANPilot lets the server repeat a random word with ``echo``.

**Information.** The server answers only who has shown a token it handed out, and hands one out
only for a request of at least 512 bytes. A request may go to a broadcast address, which is how
the game finds servers in the LAN.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import time
from dataclasses import dataclass

from lanpilot.core.adapters import (
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.core.transports.textconsole import TextConsole, check_line
from lanpilot.i18n import M

LINE = re.compile(r"\[\d\d:\d\d:\d\d\]\[([^\]]*)\]: (.*)")
ACCEPTED = "Authentication successful."
REFUSED = "Wrong password"
MAX_LOGIN_LINES = 20
MAX_COMMAND_LENGTH = 1000

NO_TOKEN = b"\xff" * 4
# A control packet (flag 1, shifted by two) without chunks, and the message "token".
_CONTROL = b"\x04\x00\x00"
_TOKEN = b"\x05"
_TOKEN_ROOM = 512
# A packet outside of a connection (flag 8), version 1.
_LOOSE = b"\x21"
_GET_INFO = b"\xff\xff\xff\xffgie3"
_INFO = b"\xff\xff\xff\xffinf3"
MAX_INFO_TEXT = 256


@dataclass(frozen=True)
class Printed:
    """A line the server printed: which part of it, and what."""

    system: str
    text: str


@dataclass(frozen=True)
class TeeworldsInfo:
    version: str
    name: str
    map: str
    game_type: str
    password: bool
    clients: int  # players and spectators
    max_clients: int


class TeeworldsConsole(TextConsole):
    async def _log_in(self) -> None:
        await self._send(self._password)
        for _ in range(MAX_LOGIN_LINES):
            line = await self._line()
            if line.startswith(ACCEPTED):
                return
            if line.startswith(REFUSED):
                raise self._refuse()
        raise ProtocolError(M("This is not the external console of Teeworlds."))

    async def execute(self, command: str) -> list[Printed]:
        """Run a command and return what the server printed meanwhile. Callers check the parts
        they build it from."""
        check_line(command, MAX_COMMAND_LENGTH)
        word = f"lanpilot{secrets.token_hex(8)}"

        async def exchange() -> list[Printed]:
            await self._send(command, f"echo {word}")
            end = Printed("Console", word)
            lines = await self._lines_until(lambda line: _printed(line) == end)
            self._heard = True
            return [item for item in map(_printed, lines) if item is not None]

        return [item for item in await self._run(exchange) if not _is_echo(item, command, word)]


def _printed(line: str) -> Printed | None:
    found = LINE.fullmatch(line)
    return Printed(found[1], found[2]) if found else None


def _is_echo(item: Printed, command: str, word: str) -> bool:
    """Whether the server only repeats what LANPilot sent. It cuts long commands off."""
    if item.system != "server" or not (found := re.match(r"cid=\d+ cmd='", item.text)):
        return False
    said = item.text[found.end() :]
    return said.removesuffix("'") in (command, f"echo {word}") or (
        len(said) > 100 and command.startswith(said)
    )


# --- information ------------------------------------------------------------------------------


def token_request(mine: bytes) -> bytes:
    """Ask for a token; ``mine`` are four bytes that come back in front of every answer."""
    return _CONTROL + NO_TOKEN + _TOKEN + mine + bytes(_TOKEN_ROOM - len(mine))


def read_token(data: bytes, mine: bytes) -> bytes | None:
    """The server's token in the answer to :func:`token_request`."""
    head = _CONTROL + mine + _TOKEN
    return data[len(head) :] if data.startswith(head) and len(data) == len(head) + 4 else None


def info_request(token: bytes, mine: bytes, number: int) -> bytes:
    return _LOOSE + token + mine + _GET_INFO + bytes([number & 0x3F])


def _read_number(data: bytes, place: int) -> tuple[int, int]:
    """A number of Teeworlds: six bits and the sign in the first byte, then seven bits each."""
    byte = data[place]
    place += 1
    value, shift, negative = byte & 0x3F, 6, bool(byte & 0x40)
    while byte & 0x80 and shift < 32:
        byte = data[place]
        place += 1
        value |= (byte & 0x7F) << shift
        shift += 7
    return (~value if negative else value), place


def parse_info(data: bytes, mine: bytes, number: int) -> TeeworldsInfo | None:
    """The answer to :func:`info_request`; ``None`` if the packet is something else."""
    head = _LOOSE + mine
    if not data.startswith(head) or data[9 : 9 + len(_INFO)] != _INFO:
        return None
    place = 9 + len(_INFO)
    try:
        answered, place = _read_number(data, place)
        if answered != number & 0x3F:
            return None
        texts = []
        for _ in range(5):  # version, name, host name, map, game type
            end = data.index(b"\0", place)
            texts.append(data[place : min(end, place + MAX_INFO_TEXT)].decode("utf-8", "replace"))
            place = end + 1
        numbers = []
        for _ in range(6):  # flags, level, players, places, clients, most clients
            value, place = _read_number(data, place)
            numbers.append(value)
    except (IndexError, ValueError) as exc:
        raise ProtocolError(M("The server's status could not be read.")) from exc
    version, name, _host, running, game_type = texts
    flags, _level, _players, _places, clients, most = numbers
    return TeeworldsInfo(
        version, name, running, game_type, bool(flags & 1), max(0, clients), max(0, most)
    )


class _Answers(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.packets: asyncio.Queue[bytes | OSError] = asyncio.Queue(maxsize=32)

    def _put(self, item: bytes | OSError) -> None:
        if not self.packets.full():
            self.packets.put_nowait(item)

    def datagram_received(self, data: bytes, addr: object) -> None:
        self._put(data)

    def error_received(self, exc: Exception) -> None:
        if isinstance(exc, OSError):
            self._put(exc)


async def query_info(host: str, port: int, seconds: float = 2.0) -> TeeworldsInfo:
    """Ask a server about itself. Every packet is sent again if nothing comes."""
    loop = asyncio.get_running_loop()
    mine = secrets.token_bytes(4)
    number = secrets.randbelow(64)
    try:
        transport, answers = await loop.create_datagram_endpoint(_Answers, remote_addr=(host, port))
    except OSError as exc:
        raise ServerUnreachableError(M("The server did not answer the status query.")) from exc
    try:
        request, token = token_request(mine), None
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            transport.sendto(request)
            try:
                async with asyncio.timeout(min(left, seconds / 3)):
                    while True:
                        data = await answers.packets.get()
                        if isinstance(data, OSError):
                            raise ServerUnreachableError(
                                M("The server did not answer the status query.")
                            ) from data
                        if token is None and (token := read_token(data, mine)):
                            request = info_request(token, mine, number)
                            break
                        if token and (info := parse_info(data, mine, number)):
                            return info
            except TimeoutError:
                continue
    finally:
        transport.close()
    raise ServerUnreachableError(M("The server did not answer the status query."))


def quoted(text: str) -> str:
    """``text`` as one word of a command. The characters with a meaning inside of quotation marks
    are replaced, because the server's two parsers do not read them alike."""
    plain = text.replace('"', "'").replace("\\", "/")
    if any(ch in plain for ch in "\r\n\x00"):
        raise CommandRejectedError(M("The command is empty, too long or contains a line break."))
    return f'"{plain}"'
