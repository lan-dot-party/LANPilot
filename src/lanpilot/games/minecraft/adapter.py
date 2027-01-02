"""Minecraft: Java Edition, the original server and its relatives (Paper, Spigot, Fabric, Forge …).

The status comes from the server list ping on the game port and needs no password, everything
else goes through RCON. Facts and how they were measured: docs/games/minecraft.md. What to know:

* The server joins the lines of an answer without anything between them; Paper puts line breaks
  there. Patterns must not rely on either.
* ``list`` shows names with the prefix of the player's team. ``list uuids`` shows them as they are,
  and is what kicks and bans need.
* In ``say`` and in the reasons of kicks and bans, ``@a`` and its relatives become the names of
  players. Messages go through ``tellraw``, which takes the text literally; reasons lose their "@".
* There is one world per server and no command to load another one, so there are no maps to change.
  ``stop`` only brings the game back if something starts the server again.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
from collections.abc import Sequence
from ipaddress import IPv4Network

from pydantic import Field, SecretStr

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    AdapterError,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
    DiscoveredServer,
    GameAdapter,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    ServerStatus,
    ServerUnreachableError,
)
from lanpilot.core.transports import minecraft
from lanpilot.core.transports.source_rcon import SourceRcon
from lanpilot.games.minecraft.commands import parse_help, with_texts
from lanpilot.i18n import M

GAME_PORT = 25565
RCON_PORT = 25575
# The usual ports of several servers on one host.
SCAN_PORTS = tuple(range(GAME_PORT, GAME_PORT + 5))
PING_TIMEOUT_SECONDS = 4.0
# The status goes on without RCON: a short wait, and a pause after it did not work.
EXTRAS_TIMEOUT_SECONDS = 2.5
EXTRAS_PAUSE_SECONDS = 60.0

WORLD = MapRef("world", name="World")
PLAYERS_ONLINE = re.compile(r"^There are \d+(?: of a max(?: of)? |/)\d+ players online:")
# "Name (uuid)". The names of players without an account of their own (Geyser) may start with ".".
PLAYER = re.compile(r"(\S{1,40}) \(([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\)")
SAFE_NAME = re.compile(r"[A-Za-z0-9_.+-]{1,32}")
DIFFICULTY = re.compile(r"^The difficulty is (\w{1,20})")
DIFFICULTIES = {
    "Peaceful": M("Peaceful"),
    "Easy": M("Easy"),
    "Normal": M("Normal"),
    "Hard": M("Hard"),
}
TARGET_RATE = re.compile(r"Target tick rate: (\d{1,5}(?:\.\d+)?) per second")
TICK_TIME = re.compile(r"Average time per tick: (\d{1,7}(?:\.\d+)?)ms")
UNKNOWN_COMMAND = re.compile(r"^(?:Unknown|Incorrect argument|Expected|Usage:)")
NOT_REMOVED = re.compile(r"No player was found|cannot be found|Could not ban|Nothing changed")
OLD_HELP = re.compile(r"Showing help page 1 of (\d{1,3})")
MAX_HELP_PAGES = 60
MAX_REASON_LENGTH = 100
ENDS_SERVER = frozenset({"stop", "restart"})


class MinecraftConnection(ConnectionSettings):
    port: int = Field(
        default=GAME_PORT,
        title=M("Game port"),
        description=M("The value of server-port in the server's server.properties."),
        ge=1,
        le=65535,
    )
    rcon_port: int = Field(
        default=RCON_PORT,
        title=M("RCON port"),
        description=M("The value of rcon.port. RCON needs enable-rcon=true."),
        ge=1,
        le=65535,
    )
    rcon_password: SecretStr = Field(
        title=M("RCON password"), description=M("The value of rcon.password.")
    )
    restarts_itself: bool = Field(
        default=False,
        title=M("The server is started again automatically after stop"),
        description=M(
            "For example by systemd with Restart=always or by a start script with a loop. "
            "Only then may LANPilot restart it."
        ),
    )


def parse_players(answer: str) -> list[Player] | None:
    """The players in an answer to ``list uuids``; ``None`` if it is no such answer."""
    text = minecraft.without_formatting(answer).lstrip()
    header = PLAYERS_ONLINE.match(text)
    if header is None:
        return None
    players = []
    for name, _uuid in PLAYER.findall(text, header.end()):
        shown = discovery.clean_text(name)
        if shown is None:
            continue
        safe = SAFE_NAME.fullmatch(name) is not None
        players.append(Player(id=name, name=shown, can_kick=safe, can_ban=safe))
    return players


def clean_reason(text: str) -> str:
    """A reason as one printable line in which nothing stands for players or colors."""
    kept = "".join(ch if ch.isprintable() else " " for ch in text if ch not in "@§")
    return " ".join(kept.split())[:MAX_REASON_LENGTH].strip()


def parse_load(answer: str) -> dict[str, float]:
    """Ticks per second and the time a tick takes, from ``tick query`` (since 1.20.3)."""
    target, average = TARGET_RATE.search(answer), TICK_TIME.search(answer)
    if target is None or average is None:
        return {}
    rate, milliseconds = float(target[1]), float(average[1])
    if milliseconds > 0:
        rate = min(rate, 1000 / milliseconds)
    return {"TPS": rate, "ms/tick": milliseconds}


def command_name(line: str) -> str:
    """The command a console line starts with, without "/" and the namespace."""
    words = line.split()
    return words[0].lstrip("/").rpartition(":")[2].lower() if words else ""


class MinecraftAdapter(GameAdapter):
    id = "minecraft"
    name = "Minecraft: Java Edition"
    family = "minecraft"
    connection_schema = MinecraftConnection
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.LOAD_STATS,
            Capability.MAP_LIST,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.BAN,
            Capability.CHAT,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.RESTART_HARD,
            Capability.DISCOVER,
        }
    )
    chat_max_length = 200

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, MinecraftConnection)  # noqa: S101 - see base class
        self._settings = connection
        self._rcon = self._new_rcon()
        self._extras_from = 0.0  # when RCON may be asked again for the status

    def _new_rcon(self) -> SourceRcon:
        return SourceRcon(
            self._settings.host,
            self._settings.rcon_port,
            self._settings.rcon_password.get_secret_value(),
            one_at_a_time=True,
        )

    async def close(self) -> None:
        await self._rcon.close()

    async def _run(self, command: str) -> str:
        """Run a command LANPilot chose; an answer that it is unknown is an error."""
        answer = await self._rcon.execute(command)
        if UNKNOWN_COMMAND.match(answer):
            raise CommandRejectedError(
                M(
                    "The server does not know the command “{command}”.",
                    command=command_name(command),
                )
            )
        return answer

    # --- status ------------------------------------------------------------------------

    async def query(self) -> ServerStatus:
        status = await minecraft.ping(
            self._settings.host, self._settings.port, PING_TIMEOUT_SECONDS
        )
        details: dict[str, str] = {M("Version"): status.version} if status.version else {}
        load: dict[str, float] = {}
        if time.monotonic() >= self._extras_from:
            try:
                async with asyncio.timeout(EXTRAS_TIMEOUT_SECONDS):
                    load = parse_load(await self._rcon.execute("tick query"))
                    found = DIFFICULTY.match(await self._rcon.execute("difficulty"))
                    if found:
                        details[M("Difficulty")] = DIFFICULTIES.get(found[1], found[1])
            except (AdapterError, TimeoutError):
                # What is wrong with RCON shows when the world, the "map list", is asked for.
                self._extras_from = time.monotonic() + EXTRAS_PAUSE_SECONDS
        return ServerStatus(
            name=status.name,
            players=status.players,
            max_players=status.max_players,
            map=WORLD,
            load=load,
            details=details,
        )

    async def list_maps(self) -> Sequence[MapRef]:
        """The server's world, as the only map. Asking for the players shows whether RCON works."""
        await self.list_players()
        return [WORLD]

    # --- players -----------------------------------------------------------------------

    async def list_players(self) -> Sequence[Player]:
        # A plugin may have a "list" of its own; behind "minecraft:" there is the original.
        for command in ("list uuids", "minecraft:list uuids"):
            players = parse_players(await self._rcon.execute(command))
            if players is not None:
                return players
        raise ProtocolError(M("The server's list of players could not be read."))

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove("kick", player, reason)

    async def ban(self, player: Player, reason: str = "") -> None:
        await self._remove("ban", player, reason)

    async def _remove(self, command: str, player: Player, reason: str) -> None:
        if not SAFE_NAME.fullmatch(player.id):
            raise CommandRejectedError(M("This player name cannot be sent to the server."))
        answer = await self._run(f"{command} {player.id} {clean_reason(reason)}".rstrip())
        if NOT_REMOVED.search(answer):
            raise CommandRejectedError(M("No player named {name} is online.", name=player.id))

    # --- chat, console, restart --------------------------------------------------------

    async def say(self, message: str) -> None:
        text = json.dumps({"text": f"[Server] {message}"}, ensure_ascii=False)
        await self._run(f"tellraw @a {text}")  # "No player was found": nobody is there to read it

    async def console(self, command: str) -> str:
        if command_name(command) in ENDS_SERVER:
            raise CommandRejectedError(
                M(
                    "LANPilot does not stop Minecraft servers from the console. Use Restart, "
                    "which is offered only for servers that are started again automatically."
                )
            )
        return minecraft.without_formatting(await self._rcon.execute(command.strip()))

    async def list_commands(self) -> CommandList:
        answer = await self._rcon.execute("help")
        if not answer.startswith("/"):
            # Paper and Spigot answer with pages without the arguments.
            original = await self._rcon.execute("minecraft:help")
            answer = original if original.startswith("/") else await self._old_help(answer)
        commands: list[ConsoleCommand] = [
            item
            for item in with_texts(parse_help(answer))
            if command_name(item.name) not in ENDS_SERVER
        ]
        if not commands:
            raise ProtocolError(M("The server's list of commands could not be read."))
        return CommandList(commands)

    async def _old_help(self, first: str) -> str:
        """All pages of ``help`` on servers before 1.13."""
        pages = OLD_HELP.search(first)
        answers = [first]
        if pages:
            for number in range(2, min(int(pages[1]), MAX_HELP_PAGES) + 1):
                answers.append(await self._rcon.execute(f"help {number}"))
        return "\n".join(answers)

    async def restart(self, mode: RestartMode) -> None:
        if mode is not RestartMode.HARD:
            await super().restart(mode)
        if not self._settings.restarts_itself:
            raise CommandRejectedError(
                M(
                    "Restarting is switched off for this server. Enable it in the server's "
                    "settings if the server is started again automatically after stop."
                )
            )
        await self.list_players()  # raises if RCON does not work
        # A fresh connection is never retried, so stop is sent exactly once. The server saves the
        # world before it ends.
        rcon = self._new_rcon()
        try:
            with contextlib.suppress(ServerUnreachableError):
                await rcon.execute("stop")  # may close the connection instead of answering
        finally:
            await rcon.close()
            await self.close()

    # --- LAN scan ----------------------------------------------------------------------

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        packets = [(minecraft.QUERY_HANDSHAKE, port) for port in SCAN_PORTS]
        replies = await discovery.broadcast(networks, packets, wait)
        found = {(reply.host, reply.port) for reply in replies if reply.data[:1] == b"\x09"}
        return await discovery.gather_found(cls._look(host, port) for host, port in sorted(found))

    @classmethod
    async def _look(cls, host: str, port: int) -> DiscoveredServer | None:
        status = await minecraft.query(host, port)
        if status is None:
            return None
        return DiscoveredServer(
            cls.id, host, status.game_port or port, status.name or None, status.software or None
        )
