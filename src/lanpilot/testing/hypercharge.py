"""A simulator of HYPERCHARGE: Unboxed's console socket, the way the measured server answered
(docs/games/hypercharge.md).

    async with HyperchargeSimulator() as server:
        adapter = HyperchargeAdapter(HyperchargeConnection(host="127.0.0.1", port=server.port))

* What has arrived when a frame begins is one command, so two in quick succession become one.
* Every connection gets the answers of all others. ``news`` are lines of the game that come before
  every answer.
* ``servertravel`` keeps the options of the map before, ``open`` does not, and throws people out.
  ``loading`` more questions are answered from the level between two maps.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from dataclasses import dataclass
from types import TracebackType
from typing import Self

LOOPBACK = "127.0.0.1"
MODES = {
    "WV": ("UBGameModeWaves", "Waves"),
    "SV": ("UBGameModeSurvival", "Survival"),
    "DM": ("UBGameModePvP", "Deathmatch"),
    "TDM": ("UBGameModePvP", "Deathmatch"),
    "PL": ("UBGameModePlague", "Plague"),
    "ZO": ("UBGameModeZones", "Zones"),
    "CTB": ("UBGameModeCTB", "CTB"),
    "FR": ("UBGameModeFreeRoam", "FreeRoam"),
    "SA": ("UBGameModeSpinnerArena", "SpinnerArena"),
    "TB": ("UBGameModeTankBattle", "TankBattle"),
}
LEVELS = ("Easy", "Normal", "Hard", "Nightmare")
FLAGS = ("TeamPlay", "AutoBots")
CLASSES = {
    "UBGameMode": "mode",
    "UBGameSession": "UBGameSession",
    "UBGameState": "UBGameState",
}


@dataclass
class Toy:
    """Somebody on the server."""

    name: str
    bot: bool = False
    score: int = 0
    ping: int = 0
    team: str = "Invalid"
    #: Nobody any more, but still in the list.
    gone: bool = False


class HyperchargeSimulator:
    def __init__(self, *, frame: float = 0.01) -> None:
        self.frame = frame
        self.port = 0
        self.map = "/Game/Maps/Garden/Garden"
        self.options = {"Name": "Player", "Game": "WV", "Difficulty": "1", "MaxPlayers": "4"}
        self.players: list[Toy] = []
        self.news: list[tuple[str, str]] = []
        self.commands: list[str] = []
        #: Names of properties the server does not have.
        self.missing: set[str] = set()
        self.loading = 0
        self.deaf = False
        #: Sent instead of an answer.
        self.garbage: bytes | None = None
        self.stopped = False
        self._server: asyncio.Server | None = None
        self._writers: dict[asyncio.StreamWriter, None] = {}

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._client, LOOPBACK, 0)
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.stop()

    def stop(self) -> None:
        if self._server is not None:
            self._server.close()
        for writer in list(self._writers):
            writer.close()

    @property
    def connections(self) -> int:
        return len(self._writers)

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers[writer] = None
        try:
            while True:
                await asyncio.sleep(self.frame)
                data = await reader.read(65536)
                if not data:
                    break
                if self.deaf:
                    continue
                command = data.decode("ascii", "replace")
                lines = [*self.news, *self._carry_out(command)]
                answer = b"".join(
                    json.dumps({"D": text, "C": category, "V": 5}).encode() + b"\0"
                    for category, text in lines
                )
                for other in list(self._writers):
                    other.write(self.garbage if self.garbage is not None else answer)
                if self.stopped:
                    self.stop()
        except ConnectionError:
            pass
        finally:
            self._writers.pop(writer, None)
            with contextlib.suppress(ConnectionError):
                writer.close()

    def _carry_out(self, command: str) -> list[tuple[str, str]]:
        word, _, rest = command.partition(" ")
        if word != "getall":
            self.commands.append(command)
        match word.lower():
            case "getall":
                class_name, _, name = rest.split("\n")[0].partition(" ")
                return self._getall(class_name, name.split(" ")[0])
            case "servertravel" | "open":
                return self._travel(rest, keep=word == "servertravel")
            case "quit":
                self.stopped = True
        return []

    def _travel(self, url: str, *, keep: bool) -> list[tuple[str, str]]:
        path, *options = url.split("?")
        if not path.startswith("/Game/Maps/") or "Gone" in path:
            text = f"ERROR: The map '{path}' is either short package name or does not exist."
            return [("None", text)]
        self.map = path
        if not keep:
            self.options = {}
            self.players = []
        for option in options:
            name, _, value = option.partition("=")
            self.options[name] = value
        return []

    def _getall(self, class_name: str, name: str) -> list[tuple[str, str]]:
        level = self.map
        if self.loading:
            self.loading -= 1
            level = "/Game/Maps/Transition"
        place = f"{level}.{level.rpartition('/')[2]}:PersistentLevel."
        kind, title = MODES[self.options["Game"]]
        if class_name == "UBPlayerState":
            return [
                ("None", f"{n}) UBPlayerState {place}UBPlayerState_{21470 + n}.{name} = {value}")
                for n, toy in enumerate(self.players)
                if (value := self._of_player(toy, name)) is not None
            ]
        if class_name not in CLASSES:
            return [("LogExec", f"Unrecognized class {class_name}")]
        values = {
            "NumPlayers": sum(not toy.bot and not toy.gone for toy in self.players),
            "OptionsString": "".join(
                f"?{key}={value}" if value or key not in FLAGS else f"?{key}"
                for key, value in self.options.items()
            ),
            "MaxPlayers": self.options.get("MaxPlayers", "4"),
            "CurrentMode": title,
            "bIsTeamPlay": kind == "UBGameModeCTB"
            or (kind == "UBGameModePvP" and "TeamPlay" in self.options),
            "Difficulty": LEVELS[int(self.options.get("Difficulty", "1"))],
            "CurrentWave": 0 if self.options["Game"] in {"WV", "SV"} else 255,
        }
        shown_kind = kind if class_name == "UBGameMode" else class_name
        # Without the property, the server prints the object alone.
        value = f".{name} = {values[name]}" if name in values and name not in self.missing else ""
        return [("None", f"0) {shown_kind} {place}{shown_kind}_2147{value}")]

    @staticmethod
    def _of_player(toy: Toy, name: str) -> str | None:
        return {
            "PlayerNamePrivate": toy.name,
            "bIsABot": str(toy.bot),
            "Owner": "None" if toy.gone else f"UBPlayerController'{toy.name}'",
            "Ping": str(toy.ping),
            "Team": toy.team,
            "Scores": f"(Score={toy.score},Deaths=1,Infections=0,Rank=0,Award=None,Wins=0)",
        }.get(name)
