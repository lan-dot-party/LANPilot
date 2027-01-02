"""Simulator of a Battlefield 1942 or Battlefield Vietnam server: the remote console (TCP) and the
GameSpy query (UDP), the way the measured servers answered (docs/games/battlefield.md).

    async with BattlefieldSimulator(user="admin", password="secret") as server:
        adapter = Battlefield1942Adapter(BattlefieldConnection(host="127.0.0.1", port=server.port,
            user="admin", password="secret", query_port=server.query_port))

* User name and password are read like the server reads them: up to the first zero *before* they are
  decoded. ``keys`` are the keys of the next connections; without them they are random.
* Loading a map closes all connections. ``loading``: seconds without console and query then.
* Maps that are in ``extra`` are loaded though they are not in the list; all others are ignored
  without a word. Bots cannot be kicked.
* The status says "end" once after the order to load a map.
* With the messages switched on, every connection gets what is said, behind an answer or alone.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import re
import shlex
import socket
import struct
from types import TracebackType
from typing import Self

from lanpilot.testing.own_rcon import _Udp

LOOPBACK = "127.0.0.1"
MAPS_1942 = (
    ("berlin", "GPM_CQ", "bf1942"),
    ("El_Alamein", "GPM_CQ", "bf1942"),
    ("berlin", "GPM_COOP", "bf1942"),
    ("anzio", "GPM_TDM", "XPack1"),
    ("berlin", "GPM_CQ", "DesertCombat"),
)
MAPS_VIETNAM = (
    ("hue", "GPM_CQ", "bfvietnam"),
    ("hue_alt", "GPM_CQ", "bfvietnam"),
    ("hue", "GPM_COOP", "bfvietnam"),
    ("iwo_jima", "GPM_CQ", "bfv_ww2mod"),
)
TITLES = {"hue": "HUE 1968", "hue_alt": "RECLAIMING HUE", "iwo_jima": "Iwo Jima"}
STATUS_TYPES = {"GPM_CQ": "conquest", "GPM_COOP": "coop", "GPM_TDM": "tdm"}
MOD_IDS = {"bf1942": "BF1942", "bfvietnam": "BFVietnam", "bfv_ww2mod": "BFV_WW2Mod"}
NUMBER = struct.Struct("<I")


def _first_word(data: bytes) -> bytes:
    return data.split(b"\0")[0]


class BattlefieldSimulator:
    def __init__(
        self,
        *,
        user: str = "admin",
        password: str = "secret",  # noqa: S107 - default of a test double
        vietnam: bool = False,
        loading: float = 0.0,
    ) -> None:
        self.user = user
        self.password = password
        self.vietnam = vietnam
        self.loading = loading
        self.name = "Simulated Battlefield"
        self.maps = list(MAPS_VIETNAM if vietnam else MAPS_1942)
        #: What the server has besides its list.
        self.extra = [("iwo_jima", "GPM_COOP", "bfv_ww2mod" if vietnam else "bf1942")]
        self.current = self.maps[0]
        self.ending = False
        self.coming: tuple[str, str, str] | None = None
        #: number -> name and address, "" for a bot
        self.players = {0: ("Anna", "192.0.2.10"), 3: ("Böller is remote ", "192.0.2.11")}
        self.players |= {255: ("Oscar Fullfoot", ""), 254: ("Wilhelm Pelzer", "")}
        self.settings = {"admin.timeLimit": 0, "admin.votingTime": 60}
        self.keys: list[bytes] = []
        self.news = False
        self.said: list[str] = []
        self.commands: list[str] = []
        self.banned: list[str] = []
        self.restarts = 0
        self.loads = 0
        self.logins = 0
        self.refused = 0
        #: Sent instead of the next answer.
        self.raw_answer: bytes | None = None
        self.silent = False
        self.port = self.query_port = 0
        self._writers: list[asyncio.StreamWriter] = []
        self._tcp: asyncio.Server | None = None
        self._udp = _Udp(self._query)
        self._tasks: set[asyncio.Task[None]] = set()

    async def __aenter__(self) -> Self:
        await self._listen()
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: self._udp, local_addr=(LOOPBACK, 0), family=socket.AF_INET
        )
        self.query_port = int(transport.get_extra_info("sockname")[1])
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._udp.transport is not None:
            self._udp.transport.close()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self.drop()
        if self._tcp is not None:
            self._tcp.close()

    async def _listen(self) -> None:
        self._tcp = await asyncio.start_server(self._serve, LOOPBACK, self.port)
        self.port = self._tcp.sockets[0].getsockname()[1]

    def drop(self) -> None:
        """Close all connections, as when a map is loaded."""
        for writer in self._writers:
            writer.close()
        self._writers.clear()

    # --- the query -----------------------------------------------------------------------

    def _query(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.silent or self._udp.transport is None or not data.startswith(b"\\status\\"):
            return
        name, code, mod = self.current
        people = [(number, who) for number, (who, address) in self.players.items() if address]
        title = TITLES.get(name, name) if self.vietnam else name.replace("_", " ").lower()
        values = {
            "hostname": self.name,
            "hostport": "14567",
            "mapname": title,
            "gametype": STATUS_TYPES[code],
            "numplayers": str(len(people)),
            "maxplayers": "32",
            "password": "1",
            "gamemode": "end" if self.ending else "openplaying",
        }
        self.ending = False
        if self.vietnam:
            values |= {"gamever": "v1.21", "map_id": MOD_IDS[mod], "nva_team_ratio": "1"}
        else:
            values = {"gamename": "bfield1942", "gamever": "v1.612"} | values
            values["mapId"] = MOD_IDS.get(mod, mod)
        for number, who in people:
            key = "player" if self.vietnam else "playername"
            values |= {
                f"{key}_{number}": who,
                f"score_{number}": str(number + 5),
                f"ping_{number}": str(number + 20),
                f"team_{number}": "1",
            }
        text = "".join(f"\\{key}\\{value}" for key, value in values.items())
        answer = text.encode("latin-1") + b"\\final\\\\queryid\\7.1"
        self._udp.transport.sendto(answer, addr)

    # --- the console ---------------------------------------------------------------------

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.append(writer)
        try:
            key = self.keys.pop(0) if self.keys else bytes(random.randrange(255) for _ in range(10))  # noqa: S311
            writer.write(key)
            words = []
            for _ in range(2):
                (length,) = NUMBER.unpack(await reader.readexactly(4))
                data = _first_word(await reader.readexactly(min(length, 32)))
                words.append(bytes(c ^ key[place % 10] for place, c in enumerate(data)))
            right = words == [self.user.encode("latin-1"), self.password.encode("latin-1")]
            writer.write(bytes([right]))
            if not right:
                self.refused += 1
                return
            self.logins += 1
            while True:
                (count,) = NUMBER.unpack(await reader.readexactly(4))
                texts = []
                for _ in range(count):
                    (length,) = NUMBER.unpack(await reader.readexactly(4))
                    texts.append(_first_word(await reader.readexactly(length)).decode("latin-1"))
                service, unwanted = texts[0].split()
                assert service == "ConsoleMessage"
                before = len(self.said)
                answer = self._run(texts[1])
                if self.raw_answer is not None:
                    writer.write(self.raw_answer)
                    self.raw_answer = None
                elif unwanted == "0":
                    new = [f"Msg : {text}" for text in self.said[before:]] if self.news else []
                    self._send(writer, answer, *new)
                    for other in self._writers if new else ():
                        if other is not writer:
                            self._send(other, *new)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(ValueError):
                self._writers.remove(writer)

    @staticmethod
    def _send(writer: asyncio.StreamWriter, *texts: str) -> None:
        parts = [text.encode("latin-1") + b"\0" for text in texts]
        body = b"".join(NUMBER.pack(len(part)) + part for part in parts)
        writer.write(NUMBER.pack(len(parts)) + body)

    def _run(self, line: str) -> str:
        self.commands.append(line)
        try:
            lexer = shlex.shlex(line, posix=True, punctuation_chars="")
            lexer.whitespace_split, lexer.quotes, lexer.escape = True, '"', ""
            lexer.commenters = ""
            name, *values = list(lexer)
        except ValueError:
            return "Wrong syntax!"
        if name in self.settings:
            if not values:
                return str(self.settings[name])
            self.settings[name] = int(values[0])
            return ""
        arguments = {
            "game.listMaps": 0,
            "game.listPlayers": 0,
            "game.sayAll": 1,
            "admin.restartMap": 0,
            "admin.changeMap": 3,
            "admin.setNextLevel": 3,
            "admin.kickPlayer": 1,
            "admin.banPlayer": 1,
            "admin.enableConsoleInfoServer": 0,
        }
        if name not in arguments:
            return "Unauthorized method!" if "." in name else "Wrong syntax!"
        if len(values) > arguments[name]:
            return f"Too many arguments, the max no of arguments is {arguments[name]}!"
        if len(values) < arguments[name]:
            return f"Too few arguments, the min no of arguments is {arguments[name]}!"
        match name:
            case "game.listMaps":
                return "".join(
                    f"Map:{place} '{level}' Mod:{mod} GPM:{code}\n"
                    for place, (level, code, mod) in enumerate(self.maps)
                )
            case "game.listPlayers":
                return "".join(self._row(number) for number in sorted(self.players, reverse=True))
            case "game.sayAll":
                self.said.append(values[0])
            case "admin.enableConsoleInfoServer":
                self.news = True
            case "admin.restartMap":
                self.restarts += 1
            case "admin.changeMap" | "admin.setNextLevel":
                wanted = [item for item in (*self.maps, *self.extra) if _same(item, values)]
                if wanted and name == "admin.setNextLevel":
                    self.coming = wanted[0]
                elif wanted:
                    self._begin(wanted[0])
            case "admin.kickPlayer" | "admin.banPlayer":
                number = int(values[0]) if re.fullmatch(r"\d+", values[0]) else -1
                who = self.players.get(number)
                if who and who[1]:
                    del self.players[number]
                    if name == "admin.banPlayer":
                        self.banned.append(who[1])
        return ""

    def _row(self, number: int) -> str:
        name, address = self.players[number]
        team = f" on team {number % 2 + 1}." if self.vietnam else ""
        if address:
            where = f"ip: {address}:14567 hash:0123456789abcdef0123456789abcdef"
            return f"Id:{number} - {name} is remote {team}{where}\n"
        bot = " is an AI bot " if self.vietnam else " is an AI bot."
        return f"Id:{number} - {name} is remote {bot}{team}\n"

    def end_round(self) -> None:
        """The last round on a map is over."""
        place = self.maps.index(self.current) + 1 if self.current in self.maps else 0
        self._begin(self.coming or self.maps[place % len(self.maps)])

    def _begin(self, level: tuple[str, str, str]) -> None:
        self.current, self.coming, self.ending = level, None, True
        self.settings["admin.timeLimit"] = 0
        self.loads += 1
        task = asyncio.create_task(self._load())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _load(self) -> None:
        await asyncio.sleep(0)  # the answer to the command goes out first
        self.drop()
        if self.loading:
            assert self._tcp is not None
            self._tcp.close()
            self.silent = True
            await asyncio.sleep(self.loading)
            self.silent = False
            await self._listen()


def _same(level: tuple[str, str, str], words: list[str]) -> bool:
    return [part.lower() for part in level] == [word.lower() for word in words]
