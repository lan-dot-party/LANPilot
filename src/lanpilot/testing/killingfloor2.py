"""Simulator of the WebAdmin of Killing Floor 2, the way the measured server (web server build
10897) answered; docs/games/killing-floor-2.md. What it shares with UT3 comes from
:class:`~lanpilot.testing.uweb.UT3Simulator`.

    async with KF2Simulator(password="secret") as server:
        adapter = KillingFloor2Adapter(KillingFloor2Connection(
            host="127.0.0.1", port=server.web_port, password="secret"))

``leaves=False`` stands for a player whose game ignores that it was kicked.
"""

from __future__ import annotations

import html

from aiohttp import web

from lanpilot.testing.uweb import SimulatedPlayer, UT3Simulator, _form

GAME_TYPES = (
    ("KFGameContent.KFGameInfo_Endless", "Endless"),
    ("KFGameContent.KFGameInfo_Survival", "Survival"),
)
MAPS = {
    "KF-BioticsLab": "Biotics Lab",
    "KF-Default": "KF-Default",
    "KF-Outpost": "Outpost",
    "KF-Prison": "Prison",
}
URL = "?bIsLanMatch=true?ConfigSubDir=kf2server"
MOST_FORM_CHARACTERS = 4096
REFUSED = ("say", "obj", "debug", "flush", "set", "get engine.accesscontrol")


class KF2Simulator(UT3Simulator):
    def __init__(
        self,
        *,
        username: str = "Admin",
        password: str = "secret",  # noqa: S107 - default of a test double
        leaves: bool = True,
    ) -> None:
        super().__init__(username=username, password=password)
        self.leaves = leaves
        self.game_class = "KFGameContent.KFGameInfo_Survival"
        self.current_map = "KF-BioticsLab"
        self.roster = [
            SimulatedPlayer(256, "Ada", 7, 48, 0),
            SimulatedPlayer(257, "<b>Bob</b>", 1, 60, 0, ip="10.0.0.6"),
            SimulatedPlayer(258, "Ada", 3, 52, 0, ip="10.0.0.7"),
        ]
        #: Ids of the server's own; 0 stands for a player without an account.
        self.accounts = {256: 0x0110000100000001, 257: 0x0110000100000002, 258: 0}
        self.banned_accounts: list[int] = []
        self.cycle = ["KF-Outpost", "KF-Bioticslab", "KF-Prison"]
        self.cycle_index = -1  # MapCycleIndex

    def _routes(self, app: web.Application) -> None:
        app.router.add_get("/ServerAdmin/current/info", self._current)
        app.router.add_get("/ServerAdmin/current/change", self._change_page)
        app.router.add_post("/ServerAdmin/current/change", self._change)
        app.router.add_post("/ServerAdmin/current/change+data", self._data)
        app.router.add_get("/ServerAdmin/current/players", self._players)
        app.router.add_post("/ServerAdmin/current/players", self._players)
        app.router.add_post("/ServerAdmin/current/chat", self._chat)
        app.router.add_get("/ServerAdmin/settings/maplist", self._cycles)
        app.router.add_post("/ServerAdmin/settings/maplist", self._cycles)
        app.router.add_post("/ServerAdmin/console", self._console)

    async def _current(self, request: web.Request) -> web.Response:
        label = dict(GAME_TYPES)[self.game_class]
        package, _, name = self.game_class.partition(".")
        title = MAPS[self.current_map]
        rows = "".join(
            '<tr class="even"><td style="background: transparent;">&#160;</td>'
            f'<td>{html.escape(player.name)}</td><td>Berserker</td><td class="right">250</td>'
            f'<td class="right">100</td><td class="right">{player.score}</td>'
            f'<td class="right" title="Packet loss: 0">{player.ping}</td>'
            '<td class="center">No</td></tr>'
            for player in self.roster
        )
        return self._page(
            f'<dl class="gs_details"><dt class="gs_map">Map</dt><dd class="gs_map">{title}</dd>'
            f'<dt class="gs_players">Players</dt><dd>{len(self.roster)}/6</dd></dl>'
            '<dl id="currentGame"><dt>Server Name</dt><dd>Simulated KF2</dd>'
            "<dt>Cheat Protection</dt><dd>Off</dd>"
            f'<dt>Game type</dt><dd title="{package.lower()}.{name}">{label}</dd>'
            f'<dt>Map</dt><dd title="{self.current_map.upper()}">{title}</dd>'
            "<dt>Mutators</dt><dd></dd></dl>"
            '<dl id="currentRules"><dt>Wave</dt><dd>2/4</dd><dt>Difficulty</dt><dd>Hard</dd>'
            f"<dt>Players</dt><dd>{len(self.roster)}/6</dd><dt>Spectators</dt><dd>0/2</dd></dl>"
            '<table id="players" class="grid"><thead><tr><th>&#160;</th><th>Name</th><th>Perk</th>'
            "<th>Dosh</th><th>Health</th><th>Kills</th><th>Ping</th><th>Admin</th></tr></thead>"
            f"<tbody>{rows or self._nobody()}</tbody></table>"
        )

    @staticmethod
    def _nobody() -> str:
        return '<tr><td colspan="10" class="center"><em>There are no players</em></td></tr>'

    def _account_key(self, player: SimulatedPlayer) -> str:
        return f"{player.id}_0x{self.accounts.get(player.id, 0):016X}_{player.id / 10:.4f}"

    async def _players(self, request: web.Request) -> web.Response:
        form = await _form(request)
        action, key = str(form.get("action", "")), str(form.get("playerkey", ""))
        target = next((p for p in self.roster if self._account_key(p) == key), None)
        shown = list(self.roster)  # the page still lists somebody who is just being removed
        if target is not None and action in ("kick", "banid"):
            if action == "banid" and self.accounts.get(target.id):
                self.banned_accounts.append(self.accounts[target.id])
            if self.leaves:
                self.roster.remove(target)
        rows = "".join(
            '<tr class="even"><td style="background: transparent;">&#160;</td>'
            f'<td>{html.escape(player.name)}</td><td class="right">{player.ping}</td>'
            f"<td>{player.ip}</td><td>0x{self.accounts.get(player.id, 0):016X}</td><td></td>"
            '<td></td><td class="center">No</td><td class="center">No</td><td><form><div>'
            f'<input type="hidden" name="playerid" value="{player.id}" />'
            f'<input type="hidden" name="playerkey" value="{self._account_key(player)}" />'
            '<select name="action"><option value="kick">Kick</option></select>'
            "</div></form></td></tr>"
            for player in shown
        )
        return self._page(
            '<table id="players" class="grid"><thead><tr><th>&#160;</th><th>Player name</th>'
            "<th>Ping</th><th>IP</th><th>Unique Net ID</th><th>Steam ID</th><th>Community ID</th>"
            "<th>Admin</th><th>Spec.</th><th>Controls</th></tr></thead>"
            f"<tbody>{rows or self._nobody()}</tbody></table>"
        )

    async def _chat(self, request: web.Request) -> web.Response:
        self.messages.append(str((await _form(request)).get("message", "")))
        return self._page('<div id="chatlog"></div>')

    async def _console(self, request: web.Request) -> web.Response:
        if not self.console_enabled:
            return web.Response(status=404, text="Not found")
        command = str((await _form(request)).get("command", ""))
        self.commands.append(command)
        result = ""
        if any(f"{command.lower()} ".startswith(f"{word} ") for word in REFUSED):
            result = "Execution of this command has been disabled."
        elif command == "getall KFGameInfo MapCycleIndex":
            place = "KF-BIOTICSLAB.TheWorld:PersistentLevel.KFGameInfo_Survival_0"
            result = f"0) KFGameInfo_Survival {place}.MapCycleIndex = {self.cycle_index}"
        return self._page(
            f'<div id="consoleResults">&gt; <span class="command">{html.escape(command)}</span>'
            f"<br />\n{html.escape(result)}\n</div>"
        )

    async def _cycles(self, request: web.Request) -> web.Response:
        # A form field that is too long is as good as not sent.
        body = await request.text()
        form = await _form(request) if len(body) <= MOST_FORM_CHARACTERS else {}
        if form.get("action") == "save" and form.get("maplistidx") == "0":
            lines = str(form.get("mapcycle", "")).split("\n")
            self.cycle = [line.strip() for line in lines if line.strip()]
        known = "\n".join(MAPS)
        return self._page(
            '<select id="maplistidx" name="maplistidx"><option value="-1">Create new map cycle'
            '</option><option value="0" selected="selected">Map list #1 (active)</option></select>'
            '<input type="hidden" name="maplistidx" value="0" />'
            f'<textarea id="allmaps" readonly="readonly">{known}</textarea>'
            '<textarea rows="15" cols="30" name="mapcycle" id="mapcycle">'
            + html.escape("\n".join(self.cycle))
            + "</textarea>"
        )

    def _map_select(self, game_class: str) -> str:
        options = "".join(
            f'<option value="{key}">{title} ({key})</option>' for key, title in MAPS.items()
        )
        return f'<select id="map" name="map">{options}</select>'

    async def _change_page(self, request: web.Request) -> web.Response:
        types = "".join(
            f'<option value="{value}"{" selected" if value == self.game_class else ""}>'
            f"{label}</option>"
            for value, label in GAME_TYPES
        )
        return self._page(
            f'<select id="gametype" name="gametype">{types}</select>'
            f"{self._map_select(self.game_class)}"
            '<input type="hidden" name="mutatorGroupCount" value="0" />'
            f'<input type="text" id="urlextra" name="urlextra" value="{URL}" />'
        )

    async def _change(self, request: web.Request) -> web.Response:
        form = await _form(request)
        url, game_class = str(form.get("map", "")), str(form.get("gametype", ""))
        self.changes.append((url, game_class, str(form.get("urlextra", "")), ""))
        self.current_map, self.game_class = url, game_class
        return self._page("Changing the current game with the following url:")
