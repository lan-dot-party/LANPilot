"""Simulator of a server on the Spark engine, Natural Selection 2 or NS2: Combat: the web
interface (HTTP with Digest authentication) and the Steam query (UDP), the way the measured servers
answered (docs/games/natural-selection-2.md).

    async with SparkSimulator(password="secret") as server:
        adapter = NaturalSelection2Adapter(SparkConnection(
            host="127.0.0.1", port=server.web_port, query_port=server.query_port,
            password="secret"))

The HTTP part is written on plain streams, because what matters is what aiohttp.web would hide:

* The server of NS2: Combat closes the connection after every answer, also after the 401, and says
  nothing about it. The normal one sends ``Connection: close`` with the 401 only.
* Every request body is read by its Content-Length, whatever the answer will be.

Switches: ``combat`` (the other game), ``steam=False`` (a hidden server does not answer the
query), ``leaves=False`` (a kick or ban that does nothing), ``load_seconds`` (how long a map
loads), ``answer`` (bytes sent instead of every answer, for hostile ones).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import secrets
import time
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Self
from urllib.parse import parse_qsl, urlsplit

from lanpilot.testing.own_rcon import A2S_QUERY, _Udp
from lanpilot.testing.survival import a2s_info

LOOPBACK = "127.0.0.1"
REALM = "0.0.0.0"  # noqa: S104 - what the game says, not an address to bind
LOADING = (
    "<html><head><meta http-equiv='refresh' content='5'></head>"
    "<body>Loading server...</body></html>"
)
MOST_WORDS = 32  # behind the name of a command
MOST_CHAT_CHARACTERS = 120
MOST_BODY_BYTES = 16384  # the normal server
MOST_CHAT_LINES = 20
DEFAULT_FILLING = 12
MAX_PLAYERS = 16
REASONS = {200: "OK", 401: "Unauthorized", 413: "Payload Too Large"}

NS2_MAPS = (
    ("ns2_ayumi", "0"),
    ("ns2_summit", "0"),
    ("ns2_tram", "0"),
    ("ns2_veil", "0"),
    ("ns2_harbor", "4b430cc"),  # from a mod
)
COMBAT_MAPS = (("co_core", "0"), ("co_nest", "0"), ("cp_core", "0"))


@dataclass
class SparkPlayer:
    name: str
    steamid: int = 0  # 0 for bots and for players without a Steam account
    bot: bool = False
    team: int = 0
    score: int = 0
    ping: int = 40

    def json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "steamid": self.steamid,
            "isbot": "true" if self.bot else "false",
            "team": self.team,
            "iscomm": False,
            "score": self.score,
            "kills": self.score // 2,
            "assists": 0,
            "deaths": 1,
            "resources": 12,
            "ping": self.ping,
            "ipaddress": "127.0.0.1",
        }


class SparkSimulator:
    def __init__(
        self,
        *,
        combat: bool = False,
        username: str = "admin",
        password: str = "secret",  # noqa: S107 - default of a test double
        steam: bool = True,
        leaves: bool = True,
        load_seconds: float = 0.1,
        start_seconds: float = 0.05,
    ) -> None:
        self.combat = combat
        self.username = username
        self.password = password
        self.steam = steam
        self.leaves = leaves
        self.load_seconds = load_seconds
        self.start_seconds = start_seconds
        self.password_protected = False
        self.name = "Simulated NS2 Combat" if combat else "Simulated NS2"
        self.folder = "ns2combat" if combat else "Natural Selection 2"
        self.maps: tuple[tuple[str, str], ...] = COMBAT_MAPS if combat else NS2_MAPS
        self.map = "co_core" if combat else "ns2_summit"
        self.players = [
            SparkPlayer("Ada", 1000001, team=1, score=10),
            SparkPlayer("<b>Bob</b>", 1000002, team=2, score=4),
            SparkPlayer("Guest", 0, team=0),  # no account
        ]
        self.cycle: dict[str, Any] = {
            "mode": "order",
            "time": 30,
            "maps": (
                ["co_core", "co_nest"]
                if combat
                else ["ns2_veil", {"map": "ns2_tanith_beta", "mods": ["4b430cc"]}, "ns2_summit"]
            ),
        }
        #: Up to how many players the server's own filling goes; None after addbots & co.
        self.filling: int | None = DEFAULT_FILLING
        self.chat: list[dict[str, Any]] = []
        self.bans: list[dict[str, Any]] = []
        self.kicked: list[tuple[int, str]] = []
        self.resets = 0
        self.commands: list[str] = []  # console lines that reached the server
        self.requests: list[dict[str, str]] = []  # parameters of every authenticated request
        self.challenges = 0  # requests without credentials
        self.refused = 0  # requests with wrong credentials
        self.connections = 0
        self.query_count = 0
        #: Sent instead of every answer to an authenticated request.
        self.answer: bytes | None = None
        self.web_port = self.query_port = 0
        self.loading = False
        self._started = time.monotonic() - 100  # the map has run for a while
        self._nonce = secrets.token_hex(16)
        self._bots_made = 0
        self._tcp: asyncio.Server | None = None
        self._udp: _Udp | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._loads: set[asyncio.Task[None]] = set()

    # --- life cycle ----------------------------------------------------------------------

    async def start(self) -> None:
        self._tcp = await asyncio.start_server(self._serve, LOOPBACK, 0)
        self.web_port = self._tcp.sockets[0].getsockname()[1]
        self._udp = endpoint = _Udp(self._on_query)
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: endpoint, local_addr=(LOOPBACK, 0)
        )
        self.query_port = int(transport.get_extra_info("sockname")[1])

    async def stop(self) -> None:
        if self._udp is not None and self._udp.transport is not None:
            self._udp.transport.close()
        if self._tcp is not None:
            self._tcp.close()
        for task in [*self._tasks, *self._loads]:
            task.cancel()
        await asyncio.gather(*self._tasks, *self._loads, return_exceptions=True)

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.stop()

    # --- the game --------------------------------------------------------------------------

    @property
    def age(self) -> float:
        """Seconds since the map started."""
        return time.monotonic() - self._started

    def set_age(self, seconds: float) -> None:
        self._started = time.monotonic() - seconds

    @property
    def people(self) -> int:
        return sum(1 for player in self.players if not player.bot)

    @property
    def bots(self) -> int:
        return sum(1 for player in self.players if player.bot)

    def _cycle_names(self) -> list[str]:
        maps = self.cycle.get("maps")
        names = []
        for entry in maps if isinstance(maps, list) else ():
            name = entry.get("map") if isinstance(entry, dict) else entry
            if isinstance(name, str):
                names.append(name)
        return names

    def _behind_running(self) -> str | None:
        names = self._cycle_names()
        if not names:
            return None
        # The last entry with that name counts; no entry means the first map.
        place = max((i for i, name in enumerate(names) if name == self.map), default=-1)
        return names[(place + 1) % len(names)]

    def end_round(self) -> str | None:
        """A round ends: after the time of the cycle the next map loads, at once. The normal
        server takes the first map of its cycle whatever ran, Combat the one behind the running
        map. Returns the map or None if it stays."""
        minutes = self.cycle.get("time")
        if not isinstance(minutes, int | float) or minutes <= 0 or self.age < minutes * 60:
            return None
        names = self._cycle_names()
        name = self._behind_running() if self.combat else (names[0] if names else None)
        if name is not None:
            self._apply(name)
        return name

    def refill(self) -> None:
        """The server's own filling with bots is on again."""
        self.filling = DEFAULT_FILLING

    def _apply(self, name: str) -> None:
        self.map = name
        self._started = time.monotonic()
        self.players = [player for player in self.players if not player.bot]
        self.filling = DEFAULT_FILLING

    def _settle(self) -> None:
        # Combat lets no bot stay while nobody plays.
        if self.combat and not self.people:
            self.players = [player for player in self.players if not player.bot]

    def _load_later(self, name: str) -> None:
        async def load() -> None:
            await asyncio.sleep(self.start_seconds)
            self.loading = self.load_seconds > 0
            await asyncio.sleep(self.load_seconds)
            self._apply(name)
            self.loading = False

        task = asyncio.get_running_loop().create_task(load())
        self._loads.add(task)
        task.add_done_callback(self._loads.discard)

    async def wait_loaded(self) -> None:
        """Until no map change is under way any more."""
        while self._loads:
            await asyncio.gather(*self._loads, return_exceptions=True)

    def status(self) -> dict[str, Any]:
        self._settle()
        state: dict[str, Any] = {
            "webdomain": "",
            "webport": self.web_port,
            "cheats": "false",
            "devmode": "false",
            "map": self.map,
            "players_online": len(self.players),
            "marines": sum(1 for player in self.players if player.team == 1),
            "aliens": sum(1 for player in self.players if player.team == 2),
            "uptime": int(self.age),
            "player_list": [player.json() for player in self.players],
            "marine_res": 60,
            "alien_res": 60,
            "server_name": self.name,
            "frame_rate": 60.08,
        }
        if not self.combat:
            state["game_started"] = True
            state["game_time"] = round(self.age, 2)
        return state

    # --- console commands --------------------------------------------------------------------

    def run(self, line: str) -> None:
        """One console line. Unknown commands do nothing; so do those with too many words."""
        words = line.split()  # a line break or tab counts as a space
        if not words or len(words) - 1 > MOST_WORDS:
            return
        self.commands.append(" ".join(words))
        name, args = words[0], words[1:]
        if name == "sv_changemap" and args:
            self._change_map(args[0])
        elif name == "cyclemap":
            following = self._behind_running()
            if following is not None:
                self._load_later(following)
        elif name == "sv_reset":
            self.resets += 1
        elif name == "sv_say":
            text = " ".join(args)[:MOST_CHAT_CHARACTERS]
            entry = {
                "id": len(self.chat) + 1,
                "player": "Admin",
                "message": text,
                "steamId": 0,
                "team": 0,
                "teamOnly": False,
            }
            self.chat.append(entry)
        elif name in ("sv_kick", "sv_ban") and args:
            self._remove(name == "sv_ban", args)
        elif name == "addbots" and args:
            self.filling = None
            for _ in range(_count(args[0])):
                self._bots_made += 1
                bot = SparkPlayer(f"Bot{self._bots_made}", bot=True, team=1 + self._bots_made % 2)
                self.players.append(bot)
        elif name == "removebots" and args:
            self.filling = None
            for _ in range(_count(args[0])):
                last = next(
                    (i for i in reversed(range(len(self.players))) if self.players[i].bot), -1
                )
                if last >= 0:
                    del self.players[last]
        elif name == "sv_maxbots" and args:
            self.filling = _count(args[0])
            if not self.filling:
                self.players = [player for player in self.players if not player.bot]
        self._settle()

    def _change_map(self, name: str) -> None:
        if name in {item for item, _ in self.maps}:
            self._load_later(name)
        elif not self.combat:
            following = self._behind_running()  # it loads some other map
            if following is not None:
                self._load_later(following)

    def _remove(self, ban: bool, args: list[str]) -> None:
        number = _count(args[0], negative=True)
        # Number 0 matches a bot; the last player with the number goes.
        found = next(
            (i for i in reversed(range(len(self.players))) if self.players[i].steamid == number),
            None,
        )
        reason = " ".join(args[2:] if ban else args[1:])
        self.kicked.append((number, reason))
        if ban:
            who = self.players[found].name if found is not None else ""
            self.bans.append(
                {
                    "name": who,
                    "id": number,
                    "reason": reason,
                    "time": _count(args[1]) if len(args) > 1 else 0,
                }
            )
        if found is not None and self.leaves:
            del self.players[found]

    # --- the Steam query ---------------------------------------------------------------------

    def _on_query(self, data: bytes, addr: tuple[str, int]) -> None:
        if not data.startswith(A2S_QUERY) or not self.steam:
            return  # a hidden server does not answer at all
        self.query_count += 1
        answer = a2s_info(
            self.name,
            self.map,
            self.folder,
            self.people,
            MAX_PLAYERS,
            "1.0.0.0",
            "",
            private=self.password_protected,
        )
        if self._udp is not None and self._udp.transport is not None:
            self._udp.transport.sendto(answer, addr)

    # --- HTTP --------------------------------------------------------------------------------

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        self.connections += 1
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                lines = head.decode("latin-1").split("\r\n")
                method, target, _ = lines[0].split(" ", 2)
                headers = {}
                for line in lines[1:]:
                    key, _, value = line.partition(":")
                    headers[key.strip().lower()] = value.strip()
                length = int(headers.get("content-length") or 0)
                body = await reader.readexactly(length) if length else b""
                status, kind, payload = self._answer(method, target, headers, body)
                extra = ""
                if status == 401:
                    extra = (
                        f'WWW-Authenticate: Digest qop="auth", realm="{REALM}", '
                        f'nonce="{self._nonce}"\r\n'
                    )
                closes = self.combat or status == 401
                if status == 401 and not self.combat:
                    extra += "Connection: close\r\n"
                writer.write(
                    f"HTTP/1.1 {status} {REASONS[status]}\r\nContent-Type: {kind}\r\n"
                    f"Content-Length: {len(payload)}\r\n{extra}\r\n".encode()
                    + payload
                )
                await writer.drain()
                if closes:
                    return
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError, OSError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    def _answer(
        self, method: str, target: str, headers: dict[str, str], body: bytes
    ) -> tuple[int, str, bytes]:
        header = headers.get("authorization")
        if header is None:
            self.challenges += 1
            return 401, "text/html", b""
        if not self._verify(method, target, header):
            self.refused += 1
            return 401, "text/html", b""
        fields = dict(parse_qsl(urlsplit(target).query, keep_blank_values=True))
        if method == "POST":
            fields.update(parse_qsl(body.decode("utf-8", "replace"), keep_blank_values=True))
        self.requests.append(fields)
        if self.answer is not None:
            return 200, "application/json", self.answer
        if self.loading:
            return 200, "text/html", LOADING.encode()
        if not self.combat and len(body) > MOST_BODY_BYTES:
            return 413, "text/html", b""
        if "command" in fields and "rcon" in fields:
            self.run(fields["rcon"])
            return 200, "application/json", json.dumps(self.status()).encode()
        match fields.get("request"):
            case "getmaplist":
                data: Any = [{"name": name, "modId": mod} for name, mod in self.maps]
            case "getmapcycle":
                data = self.cycle
            case "setmapcycle":
                self._set_cycle(fields.get("data", ""))
                return 200, "text/html", b""
            case "getchatlist":
                data = self.chat[-MOST_CHAT_LINES:]
            case "getbanlist":
                data = self.bans
            case _:
                data = self.status()
        return 200, "application/json", json.dumps(data).encode()

    def _set_cycle(self, text: str) -> None:
        try:
            cycle = json.loads(text)
        except ValueError:
            return
        if isinstance(cycle, dict) and isinstance(cycle.get("maps"), list):
            self.cycle = cycle

    def _verify(self, method: str, target: str, header: str) -> bool:
        if not header.lower().startswith("digest "):
            return False
        values = {
            key.lower(): quoted or plain
            for key, quoted, plain in re.findall(r'(\w+)=(?:"([^"]*)"|([^,\s]*))', header[7:])
        }
        if (
            values.get("username") != self.username
            or values.get("realm") != REALM
            or values.get("nonce") != self._nonce
            or values.get("qop") != "auth"
            or values.get("uri") != target
        ):
            return False
        ha1 = _md5(f"{self.username}:{REALM}:{self.password}")
        ha2 = _md5(f"{method}:{target}")
        nc, cnonce = values.get("nc", ""), values.get("cnonce", "")
        expected = _md5(f"{ha1}:{self._nonce}:{nc}:{cnonce}:auth:{ha2}")
        return secrets.compare_digest(expected, values.get("response", ""))


def _md5(text: str) -> str:
    return hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()


def _count(text: str, *, negative: bool = False) -> int:
    """A number the way the console reads one; anything else is 0."""
    try:
        value = int(text)
    except ValueError:
        return 0
    return value if value > 0 or negative else 0
