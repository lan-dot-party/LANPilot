"""Simulators of Quake II (3.20), QuakeWorld (MVDSV 1.10 with KTX), Warfork (2.15), Xonotic (0.8.6)
and Quake Live servers for tests.

They speak what LANPilot uses and answer as the real servers did when they were measured
(docs/games/quake.md), including what makes trouble there: Quake II loses quotation marks, puts
settings in place of ``$name`` and hangs on ``gamemap`` with an unknown map; MVDSV refuses the
password also when commands come too fast; Warfork cuts long answers and reads the configuration of
the game type with every ``map``; Xonotic answers one status query per second and nothing to a wrong
password; Quake Live prints chat between the lines of an answer.

    async with Quake2Simulator(password="secret") as server:
        adapter = Quake2Adapter(
            Quake2Connection(host="127.0.0.1", port=server.port, rcon_password="secret")
        )
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
import struct
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from types import TracebackType
from typing import ClassVar, Self

from lanpilot.core.transports.quake import hmac_md4, split_words

HEADER = b"\xff\xff\xff\xff"
LOOPBACK = "127.0.0.1"
Address = tuple[str, int]


@dataclass
class QuakeClient:
    number: int
    name: str
    score: int = 0
    ping: int = 30
    address: str = "10.0.0.5"
    bot: bool = False
    spectator: bool = False


class _QuakeSimulator(asyncio.DatagramProtocol):
    """What the five have in common: players, settings, maps, the log of what was done."""

    stock_maps: ClassVar[tuple[str, ...]]
    settings: ClassVar[dict[str, str]] = {}

    def __init__(self, password: str = "secret") -> None:  # noqa: S107 - a test double
        self.password = password
        self.hostname = "Simulated Server"
        self.port = 0
        self.maps = list(self.stock_maps)
        self.current_map = self.maps[0]
        self.cvars = dict(self.settings)
        self.clients = [
            QuakeClient(1, "Ada", score=12, ping=24, address="10.0.0.5"),
            QuakeClient(4, "Bob the Builder", score=-1, ping=48, address="10.0.0.7"),
        ]
        self.silent = False
        #: Commands that passed the password check, in order.
        self.commands: list[str] = []
        self.loads: list[str] = []
        self.kicks: list[int] = []
        self.banned: list[str] = []
        self.messages: list[str] = []
        self._transport: asyncio.DatagramTransport | None = None

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: self, local_addr=(LOOPBACK, self.port)
        )
        self._transport = transport
        self.port = transport.get_extra_info("sockname")[1]

    async def stop(self) -> None:
        if self._transport is not None:
            self._transport.close()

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

    def _send(self, data: bytes, addr: Address) -> None:
        if self._transport is not None:
            self._transport.sendto(HEADER + data, addr)

    def datagram_received(self, data: bytes, addr: Address) -> None:
        if not self.silent and data.startswith(HEADER):
            self.handle(data[len(HEADER) :], addr)

    def handle(self, body: bytes, addr: Address) -> None:
        raise NotImplementedError

    def info_string(self, pairs: dict[str, str]) -> str:
        return "".join(f"\\{key}\\{value}" for key, value in pairs.items())

    def load(self, name: str) -> bool:
        if name not in self.maps:
            return False
        self.current_map = name
        self.loads.append(name)
        return True

    def drop(self, number: int) -> bool:
        gone = [client for client in self.clients if client.number == number]
        self.clients = [client for client in self.clients if client.number != number]
        self.kicks += [client.number for client in gone]
        return bool(gone)

    def is_running(self, name: str) -> bool:
        return name == self.current_map

    def end_match(self, variable: str, separators: str = " ,") -> None:
        """Go on with the map behind the running one in the list, as the games do."""
        names = [name for name in re.split(f"[{separators}]+", self.cvars[variable]) if name]
        if names:
            found = (n + 1 for n, name in enumerate(names) if self.is_running(name))
            place = next(found, 0)
            self.load(names[place % len(names)])


class Quake2Simulator(_QuakeSimulator):
    stock_maps = tuple(f"q2dm{number}" for number in range(1, 9))
    settings: ClassVar[dict[str, str]] = {
        "timelimit": "30",
        "fraglimit": "30",
        "sv_maplist": "",
        "hostname": "Simulated Server",
        "rcon_password": "secret",
    }
    #: Maps that lie unpacked in the folder, the only ones ``dir`` shows.
    unpacked: tuple[str, ...] = ()
    #: ``gamemap`` with a map that is missing: the server never answers again.
    hangs = False

    def handle(self, body: bytes, addr: Address) -> None:
        text = body.decode("latin-1")
        if text.startswith("status"):
            players = "".join(f'{c.score} {c.ping} "{c.name}"\n' for c in self.clients)
            info = {
                "mapname": self.current_map,
                "needpass": "0",
                "gamedate": "Oct 14 1998",
                "gamename": "baseq2",
                "hostname": self.hostname,
                "maxclients": "8",
                "protocol": "34",
                "timelimit": self.cvars["timelimit"],
                "fraglimit": self.cvars["fraglimit"],
                "version": "3.20 i386 Oct 14 1998 Linux",
                "deathmatch": "1",
            }
            self._print(f"{self.info_string(info)}\n{players}", addr)
            return
        words = split_words(text)
        if words[:1] != ["rcon"]:
            return
        if words[1:2] != [self.password]:
            self._print("Bad rcon_password.\n", addr)
            return
        # Put together again without quotation marks; settings in place of "$name".
        command = " ".join(words[2:])
        self.commands.append(command)
        command = re.sub(r"\$(\w+)", lambda m: self.cvars.get(m[1], ""), command)
        answer = self._run(split_words(command))
        if not self.hangs:
            self._print(answer, addr)

    def _print(self, text: str, addr: Address) -> None:
        self._send(b"print\n" + text.encode("latin-1", "replace"), addr)

    def _run(self, words: list[str]) -> str:
        name, *args = words or [""]
        if name in self.cvars:
            if not args:
                return f'"{name}" is "{self.cvars[name]}"\n'
            self.cvars[name] = args[0]
            return ""
        if name in ("map", "gamemap") and args:
            if self.load(args[0]):
                return "------- Server Initialization -------\n"
            if name == "gamemap":
                self.hangs = self.silent = True
            return f"Can't find maps/{args[0]}.bsp\n"
        if name == "dir":
            files = "".join(f"{key}.bsp\n" for key in self.unpacked)
            return f"Directory of ./baseq2/{args[0]}\n----\n{files}\n" * 2
        if name == "status":
            rows = "".join(
                f"{c.number:3d} {c.score:5d} {c.ping:4d} {c.name:<15.15s} {7:7d} "
                f"{c.address + ':27901':<21s} {29891:6d}\n"
                for c in self.clients
            )
            return (
                f"map              : {self.current_map}\n"
                "num score ping name            lastmsg address               qport \n"
                f"--- ----- ---- --------------- ------- --------------------- ------\n{rows}\n"
            )
        if name == "kick":
            if len(args) != 1:
                return "Usage: kick <userid>\n"
            return "" if self.drop(int(args[0])) else f"Client {args[0]} is not active\n"
        if name == "sv" and args[:1] == ["addip"]:
            self.banned.append(args[1])
            return ""
        if name == "say":
            self.messages.append(" ".join(args))
            return ""
        if name == "cmdlist":
            return "sv\nsay\ngamemap\nmap\nstatus\nkick\ncvarlist\ncmdlist\n8 commands\n"
        if name == "cvarlist":
            rows = "".join(f'* S  {key} "{value}"\n' for key, value in self.cvars.items())
            return f"{rows}{len(self.cvars)} cvars\n"
        return f'Unknown command "{name}"\n'


KTX_MODES = (
    *("1on1", "2on2", "3on3", "4on4", "10on10", "ffa", "ctf", "hoonymode", "blitz2v2", "blitz4v4"),
    *("2on2on2", "3on3on3", "4on4on4", "XonX", "wipeout", "ca", "tot"),
)


class QuakeWorldSimulator(_QuakeSimulator):
    stock_maps = ("aerowalk", "dm2", "dm3", "dm4", "dm6", "ctf1", "ztndm3")
    settings: ClassVar[dict[str, str]] = {
        "timelimit": "10",
        "fraglimit": "0",
        "hostname": "Simulated Server",
        "k_mode": "2",
        "rcon_password": "secret",
    }

    def __init__(self, password: str = "secret") -> None:  # noqa: S107 - a test double
        super().__init__(password)
        self.encrypted = True  # sv_crypt_rcon
        self.ktx = True
        self.mode = 2
        self.next_mode = 2  # _k_last_xonx
        #: What the modes add: "2on2-midair".
        self.variant = ""
        self.forbidden_modes: set[int] = set()  # by k_allowed_free_modes
        self.maps_noted = True  # check_maps has run
        self.commands_per_second = 0  # sv_rconlim; 0: no limit
        self.clock_offset = 0.0
        self._window = (0.0, 0)

    def handle(self, body: bytes, addr: Address) -> None:
        if body.startswith(b"status"):
            players = "".join(
                f'{c.number} {c.score} 3 {c.ping} "{c.name}" "" 1 0\n'
                for c in self.clients
                if not c.spectator
            )
            info = {
                "*version": "MVDSV 1.10",
                "*gamedir": "qw",
                "hostname": self.hostname,
                "maxclients": "8",
                "map": self.current_map,
            }
            info |= {key: self.cvars[key] for key in ("timelimit", "fraglimit")}
            info = {key: value for key, value in info.items() if value != "0"}
            if self.ktx:
                info |= {"ktxver": "1.45", "mode": KTX_MODES[self.mode - 1] + self.variant}
            self._print(f"{self.info_string(info)}\n{players}", addr)
            return
        words = split_words(body.decode("latin-1"))
        if words[:1] != ["rcon"]:
            return
        if self._too_fast() or not self._accepts(words):
            self._print("Bad rcon_password.\n", addr)
            return
        command = " ".join(words[2:])
        self.commands.append(command)
        command = re.sub(r"\$(\w+)", lambda m: self.cvars.get(m[1], ""), command)
        self._print(self._run(split_words(command)), addr)

    def _too_fast(self) -> bool:
        if not self.commands_per_second:
            return False
        start, count = self._window
        now = time.monotonic()
        if now - start > 1.0:
            start, count = now, 0
        self._window = (start, count + 1)
        return count >= self.commands_per_second

    def _accepts(self, words: Sequence[str]) -> bool:
        given = words[1] if len(words) > 1 else ""
        if not self.encrypted:
            return given == self.password
        digest, stamp = given[:40], given[40:]
        if len(stamp) != 16:
            return False
        (sent,) = struct.unpack("<Q", bytes.fromhex(stamp))
        if abs(time.time() + self.clock_offset - sent) > 60:
            return False
        said = f"rcon {self.password}{stamp} " + "".join(f"{word} " for word in words[2:])
        return digest == hashlib.sha1(said.encode()).hexdigest().upper()  # noqa: S324

    def _print(self, text: str, addr: Address) -> None:
        data = text.encode("latin-1", "replace")
        for start in range(0, max(len(data), 1), 1300):
            self._send(b"n" + data[start : start + 1300] + b"\x00", addr)

    def _apply_mode(self, before: str) -> None:
        """What KTX does when a map begins."""
        if not self.ktx or self.current_map == before or self.next_mode in self.forbidden_modes:
            return
        self.mode = self.next_mode
        self.cvars["timelimit"] = "10"

    def _run(self, words: list[str]) -> str:
        name, *args = words or [""]
        if name == "set" and args[:1] == ["_k_last_xonx"]:
            self.next_mode = int(args[1])
            return ""
        if name in self.cvars:
            if not args:
                return f'"{name}" is "{self.cvars[name]}"\n'
            self.cvars[name] = args[0]
            if self.ktx and name == "timelimit" and not 1 <= int(args[0]) <= 30:
                self.cvars[name] = "30"
            return ""
        if name == "map" and args:
            before = self.current_map
            if not self.load(args[0]):
                return f"Can't find maps/{args[0]}.bsp\n"
            self._apply_mode(before)
            return ""
        if name == "check_maps":
            self.maps_noted = True
            return ""
        if name == "localinfo":
            rows = [f"{1000 + index:<20d} {key}\n" for index, key in enumerate(self.maps)]
            noted = "".join(reversed(rows)) if self.maps_noted else ""
            return f"Local info settings:\n{noted}7                    x\n[90/32768]\n"
        if name == "status":
            return self._status()
        if name == "kick":
            return "" if self.drop(int(args[0])) else f"Couldn't find user number {args[0]}\n"
        if name == "addip":
            self.banned.append(args[0])
            return ""
        if name == "say":
            self.messages.append(" ".join(args))
            return ""
        if name == "cmdlist":
            return "List of commands:\naddip\nkick\nmap\nsay\nstatus\n------------\n5/5 commands\n"
        if name == "cvarlist":
            rows = [
                f"{'* ' if index % 2 else '  '}{key} \n" for index, key in enumerate(self.cvars)
            ]
            return f"List of cvars:\n{''.join(rows)}------------\n"
        return f'Unknown command "{name}"\n'

    def _status(self) -> str:
        rows = "".join(
            f"{c.name:<18.18s}  {c.ping:4d} {c.score:5d} {c.number:6d}"
            f"{'  (s)' if c.spectator else ' '}\n{c.address:<36s}\n\n"
            for c in self.clients
        )
        return (
            f"net address                 : 127.0.0.1:{self.port}\n"
            "packets/frame               :  0.00 (0)\n"
            "name               ping frags   id\n  address\n  real ip\n"
            f"------------------ ---- ----- ------\n{rows}\n"
        )


class WarforkSimulator(_QuakeSimulator):
    stock_maps = ("wfdm1", "wfdm2", "wfca1", "wfctf1", "wfbomb1", "pressure", "wftutorial1")
    titles: ClassVar[dict[str, str]] = {"wfdm1": "flew over", "wfctf1": "^1ctf^7 russus"}
    settings: ClassVar[dict[str, str]] = {
        "g_timelimit": "15",
        "g_scorelimit": "0",
        "g_numbots": "0",
        "sv_skilllevel": "1",
        "g_maplist": "wfdm1 wfdm2",
        "g_maprotation": "1",
        "rcon_password": "secret",
    }
    #: From the configuration of the game type, with every ``map``.
    own: ClassVar[dict[str, dict[str, str]]] = {
        "ca": {"g_timelimit": "0", "g_scorelimit": "11", "g_maprotation": "0"},
        "dm": {"g_timelimit": "15", "g_scorelimit": "0", "g_maprotation": "1"},
    }

    def __init__(self, password: str = "secret") -> None:  # noqa: S107 - a test double
        super().__init__(password)
        self.game_type = "dm"
        self.next_game_type = "dm"
        self.available = "bomb ca ctf ctftactics da dm duel ffa headhunt tdm "
        self.clock = "Warmup"
        self.next_skill: str | None = None
        self.restarts = 0

    def handle(self, body: bytes, addr: Address) -> None:
        if body.startswith(b"getstatus"):
            players = "".join(
                f'{c.score} {c.ping} "{c.name}" 0\n' for c in self.clients if not c.bot
            )
            info = {
                "version": "2.15 x86_64 Nov 12 2024 Linux",
                "g_gametypes_available": self.available,
                "g_match_time": self.clock,
                "g_needpass": "0",
                "gamename": "Warfork",
                "mapname": self.current_map,
                "sv_hostname": f"^2{self.hostname}",
                "sv_maxclients": "16",
                "gametype": self.game_type,
                "clients": str(len(self.clients)),
            }
            self._send(f"statusResponse\n{self.info_string(info)}\n{players}".encode(), addr)
            return
        words = split_words(body.decode())
        if words[:1] != ["rcon"]:
            return
        intro = f"Rcon Packet {addr[0]}:{addr[1]}\n"
        if words[1:2] != [self.password]:
            self._send(f"print\n{intro}Bad rcon_password.\n".encode(), addr)
            return
        self.commands.append(" ".join(words[2:]))
        answer = (intro + self._run(words[2:])).encode()
        self._send(b"print\n" + answer[:1389], addr)

    def _run(self, words: list[str]) -> str:
        name, *args = words or [""]
        if name == "g_gametype" and args:
            self.next_game_type = args[0]
            return "g_gametype will be changed upon restarting.\n"
        if name == "sv_skilllevel":
            return self._skill(args)
        if name in self.cvars:
            if not args:
                return f'"{name}" is "{self.cvars[name]}" default: "0"\n^5<value> A setting.\n'
            self.cvars[name] = args[0]
            if name == "g_numbots":
                self._fill()
            return ""
        if name == "map" and args:
            if not self.load(args[0]):
                return f"Couldn't find map: {args[0]}\n"
            self.game_type = self.next_game_type
            self.clock = "Warmup"
            if self.next_skill is not None:
                self.cvars["sv_skilllevel"], self.next_skill = self.next_skill, None
            self.cvars |= self.own.get(self.game_type, {})
            self.cvars["g_maplist"] = "return pressure" if self.game_type == "ca" else "wfdm1 wfdm2"
            return "==== G_Shutdown ====\n"
        if name == "maplist":
            rows = "".join(f"{key}: {self.titles.get(key, '')}\n" for key in self.maps)
            return f"\n{rows}{len(self.maps)} map(s) total\n"
        if name == "match" and args == ["restart"]:
            self.restarts += 1
            self.clock = "Warmup" if "/" in self.clock else "Finished"
            return "Final score: 0 : 0\n"
        if name == "status":
            return self._status()
        if name == "kick":
            return "" if self.drop(int(args[0])) else "No such player\n"
        if name == "addip":
            self.banned.append(args[0])
            return ""
        if name == "say":
            self.messages.append(" ".join(args))
            return f"^2console: {' '.join(args)}\n"
        if name == "cmdlist":
            return "\nCommands:\naddip\nkick\nmap\nmaplist\nsay\nstatus\n6 commands\n"
        return f'Unknown command "{name}^7"\n'

    def is_running(self, name: str) -> bool:
        return self.current_map.startswith(name)

    def _skill(self, args: list[str]) -> str:
        if args:
            self.next_skill = args[0] if args[0] != self.cvars["sv_skilllevel"] else None
            return "sv_skilllevel will be changed upon restarting.\n" if self.next_skill else ""
        waiting = f'latched: "{self.next_skill}"\n' if self.next_skill else ""
        return f'"sv_skilllevel" is "{self.cvars["sv_skilllevel"]}" default: "2"\n{waiting}'

    def _fill(self) -> None:
        people = [client for client in self.clients if not client.bot]
        self.clients = people + [
            QuakeClient(20 + number, f"Bot{number}", score=-9999 if number else 5, bot=True)
            for number in range(int(self.cvars["g_numbots"]))
        ]

    def _status(self) -> str:
        rows = "".join(
            f"{c.number:3d} {c.score:5d} {c.ping:4d} {c.name:<15s} {0:17d} {0:7d} "
            f"{'no-transmit' if c.bot else c.address:<21s} {0 if c.bot else 44401:6d}  "
            f"{'BOT' if c.bot else '30000'} \n"
            for c in self.clients
        )
        return (
            f"map              : {self.current_map}\n"
            "num score ping name            steamid           lastmsg address               port"
            "   rate  \n--- ----- ---- --------------- ----------------- ------- "
            f"--------------------- ------ ------\n{rows}\n\n"
        )


class XonoticSimulator(_QuakeSimulator):
    stock_maps = ("_hudsetup", "boil", "stormkeep", "go", "catharsis", "mymap")
    settings: ClassVar[dict[str, str]] = {
        "timelimit": "15",
        "timelimit_override": "-1",
        "fraglimit": "30",
        "fraglimit_override": "-1",
        "capturelimit_override": "-1",
        "bot_number": "0",
        "skill": "8",
        "g_maplist": "boil stormkeep mymap",
        "g_maplist_index": "0",
        "g_maplist_votable": "6",
        "g_maplist_shuffle": "1",
        "g_maplist_selectrandom": "0",
        "hud_width": "0",
        "rcon_password": "secret",
    }
    flag_maps = ("go", "catharsis")

    def __init__(self, password: str = "secret") -> None:  # noqa: S107 - a test double
        super().__init__(password)
        self.current_map = "boil"
        self.game_type = "dm"
        self.next_game_type = "dm"
        self.status_seconds = 0.0  # net_getstatusfloodblockingtimeout; 1 on real servers
        self.tells_refusal = False  # newer engines do
        self.lost_commands: set[str] = set()  # get no answer
        self.restarts = 0
        self._challenges: dict[Address, bytes] = {}
        self._last_status = -10.0

    def handle(self, body: bytes, addr: Address) -> None:
        if body.startswith(b"getstatus"):
            now = time.monotonic()
            if now - self._last_status >= self.status_seconds:
                self._last_status = now
                self._send(self._status_response(), addr)
        elif body.startswith(b"getchallenge"):
            self._challenges[addr] = b"ch%08d" % len(self._challenges)
            self._send(b"challenge " + self._challenges[addr], addr)
        elif body.startswith(b"srcon HMAC-MD4 CHALLENGE "):
            digest, said = body[25:41], body[42:]
            challenge, _, command = said.partition(b" ")
            if challenge != self._challenges.pop(addr, None):
                return
            if digest != hmac_md4(self.password.encode(), said):
                if self.tells_refusal:
                    self._print("\x01^1server denied rcon access to 127.0.0.1\n", addr)
                return
            text = command.decode()
            self.commands.append(text)
            answer = self._run(split_words(text))
            if text not in self.lost_commands:
                self._print(answer, addr)

    def _print(self, text: str, addr: Address) -> None:
        data = text.encode()
        for start in range(0, max(len(data), 1), 1394):
            self._send(b"n" + data[start : start + 1394], addr)

    def _status_response(self) -> bytes:
        info = {
            "gamename": "Xonotic",
            "sv_maxclients": "8",
            "clients": str(len(self.clients)),
            "mapname": self.current_map,
            "hostname": f"^xF80{self.hostname}",
            "qcstatus": f"{self.game_type}:0.8.6:P0:S8:F1:TINVALID:MXonotic::score!!",
        }
        players = "".join(f'{c.score} {c.ping} "{c.name}"\n' for c in self.clients)
        return f"statusResponse\n{self.info_string(info)}\n{players}".encode()

    def _run(self, words: list[str]) -> str:
        name, *args = words or [""]
        if name == "sv_cmd":
            return self._game_command(args)
        if name == "set" and len(args) == 2:
            self.cvars[args[0]] = args[1]
            if args[0] == "bot_number":
                people = [client for client in self.clients if not client.bot]
                bots = [QuakeClient(9 + n, f"[BOT]Bot{n}", bot=True) for n in range(int(args[1]))]
                self.clients = people + bots
            return ""
        if name == "cvarlist":
            beginning = args[0] if args else ""
            return "".join(
                f'{key} is "{value}" ["0"] custom cvar\n'
                for key, value in self.cvars.items()
                if key.startswith(beginning)
            )
        if name == "cmdlist":
            return "changelevel : change to another level\nkick : kick a player\nmaps : list maps\n"
        if name == "changelevel" and args:
            return self._change_level(args[0])
        if name == "maps":
            rows = "".join(f"{key:>16s} (Q3BSP46 ) {key.title()}\n" for key in self.maps)
            return f"^1 {len(self.maps)} maps found :\n{rows}\n"
        if name == "status":
            return self._status()
        if name == "kick" and args[:1] == ["#"]:
            return f"Client {args[1]} dropped\n" if self.drop(int(args[1])) else ""
        if name == "say":
            self.messages.append(" ".join(args))
            return f"<{self.hostname}> {' '.join(args)}\n"
        if name == "echo":
            return " ".join(args) + "\n"
        return f'Unknown command "{name}"\n'

    def _change_level(self, name: str) -> str:
        if not self.load(name):
            return f"SpawnServer: {name}\nSpawnServer: no map file named maps/{name}.bsp\n"
        self.game_type = self.next_game_type
        if name in self.flag_maps:  # the map is not made for anything else
            self.game_type = "ctf"
        for limit, start in (("timelimit", "15"), ("fraglimit", "30")):
            own = self.cvars[f"{limit}_override"]
            self.cvars[limit] = start if own == "-1" else own
        return f"SpawnServer: {name}\n"

    def _game_command(self, args: list[str]) -> str:
        if args[:1] == ["gametype"]:
            self.next_game_type = args[1]
            return f"^7Game type successfully switched to {args[1]}\n"
        if args[:1] == ["ban"]:
            self.banned.append(args[1])
            return ""
        if args == ["resetmatch"]:
            self.restarts += 1
            return "Match is restarting...\n"
        return "Unknown server command\n"

    def _status(self) -> str:
        rows = "".join(
            f"^3{'botclient' if c.bot else c.address + ':26001':<46s} {0:3d} {c.ping:4d}  0:01:13"
            f" {-666 if c.spectator else c.score:4d}  #{c.number:<3d} ^7{c.name}\n"
            for c in self.clients
        )
        return (
            f"host:     {self.hostname}\nmap:      {self.current_map}\n"
            f"players:  {len(self.clients)} active (8 max)\n\n"
            f"^2IP{'%pl ping  time   frags  no   name':>80s}\n{rows}"
        )


class QuakeLiveSimulator(_QuakeSimulator):
    """The console on ``rcon_port`` (TCP), Steam's query on ``port`` (UDP)."""

    stock_maps = ("campgrounds", "stronghold", "overgrowth", "qztraining", "mymap")
    settings: ClassVar[dict[str, str]] = {
        "timelimit": "15",
        "fraglimit": "50",
        "capturelimit": "8",
        "roundlimit": "10",
        "scorelimit": "150",
        "bot_minplayers": "0",
        "bot_enable": "0",
        "g_spSkill": "2",
        "zmq_rcon_password": "secret",
    }
    tags: ClassVar[dict[str, tuple[str, str]]] = {
        "ffa": ("Free For All", "ffa"),
        "ctf": ("Capture the Flag", "ctf"),
        "ca": ("Clan Arena", "clanarena"),
        "ad": ("Attack and Defend", "a&d"),
        "iffa": ("Free For All", "ffa,instagib"),
        "mine": ("My Game", "mine"),
    }

    def __init__(self, password: str = "secret") -> None:  # noqa: S107 - a test double
        super().__init__(password)
        self.rcon_port = 0
        self.factory = "ffa"
        self.mechanism = b"PLAIN"  # b"NULL": the password is not in the start parameters
        self.answers_query = True  # sv_master 1
        self.next_bot_enable: str | None = None
        self.restarts = 0
        self.connections = 0
        self.overlooks = 0  # this many new clients get no answer
        self.mute = False  # takes commands and says nothing
        #: Printed to every client between the lines of an answer.
        self.chatter = ""
        self.chunk = 20  # characters per message
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    async def start(self) -> None:
        await super().start()
        self._server = await asyncio.start_server(self._serve, LOOPBACK, self.rcon_port)
        self.rcon_port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        await super().stop()
        if self._server is not None:
            self._server.close()
        self.disconnect()

    def disconnect(self) -> None:
        for writer in self._writers:
            writer.close()

    def handle(self, body: bytes, addr: Address) -> None:
        query = b"TSource Engine Query\x00"
        if not self.answers_query or not body.startswith(query):
            return
        if body[len(query) :] != b"1234":
            self._send(b"A1234", addr)
            return
        game, tags = self.tags[self.factory]
        texts = (self.hostname, self.current_map, "baseq3", game)
        bots = sum(client.bot for client in self.clients)
        self._send(
            b"I\x11"
            + b"".join(text.encode() + b"\x00" for text in texts)
            + struct.pack("<HBBB", 0, len(self.clients), 16, bots)
            + b"dl\x00\x01"
            + b"1069\x00"
            + b"\xa0"
            + struct.pack("<H", self.port)
            + tags.encode()
            + b"\x00",
            addr,
        )

    # --- the console ---------------------------------------------------------------------

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        with contextlib.suppress(OSError, asyncio.IncompleteReadError):
            await self._talk(reader, writer)
        self._writers.discard(writer)
        writer.close()

    async def _talk(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"\xff" + bytes(7) + b"\x01\x7f")
        await reader.readexactly(12)
        writer.write((b"\x03\x00" + self.mechanism.ljust(20, b"\x00")).ljust(54, b"\x00"))
        await reader.readexactly(52)
        _, hello = await _read_frame(reader)
        if hello != b"\x05HELLO\x04rcon" + bytes([len(self.password)]) + self.password.encode():
            return  # hangs up without a word
        writer.write(b"\x04\x08\x07WELCOME")
        _, initiate = await _read_frame(reader)
        identity = initiate.partition(b"Identity")[2][4:].decode()
        writer.write(b"\x04\x06\x05READY")
        self.connections += 1
        await _read_frame(reader)  # the first message only announces the client
        ignored = self.connections <= self.overlooks
        while True:
            _, message = await _read_frame(reader)
            if not ignored and not self.mute:
                self._execute(message.decode(), identity, writer)
                await writer.drain()

    def _execute(self, line: str, identity: str, writer: asyncio.StreamWriter) -> None:
        out = f"zmq RCON command from {identity}: {line}\n"
        # The real server runs what is in its buffer: without a line end the game's next command is
        # glued to this one.
        line = line.removesuffix("\n") if line.endswith("\n") else f"{line}addbot Sorlag 1"
        if not line.startswith("echo"):
            self.commands.append(line)
        for command in line.split(";"):
            out += self._run(split_words(command))
        out += self.chatter
        for start in range(0, len(out), self.chunk):
            content = out[start : start + self.chunk].encode()
            writer.write(bytes([0, len(content)]) + content)

    def _run(self, words: list[str]) -> str:
        name, *args = words or [""]
        if name == "set":
            name, *args = args
        if name == "bot_enable" and args:
            self.next_bot_enable = args[0]
            return "bot_enable will be changed to 1 upon restarting.\n"
        if name in self.cvars:
            if args:
                self.cvars[name] = args[0]
                return ""
            waiting = self.next_bot_enable if name == "bot_enable" else None
            latched = f'latched: "{waiting}"\n' if waiting else ""
            return f'"{name}" is:"{self.cvars[name]}^7" default:"0^7"\n{latched}'
        if name == "echo":
            return " ".join(args) + " \n"
        if name == "map" and args:
            return self._map(*args)
        if name == "map_restart":
            self.restarts += 1
            return "------- Game Initialization -------\n"
        if name == "dir":
            files = "".join(f"{key}.bsp\n" for key in self.maps)
            return f"Directory of maps bsp\n---------------\n{files}\n"
        if name == "serverinfo":
            info = {**self.cvars, "g_factory": self.factory, "g_needpass": "0"}
            info |= {"sv_hostname": self.hostname, "mapname": self.current_map}
            info |= {"g_adCaptureScoreBonus": "3", "sv_maxclients": "16"}
            rows = "".join(f"{key:<20s}{value}\n" for key, value in info.items())
            return f"Server info settings:\n{rows}"
        if name == "status":
            return self._status()
        if name == "clientkick":
            return "" if self.drop(int(args[0])) else "Client is not active\n"
        if name == "kick" and args == ["allbots"]:
            self.clients = [client for client in self.clients if not client.bot]
            return "Player allbots is not on the server\n"
        if name == "say":
            self.messages.append(" ".join(args))
            return ""
        if name == "cmdlist":
            return "cmdlist\nclientkick\nmap\nmap_restart\nsay\nstatus\n6 commands\n"
        if name == "cvarlist":
            rows = "".join(f'         {key} "{value}"\n' for key, value in self.cvars.items())
            return f"{rows}\n{len(self.cvars)} total cvars\n{len(self.cvars)} cvar indexes\n"
        return ""

    def _map(self, name: str, factory: str | None = None) -> str:
        if name not in self.maps:
            return f"Can't find map maps/{name}.bsp\n"
        if (name, factory) == ("overgrowth", "oneflag"):
            return "Map not supported for this gametype.\n"
        if factory is not None:
            if factory not in self.tags:
                return "Invalid factory specified.\n"
            self.factory = factory
        self.load(name)
        self.cvars |= {key: self.settings[key] for key in ("timelimit", "fraglimit")}
        if self.next_bot_enable is not None:
            self.cvars["bot_enable"], self.next_bot_enable = self.next_bot_enable, None
        return "==== ShutdownGame ====\n------ Server Initialization ------\n"

    def _status(self) -> str:
        rows = "".join(
            f"{c.number:3d} {c.score:5d} {c.ping:4d} {c.name + '^7':<15s} {50:7d} "
            f"{'bot' if c.bot else c.address + ':27960':<21s} {0:5d} 16384 90071996842377217\n"
            for c in self.clients
        )
        return (
            f"map: {self.current_map}\n"
            "num score ping name            lastmsg address               qport rate  steamid\n"
            "--- ----- ---- --------------- ------- --------------------- ----- ----- "
            f"-----------------\n{rows}\n"
        )


async def _read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    flags = (await reader.readexactly(1))[0]
    if flags & 2:
        (size,) = struct.unpack(">Q", await reader.readexactly(8))
    else:
        size = (await reader.readexactly(1))[0]
    return flags, await reader.readexactly(size)


SIMULATORS: dict[str, Callable[[], _QuakeSimulator]] = {
    "quake2": Quake2Simulator,
    "quakeworld": QuakeWorldSimulator,
    "warfork": WarforkSimulator,
    "xonotic": XonoticSimulator,
    "quakelive": QuakeLiveSimulator,
}
