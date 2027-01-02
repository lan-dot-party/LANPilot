"""Killing Floor 2 (Unreal Engine 3): status and control over the game's WebAdmin.

The WebAdmin descends from the one of Unreal Tournament 3, so most of it is shared
(:mod:`lanpilot.games.unreal.ue3admin`). Protocol facts and how they were measured:
docs/games/killing-floor-2.md. What to know:

* The WebAdmin is off until ``bEnabled=true`` is set in ``KFWeb.ini``. It takes the credentials
  with every request (HTTP Basic), whatever ``bHttpAuth`` says.
* The pages show titles; the file name of the map and the class of the game type are in the
  ``title`` of the element, with other upper and lower case than in the map list.
* The map cycle is written to the server's configuration by the page "Map Cycles". A list whose
  form is longer than 4096 characters is ignored without a word.
* The server goes on behind the map of the cycle it chose last (``MapCycleIndex``), or, as long as
  it has not chosen one since it was started, behind the running map. Players may vote for another.
* A kick only asks the player's game to leave, so LANPilot looks whether the player is gone.
* The console refuses ``say`` and ``set`` with the game's own configuration, so the chat has a page
  of its own.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from ipaddress import IPv4Network
from typing import ClassVar
from urllib.parse import quote_plus

from pydantic import Field, SecretStr

from lanpilot.core.adapters import (
    AdapterError,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    DiscoveredServer,
    MapRef,
    Player,
    ProtocolError,
    Rotation,
    RotationFile,
    RotationScope,
    RotationStorage,
    ServerStatus,
)
from lanpilot.core.transports.uweb import ENCODING, Page, UWebAdmin, read_lines, read_page, table
from lanpilot.games.common import find_by_a2s, shown
from lanpilot.games.unreal.commands import KF2_COMMANDS
from lanpilot.games.unreal.common import (
    GAME_CLASS,
    KICK_SECONDS,
    MAP_NAME,
    MAX_NAME_LENGTH,
    STILL_THERE,
    parse_count,
)
from lanpilot.games.unreal.ue3admin import ROOT, Ue3WebAdmin
from lanpilot.i18n import M

FOLDER = "kf2"  # in the Steam query
QUERY_PORTS = (27015, 27016)
STATUS_PAGE = f"{ROOT}/current/info"  # "/current" only leads there
CYCLE_PAGE = f"{ROOT}/settings/maplist"
PLAYERS = re.compile(r"(\d{1,4})\s*/\s*(\d{1,4})")
CYCLE_INDEX = re.compile(r"\.MapCycleIndex = (-?\d{1,6})")
CYCLE_NUMBER = re.compile(r"\d{1,4}")
MOST_FORM_CHARACTERS = 4000  # MaxLineLength and MaxValueLength of KFWeb.ini are 4096
NO_ID = re.compile(r"_0x0+_")


class KillingFloor2Connection(ConnectionSettings):
    port: int = Field(
        default=8080,
        title=M("WebAdmin port"),
        description=M("ListenPort in KFWeb.ini, where the WebAdmin also needs bEnabled=true."),
        ge=1,
        le=65535,
    )
    username: str = Field(
        default="Admin",
        title=M("WebAdmin user"),
        description=M("With the standard access control the user is Admin."),
        min_length=1,
        max_length=64,
    )
    password: SecretStr = Field(
        title=M("WebAdmin password"),
        description=M("AdminPassword in [Engine.AccessControl] of the server's KFGame.ini."),
    )


class KillingFloor2Adapter(Ue3WebAdmin):
    id = "kf2"
    name = "Killing Floor 2"
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_HARD,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.BAN,
            Capability.CHAT,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.ROTATION,
            Capability.DISCOVER,
        }
    )
    connection_schema = KillingFloor2Connection
    # "Biotics Lab (KF-BioticsLab)"
    map_title = re.compile(r"([^()]{1,100}?)\s*\([^()]*\)\s*")
    ban_action = "banid"
    kick_seconds = KICK_SECONDS
    not_removed = STILL_THERE
    maps_page = f"{ROOT}/current/change+data"
    console_switched_off = M(
        "The WebAdmin's console is switched off (bConsoleEnabled in KFWebAdmin.ini)."
    )
    unplayable_maps = re.compile(r"KF-Default", re.IGNORECASE)
    rotation_storage = RotationStorage.FILE
    rotation_scope = RotationScope.PLAIN
    rotation_takes_next = False
    rotation_hint = M(
        "Players vote for the next map at the end of a match. The server follows the rotation "
        "if nobody votes, or if map voting is switched off."
    )
    image_lookup: ClassVar[Mapping[str, str]] = {"gamebanana": "5306"}

    def __init__(self, connection: ConnectionSettings) -> None:
        assert isinstance(connection, KillingFloor2Connection)  # noqa: S101 - see base class
        web = UWebAdmin(
            connection.host,
            connection.port,
            connection.username,
            connection.password.get_secret_value(),
        )
        super().__init__(connection, web)
        # As the map list writes them; the status page and the cycle write them otherwise.
        self._keys: dict[str, str] = {}

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        found = await find_by_a2s(cls.id, FOLDER, networks, wait, QUERY_PORTS)
        # The answer names the Steam port, not the one of the WebAdmin.
        return [DiscoveredServer(cls.id, item.host, name=item.name) for item in found]

    # --- status and maps -----------------------------------------------------------------

    def _facts(self, page: Page) -> tuple[str, str]:
        key, game_class = page.titles.get("Map", ""), page.titles.get("Game type", "")
        if not MAP_NAME.fullmatch(key) or not GAME_CLASS.fullmatch(game_class):
            raise ProtocolError(M("The WebAdmin's status page has an unexpected format."))
        # "kfgamecontent.KFGameInfo_Survival", in the map list "KFGameContent.…"
        for known in self._game_names:
            if known.lower() == game_class.lower():
                game_class = known
        return self._keys.get(key.lower(), key), game_class

    async def _running(self) -> tuple[str, str]:
        return self._facts(await self._get(STATUS_PAGE))

    async def query(self) -> ServerStatus:
        page = await self._get(STATUS_PAGE)
        key, game_class = self._facts(page)

        def text(name: str) -> str:
            return shown(" ".join(page.definitions.get(name, [])))

        players = PLAYERS.fullmatch(text("Players"))
        details = {M("Wave"): text("Wave"), M("Difficulty"): text("Difficulty")}
        return ServerStatus(
            name=text("Server Name"),
            players=int(players[1]) if players else 0,
            max_players=int(players[2]) if players else 0,
            map=MapRef(key, self._titles.get(key.lower()) or text("Map") or None),
            game_type=self._game_names.get(game_class) or text("Game type") or None,
            details={name: value for name, value in details.items() if value},
        )

    async def list_maps(self) -> Sequence[MapRef]:
        maps = await super().list_maps()
        self._learn(maps)
        return maps

    def remember_maps(self, maps: Sequence[MapRef]) -> None:
        super().remember_maps(maps)
        self._learn(maps)

    def _learn(self, maps: Sequence[MapRef]) -> None:
        self._keys.update({item.key.lower(): item.key for item in maps})

    # --- players and chat ----------------------------------------------------------------

    async def list_players(self) -> Sequence[Player]:
        kills = self._kills(await self._get(STATUS_PAGE))
        people = self._humans(await self._get(f"{ROOT}/current/players"))
        names = [name for name, _ in kills]
        return [
            Player(
                id=key,
                name=name,
                # The scoreboard has no key; its values are matched by a name that is unique.
                score=dict(kills).get(name) if names.count(name) == 1 else None,
                ping=ping,
                # Without an account the server has nothing to ban.
                can_ban=not NO_ID.search(key),
            )
            for key, name, ping, _ in people
        ]

    @staticmethod
    def _kills(page: Page) -> list[tuple[str, int | None]]:
        columns, rows = table(page, "name", "kills")
        return [
            # Cut like the names of the player page, which they are compared with.
            (row[columns["name"]].text[:MAX_NAME_LENGTH], parse_count(row[columns["kills"]].text))
            for row in rows
        ]

    async def ban(self, player: Player, reason: str = "") -> None:
        if NO_ID.search(player.id):
            raise CommandRejectedError(M("This player has no account the server could ban."))
        await super().ban(player, reason)

    async def say(self, message: str) -> None:
        await self._post(f"{ROOT}/current/chat", {"message": message, "teamsay": "-1"})

    # --- the order of the maps -----------------------------------------------------------

    async def _cycle(self) -> tuple[str, tuple[MapRef, ...]]:
        """The number of the active cycle, and its maps."""
        answer = await self._web.get(CYCLE_PAGE)
        page = self._checked(await read_page(answer))
        number = page.inputs.get("maplistidx", "")
        lines = await read_lines(answer, "mapcycle")
        if lines is None or not CYCLE_NUMBER.fullmatch(number):
            raise ProtocolError(M("The WebAdmin's page of map cycles has an unexpected format."))
        names = [line for line in lines if MAP_NAME.fullmatch(line)]
        return number, tuple(MapRef(self._keys.get(name.lower(), name)) for name in names)

    async def read_rotation(self) -> Rotation:
        _, maps = await self._cycle()
        return Rotation("", maps, await self._next(maps))

    async def _next(self, maps: Sequence[MapRef]) -> MapRef | None:
        """The map the server takes if nobody votes."""
        if not maps:
            return None
        try:
            found = CYCLE_INDEX.search(await self.console("getall KFGameInfo MapCycleIndex"))
        except AdapterError:  # the console may be switched off
            return None
        if found is None:
            return None
        place = int(found[1])
        if place < 0:  # it has not chosen a map yet
            running = (await self._running())[0].lower()
            names = [item.key.lower() for item in maps]
            place = names.index(running) if running in names else 0
        return maps[place + 1 if place + 1 < len(maps) else 0]

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        names = [item.key for item in maps]
        if not names or not all(MAP_NAME.fullmatch(name) for name in names):
            raise CommandRejectedError(M("This rotation cannot be sent to the server."))
        text = "\n".join(names)
        if len(quote_plus(text, encoding=ENCODING)) > MOST_FORM_CHARACTERS:
            raise CommandRejectedError(M("The rotation is too long for the game's WebAdmin."))
        number, _ = await self._cycle()
        await self._post(CYCLE_PAGE, {"maplistidx": number, "mapcycle": text, "action": "save"})

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        listed = ",".join(f'"{item.key}"' for item in maps)
        return RotationFile(
            "KFGame.ini",
            f"[KFGame.KFGameInfo]\nGameMapCycles=(Maps=({listed}))\n",
            M(
                "Replace the line GameMapCycles= under [KFGame.KFGameInfo] in the server's "
                "PCServer-KFGame.ini (Linux: LinuxServer-KFGame.ini) while the server is stopped."
            ),
        )

    async def list_commands(self) -> CommandList:
        return KF2_COMMANDS
