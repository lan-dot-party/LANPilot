"""Simulator of a Wurm Unlimited server, the way the measured server answered
(docs/games/survival.md): Java RMI over TCP, and the Steam query over UDP.

    async with WurmSimulator(password="secret") as server:
        adapter = WurmAdapter(WurmConnection(host="127.0.0.1", port=server.port,
            query_port=server.query_port, password="secret"))

Registry and interface have a port each. The registry names a host that does not exist, as real
servers name inner addresses.
"""

from __future__ import annotations

import asyncio
import contextlib
import struct
from collections.abc import Mapping
from types import TracebackType
from typing import Self, cast

from lanpilot.core.transports.javarmi import JavaReader, method_hash
from lanpilot.testing.own_rcon import A2S_QUERY

LOOPBACK = "127.0.0.1"
TEXT, MAP = "Ljava/lang/String;", "Ljava/util/Map;"
STREAM = b"\xac\xed\x00\x05"
HEAD = b"JRMI\x00\x02\x4c\x50" + STREAM + b"\x77\x22"
HOUSEKEEPING = bytes(14)
OBJECT = b"\x01\x02" * 11


def _text(value: str) -> bytes:
    data = value.encode()
    return struct.pack(">H", len(data)) + data


def _string(value: str) -> bytes:
    return b"\x74" + _text(value)


def _class(
    name: str, flags: int, fields: bytes = b"", count: int = 0, parent: bytes = b""
) -> bytes:
    """A class description that says nothing about where the class comes from."""
    head = b"\x72" + _text(name) + bytes(8) + bytes([flags]) + struct.pack(">H", count)
    return head + fields + b"\x78" + (parent or b"\x70")


def java_map(items: Mapping[str, str] | Mapping[int, str]) -> bytes:
    """A ``java.util.HashMap``. The class of the numbers is described once and then named."""
    out = b"\x73" + _class("java.util.HashMap", 3, b"F" + _text("loadFactor"), 1)
    out += struct.pack(">f", 0.75) + b"\x77\x08" + struct.pack(">ii", 16, len(items))
    described = False
    for key, value in items.items():
        if isinstance(key, str):
            out += _string(key)
        else:
            number = _class("java.lang.Number", 2)
            long = _class("java.lang.Long", 2, b"J" + _text("value"), 1, number)
            # The map has the numbers 0 (class) and 1 (object), the class of the key is the next.
            out += b"\x73" + (b"\x71\x00\x7e\x00\x02" if described else long)
            out += struct.pack(">q", key)
            described = True
        out += _string(value)
    return out + b"\x78"


def java_error(name: str) -> bytes:
    """An exception of the server, and ``name`` as what caused it."""
    remote = _class("java.rmi.RemoteException", 2, b"L" + _text("detail") + _string("LT;"), 1)
    outer = b"\x73" + _class("java.rmi.ServerException", 2, parent=remote)
    return outer + b"\x73" + _class(name, 2)


class _Query(asyncio.DatagramProtocol):
    def __init__(self, server: WurmSimulator) -> None:
        self.server = server

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        # No isinstance(): on Python 3.11 the transport is no DatagramTransport.
        self.transport = cast(asyncio.DatagramTransport, transport)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if data.startswith(A2S_QUERY):
            self.transport.sendto(self.server.info(), addr)


class WurmSimulator:
    def __init__(self, *, password: str = "secret") -> None:  # noqa: S107 - a test double
        self.password = password
        self.port = 0
        self.query_port = 0
        #: Name -> kingdom.
        self.players: dict[str, int] = {}
        #: Players with rights, whom the list of addresses leaves out.
        self.staff: set[str] = set()
        self.banned: dict[str, tuple[str, int]] = {}
        self.messages: list[str] = []
        self.stops: list[tuple[str, int, str]] = []
        self.login_server = True
        self.calls = 0
        self.lookups = 0
        #: The object's number; another one after a start of the server.
        self.number = OBJECT
        #: Sent instead of an answer to a call.
        self.garbage: bytes | None = None
        self._servers: list[asyncio.Server] = []
        self._object_port = 0
        self._udp: asyncio.DatagramTransport | None = None
        self._methods = {
            method_hash(f"getPlayerIPAddresses({TEXT}){MAP}"): "addresses",
            method_hash(f"getPlayersForKingdom({TEXT}I){MAP}"): "kingdom",
            method_hash(f"ban({TEXT}{TEXT}{TEXT}I){TEXT}"): "ban",
            method_hash(f"broadcastMessage({TEXT}{TEXT})V"): "say",
            method_hash(f"startShutdown({TEXT}{TEXT}I{TEXT})V"): "stop",
        }

    async def __aenter__(self) -> Self:
        for handler in (self._registry, self._interface):
            self._servers.append(await asyncio.start_server(handler, LOOPBACK, 0))
        self.port, self._object_port = (
            int(server.sockets[0].getsockname()[1]) for server in self._servers
        )
        self._udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: _Query(self), local_addr=(LOOPBACK, 0)
        )
        self.query_port = self._udp.get_extra_info("sockname")[1]
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if self._udp is not None:
            self._udp.close()
        for server in self._servers:
            server.close()

    def info(self) -> bytes:
        texts = (b"LAN world", b"Ocrea", b"wurmunlimitedserver", b"Wurm Unlimited Server")
        return (
            b"\xff\xff\xff\xffI\x11"
            + b"".join(text + b"\0" for text in texts)
            + struct.pack("<HBBB", 0, len(self.players), 10, 0)
            + b"dl\x01\x011.0.0.0\0\x20version=1.9.1.5;\0"
        )

    # --- RMI -----------------------------------------------------------------------------------

    @staticmethod
    async def _read(reader: asyncio.StreamReader) -> tuple[bytes, int, int, JavaReader]:
        """The object, the operation, the method and its arguments. A call has no end of its own;
        the client writes it in one piece."""
        data = await reader.read(64 * 1024)
        if not data.startswith(HEAD):
            raise ConnectionError
        place = len(HEAD)
        operation, method = struct.unpack_from(">iq", data, place + 22)
        return data[place : place + 22], operation, method, JavaReader(data[place + 34 :])

    @staticmethod
    async def _answer(writer: asyncio.StreamWriter, good: bool, plain: bytes, rest: bytes) -> None:
        block = bytes([1 if good else 2]) + HOUSEKEEPING + plain
        with contextlib.suppress(ConnectionError):
            writer.write(b"\x51" + STREAM + bytes([0x77, len(block)]) + block + rest)
            await writer.drain()
            writer.close()

    async def _registry(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        number, operation, _, arguments = await self._read(reader)
        self.lookups += 1
        if number != bytes(22) or operation != 2 or arguments.value() != "wuinterface":
            await self._answer(writer, False, b"", java_error("java.rmi.NotBoundException"))
            return
        place = _text("UnicastRef") + _text("server.invalid")
        place += struct.pack(">i", self._object_port) + self.number + b"\x00"
        handler = b"\x73" + _class(
            "java.rmi.server.RemoteObjectInvocationHandler",
            2,
            parent=_class("java.rmi.server.RemoteObject", 3),
        )
        handler += bytes([0x77, len(place)]) + place + b"\x78"
        parent = _class("java.lang.reflect.Proxy", 2, b"L" + _text("h") + _string("LH;"), 1)
        proxy = b"\x73\x7d" + struct.pack(">i", 1) + _text("java.rmi.Remote") + b"\x78" + parent
        await self._answer(writer, True, b"", proxy + handler)

    async def _interface(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        number, _, method, arguments = await self._read(reader)
        self.calls += 1
        if self.garbage is not None:
            writer.write(self.garbage)
            writer.close()
            return
        if number != self.number:
            error = "java.rmi.NoSuchObjectException"
            await self._answer(writer, False, b"", java_error(error))
            return
        if method not in self._methods:
            error = "java.rmi.UnmarshalException"
            await self._answer(writer, False, b"", java_error(error))
            return
        if arguments.value() != self.password:
            await self._answer(writer, False, b"", java_error("java.rmi.AccessException"))
            return
        await self._answer(writer, True, b"", self._run(self._methods[method], arguments))

    def _run(self, method: str, arguments: JavaReader) -> bytes:
        def text() -> str:
            return str(arguments.value())

        def integer() -> int:
            return int(struct.unpack(">i", arguments.block())[0])

        match method:
            case "addresses":
                return java_map(
                    {name: "192.0.2.5" for name in self.players if name not in self.staff}
                )
            case "kingdom":
                wanted = integer()
                members = [name for name, kingdom in self.players.items() if kingdom == wanted]
                return java_map({1000 + place: name for place, name in enumerate(members)})
            case "ban":
                name, reason, days = text(), text(), integer()
                if not self.login_server:
                    return _string("LAN world not login server. IPBan failed.")
                self.banned[name] = (reason, days)
                return _string(f"Login server banned {name}: {reason} for {days} days.")
            case "say":
                self.messages.append(text())
            case "stop":
                self.stops.append((text(), integer(), text()))
        return b""
