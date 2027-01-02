"""Simulators of the servers of San Andreas Multiplayer and Multi Theft Auto, the way the measured
servers answered (docs/games/sanandreas.md).

    async with SampSimulator(password="secret") as server:
        adapter = SampAdapter(SampConnection(host="127.0.0.1", port=server.port,
            rcon_password="secret"))

    async with MtaSimulator(username="lanpilot", password="secret") as server:
        adapter = MtaAdapter(MtaConnection(host="127.0.0.1", port=server.http_port,
            query_port=server.query_port, username="lanpilot", password="secret"))

SA-MP and open.mp (``SampSimulator``, one UDP port):

* Questions are ``SAMP``, six bytes and a letter; the answer repeats these eleven bytes. Shorter or
  foreign packets are not answered. ``rcon=False`` is ``rcon 0``: no answer to ``x`` at all.
* Every line an RCON command prints is a packet of its own; a command that prints nothing is not
  answered. ``changemode`` on SA-MP makes the server silent for ``loading`` seconds, on open.mp
  the old title stays for that time.
* ``raw`` replaces the body of the answer to a letter, ``drop_pings`` loses the next ``p`` packets,
  ``extra_lines`` are printed behind the ``players`` list, ``refuse_removal`` makes ``kick`` and
  ``ban`` print nothing, ``silent`` ends all answers.

MTA (``MtaSimulator``, HTTP, a UDP query port and a UDP socket for the LAN question):

* The HTTP part is written on plain streams: keep-alive, Basic authentication, the texts of the
  measured server. ``connections`` counts what the client opened, ``hang_up_next`` closes the
  connection instead of answering the next request, ``close_connections()`` ends idle ones.
* ``stuck`` loads nothing though the server says yes, ``reply_with`` is sent for every call after
  the login, ``flood`` silences the query, ``game`` is what the query says it is.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re
import socket
import struct
import time
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Self
from urllib.parse import unquote, urlsplit

from lanpilot.testing.own_rcon import _Udp

LOOPBACK = "127.0.0.1"
ENCODING = "cp1252"
SHORT = struct.Struct("<H")
LONG = struct.Struct("<I")
SCORE = struct.Struct("<i")

# --- SA-MP and open.mp -----------------------------------------------------------------------

PREFIX = 11  # "SAMP", six bytes, the letter
TITLES = {
    "grandlarc": "Grand Larceny",
    "lvdm": "Ventura's DM~MG",
    "rivershell": "Rivershell",
    "roleplay": "My RP v1",  # not in the catalogue
}
MODES = ("grandlarc", "lvdm", "rivershell")
OMP_VERSION = "omp 1.6.7.3218"
NO_PING = 0xFFFFFFFF
WRONG_PASSWORD = "Invalid RCON password."  # noqa: S105 - what the server says
MOST_COMMAND_BYTES = 250
MOST_CLIENTS = 100  # the server does not list more people


@dataclass
class SampPlayer:
    name: str
    score: int = 0
    ping: int = 20
    address: str = "192.0.2.10"
    bot: bool = False


class SampSimulator:
    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        omp: bool = False,
        loading: float = 0.0,
        rcon: bool = True,
        modes: tuple[str, ...] = MODES,
    ) -> None:
        self.password = password
        self.omp = omp
        self.loading = loading
        self.rcon = rcon
        self.name = "LANPilot Test SA-MP"
        self.language = "-"
        self.max_players = 50
        self.locked = False
        #: The files in the folder gamemodes and the titles the modes give themselves.
        self.files = dict(TITLES)
        #: The game modes of the configuration.
        self.configured = list(modes)
        self.current = modes[0]
        self.players: dict[int, SampPlayer] = {}
        self.commands: list[str] = []
        self.said: list[str] = []
        self.removed: list[tuple[str, int]] = []
        self.banned: list[str] = []
        self.loads = 0
        #: Packets with a wrong password.
        self.rejected = 0
        self.drop_pings = 0
        self.silent = False
        self.refuse_removal = False
        self.raw: dict[bytes, bytes] = {}
        self.extra_lines: list[str] = []
        #: SA-MP is still answering for this long after the order to load a mode.
        self.silence_delay = 0.05
        self.port = 0
        self._quiet = (0.0, 0.0)
        self._pending: tuple[str, float] | None = None
        self._udp = _Udp(self._handle)

    async def __aenter__(self) -> Self:
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: self._udp, local_addr=(LOOPBACK, 0), family=socket.AF_INET
        )
        self.port = int(transport.get_extra_info("sockname")[1])
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._udp.transport is not None:
            self._udp.transport.close()

    @property
    def title(self) -> str:
        return self.files.get(self.current, self.current)

    def join(
        self,
        name: str,
        *,
        score: int = 0,
        ping: int = 20,
        bot: bool = False,
        address: str | None = None,
    ) -> int:
        """A player or a bot; returns its number."""
        number = next(item for item in range(1000) if item not in self.players)
        self.players[number] = SampPlayer(
            name, score, ping, address or f"192.0.2.{10 + number}", bot
        )
        return number

    # --- packets -------------------------------------------------------------------------

    def _handle(self, data: bytes, addr: tuple[str, int]) -> None:
        self._tick()
        now = time.monotonic()
        if self.silent or len(data) < PREFIX or not data.startswith(b"SAMP"):
            return
        if self._quiet[0] <= now < self._quiet[1]:
            return
        prefix, letter, rest = data[:PREFIX], data[PREFIX - 1 : PREFIX], data[PREFIX:]
        if letter == b"x":
            for line in self._rcon(rest):
                text = line.encode(ENCODING, errors="replace")
                self._send(prefix + SHORT.pack(len(text)) + text, addr)
            return
        body = self.raw.get(letter)
        match letter:
            case b"i":
                body = self._info() if body is None else body
            case b"r":
                body = self._rules() if body is None else body
            case b"c":
                body = self._clients() if body is None else body
            case b"p":
                if self.drop_pings:
                    self.drop_pings -= 1
                    return
                body = rest[:4] if body is None else body
            case _:
                return
        if body is not None:
            self._send(prefix + body, addr)

    def _send(self, data: bytes, addr: tuple[str, int]) -> None:
        if self._udp.transport is not None:
            self._udp.transport.sendto(data, addr)

    def _tick(self) -> None:
        if self._pending is not None and time.monotonic() >= self._pending[1]:
            self.current = self._pending[0]
            self._pending = None

    @staticmethod
    def _text(text: str, size: struct.Struct = LONG) -> bytes:
        data = text.encode(ENCODING, errors="replace")
        return size.pack(len(data)) + data

    def _info(self) -> bytes:
        people = [item for item in self.players.values() if not item.bot]
        bots = len(self.players) - len(people)
        return (
            bytes([self.locked])
            + SHORT.pack(len(people))
            + SHORT.pack(max(0, self.max_players - bots))
            + self._text(self.name)
            + self._text(self.title)
            + self._text(self.language)
        )

    def _rules(self) -> bytes:
        rules = {
            "lagcomp": "On",
            "mapname": "San Andreas",
            "version": OMP_VERSION if self.omp else "0.3.7-R2",
            "weather": "2",
            "weburl": "www.sa-mp.com",
            "worldtime": "06:00",
        }
        if self.omp:
            rules = {"allowed_clients": "0.3.7, 0.3.DL", "artwork": "Disabled"} | rules
        body = SHORT.pack(len(rules))
        for key, value in rules.items():
            body += self._text(key, struct.Struct("<B")) + self._text(value, struct.Struct("<B"))
        return body

    def _clients(self) -> bytes | None:
        people = [item for item in self.players.values() if not item.bot]
        if len(people) > MOST_CLIENTS:
            return None
        body = SHORT.pack(len(people))
        for item in people:
            name = item.name.encode(ENCODING, errors="replace")[:255]
            body += bytes([len(name)]) + name + SCORE.pack(item.score)
        return body

    # --- RCON ----------------------------------------------------------------------------

    def _rcon(self, rest: bytes) -> list[str]:
        if not self.rcon:
            return []
        try:
            (size,) = SHORT.unpack_from(rest, 0)
            password = rest[2 : 2 + size]
            (length,) = SHORT.unpack_from(rest, 2 + size)
        except struct.error:
            return []
        command = rest[4 + size : 4 + size + length]
        if len(password) != size or len(command) != length:
            return []
        if password.decode(ENCODING, errors="replace") != self.password:
            self.rejected += 1
            return [WRONG_PASSWORD]
        text = command[:MOST_COMMAND_BYTES].decode(ENCODING, errors="replace")
        self.commands.append(text)
        return self._run(text)

    def _run(self, command: str) -> list[str]:
        word, _, argument = command.partition(" ")
        number = int(argument) if re.fullmatch(r"\d{1,9}", argument.strip()) else -1
        if match := re.fullmatch(r"gamemode(\d+)", word):
            if self.omp or int(match[1]) > 15:
                return self._unknown(word)
            return [self._gamemode(int(match[1]))]
        match word:
            case "pawn.main_scripts" if self.omp:
                names = " ".join(f"{name} 1" for name in self.configured)
                return [f'pawn.main_scripts = "{names}" (strings)']
            case "say":
                self.said.append(argument)
            case "echo":
                return [argument]
            case "players":
                return self._listed()
            case "kick" | "ban":
                return self._remove(word, number)
            case "changemode":
                self._change(argument.strip())
            case "cmdlist":
                return ["CMDLIST:", "echo, say, kick, ban, players", "varlist, changemode", ""]
            case "varlist":
                return [
                    f'hostname = "{self.name}"  (string)',
                    f'rcon_password = "{self.password}"  (string)',
                    'weburl = "www.sa-mp.com"  (string)',
                ]
            case "rcon_password" if not argument:
                return [f'rcon_password = "{self.password}"  (string)']
            case _:
                return self._unknown(word)
        return []

    def _unknown(self, word: str) -> list[str]:
        return [f"Unknown command or variable: {word}"] if self.omp else []

    def _gamemode(self, index: int) -> str:
        value = ""
        if index < len(self.configured):
            value = self.configured[index] + (" 1" if index else "")
        return f'gamemode{index} = "{value}"  (string)'

    def _listed(self) -> list[str]:
        if not self.players:
            return []
        lines = ["ID\tName\tPing\tIP"]
        for number, item in self.players.items():
            ping = NO_PING if self.omp and item.bot else item.ping
            lines.append(f"{number}\t{item.name}\t{ping}\t{item.address}")
        return lines + self.extra_lines

    def _remove(self, command: str, number: int) -> list[str]:
        item = self.players.get(number)
        if item is None or self.refuse_removal:
            return []
        del self.players[number]
        self.removed.append((command, number))
        if command == "ban":
            self.banned.append(item.address)
        done = "banned" if command == "ban" else "kicked"
        if self.omp:
            return [f"{item.name}<# {number} - {item.address}> has been {done}."]
        return [
            f"{item.name} <#{number} - {item.address}> has been {done}.",
            f"[npc:part] {item.name} has left the server ({number}:2)",
        ]

    def _change(self, mode: str) -> None:
        if mode not in self.files:
            return  # nothing happens, and nothing is said
        self.loads += 1
        now = time.monotonic()
        if self.omp:
            self._pending = (mode, now + self.loading)
        else:
            self._pending = (mode, now + self.silence_delay + self.loading)
            if self.loading:
                self._quiet = (now + self.silence_delay, now + self.silence_delay + self.loading)


# --- Multi Theft Auto ------------------------------------------------------------------------

MTA_LAN_QUESTION = b"MTA-CLIENT 1.6\0"
# What the answer to "r" carries between the players and the HTTP port; meaning not known.
BLOB = b'\x02\xa6\x97?\x10\x7f/\xc3;\x01\x00\x01\xdc\x03m6\xd7C\xf3WY\x19"\xcf\x02'
TAIL = b"\x01\x00\x00\x10"
COLOUR = re.compile(r"#[0-9A-Fa-f]{6}")
REASONS = {200: "OK", 401: "Unauthorized", 404: "Not Found", 500: "Internal Server Error"}
NO_SERIAL = (
    "Your IP address ('192.0.2.5') is not associated with an authorized serial."
    "<br/><a href='https://multitheftauto.com/authserialhttp'>See here for more information</a>"
)
NO_LOADSTRING = '["Error: [admin]\\/runcode\\/server.lua:104: attempt to call a nil value"]'
MOST_JSON_CHARACTERS = 65535
SIZES = {"name": 0.5, "score": 0.2, "Country": 0.1, "ping": 0.1}


def _pascal(text: str | bytes) -> bytes:
    """A text with its length byte, which counts itself."""
    data = text.encode("utf-8") if isinstance(text, str) else text
    return bytes([len(data[:254]) + 1]) + data[:254]


def short_status(
    name: str,
    game_type: str,
    map_title: str,
    players: int,
    max_players: int,
    http_port: int,
    *,
    game_port: int = 22003,
    version: str = "1.6",
    game: str = "mta",
) -> bytes:
    """The answer to ``r``; the fifth text stays short whatever the names are."""
    fifth = b"\0".join(
        (
            map_title.encode("utf-8")[:100],
            f"{players}/{max_players}".encode(),
            b"9",
            b"24159",
            BLOB,
            b"34",
            str(http_port).encode(),
        )
    )
    return (
        b"EYE2"
        + _pascal(game)
        + _pascal(str(game_port))
        + _pascal(name)
        + _pascal(game_type)
        + _pascal(fifth)
        + _pascal(version)
        + TAIL
    )


@dataclass
class MtaPlayer:
    name: str  # with its colour codes
    team: str | None = None
    score: int | None = None
    ping: int = 40


class MtaSimulator:
    def __init__(
        self,
        *,
        username: str = "lanpilot",
        password: str = "secret",  # noqa: S107 - default of a test double
        admin: bool = False,
        name: str = "LANPilot Test Multi Theft Auto",
        max_players: int = 16,
        map_gap: float = 0.0,
    ) -> None:
        self.username = username
        self.password = password
        #: An account of the group Admin, which the HTTP server refuses from unknown addresses.
        self.admin = admin
        self.name = name
        self.max_players = max_players
        self.map_gap = map_gap
        self.game = "mta"
        self.password_protected = True
        self.resources = {"mapmanager", "scoreboard", "webadmin", "runcode"}
        #: game mode -> its maps
        self.modes: dict[str, list[str]] = {
            "assault": [],
            "ctf": ["ctf-canals", "ctf-sewer"],
            "play": [],
        }
        self.mode: str | None = "play"
        self.level: str | None = None
        self.unloadable: set[str] = set()
        self.stuck = False
        self.teams = ["Red"]
        self.players: list[MtaPlayer] = []
        self.columns = ["name", "score", "Country", "ping"]
        self.refuse_removal = False
        self.may_run = True  # the account has the right command.srun
        self.runcode_ready = True  # the resource may run code (aclrequest)
        self.said: list[str] = []
        self.codes: list[str] = []
        self.removed: list[tuple[str, str, str]] = []
        self.calls: list[tuple[str, str, list[Any]]] = []
        self.loads = 0
        self.connections = 0
        self.received = 0  # requests, also those that were not answered
        self.refused = 0  # logins that were refused
        self.hang_up_next = False
        self.reply_with: bytes | None = None
        self.reply_status = 200
        self.flood = False
        self.query_raw: bytes | None = None
        self.lan_reply: bytes | None = None
        self.http_port = self.query_port = self.lan_port = 0
        self._map_at = 0.0
        self._snapshot: list[list[Any]] = []
        self._tcp: asyncio.Server | None = None
        self._writers: list[asyncio.StreamWriter] = []
        self._query = _Udp(self._on_query)
        self._lan = _Udp(self._on_lan)

    async def __aenter__(self) -> Self:
        self._tcp = await asyncio.start_server(self._serve, LOOPBACK, 0)
        self.http_port = self._tcp.sockets[0].getsockname()[1]
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: self._query, local_addr=(LOOPBACK, 0), family=socket.AF_INET
        )
        self.query_port = int(transport.get_extra_info("sockname")[1])
        transport, _ = await loop.create_datagram_endpoint(
            lambda: self._lan, local_addr=(LOOPBACK, 0), family=socket.AF_INET
        )
        self.lan_port = int(transport.get_extra_info("sockname")[1])
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        for udp in (self._query, self._lan):
            if udp.transport is not None:
                udp.transport.close()
        await self.stop_http()

    async def stop_http(self) -> None:
        """The HTTP server goes away; the query goes on."""
        self.close_connections()
        if self._tcp is not None:
            self._tcp.close()
            self._tcp = None

    def close_connections(self) -> None:
        for writer in self._writers:
            writer.close()
        self._writers.clear()

    # --- the query and the LAN -----------------------------------------------------------

    @staticmethod
    def plain(name: str) -> str:
        return COLOUR.sub("", name)

    def _map_title(self) -> str:
        return self.level or "None"

    def _on_query(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.flood or self._query.transport is None:
            return
        if self.query_raw is not None:
            self._query.transport.sendto(self.query_raw, addr)
        elif data == b"s":
            self._query.transport.sendto(self._status(), addr)
        elif data == b"r":
            answer = short_status(
                self.name,
                self.mode or "",
                self._map_title(),
                len(self.players),
                self.max_players,
                self.http_port,
                game=self.game,
            )
            self._query.transport.sendto(answer, addr)

    def _status(self) -> bytes:
        body = b"EYE1" + b"".join(
            _pascal(text)
            for text in (
                self.game,
                "22003",
                self.name,
                self.mode or "",
                self._map_title(),
                "1.6",
                "1" if self.password_protected else "0",
                str(len(self.players)),
                str(self.max_players),
            )
        )
        body += b"\x01"  # no rules
        for item in self.players:
            body += b"\x3f" + b"".join(
                _pascal(text)
                for text in (
                    self.plain(item.name),
                    item.team or "",
                    "0",
                    str(item.score or 0),
                    str(item.ping),
                    "1234",
                )
            )
        return body

    def _on_lan(self, data: bytes, addr: tuple[str, int]) -> None:
        if data == MTA_LAN_QUESTION and self._lan.transport is not None:
            answer = self.lan_reply or f"MTA-SERVER {self.query_port}\0".encode()
            self._lan.transport.sendto(answer, addr)

    # --- HTTP ----------------------------------------------------------------------------

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writers.append(writer)
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                lines = head.decode("latin-1").split("\r\n")
                method, target, _ = lines[0].split(" ", 2)
                headers = {}
                for line in lines[1:]:
                    key, _, value = line.partition(":")
                    headers[key.lower()] = value.strip()
                length = int(headers.get("content-length", "0"))
                body = await reader.readexactly(length) if length else b""
                self.received += 1
                if self.hang_up_next:
                    self.hang_up_next = False
                    return
                status, data = self._answer(method, target, headers, body)
                writer.write(
                    f"HTTP/1.1 {status} {REASONS.get(status, 'Status')}\r\n"
                    f"Content-Type: text/html\r\nContent-Length: {len(data)}\r\n"
                    "Connection: keep-alive\r\n\r\n".encode("latin-1")
                    + data
                )
                await writer.drain()
        except (
            asyncio.IncompleteReadError,
            ConnectionError,
            ValueError,
            asyncio.LimitOverrunError,
        ):
            pass
        finally:
            writer.close()
            with contextlib.suppress(ValueError):
                self._writers.remove(writer)

    def _answer(
        self, method: str, target: str, headers: dict[str, str], body: bytes
    ) -> tuple[int, bytes]:
        if not self._logged_in(headers.get("authorization", "")):
            self.refused += 1
            return 401, b"Access denied, please login"
        if self.admin:
            self.refused += 1
            return 401, NO_SERIAL.encode()
        if self.reply_with is not None:
            return self.reply_status, self.reply_with
        parts = urlsplit(target).path.strip("/").split("/")
        if method != "POST" or len(parts) != 3 or parts[1] != "call":
            return 404, b"404 - Not Found"
        resource, function = unquote(parts[0]), unquote(parts[2])
        if resource not in self.resources:
            return 404, b"404 - Not Found"
        try:
            arguments = json.loads(body)
        except ValueError:
            arguments = None
        if not isinstance(arguments, list):
            return 200, b"error: not found"
        self.calls.append((resource, function, arguments))
        result = self._call(resource, function, arguments)
        if result is None:
            return 200, b"error: not found"
        text = result
        if not isinstance(text, str):
            text = json.dumps(result, separators=(",", ":"), ensure_ascii=False)
        if len(text) > MOST_JSON_CHARACTERS:
            text = "[]"
        return 200, text.encode("utf-8")

    def _logged_in(self, header: str) -> bool:
        scheme, _, value = header.partition(" ")
        if scheme != "Basic":
            return False
        try:
            login = base64.b64decode(value, validate=True).decode("utf-8")
        except ValueError:
            return False
        return login == f"{self.username}:{self.password}"

    def _call(self, resource: str, function: str, arguments: list[Any]) -> list[Any] | str | None:
        match resource, function:
            case "mapmanager", "getCachedGamemodeList":
                return [[f"^R^{mode}" for mode in self.modes]]
            case "mapmanager", "getMapsCompatibleWithGamemode":
                mode = str(arguments[0] if arguments else "").removeprefix("^R^")
                return [[f"^R^{level}" for level in self.modes.get(mode, [])]]
            case "mapmanager", "getRunningGamemode":
                return [f"^R^{self.mode}"] if self.mode else [0]
            case "mapmanager", "getRunningGamemodeMap":
                ready = time.monotonic() >= self._map_at
                return [f"^R^{self.level}"] if self.level and ready else [0]
            case "mapmanager", "changeGamemodeByName":
                return [self._change(arguments)]
            case "scoreboard", "getScoreboardColumns":
                self._snapshot = self._rows()
                return [[{"name": item, "size": SIZES.get(item, 0.1)} for item in self.columns]]
            case "scoreboard", "getScoreboardRows":
                return [self._snapshot]
            case "webadmin", "serverKickPlayer" | "serverBanPlayer":
                return [self._remove(function, arguments)]
            case "runcode", "httpRun":
                return self._run(str(arguments[0]) if arguments else "")
        return None

    def _change(self, arguments: list[Any]) -> bool:
        if len(arguments) < 2 or not isinstance(arguments[0], str):
            return False
        mode, level = arguments[0], arguments[1]
        if mode not in self.modes or mode in self.unloadable:
            return False
        maps = self.modes[mode]
        if level is False or level is None:
            level = maps[0] if maps else None
        elif level not in maps:
            return False
        self.loads += 1
        if not self.stuck:
            self.mode, self.level = mode, level
            self._map_at = time.monotonic() + self.map_gap
        return True

    def _rows(self) -> list[list[Any]]:
        teams = dict.fromkeys([*self.teams, *(item.team for item in self.players if item.team)])

        def row(kind: str, name: str, score: object, ping: object) -> list[Any]:
            values = {"name": name, "score": score, "ping": ping}
            return [kind, *(values.get(column, "") for column in self.columns)]

        def player(item: MtaPlayer) -> list[Any]:
            score = "" if item.score is None else item.score
            return row("player", item.name, score, item.ping)

        rows = [player(item) for item in self.players if not item.team]
        for team in teams:
            rows.append(row("team", team, 0, ""))
            rows += [player(item) for item in self.players if item.team == team]
        return rows

    def _remove(self, function: str, arguments: list[Any]) -> bool:
        name, reason = (str(item) for item in [*arguments, "", ""][:2])
        for item in self.players:
            if item.name == name and not self.refuse_removal:
                self.players.remove(item)
                verb = "ban" if function == "serverBanPlayer" else "kick"
                self.removed.append((verb, name, reason))
                return True
        return False

    def _run(self, code: str) -> list[Any] | str:
        self.codes.append(code)
        if not self.may_run:
            return ["Error: Permission denied"]
        if not self.runcode_ready:
            return NO_LOADSTRING
        if chat := re.fullmatch(r'outputChatBox\("((?:\\[0-9]{3})*)"\)', code):
            try:
                message = bytes(int(item) for item in re.findall(r"[0-9]{3}", chat[1]))
                self.said.append(message.decode("utf-8"))
            except ValueError:
                return ["Error: bad escape"]
            return ["Command results: true [boolean]"]
        # Only expressions have results; "return" in front makes them a statement.
        if total := re.fullmatch(r"(\d+)\s*\+\s*(\d+)\s*,\s*['\"](\w*)['\"]", code):
            number = int(total[1]) + int(total[2])
            return [f"Command results: {number} [number], {total[3]} [string]"]
        if code == "for":
            return ["Error: [string \"for\"]:1: '<name>' expected near '<eof>'"]
        return ["Command executed!"]
