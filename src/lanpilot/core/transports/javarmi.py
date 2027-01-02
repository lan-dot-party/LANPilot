"""Java RMI: calling methods of a server written in Java, as far as LANPilot needs it.

The wire protocol is public (Java RMI specification, chapter 10; Java Object Serialization
specification, chapter 6). Every call is a connection of its own ("SingleOpProtocol"): the client
writes the whole call, the server answers and hangs up.

Nothing of an answer is ever turned into an object or run: ``JavaReader`` only takes the stream
apart. It knows numbers, texts, maps and exceptions; anything else becomes a ``JavaObject`` with
its fields.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import struct
from collections.abc import Sequence
from dataclasses import dataclass, field

from lanpilot.core.adapters import CommandRejectedError, ProtocolError, ServerUnreachableError
from lanpilot.i18n import M

MAX_ANSWER_BYTES = 4 * 1024 * 1024
MAX_DEPTH = 40
MAX_ITEMS = 200_000
MAX_TEXT_BYTES = 0xFFFF

_START = b"JRMI\x00\x02\x4c"  # version 2, one call per connection
_CALL, _RETURN = b"\x50", 0x51
_STREAM = b"\xac\xed\x00\x05"
_NORMAL = 1
_REGISTRY = bytes(22)  # the registry is the object with the number 0
_LOOKUP, _REGISTRY_HASH = 2, 4905912898345647071

_NULL, _REFERENCE, _CLASS, _OBJECT, _STRING, _ARRAY = 0x70, 0x71, 0x72, 0x73, 0x74, 0x75
_BLOCK, _END_BLOCK, _LONG_BLOCK, _LONG_STRING, _PROXY = 0x77, 0x78, 0x7A, 0x7C, 0x7D
_WRITES_ITSELF, _SERIALIZABLE, _EXTERNAL, _EXTERNAL_BLOCKS = 1, 2, 4, 8
_PRIMITIVES = {
    "B": ">b",
    "C": ">H",
    "D": ">d",
    "F": ">f",
    "I": ">i",
    "J": ">q",
    "S": ">h",
    "Z": ">?",
}


@dataclass(eq=False)
class _Class:
    name: str
    flags: int = 0
    fields: list[tuple[str, str]] = field(default_factory=list)  # type code, name
    parent: _Class | None = None


@dataclass
class JavaObject:
    """An object that was taken apart: its fields, and what its class wrote besides them."""

    name: str
    fields: dict[str, object] = field(default_factory=dict)
    data: bytes = b""
    extra: list[object] = field(default_factory=list)


class JavaReader:
    """Reads a stream of Java's serialization."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._place = 0
        self._handles: list[object] = []
        self._items = 0

    def take(self, count: int) -> bytes:
        part = self._data[self._place : self._place + count]
        if count < 0 or len(part) != count:
            raise _unreadable()
        self._place += count
        return part

    def number(self, form: str) -> int:
        (value,) = struct.unpack(form, self.take(struct.calcsize(form)))
        return int(value)

    def _text(self) -> str:
        # Java writes U+0000 and characters beyond U+FFFF in its own way; they get replaced.
        return self.take(self.number(">H")).decode("utf-8", "replace")

    def block(self) -> bytes:
        """A run of plain values; empty if something else comes."""
        data = b""
        while self._place < len(self._data) and self._data[self._place] in (_BLOCK, _LONG_BLOCK):
            long = self.take(1)[0] == _LONG_BLOCK
            data += self.take(self.number(">i" if long else ">B"))
        return data

    def value(self, depth: int = 0) -> object:
        """The next object: ``None``, a text, a number in its wrapper, a dict, a list or a
        ``JavaObject``."""
        self._items += 1
        if depth > MAX_DEPTH or self._items > MAX_ITEMS:
            raise _unreadable()
        kind = self.take(1)[0]
        if kind == _NULL:
            return None
        if kind == _REFERENCE:
            return self._handle()
        if kind in (_STRING, _LONG_STRING):
            text = (
                self._text()
                if kind == _STRING
                else self.take(self.number(">q")).decode("utf-8", "replace")
            )
            self._handles.append(text)
            return text
        if kind == _OBJECT:
            return self._object(depth)
        if kind == _ARRAY:
            return self._array(depth)
        if kind in (_CLASS, _PROXY):
            self._place -= 1
            return self._class(depth)
        raise _unreadable()

    def _handle(self) -> object:
        index = self.number(">i") - 0x7E0000
        if not 0 <= index < len(self._handles):
            raise _unreadable()
        return self._handles[index]

    def _class(self, depth: int) -> _Class | None:
        if depth > MAX_DEPTH:
            raise _unreadable()
        kind = self.take(1)[0]
        if kind == _NULL:
            return None
        if kind == _REFERENCE:
            known = self._handle()
            if not isinstance(known, _Class):
                raise _unreadable()
            return known
        if kind == _PROXY:
            found = _Class("$Proxy", _SERIALIZABLE)
            self._handles.append(found)
            for _ in range(self.number(">i")):
                self._text()  # fails at the end of the data at the latest
        elif kind == _CLASS:
            found = _Class(self._text())
            self.take(8)
            self._handles.append(found)
            found.flags = self.take(1)[0]
            for _ in range(self.number(">H")):
                code, name = chr(self.take(1)[0]), self._text()
                if code in "L[":
                    self.value(depth + 1)  # the name of the field's class
                elif code not in _PRIMITIVES:
                    raise _unreadable()
                found.fields.append((code, name))
        else:
            raise _unreadable()
        self._rest(depth)  # where the class comes from
        found.parent = self._class(depth + 1)
        return found

    def _rest(self, depth: int) -> tuple[bytes, list[object]]:
        """Everything up to the end of what a class wrote itself."""
        data = b""
        objects: list[object] = []
        while True:
            data += self.block()
            if self.take(1)[0] == _END_BLOCK:
                return data, objects
            self._place -= 1
            objects.append(self.value(depth + 1))

    def _object(self, depth: int) -> object:
        described = self._class(depth + 1)
        if described is None:
            raise _unreadable()
        result = JavaObject(described.name)
        place = len(self._handles)
        self._handles.append(result)
        line: list[_Class] = []
        step: _Class | None = described
        while step is not None:
            if step in line or len(line) > MAX_DEPTH:
                raise _unreadable()
            line.append(step)
            step = step.parent
        for part in reversed(line):  # the oldest ancestor comes first
            if part.flags & _EXTERNAL:
                if not part.flags & _EXTERNAL_BLOCKS:
                    raise _unreadable()
                wrote = self._rest(depth)
            else:
                for code, name in part.fields:
                    result.fields[name] = self._field(code, depth)
                if not part.flags & _WRITES_ITSELF:
                    continue
                wrote = self._rest(depth)
            result.data += wrote[0]
            result.extra += wrote[1]
        plain = _simplified(result)
        self._handles[place] = plain
        return plain

    def _field(self, code: str, depth: int) -> object:
        if code in "L[":
            return self.value(depth + 1)
        form = _PRIMITIVES[code]
        (value,) = struct.unpack(form, self.take(struct.calcsize(form)))
        return value

    def _array(self, depth: int) -> list[object]:
        described = self._class(depth + 1)
        if described is None or len(described.name) < 2:
            raise _unreadable()
        items: list[object] = []
        self._handles.append(items)
        count = self.number(">i")
        if not 0 <= count <= MAX_ITEMS:
            raise _unreadable()
        code = described.name[1]
        if code not in "L[" and code not in _PRIMITIVES:
            raise _unreadable()
        for _ in range(count):
            items.append(self._field(code, depth))
        return items


def _simplified(item: JavaObject) -> object:
    """Numbers and maps as Python has them."""
    if item.name.startswith("java.lang.") and set(item.fields) == {"value"}:
        return item.fields["value"]
    if item.name in ("java.util.HashMap", "java.util.LinkedHashMap"):
        keys, values = item.extra[::2], item.extra[1::2]
        if len(keys) != len(values) or any(isinstance(key, dict | list) for key in keys):
            raise _unreadable()
        try:
            return dict(zip(keys, values, strict=True))
        except TypeError as exc:
            raise _unreadable() from exc
    return item


def _unreadable() -> ProtocolError:
    return ProtocolError(M("The server's answer could not be read."))


class JavaError(CommandRejectedError):
    """A method ended with an exception. ``names`` are its class and those of its causes."""

    def __init__(self, names: Sequence[str]) -> None:
        super().__init__(
            M("The server answered with an error: {name}", name=names[-1][:100] if names else "?")
        )
        self.names = tuple(names)


def _error(value: object) -> JavaError:
    names: list[str] = []
    while isinstance(value, JavaObject) and len(names) < 10:
        names.append(value.name)
        fields = value.fields
        value = fields.get("detail") or fields.get("cause")
    return JavaError(names)


# --- calls --------------------------------------------------------------------------------------


def text(value: str) -> bytes:
    """An argument of the type ``String``."""
    # Java writes characters beyond U+FFFF as the two halves UTF-16 has for them.
    wide = value.encode("utf-16-le", "replace")
    halves = struct.unpack(f"<{len(wide) // 2}H", wide)
    data = "".join(map(chr, halves)).encode("utf-8", "surrogatepass")
    if len(data) > MAX_TEXT_BYTES or "\0" in value:
        raise CommandRejectedError(M("The text cannot be sent to the server."))
    return bytes([_STRING]) + struct.pack(">H", len(data)) + data


def integer(value: int) -> bytes:
    """An argument of the type ``int``."""
    return bytes([_BLOCK, 4]) + struct.pack(">i", value)


def method_hash(signature: str) -> int:
    """The number of a method: name and types as the JVM writes them, ``isUp()Z``."""
    data = signature.encode()
    digest = hashlib.sha1(struct.pack(">H", len(data)) + data, usedforsecurity=False).digest()
    (number,) = struct.unpack("<q", digest[:8])
    return int(number)


@dataclass(frozen=True)
class RemoteObject:
    host: str
    port: int
    number: bytes  # 22 bytes


async def _exchange(target: RemoteObject, operation: int, number: int, data: bytes) -> JavaReader:
    head = target.number + struct.pack(">iq", operation, number)
    request = _START + _CALL + _STREAM + bytes([_BLOCK, len(head)]) + head + data
    try:
        reader, writer = await asyncio.open_connection(target.host, target.port)
    except OSError as exc:
        raise ServerUnreachableError(M("Nothing answers on the RMI port.")) from exc
    answer = b""
    try:
        writer.write(request)
        await writer.drain()
        while part := await reader.read(64 * 1024):
            answer += part
            if len(answer) > MAX_ANSWER_BYTES:
                raise ProtocolError(M("The server's answer is too long."))
    except OSError as exc:
        raise ServerUnreachableError(M("The server stopped answering on its RMI port.")) from exc
    finally:
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()
    if not answer:
        raise ServerUnreachableError(M("The server stopped answering on its RMI port."))
    if answer[0] != _RETURN or answer[1:5] != _STREAM:
        raise _unreadable()
    return JavaReader(answer[5:])


async def call(
    target: RemoteObject, signature: str, *arguments: bytes, seconds: float = 5.0
) -> tuple[bytes, JavaReader]:
    """Call ``signature``. Returns the plain value of the answer, and where an object comes from."""
    return await _call(target, -1, method_hash(signature), b"".join(arguments), seconds)


async def _call(
    target: RemoteObject, operation: int, number: int, data: bytes, seconds: float
) -> tuple[bytes, JavaReader]:
    try:
        async with asyncio.timeout(seconds):
            reader = await _exchange(target, operation, number, data)
    except TimeoutError as exc:
        raise ServerUnreachableError(M("The server stopped answering on its RMI port.")) from exc
    head = reader.block()
    if len(head) < 15:  # how it ended, and a number for the server's housekeeping
        raise _unreadable()
    if head[0] != _NORMAL:
        raise _error(reader.value())
    return head[15:], reader


async def look_up(host: str, port: int, name: str, *, seconds: float = 5.0) -> RemoteObject:
    """Ask the registry where the object ``name`` is.

    The server names a host of its own there, which is often one of its inner addresses. LANPilot
    stays with ``host``, also because it must not be sent elsewhere with a password.
    """
    registry = RemoteObject(host, port, _REGISTRY)
    _, reader = await _call(registry, _LOOKUP, _REGISTRY_HASH, text(name), seconds)
    found: object = reader.value()
    if isinstance(found, JavaObject) and isinstance(found.fields.get("h"), JavaObject):
        found = found.fields["h"]
    if not isinstance(found, JavaObject):
        raise _unreadable()
    place = JavaReader(found.data)
    if place.take(place.number(">H")) != b"UnicastRef":
        raise _unreadable()
    place.take(place.number(">H"))
    object_port = place.number(">i")
    if not 1 <= object_port <= 65535:
        raise _unreadable()
    return RemoteObject(host, object_port, place.take(22))
