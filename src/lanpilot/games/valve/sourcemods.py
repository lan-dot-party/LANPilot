"""Free games and mods on the Source engine: No More Room in Hell, Zombie Panic! Source, Fistful of
Frags, Team Fortress 2 Classified, Codename CURE, Dystopia, Empires, IOSoccer, Pirates, Vikings and
Knights II, SourceForts Classic, Zombie Master: Reborn, BrainBread 2 and Action: Source.

What each server does was measured one by one (docs/games/valve.md, "Source mods"). Only some of
them print what a line of ``script`` says, so only those tell teams and scores. ``mp_restartgame``
exists on all of them; LANPilot offers it only where the game was seen to act on it.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping, Sequence
from typing import ClassVar

from lanpilot.core.adapters import (
    BotMode,
    BotOptions,
    BotSettings,
    Capability,
    CommandRejectedError,
    LimitField,
    MapRef,
    Player,
    ProtocolError,
    ServerStatus,
    answer_lines,
)
from lanpilot.games.valve.common import (
    CAMPAIGN_MAPS,
    FRAG_LIMIT,
    MAX_NAME_LENGTH,
    ROUND_LIMIT,
    TIME_LIMIT,
    RconLimits,
    RconPlayers,
    variable_value,
)
from lanpilot.games.valve.scripted import ScriptedRotation
from lanpilot.games.valve.source import (
    USERS_LINE,
    Source1PlayerControl,
    Source1Players,
    SourceAdapter,
)
from lanpilot.games.valve.sourcegames import TeamFortress2Adapter
from lanpilot.i18n import M

__all__ = [
    "ActionSourceAdapter",
    "BrainBread2Adapter",
    "CodenameCureAdapter",
    "DystopiaAdapter",
    "EmpiresAdapter",
    "FistfulOfFragsAdapter",
    "IOSoccerAdapter",
    "NoMoreRoomInHellAdapter",
    "PiratesVikingsKnightsAdapter",
    "SourceFortsClassicAdapter",
    "TeamFortress2ClassifiedAdapter",
    "ZombieMasterRebornAdapter",
    "ZombiePanicAdapter",
]


class SteeredMod(Source1Players, SourceAdapter):
    """Without scripts and without a round restart; ``nextlevel`` names the next map. Not
    registered itself."""

    soft_restart_command = None
    capabilities = (Source1Players.capabilities | SourceAdapter.capabilities) - {
        Capability.RESTART_SOFT
    }


class NoMoreRoomInHellAdapter(SteeredMod):
    """It has the command ``script``, but what a script prints only reaches the server's own
    console."""

    id = "nmrih"
    name = "No More Room in Hell"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gamebanana": "124"}


class ActionSourceAdapter(SteeredMod):
    """An empty server sleeps and does not act on ``mp_restartgame`` or take bots in, so LANPilot
    offers neither. GameTracker and GameBanana do not have the game."""

    id = "actionsource"
    name = "Action: Source"
    family = "valve"
    limit_fields = (TIME_LIMIT, FRAG_LIMIT, ROUND_LIMIT)


class CodenameCureAdapter(SteeredMod):
    id = "cure"
    name = "Codename CURE"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gamebanana": "5483"}


class EmpiresAdapter(SteeredMod):
    id = "empires"
    name = "Empires"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gamebanana": "231"}
    unplayable_maps = re.compile(rf"{CAMPAIGN_MAPS}|emp_tutorial.*", re.IGNORECASE)


class ZombiePanicAdapter(RconPlayers, SourceAdapter):
    """Its own ``status`` only prints to the server's console, so the players come from ``users``:
    names and ids, but neither pings nor addresses. Hence no ban, which needs the address."""

    id = "zps"
    name = "Zombie Panic! Source"
    family = "valve"
    soft_restart_command = None
    capabilities = (
        SourceAdapter.capabilities | {Capability.LOAD_STATS, Capability.PLAYERS, Capability.KICK}
    ) - {Capability.RESTART_SOFT}
    image_lookup: ClassVar[Mapping[str, str]] = {"gamebanana": "119"}

    async def list_players(self) -> Sequence[Player]:
        lines = answer_lines(await self._execute("users"))
        found = (USERS_LINE.fullmatch(line.strip()) for line in lines)
        return [
            Player(id=match[2], name=match[3][:MAX_NAME_LENGTH], can_ban=False)
            for match in found
            if match is not None
        ]

    def _kick_command(self, user_id: str, message: str) -> str:
        return f"kickid {user_id} {message}".rstrip()


class FistfulOfFragsAdapter(ScriptedRotation):
    """The game ignores ``nextlevel``; the map cycle file of LANPilot counts. Its game mode
    (``fof_sv_currentmode``) comes from the configuration, which runs with every map."""

    id = "fof"
    name = "Fistful of Frags"
    family = "valve"
    soft_restart_command = None
    capabilities = ScriptedRotation.capabilities - {Capability.RESTART_SOFT}
    image_lookup: ClassVar[Mapping[str, str]] = {"gamebanana": "1999"}
    teams: ClassVar[Mapping[int, str]] = {
        1: "Spectator",
        2: "Vigilantes",
        3: "Desperados",
        4: "Bandidos",
        5: "Rangers",
        6: "Zombies",
    }
    unplayable_maps = re.compile(
        rf"{CAMPAIGN_MAPS}|cm_movement_tutorial|cm_weapon_course", re.IGNORECASE
    )


class TeamFortress2ClassifiedAdapter(TeamFortress2Adapter):
    """Team Fortress 2 with up to four teams."""

    id = "tf2c"
    name = "Team Fortress 2 Classified"
    # GameTracker knows the maps both games have.
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "tf2", "gamebanana": "5418"}
    teams: ClassVar[Mapping[int, str]] = {**TeamFortress2Adapter.teams, 4: "Green", 5: "Yellow"}
    unplayable_maps = re.compile(rf"{CAMPAIGN_MAPS}|itemtest_.*", re.IGNORECASE)
    script_folder = "vscript_io"


AS_CONFIGURED = "configured"


class DystopiaAdapter(RconLimits, Source1Players):
    """The game ignores ``nextlevel`` and goes on in its map cycle file, which cannot be written
    from outside, so there is no order of the maps. ``map_restart`` starts the map again."""

    id = "dystopia"
    name = "Dystopia"
    family = "valve"
    soft_restart_command = "map_restart"
    capabilities = Source1Players.capabilities | {Capability.LIMITS, Capability.BOTS}
    image_lookup: ClassVar[Mapping[str, str]] = {"gamebanana": "143"}
    limit_fields = (TIME_LIMIT, dataclasses.replace(ROUND_LIMIT, key="mp_rounds", least=1))
    bot_options: ClassVar[BotOptions | None] = BotOptions(
        modes=(BotMode.FIXED,),
        levels={AS_CONFIGURED: M("As configured on the server")},
        max_count=16,
        hint=M(
            "The game's bots wait until a person joins (bot_quota_nohuman). Their skill is set "
            "on the server (bot_skill_min, bot_skill_max)."
        ),
    )

    async def read_bots(self) -> BotSettings:
        quota = variable_value(await self._execute("bot_quota"), "bot_quota")
        if quota is None:
            raise ProtocolError(M("The server did not tell the value of {name}.", name="bot_quota"))
        count = int(quota) if re.fullmatch(r"[0-9]{1,3}", quota) else 0
        return BotSettings(count, BotMode.FIXED, AS_CONFIGURED)

    async def set_bots(self, settings: BotSettings) -> None:
        if settings.mode is not BotMode.FIXED or settings.level != AS_CONFIGURED:
            raise CommandRejectedError(M("These bot settings cannot be sent to the server."))
        await self._execute(f"bot_quota {settings.count:d}")


class IOSoccerAdapter(Source1PlayerControl):
    """Football. A match has a length instead of ``mp_timelimit``, and ``nextlevel`` waits for its
    end."""

    id = "iosoccer"
    name = "IOSoccer"
    family = "valve"
    soft_restart_command = "sv_restart 0"
    image_lookup: ClassVar[Mapping[str, str]] = {"gamebanana": "6705"}
    teams: ClassVar[Mapping[int, str]] = {1: "Spectator", 2: "Home", 3: "Away"}
    limit_fields = (LimitField("mp_timelimit_match", M("Time limit"), M("minutes"), 1, 90),)
    unplayable_maps = re.compile(rf"{CAMPAIGN_MAPS}|tutorial", re.IGNORECASE)


class PiratesVikingsKnightsAdapter(Source1PlayerControl):
    """The server names the next map of its cycle in ``nextlevel`` by itself when a map begins;
    another one named there afterwards counts."""

    id = "pvkii"
    name = "Pirates, Vikings and Knights II"
    family = "valve"
    soft_restart_command = None
    capabilities = Source1PlayerControl.capabilities - {Capability.RESTART_SOFT}
    image_lookup: ClassVar[Mapping[str, str]] = {"gamebanana": "236"}
    teams: ClassVar[Mapping[int, str]] = {
        1: "Spectator",
        2: "Pirates",
        3: "Vikings",
        4: "Knights",
        5: "Lord",
    }
    client_rate = 'Convars.GetClientConvarValue(i,"cl_cmdrate").tointeger()'


class SourceFortsClassicAdapter(SteeredMod):
    """GameTracker files its maps under Half-Life 2: Deathmatch, as those of Zombie Master."""

    id = "sfclassic"
    name = "SourceForts Classic"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl2dm", "gamebanana": "142"}


class ZombieMasterRebornAdapter(Source1Players, SourceAdapter):
    id = "zmr"
    name = "Zombie Master: Reborn"
    family = "valve"
    soft_restart_command = "roundrestart"
    capabilities = Source1Players.capabilities | SourceAdapter.capabilities
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl2dm", "gamebanana": "353"}
    limit_fields = (TIME_LIMIT, dataclasses.replace(ROUND_LIMIT, key="zm_mp_roundlimit"))
    unplayable_maps = re.compile(
        rf"{CAMPAIGN_MAPS}|zmr_example|zmr_testmap|zmr_tutorial", re.IGNORECASE
    )


class BrainBread2Adapter(SteeredMod):
    """The first letters of a map's name decide what is played on it, and every kind has a time
    limit of its own, of at least ten minutes."""

    id = "brainbread2"
    name = "BrainBread 2"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gamebanana": "5681"}
    unplayable_maps = re.compile(rf"{CAMPAIGN_MAPS}|example_map|tutorial", re.IGNORECASE)
    #: Beginning of the map's name -> what is played, and the variable with its time limit.
    kinds: ClassVar[Mapping[str, tuple[str, str]]] = {
        "bba_": ("Arena", "mp_timelimit_arena"),
        "bbc_": ("Objective", "mp_timelimit_objective"),
        "bbd_": ("Deathmatch", "mp_timelimit_deathmatch"),
        "bbe_": ("Elimination", "mp_timelimit_elimination"),
        "bbs_": ("Story", "mp_timelimit_objective"),
    }

    def _with_kind(self, item: MapRef) -> MapRef:
        name, _ = self.kinds.get(item.key[:4].lower(), (None, ""))
        return dataclasses.replace(item, game_type=name)

    async def _status(self) -> ServerStatus:
        status = await super()._status()
        running = self._with_kind(status.map).game_type if status.map else None
        return dataclasses.replace(status, game_type=running)

    async def list_maps(self) -> Sequence[MapRef]:
        return [self._with_kind(item) for item in await super().list_maps()]

    async def _game_type(self) -> str:
        return (await self._status()).game_type or ""

    def _fields(self, game_type: str) -> tuple[LimitField, ...]:
        found = next((name for kind, name in self.kinds.values() if kind == game_type), None)
        return (dataclasses.replace(TIME_LIMIT, key=found, least=10),) if found else ()
