"""Simulators of the Source games whose maps are loaded with a game type, as the real servers
were measured (docs/games/valve.md):

* :class:`InsurgencySimulator`: ``changelevel <map> <game type>``; a game type the map does not have
  is replaced without a word, and a playlist loads some map of its own instead of one it does not
  hold. The configuration sets the playlist again with every map.
* :class:`Left4DeadSimulator`: ``mp_gamemode`` on the first game; the second knows only ``map <map>
  <game type>``, and ``changelevel`` ignores the game type on both.
* :class:`GarrysModSimulator`: ``gamemode``, the lines of Lua LANPilot sends, and connections that
  are closed when a packet begins with the byte of a TLS handshake.
* :class:`JabroniBrawlSimulator`: ``jb_sv_gamemode`` for the next map, and answers to
  ``maps *`` and ``changelevel`` in formats of its own.
* :class:`ConflictVietnamSimulator`: ``game_type`` and ``game_mode``; it does what a command
  says and answers nothing, like the server for Linux.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from lanpilot.testing.source import SourceSimulator
from lanpilot.testing.valve_bots import BotCommands
from lanpilot.testing.valve_match import MatchCommands

VARIABLE = '"{name}" = "{value}" ( def. "0" ) game notify replicated      - What it does.\n'


INSURGENCY = ("insurgency", "Insurgency", 0, "2.4.2.4")
DAY_OF_INFAMY = ("doi", "DOI", 0, "3.2.1.5")


class InsurgencySimulator(SourceSimulator):
    """Also Day of Infamy, with ``identity=DAY_OF_INFAMY`` and maps of its own."""

    INSURGENCY_MAPS: Mapping[str, tuple[str, ...]] = {
        "embassy": ("ambush", "hunt", "push"),
        "embassy_coop": ("checkpoint",),
        "embassy_night": ("ambush", "hunt", "push"),
        "ministry": ("ambush", "skirmish"),
        "training": (),
        "my_town": ("push",),
    }
    DOI_MAPS: Mapping[str, tuple[str, ...]] = {
        "foy": ("offensive", "raid"),
        "bastogne": ("offensive", "patrol"),
        "shooting_range": (),
    }

    def __init__(self, *, playlist: str = "", **settings: Any) -> None:
        identity = settings.setdefault("identity", INSURGENCY)
        self.types = self.DOI_MAPS if identity == DAY_OF_INFAMY else self.INSURGENCY_MAPS
        super().__init__(game="css", maps=tuple(self.types), **settings)
        self.scripts = False
        #: What the server's configuration sets with every map, and what holds now.
        self.configured_playlist = self.playlist = playlist
        self.mode = self.types[self.current_map][0]
        self._tag()

    def _match(self) -> MatchCommands:
        return MatchCommands(VARIABLE, steered=True)

    def _tag(self) -> None:
        listed = f",p:{self.playlist}" if self.playlist else ""
        self.tags = f"g:{self.mode}{listed},t:classic,v:2424,pure:-1,battleye,"

    def _run(self, command: str) -> str:
        name, _, argument = command.partition(" ")
        if name == "sv_playlist":
            self.commands.append(command)
            if argument:
                self.playlist = argument.strip('"')
                return ""
            return VARIABLE.format(name=name, value=self.playlist)
        if name == "changelevel":
            self.commands.append(command)
            level, _, mode = argument.partition(" ")
            if level not in self.maps:
                return (
                    f"CModelLoader::Map_IsValid:  No such map 'maps/{level}.bsp'\n"
                    f"changelevel failed: {level} not found\n"
                )
            return self._load(level, mode)
        return super()._run(command)

    def _load(self, level: str, mode: str) -> str:
        if self.playlist and mode != "checkpoint":
            level, mode = "embassy_coop", "checkpoint"  # the playlist holds nothing else
        modes = self.types[level] or ("training",)
        self.mode = mode if mode in modes else modes[0]
        self.playlist = self.configured_playlist
        self._change(level)
        self._tag()
        return ""

    def end_match(self) -> None:
        level, _, mode = self.match.values["nextlevel"].partition(" ")
        self._load(level or self.maps[0], mode)


class Left4DeadSimulator(SourceSimulator):
    NAMES: Mapping[str, str] = {
        "coop": "Co-op - Normal",
        "versus": "Versus",
        "survival": "Survival",
    }
    MODES = ("coop", "realism", "versus", "survival", "scavenge")

    def __init__(self, *, second: bool = False, **settings: Any) -> None:
        identity = ("left4dead", "L4D - Co-op - Normal", 500, "1.0.4.5")
        maps = ("l4d_farm01_hilltop", "l4d_vs_farm01_hilltop", "l4d_sv_lighthouse", "credits")
        if second:
            identity = ("left4dead2", "Left 4 Dead 2", 550, "2.2.4.3")
            maps = ("c1m1_hotel", "c1m4_atrium", "credits", "my_campaign")
        settings.setdefault("identity", identity)
        super().__init__(game="css", maps=maps, **settings)
        self.second = second
        self.scripts = False
        #: How often ``map`` started the server's game anew.
        self.fresh_starts = 0
        self.mode = "coop"
        self._tell()

    def _match(self) -> MatchCommands:
        return MatchCommands(values={})

    def _tell(self) -> None:
        assert self.identity is not None
        folder, game, app_id, version = self.identity
        if self.second:
            self.tags = f"{self.mode},empty,insecure"
        else:
            game = f"L4D - {self.NAMES[self.mode]}"
        self.identity = (folder, game, app_id, version)

    def _run(self, command: str) -> str:
        name, _, argument = command.partition(" ")
        level, _, mode = argument.partition(" ")
        if name == "mp_gamemode" and not self.second:
            self.commands.append(command)
            if not argument:
                return f'"mp_gamemode" = "{self.mode}"\n game replicated\n - Current game mode\n'
            if argument not in self.NAMES:
                return f"Invalid mp_gamemode value '{argument}', keeping old value '{self.mode}'.\n"
            self.mode = argument
            self._tell()
            return ""
        if name in ("map", "changelevel"):
            self.commands.append(command)
            verb = "map load" if name == "map" else "changelevel"
            if level not in self.maps:
                return (
                    f"CModelLoader::Map_IsValid:  No such map 'maps/{level}.bsp'\n"
                    f"{verb} failed: {level} not found\n"
                )
            if name == "map":
                self.fresh_starts += 1
                self.mode = mode if mode in self.MODES else "coop"
            self._change(level)
            self._tell()
            return ""
        return super()._run(command)


class GarrysModSimulator(SourceSimulator):
    def __init__(self, **settings: Any) -> None:
        settings.setdefault("identity", ("garrysmod", "Sandbox", 4000, "2026.04.29"))
        super().__init__(game="css", maps=("gm_construct", "gm_flatgrass"), **settings)
        self.scripts = False
        self.refuses_tls = True
        #: Name -> title, and whether the game's menu shows it.
        self.modes = {
            "base": ("Base", False),
            "sandbox": ("Sandbox", True),
            "terrortown": ("Trouble in Terrorist Town", True),
        }
        #: Whether the server runs Lua from the console.
        self.lua = True
        self.running = self.chosen = "sandbox"
        self._tell()

    def _match(self) -> MatchCommands:
        return MatchCommands(values={})

    def _tell(self) -> None:
        assert self.identity is not None
        folder, _, app_id, version = self.identity
        self.identity = (folder, self.modes[self.running][0], app_id, version)
        self.tags = f" gm:{self.running} gmc:other ver:261203"

    def _run(self, command: str) -> str:
        name, _, argument = command.partition(" ")
        if name == "gamemode":
            self.commands.append(command)
            if not argument:
                return f'"gamemode" = "{self.chosen}" ( def. "sandbox" )\n - The current gamemode\n'
            if argument not in self.modes:
                return f"Couldn't change active gamemode - '{argument}' not found\n"
            self.chosen = argument
            return f"Changing gamemode to {self.modes[argument][0]} ({argument})\n"
        if name == "lua_run" and self.lua:
            self.commands.append(command)
            return f"> {argument}...\n" + "".join(f"{line}\n" for line in self._lua(argument))
        answer = super()._run(command)
        if name == "changelevel" and self.map_changes and argument == self.current_map:
            self.running = self.chosen
            self._tell()
        return answer

    def _lua(self, code: str) -> list[str]:
        """The lines LANPilot sends, and nothing else."""
        if "engine.GetGamemodes" in code:
            return [
                f"LANPilot gamemode {name} {title}"
                for name, (title, shown) in self.modes.items()
                if shown
            ]
        if "player.GetAll" in code:
            return [
                f"LANPilot player {p.userid} {1001 if p.bot else p.team} {p.frags} "
                f"{0 if p.bot else p.ping} {'Unassigned' if p.bot else 'Terrorists'}"
                for p in self.player_commands.roster
            ]
        return ["[ERROR] lua_run:1: unexpected symbol"]


class JabroniBrawlSimulator(SourceSimulator):
    TAGS: Mapping[str, str] = {
        "battleroyale": "br",
        "deathmatch": "dm",
        "teammission": "cp",
        "hazardcourse": "hz",
    }

    def __init__(self, **settings: Any) -> None:
        settings.setdefault("identity", ("jbep3", "Jabroni Brawl: Episode 3", 0, "180"))
        maps = ("crossfire", "jb_well", "my_arena", "test_jbgo")
        super().__init__(game="css", maps=maps, **settings)
        self.scripts = False
        self.running = self.chosen = "battleroyale"
        self._tell()

    def _bots(self) -> BotCommands:
        return BotCommands(self.player_commands.roster, prefix="jb_bot_")

    def _match(self) -> MatchCommands:
        return MatchCommands(VARIABLE, steered=True)

    def _tell(self) -> None:
        self.tags = f"gm:{self.TAGS[self.running]},empty,insecure"

    def _run(self, command: str) -> str:
        name, _, argument = command.partition(" ")
        if name == "jb_sv_gamemode":
            self.commands.append(command)
            if not argument:
                return f'"jb_sv_gamemode" = "{self.chosen}" game archive notify replicated\n'
            if argument in self.TAGS:
                self.chosen = argument
            return f"Next level game mode will be: {self.chosen}\n"
        if name == "maps":
            self.commands.append(command)
            return "-------------\n" + "".join(f" PENDING: {item}.bsp\n" for item in self.maps)
        if name == "bot_kick" and self.bot_commands is not None:
            self.commands.append(command)
            return ""  # there for bots of another kind
        if name == "changelevel" and argument not in self.maps:
            self.commands.append(command)
            return f"changelevel failed: {argument} not found\n"
        answer = super()._run(command)
        if name == "kickid" and self.bot_commands is not None:
            self.bot_commands.map_loaded()  # a new bot comes for one that was kicked
        return answer

    def _change(self, name: str) -> str:
        self.running = self.chosen
        self._tell()
        return super()._change(name)


class ConflictVietnamSimulator(SourceSimulator):
    NAMES: Mapping[tuple[str, str], str] = {
        ("0", "0"): "Classic | TeamDeathmatch",
        ("0", "3"): "Classic | Conquest",
        ("0", "12"): "Classic | Skirmish(unused)",
        ("4", "0"): "Zombies | Zombies",
    }

    def __init__(self, **settings: Any) -> None:
        settings.setdefault("identity", ("vietnam", self.NAMES["0", "0"], 29070, "1.38.0.0"))
        super().__init__(game="css", maps=("mcv_siege", "mcv_camp", "mcv_ruins"), **settings)
        self.values = {"game_type": "0", "game_mode": "0"}

    def _bots(self) -> None:
        return None

    def _run(self, command: str) -> str:
        name, _, argument = command.partition(" ")
        if name in self.values and argument:
            self.commands.append(command)
            self.values[name] = argument
        else:
            super()._run(command)
        return ""

    def _change(self, name: str) -> str:
        assert self.identity is not None
        folder, _, app_id, version = self.identity
        chosen = self.NAMES[self.values["game_type"], self.values["game_mode"]]
        self.identity = (folder, chosen, app_id, version)
        return super()._change(name)
