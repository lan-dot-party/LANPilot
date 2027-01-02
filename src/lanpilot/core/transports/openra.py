"""OpenRA: LANPilot joins the lobby like a player, and asks the LAN beacon while a match runs.

Measured on servers of release-20250330, byte for byte in docs/protocols/openra.md. What to know:

* There is no remote console. Whoever joins an empty server first is its host and may choose the
  map, set options, add bots, remove players and start the match. There is no password for that.
* A packet is a length, the number of the client it comes from, the number of a frame and orders.
  The length does not count the client's number. Little endian throughout.
* In the lobby everything has the frame 0. **Packets with another frame are what other clients sent,
  passed on without a check**, so they are ignored here.
* The lobby is described in MiniYaml, a simple text with one level per tab.
* The server says nothing when a command is done. An unknown command is answered to its sender only,
  which marks the end of an answer.
* **Some malformed commands end the whole server.** Callers have to check every part of a command.
* While a match runs the server takes no connections. The beacon, which the game finds servers in
  the LAN with, goes on answering. Servers on one machine share its port.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import struct
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Final

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    ServerUnreachableError,
)
from lanpilot.core.discovery import clean_text
from lanpilot.i18n import M

GAME_PORT = 1234
BEACON_PORT = 35891

HANDSHAKE_PROTOCOL = 7
#: Versions of the protocol behind the handshake. The server refuses another one than its own
#: without saying which that is: 21 since release-20250303, 20 before.
ORDERS_PROTOCOLS = (21, 20, 22, 23)

HEADER = struct.Struct("<iii")  # length without the client's number, client, frame
MAX_FRAME_BYTES = 1_000_000
MAX_NOTES = 1000
MAX_LINES = 20_000
MAX_DEPTH = 8
MAX_COMMAND_LENGTH = 500

# Kinds of orders, and what the fields of a general one contain.
PING, HANDSHAKE, ORDER = 0x20, 0xFE, 0xFF
WITH_TEXT, WITH_NUMBER = 0x04, 0x20

INVALID, READY = "Invalid", "Ready"  # what clients are; "NotReady" is the third
SILENT_SECONDS = 15.0  # the server sends a ping every second

KEY = "notification-"
UNKNOWN_COMMAND = KEY + "unknown-server-command"
WRONG_PROTOCOL = KEY + "incompatible-protocol"
MATCH_RUNS = KEY + "error-game-started"
KICKED = KEY + "you-were-kicked"


class _MalformedError(Exception):
    pass


# --- bytes ---------------------------------------------------------------------------------


def write_text(text: str) -> bytes:
    """A text behind its length, seven bits of it per byte."""
    data = text.encode()
    size, head = len(data), bytearray()
    while size > 0x7F:
        head.append(size & 0x7F | 0x80)
        size >>= 7
    head.append(size)
    return bytes(head) + data


def read_text(data: bytes, at: int) -> tuple[str, int]:
    """A text, and where the next field begins."""
    size = 0
    for shift in range(0, 35, 7):
        if at >= len(data):
            break
        byte = data[at]
        at += 1
        size |= (byte & 0x7F) << shift
        if byte < 0x80:
            if size > len(data) - at:
                break
            return data[at : at + size].decode("utf-8", "replace"), at + size
    raise _MalformedError


def order(name: str, text: str) -> bytes:
    return bytes([ORDER]) + write_text(name) + struct.pack("<h", WITH_TEXT) + write_text(text)


def request(data: bytes) -> bytes:
    """What a client sends: without its number, which the server knows."""
    return struct.pack("<ii", len(data) + 4, 0) + data


def read_order(data: bytes) -> tuple[str, str]:
    """Name and text of an order the server sends in the lobby; it sends each on its own."""
    if not data or data[0] not in (HANDSHAKE, ORDER):
        raise _MalformedError
    name, at = read_text(data, 1)
    if data[0] == ORDER:
        if len(data) < at + 2:
            raise _MalformedError
        fields = struct.unpack_from("<h", data, at)[0]
        at += 2
        if fields & ~(WITH_TEXT | WITH_NUMBER):
            raise _MalformedError
        if not fields & WITH_TEXT:
            return name, ""
    return name, read_text(data, at)[0]


# --- MiniYaml ------------------------------------------------------------------------------


@dataclass
class Node:
    key: str
    value: str
    nodes: list[Node] = field(default_factory=list)

    def get(self, key: str) -> str:
        return next((node.value for node in self.nodes if node.key == key), "")

    def below(self, key: str) -> list[Node]:
        return next((node.nodes for node in self.nodes if node.key == key), [])


def read_yaml(text: str) -> Node:
    """The text as a tree, under a node without a name. What is indented too far is left out."""
    top = Node("", "")
    path = [top]
    for line in text.split("\n", MAX_LINES)[:MAX_LINES]:
        content = line.lstrip("\t")
        level = len(line) - len(content)
        key, _, value = content.partition(":")
        if not key.strip() or level >= min(len(path), MAX_DEPTH):
            continue
        node = Node(key.strip(), value.strip().replace("\\#", "#"))
        path[level].nodes.append(node)
        path[level + 1 :] = [node]
    return top


def _number(text: str) -> int:
    """A number of the server; 0 for anything else."""
    digits = text.removeprefix("-")
    return int(text) if digits.isascii() and digits.isdigit() and len(digits) < 11 else 0


# --- the lobby -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Client:
    """Somebody in the lobby; the bots are clients, too."""

    index: int
    name: str
    state: str = ""
    slot: str = ""  # "": a spectator
    bot: str = ""  # the kind of bot; "": a person
    controller: int = 0  # whose computer plays the bot
    admin: bool = False
    team: int = 0


@dataclass(frozen=True)
class Slot:
    name: str
    closed: bool = False
    bots: bool = True
    required: bool = False


@dataclass(frozen=True)
class Option:
    value: str
    locked: bool = False


@dataclass(frozen=True)
class Lobby:
    clients: tuple[Client, ...] = ()
    slots: tuple[Slot, ...] = ()
    name: str = ""
    map: str = ""
    alone: bool = True  # whether one person is enough for a match
    spectators: bool = True
    options: Mapping[str, Option] = field(default_factory=dict)

    def client(self, index: int) -> Client | None:
        return next((item for item in self.clients if item.index == index), None)

    def holder(self, slot: str) -> Client | None:
        return next((item for item in self.clients if item.slot == slot), None)

    @property
    def places(self) -> int:
        return sum(not slot.closed for slot in self.slots)

    @property
    def people(self) -> list[Client]:
        """Those who will play, without the bots."""
        return [item for item in self.clients if item.slot and not item.bot]

    @property
    def bots(self) -> list[Client]:
        return [item for item in self.clients if item.bot]

    def updated(self, top: Node, kinds: tuple[str, ...]) -> Lobby:
        """The lobby after the server described these parts of it anew."""
        found: dict[str, list[Node]] = {kind: [] for kind in kinds}
        for node in top.nodes:
            kind = node.key.partition("@")[0]
            if kind in found:
                found[kind].append(node)
        lobby = self
        if "Client" in found:
            lobby = replace(lobby, clients=tuple(map(_client, found["Client"])))
        if "Slot" in found:
            lobby = replace(lobby, slots=tuple(map(_slot, found["Slot"])))
        for node in found.get("GlobalSettings", ()):
            lobby = replace(
                lobby,
                name=node.get("ServerName"),
                map=node.get("Map"),
                alone=node.get("EnableSingleplayer") == "True",
                spectators=node.get("AllowSpectators") == "True",
                options={
                    item.key: Option(item.get("Value"), item.get("IsLocked") == "True")
                    for item in node.below("Options")
                },
            )
        return lobby


def _client(node: Node) -> Client:
    return Client(
        index=_number(node.get("Index")),
        name=node.get("Name"),
        state=node.get("State"),
        slot=node.get("Slot"),
        bot=node.get("Bot"),
        controller=_number(node.get("BotControllerClientIndex")),
        admin=node.get("IsAdmin") == "True",
        team=_number(node.get("Team")),
    )


def _slot(node: Node) -> Slot:
    return Slot(
        name=node.get("PlayerReference"),
        closed=node.get("Closed") == "True",
        bots=node.get("AllowBots") == "True",
        required=node.get("Required") == "True",
    )


#: Orders that describe the lobby, or a part of it.
SYNC: Final[Mapping[str, tuple[str, ...]]] = {
    "SyncInfo": ("Client", "Slot", "GlobalSettings"),
    "SyncLobbyClients": ("Client",),
    "SyncLobbySlots": ("Slot",),
    "SyncLobbyGlobalSettings": ("GlobalSettings",),
}


@dataclass(frozen=True)
class Note:
    """Something the server says. The game has the wording, the server sends a name for it."""

    key: str  # "": ``text`` is all
    values: Mapping[str, str] = field(default_factory=dict)
    text: str = ""

    def __str__(self) -> str:
        if not self.key:
            return self.text
        values = ", ".join(f"{name}: {value}" for name, value in self.values.items())
        said = self.key.removeprefix(KEY).replace("-", " ")
        return f"{said} ({values})" if values else said


def _note(text: str) -> Note:
    top = read_yaml(text)
    if not top.nodes:
        raise _MalformedError
    said = top.nodes[0]
    return Note(
        said.get("Key"), {item.get("Key"): item.get("Value") for item in said.below("Arguments")}
    )


# --- one stay in the lobby -----------------------------------------------------------------


class Visit:
    """LANPilot among the clients of a server, from joining until somebody ends it."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.open = True
        self.index = -1
        self.mod = ""
        self.version = ""
        self.lobby = Lobby()
        self.pool: tuple[str, ...] = ()  # keys of the maps; empty if the server takes any
        self.titles: dict[str, str] = {}  # of the maps it has loaded meanwhile
        self.reason = ""  # why the server ended it
        self.removed = False  # by the host
        self.started = False  # the match began with LANPilot in it
        self.heard = time.monotonic()
        self.changes = 0  # counts what the server has sent
        self._changed = asyncio.Event()
        self._notes: list[Note] = []
        self._asked = 0
        self._answered = 0
        self._lock = asyncio.Lock()
        self._reader, self._writer = reader, writer
        self._task: asyncio.Task[None] | None = None

    @classmethod
    async def join(
        cls,
        host: str,
        port: int,
        mod: str,
        name: str,
        password: str,
        protocol: int,
        seconds: float,
    ) -> Visit:
        """Join, or raise. A visit that is not open was refused: ``reason`` says why, unless the
        server has another game than ``mod``. Then LANPilot has not even introduced itself."""
        try:
            async with asyncio.timeout(seconds):
                reader, writer = await asyncio.open_connection(host, port)
        except (OSError, TimeoutError) as exc:
            raise ServerUnreachableError(M("Nothing answers on the server's port.")) from exc
        visit = cls(reader, writer)
        try:
            async with asyncio.timeout(seconds):
                await visit._greet()
                if visit.mod != mod:
                    visit.end()
                    return visit
                visit._introduce(name, password, protocol)
            visit._task = asyncio.create_task(visit._read())
            await visit.until(lambda: visit.me is not None or not visit.open, seconds)
        except (OSError, EOFError, TimeoutError) as exc:
            visit.end()
            raise ServerUnreachableError(M("The server does not answer.")) from exc
        except BaseException:
            visit.end()
            raise
        return visit

    @property
    def me(self) -> Client | None:
        return self.lobby.client(self.index)

    @property
    def host(self) -> bool:
        return self.open and self.me is not None and self.me.admin

    @property
    def match(self) -> bool:
        """Whether the visit ended because a match began."""
        return not self.open and not self.removed and (self.started or self.reason == KICKED)

    @property
    def silent(self) -> bool:
        return time.monotonic() - self.heard > SILENT_SECONDS

    async def _greet(self) -> None:
        version, self.index = struct.unpack("<ii", await self._reader.readexactly(8))
        if version != HANDSHAKE_PROTOCOL:
            raise ProtocolError(M("This is not a server of OpenRA, or of an unknown version."))
        try:
            kind, text = read_order((await self._packet())[1])
        except _MalformedError:
            kind, text = "", ""
        if kind != "HandshakeRequest":
            raise ProtocolError(M("This is not a server of OpenRA, or of an unknown version."))
        for asked in read_yaml(text).nodes:
            self.mod, self.version = asked.get("Mod"), asked.get("Version")

    def _introduce(self, name: str, password: str, protocol: int) -> None:
        answer = (
            f"Handshake:\n\tMod: {self.mod}\n\tVersion: {self.version}\n\tPassword: {password}\n"
            f"\tOrdersProtocol: {protocol}\nClient:\n\tName: {name}\n"
        )
        self._writer.write(
            request(bytes([HANDSHAKE]) + write_text("HandshakeResponse") + write_text(answer))
        )

    async def _packet(self) -> tuple[int, bytes]:
        """Frame and content of the next packet; an oversized one is skipped."""
        while True:
            size, _, frame = HEADER.unpack(await self._reader.readexactly(HEADER.size))
            left = size - 4
            if left < 0:
                raise EOFError
            if left <= MAX_FRAME_BYTES:
                return frame, await self._reader.readexactly(left)
            while left:
                left -= len(await self._reader.readexactly(min(left, 65536)))

    async def _read(self) -> None:
        try:
            while True:
                frame, data = await self._packet()
                self.heard = time.monotonic()
                if frame or not data:
                    continue
                if data[0] == PING:
                    self._send(data[:9] + b"\0")
                    continue
                with contextlib.suppress(_MalformedError):
                    self._take(*read_order(data))
        except (OSError, EOFError):
            pass
        finally:
            self.end()

    def _take(self, name: str, text: str) -> None:
        if name in SYNC:
            self.lobby = self.lobby.updated(read_yaml(text), SYNC[name])
        elif name == "SyncMapPool":
            self.pool = tuple(key.strip() for key in text.split(",") if key.strip())
        elif name in ("FluentMessage", "LocalizedMessage"):  # the latter before 2025
            self._said(_note(text))
        elif name == "Message":
            self._said(Note("", text=text))
        elif name in ("ServerError", "AuthenticationError"):
            self.reason = text
        elif name == "StartGame":
            self.started = True
            self.end()  # a match waits for all who are in it
        self._change()

    def _change(self) -> None:
        self.changes += 1
        self._changed.set()

    def _said(self, note: Note) -> None:
        me = self.me
        if note.key == UNKNOWN_COMMAND and note.values.get("command", "").startswith("lanpilot-"):
            self._answered = max(self._answered, _number(note.values["command"][9:]))
            return
        if note.key == KEY + "changed-map":
            self.titles[self.lobby.map] = note.values.get("map", "")
        if note.key == KEY + "admin-kicked" and me and note.values.get("player") == me.name:
            self.removed = True
        if len(self._notes) < MAX_NOTES:
            self._notes.append(note)

    def _send(self, data: bytes) -> None:
        if self.open:
            self._writer.write(request(data))

    def command(self, line: str) -> None:
        """Send a command without waiting for anything. **All parts of it must be checked.**"""
        self._send(order("Command", line))

    def end(self) -> None:
        if not self.open:
            return
        self.open = False
        self._writer.close()
        if self._task is not None:
            self._task.cancel()
        self._change()

    async def until(self, ready: Callable[[], bool], seconds: float) -> bool:
        """Wait for something the server sends; ``False`` if it does not come in time."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                while not ready():
                    self._changed.clear()
                    await self._changed.wait()
                return True
        return False

    async def ask(self, *orders: bytes, seconds: float) -> list[Note]:
        """Send orders, and return what the server said until it was done with them."""
        async with self._lock:
            self._notes.clear()
            self._asked += 1
            mark = self._asked
            for data in (*orders, order("Command", f"lanpilot-{mark}")):
                self._send(data)
            done = await self.until(lambda: self._answered >= mark or not self.open, seconds)
            if self._answered < mark:
                raise ServerUnreachableError(
                    M("The server does not answer.")
                    if not done
                    else M("The server ended the connection.")
                )
            return list(self._notes)


def check_command(line: str) -> None:
    if not line.strip() or not line.isprintable():
        raise CommandRejectedError(M("This cannot be sent to the server as one command."))
    if len(line) > MAX_COMMAND_LENGTH:
        raise CommandRejectedError(M("The command is too long for the game's protocol."))


REFUSALS: Final[Mapping[str, tuple[type[CommandRejectedError | AuthenticationError], str]]] = {
    "requires-password": (AuthenticationError, M("The server needs its password.")),
    "incorrect-password": (AuthenticationError, M("The server refused its password.")),
    "requires-authentication": (
        CommandRejectedError,
        M(
            "This server only admits players with an account of the game's forum, and LANPilot "
            "has none. Set Server.RequireAuthentication to False."
        ),
    ),
    "no-permission-to-join": (
        CommandRejectedError,
        M("This server only admits certain players. Remove Server.ProfileIDWhitelist."),
    ),
    "you-were-banned": (CommandRejectedError, M("The server has banned LANPilot's address.")),
    "you-were-temp-banned": (CommandRejectedError, M("The server has banned LANPilot's address.")),
    "game-full": (
        CommandRejectedError,
        M("The server is full, and its host admits no spectators."),
    ),
}


def refusal(reason: str) -> Exception:
    """Why the server did not let LANPilot in."""
    known = REFUSALS.get(reason.removeprefix(KEY))
    if known is not None:
        return known[0](known[1])
    said = clean_text(" ".join(reason.split()), 300)
    if not said:
        return ServerUnreachableError(M("The server ended the connection."))
    return CommandRejectedError(M("The server refused the connection: {text}", text=said))


# --- the beacon ----------------------------------------------------------------------------

PROBE = b"\x00\x0dOpenRALANGame"


@dataclass(frozen=True)
class Seen:
    """What the beacon tells about a server."""

    port: int
    name: str
    mod: str
    version: str
    map: str
    playing: bool
    places: int  # without those taken by bots
    protected: bool
    clients: tuple[Client, ...] = ()


def read_beacon(data: bytes) -> Seen | None:
    """The probe's own text, a number that says nothing, a length and the description."""
    if not data.startswith(PROBE):
        return None
    for top in read_yaml(data[len(PROBE) + 4 :].decode("utf-8", "replace")).nodes:
        if top.key == "Game":
            clients = [
                Client(
                    index=-1,
                    name=node.get("Name"),
                    slot="" if node.get("IsSpectator") == "True" else node.key,
                    bot="bot" if node.get("IsBot") == "True" else "",
                    team=_number(node.get("Team")),
                )
                for node in top.below("Clients")
            ]
            return Seen(
                port=_number(top.get("Address").rpartition(":")[2]),
                name=top.get("Name"),
                mod=top.get("Mod"),
                version=top.get("Version"),
                map=top.get("Map"),
                playing=top.get("State") == "2",
                places=max(0, _number(top.get("MaxPlayers"))),
                protected=top.get("Protected") == "True",
                clients=tuple(clients),
            )
    return None


class _Listener(asyncio.DatagramProtocol):
    def __init__(self, heard: asyncio.Queue[Seen]) -> None:
        self._heard = heard

    def datagram_received(self, data: bytes, addr: tuple[str | int, int]) -> None:
        seen = read_beacon(data)
        if seen is not None:
            self._heard.put_nowait(seen)


#: How many sockets ask in each round. If several servers run on one machine, the system picks the
#: one that gets a question by where it comes from.
ROUNDS = (1, 24)


async def look(host: str, port: int, seconds: float = 1.0) -> Seen | None:
    """What the beacon says about the server with this game port."""
    loop = asyncio.get_running_loop()
    heard: asyncio.Queue[Seen] = asyncio.Queue()
    transports: list[asyncio.DatagramTransport] = []
    try:
        for count in ROUNDS:
            for _ in range(count):
                transport, _protocol = await loop.create_datagram_endpoint(
                    lambda: _Listener(heard),
                    remote_addr=(host, BEACON_PORT),
                    family=socket.AF_INET,
                )
                transports.append(transport)
                transport.sendto(PROBE)
            try:
                async with asyncio.timeout(seconds):
                    for _ in range(count):
                        seen = await heard.get()
                        if seen.port == port:
                            return seen
            except TimeoutError:
                if count == ROUNDS[0]:
                    return None  # nobody there at all
    except OSError:
        return None
    finally:
        for transport in transports:
            transport.close()
    return None
