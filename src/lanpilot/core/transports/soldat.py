"""Soldat's admin console: TCP on the game port, in clear text.

Measured on server 2.8.2 (game 1.7.1), byte for byte in docs/protocols/soldat.md. What to know:

* The server says "Soldat Admin Connection Established.", reads the password as the first line and
  answers "Welcome, …" or "Invalid password." and hangs up.
* ``REFRESHX`` is answered with that word and 1992 bytes: the match, the next map and all players.
* A command begins with a slash. The server repeats it with the sender's address behind it, and
  then says something or nothing. LANPilot sends ``REFRESHX`` behind it: where that answer begins,
  the other one ends.
* Everybody who is logged in also gets what happens in the game, in between.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

from lanpilot.core.adapters import ProtocolError
from lanpilot.core.transports.textconsole import TextConsole, check_line
from lanpilot.i18n import M

REFRESH = "REFRESHX"
PLACES = 32
NAME_BYTES = 24
HARDWARE_BYTES = 11
MAP_BYTES = 16
NOBODY = 255
TICKS_PER_MINUTE = 3600
ACCEPTED = "Welcome, you are in command"
REFUSED = "Invalid password."
MAX_LOGIN_LINES = 20
MAX_COMMAND_LENGTH = 400

# The columns of the players, each with its 32 values one after the other.
_COLUMNS = struct.Struct(f"<{PLACES}B{PLACES}H{PLACES}B{PLACES}H{PLACES}i{PLACES}B{4 * PLACES}B")
# Positions of the players and the flags: not used.
_POSITIONS = struct.Struct(f"<{2 * PLACES + 4}f")
_MATCH = struct.Struct("<iiHBBBB")
_SCORES = struct.Struct("<4H")
REFRESH_BYTES = (
    PLACES * (1 + NAME_BYTES)
    + PLACES * (1 + HARDWARE_BYTES)
    + _COLUMNS.size
    + _POSITIONS.size
    + _SCORES.size
    + 2 * (1 + MAP_BYTES)
    + _MATCH.size
)


@dataclass(frozen=True)
class SoldatPlayer:
    number: int
    name: str
    team: int
    kills: int
    ping: int
    address: str  # 0.0.0.0 for a bot


@dataclass(frozen=True)
class SoldatState:
    map: str  # cut off behind 16 letters
    next_map: str
    mode: int
    time_limit: int  # ticks, 60 a second
    time_left: int
    score_limit: int
    max_players: int
    players: tuple[SoldatPlayer, ...]


def _text(data: bytes, place: int, most: int) -> str:
    """A Pascal string: its length in one byte, and room for the longest one."""
    return data[place + 1 : place + 1 + min(data[place], most)].decode("cp1252", "replace")


def parse_state(data: bytes) -> SoldatState:
    """What follows the line ``REFRESHX``."""
    if len(data) != REFRESH_BYTES:
        raise ProtocolError(M("The server's status could not be read."))
    names = [_text(data, i * (1 + NAME_BYTES), NAME_BYTES) for i in range(PLACES)]
    place = PLACES * (1 + NAME_BYTES) + PLACES * (1 + HARDWARE_BYTES)
    values = _COLUMNS.unpack_from(data, place)
    team, kills, _caps, _deaths, ping, number = (
        values[i * PLACES : (i + 1) * PLACES] for i in range(6)
    )
    addresses = values[6 * PLACES :]
    place += _COLUMNS.size + _POSITIONS.size + _SCORES.size
    running = _text(data, place, MAP_BYTES)
    place += 1 + MAP_BYTES
    # The last one is to say whether players need a password, but was 1 without one as well.
    limit, left, score_limit, mode, most, _spectators, _password = _MATCH.unpack_from(data, place)
    coming = _text(data, place + _MATCH.size, MAP_BYTES)
    players = tuple(
        SoldatPlayer(
            number[i],
            names[i],
            team[i],
            kills[i],
            ping[i],
            ".".join(map(str, addresses[4 * i : 4 * i + 4])),
        )
        for i in range(PLACES)
        if team[i] != NOBODY
    )
    return SoldatState(running, coming, mode, limit, left, score_limit, most, players)


class SoldatConsole(TextConsole):
    encoding = "cp1252"

    async def _log_in(self) -> None:
        await self._send(self._password)
        for _ in range(MAX_LOGIN_LINES):
            line = await self._line()
            if line.startswith(ACCEPTED):
                return
            if line == REFUSED:
                raise self._refuse()
        raise ProtocolError(M("This is not the admin console of Soldat."))

    async def state(self) -> SoldatState:
        return (await self._ask(""))[1]

    async def execute(self, command: str) -> tuple[str, SoldatState]:
        """Run a command, given with its slash. Returns what the server said, and how things stood
        behind it. Callers check the parts they build the command from."""
        check_line(command, MAX_COMMAND_LENGTH)
        if not command.startswith("/"):
            raise ValueError("a command begins with a slash")
        return await self._ask(command)

    async def _ask(self, command: str) -> tuple[str, SoldatState]:
        async def exchange() -> tuple[str, SoldatState]:
            await self._send(*filter(None, (command, REFRESH)))
            # A player's chat cannot be such a line: the server puts the name in front.
            lines = await self._lines_until(lambda line: line == REFRESH)
            self._heard = True
            return _behind(lines, command), parse_state(await self._bytes(REFRESH_BYTES))

        return await self._run(exchange)


def _behind(lines: list[str], command: str) -> str:
    """What the server said after it had repeated the command."""
    sent = command.encode("cp1252", "replace").decode("cp1252")
    for index, line in enumerate(lines):
        if command and line.startswith(f"{sent} ("):
            return "\n".join(lines[index + 1 :])
    return ""
