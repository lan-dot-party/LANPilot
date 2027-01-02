"""The game types of Unreal Tournament 4 and the maps that come with its server.

The server cannot list its maps, and it only finds one quickly by its full path. These are the
maps of the last version (3525360); all of them were loaded on a real server. Left out are
the tutorials, the empty start map and the makers' experiments (``DM-ASDF``, ``Example_Map``).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class GameType:
    name: str  # as the game shows it
    alias: str  # for ?Game=
    prefix: str  # of the maps made for it


GAME_TYPES = {
    "UTDMGameMode": GameType("Deathmatch", "DM", "DM"),
    "UTTeamDMGameMode": GameType("Team Deathmatch", "TDM", "DM"),
    "UTDuelGame": GameType("Duel", "DUEL", "DM"),
    "UTTeamShowdownGame": GameType("Showdown", "TEAMSHOWDOWN", "DM"),
    "UTShowdownGame": GameType("Duel Showdown", "SHOWDOWN", "DM"),
    "UTCTFGameMode": GameType("Capture the Flag", "CTF", "CTF"),
    "UTFlagRunGame": GameType("Blitz", "FLAGRUN", "FR"),
    "UTFlagRunPvEGame": GameType("Siege", "FLAGPVE", "FR"),
}

_MAPS = "/Game/RestrictedAssets/Maps"
_WIP = f"{_MAPS}/WIP"
_EPIC = "/Game/EpicInternal"
PATHS = (
    f"{_MAPS}/DM-BioTower",
    f"{_MAPS}/DM-Chill",
    f"{_MAPS}/DM-Outpost23",
    f"{_MAPS}/DM-Underland",
    f"{_EPIC}/Backspace/DM-Backspace",
    f"{_EPIC}/Batrankus/DM-Batrankus",
    f"{_EPIC}/Lea/DM-Lea",
    f"{_EPIC}/Salt/DM-Salt",
    f"{_WIP}/DM-Cannon",
    f"{_WIP}/DM-Deadfall",
    f"{_WIP}/DM-Focus",
    f"{_WIP}/DM-Solo",
    f"{_WIP}/DM-Spacer",
    f"{_WIP}/DM-Temple",
    f"{_MAPS}/CTF-Face",
    f"{_MAPS}/CTF-TitanPass",
    f"{_EPIC}/Pistola/CTF-Pistola",
    f"{_EPIC}/Polaris/CTF-Polaris",
    f"{_WIP}/CTF-Bigrock",
    f"{_WIP}/CTF-Dam",
    f"{_WIP}/CTF-Plaza",
    f"{_WIP}/CTF-Quick",
    f"{_WIP}/CTF-Volcano",
    f"{_WIP}/FR-Fort",
    f"{_WIP}/FR-Heist",
    f"{_WIP}/FR-Loh",
    f"{_WIP}/FR-MeltDown",
)
