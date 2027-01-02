"""A simulator of an OpenRA server: the lobby, the start of a match, the beacon.

It behaves as measured on release-20250330 (docs/protocols/openra.md): the first client is the
host, commands that are done say nothing, unknown ones are answered to their sender, clients without
the map are removed when a match starts, and after the match everything begins anew. A command the
real server ends on ends this one, too (``crashed``).
"""

from __future__ import annotations

import asyncio
import contextlib
import struct
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import cast

from lanpilot.core.transports.openra import (
    HANDSHAKE,
    INVALID,
    KEY,
    ORDER,
    PING,
    PROBE,
    READY,
    order,
    read_order,
    read_yaml,
    request,
    write_text,
)

MAPS = {
    "1" * 40: ("First Steps", 4),
    "2" * 40: ("Two Rivers", 2),
    "3" * 40: ("Big Lake", 8),
}
OPTIONS = {"gamespeed": ("default", "fast"), "fog": ("True", "False"), "cheats": ("False", "True")}
BOTS = ("rush", "normal", "turtle", "naval")


def note(key: str, root: str = "FluentMessage", **values: str) -> bytes:
    lines = [f"{root}:", "\tProtocol: 1", f"\tKey: {KEY}{key}"]
    if values:
        lines.append("\tArguments:")
    for number, (name, value) in enumerate(values.items()):
        lines += [f"\t\tArgument@{number}:", f"\t\t\tKey: {name}", f"\t\t\tValue: {value}"]
        lines.append("\t\t\tType: String")
    return order(root, "\n".join(lines))


def server_frame(data: bytes, client: int = 0, number: int = 0) -> bytes:
    return struct.pack("<iii", len(data) + 4, client, number) + data


@dataclass
class Member:
    index: int
    name: str
    writer: asyncio.StreamWriter | None = None  # None: a bot
    state: str = INVALID
    slot: str = ""
    bot: str = ""
    controller: int = 0
    admin: bool = False
    team: int = 0

    def text(self) -> str:
        return (
            f"Client@{self.index}:\n\tIndex: {self.index}\n\tColor: FFFFFF\n\tName: {self.name}\n"
            f"\tState: {self.state}\n\tTeam: {self.team}\n\tSlot: {self.slot}\n\tBot: {self.bot}\n"
            f"\tBotControllerClientIndex: {self.controller}\n\tIsAdmin: {self.admin}\n"
        )

    def send(self, data: bytes, client: int = 0, number: int = 0) -> None:
        if self.writer is not None and not self.writer.is_closing():
            self.writer.write(server_frame(data, client, number))


@dataclass
class OpenRASimulator:
    password: str = ""
    mod: str = "ra"
    version: str = "release-20250330"
    protocol: int = 21
    handshake: int = 7
    pool: bool = True
    alone: bool = True
    searches: bool = False  # looks for unknown maps on the internet
    refuses: str = ""  # a reason not to let anybody in
    maps: Mapping[str, tuple[str, int]] = field(default_factory=lambda: dict(MAPS))
    ping_seconds: float = 0.05
    loading_seconds: float = 0.05
    beacon: bool = True
    mute: bool = False  # answers nothing at all
    no_bots: bool = False  # the map has places, but not for bots
    chat_limit: int = 5

    def __post_init__(self) -> None:
        self.host, self.port, self.beacon_port = "127.0.0.1", 0, 0
        self.commands: list[str] = []
        self.chat: list[str] = []
        self.joined: list[str] = []
        self.matches: list[list[Member]] = []  # who was in them
        self.crashed = False
        self.bans: set[str] = set()
        self.members: list[Member] = []
        self._server: asyncio.Server | None = None
        self._beacon: asyncio.DatagramTransport | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._reset()

    def _reset(self) -> None:
        self.playing = False
        self.map = next(iter(self.maps))
        self.options = {name: values[0] for name, values in OPTIONS.items()}
        self.spectators = True
        self.closed: set[str] = set()
        self.required: set[str] = set()
        self._next = 0

    # --- running ---

    async def start(self) -> None:
        await self._listen()
        if self.beacon:
            self._beacon, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                lambda: _Beacon(self), local_addr=(self.host, self.beacon_port)
            )
            self.beacon_port = self._beacon.get_extra_info("sockname")[1]

    async def _listen(self) -> None:
        self._server = await asyncio.start_server(self._serve, self.host, self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
        if self._beacon is not None:
            self._beacon.close()
        for member in self.members:
            if member.writer is not None:
                member.writer.close()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def crash(self) -> None:
        self.crashed = True
        if self._server is not None:
            self._server.close()
        for member in list(self.members):
            if member.writer is not None:
                member.writer.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        member = Member(self._next, "", writer)
        self._next += 1
        if self.mute:
            await reader.read()
            return
        pings = asyncio.create_task(self._ping(member))
        try:
            writer.write(struct.pack("<ii", self.handshake, member.index))
            asked = f"Handshake:\n\tMod: {self.mod}\n\tVersion: {self.version}\n\tAuthToken: eA==\n"
            member.send(bytes([HANDSHAKE]) + write_text("HandshakeRequest") + write_text(asked))
            while True:
                size, number = struct.unpack("<ii", await reader.readexactly(8))
                data = await reader.readexactly(size - 4)
                if data[0] == PING:
                    assert len(data) == 10
                elif number == 0:
                    self._interpret(member, *read_order(data))
                elif member in self.members:  # passed on without a look at it
                    for other in self.members:
                        if other is not member:
                            other.send(data, member.index, number)
        except (OSError, EOFError):
            pass
        finally:
            pings.cancel()
            self._drop(member)
            writer.close()

    async def _ping(self, member: Member) -> None:
        while True:
            member.send(bytes([PING]) + bytes(8))
            await asyncio.sleep(self.ping_seconds)

    # --- the lobby ---

    def _everybody(self, *orders: bytes) -> None:
        for data in orders:
            for member in self.members:
                member.send(data)

    def say(self, key: str, **values: str) -> bytes:
        return note(key, "FluentMessage" if self.protocol > 20 else "LocalizedMessage", **values)

    def slots(self) -> list[str]:
        return [f"Multi{number}" for number in range(self.maps[self.map][1])]

    def holder(self, slot: str) -> Member | None:
        return next((item for item in self.members if item.slot == slot), None)

    def _free(self) -> str:
        free = (s for s in self.slots() if s not in self.closed and self.holder(s) is None)
        return next(free, "")

    def _clients_text(self) -> str:
        return "".join(item.text() for item in self.members)

    def _slots_text(self) -> str:
        return "".join(
            f"Slot@{name}:\n\tPlayerReference: {name}\n\tClosed: {name in self.closed}\n"
            f"\tAllowBots: {not self.no_bots}\n\tRequired: {name in self.required}\n"
            for name in self.slots()
        )

    def _settings_text(self) -> str:
        options = "".join(
            f"\t\t{name}:\n\t\t\tValue: {value}\n\t\t\tPreferredValue: {value}\n"
            f"\t\t\tIsLocked: {name == 'cheats'}\n"
            for name, value in self.options.items()
        )
        return (
            f"GlobalSettings:\n\tServerName: Test lobby\n\tMap: {self.map}\n"
            f"\tAllowSpectators: {self.spectators}\n\tEnableSingleplayer: {self.alone}\n"
            f"\tOptions:\n{options}"
        )

    def sync(self, kind: str = "SyncInfo") -> bytes:
        text = {
            "SyncInfo": "DisabledSpawnPoints:\n"
            + self._clients_text()
            + self._slots_text()
            + self._settings_text(),
            "SyncLobbyClients": self._clients_text(),
            "SyncLobbySlots": self._slots_text(),
            "SyncLobbyGlobalSettings": self._settings_text(),
        }[kind]
        return order(kind, text)

    def _refuse(self, member: Member, reason: str) -> None:
        wrong = reason in ("requires-password", "incorrect-password")
        member.send(order("AuthenticationError" if wrong else "ServerError", KEY + reason))
        if member.writer is not None:
            member.writer.close()

    def _enter(self, member: Member, text: str) -> None:
        answer = read_yaml(text)
        shake, client = answer.nodes
        assert (shake.get("Mod"), shake.get("Version")) == (self.mod, self.version)
        given = shake.get("Password")
        if self.playing:
            return self._refuse(member, "error-game-started")
        if self.password and given != self.password:
            return self._refuse(member, "incorrect-password" if given else "requires-password")
        if shake.get("OrdersProtocol") != str(self.protocol):
            return self._refuse(member, "incompatible-protocol")
        if self.refuses:
            return self._refuse(member, self.refuses)
        member.name = client.get("Name")
        if member.name in self.bans:
            return self._refuse(member, "you-were-temp-banned")
        member.slot = self._free()
        if not member.slot and not self.spectators:
            return self._refuse(member, "game-full")
        member.admin = not any(item.admin for item in self.members)
        self.members.append(member)
        self.joined.append(member.name)
        if self.pool:
            member.send(order("SyncMapPool", ", ".join(self.maps)))
        self._everybody(self.sync(), self.say("joined", player=member.name))
        member.send(order("Message", "Welcome, have fun and good luck!"))
        return None

    def _drop(self, member: Member) -> None:
        if member not in self.members:
            return
        self.members.remove(member)
        if member.admin and not self.playing:
            self.members = [m for m in self.members if not (m.bot and m.controller == member.index)]
            following = next((m for m in self.members if not m.bot), None)
            if following is not None:
                following.admin = True
        self._everybody(
            self.say("lobby-disconnected", player=member.name), self.sync("SyncLobbyClients")
        )
        if not any(item.writer for item in self.members):
            self.members = []
            self.closed, self.spectators, self.bans = set(), True, set()
            if self.playing and not self.crashed:
                task = asyncio.create_task(self._again())
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

    async def _again(self) -> None:
        await asyncio.sleep(self.loading_seconds)
        self._reset()
        await self._listen()

    def _start_match(self) -> None:
        for member in [m for m in self.members if m.writer and m.state == INVALID]:
            member.send(order("ServerError", KEY + "you-were-kicked"))
            self._drop(member)
            assert member.writer is not None
            member.writer.close()
        self.playing = True
        self.matches.append(list(self.members))
        if self._server is not None:
            self._server.close()
        self._everybody(self.sync(), order("StartGame", ""))

    # --- orders ---

    def _interpret(self, member: Member, name: str, text: str) -> None:
        if member not in self.members:
            assert name == "HandshakeResponse"
            self._enter(member, text)
        elif name == "Chat":
            self.chat.append(text)
            if len(self.chat) > self.chat_limit:
                member.send(self.say("chat-temp-disabled", remaining="12"))
                return
            for other in self.members:
                if other is not member:
                    other.send(order("Chat", text), member.index)
        elif name == "Command":
            if not text.startswith("lanpilot-"):
                self.commands.append(text)
            if not self._command(member, *text.split(" ")):
                member.send(self.say("unknown-server-command", command=text))

    def _command(self, member: Member, name: str, *parts: str) -> bool:
        method = getattr(self, f"_do_{name}", None)
        if method is None:
            return False
        if member.state == READY and name not in ("state", "startgame", "kick"):
            member.send(self.say("state-unchanged-ready"))
            return False
        if not member.admin and name not in ("state", "spectate", "slot", "name"):
            member.send(self.say("requires-host"))
            return True
        try:
            return method(member, *parts) is not False
        except (TypeError, ValueError, LookupError, AttributeError):
            self.crash()
            return True

    def _member(self, index: str) -> Member | None:
        people = (item for item in self.members if item.writer is not None)
        return next((item for item in people if str(item.index) == index), None)

    def _do_state(self, member: Member, state: str) -> None:
        member.state = state
        self._everybody(self.sync("SyncLobbyClients"))

    def _do_spectate(self, member: Member) -> None:
        member.slot = ""
        self._everybody(self.sync("SyncLobbyClients"))

    def _do_allow_spectators(self, member: Member, value: str) -> None:
        self.spectators = value == "True"
        self._everybody(self.sync("SyncLobbyGlobalSettings"))

    def _do_map(self, member: Member, key: str) -> None:
        if key not in self.maps:
            member.send(self.say("searching-map" if self.searches else "unknown-map"))
            return
        before = self.slots()
        self.map, self.closed = key, set()
        now = iter(self.slots())
        for holder in [h for slot in before if (h := self.holder(slot)) is not None]:
            holder.slot = next(now, "")
        self.members = [item for item in self.members if item.slot or not item.bot]
        for item in self.members:
            item.state = INVALID
        title = self.maps[key][0]
        self._everybody(self.sync(), self.say("changed-map", player=member.name, map=title))

    def _do_option(self, member: Member, name: str = "", value: str = "") -> None:
        if value not in OPTIONS.get(name, ()):
            member.send(self.say("invalid-configuration-command"))
        elif name == "cheats":
            member.send(self.say("option-locked", option=name))
        elif self.options[name] != value:
            self.options[name] = value
            changed = self.say("option-changed", player=member.name, name=name, value=value)
            self._everybody(self.sync("SyncLobbyGlobalSettings"), changed)
            for item in self.members:
                item.state = "NotReady"
            self._everybody(self.sync("SyncLobbyClients"))

    def _do_slot_open(self, member: Member, slot: str) -> bool:
        if slot not in self.slots():
            return False
        self.closed.discard(slot)
        self.members = [m for m in self.members if not (m.bot and m.slot == slot)]
        self._everybody(self.sync("SyncLobbySlots"), self.sync("SyncLobbyClients"))
        return True

    def _do_slot_bot(self, member: Member, slot: str, controller: str, kind: str) -> bool:
        if slot not in self.slots():
            return False
        holder = self.holder(slot)
        if holder is not None and not holder.bot:
            member.send(self.say("invalid-bot-slot"))
        elif kind not in BOTS:
            member.send(self.say("invalid-bot-type"))
        elif holder is not None:
            holder.bot = kind
        else:
            bot = Member(self._next, f"bot-{kind}-ai.name", slot=slot, bot=kind)
            bot.controller = int(controller)
            self._next += 1
            self.members.append(bot)
        self._everybody(self.sync("SyncLobbyClients"), self.sync("SyncLobbySlots"))
        return True

    def _do_kick(self, member: Member, index: str, ban: str) -> None:
        found = self._member(index)
        if found is None:
            member.send(self.say("kick-none"))
        elif found is member:
            member.send(self.say("kick-self"))
        else:
            self._everybody(self.say("admin-kicked", admin=member.name, player=found.name))
            found.send(order("ServerError", KEY + "you-were-kicked"))
            self._drop(found)
            assert found.writer is not None
            found.writer.close()
            if ban == "True":
                self.bans.add(found.name)

    def _do_make_admin(self, member: Member, index: str) -> None:
        found = self._member(index)
        if found is None:
            member.send(self.say("empty-slot"))
            return
        member.admin, found.admin = False, True
        self._everybody(self.say("new-admin", player=found.name), self.sync("SyncLobbyClients"))

    def _do_team(self, member: Member, index: str, team: str) -> None:
        next(item for item in self.members if str(item.index) == index).team = int(team)
        self._everybody(self.sync("SyncLobbyClients"))

    def _do_startgame(self, member: Member) -> None:
        if not any(item.slot for item in self.members):
            member.send(self.say("no-start-without-players"))
        else:
            self._start_match()

    # --- the beacon ---

    def describe(self) -> bytes:
        bots = sum(bool(item.bot) for item in self.members)
        clients = "".join(
            f"\t\tClient@{number}:\n\t\t\tName: {item.name}\n\t\t\tTeam: {item.team}\n"
            f"\t\t\tIsSpectator: {not item.slot}\n\t\t\tIsBot: {bool(item.bot)}\n"
            for number, item in enumerate(self.members)
        )
        text = (
            f"Game:\n\tProtocol: 2\n\tName: Test lobby\n\tAddress: 0.0.0.0:{self.port}\n"
            f"\tMod: {self.mod}\n\tVersion: {self.version}\n\tMap: {self.map}\n"
            f"\tState: {2 if self.playing else 1}\n"
            f"\tMaxPlayers: {len(self.slots()) - len(self.closed) - bots}\n"
            f"\tProtected: {bool(self.password)}\n\tClients:\n{clients}"
        ).encode()
        return PROBE + b"\x30\x39" + struct.pack(">H", len(text)) + text


class _Beacon(asyncio.DatagramProtocol):
    def __init__(self, server: OpenRASimulator) -> None:
        self._server = server

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        # Not checked: before Python 3.12 it is no subclass of DatagramTransport.
        self._transport = cast(asyncio.DatagramTransport, transport)

    def datagram_received(self, data: bytes, addr: tuple[str | int, int]) -> None:
        if data == PROBE:
            self._transport.sendto(self._server.describe(), addr)


class Person:
    """Somebody with the game, as far as the lobby needs them."""

    def __init__(self, server: OpenRASimulator, name: str) -> None:
        self.server, self.name = server, name
        self.heard: list[tuple[int, str, str]] = []

    async def join(self) -> Person:
        self.reader, self.writer = await asyncio.open_connection(self.server.host, self.server.port)
        await self.reader.readexactly(8)
        answer = (
            f"Handshake:\n\tMod: {self.server.mod}\n\tVersion: {self.server.version}\n"
            f"\tPassword: {self.server.password}\n\tOrdersProtocol: {self.server.protocol}\n"
            f"Client:\n\tName: {self.name}\n"
        )
        data = bytes([HANDSHAKE]) + write_text("HandshakeResponse") + write_text(answer)
        self.writer.write(request(data))
        self._task = asyncio.create_task(self._listen())
        while not any(item.name == self.name for item in self.server.members):  # noqa: ASYNC110
            await asyncio.sleep(0.005)
        return self

    async def _listen(self) -> None:
        with contextlib.suppress(OSError, EOFError):
            while True:
                size, client, _ = struct.unpack("<iii", await self.reader.readexactly(12))
                data = await self.reader.readexactly(size - 4)
                if data and data[0] in (ORDER, HANDSHAKE):
                    self.heard.append((client, *read_order(data)))

    def send(self, data: bytes, number: int = 0) -> None:
        self.writer.write(struct.pack("<ii", len(data) + 4, number) + data)

    def command(self, line: str) -> None:
        self.send(order("Command", line))

    @property
    def index(self) -> int:
        return next(item.index for item in self.server.members if item.name == self.name)

    async def leave(self) -> None:
        self._task.cancel()
        self.writer.close()
        with contextlib.suppress(OSError):
            await self.writer.wait_closed()
