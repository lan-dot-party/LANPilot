#!/usr/bin/env python3
"""Work out the numbers TOXIKK's servers give to classes, properties and functions.

An Unreal Engine 3 server names nothing on the network: a function call is "field 179 of
the object on channel 2". Both sides derive these numbers from the game's script packages.
LANPilot has no game files, so the few numbers it needs are worked out once and shipped.
Run this script on an installed game or server when a new version appears:

    python3 scripts/build_toxikk_netfields.py <TOXIKK>/UDKGame/Script \\
        src/lanpilot/games/toxikk/netfields.py

The packages are read as data and never executed; the result contains numbers and value
types, and names only for the fields LANPilot uses. Only the standard library is needed.

How the numbers come about (checked against a server, docs/games/toxikk.md):

* A class's fields are the replicated properties and network functions of its base class,
  then its own, ordered by their position in the package. A function that overrides one of
  a base class keeps that one's number.
* A class is announced by its default object. That object's number is its position in the
  package plus the number of objects in all packages before it.
"""

from __future__ import annotations

import struct
import sys
from dataclasses import dataclass
from pathlib import Path

MAGIC = 0x9E2A83C1
VERSION = 868
CPF_NET, CPF_PARM, CPF_RETURN = 0x20, 0x80, 0x400
FUNC_NET, FUNC_NET_SERVER = 0x40, 0x200000

PACKAGE = "Cruzade"
CONTROLLERS = {  # controller class -> class of the player entries in the same game types
    "CRZPlayerController": "CRZPlayerReplicationInfo",
    "CRZSSPlayerController": "CRZSSPlayerReplicationInfo",
    "CRZARPlayerController": "CRZARPlayerReplicationInfo",
    "CRZTTPlayerController": "CRZTTPlayerReplicationInfo",
    "CRZEntryPlayerController": "CRZPlayerReplicationInfo",
}
TEAM = "CRZTeamInfo"
MAP_VOTE = "CRZVoteReplicationInfo"
USED = {
    "Controller": {"PlayerReplicationInfo"},
    "PlayerController": {"ClientTravel", "ClientMessage", "TeamMessage"},
    "UTPlayerController": {
        "ServerAdmin",
        "ServerAdminLogin",
        "ServerChangeMap",
        "ServerKickBan",
        "ServerRestartMap",
    },
    "PlayerReplicationInfo": {
        "PlayerID",
        "PlayerName",
        "Ping",
        "Score",
        "Team",
        "bAdmin",
        "bBot",
        "bIsInactive",
        "bOnlySpectator",
    },
    "TeamInfo": {"TeamIndex"},
    "Actor": {"Owner"},
    MAP_VOTE: {
        "ClientBeginVoting",
        "ClientReceiveMapVoteData",
        "ClientReceiveVoteOptions",
        "ServerClientIsReady",
    },
}


class Reader:
    def __init__(self, data: bytes, position: int = 0) -> None:
        self.data = data
        self.position = position

    def _unpack(self, layout: str) -> int:
        (value,) = struct.unpack_from("<" + layout, self.data, self.position)
        self.position += struct.calcsize("<" + layout)
        return int(value)

    def i32(self) -> int:
        return self._unpack("i")

    def u32(self) -> int:
        return self._unpack("I")

    def u16(self) -> int:
        return self._unpack("H")

    def u8(self) -> int:
        return self._unpack("B")

    def u64(self) -> int:
        return self._unpack("Q")

    def raw(self, count: int) -> bytes:
        data = self.data[self.position : self.position + count]
        if count < 0 or len(data) != count:
            raise ValueError("unexpected end of the package")
        self.position += count
        return data

    def string(self) -> str:
        length = self.i32()
        if length >= 0:
            return self.raw(length).rstrip(b"\0").decode("latin-1")
        return self.raw(-length * 2).decode("utf-16-le").rstrip("\0")


@dataclass(frozen=True)
class Export:
    index: int
    type: int
    base: int
    outer: int
    name: str
    size: int
    offset: int


class Package:
    def __init__(self, path: Path) -> None:
        self.data = path.read_bytes()
        reader = Reader(self.data)
        if reader.u32() != MAGIC:
            raise ValueError(f"{path.name} is not a script package")
        version = reader.u16()
        if version != VERSION:
            raise ValueError(f"{path.name} has version {version}, expected {VERSION}")
        reader.u16()  # licensee version
        reader.i32()  # header size
        reader.string()  # folder
        reader.u32()  # flags
        counts = [reader.i32() for _ in range(7)]
        names, names_at, exports, exports_at, imports, imports_at, _ = counts
        reader.raw(16)  # GUID tables, thumbnails
        self.guid = reader.raw(16)
        for _ in range(reader.i32()):
            reader.raw(12)  # generations
        reader.raw(8)  # engine and cooker version
        if reader.u32():
            raise ValueError(f"{path.name} is compressed")

        reader.position = names_at
        self.names = []
        for _ in range(names):
            self.names.append(reader.string())
            reader.u64()
        reader.position = imports_at
        self.imports: list[tuple[int, str]] = []
        for _ in range(imports):
            reader.raw(16)  # package and class of the class
            outer = reader.i32()
            self.imports.append((outer, self.name(reader)))
        reader.position = exports_at
        self.exports: list[Export] = []
        for index in range(exports):
            kind, base, outer, name = reader.i32(), reader.i32(), reader.i32(), self.name(reader)
            reader.raw(12)  # archetype, object flags
            size, offset = reader.i32(), reader.i32()
            reader.u32()  # export flags
            for _ in range(reader.i32()):
                reader.i32()
            reader.raw(20)  # GUID, package flags
            self.exports.append(Export(index, kind, base, outer, name, size, offset))
        self.by_path = {self.path(export.index + 1).lower(): export for export in self.exports}

    def name(self, reader: Reader) -> str:
        index, number = reader.i32(), reader.i32()
        return self.names[index] + (f"_{number - 1}" if number else "")

    def path(self, reference: int) -> str:
        parts: list[str] = []
        while reference:
            if reference > 0:
                export = self.exports[reference - 1]
                parts.append(export.name)
                reference = export.outer
            else:
                reference, name = self.imports[-reference - 1]
                parts.append(name)
        return ".".join(reversed(parts))

    def type_name(self, export: Export) -> str:
        return self.path(export.type).rpartition(".")[2] if export.type else "Class"


@dataclass(frozen=True)
class Item:
    """A property or function with the values this script needs."""

    package: Package
    export: Export
    type: str
    following: int
    flags: int
    count: int = 1  # of a static array
    reference: int = 0  # enum, struct
    children: int = 0  # of a function
    base: int = 0  # the function this one overrides


class Game:
    def __init__(self, folder: Path) -> None:
        self.files = {path.stem.lower(): path for path in folder.glob("*.u")}
        self.packages: dict[str, Package] = {}

    def package(self, name: str) -> Package:
        name = name.lower()
        if name not in self.packages:
            self.packages[name] = Package(self.files[name])
        return self.packages[name]

    def resolve(self, package: Package, reference: int) -> tuple[Package, Export]:
        if reference > 0:
            return package, package.exports[reference - 1]
        root, _, path = package.path(reference).partition(".")
        target = self.package(root)
        return target, target.by_path[path.lower()]

    @staticmethod
    def open(package: Package, export: Export) -> Reader:
        reader = Reader(package.data, export.offset)
        reader.i32()  # position in the package once more
        if package.type_name(export) != "Class" and package.name(reader) != "None":
            raise ValueError(f"{export.name} has properties of its own")
        return reader

    def item(self, package: Package, export: Export) -> Item | None:
        kind = package.type_name(export)
        if kind == "Function":
            reader = self.open(package, export)
            following, base = reader.i32(), reader.i32()
            reader.i32()
            children = reader.i32()
            reader.raw(16)  # source text and its place, size of the code in memory
            reader.raw(reader.i32())  # code
            reader.raw(3)
            return Item(
                package, export, kind, following, reader.u32(), children=children, base=base
            )
        if not kind.endswith("Property"):
            return None
        reader = self.open(package, export)
        following, count, flags = reader.i32(), reader.i32(), reader.u64()
        package.name(reader)  # category
        reader.i32()
        if flags & CPF_NET:
            reader.u16()
        reference = reader.i32() if kind in ("ByteProperty", "StructProperty") else 0
        return Item(package, export, kind, following, flags, count, reference)

    def members(self, package: Package, reference: int) -> list[Item]:
        """The linked list of a struct's or function's children, properties only."""
        found = []
        while reference:
            package, export = self.resolve(package, reference)
            item = self.item(package, export)
            if item is None or item.type == "Function":
                break
            found.append(item)
            reference = item.following
        return found

    def kind(self, item: Item) -> object:
        """How a value of the property is written, as ``ue3net.Kind``."""
        single = self._single_kind(item)
        return ("list", item.count, single) if item.count > 1 else single

    def _single_kind(self, item: Item) -> object:
        simple = {
            "BoolProperty": "bool",
            "IntProperty": "int",
            "FloatProperty": "float",
            "StrProperty": "string",
            "NameProperty": "name",
            "ObjectProperty": "object",
            "ClassProperty": "object",
            "ComponentProperty": "object",
        }
        if item.type in simple:
            return simple[item.type]
        if item.type == "ByteProperty":
            if not item.reference:
                return "byte"
            package, export = self.resolve(item.package, item.reference)
            reader = self.open(package, export)
            reader.i32()
            return ("bits", max(0, (reader.i32() - 2).bit_length()))
        if item.type == "StructProperty":
            package, export = self.resolve(item.package, item.reference)
            if export.name in ("Vector", "Rotator"):
                return export.name.lower()
            return ("struct", tuple(self.kind(member) for member in self.struct(package, export)))
        raise ValueError(f"{item.export.name}: no rule for {item.type}")

    def struct(self, package: Package, export: Export) -> list[Item]:
        reader = self.open(package, export)
        reader.i32()
        base = reader.i32()
        reader.i32()
        inherited = self.struct(*self.resolve(package, base)) if base else []
        return inherited + self.members(package, reader.i32())

    def chain(self, name: str) -> list[tuple[Package, Export]]:
        package = self.package(PACKAGE)
        export = package.by_path[name.lower()]
        found = [(package, export)]
        while export.base:
            package, export = self.resolve(package, export.base)
            found.append((package, export))
        return found[::-1]

    def own_fields(self, package: Package, owner: Export) -> list[Item]:
        items = []
        for export in package.exports:
            if export.outer != owner.index + 1:
                continue
            item = self.item(package, export)
            if item is None:
                continue
            if item.type == "Function":
                if item.flags & FUNC_NET and not item.base:
                    items.append(item)
            elif item.flags & CPF_NET:
                items.append(item)
        return items

    def field(self, owner: str, item: Item) -> str:
        used = item.export.name in USED.get(owner, ())
        name = item.export.name if used else ""
        if item.type != "Function":
            return f'    NetField("{name}", {literal(self.kind(item))}),'
        if item.flags & FUNC_NET_SERVER and not used:
            return "    NetField(),"  # called by clients only, so never received
        parameters = tuple(
            self.kind(member)
            for member in self.members(item.package, item.children)
            if member.flags & CPF_PARM and not member.flags & CPF_RETURN
        )
        return f'    NetField("{name}", parameters={literal(parameters)}),'


def literal(value: object) -> str:
    if isinstance(value, tuple):
        inner = ", ".join(literal(item) for item in value)
        return f"({inner},)" if len(value) == 1 else f"({inner})"
    return f'"{value}"' if isinstance(value, str) else repr(value)


def build(folder: Path) -> str:
    game = Game(folder)
    own: dict[str, list[str]] = {}
    chains: dict[str, list[str]] = {}
    packages: dict[str, Package] = {}
    for name in dict.fromkeys([*CONTROLLERS, *CONTROLLERS.values(), TEAM, MAP_VOTE]):
        chains[name] = []
        for package, export in game.chain(name):
            if export.name not in own:
                own[export.name] = [
                    game.field(export.name, item) for item in game.own_fields(package, export)
                ]
            if own[export.name]:
                chains[name].append(export.name)
    for name, package in game.packages.items():
        packages[name] = package

    script = game.package(PACKAGE)
    lines = [
        '"""Numbers of the classes and fields of TOXIKK LANPilot uses on the network.',
        "",
        "Generated by scripts/build_toxikk_netfields.py from the game's script packages; do not",
        "edit. Fields without a name are only there to be counted and skipped.",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "from lanpilot.core.transports.ue3net import NetClass, NetField",
        "",
        "#: The packages the numbers were worked out from. A server with others runs another",
        "#: version of the game, whose numbers may differ.",
        "PACKAGES = {",
        *(f'    "{name}": "{package.guid.hex()}",' for name, package in sorted(packages.items())),
        "}",
        "",
    ]
    for name, fields in own.items():
        if fields:
            lines += [f"_{name} = (", *fields, ")", ""]

    def net_class(name: str) -> str:
        default = script.by_path[f"default__{name}".lower()]
        return f'NetClass("{name}", {default.index}, {" + ".join("_" + c for c in chains[name])})'

    lines += ["#: The controller of a player and the entry in the player list that goes with it,"]
    lines += ["#: per group of game types."]
    lines += ["CONTROLLERS = (", *(f"    {net_class(name)}," for name in CONTROLLERS), ")"]
    lines += ["PLAYERS = {"]
    lines += [f'    "{name}": {net_class(player)},' for name, player in CONTROLLERS.items()]
    lines += ["}", f"TEAM = {net_class(TEAM)}", f"MAP_VOTE = {net_class(MAP_VOTE)}", ""]
    return "\n".join(lines)


def main() -> int:
    if len(sys.argv) != 3:
        sys.stderr.write(f"usage: {sys.argv[0]} <folder with the .u files> <output file>\n")
        return 2
    Path(sys.argv[2]).write_text(build(Path(sys.argv[1])), "utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
