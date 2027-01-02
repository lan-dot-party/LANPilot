"""Simulator of a GoldSrc dedicated server (HLDS) for tests.

Speaks the two things LANPilot uses: the status query (A2S_INFO) and RCON. Its answers,
including the way long output is cut into packets, follow what a real Counter-Strike 1.6
server sent when it was measured (docs/games/counter-strike.md). ``folder``, ``game`` and
``app_id`` make it answer the status query as another GoldSrc game (docs/games/valve.md), and
``engine`` as another version of the engine: ``rehlds`` shows a text file only under a name with a
slash, ``svencoop`` numbers fragments with two bytes and does not shorten the names of commands,
``won`` is the server from before Steam with its older status query and kick.

    async with GoldSrcSimulator(password="secret") as server:
        adapter = CounterStrike16Adapter(
            CounterStrike16Connection(host="127.0.0.1", port=server.port, rcon_password="secret")
        )
"""

from __future__ import annotations

import asyncio
import re
import struct
from types import TracebackType
from typing import Literal

from lanpilot.testing.command_lists import GOLDSRC_CMDLIST, GOLDSRC_CVARLIST, SVENCOOP_CMDLIST
from lanpilot.testing.rcon_players import PlayerCommands, default_roster
from lanpilot.testing.valve_bots import BotCommands
from lanpilot.testing.valve_match import MatchCommands

HEADER = b"\xff\xff\xff\xff"
PRINT_LIMIT = 1395  # the real server flushes its print buffer at about this size
FRAGMENT_SIZE = 1391
MAX_LINE = 509  # a longer RCON line gets no answer
RCON_PATTERN = re.compile(rb'rcon (\S+) "([^"]*)" (.*)', re.S)

DEFAULT_MAPS = ("de_dust2", "de_inferno", "de_nuke", "cs_office", "cs_italy", "as_oilrig")


class GoldSrcSimulator(asyncio.DatagramProtocol):
    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        maps: tuple[str, ...] = DEFAULT_MAPS,
        hostname: str = "Simulated HLDS",
        players: int = 3,
        max_players: int = 16,
        folder: str = "cstrike",
        game: str = "Counter-Strike",
        app_id: int = 10,
        engine: Literal["hlds", "rehlds", "svencoop", "won"] = "hlds",
    ) -> None:
        self.engine = engine
        self.password = password
        self.folder = folder
        self.game = game
        self.app_id = app_id
        self.maps = list(maps)
        self.current_map = self.maps[0]
        self.hostname = hostname
        #: Players, kicks and bans (``status``, ``kick``, ``addip``, ``writeip``).
        self.player_commands = PlayerCommands(default_roster(players))
        #: The bots of Condition Zero; the other GoldSrc games have none (CS 1.6 neither).
        #: Limits and chat (``mp_timelimit``, ``say``).
        self.match = MatchCommands(
            '"{name}" is "{value}"\n', 'L 12/28/2026 - 00:27:00: Server say "{text}"\n'
        )
        #: The text files in the game's folder, and which ones the two variables name.
        self.files = {"motd.txt": "Welcome!\n", "mapcycle.txt": "\n".join(self.maps[:3]) + "\n"}
        self.match.values.update(mapcyclefile="mapcycle.txt", motdfile="motd.txt")
        #: What the game has read: the name it did so with, the maps, and which one comes next.
        self.cycle: tuple[str, list[str], int] = ("mapcycle.txt", self.maps[:3], 1)
        #: Sven Co-op and BrainBread pick the next map when a map begins; the others when it ends.
        self.picks_early = folder in ("svencoop", "brainbread")
        self.picked = self.maps[1 % len(self.maps)]
        if folder == "svencoop":
            self.match.values["mp_nextmap_cycle"] = self.picked
        self.bot_commands = (
            BotCommands(
                self.player_commands.roster, variable='"{name}" is "{value}"\n', modes=False
            )
            if folder == "czero"
            else None
        )
        self.max_players = max_players
        self.challenge = "283211007"
        #: Set after a restart of the server: old challenges count no more.
        self.forgot_challenges = False
        self.new_challenges = 0
        #: Commands that passed the password check, in order.
        self.commands: list[str] = []
        #: How often a wrong password arrived. A real server bans after a few.
        self.bad_passwords = 0
        #: Send long output as one fragmented packet instead of several print packets.
        self.fragment_long_output = False
        #: Seconds between the print packets of a long answer.
        self.pause_seconds = 0.0
        #: Answer nothing at all, like a server that is down.
        self.silent = False
        self.restarts: list[str] = []
        self.port = 0
        self._transport: asyncio.DatagramTransport | None = None

    @property
    def players(self) -> int:
        return len(self.player_commands.roster)

    # --- lifecycle ---------------------------------------------------------------------

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: self, local_addr=("127.0.0.1", 0)
        )
        self._transport = transport
        self.port = transport.get_extra_info("sockname")[1]

    def stop(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    async def __aenter__(self) -> GoldSrcSimulator:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.stop()

    # --- protocol ----------------------------------------------------------------------

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.silent or not data.startswith(HEADER) or self._transport is None:
            return
        body = data[4:]
        if self.engine == "won" and body.startswith(b"details"):
            self._transport.sendto(self._details(), addr)
        elif self.engine != "won" and body.startswith(b"TSource Engine Query"):
            self._transport.sendto(self._info(), addr)
        elif body.startswith(b"challenge rcon"):
            self.new_challenges += 1
            self.forgot_challenges = False
            reply = f"challenge rcon {self.challenge}\n".encode() + b"\x00"
            self._transport.sendto(HEADER + reply, addr)
        elif body.startswith(b"rcon "):
            self._rcon(body, addr)

    def _info(self) -> bytes:
        def text(value: str) -> bytes:
            return value.encode() + b"\x00"

        return (
            HEADER
            + b"I"
            + bytes([48])
            + text(self.hostname)
            + text(self.current_map)
            + text(self.folder)
            + text(self.game)
            + struct.pack("<H", self.app_id)
            + bytes([self.players, self.max_players, 0])
            + b"dl"
            + bytes([0, 1])
            + text("1.1.2.7/Stdio")
            + bytes([0])
        )

    def _details(self) -> bytes:
        """The answer to the query from before Steam; a mod adds seven fields to it."""
        mod = b"\x01www.example.org\x00\x00\x00" + struct.pack("<IIBB", 1, 184000000, 0, 1)
        texts = ("0.0.0.0:27015", self.hostname, self.current_map, self.folder, self.game)
        return (
            HEADER
            + b"m"
            + b"".join(text.encode() + b"\x00" for text in texts)
            + bytes([self.players, self.max_players, 46])
            + b"dl"
            + b"\x00"  # no password
            + (b"\x00" if self.folder == "valve" else mod)
            + bytes([0, 0])  # not secure, no bots
        )

    def _rcon(self, body: bytes, addr: tuple[str, int]) -> None:
        match = RCON_PATTERN.match(body.rstrip(b"\n\x00"))
        if match is None:
            return
        _challenge, password, command = (part.decode(errors="replace") for part in match.groups())
        if self.forgot_challenges:
            # As measured after a restart: no print packet, and the command is not run.
            assert self._transport is not None
            self._transport.sendto(HEADER + b"9No challenge for your address.\n\x00", addr)
            return
        # Otherwise the challenge value itself is not verified.
        if len(body.rstrip(b"\x00")) > MAX_LINE:
            return  # as measured: neither run nor answered
        if password != self.password:
            self.bad_passwords += 1
            self._print("Bad rcon_password.\n", addr)
            return
        self.commands.append(command)
        self._print(self._run(command), addr)

    def _run(self, command: str) -> str:
        name, _, argument = command.partition(" ")
        argument = argument.strip()
        if name == "cmdlist":
            return SVENCOOP_CMDLIST if self.engine == "svencoop" else GOLDSRC_CMDLIST
        if name == "cvarlist":
            return GOLDSRC_CVARLIST
        if name == "motd":
            file = self.match.values["motdfile"]
            if self.engine == "rehlds" and not file.startswith("/"):
                return f"Unable to open {file} (contains illegal characters)\n"
            return f"motd:{self.files.get(file.lstrip('/'), '')}\n"
        if name == "motd_write":
            assert argument, "a server without Steam crashes at motd_write without a text"
            self.files[self.match.values["motdfile"]] = argument
            return "Done.\n"
        if name == "status":
            return (
                f"hostname:  {self.hostname}\n"
                f"version :  48/1.1.2.7/Stdio 10211 secure  ({self.app_id})\n"
                "tcp/ip  :  0.0.0.0:27015\n"
                f"map     :  {self.current_map} at: 0 x, 0 y, 0 z\n"
                f"players :  {self.players} active ({self.max_players} max)\n\n"
                "#      name userid uniqueid frag time ping loss adr\n"
                + "".join(
                    # The engine's format: "#%2i %8s %i %s", " %3i", " %02i:%02i",
                    # " %4i  %3i", " %s"; bots have no address.
                    f"#{slot:2d} {chr(34) + player.name + chr(34):>8} {player.userid} "
                    f"{player.uniqueid} {player.frags:3d} 01:23 {player.ping:4d}    0"
                    + (f" {player.address}" if player.address else "")
                    + "\n"
                    for slot, player in enumerate(self.player_commands.roster, 1)
                )
                + f"{self.players} users\n"
            )
        if name == "user":  # the engine leaves bots out
            people = [p for p in self.player_commands.roster if not p.bot]
            found = next((p for p in people if str(p.userid) == argument), None)
            if found is None:
                return "User not in server.\n"
            settings = {"rate": "20000", "model": found.model, "name": found.name}
            return "".join(f"{key:<20}{value}\n" for key, value in settings.items())
        if self.bot_commands is not None:
            answer = self.bot_commands.run(name, argument)
            if answer is not None:
                return answer
        answer = self.match.run(name, argument)
        if answer is not None:
            return answer
        if name == "kick":
            # The old server ignores "#5" and does not say so.
            if argument.startswith("# " if self.engine == "won" else "#"):
                self.player_commands.kick(argument[1:].strip())
            return ""  # also for an unknown user id (measured)
        if name == "addip":
            self.player_commands.add_ip(argument)
            return ""
        if name == "writeip":
            self.player_commands.saved += 1
            return "Writing listip.cfg.\n"
        if name == "stats":
            return (
                "CPU   In    Out   Uptime  Users   FPS    Players\n"
                f" 6.40  0.00  0.00       0     0   99.17       {self.players}\n"
            )
        if name == "maps":
            # The real server lists every map twice, once per search path.
            listing = "".join(f"{item}.bsp\n" for item in self.maps)
            return "-------------\n" + listing + listing
        if name == "changelevel":
            if not argument:
                return "changelevel <levelname> : continue game on a new level\n"
            if argument not in self.maps:
                return f"changelevel failed: '{argument}' not found on server.\n"
            self.current_map = argument
            return self._loading_log()
        if name == "restart":
            self.restarts.append("hard")
            return self._loading_log()
        if name in ("sv_restart", "sv_restartround", "mp_clan_restartround"):
            self.restarts.append("soft")
            return f'L 10/13/2026 - 22:59:36: Server cvar "{name}" = "{argument}"\n'
        if name == "echo":
            return f"{argument} \n"
        return ""  # unknown commands print nothing

    def end_match(self) -> None:
        """The time limit is over: the game's own change to the next map."""
        if self.picks_early:
            self.current_map = self.match.values.get("mp_nextmap_cycle", self.picked)
            self.picked = self._pick()
            if self.current_map == self.picked and len(self.cycle[1]) > 1:
                self.picked = self._pick()  # goes on behind the map that runs
            if "mp_nextmap_cycle" in self.match.values:
                self.match.values["mp_nextmap_cycle"] = self.picked
            return
        self.current_map = self._pick()

    def _pick(self) -> str:
        value = self.match.values["mapcyclefile"]
        read, maps, coming = self.cycle
        if value != read:  # only then the file is read
            text = self.files.get(value.replace("./", ""), "")
            maps, coming = [line.split()[0] for line in text.splitlines() if line.strip()], 0
        self.cycle = (value, maps, (coming + 1) % len(maps))
        return maps[coming]

    def restart_server(self) -> None:
        self.match.values.update(mapcyclefile="mapcycle.txt", motdfile="motd.txt")
        self.cycle = ("", [], 0)
        self.end_match()

    def _loading_log(self) -> str:
        lines = [f'L 10/13/2026 - 22:59:38: Loading map "{self.current_map}"\n']
        lines += [f'L 10/13/2026 - 22:59:38: Server cvar "cvar_{n}" = "{n}"\n' for n in range(90)]
        return "".join(lines)

    def _print(self, text: str, addr: tuple[str, int]) -> None:
        assert self._transport is not None
        data = text.encode()
        if self.fragment_long_output and len(data) > PRINT_LIMIT:
            packet = HEADER + b"l" + data + b"\x00\x00"
            parts = [packet[i : i + FRAGMENT_SIZE] for i in range(0, len(packet), FRAGMENT_SIZE)]
            for index, part in enumerate(parts):
                wide = self.engine == "svencoop"
                numbering = bytes([len(parts), index] if wide else [(index << 4) | len(parts)])
                self._transport.sendto(
                    b"\xfe\xff\xff\xff" + b"\x02\x00\x00\x00" + numbering + part, addr
                )
            return
        chunks = [data[i : i + PRINT_LIMIT] for i in range(0, len(data), PRINT_LIMIT)] or [b""]
        for index, chunk in enumerate(chunks):
            packet = HEADER + b"l" + chunk + b"\x00\x00"
            if index and self.pause_seconds:
                loop = asyncio.get_running_loop()
                loop.call_later(index * self.pause_seconds, self._transport.sendto, packet, addr)
            else:
                self._transport.sendto(packet, addr)
