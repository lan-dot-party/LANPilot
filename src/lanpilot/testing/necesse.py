"""Simulator of a Necesse server, the way the measured one behaved (docs/games/survival.md,
docs/protocols/necesse.md).

    async with NecesseSimulator(owner=123456789012345) as server:
        adapter = NecesseAdapter(NecesseConnection(host="127.0.0.1", port=server.port,
            owner_number="123456789012345"))

Whoever joins with the owner number may run commands. Visitors without a character are named after
their number, LANPilot included. The server is there again at once after it was ended.
"""

from __future__ import annotations

import asyncio
import re
import struct
from collections.abc import Callable
from dataclasses import dataclass
from types import TracebackType
from typing import Self

from lanpilot.core.transports import necesse
from lanpilot.core.transports.necesse import Reader, Writer

LOOPBACK = "127.0.0.1"
Address = tuple[str, int]
COMMANDS = {
    "ban": "<authentication/name>",
    "bans": "",
    "difficulty": "<list/difficulty>",
    "help": "[<page/command>]",
    "kick": "<player> [<message/reason>]",
    "me": "<action>",
    "players": "",
    "say": "<message>",
    "unban": "<authentication/name>",
}


def split(number: int, body: bytes, identifier: int = 7) -> list[bytes]:
    """A packet in parts of 992 bytes, as the server sends large ones."""
    pieces = [body[at : at + 992] for at in range(0, len(body), 992)]
    out = []
    for index, piece in enumerate(pieces):
        head = Writer().flag(True).pack("iHH", identifier, index, len(pieces))
        if index == 0:
            head.pack("H", number).flag(False)
        out.append(bytes(head.data) + piece)
    return out


@dataclass
class Visitor:
    number: int
    name: str
    address: Address | None = None  # None: a player the test has put there
    ping: int = 0


class NecesseSimulator(asyncio.DatagramProtocol):
    def __init__(self, *, owner: int = 123456789012345, password: str = "") -> None:
        self.owner = owner
        self.password = password
        self.version = "1.4.1"
        self.mods = 0
        self.port = 0
        self.slots: list[Visitor | None] = [None] * 6
        self.banned: list[str] = []
        self.chat: list[str] = []
        self.commands: list[str] = []
        self.joined = 0
        self.stops = 0
        #: Said to everybody in front of every answer, as if a player had used /me just then.
        self.news: list[str] = []
        #: The next datagrams that are lost, by the number of their packet.
        self.lost: list[int] = []
        #: Chat has another number in this version of the game.
        self.chat_number = necesse.CHAT
        #: Sends everything in parts.
        self.in_parts = False
        #: Forgets to remove somebody who is kicked.
        self.keeps_players = False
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
        assert self._transport is not None
        self._transport.close()

    def add(self, number: int, name: str, ping: int = 0) -> None:
        self.slots[self.slots.index(None)] = Visitor(number, name, ping=ping)

    def names(self) -> list[str]:
        return [item.name for item in self.slots if item is not None]

    # --- packets ---------------------------------------------------------------------------

    def _send(self, address: Address | None, number: int, body: bytes) -> None:
        if address is None or self._transport is None:
            return
        if number in self.lost:
            self.lost.remove(number)
            return
        parts = [necesse.packet(number, body)]
        if self.in_parts:
            parts = split(number, body)[::-1]
        for part in parts:
            self._transport.sendto(part, address)

    def _tell(self, address: Address | None, text: str) -> None:
        self._send(address, self.chat_number, necesse.chat_body(necesse.EVERYBODY, text))

    def _everybody(self, text: str) -> None:
        for visitor in self.slots:
            if visitor is not None:
                self._tell(visitor.address, text)

    def _goodbye(self, slot: int, code: int) -> None:
        body = Writer().pack("BB", slot, code).block(b"").data
        for visitor in self.slots:
            if visitor is not None:
                self._send(visitor.address, necesse.DISCONNECT, bytes(body))
        self.slots[slot] = None

    def status(self) -> bytes:
        data = Writer().pack("iqBB", 1, -42, len(self.names()), len(self.slots))
        data.flag(bool(self.password)).pack("i", self.mods).text(self.version)
        data.flag(False).pack("BBB", 2, 1, 1)
        return bytes(data.data)

    def datagram_received(self, data: bytes, addr: Address) -> None:
        number, body = struct.unpack_from(">H", data, 1)[0], data[3:]
        if number + 1000 in self.lost:  # on the way to the server
            self.lost.remove(number + 1000)
            return
        if number == necesse.STATUS_REQUEST:
            self._send(addr, necesse.STATUS, self.status())
        elif number == necesse.CONNECT:
            self._connect(addr, Reader(body))
        else:
            slot = next((at for at, v in enumerate(self.slots) if v and v.address == addr), None)
            if slot is None:
                self._send(addr, necesse.NEW_SESSION, b"")
            elif number == necesse.DISCONNECT and body[:2] == bytes((slot, necesse.LEAVING)):
                self._goodbye(slot, necesse.LEAVING)
            elif number == self.chat_number and body[0] == slot:
                self._chat(slot, necesse.read_text(Reader(body[5:])))

    def _connect(self, addr: Address, data: Reader) -> None:
        number, mods, password = data.number("q"), data.number("i"), data.number("i")
        version = data.text()
        code = 0
        known = next((v for v in self.slots if v is not None and v.number == number), None)
        if self.password and password == 0:
            self._send(addr, necesse.PASSWORD_NEEDED, bytes(8))
            return
        if self.password and password != necesse.java_hash(self.password):
            code = necesse.WRONG_PASSWORD
        elif mods != self.mods:
            self._send(addr, necesse.MODS_MISMATCH, b"")
            return
        elif str(number) in self.banned:
            code = necesse.BANNED
        elif version != self.version:
            code = 10
        elif known is not None and known.address != addr:
            code = necesse.ALREADY_PLAYING
        elif known is None and None not in self.slots:
            code = necesse.FULL
        if code:
            self._send(addr, necesse.DISCONNECT, bytes((255, code, 0, 0, 0, 0)))
            return
        if known is None:
            self.joined += 1
            self.slots[self.slots.index(None)] = Visitor(number, f"player{number}", addr)
        slot = next(at for at, v in enumerate(self.slots) if v is not None and v.number == number)
        answer = Writer().pack("qBBq", 99, slot, len(self.slots), -42).flag(True).flag(True)
        answer.pack("B", necesse.OWNER if number == self.owner else 0)
        self._send(addr, necesse.APPROVED, bytes(answer.data) + bytes(40))

    # --- commands --------------------------------------------------------------------------

    def _chat(self, slot: int, text: str) -> None:
        visitor = self.slots[slot]
        assert visitor is not None
        if not text.startswith("/"):
            self.chat.append(text)
            return
        for line in self.news:
            self._everybody(line)
        name, _, rest = text[1:].partition(" ")
        if "lanpilot-" not in rest:
            self.commands.append(text[1:])
        if name not in ("help", "me") and visitor.number != self.owner:
            self._tell(visitor.address, "§6You do not have permissions for that command.")
            return
        for line in self._run(name, rest):
            self._tell(visitor.address, line)

    def _run(self, name: str, rest: str) -> list[str]:
        words = [
            first or second or other
            for first, second, other in re.findall(r"\"([^\"]*)\"|'([^']*)'|([^\s\"']+)", rest)
        ]
        if name == "stop":
            self.stops += 1
            for slot, visitor in enumerate(self.slots):
                if visitor is not None:
                    self._goodbye(slot, 4)
            return []
        if name == "help":
            return self._help(words)
        if name == "players":
            places = [(at, item) for at, item in enumerate(self.slots, 1) if item is not None]
            return [f"Players online: {len(places)}/{len(self.slots)}"] + [
                f'Slot {at}: {item.number} "[teleport={item.name}]", latency: {item.ping}, '
                "level: [setlevel=surface],conn: 192.0.2.7:5020"
                for at, item in places
            ]
        if name == "say":
            self._everybody("Server: " + " ".join(words))
            self.chat.append(" ".join(words))
            return []
        if name in ("kick", "ban", "unban") and words:
            return self._remove(name, words[0])
        if name == "difficulty":
            return ["List of difficulties: casual, adventure, classic, hard, brutal"]
        return [f'Could not find command: "{name}", use command "help".']

    @staticmethod
    def _help(words: list[str]) -> list[str]:
        page = words[0] if words else "1"
        if not page.isdigit():
            return [f"§6{page} for <page/command> is not a number"]
        pages = len(COMMANDS) // 5 + 1
        entries = list(COMMANDS.items())[(int(page) - 1) * 5 : int(page) * 5]
        head = f"§aCommands page {page} of {pages} (Owner):"
        return [head, *(f"/{name} {usage}" for name, usage in entries)]

    def _remove(self, name: str, who: str) -> list[str]:
        if name == "unban":
            self.banned = [item for item in self.banned if item != who.lower()]
            return [f"{who} is no longer banned."]
        # A number (only for bans) counts more than a name, and a name more than a part of one.
        wanted = who.lower()
        fits: list[Callable[[Visitor], bool]] = [
            lambda item: name == "ban" and str(item.number) == who,
            lambda item: item.name.lower() == wanted,
            lambda item: wanted in item.name.lower(),
        ]
        there = [(slot, item) for slot, item in enumerate(self.slots) if item is not None]
        found = next((slot for fit in fits for slot, item in there if fit(item)), None)
        if found is None:
            if name == "kick":
                return [f'Could not find player with name "{who}" for <player>']
            if who.lower() in self.banned:
                return [f"{who} is already banned."]
            self.banned.append(who.lower())
            return [f"Banned {who}."]
        target = self.slots[found]
        assert target is not None
        if not self.keeps_players:
            self._goodbye(found, necesse.KICKED)
        if name == "kick":
            return []
        self.banned.append(target.name.lower())
        return [f"Banned {target.name}."]
