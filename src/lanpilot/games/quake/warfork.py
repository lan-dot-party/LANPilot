"""Warfork (2.15), the open successor of Warsow, on the qfusion engine.

What differs from Quake 3 (facts: docs/games/quake.md, "Warfork"):

* With every ``map`` the server reads the configuration of the game type again: limits, map list and
  the way it is played come from there. A map that follows by itself keeps what is set.
* ``g_maprotation`` says what the map list is good for: 0 stays on the map, 1 plays the list in
  its order, 2 at random.
* The game looks for the map that runs by the beginning of the name: after ``wfdm10`` it goes on
  behind ``wfdm1`` if that comes first in the list. LANPilot begins the list where that does not
  happen, as far as there is such a place.
* ``match restart`` works while a match runs. Before that the server hangs on the scoreboard, so
  LANPilot loads the map again then.
* The status counts the bots, but does not name them.
* The server cannot list its variables: the answer is cut off after 1400 bytes.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping, Sequence
from typing import ClassVar

from pydantic import Field

from lanpilot.core.adapters import (
    BotMode,
    BotOptions,
    BotSettings,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    LimitField,
    MapRef,
    ProtocolError,
    RestartMode,
    Rotation,
    RotationFile,
    RotationStorage,
    ServerStatus,
)
from lanpilot.core.commands import Descriptions, described, unique
from lanpilot.core.transports.quake import WarforkRcon
from lanpilot.core.transports.quake3 import StatusResponse, parse_status_response, strip_colors
from lanpilot.games.quake.common import QuakeAdapter, renamed
from lanpilot.games.quake3.commands import parse_commands
from lanpilot.games.quake3.common import (
    MAP_NAME,
    IpBanAdapter,
    Quake3Connection,
    StatusEntry,
    cvar_value,
)
from lanpilot.i18n import M

KEYS = {"gametype": "g_gametype"}
MAP_LINE = re.compile(r"(?P<key>\S+): ?(?P<title>.*)")
MAP_TYPES = re.compile(r"wf(?P<kind>[a-z]+)[0-9]+")
RUNNING_MATCH = re.compile(r"[0-9]+:[0-9]{2} / .*")  # "00:15 / 15:00"; else Warmup, Countdown, ...
LATCHED = re.compile(r'^latched: "([^"]*)"', re.MULTILINE)
MAP_LIST, MAP_MODE = "g_maplist", "g_maprotation"
SEPARATORS = re.compile(r"[ ,\r\n]+")
OWN_LIST = re.compile(r"(?P<mode>[0-2]) (?P<maps>[A-Za-z0-9_/ -]*)")
IN_ORDER = "1"
SPECTATOR_SCORE = -9999
ARENA_TYPES = "ca da dm duel ffa headhunt tdm"

VARIABLES: Descriptions = {
    "g_allow_falldamage": ("<0|1>", M("Whether falling hurts")),
    "g_allow_selfdamage": ("<0|1>", M("Whether players hurt themselves with their weapons")),
    "g_allow_teamdamage": ("<0|1>", M("Whether players can hurt their team")),
    "g_gametype": (M("<game type>"), M("Game type; counts from the next map")),
    "g_instagib": ("<0|1>", M("Every hit kills; counts from the next map")),
    "g_maplist": (M('"<map> <map> …"'), M("Order of the maps")),
    "g_maprotation": ("<0|1|2>", M("After a match: same map, next one of the list, a random one")),
    "g_numbots": (M("<number>"), M("Number of bots")),
    "g_scorelimit": (M("<number>"), M("Points that end the match; 0: no limit")),
    "g_timelimit": (M("<minutes>"), M("Time that ends the match; 0: no limit")),
    "g_vote_allowed": ("<0|1>", M("Whether players may start votes")),
    "g_warmup_timelimit": (M("<minutes>"), M("How long the warmup lasts")),
    "password": (M("<password>"), M("Password for joining; empty: none")),
    "rcon_password": (M("<password>"), M("Password for the remote console")),
    "sv_cheats": ("<0|1>", M("Allow cheats")),
    "sv_hostname": (M("<name>"), M("Name of the server")),
    "sv_maxclients": (M("<number>"), M("Places on the server; counts from the next start")),
    "sv_skilllevel": ("<0|1|2>", M("Skill of the bots; counts from the next map")),
}


class WarforkConnection(Quake3Connection):
    port: int = Field(
        default=44400,
        title=M("Port"),
        description=M("The game port; status and RCON use it too."),
        ge=1,
        le=65535,
    )


class WarforkAdapter(QuakeAdapter, IpBanAdapter):
    id = "warfork"
    name = "Warfork"
    connection_schema: ClassVar[type[ConnectionSettings]] = WarforkConnection
    capabilities = IpBanAdapter.capabilities | {Capability.BOTS, Capability.ROTATION}
    rcon_class = WarforkRcon
    rcon_interval_seconds = 0.0  # it answers every command, however close
    game_types: ClassVar[Mapping[str, str]] = {
        "dm": "Deathmatch",
        "ffa": "Free For All",
        "duel": "Duel",
        "tdm": "Team Deathmatch",
        "ca": "Clan Arena",
        "ctf": "Capture the Flag",
        "ctftactics": "CTF Tactics",
        "bomb": "Bomb & Defuse",
        "da": "Duel Arena",
        "headhunt": "Headhunt",
        "race": "Race",
    }
    #: What the maps of the game are made for, by the letters in their names.
    kinds: ClassVar[Mapping[str, str]] = {
        "dm": ARENA_TYPES,
        "ca": ARENA_TYPES,
        "da": ARENA_TYPES,
        "amphi": ARENA_TYPES,
        "ctf": "ctf ctftactics",
        "bomb": "bomb",
        "race": "race",
    }
    unplayable_maps = re.compile(r"wftutorial\d+")
    missing_map = "Couldn't find map"
    ban_command = "addip"
    scan_ports = tuple(range(44400, 44404))
    rotation_storage = RotationStorage.MEMORY
    rotation_takes_next = False
    rotation_hint = M(
        "The server plays its list only with g_maprotation 1, which LANPilot sets together with "
        "the list. Without it the list shown here is empty."
    )
    bot_options = BotOptions(
        modes=(BotMode.FIXED,),
        levels={"0": M("Easy"), "1": M("Medium"), "2": M("Hard")},
        max_count=64,
        hint=M("A new difficulty counts from the next map."),
    )

    async def _ask_status(self, seconds: float) -> StatusResponse:
        return renamed(await super()._ask_status(seconds), KEYS)

    @classmethod
    def _parse_scan(cls, data: bytes) -> StatusResponse:
        return renamed(parse_status_response(data), KEYS)

    async def query(self) -> ServerStatus:
        info = await self._running()
        status = self._server_status(StatusResponse(dict(info)))
        clients = info.get("clients", "")
        count = int(clients) if re.fullmatch(r"[0-9]{1,3}", clients, re.ASCII) else 0
        return dataclasses.replace(status, players=count)

    # --- maps --------------------------------------------------------------------------

    async def _reported_maps(self) -> list[str]:
        matches = (
            MAP_LINE.fullmatch(line) for line in (await self._execute("maplist")).split("\n")
        )
        found = {m["key"]: strip_colors(m["title"]).strip()[:100] for m in matches if m}
        self._titles = {key: title for key, title in found.items() if title}
        return [key for key in found if MAP_NAME.fullmatch(key)]

    def _fits(self, name: str, code: str) -> bool:
        match = MAP_TYPES.fullmatch(name.lower())
        types = self.kinds.get(match["kind"]) if match else None
        return types is None or code in types.split()

    async def list_maps(self) -> Sequence[MapRef]:
        allowed = (await self._running()).get("g_gametypes_available", "").split()
        names = {name for code, name in self.game_types.items() if not allowed or code in allowed}
        return [item for item in await super().list_maps() if item.game_type in names]

    async def restart(self, mode: RestartMode) -> None:
        if mode is RestartMode.SOFT:
            clock = (await self._running()).get("g_match_time", "")
            if RUNNING_MATCH.fullmatch(clock):
                await self._execute("match restart")
                return
        await super().restart(RestartMode.HARD)

    # --- players -----------------------------------------------------------------------

    async def _entries(self) -> list[StatusEntry]:
        return [
            dataclasses.replace(
                entry,
                # A bot sends nothing over the network.
                address="bot" if entry.address == "no-transmit" else entry.address,
                score=None if entry.score == SPECTATOR_SCORE else entry.score,
            )
            for entry in await super()._entries()
        ]

    def _kick_command(self, slot: str, reason: str) -> str:
        return f"kick {slot}"

    # --- limits ------------------------------------------------------------------------

    def _limit_fields(self, code: str) -> dict[str, LimitField]:
        return {
            "g_timelimit": LimitField("timelimit", M("Time limit"), M("minutes")),
            "g_scorelimit": LimitField("scorelimit", M("Score limit")),
        }

    # --- bots --------------------------------------------------------------------------

    async def _value(self, name: str) -> str:
        value = cvar_value(await self._execute(name), name)
        if value is None:
            raise ProtocolError(M("The server did not tell the value of {name}.", name=name))
        return value.strip()

    async def read_bots(self) -> BotSettings:
        count = await self._value("g_numbots")
        answer = await self._execute("sv_skilllevel")
        waiting = LATCHED.search(answer)
        level = waiting[1] if waiting else cvar_value(answer, "sv_skilllevel")
        return BotSettings(
            int(count) if re.fullmatch(r"[0-9]{1,3}", count, re.ASCII) else 0,
            BotMode.FIXED,
            level if level in self.bot_options.levels else None,
            pending=waiting is not None,
        )

    async def set_bots(self, settings: BotSettings) -> None:
        if settings.level not in self.bot_options.levels:
            raise CommandRejectedError(M("These bot settings cannot be sent to the server."))
        await self._execute(f"sv_skilllevel {settings.level}")
        await self._execute(f"g_numbots {settings.count:d}")

    # --- the order of the maps ---------------------------------------------------------

    async def read_rotation(self) -> Rotation:
        mode, value = await self._value(MAP_MODE), await self._value(MAP_LIST)
        names = [name for name in SEPARATORS.split(value) if MAP_NAME.fullmatch(name)]
        source = f"{mode} {' '.join(names)}"
        return await self._order(names if mode == IN_ORDER else [], source)

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        own = OWN_LIST.fullmatch(source)
        if own and own["mode"] != IN_ORDER:
            mode, value = own["mode"], own["maps"]
        else:
            mode, value = IN_ORDER, self._map_list(well_begun([*maps[first:], *maps[:first]]), " ")
        await self._execute(f'{MAP_LIST} "{value}"')
        await self._execute(f"{MAP_MODE} {mode}")

    @staticmethod
    def _is_running(name: str, running: str) -> bool:
        return running.startswith(name)

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        value = self._map_list(well_begun(maps), " ")
        return RotationFile(
            "maplist.cfg",
            f'set {MAP_LIST} "{value}"\nset {MAP_MODE} "{IN_ORDER}"\n',
            M(
                "Put these lines into the configuration of the game type "
                "(basewf/configs/server/gametypes/<game type>.cfg) in place of its own ones: the "
                "server reads it with every map change."
            ),
        )

    # --- console -----------------------------------------------------------------------

    async def list_commands(self) -> CommandList:
        commands = parse_commands(await self._execute("cmdlist"))
        known = [described(name, VARIABLES, variable=True) for name in VARIABLES]
        return CommandList(unique([*commands, *known]), complete=False)

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        return info.get("gamename", "").lower() == "warfork"


def well_begun(maps: Sequence[MapRef]) -> list[MapRef]:
    """The same circle of maps, beginning where no name comes behind one it begins with."""
    for start in range(len(maps)):
        turned = [*maps[start:], *maps[:start]]
        names = [item.key.lower() for item in turned]
        if not any(
            later.startswith(name) and later != name
            for place, name in enumerate(names)
            for later in names[place + 1 :]
        ):
            return turned
    return list(maps)
