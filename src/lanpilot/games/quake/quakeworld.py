"""QuakeWorld on MVDSV with KTX, the server and the game that LAN parties run today.

What differs from Quake 3 (facts: docs/games/quake.md, "QuakeWorld"):

* The status query leaves out the spectators; ``status`` over RCON has everybody, with the address.
  Players are named by a number that is given out once.
* ``check_maps`` makes the server note its maps in ``localinfo``, from the number 1000 on. The
  configuration that comes with the server runs it at the start; if it did not, LANPilot does.
* The modes of KTX (1on1, 2on2, ...) are commands for players. A server that starts its next map
  applies the mode in ``_k_last_xonx``, but only if that map is another one than before.
  LANPilot therefore goes by way of another map when only the mode is to change.
* A match ends on the map it was played on: there is no rotation, players choose the map.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import ClassVar, Literal

from pydantic import Field

from lanpilot.core.adapters import (
    CommandRejectedError,
    ConnectionSettings,
    LimitField,
    MapRef,
    Player,
)
from lanpilot.core.adapters.base import Capability, answer_lines
from lanpilot.core.transports.quake import QuakeWorldRcon, ask_status, parse_quakeworld_status
from lanpilot.core.transports.quake3 import Quake3Rcon, StatusResponse
from lanpilot.games.quake.common import QuakeAdapter, renamed
from lanpilot.games.quake3.common import (
    MAP_NAME,
    MAX_NAME_LENGTH,
    IpBanAdapter,
    Quake3Connection,
    StatusEntry,
)
from lanpilot.i18n import M

KEYS = {
    "hostname": "sv_hostname",
    "maxclients": "sv_maxclients",
    "needpass": "g_needpass",
    "map": "mapname",
    "mode": "g_gametype",
}
FIRST_MAP_NUMBER = 1000
LOCALINFO_ENTRY = re.compile(r"(\d{4,6}) +(\S+)")
# "Ann B               999     0      1  (s)": 18 places for the name; "(s)" marks a spectator.
CLIENT = re.compile(
    r"(?P<name>.{18}) *(?P<ping>-?\d+) +(?P<frags>-?\d+) +(?P<id>\d+) *(?:\(s\))? *"
)
CLIENTS_BELOW = re.compile(r"-{10,} -+ -+ -+ *")
# The number of a mode in _k_last_xonx: its place in KTX's own list.
MODE_NUMBERS = {
    "1on1": 1,
    "2on2": 2,
    "3on3": 3,
    "4on4": 4,
    "10on10": 5,
    "ffa": 6,
    "ctf": 7,
    "hoonymode": 8,
    "wipeout": 15,
    "ca": 16,
}
DETOURS = ("dm4", "dm2")  # maps of the game itself; one of them is always another one


class QuakeWorldConnection(Quake3Connection):
    port: int = Field(
        default=27500,
        title=M("Port"),
        description=M("The game port; status and RCON use it too."),
        ge=1,
        le=65535,
    )
    rcon_mode: Literal["encrypted", "plain"] = Field(
        default="encrypted",
        title=M("Password on the network"),
        description=M(
            "encrypted: for servers with sv_crypt_rcon 1, the default of MVDSV; the clocks of both "
            "computers must agree. plain: for other servers; the password travels in clear text."
        ),
    )


class QuakeWorldAdapter(QuakeAdapter, IpBanAdapter):
    id = "quakeworld"
    name = "QuakeWorld"
    connection_schema: ClassVar[type[ConnectionSettings]] = QuakeWorldConnection
    capabilities = IpBanAdapter.capabilities - {Capability.RESTART_SOFT}
    rcon_class = QuakeWorldRcon
    rcon_interval_seconds = 0.25
    game_types: ClassVar[Mapping[str, str]] = {
        "1on1": "1on1",
        "2on2": "2on2",
        "3on3": "3on3",
        "4on4": "4on4",
        "10on10": "10on10",
        "ffa": "Free For All",
        "ctf": "Capture the Flag",
        "hoonymode": "HoonyMode",
        "wipeout": "Wipeout",
        "ca": "Clan Arena",
    }
    common_game_types: ClassVar[tuple[str, ...]] = tuple(game_types.values())
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "qw"}
    kick_takes_reason = True
    player_number = re.compile(r"[0-9]{1,9}", re.ASCII)  # counts everybody since the start
    variable_line = re.compile(r"^.. ?(?P<name>[A-Za-z_][\w.]*) *$")
    scan_ports = (*range(27500, 27504), *range(28501, 28505))
    scan_query = b"status\n"

    def _rcon(self) -> Quake3Rcon:
        rcon = super()._rcon()
        assert isinstance(rcon, QuakeWorldRcon)  # noqa: S101 - rcon_class
        assert isinstance(self.connection, QuakeWorldConnection)  # noqa: S101 - the schema
        rcon.encrypted = self.connection.rcon_mode == "encrypted"
        return rcon

    async def _ask_status(self, seconds: float) -> StatusResponse:
        return self._parse_scan(await ask_status(self._host, self._port, seconds))

    @classmethod
    def _parse_scan(cls, data: bytes) -> StatusResponse:
        status = renamed(parse_quakeworld_status(data), KEYS)
        # KTX adds the variants that are switched on: "wipeout-wo-df", "2on2-midair".
        if mode := status.info.get("g_gametype"):
            status.info["g_gametype"] = mode.partition("-")[0]
        return status

    # --- maps --------------------------------------------------------------------------

    async def _reported_maps(self) -> list[str]:
        maps = localinfo_maps(await self._execute("localinfo"))
        if not maps:
            await self._execute("check_maps")
            maps = localinfo_maps(await self._execute("localinfo"))
        return maps

    async def list_maps(self) -> list[MapRef]:
        return [MapRef(name) for name in await self._reported_maps()]

    async def change_map(self, target: MapRef) -> None:
        if not MAP_NAME.fullmatch(target.key):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        code = next((c for c, name in self.game_types.items() if name == target.game_type), None)
        info = await self._running()
        if code is None or "ktxver" not in info:
            await self._load(target.key)
            return
        if info.get("g_gametype") != code:
            if info.get("mapname", "").lower() == target.key.lower():
                await self._load(next(name for name in DETOURS if name != target.key.lower()))
            await self._execute(f"set _k_last_xonx {MODE_NUMBERS[code]:d}")
        await self._load(target.key)
        self._check_game_type((await self._running()).get("g_gametype", ""), code, target.key)

    # --- players -----------------------------------------------------------------------

    async def _entries(self) -> list[StatusEntry]:
        return parse_clients(await self._execute("status"))

    def _player(self, entry: StatusEntry) -> Player:
        return Player(
            id=entry.slot,
            name=entry.name,
            score=entry.score,
            ping=entry.ping,
            can_ban=bool(entry.address),
        )

    def _kick_command(self, slot: str, reason: str) -> str:
        return super()._kick_command(slot, reason).replace("clientkick", "kick", 1)

    # --- limits ------------------------------------------------------------------------

    def _fields(self, code: str) -> dict[str, LimitField]:
        # KTX takes no match without an end, and none longer than its k_timetop (30 minutes).
        bounds = {"least": 1, "most": 30} if code else {}
        return {
            "timelimit": LimitField("timelimit", M("Time limit"), M("minutes"), **bounds),
            "fraglimit": LimitField("fraglimit", M("Frag limit")),
        }

    async def _limit_values(
        self, cvars: Iterable[str], info: Mapping[str, str]
    ) -> dict[str, str | None]:
        return {cvar: info.get(cvar, "0") for cvar in cvars}  # left out of the status when 0

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        return "*version" in info and "map" in info


def localinfo_maps(answer: str) -> list[str]:
    """The maps in the answer to ``localinfo``, which counts down."""
    found: dict[str, None] = {}
    for line in answer.split("\n"):
        match = LOCALINFO_ENTRY.fullmatch(line.strip())
        if match and int(match[1]) >= FIRST_MAP_NUMBER and MAP_NAME.fullmatch(match[2]):
            found.setdefault(match[2])
    return list(found)


def parse_clients(answer: str) -> list[StatusEntry]:
    """The answer to ``status``: three lines per client, the second one with its address."""
    lines = iter(answer_lines(answer))
    for line in lines:
        if CLIENTS_BELOW.fullmatch(line):
            break
    rows = []
    for line in lines:
        match = CLIENT.fullmatch(line)
        if match is None:
            continue
        address, state = next(lines, "").strip(), next(lines, "").strip()
        if state == "ZOMBIE":  # has left
            continue
        rows.append(
            StatusEntry(
                slot=match["id"],
                name=match["name"].strip()[:MAX_NAME_LENGTH],
                score=int(match["frags"]),
                ping=int(match["ping"]) if state != "CONNECTING" else None,
                address=address,
            )
        )
    return rows
