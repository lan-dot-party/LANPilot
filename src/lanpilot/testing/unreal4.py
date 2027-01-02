"""Simulators of Insurgency: Sandstorm and Operation: Harsh Doorstop servers for tests.

They behave like the measured servers (docs/games/unreal4.md, docs/protocols/unreal4.md): the Steam
query (UDP, off with ``query = False``) and RCON, which ignores an empty command and answers the
others in their order.

* ``SandstormSimulator`` cuts answers into packets of 8178 bytes and has no game to ask while
  ``loading`` is true.
* ``HarshDoorstopSimulator`` sends nothing for a command without output, ignores a map change while
  ``loading`` is true, and removes the bots of a server that may sleep.
* ``MordhauSimulator`` answers once per command and closes the connection when two packets arrive
  together. ``info`` and the query tell titles; with ``german`` some are German, as on the real
  server.
* ``SquadSimulator`` and ``Squad44Simulator`` answer in order, in packets of 4080 bytes, not at all
  to an unknown command, and close the connection on a wrong password. At most five connections
  stay open. ``chatter`` and the errors of Squad arrive as packets of type 1.
"""

from __future__ import annotations

import json
import re
import shlex

from lanpilot.games.unreal4.mordhau import GAME_TYPES, STOCK_MAPS
from lanpilot.games.unreal4.squad import SQUAD44_MAPS
from lanpilot.testing.survival import (
    A2S_QUERY,
    CHALLENGE,
    NoAnswer,
    RconSimulator,
    a2s_info,
)

SCENARIOS = {
    "Scenario_Hideout_Checkpoint_Security": (
        "Town",
        "Class'/Script/Insurgency.INSCheckpointGameMode'",
    ),
    "Scenario_Hideout_Push_Insurgents": ("Town", "Class'/Script/Insurgency.INSPushGameMode'"),
    "Scenario_Hideout_Tutorial": (
        "Town",
        "Class'/Game/Maps/Dev/BP_CheckpointTutorial.BP_CheckpointTutorial_C'",
    ),
    "Scenario_Farmhouse_Range": ("Farmhouse", "Class'/Script/Insurgency.INSRangeMode'"),
    "Scenario_Farmhouse_Skirmish": (
        "Farmhouse",
        "BlueprintGeneratedClass'/Game/Modes/BP_SkirmishGameMode.BP_SkirmishGameMode_C'",
    ),
    "Scenario_Farmhouse_Team_Deathmatch": (
        "Farmhouse",
        "Class'/Script/Insurgency.INSTeamDeathmatchGameMode'",
    ),
}


class SandstormSimulator(RconSimulator):
    mirrors = False
    split_at = 8178

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        scenarios: dict[str, tuple[str, str]] | None = None,
    ) -> None:
        """``players``: name -> net id; ``scenarios``: name -> level and class of the game type."""
        super().__init__(password, dict(players or {}))
        self.scenarios = dict(scenarios or SCENARIOS)
        self.scenario = next(iter(self.scenarios))
        self.loading = False
        self.rounds = 0
        self.travels: list[str] = []

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or not data.startswith(A2S_QUERY):
            return None
        level = self.scenarios[self.scenario][0]
        count, most = len(self.players), self.max_players
        tags = "V:374269,S:523,MatchServer_b:false"
        return a2s_info("My Sandstorm", level, "sandstorm", count, most, "1.1.0.0", tags)

    def run(self, command: str) -> str:
        name, _, rest = command.partition(" ")
        if name in ("gamemodeproperty", "listplayers") and self.loading:
            return "No active gamemode." if name == "gamemodeproperty" else "Invalid gamestate"
        if name == "travelscenario" and self.loading:
            return "No available world"
        if name == "listplayers":
            heading = (
                "ID\t | Name\t\t\t\t | NetID\t\t\t | IP\t\t\t | Score\t\t |\n" + "=" * 79 + "\n"
            )
            soldier = "0\t | Rifleman\t | None:INVALID\t | \t | 0\t | "
            rows = "".join(
                f"{number}\t | {who}\t\t\t | {key}\t | 192.0.2.7\t | {number * 10}\t | "
                for number, (who, key) in enumerate(self.players.items(), 1)
            )
            return heading + (soldier + rows if rows else "")
        if command == "gamemodeproperty MultiplayerScenario":
            path = f"/Game/Scenarios/{self.scenario}.{self.scenario}"
            return f"MultiplayerScenario = \"ScenarioMultiplayer'{path}'\""
        if name == "gamemodeproperty":
            return f'{rest} = "{len(self.players)}"'
        if name == "scenarios":
            return "".join(
                f"{key} (level: {level}, gamemode: {mode})\n"
                for key, (level, mode) in self.scenarios.items()
            )
        if name == "travelscenario":
            if rest not in self.scenarios:
                return f'Scenario "{rest}" not found'
            self.scenario = rest
            self.travels.append(rest)
            return f'Travelling to "/Game/Maps/X?Scenario={rest}"'
        if name in ("kick", "permban"):
            wanted, _, reason = rest.partition(" ")
            gone = self.remove(wanted, reason)
            if gone is None:
                return f'Could not find player matching "{wanted}"'
            if name == "permban":
                self.banned[gone] = reason
        elif name == "say":
            self.messages.append(rest)
        elif name == "restartround":
            self.rounds += 1
        elif name == "help":
            return (
                "Listing all commands.\n\thelp [command substring]\n\t\tDisplays a list of "
                "commands.\n\tlistplayers \n\t\tLists players currently connected to the server.\n"
            )
        return ""


MAPS = {
    "OmahaBeach": "Omaha Beach",
    "Carentan": "Carentan",
    "Carentan_Skirmish_Church": "Church",
    "LamDong": "",
    "WorkshopMap": "Somebody's Map",
}


class HarshDoorstopSimulator(RconSimulator):
    mirrors = False
    answers_empty = False

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "My Harsh Doorstop",
    ) -> None:
        """``players``: name -> Steam id."""
        super().__init__(password, dict(players or {}))
        self.name = name
        self.numbers = {who: 256 + at for at, who in enumerate(self.players)}
        self.bots: list[int] = []
        self._next = 256 + len(self.players)
        self.map = "OmahaBeach"
        self.loading = False
        self.sleeps = True
        self.travels: list[str] = []

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or not data.startswith(A2S_QUERY):
            return None
        if data[len(A2S_QUERY) :] != CHALLENGE:
            return b"\xff\xff\xff\xffA" + CHALLENGE
        count, most = len(self.players), self.max_players
        title = MAPS[self.map] or self.map
        return a2s_info(self.name, title, "Harsh Doorstop", count, most, "1.0.0.0", "BUILDID:91")

    def _status(self) -> str:
        title = MAPS[self.map]
        shown = "Untitled_2" if self.loading else f"{title} [{self.map}]" if title else self.map
        asleep = self.sleeps and not self.players
        line = "=" * 40
        text = (
            f"\n\n{line}\nServer Name: {self.name}\nLocal Address: 0.0.0.0:7777\nMap: {shown}\n"
            "Game Mode: Advance and Secure [BP_HDGame_AdvanceAndSecure_C]\n"
            f"Is In Hibernation Mode: {'Yes' if asleep else 'No'}\nMatch State: InProgress\n"
            f"Session State: InProgress\n{len(self.players)} Human Players, {len(self.bots)} Bots, "
            f"0 Spectators\n{line}\n"
        )
        rows = [(self.numbers[who], who, key) for who, key in self.players.items()]
        rows += [(number, f"Bot {number - 255}", "BOT") for number in self.bots]
        if rows:
            text += "Id #\tPlayer Name" + " " * 32 + "Unique Net Id\n"
            text += "".join(f"{number}\t{who:<40}{key:>16}\n" for number, who, key in rows)
            text += line + "\n"
        return text

    def run(self, command: str) -> str:
        words = shlex.split(command) if command.startswith(("kick", "ban")) else command.split()
        name, arguments = words[0].lower() if words else "", words[1:]
        if self.sleeps and not self.players:
            self.bots.clear()
        if name == "status":
            return self._status()
        if name == "bot.autofill":
            return 'Bot.Autofill = "-1"      LastSetBy: Constructor\n'
        if name == "net.allowserverhibernation" and arguments:
            self.sleeps = arguments[0] != "0"
            return f'net.AllowServerHibernation = "{"true" if self.sleeps else "false"}"\n'
        if command == "getall DFGameSession MaxPlayers":
            path = "0) HDGameSession /X.X:PersistentLevel.HDGameSession_1"
            return f"{path}.MaxPlayers = {self.max_players}\n"
        if name == "servertravel":
            if arguments[0] not in MAPS:
                return (
                    f"ERROR: The map '{arguments[0]}' is either short package name or does not "
                    "exist.\n"
                )
            if not self.loading:
                self.map = arguments[0]
                self.travels.append(self.map)
            return ""
        if name in ("kickid", "banid"):
            return self._remove(name == "banid", int(arguments[0]), " ".join(arguments[1:2]))
        if name == "addbots":
            for _ in range(int(arguments[0])):
                self.bots.append(self._next)
                self._next += 1
            return ""
        if name == "say":
            self.messages.append(re.sub(r"^\S+ ", "", command))
            return ""
        return f"Command not recognized: {command}"

    def _remove(self, ban: bool, number: int, reason: str) -> str:
        done = "banned" if ban else "kicked"
        good = (
            f"Player with id number '{number}' was successfully {done} from the server with reason "
            f"'{reason}'\n"
        )
        if number in self.bots and not ban:
            self.bots.remove(number)
            return good
        who = next((name for name, at in self.numbers.items() if at == number), "")
        if self.remove(who, reason) is None:
            return (
                f"Failed to {done[:-2]} specified player by id number with reason '{reason}', no "
                f"player with the id number '{number}' exists or the {done[:-2]} operation has "
                "failed!\n"
            )
        if ban:
            self.banned[who] = reason
        return good


# --- MORDHAU --------------------------------------------------------------------------------

GERMAN = {"Mountain Peak": "Berggipfel", "Highlands": "Hochland", "Cortile": "Kortil"}
MORDHAU_FILES = {
    f"{code}_{rest}": title for rest, (title, codes) in STOCK_MAPS.items() for code in codes.split()
}
MORDHAU_HELP = """alive
listen <Type>
This command will allow you to toggle listening for broadcasted data from the server
Supported types: allon, alloff, login
listenstatus
banlist
info
playerlist
maplist
addmap <MapName> <ArrayIndex> <UpdateConfig>
removemap <MapName> <UpdateConfig>
addbots <Amount> [Team]
removebots <Amount> [Team]
changelevel <LevelName>
say <Message> - Send a generic message as the server
kick <PlayerName|PlayFabID> <Reason>
ban <PlayFabID> <Minutes> <Reason>
shutdown
"""


class MordhauSimulator(RconSimulator):
    one_at_a_time = True
    closes_together = True
    login_first = False

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "My MORDHAU",
        german: bool = False,
    ) -> None:
        """``players``: name -> PlayFab id. ``german``: the titles of the real server."""
        super().__init__(password, dict(players or {}))
        self.name = name
        self.german = german
        self.map = "FFA_ThePit"
        #: Maps that do not come with the game: file name -> title.
        self.extra: dict[str, str] = {}
        self.bots = 0
        #: The order of the maps now, and in Game.ini.
        self.rotation = ["FFA_Camp", "TDM_Camp"]
        self.config = list(self.rotation)
        self.travels: list[str] = []
        self.queries = 0

    def title(self, key: str) -> str:
        title = self.extra.get(key) or MORDHAU_FILES[key]
        if not self.german:
            return title
        base, _, rest = title.partition(" (")
        base = GERMAN.get(base, base)
        return (
            base
            if not rest
            else f"{base} ({(rest[0].upper() + rest[1:]).replace('players', 'Spieler')}"
        )

    def answer_query(self, data: bytes) -> bytes | None:
        self.queries += data.startswith(A2S_QUERY)
        if not self.query or not data.startswith(A2S_QUERY):
            return None
        count, most = len(self.players), self.max_players
        kind = GAME_TYPES[self.map.partition("_")[0]]
        tags = f"C:1035,B:{self.bots},N:{kind}"
        title = self.title(self.map)
        return a2s_info(self.name, title, "mordhau", count, most, "702625635", tags)

    def _info(self) -> str:
        code = self.map.partition("_")[0]
        return (
            f"HostName: box\nServerName: {self.name}\nVersion: Release 26, Revision 25635, "
            f"Enforced 1, Release Ver: 7\nGameMode: {GAME_TYPES[code]}\n"
            f"Map: {self.title(self.map)}\n"
        )

    def _playerlist(self) -> str:
        if not self.players and not self.bots:
            return "There are currently no players present"
        rows = [f"{key}, {who}, 35 ms, team 1" for who, key in self.players.items()]
        return "\n".join(rows + ([f"There are {self.bots} bots."] if self.bots else []))

    def run(self, command: str) -> str:
        name, _, rest = command.partition(" ")
        arguments = rest.split()
        if name == "info":
            return self._info()
        if name == "playerlist":
            return self._playerlist()
        if name == "maplist":
            lines = [f"{at}: {key}" for at, key in enumerate(self.rotation)]
            return "\n".join(lines) or "No entries found in map rotation."
        if name == "addmap" and len(arguments) == 3:
            return self._add(arguments[0], int(arguments[1]), arguments[2] == "true")
        if name == "removemap" and len(arguments) == 2:
            return self._take(arguments[0], arguments[1] == "true")
        if name == "changelevel":
            if rest not in MORDHAU_FILES and rest not in self.extra:
                return "Failed to change level"
            self.map, self.bots, self.rotation = rest, 0, list(self.config)
            self.travels.append(rest)
            return "Successfully changed level"
        if name in ("addbots", "removebots"):
            self.bots = max(self.bots + int(arguments[0]) * (1 if name == "addbots" else -1), 0)
            return f"There are now {self.bots} bots."
        if name in ("kick", "ban"):
            return self._remove(name == "ban", rest)
        if name == "say":
            self.messages.append(rest)
            return "Processed say command successfully for 0 clients"
        if name == "help":
            return MORDHAU_HELP
        return f'Unknown command "{name}"\n'

    def _add(self, key: str, place: int, config: bool) -> str:
        self.rotation.insert(place, key)
        text = f"Added {key} to map rotation at index {place}."
        if config:
            self.config.insert(place, key)
            text += f"\nConfig: {text}"
        return text

    def _take(self, key: str, config: bool) -> str:
        count = self.rotation.count(key)
        self.rotation = [item for item in self.rotation if item != key]
        text = f"Removed all entries of {key} from map rotation ({count} removed)"
        if config:
            self.config = [item for item in self.config if item != key]
            text += f"\nConfig: {text}"
        return text

    def _remove(self, ban: bool, rest: str) -> str:
        wanted, _, reason = rest.partition(" ")
        if ban:
            reason = reason.partition(" ")[2]  # the minutes come first
        gone = self.remove(wanted, reason)
        if ban:
            self.banned[gone or wanted] = reason
            return "Ban processed successfully"
        return "Kick processed successfully" if gone else "Invalid PlayFab ID"


# --- Squad and Squad 44 ---------------------------------------------------------------------


class _SquadConsole(RconSimulator):
    """What the consoles of both games share."""

    answers_empty = True
    split_at = 4080
    refused_closes = True
    empty_mirrored = True
    mirror_tail = b"\x00\x00\x00\x01\x00\x00\x00"
    max_connections = 5
    #: Whether an error is sent once more as a packet of type 1.
    echoes_errors = False
    COMMANDS = ""

    def __init__(self, password: str, players: dict[str, str]) -> None:
        super().__init__(password, players)
        self.travels: list[str] = []
        self.restarts = 0
        #: Texts of players' chat that arrive with every answer.
        self.chatter: list[str] = []
        self.next = ""

    def extra_packets(self, command: str, answer: str) -> list[tuple[int, int, str]]:
        found = [(0, 1, text) for text in self.chatter]
        if self.echoes_errors and answer.startswith("ERROR"):
            found.append((0, 1, answer))
        return found

    def _list(self, rows: list[str]) -> str:
        return "\n".join(rows)

    def run(self, command: str) -> str:
        name, _, rest = command.partition(" ")
        key = name.lower()
        if key == "listplayers":
            return self._players()
        if key in ("adminkickbyid", "adminbanbyid"):
            return self._remove(key == "adminbanbyid", rest)
        if key == "adminbroadcast":
            if not rest:
                return (
                    "Missing argument 0: (Message). "
                    'Use "ShowCommandInfo AdminBroadcast" to get info on this command.'
                )
            self.messages.append(rest.removesuffix('"'))
            return f"Message broadcasted {rest.removesuffix(chr(34))}"
        if key == "adminrestartmatch":
            self.restarts += 1
            self.next = ""
            return "Game restarted"
        if key == "listcommands":
            return self.COMMANDS
        return self.game(key, rest)

    def game(self, key: str, rest: str) -> str:
        raise NoAnswer

    def _players(self) -> str:
        raise NotImplementedError

    def _remove(self, ban: bool, rest: str) -> str:
        number, _, reason = rest.partition(" ")
        if ban:
            reason = reason.removeprefix('"0" ')
        who = list(self.players)
        if not number.isdigit() or int(number) >= len(who):
            return f"ERROR: Unable to find player with id ({number})"
        name = who[int(number)]
        key = self.players[name]
        self.remove(name, reason)
        if ban:
            self.banned[name] = reason
        what = "Banned" if ban else "Kicked"
        return f"{what} player {number}. [Online IDs= steam: {key}] {name}"


SQUAD_LAYERS = (
    "AlBasrah_AAS_v1",
    "AlBasrah_RAAS_v2",
    "Fallujah_AAS_v1",
    "Sumari_AAS_v1",
    "Sanxian_RAAS_v2_CL",
    "Automation_Test_AAS_v1",
)
SQUAD_COMMANDS = """AdminKickById <PlayerId> <KickReason> (Kicks a player with Id from the server)
AdminBanById <PlayerId> <BanDuration> <BanReason> (Bans a player with Id from the server)
AdminBroadcast <Message> (Broadcast a message to all players)
AdminRestartMatch (Restarts the current match)
ShowNextMap (Ask the server what the next level & layer are)
AdminKillServer <Force [0|1]> (Tells the server to stop execution)
AdminSetServerPassword <Password> (Set the password for a server or use "" to remove it)
ListPlayers (List player ids with associated player name and SteamId)
"""


class SquadSimulator(_SquadConsole):
    echoes_errors = True
    COMMANDS = (
        SQUAD_COMMANDS
        + "AdminChangeLayer <LayerName> (Change layer)\n"
        + "AdminSetNextLayer <LayerName> (Set the next layer)\n"
        + "AdminClearNextLayer (Clear the next layer)\n"
        + "ListLayers (List the layers)\n"
    )

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "My Squad",
        layers: tuple[str, ...] = SQUAD_LAYERS,
    ) -> None:
        """``players``: name -> Steam id; "" for somebody without any id."""
        super().__init__(password, dict(players or {}))
        self.name = name
        self.layers = layers
        self.layer = layers[0]
        self.has_password = True
        #: Replaces the JSON of ShowServerInfo when set.
        self.info: str | None = None
        #: The map ShowServerInfo still names after a change (it lags behind); None: the right one.
        self.lagging: str | None = None

    def _players(self) -> str:
        rows = []
        for number, (who, key) in enumerate(self.players.items()):
            eos = (who.encode().hex() * 2)[:32].ljust(32, "0")  # stays when the numbers change
            ids = f"EOS: {eos} steam: {key}" if key else "INVALID"
            rows.append(
                f"ID: {number} | Online IDs: {ids} | Name: {who} | Team ID: 1 | Party ID: N/A | "
                "Squad ID: N/A | Is Leader: False | Role: USA_Rifleman_01 | Vehicle: None"
            )
        old = f"ID: 3 | Online IDs: EOS: {3:032x} | Since Disconnect: 01m.02s | Name: Old"
        return self._list(
            [
                "----- Active Players -----",
                *rows,
                "----- Recently Disconnected Players [Max of 15] -----",
                old,
            ]
        )

    def _state(self) -> str:
        if self.info is not None:
            return self.info
        mode = self.layer.split("_")[1]
        return json.dumps(
            {
                "MaxPlayers": self.max_players,
                "GameMode_s": mode,
                "MapName_s": self.lagging or self.layer,
                "ServerName_s": self.name,
                "Password_b": self.has_password,
                "PlayerCount_I": str(len(self.players)),
            }
        )

    def game(self, key: str, rest: str) -> str:
        if key == "showserverinfo":
            return self._state()
        if key == "listlayers":
            return self._list(["List of available layers :", *self.layers])
        if key == "showcurrentmap":
            level = self.layer.partition("_")[0]
            return f"Current level is {level}, layer is {self.layer}, factions USA GFI"
        if key == "shownextmap":
            if not self.next:
                return "Next map is not defined"
            level = self.next.partition("_")[0]
            return f"Next level is {level}, layer is {self.next}, factions USMC MEI"
        if key == "adminsetnextlayer":
            if rest not in self.layers:
                return f"ERROR: Unable to set next layer : layer Not Found : {rest}"
            self.next = rest
            return f"Set next layer to {rest}"
        if key == "adminclearnextlayer":
            self.next = ""
            return ""
        if key == "adminchangelayer":
            if rest not in self.layers:
                return f"ERROR: Unable to change layer : layer Not Found : {rest}"
            self.layer, self.next = rest, ""
            self.travels.append(rest)
            return f"Change layer to {rest}"
        raise NoAnswer


SQUAD44_NAMES = tuple(
    f"{place} {kind}" for place, kinds in SQUAD44_MAPS.items() for kind in kinds.split(", ")
)


class Squad44Simulator(_SquadConsole):
    COMMANDS = (
        SQUAD_COMMANDS
        + "AdminChangeMap <MapName> (Change map)\n"
        + "AdminSetNextMap <MapName> (Set the next map)\n"
    )

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "My Squad 44",
    ) -> None:
        """``players``: name -> Steam id."""
        super().__init__(password, dict(players or {}))
        self.name = name
        self.map = "Veghel Offensive Random 01"
        #: Whether ListPlayers adds the team and squad behind the name.
        self.with_team = False
        self.queries = 0

    def answer_query(self, data: bytes) -> bytes | None:
        if not data.startswith(A2S_QUERY):
            return None
        self.queries += 1
        if not self.query:
            return None
        if data[len(A2S_QUERY) :] != CHALLENGE:
            return b"\xff\xff\xff\xffA" + CHALLENGE
        count, most = len(self.players), self.max_players
        return a2s_info(
            self.name, self.map, "postscriptum", count, most, "1.0.0.0", "", private=False
        )

    def _players(self) -> str:
        tail = " | Team ID: 1 | Squad ID: N/A" if self.with_team else ""
        rows = [
            f"ID: {number} | SteamID: {key} | Name: {who}{tail}\n"
            for number, (who, key) in enumerate(self.players.items())
        ]
        return (
            "----- Active Players -----\n\n"
            + "\n".join(rows)
            + "\n----- Recently Disconnected Players [Max of 15] -----"
        )

    def game(self, key: str, rest: str) -> str:
        known = rest in SQUAD44_NAMES or rest == self.map
        if key == "shownextmap":
            return f"Current map is {self.map}, Next map is {self.next}"
        if key == "adminsetnextmap":
            if not known:
                return f"ERROR: Unable to find a map using provided mapname {rest}"
            self.next = rest
            return f"Set next map to {rest}"
        if key == "adminchangemap":
            if not known:
                return f"ERROR: Unable to find a map using provided mapname {rest}"
            if self.players:  # with nobody online, the match cannot end
                self.map, self.next = rest, ""
                self.travels.append(rest)
            else:
                self.next = rest
            return f"Changed map to {rest}"
        raise NoAnswer
