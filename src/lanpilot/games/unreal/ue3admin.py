"""The WebAdmin of Unreal Engine 3, as Unreal Tournament 3 and Killing Floor 2 have it.

Status, maps and players come from pages that differ between the games in what they show; the way a
map is changed, a player removed and the console used is the same. Protocol facts:
docs/games/unreal-tournament.md and docs/games/killing-floor-2.md.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Mapping, Sequence
from typing import ClassVar

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ConnectionSettings,
    GameAdapter,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    UnsupportedError,
)
from lanpilot.core.transports.uweb import (
    Cell,
    Page,
    PageNotFoundError,
    UWebAdmin,
    read_lines,
    read_page,
    table,
)
from lanpilot.games.unreal.common import (
    GAME_CLASS,
    MAP_NAME,
    MAX_NAME_LENGTH,
    parse_count,
    split_options,
    valid_options,
)
from lanpilot.i18n import M

ROOT = "/ServerAdmin"
GAME_CLASS_KEY = "game_class"
OPTIONS_KEY = "options"
LINK_SETUP = re.compile(r"\?LinkSetup=[^?]*", re.IGNORECASE)
CHANGING = "changing the current game"
# getPlayerKey(): PlayerID "_" unique id "_" CreationTime, e.g. "257_0x0000000000000000_31.42".
PLAYER_KEY = re.compile(r"[0-9]{1,9}_[0-9A-Za-z]{1,40}_[0-9.]{1,20}")
POLL_SECONDS = 0.5
TEAMS = {"0": "Red", "1": "Blue"}


def team_of(row: Sequence[Cell], columns: Mapping[str, int]) -> str | None:
    """The team in the first column, which has no heading. Deathmatch has none."""
    return TEAMS.get(row[0].text) if columns.get("") == 0 else None


class Ue3WebAdmin(GameAdapter):
    """What the games share. Not registered itself."""

    family = "unreal"
    #: The title in the text of an entry of the map list, which also holds the map's file name.
    map_title: ClassVar[re.Pattern[str]]
    #: What the player page's form calls the ban.
    ban_action: ClassVar[str]
    console_switched_off: ClassVar[str]
    #: How long a player may still be listed after a kick, and what to say if they stay.
    kick_seconds: ClassVar[float] = 0.0
    not_removed: ClassVar[str] = M("The server did not remove the player.")
    #: Where the maps of a game type come from.
    maps_page: ClassVar[str] = f"{ROOT}/current/change/data"

    def __init__(self, connection: ConnectionSettings, web: UWebAdmin) -> None:
        super().__init__(connection)
        self._web = web
        # Learnt from the map list: game type class -> name, map key -> title.
        self._game_names: dict[str, str] = {}
        self._titles: dict[str, str] = {}

    async def _get(self, path: str) -> Page:
        return self._checked(await read_page(await self._web.get(path)))

    async def _post(self, path: str, fields: dict[str, str]) -> tuple[Page, str]:
        answer = await self._web.post(path, fields)
        return self._checked(await read_page(answer)), answer

    def _checked(self, page: Page) -> Page:
        # Without valid HTTP credentials the answer is the login form, not 401.
        if "token" in page.inputs and "username" in page.inputs:
            self._web.refuse()
            raise AuthenticationError(M("The server refused the WebAdmin user name or password."))
        return page

    async def _running(self) -> tuple[str, str]:
        """The map and the class of the game type that run now, as the change form takes them."""
        raise NotImplementedError

    # --- maps ----------------------------------------------------------------------------

    async def list_maps(self) -> Sequence[MapRef]:
        page = await self._get(f"{ROOT}/current/change")
        game_types = [
            option
            for option in page.options("gametype")
            if GAME_CLASS.fullmatch(option.value) and option.label.isprintable()
        ]
        if not game_types:
            raise ProtocolError(M("The WebAdmin did not list any game types."))
        maps: list[MapRef] = []
        for game_type in game_types:
            label = game_type.label[:100] or game_type.value
            self._game_names[game_type.value] = label
            answer, _ = await self._post(self.maps_page, {"ajax": "1", "gametype": game_type.value})
            seen: set[str] = set()
            for option in answer.options("map"):
                name, options = split_options(option.value)
                if not MAP_NAME.fullmatch(name) or not valid_options(options):
                    continue
                if (name + options).lower() in seen:
                    continue
                seen.add((name + options).lower())
                title = self.map_title.fullmatch(option.label)
                if title and not options:
                    self._titles[name.lower()] = title.group(1).strip()
                extra = {GAME_CLASS_KEY: game_type.value}
                if options:
                    extra[OPTIONS_KEY] = options
                maps.append(
                    MapRef(
                        name if not options else name + options,
                        title.group(1).strip() if title else None,
                        label,
                        extra,
                    )
                )
        return maps

    def remember_maps(self, maps: Sequence[MapRef]) -> None:
        for item in maps:
            game_class = item.extra.get(GAME_CLASS_KEY, "")
            if item.game_type and GAME_CLASS.fullmatch(game_class):
                self._game_names[game_class] = item.game_type
            if item.name and "?" not in item.key:
                self._titles[item.key.lower()] = item.name

    async def change_map(self, target: MapRef) -> None:
        name, options = split_options(target.key)
        options = target.extra.get(OPTIONS_KEY, options)
        game_class = target.extra.get(GAME_CLASS_KEY) or (await self._running())[1]
        await self._change(game_class, name, options)

    async def restart(self, mode: RestartMode) -> None:
        if mode is RestartMode.SOFT:
            raise UnsupportedError(M("{game} cannot restart only the round", game=self.name))
        name, game_class = await self._running()
        # The status page leaves out the map's layout (?LinkSetup=...); the running URL
        # options in the change form have it, and a reload keeps it.
        await self._change(game_class, name, None)

    async def _change(self, game_class: str, name: str, options: str | None) -> None:
        """Load ``name`` with ``options``; ``None`` keeps the running map's layout."""
        form = await self._get(f"{ROOT}/current/change")
        # The form carries the running mutators and URL options. They are sent back so a
        # change keeps them, except the layout (?LinkSetup=), which belongs to the map.
        running = form.inputs.get("urlextra", "")
        if options is None:
            layouts = LINK_SETUP.findall(running)
            options = layouts[-1] if layouts else ""
        if (
            not GAME_CLASS.fullmatch(game_class)
            or not MAP_NAME.fullmatch(name)
            or not valid_options(options)
        ):
            raise CommandRejectedError(M("This map or game type cannot be sent to the server."))
        fields = {
            "gametype": game_class,
            "map": name + options,
            "action": "change",
            "mutatorGroupCount": form.inputs.get("mutatorGroupCount", "0"),
            "urlextra": self._url_options(LINK_SETUP.sub("", running), game_class),
        }
        for field_name, values in form.checked.items():
            if field_name.startswith("mutgroup") and values:
                fields[field_name] = values[0]
        await self._before_change()
        _, answer = await self._post(f"{ROOT}/current/change", fields)
        if CHANGING not in answer.lower():
            raise CommandRejectedError(M("The WebAdmin did not accept the change."))

    def _url_options(self, running: str, game_class: str) -> str:
        """The options of the address the next level is loaded with."""
        return running

    async def _before_change(self) -> None:
        """Called when the change is about to be sent."""

    # --- players -------------------------------------------------------------------------

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove(player, "kick")

    async def ban(self, player: Player, reason: str = "") -> None:
        await self._remove(player, self.ban_action)

    async def _remove(self, player: Player, action: str) -> None:
        if not PLAYER_KEY.fullmatch(player.id):
            raise CommandRejectedError(M("This player cannot be removed over the WebAdmin."))
        page, _ = await self._post(
            f"{ROOT}/current/players",
            {"playerid": player.id.split("_", 1)[0], "playerkey": player.id, "action": action},
        )
        # The answer is the player page after the action (its messages are not localised
        # on every server, so the list is what tells).
        end = time.monotonic() + self.kick_seconds
        while any(key == player.id for key, _, _, _ in self._humans(page)):
            if time.monotonic() >= end:
                raise CommandRejectedError(self.not_removed)
            await asyncio.sleep(POLL_SECONDS)
            page = await self._get(f"{ROOT}/current/players")

    @staticmethod
    def _humans(page: Page) -> list[tuple[str, str, int | None, str | None]]:
        """Key, name, ping and team of the human players on the player page."""
        columns, rows = table(page, "player name", "ping", "controls")
        if not columns:
            raise ProtocolError(M("The WebAdmin's player page has an unexpected format."))
        humans = []
        for row in rows:
            key = row[columns["controls"]].inputs.get("playerkey")
            if key is None or not PLAYER_KEY.fullmatch(key):
                continue
            team = team_of(row, columns)
            humans.append(
                (
                    key,
                    row[columns["player name"]].text[:MAX_NAME_LENGTH],
                    parse_count(row[columns["ping"]].text),
                    team,
                )
            )
        return humans

    # --- console -----------------------------------------------------------------------

    async def console(self, command: str) -> str:
        try:
            _, answer = await self._post(f"{ROOT}/console", {"command": command})
        except PageNotFoundError as exc:
            raise UnsupportedError(self.console_switched_off) from exc
        lines = await read_lines(answer, "consoleResults")
        if lines is None:
            raise ProtocolError(M("The WebAdmin's console page has an unexpected format."))
        # The first line repeats the command ("> command").
        return "\n".join(lines[1:])
