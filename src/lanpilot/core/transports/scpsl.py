"""SCP: Secret Laboratory: the "query" of the dedicated server, its encrypted console over TCP.

Measured on server 14.2.9, byte for byte in docs/protocols/scpsl.md. What to know:

* Every frame is its length (two bytes, big endian), a nonce of 32 bytes and the message under
  AES-256-GCM. The key is the SHA-256 of the password, so a wrong one shows as
  ``Decryption failed!``, which comes in clear text and **without** its length.
* The server greets with its clock and a challenge, in clear text. It refuses messages whose time
  is more than two minutes off; LANPilot goes by the server's clock, so the two need not agree.
* It hangs up after ten seconds without a message.
* A command has no mark at the end of its answer, and some have no answer. LANPilot asks for help
  on a random word behind them; commands are carried out in order.
* A server without players ticks about once per second, and so slowly it answers. Questions that
  belong together are therefore sent together.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
import struct
import time
from collections.abc import Sequence
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from lanpilot.core.adapters import (
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.core.transports.textconsole import MAX_ANSWER_BYTES, TextConsole, check_line
from lanpilot.i18n import M

GREETING = struct.Struct(">Hq24sH")  # largest frame, clock, challenge, milliseconds until hang-up
LOGIN = struct.Struct(">Hq24sB")  # largest frame, clock, challenge, flags
HEAD = struct.Struct(">IqB")  # number, clock, kind
NONCE_BYTES = 32
TAG_BYTES = 16
MAX_FRAME = 0xFFFF
MAX_COMMAND_BYTES = 2000  # the server's buffer has at least 3072

COMMAND = 0
#: Kinds of answers: of the console, and of the "remote admin", where commands begin with "/".
CONSOLE, FAILED, NOTICE, ADMIN, ADMIN_REFUSED = 0, 1, 2, 4, 5

FULL = b"Query server is full."
WRONG_PASSWORD = b"Decryption failed!"
ACCEPTED = "Authentication successful!"
# In front of every answer to a command that begins with "/".
COMMAND_NAME = re.compile(r"[^\s#]{1,64}#")


@dataclass(frozen=True)
class Reply:
    kind: int
    text: str

    @property
    def refused(self) -> bool:
        return self.kind in (FAILED, ADMIN_REFUSED)

    @property
    def plain(self) -> str:
        """The text without the name of the command in front."""
        if self.kind in (ADMIN, ADMIN_REFUSED):
            return COMMAND_NAME.sub("", self.text, count=1)
        return self.text


def key_of(password: str) -> bytes:
    return hashlib.sha256(password.encode()).digest()


def seal(cipher: AESGCM, message: bytes) -> bytes:
    nonce = secrets.token_bytes(NONCE_BYTES)
    data = nonce + cipher.encrypt(nonce, message, None)
    return struct.pack(">H", len(data)) + data


def unseal(cipher: AESGCM, data: bytes) -> bytes:
    """The message of a frame without its length. Raises ``InvalidTag`` for another key."""
    if len(data) < NONCE_BYTES + TAG_BYTES:
        raise InvalidTag
    return cipher.decrypt(data[:NONCE_BYTES], data[NONCE_BYTES:], None)


class ScpslConsole(TextConsole):
    idle_seconds = 7.0

    def __init__(self, host: str, port: int, password: str, *, seconds: float = 8.0) -> None:
        super().__init__(host, port, password, seconds=seconds)
        self._cipher = AESGCM(key_of(password))
        self._clock = 0.0  # what to add to the monotonic clock to get the server's
        self._sent = 0
        self._received = 0

    # --- frames --------------------------------------------------------------------------

    def _now(self) -> int:
        return int(time.monotonic() + self._clock)

    async def _log_in(self) -> None:
        size = await self._bytes(2)
        if size != struct.pack(">H", GREETING.size):
            if FULL.startswith(size) and await self._bytes(len(FULL) - 2) == FULL[2:]:
                raise ServerUnreachableError(M("Too many others are connected to the server."))
            raise _other()
        _most, clock, challenge, _patience = GREETING.unpack(await self._bytes(GREETING.size))
        self._clock = clock - time.monotonic()
        self._sent = self._received = 0
        await self._write(LOGIN.pack(MAX_FRAME, self._now(), challenge, 0))
        try:
            answer = await self._reply()
        except asyncio.IncompleteReadError as exc:
            # The first two bytes of the sentence were taken for a length.
            if exc.partial == WRONG_PASSWORD[2:]:
                raise self._refuse() from None
            raise
        if answer != Reply(NOTICE, ACCEPTED):
            raise _other()

    async def _write(self, *messages: bytes) -> None:
        assert self._writer is not None  # noqa: S101 - only called while connected
        self._writer.write(b"".join(seal(self._cipher, message) for message in messages))
        await self._writer.drain()

    async def _ask(self, *commands: str) -> None:
        messages = []
        for command in commands:
            self._sent += 1
            messages.append(
                HEAD.pack(self._sent, self._now(), COMMAND) + command.encode("utf-8", "replace")
            )
        await self._write(*messages)

    async def _reply(self) -> Reply:
        (size,) = struct.unpack(">H", await self._bytes(2))
        try:
            message = unseal(self._cipher, await self._bytes(size))
            number, _clock, kind = HEAD.unpack_from(message)
        except (InvalidTag, struct.error) as exc:
            raise _other() from exc
        if number <= self._received:
            raise _other()  # somebody plays back what the server said before
        self._received = number
        return Reply(kind, message[HEAD.size :].decode("utf-8", "replace"))

    # --- commands ------------------------------------------------------------------------

    async def execute(self, *commands: str) -> list[Reply]:
        """Run commands and return everything the server answers to them, in order. Callers check
        the parts they build a command from."""
        self._check(commands)
        word = f"lanpilot{secrets.token_hex(8)}"
        last = Reply(CONSOLE, f"Help for {word} isn't available!")

        async def exchange() -> list[Reply]:
            await self._ask(*commands, f"help {word}")
            replies: list[Reply] = []
            size = 0
            while (reply := await self._reply()) != last:
                self._heard = True
                size += len(reply.text)
                if size > MAX_ANSWER_BYTES:
                    raise ProtocolError(M("The server's answer is too long."))
                replies.append(reply)
            self._heard = True
            return replies

        return await self._run(exchange)

    async def execute_last(self, command: str) -> Reply:
        """Run a command behind which the server may not answer any more: one answer is enough,
        and the connection is closed."""
        self._check((command,))

        async def exchange() -> Reply:
            await self._ask(command)
            return await self._reply()

        try:
            return await self._run(exchange)
        finally:
            await self.close()

    @staticmethod
    def _check(commands: Sequence[str]) -> None:
        for command in commands:
            check_line(command, MAX_COMMAND_BYTES)
            if len(command.encode("utf-8", "surrogatepass")) > MAX_COMMAND_BYTES:
                raise CommandRejectedError(
                    M("The command is empty, too long or contains a line break.")
                )


def _other() -> ProtocolError:
    return ProtocolError(M("This is not the query port of SCP: Secret Laboratory."))
