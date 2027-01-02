"""Simulators of a Soldat and a Teeworlds server, the way the measured servers answered
(docs/games/soldat.md, docs/games/teeworlds.md).

    async with SoldatSimulator(password="secret") as server:
        adapter = SoldatAdapter(SoldatConnection(host="127.0.0.1", port=server.port,
            password="secret"))

* Both send everything that is printed to everybody who is logged in. ``news`` are lines that come
  before every answer, as if something happened in the game just then.
* Soldat loads a map only after ``delay`` seconds, and a change of the game type makes spectators
  of the bots. ``/kick`` and ``/ban`` hit everybody whose number **or** name fits.
* Teeworlds loads a map between two reads from the network, never within one. It hands out tokens
  only for requests of 512 bytes, and answers questions only with a token.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import struct
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from types import TracebackType
from typing import Self

from lanpilot.testing.own_rcon import _Udp

LOOPBACK = "127.0.0.1"


class TextServer(ABC):
    greeting: str
    encoding = "utf-8"
    line_end = b"\r\n"

    def __init__(self, password: str) -> None:
        self.password = password
        self.port = 0
        self.news: list[str] = []
        self.commands: list[str] = []
        self.logins = 0
        self.refused = 0
        #: Whether the server reads and does not answer any more.
        self.deaf = False
        #: Sent instead of the greeting and everything else.
        self.garbage: bytes | None = None
        self._server: asyncio.Server | None = None
        self._writers: dict[asyncio.StreamWriter, None] = {}

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._client, LOOPBACK, 0)
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if self._server is not None:
            self._server.close()
        self.hang_up()

    @property
    def connections(self) -> int:
        return len(self._writers)

    def hang_up(self) -> None:
        for writer in list(self._writers):
            writer.close()

    def encoded(self, *lines: str) -> bytes:
        return b"".join(line.encode(self.encoding, "replace") + self.line_end for line in lines)

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers[writer] = None
        try:
            writer.write(self.garbage if self.garbage is not None else self.encoded(self.greeting))
            inside = False
            while line := await reader.readline():
                text = line.decode(self.encoding, "replace").rstrip("\r\n")
                if self.garbage is not None or self.deaf or not text:
                    continue
                if inside:
                    self.commands.append(text)
                    writer.write(self.encoded(*self.news) + self.answer(text))
                elif text == self.password:
                    inside = True
                    self.logins += 1
                    writer.write(self.welcome())
                else:
                    self.refused += 1
                    writer.write(self.refusal())
                    break
                await writer.drain()
        except ConnectionError:
            pass
        finally:
            del self._writers[writer]
            with contextlib.suppress(ConnectionError):
                writer.close()

    @abstractmethod
    def welcome(self) -> bytes: ...

    @abstractmethod
    def refusal(self) -> bytes: ...

    @abstractmethod
    def answer(self, text: str) -> bytes: ...


# --- Soldat -----------------------------------------------------------------------------------


@dataclass
class Soldier:
    name: str
    team: int = 1
    kills: int = 0
    ping: int = 0
    address: str = "0.0.0.0"  # noqa: S104 - a bot; nothing is bound to it


class SoldatSimulator(TextServer):
    greeting = "Soldat Admin Connection Established."
    encoding = "cp1252"
    SCORE_LIMITS = (30, 30, 60, 10, 30, 90, 80)
    TICKS = 3600

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        delay: float = 0.0,
    ) -> None:
        super().__init__(password)
        self.delay = delay
        self.maps = ["ctf_Ash", "ctf_B2b", "Arena", "Bunker", "inf_Abel"]
        self.files = {*self.maps, "htf_Star", "ctf_Blade", "ctf_A_very_long_name", "My Map"}
        self.current = "ctf_Ash"
        self.mode = 3
        self.score_limit = 10
        self.time_limit = 10
        self.time_left = 10 * self.TICKS
        self.max_players = 32
        self.players: dict[int, Soldier] = {}
        self.said: list[str] = []
        self.banned: list[str] = []
        self.loads = 0
        #: Sent instead of the 1992 bytes of the status.
        self.raw_state: bytes | None = None
        self._loading: asyncio.TimerHandle | None = None

    def welcome(self) -> bytes:
        return self.encoded(
            "Welcome, you are in command of the server now.",
            "List of commands available in the Soldat game Manual.",
            "Server Version: 2.8.2",
        )

    def refusal(self) -> bytes:
        return self.encoded("Invalid password.")

    @property
    def next_map(self) -> str:
        place = self.maps.index(self.current) + 1 if self.current in self.maps else 0
        return self.maps[place % len(self.maps)]

    def state(self) -> bytes:
        rows = list(self.players.items())
        rows += [(0, Soldier("", 255))] * (32 - len(rows))

        def text(value: str, most: int) -> bytes:
            data = value.encode(self.encoding, "replace")[:most]
            return bytes([len(data)]) + data.ljust(most, b"\0")

        people = [person for _, person in rows]
        return b"".join(
            (
                *(text(person.name, 24) for person in people),
                *(text("", 11) for _ in people),
                bytes(person.team for person in people),
                struct.pack("<32H", *(person.kills for person in people)),
                bytes(32),
                bytes(64),
                struct.pack("<32i", *(person.ping for person in people)),
                bytes(number for number, _ in rows),
                *(bytes(map(int, person.address.split("."))) for person in people),
                bytes(4 * 68),
                struct.pack("<4H", 1, 2, 0, 0),
                text(self.current, 16),
                struct.pack("<ii", self.time_limit * self.TICKS, self.time_left),
                struct.pack("<HBBBB", self.score_limit, self.mode, self.max_players, 10, 1),
                text(self.next_map, 16),
            )
        )

    def load(self, name: str) -> None:
        self.loads += 1
        self.current = name
        self.time_left = self.time_limit * self.TICKS

    def _load_soon(self, name: str) -> None:
        if self._loading is not None:
            self._loading.cancel()
        if self.delay:
            self._loading = asyncio.get_running_loop().call_later(self.delay, self.load, name)
        else:
            self.load(name)

    def answer(self, text: str) -> bytes:
        if text == "REFRESHX":
            self.time_left = max(0, self.time_left - 1)
            return self.encoded(text) + (self.state() if self.raw_state is None else self.raw_state)
        if text == "SHUTDOWN":
            self.hang_up()
            return b""
        said: list[str] = []
        if text.startswith("/"):
            word, _, rest = text[1:].partition(" ")
            said = self.command(word.upper(), rest)
        return self.encoded(f"{text} (192.0.2.1)", *said)

    def command(self, word: str, rest: str) -> list[str]:
        if word == "MAP":
            if rest not in self.files:
                return [f"Map not found ({rest})"]
            self._load_soon(rest)
        elif word == "RESTART":
            self._load_soon(self.current)
        elif word == "GAMEMODE":
            self.mode = int(rest)
            self.score_limit = self.SCORE_LIMITS[self.mode]
            self.load(self.maps[0])
            for person in self.players.values():
                person.team = 5
        elif word == "LIMIT":
            if rest:
                self.score_limit = int(rest)
                return [f"kill/point/capture limit changed to {rest}"]
            return [f"Current kill/point/capture limit is {self.score_limit}"]
        elif word == "TIMELIMIT":
            self.time_limit = int(rest)
            return [f"Time limit changed to {rest} minutes"]
        elif word in ("KICK", "BAN"):
            return self._remove(word, rest)
        elif word.startswith("SETTEAM") and rest.isdigit() and int(rest) in self.players:
            self.players[int(rest)].team = int(word[7:])
        elif word.startswith("ADDBOT"):
            number = next(i for i in range(1, 33) if i not in self.players)
            self.players[number] = Soldier(rest, int(word[6:] or 0))
        elif word == "SAY":
            self.said.append(rest)
        return []

    def _remove(self, word: str, who: str) -> list[str]:
        fitting = [i for i, person in self.players.items() if who in (str(i), person.name)]
        said = []
        for number in fitting:
            person = self.players.pop(number)
            if word == "BAN":
                self.banned.append(person.name)
            said.append(f"{person.name} has been kicked.")
        return said


# --- Teeworlds --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Tee:
    name: str
    score: int = 0
    address: str = "192.0.2.20:50000"
    joining: bool = False


class TeeworldsSimulator(TextServer):
    greeting = "Enter password:"
    line_end = b"\r\n\x00"
    GAME_TYPES = ("DM", "TDM", "CTF", "LMS", "LTS")

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        name: str = "Test",
    ) -> None:
        super().__init__(password)
        self.query_port = 0
        self.name = name
        self.files = {*(f"ctf{i}" for i in range(1, 9)), "dm1", "dm2", "dm6", "lms1", "My Map"}
        self.current = "ctf1"
        self.game_type = "CTF"
        self.values = {
            "sv_map": "ctf1",
            "sv_gametype": "ctf",
            "sv_maprotation": "ctf1 ctf2 ctf3",
            "sv_scorelimit": "20",
            "sv_timelimit": "0",
            "ec_password": password,
        }
        self.players: dict[int, Tee] = {}
        self.said: list[str] = []
        self.kicked: list[tuple[str, str]] = []
        self.banned: list[tuple[str, str, str]] = []
        self.loads = 0
        self.restarts = 0
        #: Whether the information is answered, and what is sent instead of it.
        self.informs = True
        self.raw_info: bytes | None = None
        #: Requests for information that showed a token the server did not hand out.
        self.forged = 0
        self.token_requests = 0
        self._token = secrets.token_bytes(4)
        self._load = False
        self._udp: asyncio.DatagramTransport | None = None

    async def __aenter__(self) -> Self:
        await super().__aenter__()
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: _Udp(self._asked), local_addr=(LOOPBACK, 0)
        )
        self._udp = transport
        self.query_port = int(transport.get_extra_info("sockname")[1])
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if self._udp is not None:
            self._udp.close()
        await super().__aexit__(kind, error, trace)

    # the information

    @staticmethod
    def number(value: int) -> bytes:
        sign, value = (0x40, ~value) if value < 0 else (0, value)
        data = [sign | (value & 0x3F)]
        value >>= 6
        while value:
            data[-1] |= 0x80
            data.append(value & 0x7F)
            value >>= 7
        return bytes(data)

    def info(self) -> bytes:
        texts = ("0.7.5", self.name, "", self.current, self.game_type)
        numbers = (1, 1, len(self.players), 16, len(self.players), 64)
        return b"".join(text.encode() + b"\0" for text in texts) + b"".join(
            map(self.number, numbers)
        )

    def _asked(self, data: bytes, addr: tuple[str, int]) -> None:
        assert self._udp is not None
        if not self.informs:
            return
        if data.startswith(b"\x04\0\0\xff\xff\xff\xff\x05") and len(data) >= 519:
            self.token_requests += 1
            self._udp.sendto(b"\x04\0\0" + data[8:12] + b"\x05" + self._token, addr)
        elif data[:1] == b"\x21" and data[9:17] == b"\xff\xff\xff\xffgie3":
            if data[1:5] != self._token:
                self.forged += 1
                return
            head = b"\x21" + data[5:9] + self._token + b"\xff\xff\xff\xffinf3" + data[17:18]
            self._udp.sendto(head + (self.info() if self.raw_info is None else self.raw_info), addr)

    # the console

    @staticmethod
    def printed(system: str, text: str) -> str:
        return f"[12:34:56][{system}]: {text}"

    def welcome(self) -> bytes:
        return self.encoded(
            "Authentication successful. External console access granted.",
            self.printed("econ", "cid=0 authed"),
        )

    def refusal(self) -> bytes:
        return self.encoded("Wrong password 1/3.")

    def answer(self, text: str) -> bytes:
        said = self._load_now()
        said.append(self.printed("server", f"cid=0 cmd='{text}'"[:255]))
        for part in self.parts(text):
            word, _, rest = part.strip().partition(" ")
            if word:
                said += self.command(word, rest.strip())
        return self.encoded(*said)

    @staticmethod
    def parts(text: str) -> list[str]:
        """The commands of a line, as the server takes it apart."""
        found, inside, begin = [], False, 0
        for place, letter in enumerate(text):
            if letter == '"' and text[place - 1 : place] != "\\":
                inside = not inside
            elif letter == ";" and not inside:
                found.append(text[begin:place])
                begin = place + 1
            elif letter == "#" and not inside:
                return [*found, text[begin:place]]
        return [*found, text[begin:]]

    def _load_now(self) -> list[str]:
        if not self._load:
            return []
        self._load = False
        name = self.values["sv_map"]
        if name not in self.files:
            self.values["sv_map"] = self.current
            return [self.printed("server", f"failed to load map. mapname='{name}'")]
        self.loads += 1
        self.current = name
        kind = self.values["sv_gametype"].upper()
        self.game_type = kind if kind in self.GAME_TYPES else "DM"
        return [self.printed("server", f"maps/{name}.map crc is 22bf58cc")]

    @staticmethod
    def word(text: str) -> tuple[str, str]:
        """The first word, in quotation marks or not, and the rest."""
        if text.startswith('"'):
            first, _, rest = text[1:].partition('"')
            return first, rest.strip()
        first, _, rest = text.partition(" ")
        return first, rest.strip()

    def command(self, name: str, rest: str) -> list[str]:
        if name in self.values:
            if not rest:
                return [self.printed("Console", f"Value: {self.values[name]}")]
            # A setting takes the rest of the line, or what is in the quotation marks.
            value = self.word(rest)[0] if rest.startswith('"') else rest
            if name.endswith("limit"):
                value = str(min(1000, int(value) if value.isdigit() else 0))
            self._load = self._load or (name == "sv_map" and value != self.current)
            self.values[name] = value
            return []
        if name == "echo":
            return [self.printed("Console", rest)]
        if name == "reload":
            self._load = True
            return []
        if name == "restart":
            self.restarts += 1
            return []
        if name == "say":
            self.said.append(self.word(rest)[0] if rest.startswith('"') else rest)
            return [self.printed("chat", f"*** {self.said[-1]}")]
        if name == "status":
            return [self.printed("server", self.row(i, tee)) for i, tee in self.players.items()]
        if name in ("kick", "ban"):
            return self._remove(name, rest)
        return [self.printed("Console", f"No such command: {name}.")]

    @staticmethod
    def row(number: int, tee: Tee) -> str:
        if tee.joining:
            return f"id={number} addr={tee.address} connecting"
        return f"id={number} addr={tee.address} client=705 name='{tee.name}' score={tee.score} "

    def _remove(self, name: str, rest: str) -> list[str]:
        number, rest = self.word(rest)
        minutes, rest = self.word(rest) if name == "ban" else ("", rest)
        reason = self.word(rest)[0]
        tee = self.players.pop(int(number), None) if number.isdigit() else None
        if tee is None:
            text = "ban error (invalid client id)" if name == "ban" else "invalid client id to kick"
            return [self.printed("net_ban" if name == "ban" else "server", text)]
        if name == "ban":
            self.banned.append((tee.name, minutes, reason))
        else:
            self.kicked.append((tee.name, reason))
        return [self.printed("server", f"client dropped. cid={number} addr={tee.address}")]

    def joined(self, number: int) -> None:
        """Somebody who was joining is in the game now."""
        self.players[number] = replace(self.players[number], joining=False)
