"""Xonotic (0.8.6) on the DarkPlaces engine.

What differs from Quake 3 (facts: docs/games/quake.md, "Xonotic"):

* The password never travels: every command is signed for a challenge (transports/quake.py).
* An empty server stands still (``sv_autopause``). ``changelevel`` loads a map at once all the same,
  while the game's own ``gotomap`` waits for a scoreboard that never ends there. ``map`` with a name
  that does not exist ends the running game for good, so LANPilot does not use it.
* Limits come from the map. A setting ``..._override`` replaces them, in every game type and only
  from the next map on. LANPilot sets both, the running limit and the one that stays, and changes
  the latter together with the game type.
* The next map is chosen by a vote unless ``g_maplist_votable`` is 0, and the list is mixed unless
  ``g_maplist_shuffle`` is 0. LANPilot sets both together with a list and puts the server's own
  values back when it gets its own list again.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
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
    ConsoleCommand,
    LimitField,
    MapRef,
    Player,
    ProtocolError,
    Rotation,
    RotationFile,
    RotationStorage,
    ServerUnreachableError,
)
from lanpilot.core.adapters.base import answer_lines
from lanpilot.core.transports.quake import DarkPlacesRcon
from lanpilot.core.transports.quake3 import StatusPlayer, StatusResponse, parse_status_response
from lanpilot.games.quake.common import QuakeAdapter, renamed
from lanpilot.games.quake3.commands import parse_commands
from lanpilot.games.quake3.common import (
    MAP_NAME,
    MAX_NAME_LENGTH,
    QUERY_TIMEOUT_SECONDS,
    IpBanAdapter,
    Quake3Connection,
    StatusEntry,
    ip_of,
    safe_message,
)
from lanpilot.i18n import M

KEYS = {"hostname": "sv_hostname"}
COLORS = re.compile(r"\^(?:x[0-9A-Fa-f]{3}|[0-9]|(\^))")
MAP_LINE = re.compile(r" *(?P<key>\S+) \([^)]*\) (?P<title>.*)")
# "10.0.0.5:51234   0   12  0:01:13   7  #1   Ann B"
CLIENT = re.compile(
    r"(?P<address>\S+) +\d+ +(?P<ping>-?\d+) +\d+:\d\d:\d\d +(?P<frags>-?\d+) +#(?P<slot>\d+) +"
    r"(?P<name>.*)"
)
SPECTATOR_FRAGS = -666
STATUS_WINDOW_SECONDS, STATUS_ATTEMPTS = 1.05, 3
# Settings of the player's own computer, which the server's console lists as well.
CLIENT_SETTING = re.compile(
    r"(?:_|camera_|chase_|cl_|con_|crosshair|gl_|hud_|joy|menu_|notification_|r_|scoreboard_|snd_"
    r"|v_|vid_).*"
)
VARIABLE = re.compile(r'^(?P<name>[A-Za-z_]\w*) is "(?P<value>.*)" \["[^\n]*"\] ?(?P<text>.*)$')
MAP_LIST, MAP_PLACE = "g_maplist", "g_maplist_index"
# What decides about the next map besides the list, and what makes the list count.
CHOICE = {"g_maplist_votable": "0", "g_maplist_shuffle": "0", "g_maplist_selectrandom": "0"}
OWN_LIST = re.compile(r"(?P<choice>[0-9.]{1,5} [0-9.]{1,5} [0-9.]{1,5}) (?P<maps>[A-Za-z0-9_ -]*)")
BAN_SECONDS = 86400

TIME_LIMIT = LimitField("timelimit", M("Time limit"), M("minutes"))
POINT_LIMIT = LimitField("pointlimit", M("Point limit"))
FRAG_LIMIT = LimitField("pointlimit", M("Frag limit"))
CAPTURE_LIMIT = LimitField("pointlimit", M("Capture limit"))
ROUND_WIN_LIMIT = LimitField("pointlimit", M("Rounds to win"))
# What the points of a game type are called; the others have no limit but the time.
POINTS: Mapping[str, LimitField] = {
    "dm": FRAG_LIMIT,
    "duel": FRAG_LIMIT,
    "tdm": POINT_LIMIT,
    "ca": ROUND_WIN_LIMIT,
    "ft": ROUND_WIN_LIMIT,
    "ctf": CAPTURE_LIMIT,
    "kh": POINT_LIMIT,
    "ka": POINT_LIMIT,
    "dom": POINT_LIMIT,
}
# Key of a limit -> the setting the running match goes by; the one for the next maps has "_override"
# behind its name. In spite of its name "fraglimit" counts the points of every game type.
LIMITS = {TIME_LIMIT.key: "timelimit", POINT_LIMIT.key: "fraglimit"}
FROM_MAP = "-1"


def plain(text: str) -> str:
    """Without the colour codes ``^1`` and ``^xF80``; ``^^`` is the character itself."""
    return COLORS.sub(lambda match: match[1] or "", text)


class XonoticConnection(Quake3Connection):
    port: int = Field(
        default=26000,
        title=M("Port"),
        description=M("The game port; status and RCON use it too."),
        ge=1,
        le=65535,
    )


class XonoticAdapter(QuakeAdapter, IpBanAdapter):
    id = "xonotic"
    name = "Xonotic"
    connection_schema: ClassVar[type[ConnectionSettings]] = XonoticConnection
    capabilities = IpBanAdapter.capabilities | {Capability.BOTS, Capability.ROTATION}
    rcon_class = DarkPlacesRcon
    rcon_interval_seconds = 0.0  # it answers every command, however close
    game_types: ClassVar[Mapping[str, str]] = {
        "dm": "Deathmatch",
        "duel": "Duel",
        "tdm": "Team Deathmatch",
        "ca": "Clan Arena",
        "ft": "Freeze Tag",
        "ctf": "Capture the Flag",
        "kh": "Key Hunt",
        "ka": "Keepaway",
        "lms": "Last Man Standing",
        "dom": "Domination",
        "ons": "Onslaught",
        "as": "Assault",
        "nb": "Nexball",
        "rc": "Race",
        "cts": "Race CTS",
    }
    # From the maps' own .mapinfo files; the game refuses other combinations.
    map_game_types: ClassVar[Mapping[str, str]] = {
        "afterslime": "dm tdm ca ft kh ka lms dom",
        "atelier": "dm tdm ca ft kh ka lms dom",
        "boil": "dm duel tdm ca ft kh ka lms",
        "bromine": "dm tdm ca ft kh ka lms dom",
        "catharsis": "ctf",
        "courtfun": "ctf ons nb rc cts",
        "dance": "ca ft ctf kh",
        "darkzone": "dm duel tdm ca ft kh ka lms",
        "erbium": "dm duel tdm ca ft kh ka lms dom",
        "finalrage": "dm duel tdm ca ft kh ka lms dom",
        "fuse": "dm duel tdm ca ft kh ka lms",
        "geoplanetary": "ctf dom",
        "glowplant": "dm tdm ca ft kh ka lms dom",
        "go": "ctf",
        "implosion": "dm tdm ca ft ctf kh ka lms dom",
        "leave_em_behind": "rc cts",
        "nexballarena": "nb",
        "opium": "dm tdm ca ft kh ka lms dom",
        "runningman": "dm duel ka lms",
        "runningmanctf": "tdm ca ft ctf kh dom ons",
        "silentsiege": "dm duel tdm ca ft kh ka lms dom",
        "solarium": "dm duel tdm ca ft kh ka lms",
        "space-elevator": "ctf",
        "stormkeep": "dm duel tdm ca ft kh ka lms dom rc",
        "techassault": "as",
        "trident": "dm tdm ca ft kh ka lms",
        "vorix": "ctf",
        "warfare": "dm duel tdm ca ft kh ka lms",
        "xoylent": "dm duel tdm ca ft ka lms",
    }
    unplayable_maps = re.compile(r"_.*")  # "_hudsetup"
    missing_map = "no map file named"
    soft_restart = "sv_cmd resetmatch"
    scan_ports = tuple(range(26000, 26004))
    rotation_storage = RotationStorage.MEMORY
    rotation_takes_next = False
    rotation_hint = M(
        "LANPilot switches off the vote on the next map and the mixing of the list "
        "(g_maplist_votable, g_maplist_shuffle). Maps that do not fit the running game type are "
        "passed over."
    )
    bot_options = BotOptions(
        modes=(BotMode.FIXED,),
        levels={  # the names of the game's own menu
            "0": "Botlike",
            "1": "Beginner",
            "2": "You will win",
            "3": "You can win",
            "4": "You might win",
            "5": "Advanced",
            "6": "Expert",
            "7": "Pro",
            "8": "Assassin",
            "9": "Unhuman",
            "10": "Godlike",
        },
        max_count=64,
        hint=M("The bots join when the first player is there (bot_join_empty 0)."),
    )

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        self._kept_limits: dict[str, dict[str, int]] = {}  # game type code -> set by operators

    async def _status(self) -> StatusResponse:
        # The server answers one status query per second and address, whichever program asks, and
        # drops the others without a word.
        for _ in range(STATUS_ATTEMPTS - 1):
            try:
                return await self._ask_status(STATUS_WINDOW_SECONDS)
            except ServerUnreachableError:
                continue
        return await self._ask_status(QUERY_TIMEOUT_SECONDS)

    async def _ask_status(self, seconds: float) -> StatusResponse:
        return self._normal(await super()._ask_status(seconds))

    @classmethod
    def _parse_scan(cls, data: bytes) -> StatusResponse:
        return cls._normal(parse_status_response(data))

    @staticmethod
    def _normal(status: StatusResponse) -> StatusResponse:
        status = renamed(status, KEYS)
        status.info["sv_hostname"] = plain(status.info.get("sv_hostname", ""))
        # "ctf:0.8.6:P0:S8:...": game type, version, changed settings, free places, ...
        status.info["g_gametype"] = status.info.get("qcstatus", "").partition(":")[0].lower()
        players: list[StatusPlayer] = [p for p in status.players if p.score != SPECTATOR_FRAGS]
        return StatusResponse(status.info, players)

    # --- maps --------------------------------------------------------------------------

    async def _reported_maps(self) -> list[str]:
        lines = plain(await self._execute("maps")).split("\n")
        found = {m["key"]: m["title"].strip()[:100] for m in map(MAP_LINE.fullmatch, lines) if m}
        self._titles = {key: title for key, title in found.items() if title}
        return [key for key in found if MAP_NAME.fullmatch(key)]

    async def _choose_game_type(self, code: str) -> None:
        await self._execute(f"sv_cmd gametype {code}")
        if not self._kept_limits:
            return  # no operator has set any
        for key, name in LIMITS.items():
            value = self._kept_limits.get(code, {}).get(key, FROM_MAP)
            await self._execute(f"set {name}_override {value}")

    async def _load(self, name: str) -> None:
        self._check_loaded(await self._execute(f"changelevel {name}", loads_level=True), name)

    # --- players -----------------------------------------------------------------------

    async def _entries(self) -> list[StatusEntry]:
        rows = []
        for line in answer_lines(await self._execute("status 1")):
            match = CLIENT.fullmatch(plain(line))  # every row begins with a colour
            if match is None:
                continue
            address = match["address"]
            rows.append(
                StatusEntry(
                    slot=match["slot"],
                    name=match["name"].strip()[:MAX_NAME_LENGTH],
                    score=int(match["frags"]),
                    ping=int(match["ping"]),
                    address="bot" if address == "botclient" else address,
                )
            )
        return rows

    def _player(self, entry: StatusEntry) -> Player:
        player = super()._player(entry)
        if entry.score != SPECTATOR_FRAGS:
            return player
        return Player(player.id, player.name, None, player.ping, can_ban=player.can_ban)

    def _kick_command(self, slot: str, reason: str) -> str:
        return f"kick # {slot} {safe_message(reason)}".rstrip()

    async def ban(self, player: Player, reason: str = "") -> None:
        entry = await self._still_there(player)
        address = ip_of(entry.address)
        if address is None:
            raise CommandRejectedError(
                M("The server did not report this player's IP address, so it cannot ban it.")
            )
        message = safe_message(reason) or "banned"
        await self._execute(f"sv_cmd ban {address} {BAN_SECONDS} {message}")
        await self._execute(self._kick_command(entry.slot, reason))

    # --- settings ----------------------------------------------------------------------

    async def _values(self, *names: str) -> dict[str, str]:
        """Settings by name. Asked for with ``cvarlist``, because some names, ``timelimit`` for
        one, are commands as well."""
        values: dict[str, str] = {}
        for name in names:
            for line in (await self._execute(f"cvarlist {name}")).split("\n"):
                match = VARIABLE.match(line)
                if match and match["name"] == name:
                    values[name] = match["value"]
            if name not in values:
                raise ProtocolError(M("The server did not tell the value of {name}.", name=name))
        return values

    # --- limits ------------------------------------------------------------------------

    def _limit_fields(self, code: str) -> dict[str, LimitField]:
        fields = {"timelimit": TIME_LIMIT}
        if code in POINTS:
            fields["fraglimit"] = POINTS[code]
        return fields

    async def _limit_values(
        self, cvars: Iterable[str], info: Mapping[str, str]
    ) -> dict[str, str | None]:
        return dict(await self._values(*cvars))

    async def set_limits(self, values: Mapping[str, int]) -> None:
        fields = self._fields((await self._running()).get("g_gametype", ""))
        if not values.keys() <= {field.key for field in fields.values()}:
            raise CommandRejectedError(M("These limits cannot be sent to the server."))
        for key, value in values.items():
            await self._execute(f"set {LIMITS[key]} {value:d}")
            await self._execute(f"set {LIMITS[key]}_override {value:d}")

    def keep_limits(self, kept: Mapping[str, Mapping[str, int]]) -> None:
        codes = {name: code for code, name in self.game_types.items()}
        self._kept_limits = {
            codes[name]: dict(values) for name, values in kept.items() if name in codes
        }

    # --- bots --------------------------------------------------------------------------

    async def read_bots(self) -> BotSettings:
        values = await self._values("bot_number", "skill")
        count = re.fullmatch(r"[0-9]{1,3}", values["bot_number"], re.ASCII)
        level = values["skill"] if values["skill"] in self.bot_options.levels else None
        return BotSettings(int(count[0]) if count else 0, BotMode.FIXED, level)

    async def set_bots(self, settings: BotSettings) -> None:
        if settings.level not in self.bot_options.levels:
            raise CommandRejectedError(M("These bot settings cannot be sent to the server."))
        await self._execute(f"set skill {settings.level}")
        await self._execute(f"set bot_number {settings.count:d}")

    # --- the order of the maps ---------------------------------------------------------

    async def read_rotation(self) -> Rotation:
        values = await self._values(MAP_LIST, MAP_PLACE, *CHOICE)
        names = [name for name in values[MAP_LIST].split() if MAP_NAME.fullmatch(name)]
        choice = [values[name] for name in CHOICE]
        source = f"{' '.join(choice)} {' '.join(names)}"
        if choice != list(CHOICE.values()):  # by vote or by chance: there is no order
            return Rotation("", (), None, source)
        rotation = await self._order(names, source)
        running = (await self._running()).get("mapname", "").lower()
        place = re.fullmatch(r"[0-9]{1,4}", values[MAP_PLACE], re.ASCII)
        if names and place and running not in [name.lower() for name in names]:
            # The game goes on from the place it was at.
            following = MapRef(names[(int(place[0]) + 1) % len(names)])
            return Rotation("", rotation.maps, following, source)
        return rotation

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        own = OWN_LIST.fullmatch(source)
        if own and own["choice"].split() != list(CHOICE.values()):
            choice, value = own["choice"].split(), own["maps"]
        else:
            choice, value = list(CHOICE.values()), self._map_list(maps, " ")
        await self._execute(f'set {MAP_LIST} "{value}"')
        # The place counts only while a map runs that is not in the list.
        await self._execute(f"set {MAP_PLACE} {(first or len(maps)) - 1 if maps else 0:d}")
        for name, setting in zip(CHOICE, choice, strict=True):
            await self._execute(f"set {name} {setting}")

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        lines = [f'{MAP_LIST} "{self._map_list(maps, " ")}"']
        lines += [f"{name} {value}" for name, value in CHOICE.items()]
        return RotationFile(
            "maplist.cfg",
            "\n".join(lines) + "\n",
            M("Put these lines into server.cfg in the data folder of the server."),
        )

    # --- console -----------------------------------------------------------------------

    async def list_commands(self) -> CommandList:
        commands = parse_commands(await self._execute("cmdlist"))
        found = {item.name.lower(): item for item in commands}
        for line in (await self._execute("cvarlist")).split("\n"):
            match = VARIABLE.match(line)
            if match and not CLIENT_SETTING.fullmatch(match["name"]):
                text = "" if match["text"] == "custom cvar" else plain(match["text"])
                item = ConsoleCommand(match["name"], "", text, variable=True)
                found.setdefault(item.name.lower(), item)
        return CommandList(list(found.values()))

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        return info.get("gamename", "").lower() == "xonotic"
