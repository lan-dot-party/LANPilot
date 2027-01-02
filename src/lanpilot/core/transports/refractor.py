"""The remote console of Battlefield 1942 and Battlefield Vietnam (TCP, usually port 4711).

Found in the servers' own programs and measured on versions 1.612 and 1.21, byte for byte in
docs/protocols/battlefield.md. What to know:

* The server greets with ten bytes. User name and password are sent XORed with them, each as its
  length, the bytes and a zero byte that is *not* XORed. So a letter that equals its byte of the
  key becomes a zero and cuts the word off: **up to every tenth login with the right password
  would fail.** The client sees that beforehand and asks for another key. The server makes the
  keys from the time in seconds, so that takes a second.
* A message is a number of texts, a text its length and bytes with a zero at the end. The first
  text names the service and whether an answer is unwanted ("ConsoleMessage 0"), the second is the
  command. Every command is answered, those without output with an empty text.
* The server closes all connections when it loads another map, and refuses new ones until then.
* Nothing protects the password or the commands from people who can listen to the network.
"""

from __future__ import annotations

import asyncio
import contextlib
import struct

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.i18n import M

NUMBER = struct.Struct("<I")
KEY_LENGTH = 10
SERVICE = b"ConsoleMessage 0"
ACCEPTED = b"\x01"
NEWS = "Msg : "
# The server takes 32 bytes of user name and password, the zero at the end included.
MAX_LOGIN_BYTES = 31
MAX_COMMAND_BYTES = 1000
MAX_ANSWER_BYTES = 256 * 1024
MAX_TEXTS = 1000
NEW_KEY_SECONDS = 1.1
KEY_TRIES = 8
#: The games' texts; byte values without a letter stay what they are.
ENCODING = "latin-1"


class _ClosedError(Exception):
    """The server closed the connection."""


def hidden(word: bytes, key: bytes) -> bytes | None:
    """``word`` for the login, or ``None`` if the server would misread it with this key."""
    mixed = bytes(letter ^ key[place % len(key)] for place, letter in enumerate(word))
    return None if 0 in mixed else NUMBER.pack(len(mixed) + 1) + mixed + b"\0"


def message(*texts: bytes) -> bytes:
    parts = b"".join(NUMBER.pack(len(item) + 1) + item + b"\0" for item in texts)
    return NUMBER.pack(len(texts)) + parts


class RefractorConsole:
    """A connection that stays open until the server loads another map."""

    def __init__(
        self, host: str, port: int, user: str, password: str, *, seconds: float = 10.0
    ) -> None:
        self._address = (host, port)
        self._user = user
        self._password = password
        self._seconds = seconds
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._refused = False
        self._lock = asyncio.Lock()
        #: Counts the connections. Another number means that another map may have been loaded.
        self.connections = 0

    @property
    def connected(self) -> bool:
        """Whether the connection is open, as far as is known without asking the server."""
        return self._reader is not None and not self._reader.at_eof()

    async def execute(self, command: str) -> str:
        """Run a command and return its answer.

        Callers that build ``command`` from parts must validate the parts; this method only
        rejects what cannot be one command.
        """
        text = command.strip()
        try:
            data = text.encode(ENCODING)
        except UnicodeEncodeError as exc:
            raise CommandRejectedError(
                M("This server only understands Western European letters.")
            ) from exc
        if not text or not text.isprintable():
            raise CommandRejectedError(M("This cannot be sent to the server as one command."))
        if len(data) > MAX_COMMAND_BYTES:
            raise CommandRejectedError(M("The command is too long for the game's protocol."))
        async with self._lock:
            if self.connected:
                # The server may have closed it a moment ago. Then the command was not read.
                with contextlib.suppress(_ClosedError):
                    return await self._ask(data)
            await self._connect()
            try:
                return await self._ask(data)
            except _ClosedError as exc:
                raise ServerUnreachableError(
                    M("The server closed the remote console. It may be loading another map.")
                ) from exc

    async def close(self) -> None:
        writer, self._reader, self._writer = self._writer, None, None
        if writer is not None:
            writer.close()
            with contextlib.suppress(OSError, TimeoutError):
                async with asyncio.timeout(1.0):
                    await writer.wait_closed()

    # --- one connection ------------------------------------------------------------------

    async def _ask(self, command: bytes) -> str:
        assert self._writer is not None  # noqa: S101 - see execute()
        done = False
        try:
            async with asyncio.timeout(self._seconds):
                self._writer.write(message(SERVICE, command))
                await self._writer.drain()
                # With the server's messages switched on (admin.enableConsoleInfoServer, for all
                # connections) they come behind the answer, or alone.
                while (texts := await self._texts())[0].startswith(NEWS):
                    pass
            done = True
        except TimeoutError as exc:
            raise ServerUnreachableError(M("The server stopped answering.")) from exc
        except OSError as exc:
            raise _ClosedError from exc
        finally:
            if not done:  # what comes later would be taken for the next answer
                await self.close()
        return texts[0]

    async def _texts(self) -> list[str]:
        count = await self._number()
        if not 0 < count <= MAX_TEXTS:
            raise ProtocolError(M("The server sent a malformed answer."))
        texts, left = [], MAX_ANSWER_BYTES
        for _ in range(count):
            length = await self._number()
            left -= length
            if left < 0:
                raise ProtocolError(M("The server's answer is too long."))
            texts.append((await self._read(length)).rstrip(b"\0").decode(ENCODING))
        return texts

    async def _number(self) -> int:
        return int(NUMBER.unpack(await self._read(NUMBER.size))[0])

    async def _read(self, length: int) -> bytes:
        assert self._reader is not None  # noqa: S101 - see execute()
        try:
            return await self._reader.readexactly(length)
        except (asyncio.IncompleteReadError, ConnectionError) as exc:
            raise _ClosedError from exc

    async def _connect(self) -> None:
        await self.close()
        if self._refused:
            raise AuthenticationError(
                M(
                    "The server refused the user name or the password. Edit the server to enter "
                    "others."
                )
            )
        user, password = self._login_words()
        for attempt in range(KEY_TRIES):
            if attempt:
                await asyncio.sleep(NEW_KEY_SECONDS)
            key = await self._open()
            words = hidden(user, key), hidden(password, key)
            if words[0] is None or words[1] is None:
                await self.close()
                continue
            await self._log_in(words[0] + words[1])
            self.connections += 1
            return
        raise ServerUnreachableError(M("The server did not let LANPilot log in. Try again."))

    def _login_words(self) -> tuple[bytes, bytes]:
        words = []
        for word in (self._user, self._password):
            try:
                data = word.encode(ENCODING)
            except UnicodeEncodeError:
                data = b""
            if not data or b"\0" in data or len(data) > MAX_LOGIN_BYTES:
                raise AuthenticationError(
                    M(
                        "The server cannot have this user name or password: both consist of 1 to "
                        "{count} Western European letters, digits and signs.",
                        count=MAX_LOGIN_BYTES,
                    )
                )
            words.append(data)
        return words[0], words[1]

    async def _open(self) -> bytes:
        try:
            async with asyncio.timeout(self._seconds):
                self._reader, self._writer = await asyncio.open_connection(*self._address)
                return await self._read(KEY_LENGTH)
        except (OSError, _ClosedError) as exc:  # a TimeoutError is an OSError
            await self.close()
            raise ServerUnreachableError(
                M(
                    "Nothing answers on the port of the remote console. It is closed while the "
                    "server loads a map."
                )
            ) from exc

    async def _log_in(self, login: bytes) -> None:
        assert self._writer is not None  # noqa: S101 - see _connect()
        answer = None
        try:
            async with asyncio.timeout(self._seconds):
                # In one piece: the server gives up if it finds only a part of a word.
                self._writer.write(login)
                await self._writer.drain()
                answer = await self._read(1)
        except (OSError, _ClosedError) as exc:
            raise ServerUnreachableError(M("The server stopped answering.")) from exc
        finally:
            if answer != ACCEPTED:
                await self.close()
        if answer != ACCEPTED:
            self._refused = True
            raise AuthenticationError(M("The server refused the user name or the password."))
