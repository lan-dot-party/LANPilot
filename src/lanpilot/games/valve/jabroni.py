"""Jabroni Brawl: Episode 3.

The variable ``jb_sv_gamemode`` chooses the game mode the next map is loaded with, and stays. The
status answer names the running one in its tags. The table comes from the map cycle the game ships
with, which says for every map the game modes it is played in; the server loads a map with any
other one as well. Measured against a real server: docs/games/valve.md, "Jabroni Brawl".
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar

from lanpilot.core.adapters import (
    Capability,
    CommandRejectedError,
    MapRef,
    Rotation,
    RotationScope,
)
from lanpilot.core.transports.a2s import ServerInfo
from lanpilot.games.valve.common import TIME_LIMIT, RconBots, quota_options, variable_value
from lanpilot.games.valve.gametypes import GameType, GameTypesInStatus
from lanpilot.games.valve.source import Source1Players, SourceAdapter
from lanpilot.i18n import M

__all__ = ["JabroniBrawlAdapter"]

GAME_MODE = "jb_sv_gamemode"
# What the tags call a game mode, what the console calls it, and its title in the game.
_MODES = (
    ("br", "battleroyale", "Battle Royale"),
    ("tbr", "teambattleroyale", "Team Battle Royale"),
    ("dm", "deathmatch", "Deathmatch"),
    ("tdm", "teamdeathmatch", "Team Deathmatch"),
    ("gg", "gungame", "Gun Game"),
    ("mgg", "multigungame", "Multi Gun Game"),
    ("ig", "instagib", "InstaGib"),
    ("wa", "weaponarena", "Weapon Arena"),
    ("hh", "headhunt", "Head Hunt"),
    ("hs", "hotspot", "Hotspot"),
    ("fc", "fartcops", "Fart Cops"),
    ("bd", "bonedemic", "Bonedemic"),
    ("hidden", "shidden", "Shidden"),
    ("ft", "freezetag", "Freeze Tag"),
    ("cp", "teammission", "Team Mission"),
    ("svm", "svm", "Sneak vs. M..."),
    ("svt", "svt", "Sneak vs. Terrorists"),
    ("as", "hunted", "Hunted"),
    ("gs", "giantslayer", "Giant Slayer"),
    ("rr", "ratrace", "Rat Race"),
    ("rc", "ricochet", "Ricochet"),
)
# The modes, as the tags call them, of the maps that are played in all of them.
_MAPS = {
    "br tbr dm gg mgg ig wa hh hs fc bd": (
        "crossfire jb_bloodstained jb_crossfire_redux jb_crossfireerifssorc jb_doublecross "
        "jb_fof_fistful jb_fof_tijuana jb_fort_pvk jb_gunman_frontier jb_killhouse jb_lich "
        "jb_lich2 jb_no_mercy jb_tallorder jb_th_hospital jb_waldengard lambda_bunker "
        "snarkpit"
    ),
    "cp": (
        "jb_biohazard jb_canalzone jb_ctf_fourt_a5 jb_epicenter jb_flagrun jb_hairball "
        "jb_hairballer jb_minigames jb_ravelin jb_rock3 jb_two2forts jb_well propbuild"
    ),
    "br tbr dm gg mgg ig wa hh hs": (
        "dm_powerhouse jb_industries jb_killbox jb_subway jb_th_church jb_tiderise"
    ),
    "br tbr dm tdm gg mgg ig wa hh hs fc bd hidden ft": (
        "jb_fof_depot jb_lockdown jb_lunacy jb_rooftops jb_sabbath"
    ),
    "br tbr dm gg mgg ig wa hh hs fc hidden": "cs_assault jb_coast10 jb_infighting jb_portal_bts",
    "br tbr dm gg mgg ig wa hh hs fc": "frenzy jb_sauna jb_skyscratchers pool_party",
    "br tbr dm tdm gg mgg ig wa hh hs fc bd ft": (
        "jb_cloisters jb_cyberpunk jb_frostbite jb_hellcoaster"
    ),
    "br tbr dm gg mgg ig wa hh hs bd": "jb_nexus jb_park jb_railbridge jb_truth",
    "br tbr dm ig wa hh hs": "boot_camp jb_gunman_mayan jb_ss2_ops",
    "rr": "jb_akina jb_mesa_c1 jb_mesa_c99",
    "br": "jb_deathcarts jb_mayhem jb_miniroyale",
    "br tbr dm gg mgg ig wa hh hs fc bd hidden": "jb_estate jb_gunman_rust jb_volcanicpanic",
    "br tbr dm tdm gg mgg ig wa hh hs fc bd hidden ft svm svt": "cs_compound jb_survivor",
    "br tbr dm tdm gg mgg ig wa hh hs ft cp": "dod_avalanche dod_colmar",
    "br tbr dm gg mgg ig wa hh hs hidden": "jb_arcane jb_g5",
    "br tbr dm gg mgg ig wa hh hs bd hidden": "jb_demise jb_mars",
    "br tbr dm tdm gg mgg ig wa hh hs fc bd": "jb_eye_enceladus jb_eye_marsarena",
    "br tbr dm gg mgg wa hh hs fc bd": "jb_rats_highway_b1 jb_sky_temple",
    "br tbr dm tdm gg mgg ig wa hh hs fc bd ft svm": "jb_tiny_terminal jb_vertigo",
    "br tbr dm tdm gg ig wa hh hs bd ft svm as": "cs_italy",
    "br tbr dm gg mgg ig wa hh hs fc hidden svt as": "de_aztec",
    "br tbr dm tdm gg mgg ig wa hh hs fc bd hidden ft svm as": "de_dust",
    "br tbr dm gg mgg ig wa hh hs fc bd gs": "dm_overwatch",
    "br tbr dm tdm gg mgg ig wa hh hs ft cp svm": "dod_argentan",
    "br tbr dm tdm gg mgg ig wa hh hs ft cp as": "dod_jagd",
    "br tbr dm ig wa hh": "jb_airship",
    "br tbr dm gg mgg ig wa hh hs fc bd svm": "jb_atrium",
    "br tbr dm gg mgg ig wa hh fc hidden cp svt as": "jb_avanti",
    "tdm": "jb_bagman",
    "br dm gg mgg ig hh fc": "jb_bug",
    "br hs cp rr": "jb_coast03",
    "br tbr dm wa hs svt": "jb_coldscience",
    "br tbr dm wa hh hs": "jb_complex",
    "br tbr dm tdm gg mgg ig wa hh hs fc ft cp": "jb_courtside",
    "br tbr dm gg mgg ig wa": "jb_datacube",
    "br tbr wa hs hidden svt": "jb_deepsea",
    "br dm ig hh hs": "jb_dimensional",
    "br tbr dm tdm ig wa hh hs fc bd ft": "jb_eye_arcturus",
    "br tbr dm tdm gg mgg ig wa hh fc bd hidden ft svm svt gs": "jb_farmhouse",
    "fc": "jb_fartvalley",
    "br tbr dm tdm gg mgg ig wa hh hs fc": "jb_fourt",
    "br tbr dm tdm gg mgg ig wa hh hs fc bd hidden ft svm": "jb_gatorfarm",
    "br tbr dm gg mgg ig wa hh fc hidden": "jb_gravedanger",
    "br tbr dm tdm gg mgg ig wa hh hs fc bd ft cp": "jb_harvest",
    "br tbr dm gg mgg ig wa hh": "jb_hex",
    "dm gg mgg ig fc": "jb_hideout",
    "hidden as": "jb_hunted",
    "br tbr dm tdm gg mgg ig wa hh hs bd hidden ft svm gs": "jb_island17",
    "br tbr dm gg mgg ig wa hh hs fc hidden svm": "jb_jabronitown",
    "br tbr dm gg mgg ig wa hh hs bd svm": "jb_meatworld",
    "br tbr dm gg mgg ig wa hs": "jb_nightmare",
    "br tbr dm tdm gg mgg ig wa hh hs bd hidden ft": "jb_office",
    "br tbr dm tdm gg mgg ig wa hh hs": "jb_oneslip",
    "br tbr dm gg mgg ig wa hh hs fc hidden svt": "jb_partyzone",
    "br tbr dm tdm gg mgg wa hh hs hidden ft": "jb_pipedream",
    "br tbr dm ig wa hh hs fc bd": "jb_poolparty",
    "br tbr dm tdm gg mgg ig wa hh hs fc bd ft gs": "jb_postalzone",
    "br tbr dm gg mgg ig wa hh hs bd gs": "jb_postalzone_halloween",
    "fc rc": "jb_ricochet",
    "br tbr dm ig wa hh hs bd hidden": "jb_subtransit",
    "svt": "jb_svt_missiongun",
    "br tbr dm tdm ig wa hh hs ft": "jb_th_station",
    "br tbr dm tdm gg mgg ig wa hh hs bd ft": "jb_truss_bridge",
    "br tbr dm tdm gg mgg ig wa hh": "jb_verticull",
    "tbr dm gg mgg ig wa hh bd svm svt": "jb_vr_blue",
    "tbr dm gg mgg ig wa hh fc bd hidden svt": "jb_vr_green",
    "br tbr dm tdm gg mgg ig wa hh hs fc hidden ft": "stalkyard",
}


def _maps(tag: str) -> frozenset[str]:
    return frozenset(
        name for tags, names in _MAPS.items() if tag in tags.split() for name in names.split()
    )


class JabroniBrawlAdapter(RconBots, GameTypesInStatus, Source1Players, SourceAdapter):
    id = "jbep3"
    name = "Jabroni Brawl: Episode 3"
    family = "valve"
    capabilities = Source1Players.capabilities | SourceAdapter.capabilities | {Capability.BOTS}
    image_lookup: ClassVar[Mapping[str, str]] = {"gamebanana": "6716"}
    limit_fields = (TIME_LIMIT,)
    game_types = tuple(GameType(tag, title, _maps(tag)) for tag, _, title in _MODES)
    common_game_types = tuple(title for _, _, title in _MODES)
    commands: ClassVar[Mapping[str, str]] = {tag: command for tag, command, _ in _MODES}
    bot_options = quota_options(
        M("Bots play only on maps with a navigation mesh, and a server without people sleeps.")
    )
    bot_prefix = "jb_bot_"
    rotation_scope = RotationScope.PER_GAME_TYPE
    rotation_hint = M(
        "Players can vote on the next game mode and map (jb_sv_voting_enabled); their vote may win."
    )

    @classmethod
    def running_key(cls, info: ServerInfo) -> str:
        # Tags: "gm:br,empty,insecure"
        tags = (tag.partition(":") for tag in info.keywords.split(","))
        return next((value for name, _, value in tags if name == "gm"), "")

    async def _game_type(self) -> str:
        return (await self._status()).game_type or ""

    async def _remove_bots(self) -> None:
        # bot_kick leaves them alone, and a quota of 0 takes them out one by one.
        for player in await self.list_players():
            if player.bot:
                await self.kick(player)

    async def change_map(self, target: MapRef) -> None:
        kind = self.chosen(target)
        if kind is None:
            await self._change_level(target.key)
            return
        before = variable_value(await self._execute(GAME_MODE), GAME_MODE)
        wanted = self.commands[kind.key]
        if before == wanted:
            await self._change_level(target.key)
            return
        await self._execute(f"{GAME_MODE} {wanted}")
        try:
            await self._change_level(target.key)
        except CommandRejectedError:
            # Otherwise the server would load its next map with the new game mode.
            if before in self.commands.values():
                await self._execute(f"{GAME_MODE} {before}")
            raise

    async def read_rotation(self) -> Rotation:
        found = await super().read_rotation()
        return Rotation(await self._game_type(), (), found.next)
