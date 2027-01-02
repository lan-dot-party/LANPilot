"""What all adapters of GoldSrc and Source games share: the status query, the LAN scan, map
name checks, ``stats``, and player control over RCON."""

from __future__ import annotations

import asyncio
import ipaddress
import re
from collections.abc import Mapping, Sequence
from ipaddress import IPv4Network
from typing import ClassVar

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    BotMode,
    BotOptions,
    BotSettings,
    CommandRejectedError,
    DiscoveredServer,
    LimitField,
    Limits,
    MapRef,
    Player,
    ProtocolError,
    ServerStatus,
)
from lanpilot.core.transports import a2s
from lanpilot.core.transports.a2s import ServerInfo, parse_info, query_info
from lanpilot.i18n import M

# Map names as they occur in practice. Everything that goes into a console command is
# checked against this, so a crafted name cannot carry a second command.
MAP_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
QUERY_TIMEOUT_SECONDS = 3.0
# "stats" needs RCON and shows up in the server's log, so it is not asked with every poll.
STATS_INTERVAL_SECONDS = 60.0
MAX_NAME_LENGTH = 100
# What a kick message may contain: it becomes part of a console command.
UNSAFE_IN_MESSAGE = re.compile(r"[^A-Za-z0-9 .,!?()_-]")
MAX_MESSAGE_LENGTH = 64
USER_ID = re.compile(r"[0-9]{1,9}")


async def query_status(host: str, port: int, query: bytes = a2s.QUERY) -> ServerStatus:
    """Status from the server query (A2S_INFO), which needs no password.

    A wrong remote-control password therefore never makes a server look offline.
    """
    return status_of(await query_info(host, port, QUERY_TIMEOUT_SECONDS, query))


def status_of(info: ServerInfo) -> ServerStatus:
    return ServerStatus(
        name=info.name[:MAX_NAME_LENGTH],
        players=info.players,
        max_players=info.max_players,
        map=MapRef(info.map) if MAP_NAME.fullmatch(info.map) else None,
        password_protected=info.password,
    )


# Discovery: A2S_INFO broadcast to the usual query ports. Servers answer with a challenge
# (or, over loopback, the info right away); the info is then asked from each of them. Servers from
# before Steam know only "details" and answer it with the info; nothing newer that was tried does.
QUERY_PORTS = (*range(27015, 27021), *range(26900, 26906))
A2S_INFO = b"\xff\xff\xff\xffTSource Engine Query\x00"
OLD_ANSWER = b"\xff\xff\xff\xffm"
A2S_ANSWERS = (b"\xff\xff\xff\xffA", b"\xff\xff\xff\xffI", OLD_ANSWER)
# The last network protocol before Steam; Counter-Strike 1.6 began with 47.
WON_PROTOCOL = 46
WON_GAMES = {"cstrike": "cs15", "valve": "hlwon"}
# GoldSrc games by app id and by game folder (the old GoldSrc answer names no app id).
GOLDSRC_GAMES = {
    10: ("cstrike", "cs16"),
    20: ("tfc", "tfc"),
    30: ("dod", "dod"),
    40: ("dmc", "dmc"),
    50: ("gearbox", "opfor"),
    60: ("ricochet", "ricochet"),
    70: ("valve", "hldm"),
    80: ("czero", "czero"),
}
# Mods by game folder. They answer with Half-Life's app id, or with 0 where they have an app id of
# their own, which is too long for the answer (Sven Co-op, Base Defense).
GOLDSRC_MODS = {
    "action": "ahl",
    "bdef": "bdef",
    "brainbread": "brainbread",
    "ns": "ns",
    "svencoop": "svencoop",
    "ts": "ts",
    "vs": "vs",
}
GOLDSRC_FOLDERS = dict(GOLDSRC_GAMES.values()) | GOLDSRC_MODS
APPS_OF_MODS = (0, 70)
# Source games by app id. CS2 kept CS:GO's app id (730) and is told apart by version.
SOURCE_GAMES = {
    240: "css",
    300: "dods",
    320: "hl2dm",
    360: "hldms",
    440: "tf2",
    500: "l4d",
    550: "l4d2",
    4000: "gmod",
    17500: "zps",
    17570: "pvkii",
    17580: "dystopia",
    17740: "empires",
}
# Source games whose app id is too long for the answer, by game folder. The answer then says 0, or
# the last 16 bits of it (Military Conflict: Vietnam).
SOURCE_FOLDERS = {
    "ahl2": "actionsource",
    "bms": "blackmesa",
    "brainbread2": "brainbread2",
    "cure": "cure",
    "doi": "doi",
    "fof": "fof",
    "insurgency": "insurgency",
    "iosoccer": "iosoccer",
    "jbep3": "jbep3",
    "nmrih": "nmrih",
    "sfclassic": "sfclassic",
    "tf2classified": "tf2c",
    "vietnam": "mcv",
    "zombie_master_reborn": "zmr",
}
APPS_BY_FOLDER = (0, 1012110 & 0xFFFF)
APP_CSGO = 730
FIRST_CS2_VERSION = (1, 39)  # CS:GO ended with 1.38.x
_scans: dict[tuple[tuple[IPv4Network, ...], float], asyncio.Task[list[DiscoveredServer]]] = {}


def classify(info: ServerInfo) -> str | None:
    """The adapter id for a server's A2S_INFO answer, ``None`` for other games."""
    folder = info.folder.lower()
    if info.app_id is None:
        if info.protocol is not None and info.protocol <= WON_PROTOCOL:
            return WON_GAMES.get(folder)
        return GOLDSRC_FOLDERS.get(folder)
    if info.app_id in APPS_OF_MODS and folder in GOLDSRC_MODS:
        return GOLDSRC_MODS[folder]
    if info.app_id in APPS_BY_FOLDER:
        return SOURCE_FOLDERS.get(folder)
    if info.app_id in GOLDSRC_GAMES:
        expected_folder, adapter_id = GOLDSRC_GAMES[info.app_id]
        return adapter_id if folder == expected_folder else None
    if info.app_id in SOURCE_GAMES:
        return SOURCE_GAMES[info.app_id]
    if info.app_id != APP_CSGO:
        return None
    if info.game == "Counter-Strike 2":
        return "cs2"
    version = re.match(r"(\d{1,3})\.(\d{1,3})", info.version)
    if version and (int(version[1]), int(version[2])) >= FIRST_CS2_VERSION:
        return "cs2"
    return "csgo"


async def find_servers(networks: Sequence[IPv4Network], wait: float) -> list[DiscoveredServer]:
    """Servers of every GoldSrc and Source game LANPilot knows. The adapters of one scan
    ask together, so they share one broadcast."""
    key = (tuple(networks), wait)
    task = _scans.get(key)
    if task is None:
        task = asyncio.ensure_future(_find_servers(networks, wait))
        _scans[key] = task
        task.add_done_callback(lambda _: _scans.pop(key, None))
    return await asyncio.shield(task)


async def _find_servers(networks: Sequence[IPv4Network], wait: float) -> list[DiscoveredServer]:
    queries = [(query, port) for port in QUERY_PORTS for query in (A2S_INFO, a2s.DETAILS_QUERY)]
    replies = await discovery.broadcast(networks, queries, wait)
    senders: dict[tuple[str, int], bytes] = {}
    for reply in replies:
        if reply.data.startswith(A2S_ANSWERS):
            senders[reply.host, reply.port] = reply.data

    async def detail(host: str, port: int, answer: bytes) -> DiscoveredServer | None:
        info = parse_info(answer) if answer.startswith(OLD_ANSWER) else None
        if info is None or info.protocol is None or info.protocol > WON_PROTOCOL:
            info = await query_info(host, port, QUERY_TIMEOUT_SECONDS)
        adapter_id = classify(info)
        if adapter_id is None:
            return None
        return DiscoveredServer(adapter_id, host, port, name=discovery.clean_text(info.name))

    return await discovery.gather_found(
        detail(*sender, answer) for sender, answer in senders.items()
    )


class DiscoverValve:
    """``discover()`` for a GoldSrc or Source adapter: its own share of :func:`find_servers`."""

    id: ClassVar[str]

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        return [item for item in await find_servers(networks, wait) if item.adapter_id == cls.id]


def parse_stats(answer: str) -> dict[str, float]:
    """CPU load and server frame rate from the answer to ``stats``."""
    lines = [line.split() for line in answer.splitlines() if line.strip()]
    if len(lines) < 2:
        return {}
    values = dict(zip((column.lower() for column in lines[0]), lines[1], strict=False))
    load: dict[str, float] = {}
    for column in ("cpu", "fps"):
        try:
            load[column] = float(values[column])
        except (KeyError, ValueError):
            continue
    return load


def safe_message(text: str) -> str:
    """A kick message reduced to characters that cannot change the command."""
    return " ".join(UNSAFE_IN_MESSAGE.sub("", text).split())[:MAX_MESSAGE_LENGTH]


def ip_of(address: str | None) -> str | None:
    """The IPv4 address in "10.0.0.5:27005"; ``None`` for bots, "loopback" and the like."""
    host, _, _ = (address or "").rpartition(":")
    try:
        return str(ipaddress.IPv4Address(host))
    except ValueError:
        return None


class RconCommands:
    """What the mixins below need from the engine's adapter."""

    async def _execute(self, command: str) -> str:
        raise NotImplementedError


class RconPlayers(RconCommands):
    """Players from ``status``, kick by user id."""

    def _parse_status(self, answer: str) -> list[tuple[Player, str | None]]:
        """Players and their IP addresses from the answer to ``status``."""
        raise NotImplementedError

    def _kick_command(self, user_id: str, message: str) -> str:
        raise NotImplementedError

    async def list_players(self) -> Sequence[Player]:
        return [player for player, _ in self._parse_status(await self._execute("status"))]

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._execute(self._kick_command(_user_id(player), safe_message(reason)))


class RconPlayerControl(RconPlayers):
    """Also a ban by IP address (``addip``, then the kick, then ``writeip`` so the ban survives
    a restart; server.cfg usually runs listip.cfg).

    A ban by Steam ID would not work at a LAN party: servers with ``sv_lan 1`` give every
    player the same ID (STEAM_ID_LAN).
    """

    async def ban(self, player: Player, reason: str = "") -> None:
        user_id = _user_id(player)
        entries = self._parse_status(await self._execute("status"))
        addresses = [ip for entry, ip in entries if entry.id == user_id]
        if len(addresses) > 1:
            # A forged status line can repeat another player's id with an address of its
            # choice; banning the first match could then hit someone else.
            raise CommandRejectedError(
                M("The server reported this player more than once, so it cannot ban it.")
            )
        address = addresses[0] if addresses else None
        if address is None:
            raise CommandRejectedError(
                M("The server did not report this player's IP address, so it cannot ban it.")
            )
        await self._execute(f"addip 0 {address}")
        await self._execute(self._kick_command(user_id, safe_message(reason)))
        await self._execute("writeip")


# Limits of a match: the key of a field is the console variable behind it.
TIME_LIMIT = LimitField("mp_timelimit", M("Time limit"), M("minutes"))
FRAG_LIMIT = LimitField("mp_fraglimit", M("Frag limit"))
ROUND_LIMIT = LimitField("mp_maxrounds", M("Rounds per match"))
WIN_LIMIT = LimitField("mp_winlimit", M("Rounds to win"))
WHOLE_NUMBER = re.compile(r"([0-9]{1,6})(?:\.0*)?")


class RconLimits(RconCommands):
    """Limits that are console variables. They count at once, also for the match that runs."""

    limit_fields: ClassVar[tuple[LimitField, ...]] = (TIME_LIMIT,)

    async def _game_type(self) -> str:
        """The name of the game type that runs; "" for a game without."""
        return ""

    def _fields(self, game_type: str) -> tuple[LimitField, ...]:
        return self.limit_fields

    async def read_limits(self) -> Limits:
        game_type = await self._game_type()
        fields = self._fields(game_type)
        values: dict[str, int | None] = {}
        for field in fields:
            answer = variable_value(await self._execute(field.key), field.key)
            if answer is None:
                raise ProtocolError(
                    M("The server did not tell the value of {name}.", name=field.key)
                )
            number = WHOLE_NUMBER.fullmatch(answer.strip())
            values[field.key] = int(number[1]) if number else None
        return Limits(game_type, fields, values)

    async def set_limits(self, values: Mapping[str, int]) -> None:
        known = {field.key for field in self._fields(await self._game_type())}
        if not values.keys() <= known:
            raise CommandRejectedError(M("These limits cannot be sent to the server."))
        for name, value in values.items():
            await self._execute(f"{name} {value:d}")


def mapcycle_maps(text: str) -> list[str]:
    """The maps of a ``mapcycle.txt``: the first word of every line. Comments start with ``//``;
    what follows the map's name are settings for it."""
    names = []
    for line in text.splitlines():
        words = line.partition("//")[0].split()
        name = words[0].strip('"') if words else ""
        if MAP_NAME.fullmatch(name):
            names.append(name)
    return names


def checked_names(maps: Sequence[MapRef]) -> list[str]:
    if not all(MAP_NAME.fullmatch(item.key) for item in maps):
        raise CommandRejectedError(M("This map name cannot be sent to the server."))
    return [item.key for item in maps]


class RconChat(RconCommands):
    """``say``: the message appears in the chat as one of the console."""

    chat_max_length: ClassVar[int] = 120

    def _chat_text(self, message: str) -> str:
        return message

    async def say(self, message: str) -> None:
        await self._execute(f"say {self._chat_text(message)}")


def one_command(text: str) -> str:
    """``text`` for an engine whose console ends a command at ``;`` and ignores what follows
    ``//``. An address keeps its meaning without the scheme."""
    text = re.sub(r"\bhttps?://", "", text, flags=re.IGNORECASE)
    return re.sub(r"/{2,}", "/", text.replace(";", ","))


# Single-player chapters, demos and test maps that come with the games.
CAMPAIGN_MAPS = (
    r"[ct][0-9]a[0-9][a-z0-9]{0,2}|hldemo[0-9]|of[0-9]a[0-9][a-z]?|ofboot[0-9]"
    r"|test_.*|background[0-9]+|training[0-9]*|itemtest|tr_.*|gd_.*|lobby_.*"
)
# Half-Life's own deathmatch maps: the mods list them too, but have no starting places there.
HALFLIFE_MAPS = (
    "boot_camp|bounce|contamination|crossfire|datacore|disposal|doublecross|frenzy|gasworks"
    "|lambda_bunker|pool_party|rapidcore|rocket_frenzy|rustmill|snark_pit|stalkyard|subtransit"
    "|undertow|xen_dm"
)
UNPLAYABLE = re.compile(CAMPAIGN_MAPS, re.IGNORECASE)
UNPLAYABLE_IN_MODS = re.compile(f"{CAMPAIGN_MAPS}|{HALFLIFE_MAPS}", re.IGNORECASE)


# Difficulty of the bots in Counter-Strike and Team Fortress 2, by the variable's value.
BOT_LEVELS = {"0": M("Easy"), "1": M("Normal"), "2": M("Hard"), "3": M("Expert")}
BOT_HINT = M("The game's bots wait until a person joins (bot_join_after_player).")
ADAPTING_BOTS_HINT = M(
    "The game's bots wait until a person joins (bot_join_after_player). With a difficulty set "
    "here, the game no longer adapts them to the players after every round "
    "(sv_auto_adjust_bot_difficulty)."
)
ADAPT = "sv_auto_adjust_bot_difficulty"
QUOTA_MODES = {BotMode.FILL: "fill", BotMode.FIXED: "normal"}


def quota_options(
    hint: str, modes: tuple[BotMode, ...] = (BotMode.FILL, BotMode.FIXED)
) -> BotOptions:
    return BotOptions(modes=modes, levels=BOT_LEVELS, max_count=64, hint=hint)


def variable_value(answer: str, name: str) -> str | None:
    """The value of a console variable from the console's answer to its name:
    ``"name" = "value" ( def. "0" )`` (Source), ``name = value`` (CS2) or
    ``"name" is "value"`` (GoldSrc)."""
    match = re.search(
        rf'^\s*"?{re.escape(name)}"?\s+(?:=|is)\s+(?:"([^"\r\n]*)"|([^\s"]+))', answer, re.MULTILINE
    )
    if match is None:
        return None
    return match[1] if match[1] is not None else match[2]


class RconBots(RconCommands):
    """Bots of the Counter-Strike games and Team Fortress 2, over RCON.

    ``bot_quota`` is their number, ``bot_quota_mode`` how it is meant, ``bot_difficulty`` the
    skill of bots that join from now on. For a new difficulty LANPilot therefore removes the
    bots that play; the quota, which that sets to 0, brings new ones. The game keeps other
    modes than the two LANPilot offers (``match``, CS:GO's ``competitive``) until an operator
    sets another one.
    """

    bot_options: ClassVar[BotOptions | None] = quota_options(BOT_HINT)
    bot_prefix: ClassVar[str] = "bot_"
    #: Removes every bot.
    bot_kick_command: ClassVar[str] = "bot_kick"
    #: Whether the game has ``bot_quota_mode``; without it the quota is a number of bots.
    bot_quota_modes: ClassVar[bool] = True
    #: Whether the game changes the difficulty of single bots after every round, depending on
    #: how the people do. A chosen difficulty then only holds with that switched off.
    bots_adapt: ClassVar[bool] = False

    async def _variable(self, name: str) -> str:
        value = variable_value(await self._execute(name), name)
        if value is None:
            raise ProtocolError(M("The server did not tell the value of {name}.", name=name))
        return value

    async def _bot_variable(self, name: str) -> str:
        return await self._variable(self.bot_prefix + name)

    async def read_bots(self) -> BotSettings:
        quota = await self._bot_variable("quota")
        mode: BotMode | None = BotMode.FIXED
        if self.bot_quota_modes:
            running = (await self._bot_variable("quota_mode")).lower()
            mode = next((mode for mode, value in QUOTA_MODES.items() if value == running), None)
        level: str | None = await self._bot_variable("difficulty")
        if self.bots_adapt and (await self._variable(ADAPT)).lower() not in ("0", "false"):
            level = None  # only where the bots start from
        return BotSettings(
            count=int(quota) if re.fullmatch(r"[0-9]{1,3}", quota) else 0,
            mode=mode,
            level=level if level in BOT_LEVELS else None,
        )

    async def _remove_bots(self) -> None:
        await self._execute(self.bot_kick_command)

    async def set_bots(self, settings: BotSettings) -> None:
        if settings.mode is None or settings.level not in BOT_LEVELS:
            raise CommandRejectedError(M("These bot settings cannot be sent to the server."))
        # Unknown while the game adapts it: then the bots that play may have any difficulty.
        if (await self.read_bots()).level != settings.level:
            await self._execute(f"{self.bot_prefix}difficulty {settings.level}")
            await self._remove_bots()
        if self.bots_adapt:
            await self._execute(f"{ADAPT} 0")
        if self.bot_quota_modes:
            await self._execute(f"{self.bot_prefix}quota_mode {QUOTA_MODES[settings.mode]}")
        await self._execute(f"{self.bot_prefix}quota {settings.count:d}")


def _user_id(player: Player) -> str:
    if not USER_ID.fullmatch(player.id):
        raise CommandRejectedError(M("This player cannot be named in a command."))
    return player.id
