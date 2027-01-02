"""Soldat over the admin console of its dedicated server.

Protocol facts and how they were measured: docs/games/soldat.md. What to know:

* The server cannot list its maps, so LANPilot has the list of those that come with it.
* ``/gamemode`` starts the server's own map list from the top at once, and makes spectators of the
  bots. LANPilot then loads the map that was asked for, and ``set_bots()`` puts the bots back.
* ``/map`` and ``/restart`` take effect after about three seconds.
* A new time limit counts from the next map on. A score limit of 0 ends every match at once.
* ``/kick`` and ``/ban`` take a number or a name, and hit everybody who fits.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from pydantic import Field, SecretStr

from lanpilot.core.adapters import (
    BotMode,
    BotOptions,
    BotSettings,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
    GameAdapter,
    LimitField,
    Limits,
    MapRef,
    Player,
    RestartMode,
    ServerStatus,
    UnsupportedError,
)
from lanpilot.core.adapters.base import answer_lines
from lanpilot.core.transports.soldat import (
    MAP_BYTES,
    TICKS_PER_MINUTE,
    SoldatConsole,
    SoldatPlayer,
    SoldatState,
)
from lanpilot.games.common import in_ascii, shown
from lanpilot.i18n import M

MAP_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_ .\-]{0,63}")
CAPTURE, INFILTRATION, HOLD = "Capture the Flag", "Infiltration", "Hold the Flag"
DEATHMATCH = ("Deathmatch", "Pointmatch", "Teammatch", "Rambomatch")
#: By the number the server has for them.
GAME_TYPES = ("Deathmatch", "Pointmatch", "Teammatch", CAPTURE, "Rambomatch", INFILTRATION, HOLD)
WITH_TEAMS = frozenset({2, 3, 5, 6})
TEAMS = {1: M("Alpha"), 2: M("Bravo"), 3: M("Charlie"), 4: M("Delta"), 5: M("Spectators")}
BENCH = 5
BOT_ADDRESS = "0.0.0.0"  # noqa: S104 - what the server tells, nothing is bound to it


def _words(text: str) -> tuple[str, ...]:
    return tuple(text.split())


# The maps of server 2.8.2, by the beginning of their names.
_PLAIN = _words(
    "Aero Airpirates Arena Arena2 Arena3 Bigfalls Blox Bridge Bunker Cambodia CrackedBoot "
    "Daybreak DesertWind Factory Flashback HH Island2k5 Jungle Krab Lagrange Leaf MrSnowman "
    "RatCave Rok RR Shau Tropiccave Unlim Veoto"
)
_CAPTURE = _words(
    "Ash B2b Blade Campeche Cobra Crucifix Death Division Dropdown Equinox Guardian Hormone "
    "IceBeam Kampf Lanubya Laos Maya Mayapan MFM Nuubia Raspberry Rotten Ruins Run Scorpion "
    "Snakebite Steel Triumph Viet Voland Wretch X"
)
_HOLD = _words(
    "Arch Baire Boxed Desert Dorothy Dusk Erbium Feast Mossy Muygen Niall Nuclear Prison "
    "Rubik Star Tower Void Vortex Zajacz"
)
_INFILTRATION = _words(
    "Abel April Argy Belltower Biologic Changeling Flute Fortress Industrial Messner "
    "Moonshine Motheaten Outpost Rescue Rise Warehouse Warlock"
)
STOCK = (
    *(f"ctf_{name}" for name in _CAPTURE),
    *_PLAIN,
    *(f"htf_{name}" for name in _HOLD),
    *(f"inf_{name}" for name in _INFILTRATION),
)

AS_CONFIGURED = "server"
# The players that come with the server as files.
BOTS = _words(
    "Admiral Billy Blain Commando Danko Dutch John Kruger Poncho Roach Sniper Stevie Terminator"
)

SCORE_LIMIT = LimitField("score", M("Score limit"), M("points"), least=1, most=999)
TIME_LIMIT = LimitField("time", M("Time limit"), M("minutes"), most=600)


class SoldatConnection(ConnectionSettings):
    port: int = Field(
        default=23073,
        title=M("Port"),
        description=M(
            "The game port, Port in soldat.ini. The admin console has the same one (TCP)."
        ),
        ge=1,
        le=65535,
    )
    password: SecretStr = Field(
        title=M("Admin password"),
        description=M(
            "The value of Admin_Password in soldat.ini. It crosses the network in plain text."
        ),
    )


def game_types(name: str) -> tuple[str, ...]:
    """What a map is made for; the games' players tell by its name."""
    kinds = {"ctf_": (CAPTURE,), "inf_": (INFILTRATION,), "htf_": (HOLD,)}
    return kinds.get(name[:4].lower(), DEATHMATCH)


class SoldatAdapter(GameAdapter):
    id = "soldat"
    name = "Soldat"
    family = "soldat"
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_SOFT,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.BAN,
            Capability.BOTS,
            Capability.LIMITS,
            Capability.CHAT,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
        }
    )
    connection_schema = SoldatConnection
    chat_max_length = 80
    bot_options = BotOptions(
        modes=(BotMode.FIXED,),
        levels={AS_CONFIGURED: M("As configured on the server")},
        max_count=16,
        hint=M(
            "In team games LANPilot spreads the bots over Alpha and Bravo. Their skill is set on "
            "the server (Difficulty in soldat.ini)."
        ),
    )

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, SoldatConnection)  # noqa: S101 - see base class
        self._console = SoldatConsole(
            connection.host, connection.port, connection.password.get_secret_value()
        )
        self._seen: dict[str, None] = {}  # maps that do not come with the server
        # What was left of the match when its time limit was changed.
        self._limited_at: int | None = None

    async def close(self) -> None:
        await self._console.close()

    # --- status --------------------------------------------------------------------------

    async def _state(self) -> SoldatState:
        return self._noted(await self._console.state())

    def _noted(self, state: SoldatState) -> SoldatState:
        for name in (state.map, state.next_map):
            if name not in STOCK and len(name) < MAP_BYTES and MAP_NAME.fullmatch(name):
                self._seen[name] = None
        if self._limited_at is not None and state.time_left > self._limited_at:
            self._limited_at = None  # another match has begun, with the new limit
        return state

    async def query(self) -> ServerStatus:
        state = await self._state()
        people = sum(player.address != BOT_ADDRESS for player in state.players)
        running, coming = shown(state.map), shown(state.next_map)
        return ServerStatus(
            name=self.name,  # the server does not tell its own
            players=people,
            max_players=state.max_players,
            map=MapRef(running) if running else None,
            game_type=self._game_type(state),
            details={M("Next map"): coming} if coming else {},
        )

    @staticmethod
    def _game_type(state: SoldatState) -> str | None:
        return GAME_TYPES[state.mode] if state.mode < len(GAME_TYPES) else None

    # --- maps ----------------------------------------------------------------------------

    async def list_maps(self) -> Sequence[MapRef]:
        await self._state()
        return [
            MapRef(name, None, kind) for name in (*STOCK, *self._seen) for kind in game_types(name)
        ]

    async def change_map(self, target: MapRef) -> None:
        if not MAP_NAME.fullmatch(target.key):
            raise CommandRejectedError(M("This map name cannot be sent to the server."))
        if target.game_type:
            if target.game_type not in GAME_TYPES:
                raise CommandRejectedError(M("The server does not have this game type."))
            mode = GAME_TYPES.index(target.game_type)
            if mode != (await self._state()).mode:
                await self._order(f"/gamemode {mode}")
        answer, state = await self._console.execute(f"/map {target.key}")
        self._noted(state)
        # The whole line: a player's name may begin like it.
        if f"Map not found ({target.key})" in answer_lines(answer):
            raise CommandRejectedError(M("The server does not have this map."))

    async def _order(self, command: str) -> SoldatState:
        return self._noted((await self._console.execute(command))[1])

    async def restart(self, mode: RestartMode) -> None:
        if mode is not RestartMode.SOFT:
            raise UnsupportedError(M("Soldat knows only one kind of restart."))
        await self._order("/restart")

    # --- limits --------------------------------------------------------------------------

    async def read_limits(self) -> Limits:
        state = await self._state()
        minutes, rest = divmod(state.time_limit, TICKS_PER_MINUTE)
        fits = not rest and 0 <= minutes <= TIME_LIMIT.most
        score = state.score_limit
        return Limits(
            self._game_type(state) or "",
            (SCORE_LIMIT, TIME_LIMIT),
            {
                SCORE_LIMIT.key: score if SCORE_LIMIT.least <= score <= SCORE_LIMIT.most else None,
                TIME_LIMIT.key: minutes if fits else None,
            },
            pending=self._limited_at is not None,
        )

    async def set_limits(self, values: Mapping[str, int]) -> None:
        if SCORE_LIMIT.key in values:
            await self._order(f"/limit {max(1, values[SCORE_LIMIT.key]):d}")
        if TIME_LIMIT.key in values:
            state = await self._order(f"/timelimit {values[TIME_LIMIT.key]:d}")
            self._limited_at = state.time_left

    # --- players and bots ------------------------------------------------------------------

    async def list_players(self) -> Sequence[Player]:
        state = await self._state()
        return [
            Player(
                id=str(player.number),
                name=shown(player.name) or str(player.number),
                score=player.kills,
                ping=None if player.address == BOT_ADDRESS else max(0, player.ping),
                team=TEAMS.get(player.team),
                bot=player.address == BOT_ADDRESS,
                can_ban=player.address != BOT_ADDRESS,
            )
            for player in state.players
        ]

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("/kick", player)

    async def ban(self, player: Player, reason: str = "") -> None:
        """The server bans for 30 days."""
        await self._remove("/ban", player)

    async def _remove(self, command: str, player: Player) -> None:
        present = await self.list_players()
        same = [item for item in present if item.id == player.id]
        if len(same) != 1 or same[0].name != player.name:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))
        if any(item.name.strip().lower() == player.id for item in present):
            # The server would remove that one as well.
            raise CommandRejectedError(
                M("Somebody has this player's number as a name, so the server would remove both.")
            )
        await self._order(f"{command} {int(same[0].id):d}")

    @staticmethod
    def _bots(state: SoldatState) -> list[SoldatPlayer]:
        return [player for player in state.players if player.address == BOT_ADDRESS]

    async def read_bots(self) -> BotSettings:
        playing = [bot for bot in self._bots(await self._state()) if bot.team != BENCH]
        return BotSettings(len(playing), BotMode.FIXED, AS_CONFIGURED)

    async def set_bots(self, settings: BotSettings) -> None:
        if settings.mode is not BotMode.FIXED or settings.level != AS_CONFIGURED:
            raise CommandRejectedError(M("These bot settings cannot be sent to the server."))
        state = await self._state()
        bots = self._bots(state)
        people = {player.name.strip().lower() for player in state.players} - {
            bot.name.strip().lower() for bot in bots
        }
        playing = [bot for bot in bots if bot.team != BENCH]
        waiting = [bot for bot in bots if bot.team == BENCH and str(bot.number) not in people]
        for bot in playing[settings.count :]:
            if str(bot.number) not in people:
                await self._order(f"/kick {bot.number:d}")
        del playing[settings.count :]
        names = [bot.name for bot in bots]
        sides = [sum(bot.team == side for bot in playing) for side in (1, 2)]
        for _ in range(settings.count - len(playing)):
            side = 0
            if state.mode in WITH_TEAMS:
                side = 1 if sides[0] <= sides[1] else 2
                sides[side - 1] += 1
            if waiting:
                await self._order(f"/setteam{side} {waiting.pop(0).number:d}")
                continue
            name = min(BOTS, key=names.count)
            names.append(name)
            await self._order(f"/addbot{side or ''} {name}")
        for bot in waiting:
            await self._order(f"/kick {bot.number:d}")

    # --- chat and console ------------------------------------------------------------------

    async def say(self, message: str) -> None:
        if text := " ".join(in_ascii(message).split()):
            await self._order(f"/say {text}")

    async def console(self, command: str) -> str:
        """Commands without their slash are not carried out by the server, except the one that
        ends it, so LANPilot adds it."""
        line = command.strip()
        if line and not line.startswith("/"):
            line = f"/{line}"
        answer, _ = await self._console.execute(line)
        return answer

    async def list_commands(self) -> CommandList:
        return CommandList(COMMANDS, complete=False)


_WHO = M("<player number or name>")
COMMANDS = (
    ConsoleCommand("/map", M("<map>"), M("Load a map")),
    ConsoleCommand("/nextmap", "", M("End the map and load the next one")),
    ConsoleCommand("/restart", "", M("Load the running map again")),
    ConsoleCommand("/addmap", M("<map>"), M("Add a map to mapslist.txt")),
    ConsoleCommand("/delmap", M("<map>"), M("Remove a map from mapslist.txt")),
    ConsoleCommand("/loadlist", M("[file]"), M("Read the list of maps again")),
    ConsoleCommand("/gamemode", "<0-6>", M("Change the game type and begin with the first map")),
    ConsoleCommand("/loadcon", M("[file]"), M("Read soldat.ini again and begin anew")),
    ConsoleCommand("/loadwep", M("[file]"), M("Load other values for the weapons")),
    ConsoleCommand("/limit", M("<number>"), M("Kills, points or flags that end the match")),
    ConsoleCommand("/timelimit", M("<minutes>"), M("Time limit, from the next map on")),
    ConsoleCommand("/maxplayers", M("<number>"), M("Places on the server")),
    ConsoleCommand("/friendlyfire", "<0|1>", M("Shots hit team mates")),
    ConsoleCommand("/realistic", "<0|1>", M("Realistic mode")),
    ConsoleCommand("/survival", "<0|1>", M("Who is dead waits for the end of the round")),
    ConsoleCommand("/advance", "<0|1>", M("Weapons have to be earned")),
    ConsoleCommand("/respawntime", M("<seconds>"), M("Time until the dead come back")),
    ConsoleCommand("/maxrespawntime", M("<seconds>"), M("Longest time until the dead come back")),
    ConsoleCommand("/minrespawntime", M("<seconds>"), M("Shortest time until the dead come back")),
    ConsoleCommand("/maxgrenades", M("<number>"), M("Grenades a player can carry")),
    ConsoleCommand("/bonus", "<0-5>", M("How often bonuses appear")),
    ConsoleCommand("/balance", "<0|1>", M("Bots fill up the weaker team")),
    ConsoleCommand("/weaponon", M("<number>"), M("Allow a weapon")),
    ConsoleCommand("/weaponoff", M("<number>"), M("Forbid a weapon")),
    ConsoleCommand("/addbot", M("<name>"), M("Add a bot; the name is that of a file in bots")),
    ConsoleCommand("/addbot1", M("<name>"), M("Add a bot to team Alpha")),
    ConsoleCommand("/addbot2", M("<name>"), M("Add a bot to team Bravo")),
    ConsoleCommand("/addbot3", M("<name>"), M("Add a bot to team Charlie")),
    ConsoleCommand("/addbot4", M("<name>"), M("Add a bot to team Delta")),
    ConsoleCommand("/setteam0", _WHO, M("Let a player play in a game without teams")),
    ConsoleCommand("/setteam1", _WHO, M("Move a player to team Alpha")),
    ConsoleCommand("/setteam2", _WHO, M("Move a player to team Bravo")),
    ConsoleCommand("/setteam3", _WHO, M("Move a player to team Charlie")),
    ConsoleCommand("/setteam4", _WHO, M("Move a player to team Delta")),
    ConsoleCommand("/setteam5", _WHO, M("Move a player to the spectators")),
    ConsoleCommand("/kick", _WHO, M("Remove a player")),
    ConsoleCommand("/kicklast", "", M("Remove the player who came last")),
    ConsoleCommand("/ban", _WHO, M("Ban a player for 30 days")),
    ConsoleCommand("/banlast", "", M("Ban the player who came last")),
    ConsoleCommand("/tempban", M("<minutes> <IP address>"), M("Ban an address for a while")),
    ConsoleCommand("/banip", M("<IP address>"), M("Ban an address")),
    ConsoleCommand("/unban", M("<IP address>"), M("Lift the ban of an address")),
    ConsoleCommand("/unbanlast", "", M("Lift the last ban")),
    ConsoleCommand("/gmute", _WHO, M("Stop a player from writing")),
    ConsoleCommand("/ungmute", _WHO, M("Let a player write again")),
    ConsoleCommand("/kill", _WHO, M("Kill a player")),
    ConsoleCommand("/pause", "", M("Pause the game")),
    ConsoleCommand("/unpause", "", M("Go on with the game")),
    ConsoleCommand("/say", M("<text>"), M("Write a message to everybody")),
    ConsoleCommand("/pm", M("<player number> <text>"), M("Write a message to one player")),
    ConsoleCommand("/password", M("<password>"), M("Password players need")),
)
