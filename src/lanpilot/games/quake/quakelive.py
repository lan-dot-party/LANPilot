"""Quake Live (the dedicated server of 2016).

The console is Quake 3's, but it is reached by ZeroMQ (transports/quakelive.py), and the status
comes from Steam's query on the game port. What else differs (facts: docs/games/quake.md, "Quake
Live"):

* A map is loaded together with a *factory*, a game type with its rules: ``map campgrounds duel``.
  Each brings limits of its own, which every map change sets again.
* After a match the players vote between three maps from the server's map pool, a file. Without a
  vote the game takes one of the three. ``nextmap`` is written over, so there is no rotation.
* The server cannot ban over the remote console; admins do that in the game.
* Bots come only after ``bot_enable 1`` and a map change.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from ipaddress import IPv4Network
from typing import ClassVar

from pydantic import Field, SecretStr

from lanpilot.core import catalog, discovery
from lanpilot.core.adapters import (
    BotMode,
    BotOptions,
    BotSettings,
    Capability,
    CommandRejectedError,
    ConnectionSettings,
    DiscoveredServer,
    LimitField,
    MapRef,
    ProtocolError,
    RestartMode,
    ServerStatus,
    ServerUnreachableError,
)
from lanpilot.core.transports import a2s
from lanpilot.core.transports.quake3 import Quake3Rcon, StatusResponse, strip_colors
from lanpilot.core.transports.quakelive import QuakeLiveRcon
from lanpilot.games.quake3.common import (
    GAME_TYPE_KEY,
    MAP_NAME,
    MAX_NAME_LENGTH,
    QUERY_TIMEOUT_SECONDS,
    Quake3Connection,
    Quake3FamilyAdapter,
    cvar_value,
    directory_maps,
)
from lanpilot.i18n import M


def _names(text: str) -> frozenset[str]:
    return frozenset(text.split())


FLAG_TYPES = frozenset({"ctf", "oneflag", "har", "ad", "ictf"})
UNFIT = frozenset(  # flag maps without what these two need; the server refuses them
    {
        ("cursed", "har"),
        ("electrocution", "oneflag"),
        ("eyetoeye", "oneflag"),
        ("overgrowth", "oneflag"),
    }
)
# From the game's own list of arenas. Its maps are made for the other game types, all of them.
FLAG_MAPS = _names(
    """
    basesiege beyondreality bloodlust campercrossings citycrossings coldcathode courtyard
    cursed dividedcrossings divineintermission doubleimpact duelingkeeps electrocution
    eyetoeye falloutbunker finnegans fluorescent futurecrossings gospelcrossings
    industrialrevolution infinity innersanctums ironworks japanesecastles jumpwerkz
    lostparadise newcerberon overgrowth overlord pillbox pulpfriction railyard rebound
    reflux scornforge shiningforces siberia skyward spacectf spidercrossings stonekeep
    stronghold thedukesgarden troubledwaters vortexportal zen
    """
)
DOMINATION_MAPS = _names(
    """
    aerowalk almostlost arcanecitadel asylum basesiege battleforged beyondreality
    blackcathedral bloodlust bloodrun brimstoneabbey campercrossings campgrounds
    chemicalreaction cliffside coldcathode coldwar corrosion courtyard deepinside devilish
    diesirae dreadfulplace dredwerkz eyetoeye foolishlegacy gospelcrossings grimdungeons
    henhouse hiddenfortress infinity intervention leftbehind leviathan limbus longestyard
    newcerberon overkill overlord pillbox pulpfriction purgatory quarantine ragnarok
    realmofsteelrats reflux retribution servitude stonekeep terminus theedge tornado
    trinity warehouse zen
    """
)
RACE_MAPS = _names(
    """
    arkinholm basesiege beyondreality blackcathedral bloodlust brimstoneabbey
    campercrossings campgrounds citycrossings coldcathode courtyard cursed deepinside
    dividedcrossings divineintermission doubleimpact duelingkeeps electrocution
    eviscerated falloutbunker finnegans fluorescent foolishlegacy futurecrossings
    gospelcrossings henhouse industrialrevolution infinity innersanctums ironworks
    japanesecastles jumpwerkz lostparadise newcerberon overlord pillbox pulpfriction
    qzpractice1 qzpractice2 ragnarok railyard rebound reflux repent scornforge
    shakennotstirred shiningforces siberia skyward spacechamber spacectf spidercrossings
    stonekeep stronghold theatreofpain thedukesgarden theedge trinity troubledwaters
    vortexportal warehouse zen
    """
)
# What Steam's answer says about the running game type: a tag, or two with a comma between them.
TAGS = {
    "a&d": "ad",
    "clanarena": "ca",
    "freezetag": "ft",
    "harvester": "har",
    "redrover": "rr",
    "domination": "dom",
}
VARIANTS = {
    ("ffa", "instagib"): "iffa",
    ("ctf", "instagib"): "ictf",
    ("ft", "instagib"): "ift",
    ("ffa", "quadhog"): "quadhog",
    ("rr", "infected"): "infected",
    ("ca", "vampiric"): "vca",
}
SERVERINFO = re.compile(r"^(?P<key>\S{1,20}?) *(?<=.{20})(?P<value>.*)$")
FOLDER = "baseq3"
SCAN_PORTS = tuple(range(27960, 27964))

TIME_LIMIT = LimitField("timelimit", M("Time limit"), M("minutes"))
FRAGS = ("fraglimit", LimitField("fraglimit", M("Frag limit")))
CAPTURES = ("capturelimit", LimitField("capturelimit", M("Capture limit")))
ROUNDS = ("roundlimit", LimitField("roundlimit", M("Rounds to win")))
POINTS = ("scorelimit", LimitField("scorelimit", M("Score limit")))
SCORES: Mapping[str, tuple[str, LimitField]] = {
    **dict.fromkeys(("ffa", "duel", "tdm", "iffa", "quadhog"), FRAGS),
    **dict.fromkeys(("ctf", "oneflag", "har", "ictf"), CAPTURES),
    **dict.fromkeys(("ca", "ft", "ift", "vca"), ROUNDS),
    **dict.fromkeys(("ad", "dom"), POINTS),
}


class QuakeLiveConnection(Quake3Connection):
    port: int = Field(
        default=27960,
        title=M("Port"),
        description=M("The game port, which also answers the status query."),
        ge=1,
        le=65535,
    )
    rcon_port: int = Field(
        default=28960,
        title=M("RCON port"),
        description=M("The value of zmq_rcon_port (TCP)."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"),
        description=M(
            "The value of zmq_rcon_password. It has to stand in the server's start parameters: in "
            "the configuration file alone it has no effect."
        ),
    )


class QuakeLiveAdapter(Quake3FamilyAdapter):
    id = "quakelive"
    name = "Quake Live"
    family = "quake"
    connection_schema: ClassVar[type[ConnectionSettings]] = QuakeLiveConnection
    capabilities = Quake3FamilyAdapter.capabilities | {Capability.BOTS}
    rcon_class = QuakeLiveRcon
    rcon_interval_seconds = 0.0
    game_types: ClassVar[Mapping[str, str]] = {
        "ffa": "Free For All",
        "duel": "Duel",
        "tdm": "Team Deathmatch",
        "ca": "Clan Arena",
        "ft": "Freeze Tag",
        "ctf": "Capture the Flag",
        "oneflag": "One Flag CTF",
        "har": "Harvester",
        "ad": "Attack & Defend",
        "dom": "Domination",
        "rr": "Red Rover",
        "race": "Race",
        "iffa": "Instagib Free For All",
        "ictf": "Instagib Capture the Flag",
        "ift": "Instagib Freeze Tag",
        "quadhog": "Quad Hog",
        "infected": "Infected",
        "vca": "Vampiric Clan Arena",
    }
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "ql"}
    unplayable_maps = re.compile(r"qzpractice\d+|qztraining")
    bot_options = BotOptions(
        modes=(BotMode.FILL,),
        levels={  # the names of Quake 3
            "1": "I Can Win",
            "2": "Bring It On",
            "3": "Hurt Me Plenty",
            "4": "Hardcore",
            "5": "Nightmare!",
        },
        max_count=64,
        hint=M(
            "They come with the next map if the server was started without bots (bot_enable 0, the "
            "default), or if nobody plays and the game type has teams."
        ),
    )

    def _rcon(self) -> Quake3Rcon:
        if self._rcon_client is None:
            assert isinstance(self.connection, QuakeLiveConnection)  # noqa: S101 - the schema
            self._rcon_client = QuakeLiveRcon(self._host, self.connection.rcon_port, self._password)
        return self._rcon_client

    async def close(self) -> None:
        if isinstance(self._rcon_client, QuakeLiveRcon):
            await self._rcon_client.close()

    # --- status ------------------------------------------------------------------------

    async def query(self) -> ServerStatus:
        try:
            info = await a2s.query_info(self._host, self._port, QUERY_TIMEOUT_SECONDS)
        except ServerUnreachableError:
            # With sv_master 0 the server answers no query, but the console is there.
            status = self._server_status(await self._console_status())
            return replace(status, players=len(await self.list_players()))
        code = game_type_code(info.keywords)
        return ServerStatus(
            name=strip_colors(info.name).strip()[:MAX_NAME_LENGTH],
            players=info.players,
            max_players=info.max_players,
            map=MapRef(info.map) if MAP_NAME.fullmatch(info.map) else None,
            game_type=self.game_types.get(code) or info.game[:MAX_NAME_LENGTH] or None,
            password_protected=info.password,
        )

    async def _console_status(self) -> StatusResponse:
        info: dict[str, str] = {}
        for line in (await self._execute("serverinfo")).split("\n"):
            if match := SERVERINFO.match(line):
                info.setdefault(match["key"].lower(), match["value"].strip())
        if "mapname" not in info:
            raise ProtocolError(M("The server's status answer could not be read."))
        # The factory names game type and rules; one LANPilot does not know shows its title.
        factory = info.get("g_factory", "").lower()
        info["g_gametype"] = factory
        return StatusResponse(info)

    async def _status(self) -> StatusResponse:
        return await self._console_status()

    # --- maps --------------------------------------------------------------------------

    async def _reported_maps(self) -> list[str]:
        return directory_maps(await self._execute("dir maps bsp"))

    def _fits(self, name: str, code: str) -> bool:
        key = name.lower()
        if catalog.load().name(self.id, key) is None:
            return True  # not from the game itself
        if code in FLAG_TYPES:
            return key in FLAG_MAPS and (key, code) not in UNFIT
        if code == "dom":
            return key in DOMINATION_MAPS
        return code != "race" or key in RACE_MAPS

    async def change_map(self, target: MapRef) -> None:
        code = target.extra.get(GAME_TYPE_KEY)
        if not MAP_NAME.fullmatch(target.key) or (code is not None and code not in self.game_types):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        await self._load(f"{target.key} {code}" if code else target.key)

    async def _load(self, name: str) -> None:
        answer = await self._execute(f"map {name}", loads_level=True)
        self._check_loaded(answer, name.partition(" ")[0])
        if "Invalid factory" in answer:
            raise CommandRejectedError(M("The server does not have this game type."))
        if "not supported for this gametype" in answer:
            raise CommandRejectedError(M("The map is not made for this game type."))

    async def restart(self, mode: RestartMode) -> None:
        if mode is RestartMode.SOFT:
            await super().restart(mode)
            return
        info = (await self._status()).info
        name, factory = info.get("mapname", ""), info.get("g_factory", "")
        if not MAP_NAME.fullmatch(name) or not MAP_NAME.fullmatch(factory):
            raise CommandRejectedError(M("The server did not report its current map."))
        await self._load(f"{name} {factory}")

    # --- limits ------------------------------------------------------------------------

    def _limit_fields(self, code: str) -> dict[str, LimitField]:
        fields = {"timelimit": TIME_LIMIT}
        if code in SCORES:
            name, field = SCORES[code]
            fields[name] = field
        return fields

    async def _limit_values(
        self, cvars: Iterable[str], info: Mapping[str, str]
    ) -> dict[str, str | None]:
        return {cvar: info.get(cvar) for cvar in cvars}

    # --- bots --------------------------------------------------------------------------

    async def _value(self, name: str) -> tuple[str, bool]:
        """A setting, and whether another value waits for the next map. Empty if the server does
        not know it: ``g_spSkill`` comes with the first bots."""
        answer = await self._execute(name)
        return (cvar_value(answer, name) or "").strip(), "latched:" in answer

    async def read_bots(self) -> BotSettings:
        count, _ = await self._value("bot_minplayers")
        level, _ = await self._value("g_spSkill")
        enabled, waiting = await self._value("bot_enable")
        number = int(count) if re.fullmatch(r"[0-9]{1,3}", count, re.ASCII) else 0
        return BotSettings(
            number,
            BotMode.FILL,
            level if level in self.bot_options.levels else None,
            pending=bool(number) and enabled != "1" and waiting,
        )

    async def set_bots(self, settings: BotSettings) -> None:
        if settings.level not in self.bot_options.levels:
            raise CommandRejectedError(M("These bot settings cannot be sent to the server."))
        if settings.count and (await self._value("bot_enable"))[0] != "1":
            await self._execute("set bot_enable 1")
        new_level = (await self._value("g_spSkill"))[0] != settings.level
        if new_level:
            await self._execute(f"set g_spSkill {settings.level}")
        await self._execute(f"set bot_minplayers {settings.count:d}")
        if new_level or not settings.count:  # the ones that play keep their skill
            await self._execute("kick allbots")

    # --- LAN scan ----------------------------------------------------------------------

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        packets = [(a2s.QUERY, port) for port in SCAN_PORTS]
        answers = {
            (reply.host, reply.port) for reply in await discovery.broadcast(networks, packets, wait)
        }

        async def ask(host: str, port: int) -> DiscoveredServer | None:
            info = await a2s.query_info(host, port, discovery.FOLLOW_UP_SECONDS)
            if info.folder != FOLDER:
                return None
            game_type = cls.game_types.get(game_type_code(info.keywords)) or info.game
            return DiscoveredServer(
                cls.id,
                host,
                port,
                name=discovery.clean_text(strip_colors(info.name)),
                game_type=discovery.clean_text(game_type),
            )

        return await discovery.gather_found(ask(host, port) for host, port in sorted(answers))


def game_type_code(keywords: str) -> str:
    """The factory the tags of Steam's answer stand for, as far as they tell."""
    tag, *rest = keywords.lower().split(",")
    code = TAGS.get(tag, tag)
    return next((VARIANTS[code, item] for item in rest if (code, item) in VARIANTS), code)
