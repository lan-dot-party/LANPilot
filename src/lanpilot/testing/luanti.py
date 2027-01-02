"""Simulator of a Luanti server, the way the measured one behaved (docs/games/survival.md,
docs/protocols/luanti.md).

    async with LuantiSimulator() as server:
        adapter = LuantiAdapter(LuantiConnection(host="127.0.0.1", port=server.port,
            password="secret"))

The player named ``server.admin`` has all privileges. Players are created when they join first,
with the password they bring. The server is there again at once after it was ended.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import struct
import time
from collections.abc import Callable
from types import TracebackType
from typing import Self

from lanpilot.core.transports import luanti as transport
from lanpilot.core.transports.luanti import (
    GENERATOR,
    MULTIPLIER,
    PRIME,
    Link,
    Reader,
    block,
    digest,
    long,
    proof,
    short,
    to_number,
    wide_text,
)

LOOPBACK = "127.0.0.1"
Address = tuple[str, int]
COMMANDS = {
    "ban": ("[<name>]", "Ban the IP of a player or show the ban list", "ban"),
    "days": ("", "Show day count since world creation", ""),
    "help": ("[all | privs | <cmd>] [-t]", "Get help for commands: all or one", ""),
    "kick": ("<name> [<reason>]", "Kick a player", "kick"),
    "me": ("<action>", "", "shout"),
    "set": ("([-n] <name> <value>) | <name>", "Set or read a setting", "server"),
    "shutdown": ("[<delay_in_seconds> | -1] [-r] [<message>]", "Shutdown server", "server"),
    "status": ("", "Show server status", ""),
}


def translated(text: str, *values: str) -> str:
    """A text of the game with its values, marked for translation."""
    for number, value in enumerate(values, 1):
        text = text.replace(f"@{number}", f"\x1bF{value}\x1bE")
    return f"\x1b(T@__builtin){text}\x1bE"


class SrpServer:
    """The server's side of the login."""

    def __init__(self, name: str, salt: bytes, known: bytes, first: bytes) -> None:
        theirs, verifier = to_number(first), to_number(known)
        secret = secrets.randbits(512)
        public = (MULTIPLIER * verifier + pow(GENERATOR, secret, PRIME)) % PRIME
        mixed = to_number(digest(long(theirs), long(public)))
        shared = pow(theirs * pow(verifier, mixed, PRIME), secret, PRIME)
        self.challenge = short(public)
        self.expected = proof(name, salt, theirs, public, shared)


class Visitor:
    def __init__(self, server: LuantiSimulator, address: Address) -> None:
        self.server = server
        self.address = address
        self.name = ""
        self.login: SrpServer | None = None
        self.accepted = False
        self.ready = False
        self.allowance = server.allowance
        self.counted = time.monotonic()
        self.link = Link(
            self.receive, self.ended, peer=transport.SERVER, wanted=lambda message: True
        )
        self.link.start(lambda data: server.transmit(data, address))

    def ended(self) -> None:
        self.server.left(self)

    def tell(self, text: str, kind: int = 0) -> None:
        body = bytes((1, kind)) + wide_text("") + wide_text(text)
        self.link.send(transport.SAID, body + struct.pack(">Q", 1_800_000_000))

    def deny(self, reason: int, text: str = "") -> None:
        self.link.send(transport.DENIED, bytes((reason,)) + block(text.encode()) + b"\x00")
        self.link.goodbye()

    def receive(self, message: int, body: bytes) -> None:
        data = Reader(body)
        if message == transport.INIT:
            self.server.hello(self, data)
        elif message == transport.FIRST_SRP:
            self.server.accounts[self.name] = (data.block(), data.block())
            self.accept()
        elif message == transport.SRP_A:
            salt, known = self.server.accounts[self.name]
            self.login = SrpServer(self.name, salt, known, data.block())
            self.link.send(transport.SRP_SALT_B, block(salt) + block(self.login.challenge))
        elif message == transport.SRP_M:
            self.server.logins += 1
            if self.login is not None and data.block() == self.login.expected:
                self.accept()
            else:
                self.deny(transport.WRONG_PASSWORD)
        elif message == transport.INIT2 and self.accepted:
            for described in (0x3D, 0x3A):  # all items and blocks, in many pieces
                self.link.send(described, bytes(20_000))
        elif message == transport.READY and self.accepted:
            self.server.joined(self)
        elif not self.ready:
            return
        elif message == transport.LEAVE_CHANNEL:
            name = data.block()
            if name.decode() != self.server.ignored_mark:
                self.link.send(
                    transport.CHANNEL_SIGNAL, bytes((transport.NOT_A_MEMBER,)) + block(name)
                )
        elif message == transport.CHAT:
            self.chat(data.wide_text())

    def accept(self) -> None:
        self.accepted = True
        self.link.send(transport.ACCEPTED, bytes(28))

    def chat(self, text: str) -> None:
        now = time.monotonic()
        self.allowance = min(8.0, self.allowance + (now - self.counted) * self.server.per_second)
        self.counted = now
        if self.allowance < 1:
            self.server.refused += 1
            self.tell(
                "You cannot send more messages. You are limited to 8 messages per 10 seconds.",
                transport.SYSTEM,
            )
            return
        self.allowance -= 1
        self.server.chat(self, text.strip())


class LuantiSimulator(asyncio.DatagramProtocol):
    def __init__(self, *, admin: str = "lanpilot") -> None:
        self.admin = admin
        self.port = 0
        self.settings = {"max_users": "4", "server_name": "LAN world", "name": admin}
        self.accounts: dict[str, tuple[bytes, bytes]] = {}
        self.visitors: dict[Address, Visitor] = {}
        #: Players the test has put there.
        self.others: list[str] = []
        self.kicked: list[tuple[str, str]] = []
        self.said: list[str] = []
        self.commands: list[str] = []
        self.logins = 0
        self.joins = 0
        self.refused = 0
        self.stops = 0
        #: How many chat lines a new player may send at once, and then per second.
        self.allowance = 100.0
        self.per_second = 100.0
        #: Kicks nobody and says so.
        self.keeps_players = False
        #: A mod has replaced the answer to /status.
        self.status_line = ""
        #: Said to everybody in front of every answer, as if by a player at that moment.
        self.news: list[str] = []
        self.ignored_mark = ""
        self.ways: int | None = None
        #: Turns everybody away with this reason and text.
        self.turned_away: tuple[int, str] | None = None
        #: Decides whether the next datagram from or to the server is lost.
        self.lost: Callable[[], bool] = lambda: False
        self._transport: asyncio.DatagramTransport | None = None

    async def __aenter__(self) -> Self:
        loop = asyncio.get_running_loop()
        self._transport, _ = await loop.create_datagram_endpoint(
            lambda: self, local_addr=(LOOPBACK, 0)
        )
        self.port = int(self._transport.get_extra_info("sockname")[1])
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.forget()
        assert self._transport is not None
        self._transport.close()

    def forget(self) -> None:
        """As if the process had been killed: nobody is told."""
        for visitor in list(self.visitors.values()):
            visitor.link.end()

    # --- connections -----------------------------------------------------------------------

    def transmit(self, data: bytes, address: Address) -> None:
        if self._transport is not None and not self._transport.is_closing() and not self.lost():
            self._transport.sendto(data, address)

    def datagram_received(self, data: bytes, addr: Address) -> None:
        if self.lost():
            return
        visitor = self.visitors.get(addr)
        if visitor is None:
            if data[4:6] != b"\x00\x00":
                return  # somebody from before the restart
            visitor = self.visitors[addr] = Visitor(self, addr)
            visitor.link.give(len(self.visitors) + 1)
        visitor.link.feed(data)

    def hello(self, visitor: Visitor, data: Reader) -> None:
        data.take(3)
        oldest, newest, name = data.number("H"), data.number("H"), data.text()
        if self.turned_away is not None:
            visitor.deny(*self.turned_away)
        elif not oldest <= 54 or newest < 37:
            visitor.deny(transport.WRONG_VERSION)
        elif name in self.names():
            visitor.deny(transport.ALREADY_THERE)
        elif len(self.names()) >= int(self.settings["max_users"]) and name != self.admin:
            visitor.deny(transport.FULL)
        else:
            visitor.name = name
            known = transport.WITH_SRP if name in self.accounts else transport.NEW_NAME
            ways = known if self.ways is None else self.ways
            visitor.link.send(
                transport.HELLO, struct.pack(">BHHI", 29, 0, min(newest, 54), ways) + block(b"")
            )

    def names(self) -> list[str]:
        return [item.name for item in self.visitors.values() if item.ready] + self.others

    def privileges(self, name: str) -> list[str]:
        return ["interact", "shout"] + (["ban", "kick", "server"] if name == self.admin else [])

    def _players(self, kind: int, names: list[str]) -> None:
        body = struct.pack(">BH", kind, len(names))
        body += b"".join(block(name.encode()) for name in names)
        for visitor in self.visitors.values():
            if visitor.ready:
                visitor.link.send(transport.PLAYERS, body)

    def joined(self, visitor: Visitor) -> None:
        self.joins += 1
        self._players(transport.JOINED, [visitor.name])
        visitor.ready = True
        names = self.privileges(visitor.name)
        visitor.link.send(
            transport.PRIVILEGES,
            struct.pack(">H", len(names)) + b"".join(block(name.encode()) for name in names),
        )
        body = b"".join(block(name.encode()) for name in self.names())
        visitor.link.send(
            transport.PLAYERS, struct.pack(">BH", transport.LISTED, len(self.names())) + body
        )
        self.everybody("*** " + translated("@1 joined the game.", visitor.name))

    def left(self, visitor: Visitor) -> None:
        self.visitors.pop(visitor.address, None)
        if visitor.ready:
            self.leave(visitor.name)

    def enter(self, name: str) -> None:
        self.others.append(name)
        self._players(transport.JOINED, [name])

    def leave(self, name: str) -> None:
        if name in self.others:
            self.others.remove(name)
        self._players(transport.LEFT, [name])

    # --- chat ------------------------------------------------------------------------------

    def everybody(self, text: str) -> None:
        for visitor in self.visitors.values():
            if visitor.ready:
                visitor.tell(text)

    def chat(self, visitor: Visitor, text: str) -> None:
        for line in self.news:
            self.everybody(line)
        if not text.startswith("/"):
            self.said.append(text)
            self.everybody(f"<{visitor.name}> {text}")
            return
        self.commands.append(text)
        name, _, rest = text[1:].partition(" ")
        known = COMMANDS.get(name)
        if known is None:
            visitor.tell("-!- " + translated("Invalid command: @1", name))
        elif known[2] and known[2] not in self.privileges(visitor.name):
            text = "You don't have permission to run this command (missing privileges: @1)."
            visitor.tell(translated(text, known[2]))
        else:
            answer = self.run(name, rest.strip())
            if answer:
                visitor.tell(answer)

    def run(self, name: str, rest: str) -> str:
        if name == "status":
            names = ", ".join(sorted(self.names()))
            return self.status_line or (
                "# Server: version: 5.18.0 | game: Minetest Game | uptime: 3min 48s | "
                f"max lag: 0.124s | clients: {names}"
            )
        if name == "set":
            key, _, value = rest.partition(" ")
            if value:
                self.settings[key] = value
            return translated("@1 = @2", key, self.settings.get(key, "<not set>"))
        if name == "kick":
            who, _, reason = rest.partition(" ")
            if who not in self.others or self.keeps_players:
                return translated("Failed to kick player @1.", who)
            self.kicked.append((who, reason))
            self.leave(who)
            return translated("Kicked @1.", who)
        if name == "help":
            return self._help(rest)
        if name == "shutdown" and not rest.startswith("-1"):
            self.stops += 1
            self.everybody("*** " + translated("Server shutting down (operator request)."))
            for visitor in list(self.visitors.values()):
                visitor.deny(transport.SHUTDOWN, "Server shutting down.")
        return ""

    @staticmethod
    def _help(rest: str) -> str:
        if not re.search(r"(?:^| )-t", rest):
            return ""  # opens a window in the game
        lines = [
            f"\x1b(c@#00ffff)/{name}\x1b(c@#fff)"
            + (" " + translated(usage) if usage else "")
            + (": " + translated(text) if text else "")
            for name, (usage, text, _) in COMMANDS.items()
        ]
        return translated("Available commands:") + "\n" + "\n".join(lines)
