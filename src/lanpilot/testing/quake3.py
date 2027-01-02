"""Simulator of Quake 3 engine servers for tests: Quake 3 Arena 1.32c, Call of Duty 1.5,
United Offensive 1.51, Call of Duty 2 1.3, CoD4X 1.8, Call of Duty: World at War 1.7, Return to
Castle Wolfenstein (iortcw), Enemy Territory 2.60b, ET: Legacy, Soldier of Fortune II and Medal of
Honor: Allied Assault.

Speaks what LANPilot uses: ``getstatus`` and RCON. Its answers follow what the real servers
sent when they were measured (docs/games/quake3.md), including the differences between
them: the columns of ``status``, the text for a wrong password, ``dir`` (not on CoD4X and WaW),
``fast_restart`` (CoD4X and WaW), the rate limit of Quake 3, Call of Duty 1 and WaW (one
RCON command per 500 ms, the rest dropped without an answer; a leaky bucket of ten packets,
status queries included, on iortcw and ET: Legacy) and how a pending
``g_gametype`` is cleared (not on CoD4X).

    async with Quake3Simulator(QUAKE3, password="secret") as server:
        adapter = Quake3ArenaAdapter(
            Quake3Connection(host="127.0.0.1", port=server.port, rcon_password="secret")
        )
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from types import TracebackType

from lanpilot.core import catalog
from lanpilot.testing.command_lists import ETLEGACY_CMDLIST, QUAKE3_CMDLIST, quake3_variable_list

HEADER = b"\xff\xff\xff\xff"
PRINT_LIMIT = 1000  # the real servers flush their output buffer at about this size
RCON_PATTERN = re.compile(r'rcon (?:"([^"]*)"|(\S+)) ?(.*)', re.S)
TO_SERVER, FROM_SERVER = b"\x02", b"\x01"  # Medal of Honor's byte behind the header
MAPLIST_LIMIT = 255  # Medal of Honor empties sv_maplist when it is longer
BARE_MAP = re.compile(r"[A-Za-z0-9_/-]+")


@dataclass(frozen=True)
class Flavour:
    gamename: str
    version: str
    #: Columns of ``status`` around the name, as printed in the header.
    before_name: tuple[str, ...]
    refused: str
    game_types: tuple[str, ...]
    map_folder: str | None  # the folder ``dir <folder> bsp`` lists; None: no ``dir``
    fast_restart: bool
    rate_limited: bool
    clears_pending: bool  # setting the running g_gametype clears a pending one
    maps: tuple[str, ...]
    status_banner: str = ""
    cvar_format: str = '"{name}" is:"{value}^7" default:"{default}^7"\n'
    map_extension: str = "bsp"
    #: ``clientkick <slot> <reason>`` prints the usage and kicks nobody (CoD2, WaW).
    kick_refuses_reason: bool = False
    needpass_key: str | None = "pswrd"  # the getstatus key of the join password flag
    #: Limits one set of which holds for all game types (and shows in getstatus); empty: Call
    #: of Duty's scr_<type>_<limit> per game type.
    limit_defaults: tuple[tuple[str, str], ...] = ()
    info_extra: tuple[tuple[str, str], ...] = ()  # more getstatus keys
    cvars: tuple[tuple[str, str], ...] = ()  # plain cvars with their start values
    #: Used instead of ``cvar_format`` when the value is the default.
    default_format: str = ""
    cmdlist: str = QUAKE3_CMDLIST
    variable_style: str = "quake3"  # quake3, rtcw or etlegacy: see command_lists
    #: Soldier of Fortune II: every fragment of a ``cvarlist`` answer is a packet of its own.
    fragmented_lists: bool = False
    status_style: str = "quake3"  # quake3, rtcw or legacy: the columns of ``status``
    direction_byte: bool = False  # Medal of Honor: 02 to the server, 01 from it
    #: Leaky bucket per client address that counts getstatus and rcon: this many packets at once.
    rate_burst: int = 0
    restart_command: str = "map_restart"
    restart_applies_pending: bool = True
    runs_nextmap: bool = False  # the command in ``nextmap`` runs when the match is over
    nextmap_per_load: bool = False  # every map load sets ``nextmap`` to "map_restart 0"
    #: ``timelimit`` is set with every map load and map_restart: g_userTimeLimit, else the map's.
    default_time_limit: str = ""
    map_time_limits: tuple[tuple[str, str], ...] = ()
    campaign: str = ""  # game type that needs one of ``campaign_starts`` as the map
    campaign_starts: tuple[str, ...] = ()
    objective_folder: str = ""  # Medal of Honor: maps in it need ``objective_type``, others not
    objective_type: str = ""
    has_maplist: bool = False  # Medal of Honor's sv_maplist
    missing_folder: str = "maps/mp"  # in "Can't find map <folder>/<name>.<ext>"
    bot_style: str = ""  # "quake3" (bot_minplayers) or "omnibot" (bot maxbots ...)
    ban_command: str = ""
    ban_answer: str = ""
    client_port: str = "27960"  # the port of the default clients' addresses


QUAKE3 = Flavour(
    gamename="baseq3",
    version="Q3 1.32c linux-i386 May  8 2006",
    before_name=("num", "score", "ping"),
    refused="Bad rconpassword.\n",
    game_types=("0", "1", "3", "4"),
    map_folder="maps",
    fast_restart=False,
    rate_limited=True,
    clears_pending=True,
    maps=("q3dm1", "q3dm17", "q3tourney2", "q3ctf1", "pro-q3dm6"),
    needpass_key="g_needpass",
    limit_defaults=(("timelimit", "20"), ("fraglimit", "50"), ("capturelimit", "8")),
    cvars=(("bot_minplayers", "0"), ("g_spSkill", "2"), ("bot_enable", "1")),
    bot_style="quake3",
    runs_nextmap=True,
    ban_command="addip",
)
CALL_OF_DUTY = Flavour(
    gamename="Call of Duty",
    version="",
    before_name=("num", "score", "ping", "guid"),
    refused="Bad rconpassword.\n",
    game_types=("dm", "tdm", "sd", "re", "bel", "hq"),
    map_folder="maps/mp",
    fast_restart=False,
    rate_limited=True,
    clears_pending=True,
    maps=("mp_carentan", "mp_harbor", "mp_brecourt", "mp_powcamp"),
)
UNITED_OFFENSIVE = Flavour(
    gamename="CoD:United Offensive",
    version="",
    before_name=("num", "score", "ping", "guid"),
    refused="Bad rconpassword.\n",
    game_types=("dm", "tdm", "sd", "re", "bel", "hq", "bas", "ctf", "dom"),
    map_folder="maps/mp",
    fast_restart=False,
    rate_limited=True,
    clears_pending=True,
    maps=("mp_cassino", "mp_foy", "mp_sicily", "mp_carentan"),
)
CALL_OF_DUTY_2 = Flavour(
    gamename="Call of Duty 2",
    version="",
    before_name=("num", "score", "ping", "guid"),
    refused="Invalid password.\n",
    game_types=("dm", "tdm", "sd", "hq", "ctf"),
    map_folder="maps/mp",
    fast_restart=True,
    rate_limited=True,
    clears_pending=True,
    maps=("mp_leningrad", "mp_toujane", "mp_carentan", "mp_breakout"),
    cvar_format='"{name}" is: "{value}^7" default: "{default}^7"\n  Domain is any text\n',
    map_extension="d3dbsp",
    kick_refuses_reason=True,
)
COD4X = Flavour(
    gamename="Call of Duty 4",
    version="CoD4 X - linux-i386 build 1154 May  1 2022",
    before_name=("num", "score", "ping", "playerid", "steamid"),
    refused="Bad rcon",
    game_types=("dm", "war", "sd", "sab", "dom", "koth"),
    map_folder=None,
    fast_restart=True,
    rate_limited=False,
    clears_pending=False,
    # The stock maps (LANPilot's catalogue lists them, CoD4 cannot) and a custom map.
    maps=(*catalog.load().keys("cod4"), "mp_custom_dust"),
    needpass_key=None,  # CoD4X sends pswrd only when a password is set
    status_banner=(
        "hostname: {hostname}\nversion : CoD4 X - linux-i386 build 1154 May  1 2022\n"
        "udp/ip  : 0.0.0.0:28960\nos      : linux\ntype    : dedicated server\n"
        "map     : {map}\n\n"
    ),
    cvar_format='"{name}" is: "{value}^7" default: "{default}^7" info: "{info}^7"\n',
)

WORLD_AT_WAR = Flavour(
    gamename="Call of Duty: World at War",
    version="",
    before_name=("num", "score", "ping", "guid"),
    refused="Invalid password.\n",
    game_types=("dm", "tdm", "sd", "sab", "dom", "koth", "ctf", "twar"),
    map_folder=None,
    fast_restart=True,
    rate_limited=True,
    clears_pending=True,
    # The stock maps (LANPilot's catalogue lists them, WaW cannot) and a custom map.
    maps=(*catalog.load().keys("codwaw"), "mp_custom_tank"),
    cvar_format='"{name}" is: "{value}^7" default: "{default}^7"\n  Domain is any text\n',
    kick_refuses_reason=True,
)

WOLFENSTEIN = Flavour(
    gamename="main",
    version="iortcw 1.51c-MP linux-x86_64 Mar 16 2019",
    before_name=("cl", "score", "ping"),
    refused="Bad rconpassword.\n",
    game_types=("5", "6", "7"),
    map_folder="maps",
    fast_restart=False,
    rate_limited=False,
    clears_pending=True,
    maps=("mp_beach", "mp_castle", "mp_depot", "mp_destruction", "castle", "dam", "boss1"),
    needpass_key=None,  # no password key at all
    limit_defaults=(("timelimit", "30"),),
    info_extra=(("com_gamename", "wolfmp"),),
    cvars=(("g_userTimeLimit", "0"),),
    default_format='"{name}" is:"{value}^7", the default\n',
    variable_style="rtcw",
    status_style="rtcw",
    rate_burst=10,
    kick_refuses_reason=True,
    runs_nextmap=True,
    nextmap_per_load=True,
    default_time_limit="30",
    ban_command="addip",
)
ENEMY_TERRITORY = Flavour(
    gamename="etmain",
    version="ET 2.60b linux-i386 May  8 2006",
    before_name=("num", "score", "ping"),
    refused="Bad rconpassword.\n",
    game_types=("2", "3", "4", "5"),
    map_folder="maps",
    fast_restart=False,
    rate_limited=True,
    clears_pending=True,
    maps=("oasis", "radar", "battery", "fueldump", "goldrush", "railgun"),
    needpass_key="g_needpass",
    limit_defaults=(("timelimit", "30"),),
    cvars=(("g_userTimeLimit", "0"),),
    runs_nextmap=True,
    nextmap_per_load=True,
    default_time_limit="30",
    map_time_limits=(("radar", "20"),),
    campaign="4",
    campaign_starts=("oasis", "radar"),
    ban_command="addip",
)
ET_LEGACY = Flavour(
    gamename="legacy",
    version="ET Legacy v2.86.2 linux-i386 Oct 11 2026",
    before_name=("num", "score", "ping"),
    refused="Bad rconpassword\n",
    game_types=("2", "3", "4", "5", "6"),
    map_folder="maps",
    fast_restart=False,
    rate_limited=False,
    clears_pending=True,
    maps=("oasis", "radar", "battery", "fueldump", "goldrush", "railgun"),
    needpass_key="g_needpass",
    limit_defaults=(("timelimit", "30"),),
    cvars=(("g_userTimeLimit", "0"), ("omnibot_enable", "1")),
    cvar_format='"{name}" is: "{value}^7" default:"{default}^7"\n',
    default_format='"{name}" is: "{value}^7", the default\n',
    cmdlist=ETLEGACY_CMDLIST,
    variable_style="etlegacy",
    status_style="legacy",
    status_banner=(
        "cpu server utilization: 0 %\navg response time     : 0 ms\n"
        "server time           : 64400\ninternal time         : 64404\n"
        "map                   : {map}\n\n"
    ),
    rate_burst=10,
    runs_nextmap=True,
    nextmap_per_load=True,
    default_time_limit="30",
    map_time_limits=(("radar", "20"),),
    campaign="4",
    campaign_starts=("oasis", "radar"),
    bot_style="omnibot",
    ban_command="addip",
)
SOF2 = Flavour(
    gamename="sof2mp",
    version="SOF2MP V1.02a linux-i386 Sep 24 2002",
    before_name=("num", "score", "ping"),
    refused="Bad rconpassword.\n",
    game_types=("dm", "tdm", "ctf", "inf", "elim", "dem"),
    map_folder="maps",
    fast_restart=False,
    rate_limited=True,
    clears_pending=True,
    maps=("mp_shop", "mp_kam1", "mp_barn", "mp_col1", "air1", "inf", "arioche/mp_small"),
    needpass_key="g_needpass",
    limit_defaults=(("timelimit", "20"), ("scorelimit", "50")),
    fragmented_lists=True,
    ban_command="banip",
    ban_answer="ipban: added {ip}\n",
    client_port="-30043",
)
MEDAL_OF_HONOR = Flavour(
    gamename="",
    version="Medal of Honor Allied Assault 1.11 linux-i386 Jul 22 2004",
    before_name=("num", "score", "ping"),
    refused="Bad rconpassword.\n",
    game_types=("1", "2", "3", "4"),
    map_folder=None,  # no dir
    fast_restart=False,
    rate_limited=False,
    clears_pending=True,
    maps=tuple(catalog.load().keys("mohaa")),
    needpass_key=None,
    limit_defaults=(("timelimit", "0"), ("fraglimit", "0"), ("roundlimit", "0")),
    cvar_format='"{name}" is:"{value}" default:"{default}"\n',
    direction_byte=True,
    restart_command="restart",
    restart_applies_pending=False,
    objective_folder="obj/",
    objective_type="4",
    has_maplist=True,
    missing_folder="maps",
    kick_refuses_reason=True,
    client_port="-30043",
)


@dataclass
class SimulatedClient:
    slot: int
    name: str  # may carry colour codes
    score: int = 0
    ping: int = 30
    address: str = "10.0.0.5:27960"
    #: Shown in place of the ping (Wolfenstein: CON, ZMB while connecting or leaving).
    ping_text: str | None = None

    @property
    def bot(self) -> bool:
        return self.address == "bot"


def default_clients() -> list[SimulatedClient]:
    return [
        SimulatedClient(0, "^1Ada^7", score=12, ping=24, address="10.0.0.5:27960"),
        SimulatedClient(1, "Sarge^7", score=3, ping=0, address="bot"),
        SimulatedClient(2, "Bob the Builder", score=-1, ping=48, address="10.0.0.7:27960"),
    ]


@dataclass
class Quake3Simulator(asyncio.DatagramProtocol):
    flavour: Flavour
    password: str = "secret"  # noqa: S105 - default of a test double
    hostname: str = "^2Simulated ^7Server"
    max_clients: int = 16
    clients: list[SimulatedClient] = field(default_factory=default_clients)
    #: Map rotation (sv_mapRotation); custom maps of CoD4 are named here.
    rotation: str = ""
    #: What is left of it (sv_mapRotationCurrent).
    coming: str = ""
    #: Quake 3: the command that runs when a match is over.
    nextmap: str = ""
    port: int = 0
    #: Commands that passed the password check, in order.
    commands: list[str] = field(default_factory=list)
    #: RCON packets that arrived too soon after the previous one and were dropped.
    dropped: int = 0
    bad_passwords: int = 0
    #: Restarts as "soft" (map_restart, fast_restart) or "hard" (map of the current map).
    restarts: list[str] = field(default_factory=list)
    kicks: list[tuple[int, str]] = field(default_factory=list)
    banned: list[str] = field(default_factory=list)
    #: Answer nothing at all, like a server that is down.
    silent: bool = False
    #: The rate limit of rate-limited flavours (measured: 500 ms); tests may shorten it.
    rate_limit_seconds: float = 0.5
    #: How long ``map`` takes before it answers (measured on UO and CoD2: 2-3 s).
    load_seconds: float = 0.0
    #: (map, game type) pairs the map is not made for: the server falls back to the first
    #: game type, as United Offensive did with mp_sicily and Base Assault.
    unsupported: set[tuple[str, str]] = field(default_factory=set)
    #: Plain cvars of the flavour. Quake 3's bots: the server counts to bot_minplayers, in team
    #: modes per team, and leaves the bots alone at 0. A real one takes ten seconds per bot.
    cvars: dict[str, str] = field(default_factory=dict)
    #: Variables a ``set`` made.
    variables: dict[str, str] = field(default_factory=dict)
    #: The command that runs when a campaign is over (Enemy Territory).
    nextcampaign: str = ""
    #: Medal of Honor's sv_maplist.
    maplist: str = ""
    #: The leaky bucket's drain: one packet per this many seconds (measured: 1 s).
    bucket_seconds: float = 1.0

    #: What the players have read in the chat.
    messages: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        for name, value in self.flavour.cvars:
            self.cvars.setdefault(name, value)
        # Time and score limits: one set in Quake 3, one per game type in Call of Duty.
        self.limits = (
            dict(self.flavour.limit_defaults)
            if self.flavour.limit_defaults
            else {
                f"scr_{code}_{name}": value
                for code in self.flavour.game_types
                for name, value in (("timelimit", "30"), ("scorelimit", "50"))
            }
        )
        #: The limits as they were when the match began: some game types use these.
        self.match_limits = dict(self.limits)
        self.maps = list(self.flavour.maps)
        self.current_map = self.maps[0]
        self.game_type = self.flavour.game_types[0]
        self.pending_game_type: str | None = None
        if self.flavour.nextmap_per_load and not self.nextmap:
            self.nextmap = "map_restart 0"
        if self.flavour.has_maplist and not self.maplist:
            self.maplist = " ".join(self.maps[:3])
        for client in self.clients:
            client.address = client.address.replace(":27960", f":{self.flavour.client_port}")
        self.bot_settings = {"maxbots": 0, "minbots": 0, "difficulty": 4}
        self._buckets: dict[str, tuple[float, float]] = {}
        self._last_rcon = -1.0
        self._transport: asyncio.DatagramTransport | None = None

    # --- lifecycle ---------------------------------------------------------------------

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: self, local_addr=("127.0.0.1", self.port)
        )
        self._transport = transport
        self.port = transport.get_extra_info("sockname")[1]

    def stop(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    async def __aenter__(self) -> Quake3Simulator:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.stop()

    # --- protocol ----------------------------------------------------------------------

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.silent or not data.startswith(HEADER) or self._transport is None:
            return
        body = data[4:]
        if self.flavour.direction_byte:
            if not body.startswith(TO_SERVER):
                return  # not answered without the byte
            body = body[1:]
        text = body.decode("latin-1")
        counted = text.startswith(("getstatus", "rcon "))
        if counted and self.flavour.rate_burst and not self._bucket_takes(addr[0]):
            self.dropped += 1
            return  # dropped without a word
        if text.startswith("getstatus"):
            self._send(self._status_response(), addr)
        elif text.startswith("rcon "):
            self._rcon(text.rstrip("\n"), addr)

    def _bucket_takes(self, host: str) -> bool:
        """The leaky bucket of one client address: getstatus and rcon count together."""
        now = time.monotonic()
        level, updated = self._buckets.get(host, (0.0, now))
        level = max(0.0, level - (now - updated) / self.bucket_seconds)
        if level + 1 > self.flavour.rate_burst:
            self._buckets[host] = (level, now)
            return False
        self._buckets[host] = (level + 1, now)
        return True

    def _send(self, payload: bytes, addr: tuple[str, int]) -> None:
        if self._transport is not None:
            direction = FROM_SERVER if self.flavour.direction_byte else b""
            self._transport.sendto(HEADER + direction + payload, addr)

    def _status_response(self) -> bytes:
        flavour = self.flavour
        info = {
            "sv_hostname": self.hostname,
            "sv_maxclients": str(self.max_clients),
            "mapname": self.current_map,
            "g_gametype": self.game_type,
            "protocol": "68",
        }
        if flavour.gamename:
            info["gamename"] = flavour.gamename
        info.update(flavour.info_extra)
        if flavour.limit_defaults:
            info.update(self.limits)
        if flavour.version:
            info["version"] = flavour.version
        if flavour.needpass_key:
            info[flavour.needpass_key] = "0"
        text = "".join(f"\\{key}\\{value}" for key, value in info.items()) + "\n"
        text += "".join(f'{c.score} {c.ping} "{c.name}"\n' for c in self.clients)
        return b"statusResponse\n" + text.encode()

    def _rcon(self, body: str, addr: tuple[str, int]) -> None:
        now = time.monotonic()
        if self.flavour.rate_limited and now - self._last_rcon < self.rate_limit_seconds:
            self.dropped += 1
            return  # dropped without an answer, also with a wrong password
        self._last_rcon = now
        match = RCON_PATTERN.fullmatch(body)
        password = ""
        if match is not None:
            password = match.group(1) if match.group(1) is not None else match.group(2)
        if match is None or password != self.password:
            self.bad_passwords += 1
            self._print(self.flavour.refused, addr)
            return
        command = match.group(3).strip()
        self.commands.append(command)
        answer = self._run(command)
        if self.flavour.fragmented_lists and command.lower().startswith("cvarlist"):
            self._print_fragments(answer, addr)
        elif self.load_seconds and command.lower().startswith("map "):
            # The level is loaded before the answer; the state already changed above.
            asyncio.get_running_loop().call_later(self.load_seconds, self._print, answer, addr)
        else:
            self._print(answer, addr)

    def _print(self, text: str, addr: tuple[str, int]) -> None:
        data = text.encode()
        chunks = [data[i : i + PRINT_LIMIT] for i in range(0, len(data), PRINT_LIMIT)] or [b""]
        for chunk in chunks:
            self._send(b"print\n" + chunk, addr)

    def _print_fragments(self, text: str, addr: tuple[str, int]) -> None:
        """Soldier of Fortune II: one packet per flag character of a line, then the rest."""
        for line in text.splitlines(keepends=True):
            if re.match(r'[ A-Z?]{8}[A-Za-z_]\w* "', line):
                for character in line[:8]:
                    self._send(b"print\n" + character.encode(), addr)
                line = line[8:]
            self._send(b"print\n" + line.encode(), addr)

    # --- console -----------------------------------------------------------------------

    def _cvar(self, name: str, value: str, default: str = "", info: str = "") -> str:
        flavour = self.flavour
        template = flavour.default_format if flavour.default_format and value == default else ""
        return (template or flavour.cvar_format).format(
            name=name, value=value, default=default, info=info
        )

    def _special(self) -> dict[str, tuple[str, str, str]]:
        """Variables that are attributes: lower-case name -> name, value, text."""
        found = {
            "sv_maprotation": ("sv_mapRotation", self.rotation, "Map rotation"),
            "sv_maprotationcurrent": ("sv_mapRotationCurrent", self.coming, ""),
        }
        if self.flavour.runs_nextmap or self.flavour.has_maplist:
            found["nextmap"] = ("nextmap", self.nextmap, "")
        if self.flavour.campaign:
            found["nextcampaign"] = ("nextcampaign", self.nextcampaign, "")
        if self.flavour.has_maplist:
            found["sv_maplist"] = ("sv_maplist", self.maplist, "")
        return found

    def _find(self, store: dict[str, str], name: str) -> str | None:
        return next((known for known in store if known.lower() == name.lower()), None)

    def _run(self, command: str, *, own: bool = True) -> str:
        """``own``: the command came as an RCON packet of its own, not from a variable or the
        match's end, which run in one frame."""
        name, _, argument = command.partition(" ")
        argument = argument.strip()
        name = name.lower()
        flavour = self.flavour
        if name == "cmdlist":
            return flavour.cmdlist
        if name in ("cvarlist", "dvarlist"):
            return quake3_variable_list(
                name.removesuffix("list"),
                argument,
                flavour.variable_style,
                tuple(self.variables.items()),
                whole_total=flavour.fragmented_lists,
            )
        if name == "status":
            return self._status()
        if name == "dir" and flavour.map_folder is not None:
            folder, _, extension = argument.partition(" ")
            ext = flavour.map_extension
            mine = folder == flavour.map_folder and extension.strip(".") == ext
            listing = "".join(f"{m}.{ext}\n" for m in self.maps) if mine else ""
            return f"Directory of {argument}\n---------------\n{listing}\n"
        if name == "g_gametype":
            return self._set_game_type(argument, own)
        special = self._special().get(name)
        if special is not None and not argument:
            return self._cvar(special[0], special[1], "", special[2])
        if name == "set":
            return self._set(argument)
        if name == "vstr":
            value = self.variables.get(argument.lower(), "")
            for part in value.split(";"):
                self._run(part.strip(), own=False)
            return ""  # the load answers nothing
        if name == "map":
            return self._map(argument)
        if name == flavour.restart_command:
            if flavour.restart_applies_pending:
                self._apply_pending()
            self.restarts.append("hard" if flavour.fast_restart else "soft")
            return "==== ShutdownGame ====\n------- Game Initialization -------\n"
        if name == "fast_restart" and flavour.fast_restart:
            self.restarts.append("soft")
            return "==== ShutdownGame (0) ====\n"
        if flavour.bot_style == "quake3" and (name, argument) == ("kick", "allbots"):
            self.clients = [client for client in self.clients if not client.bot]
            self._fill_up()
            return "Player allbots is not on the server\n"  # printed when it worked, too
        if flavour.bot_style == "omnibot" and name == "bot":
            return self._omnibot(argument)
        cvar = self._find(self.cvars, name)
        if cvar is not None:
            if not argument:
                return self._cvar(cvar, self.cvars[cvar], "0")
            self.cvars[cvar] = argument
            self._fill_up()
            return ""
        if name in self.limits:
            if argument:
                self.limits[name] = argument
                return ""
            return self._cvar(name, self.limits[name], "30")
        if name.startswith("ui_") and f"scr_{name[3:]}" in self.limits and not argument:
            late = self.flavour is UNITED_OFFENSIVE and self.game_type in ("bas", "ctf", "dom")
            source = self.match_limits if late else self.limits
            return self._cvar(name, source[f"scr_{name[3:]}"])
        variable = self._find(self.variables, name)
        if variable is not None and not argument:
            return self._cvar(variable, self.variables[variable])
        if name == "say":
            # The tokenizer drops comments; the message is sent as one quoted string.
            self.messages.append(re.split(r"//|/\*|\"", argument)[0])
            return ""
        if name == "clientkick":
            return self._kick(argument)
        if flavour.ban_command and name == flavour.ban_command:
            self.banned.append(argument)
            return flavour.ban_answer.format(ip=argument)
        if name == "echo":
            return f"{argument} \n"
        return ""  # unknown commands print nothing

    def _set(self, argument: str) -> str:
        variable, _, value = argument.partition(" ")
        value = value.strip().strip('"')
        attribute = {
            "sv_maprotation": "rotation",
            "sv_maprotationcurrent": "coming",
            "nextmap": "nextmap",
            "nextcampaign": "nextcampaign",
            "sv_maplist": "maplist",
        }.get(variable.lower())
        if attribute == "maplist" and len(value) > MAPLIST_LIMIT:
            value = ""  # the server empties a list that is too long
        if attribute is not None:
            setattr(self, attribute, value)
        elif (cvar := self._find(self.cvars, variable)) is not None:
            self.cvars[cvar] = value
        else:
            self.variables[self._find(self.variables, variable) or variable] = value
        return ""

    def _status(self) -> str:
        flavour = self.flavour
        banner = flavour.status_banner.format(hostname=self.hostname, map=self.current_map)
        if flavour.status_style == "rtcw":
            lines = [
                "cl score ping name            address                                 rate ",
                "-- ----- ---- --------------- --------------------------------------- -----",
            ]
            for c in self.clients:
                host, colon, _ = c.address.rpartition(":")
                address = c.address if c.bot else f"^7{host if colon else c.address}"
                ping = c.ping_text or str(c.ping)
                lines.append(
                    f"{c.slot:2d} {c.score:5d} {ping:>3} {c.name:<15} {address:<37} {25000:5d}"
                )
            return "\n".join(lines) + "\n\n"
        if flavour.status_style == "legacy":
            name_column = f"{'name':<35}"
            lines = [
                f"num score ping {name_column} lastmsg address               qport rate  "
                "lastConnectTime",
                f"--- ----- ---- {'-' * 35} ------- --------------------- ----- ----- "
                "---------------",
            ]
            for c in self.clients:
                ping = c.ping_text or str(c.ping)
                lines.append(
                    f"{c.slot:3d} {c.score:5d} {ping:>4} {c.name:<35} {50:7d} {c.address:<21} "
                    f"{1234:5d} {25000:5d} {1234567:>15}"
                )
            return banner + "\n".join(lines) + "\n\n"
        columns = (*flavour.before_name, "name", "lastmsg", "address", "qport", "rate")
        lines = [" ".join(columns), " ".join("-" * len(column) for column in columns)]
        for c in self.clients:
            extra = {"guid": "0", "playerid": "0", "steamid": "0"}
            ping = c.ping_text or str(c.ping)
            head = [f"{c.slot:3d}", f"{c.score:5d}", f"{ping:>4}"]
            head += [extra[column] for column in flavour.before_name[3:]]
            lines.append(
                " ".join(head) + f" {c.name:<15} {50:7d} {c.address:<21} {1234:5d} {25000:5d}"
            )
        if not banner:
            banner = f"map: {self.current_map}\n"
        return banner + "\n".join(lines) + "\n\n"

    def _set_game_type(self, value: str, own: bool = True) -> str:
        flavour = self.flavour
        if not value:
            pending = f'latched: "{self.pending_game_type}"\n' if self.pending_game_type else ""
            return (
                self._cvar("g_gametype", self.game_type, flavour.game_types[0], "Current game type")
                + pending
            )
        if value == self.game_type:
            if flavour.clears_pending:
                self.pending_game_type = None
            return ""
        if (
            own
            and flavour.campaign
            and value == flavour.campaign
            and self.current_map not in flavour.campaign_starts
        ):
            value = flavour.game_types[0]  # checked in the next frame against the map that runs
        self.pending_game_type = value
        return "g_gametype will be changed upon restarting.\n"

    def end_match(self) -> None:
        """The time limit is over: the server loads what comes next."""
        flavour = self.flavour
        if flavour.runs_nextmap:
            if flavour.campaign and self.game_type == flavour.campaign:
                commands = self.nextcampaign
            else:
                commands, self.nextmap = self.nextmap, "map_restart 0"
            for command in commands.split(";"):
                self._run(command.strip(), own=False)
            return
        if flavour.has_maplist:
            coming, self.nextmap = self.nextmap.strip(), ""
            names = self.maplist.split()
            if not BARE_MAP.fullmatch(coming):
                places = [index for index, name in enumerate(names) if name == self.current_map]
                coming = names[(places[0] + 1) % len(names) if places else 0] if names else ""
            if not coming:
                return
            if coming not in self.maps:
                self.silent = True  # the server stops for good
                return
            self._map(coming, rule=False)
            return
        words = (self.coming or self.rotation).split()
        while words:
            word, value, words = words[0], words[1], words[2:]
            self._run(f"g_gametype {value}" if word == "gametype" else f"map {value}")
            if word == "map":
                break
        self.coming = " ".join(words)

    def _apply_pending(self) -> None:
        self.match_limits = dict(self.limits)
        if self.pending_game_type is not None:
            self.game_type = self.pending_game_type
            self.pending_game_type = None
        if self.flavour.bot_style == "quake3":
            self._fill_up()
        if self.flavour.default_time_limit:
            own = dict(self.flavour.map_time_limits).get(
                self.current_map, self.flavour.default_time_limit
            )
            user = self.cvars.get("g_userTimeLimit", "0")
            self.limits["timelimit"] = own if user in ("", "0") else user

    def _map(self, argument: str, *, rule: bool = True) -> str:
        flavour = self.flavour
        if argument not in self.maps:
            folder = flavour.map_folder or flavour.missing_folder
            if flavour is WORLD_AT_WAR:
                return (
                    f'^1Error: Can\'t find map "{argument}".\nA mod is required for custom maps\n'
                )
            if flavour is COD4X:
                return (
                    f"^1Error: Can't find map {argument}\n"
                    "^1Error: A mod is required to run custom maps\n"
                )
            return f"Can't find map {folder}/{argument}.{flavour.map_extension}\n"
        if rule and flavour.objective_folder:
            wanted = self.pending_game_type or self.game_type
            objective = argument.startswith(flavour.objective_folder)
            if objective != (wanted == flavour.objective_type):
                if objective:
                    return "Can't load objective map in non-objective game type\n"
                return "Can't load regular dm map in objective game type\n"
        if argument == self.current_map:
            self.restarts.append("hard")
        self.current_map = argument
        self._apply_pending()
        if (argument, self.game_type) in self.unsupported:
            self.game_type = flavour.game_types[0]
        if (
            flavour.campaign
            and self.game_type == flavour.campaign
            and argument not in flavour.campaign_starts
        ):
            self.game_type = flavour.game_types[0]  # no campaign starts with this map
        if flavour.nextmap_per_load:
            self.nextmap = "map_restart 0"
        return "==== ShutdownGame ====\n------ Server Initialization ------\n" + "x" * 2500 + "\n"

    def _omnibot(self, argument: str) -> str:
        what, _, value = argument.partition(" ")
        what = what.lower()
        if what == "kickall":
            self.clients = [client for client in self.clients if not client.bot]
        elif what in self.bot_settings and re.fullmatch(r"-?[0-9]{1,3}", value.strip()):
            self.bot_settings[what] = int(value)
        self._fill_up()
        return ""

    def _fill_up(self) -> None:
        if self.flavour.bot_style == "omnibot":
            wanted = self.bot_settings["maxbots"]
            if wanted <= 0:
                return
            bots = [client for client in self.clients if client.bot]
            while bots and len(self.clients) > wanted:
                self.clients.remove(bots.pop())
            while len(self.clients) < min(wanted, self.max_clients - 1):
                used = {client.slot for client in self.clients}
                slot = next(number for number in range(self.max_clients) if number not in used)
                level = self.bot_settings["difficulty"]
                name = f"^o[BOT]^7Bot{slot} skill {level}^7"
                self.clients.append(SimulatedClient(slot, name, ping=0, address="bot"))
            return
        if self.flavour.bot_style != "quake3":
            return
        wanted = int(self.cvars["bot_minplayers"]) * (2 if self.game_type in ("3", "4") else 1)
        if wanted <= 0 or self.cvars["bot_enable"] == "0":
            return
        bots = [client for client in self.clients if client.bot]
        while bots and len(self.clients) > wanted:
            self.clients.remove(bots.pop())
        while len(self.clients) < min(wanted, self.max_clients - 1):
            used = {client.slot for client in self.clients}
            slot = next(number for number in range(self.max_clients) if number not in used)
            name = f"Bot{slot} skill {self.cvars['g_spSkill']}^7"
            self.clients.append(SimulatedClient(slot, name, ping=0, address="bot"))

    def _kick(self, argument: str) -> str:
        slot, _, reason = argument.partition(" ")
        if reason and self.flavour.kick_refuses_reason:
            return "Usage: clientkick <client number>\n"  # and nobody is kicked
        client = next((c for c in self.clients if str(c.slot) == slot), None)
        if client is None:
            return f"Client {slot} is not active\n"
        self.clients.remove(client)
        self.kicks.append((client.slot, reason.strip()))
        return f'broadcast: print "{client.name} was kicked\\n"\nClientDisconnect: {client.slot}\n'
