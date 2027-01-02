"""Simulator of a Minecraft: Java Edition server for tests: status, query and RCON.

Behaves like the measured servers (docs/games/minecraft.md). What matters most: RCON reads one
packet at a time and **closes the connection when two arrive together**, answers are cut after 4096
characters, the lines of an answer are joined without anything between them (Paper puts line breaks
there), ``list`` shows the prefixes of teams, and "@a" stands for players in ``say``, ``kick`` and
``ban``.

    async with MinecraftSimulator(password="secret") as server:
        adapter = MinecraftAdapter(
            MinecraftConnection(
                host="127.0.0.1",
                port=server.port,
                rcon_port=server.rcon_port,
                rcon_password=SecretStr("secret"),
            )
        )
"""

from __future__ import annotations

import asyncio
import json
import re
import struct
import uuid
from types import TracebackType
from typing import cast

AUTH = 3
AUTH_RESPONSE = 2
EXECCOMMAND = 2
RESPONSE_VALUE = 0
READ_BYTES = 1460  # what the server reads at once; a packet has to fit
SPLIT_AT = 4096
UNKNOWN = "Unknown or incomplete command. See below for error"

HELP = (
    "/clone (<begin>|from)",
    "/difficulty [peaceful|easy|normal|hard]",
    "/xp -> experience",
    "/gamerule ("
    + "|".join(f"rule_{number}|minecraft:rule_{number}" for number in range(150))
    + ")",
    "/help [<command>]",
    "/kick <targets> [<reason>]",
    "/list [uuids]",
    "/say <message>",
    "/tick (query|rate|step|sprint|unfreeze|freeze)",
    "/ban <targets> [<reason>]",
    "/stop",
)
PAPER_HELP = (
    "/tps",
    "/restart",
    "/plugins",
    "/minecraft:kick <targets> [<reason>]",
    "/bukkit:plugins",
)
OLD_HELP = (
    ("/ban <name> [reason ...]", "/kill OR /kill <player>", "Tip: Use the <tab> key while typing"),
    ("/kick <player> [reason ...]", "/list", "/stop"),
)


def varint(value: int) -> bytes:
    out = b""
    while True:
        value, low = value >> 7, value & 0x7F
        out += bytes([low | (0x80 if value else 0)])
        if not value:
            return out


def offline_uuid(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_OID, name))


class _Udp(asyncio.DatagramProtocol):
    def __init__(self, server: MinecraftSimulator) -> None:
        self.server = server
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        # No isinstance(): on Python 3.11 the transport is no DatagramTransport.
        self.transport = cast(asyncio.DatagramTransport, transport)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        answer = self.server.answer_query(data, addr)
        if answer is not None and self.transport is not None:
            self.transport.sendto(answer, addr)


class MinecraftSimulator:
    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        motd: object = "A Minecraft Server",
        version: str = "26.4.1",
        paper: bool = False,
        old: bool = False,
        players: tuple[str, ...] = (),
        max_players: int = 20,
        query: bool = True,
        list_plugin: bool = False,
    ) -> None:
        self.password = password
        self.motd = motd
        self.version = version
        self.paper = paper
        #: Before 1.13: other wording, help in pages, no "tick query".
        self.old = old
        self.players = list(players)
        self.max_players = max_players
        self.query = query
        #: A plugin with a "list" of its own; the original is behind "minecraft:list".
        self.list_plugin = list_plugin
        self.prefixes: dict[str, str] = {}
        self.banned: dict[str, str] = {}
        self.kicked: dict[str, str] = {}
        self.messages: list[str] = []
        self.commands: list[str] = []
        self.tick_ms = 12.5
        #: The whole status answer instead of the usual one, e.g. b"{}" while the server starts.
        self.raw_status: bytes | None = None
        #: How often it was told to stop. It "comes back" at once, as under a service manager.
        self.stops = 0
        self.connections = 0
        self.bad_passwords = 0
        self.port = 0
        self.rcon_port = 0
        #: The same as ``port`` on most real servers.
        self.query_port = 0
        self._servers: list[asyncio.Server] = []
        self._udp: asyncio.DatagramTransport | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._challenges: dict[tuple[str, int], int] = {}

    # --- lifecycle ---------------------------------------------------------------------

    async def start(self) -> None:
        status = await asyncio.start_server(self._serve_status, "127.0.0.1", 0)
        rcon = await asyncio.start_server(self._serve_rcon, "127.0.0.1", 0)
        self._servers = [status, rcon]
        self.port = status.sockets[0].getsockname()[1]
        self.rcon_port = rcon.sockets[0].getsockname()[1]
        if self.query:
            self._udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                lambda: _Udp(self), local_addr=("127.0.0.1", 0)
            )
            self.query_port = self._udp.get_extra_info("sockname")[1]

    def stop(self) -> None:
        for server in self._servers:
            server.close()
        if self._udp is not None:
            self._udp.close()
        for writer in list(self._writers):
            writer.close()

    async def __aenter__(self) -> MinecraftSimulator:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.stop()

    # --- status ------------------------------------------------------------------------

    def status(self) -> bytes:
        if self.raw_status is not None:
            return self.raw_status
        name = f"Paper {self.version}" if self.paper else self.version
        answer = {
            "description": self.motd,
            "players": {"max": self.max_players, "online": len(self.players)},
            "version": {"name": name, "protocol": 779},
        }
        return json.dumps(answer, ensure_ascii=False).encode()

    async def _serve_status(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._writers.add(writer)
        try:
            (size,) = await reader.readexactly(1)
            handshake = await reader.readexactly(size)
            request = await reader.readexactly(2)
            if handshake[0] == 0 and handshake[-1] == 1 and request == b"\x01\x00":
                text = self.status()
                body = b"\x00" + varint(len(text)) + text
                writer.write(varint(len(body)) + body)
                await writer.drain()
                await reader.read(1)  # the client closes, or asks for a pong
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self._writers.discard(writer)
            writer.close()

    def answer_query(self, data: bytes, addr: tuple[str, int]) -> bytes | None:
        if len(data) < 7 or data[:2] != b"\xfe\xfd":
            return None
        kind, session, rest = data[2], data[3:7], data[7:]
        if kind == 9:
            self._challenges[addr] = 9513307
            return b"\x09" + session + b"9513307\x00"
        if kind != 0 or rest[:4] != struct.pack(">i", self._challenges.get(addr, 0)):
            return None
        if len(rest) != 8:  # the short status
            return b"\x00" + session + b"short\x00"
        plugins = f"Paper on {self.version}.build.94: spark 1.10" if self.paper else ""
        fields = {
            "hostname": str(self.motd),
            "gametype": "SMP",
            "game_id": "MINECRAFT",
            "version": self.version,
            "plugins": plugins,
            "map": "world",
            "numplayers": str(len(self.players)),
            "maxplayers": str(self.max_players),
            "hostport": str(self.port),
            "hostip": "127.0.0.1",
        }
        text = "".join(f"{name}\x00{value}\x00" for name, value in fields.items())
        names = "".join(f"{name}\x00" for name in self.players)
        return (
            b"\x00"
            + session
            + b"splitnum\x00\x80\x00"
            + f"{text}\x00\x01player_\x00\x00{names}\x00".encode("latin-1", errors="replace")
        )

    # --- RCON --------------------------------------------------------------------------

    async def _serve_rcon(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writers.add(writer)
        logged_in = False
        stops = self.stops

        def send(packet_id: int, packet_type: int, text: str) -> None:
            data = struct.pack("<ii", packet_id, packet_type) + text.encode() + b"\x00\x00"
            writer.write(struct.pack("<i", len(data)) + data)

        try:
            while True:
                data = await reader.read(READ_BYTES)
                # Exactly one whole packet, or the server hangs up.
                if len(data) < 14 or struct.unpack_from("<i", data)[0] != len(data) - 4:
                    return
                packet_id, packet_type = struct.unpack_from("<ii", data, 4)
                body = data[12:-2].decode(errors="replace")
                if packet_type == AUTH:
                    logged_in = body == self.password
                    self.bad_passwords += not logged_in
                    send(packet_id if logged_in else -1, AUTH_RESPONSE, "")
                elif not logged_in:
                    send(-1, AUTH_RESPONSE, "")
                elif packet_type != EXECCOMMAND:
                    send(packet_id, RESPONSE_VALUE, f"Unknown request {packet_type:x}")
                else:
                    self.commands.append(body)
                    answer = self.run(body.removeprefix("/"))
                    for start in range(0, max(len(answer), 1), SPLIT_AT):
                        send(packet_id, RESPONSE_VALUE, answer[start : start + SPLIT_AT])
                await writer.drain()
                if self.stops > stops:
                    return
        except ConnectionError:
            pass
        finally:
            self._writers.discard(writer)
            writer.close()

    def lines(self, *lines: str) -> str:
        """Several lines as this server sends them."""
        return "".join(f"{line}\n" for line in lines) if self.paper else "".join(lines)

    def selected(self, text: str) -> str:
        """What becomes of "@a" in messages and reasons."""
        return re.sub(r"@[aeprs]", ", ".join(self.players), text)

    def run(self, command: str) -> str:
        name, _, rest = command.partition(" ")
        if name.startswith("minecraft:") and self.paper:
            name = name.removeprefix("minecraft:")
        elif name == "list" and self.list_plugin:
            return "§6There are §c1§6 out of maximum §c20§6 players online."
        if name == "list" and rest in ("", "uuids"):
            return self._list(uuids=rest == "uuids")
        if name in ("kick", "ban") and rest:
            return self._remove(name, *rest.partition(" ")[::2])
        if name == "tellraw" and rest.startswith("@a "):
            if not self.players:
                return "No player was found"
            self.messages.append(json.loads(rest[3:])["text"])
            return ""
        if name == "help":
            return self._help(command, rest)
        if name == "stop":
            self.stops += 1
            return "Stopping the server"
        if name == "difficulty" and not rest:
            return "Usage: /difficulty <new>" if self.old else "The difficulty is Easy"
        if name == "tick" and rest == "query" and not self.old:
            return (
                "The game is running normallyTarget tick rate: 20.0 per second.\n"
                f"Average time per tick: {self.tick_ms}ms (Target: 50.0ms)"
                "Percentiles: P50: 0.2ms P95: 1.1ms P99: 1.8ms. Sample: 100"
            )
        if self.old:
            return "Unknown command. Try /help for a list of commands"
        return self.lines(UNKNOWN, f"{command}<--[HERE]")

    def _list(self, *, uuids: bool) -> str:
        if uuids:
            names = [f"{name} ({offline_uuid(name)})" for name in self.players]
        else:
            names = [self.prefixes.get(name, "") + name for name in self.players]
        count = f"{len(self.players)}/{self.max_players}"
        if not self.old:
            count = f"{len(self.players)} of a max of {self.max_players}"
        gap = "" if self.old else " "
        return f"There are {count} players online:{gap}{', '.join(names)}"

    def _remove(self, command: str, name: str, reason: str) -> str:
        if name not in self.players:
            return f"Player '{name}' cannot be found" if self.old else "No player was found"
        reason = self.selected(reason) or "by an operator"
        self.players.remove(name)
        self.kicked[name] = reason
        if command == "ban":
            self.banned[name] = reason
            return f"Banned {name}: {reason}"
        return f"Kicked {name}: {reason}"

    def _help(self, command: str, page: str) -> str:
        if self.old:
            number = int(page or 1)
            title = f"--- Showing help page {number} of {len(OLD_HELP)} (/help <page>) ---"
            return title + "".join(OLD_HELP[number - 1])
        if self.paper and not command.startswith("minecraft:"):
            return self.lines("§e--- §fHelp: §rIndex (1/23) §e---", "§6/ban: §fA Mojang command.")
        return "".join(HELP + PAPER_HELP if self.paper else HELP)
