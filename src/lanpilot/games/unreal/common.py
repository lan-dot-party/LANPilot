"""What the Unreal Tournament adapters share: the GameSpy status query and the rules for
map names, game types and URL options. Protocol facts: docs/games/unreal-tournament.md."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping

from opengsq.protocols import GameSpy1

from lanpilot.core.adapters import MapRef, ProtocolError, ServerStatus, ServerUnreachableError
from lanpilot.i18n import M

QUERY_TIMEOUT_SECONDS = 3.0
MAX_NAME_LENGTH = 100
# A map's file name without extension, e.g. "DM-Deck17", "CTF-Face][".
MAP_NAME = re.compile(r"[A-Za-z0-9_\-.\[\]]{1,64}")
# A game type class, e.g. "XGame.xDeathMatch", "Botpack.CTFGame".
GAME_CLASS = re.compile(r"[A-Za-z0-9_]{1,64}\.[A-Za-z0-9_]{1,64}")
# URL options that come with a map in a map list, e.g. "?LinkSetup=Default" (Onslaught).
# Strict, so a crafted list entry cannot add options such as ?Game= or ?AdminPassword=.
OPTIONS = re.compile(r"(?:\?[A-Za-z0-9_]{1,32}=[A-Za-z0-9_\-.]{1,64}){1,4}")
ALLOWED_OPTIONS = frozenset({"linksetup"})
# The bots' difficulty and the games' names for it (the same in UT99, UT2004 and UT3).
BOT_LEVELS = {
    "0": "Novice",
    "1": "Average",
    "2": "Experienced",
    "3": "Skilled",
    "4": "Adept",
    "5": "Masterful",
    "6": "Inhuman",
    "7": "Godlike",
}
# Killing Floor 2 and Chivalry only ask the game of a kicked player to leave.
KICK_SECONDS = 6.0
STILL_THERE = M(
    "The server asked this player's game to leave, but the player is still connected. Try it again."
)


def split_options(entry: str) -> tuple[str, str]:
    """``"ONS-Torlan?LinkSetup=Default"`` -> ``("ONS-Torlan", "?LinkSetup=Default")``."""
    name, question, rest = entry.partition("?")
    return name, f"?{rest}" if question else ""


def valid_options(options: str) -> bool:
    if not options:
        return True
    if not OPTIONS.fullmatch(options):
        return False
    keys = [part.split("=", 1)[0].lower() for part in options.split("?")[1:]]
    return all(key in ALLOWED_OPTIONS for key in keys)


async def query_info(host: str, port: int) -> dict[str, str]:
    """The answer of the GameSpy query, which needs no password; keys in lower case."""
    try:
        # opengsq's timeout is per packet; a server that keeps sending would extend it.
        async with asyncio.timeout(QUERY_TIMEOUT_SECONDS):
            status = await GameSpy1(host, port, QUERY_TIMEOUT_SECONDS).get_status()
    except (TimeoutError, OSError) as exc:
        raise ServerUnreachableError(M("The server did not answer the status query.")) from exc
    except Exception as exc:
        raise ProtocolError(M("The server's status answer could not be read.")) from exc
    return {str(key).lower(): str(value) for key, value in dict(status.info).items()}


async def query_status(
    host: str, port: int, game_names: Mapping[str, str] | None = None
) -> ServerStatus:
    """Status from the GameSpy query.

    ``game_names`` maps the lower-case short class name the query reports ("xdeathmatch")
    to the name users know ("DeathMatch").
    """
    info = await query_info(host, port)
    current = info.get("mapname", "")
    title = info.get("maptitle", "").strip()
    game = info.get("gametype", "")
    return ServerStatus(
        name=info.get("hostname", "")[:MAX_NAME_LENGTH],
        players=_count(info.get("numplayers")),
        max_players=_count(info.get("maxplayers")),
        map=(
            MapRef(current, title[:MAX_NAME_LENGTH] if title and title.isprintable() else None)
            if MAP_NAME.fullmatch(current)
            else None
        ),
        game_type=(game_names or {}).get(game.lower(), game)[:MAX_NAME_LENGTH] or None,
        password_protected={"1": True, "true": True, "0": False, "false": False}.get(
            info.get("password", "").lower()
        ),
    )


def parse_count(text: str, *, signed: bool = False) -> int | None:
    """A number from a WebAdmin table cell, or ``None``."""
    pattern = r"-?\d{1,9}" if signed else r"\d{1,9}"
    return int(text) if re.fullmatch(pattern, text.strip()) else None


def bot_level(value: str) -> str | None:
    """The key of a difficulty the game prints as a number ("5.000000"), or ``None``."""
    number = re.fullmatch(r"([0-9])(?:\.0{1,6})?", value.strip())
    return number[1] if number and number[1] in BOT_LEVELS else None


def whole_number(value: str | None) -> int | None:
    """A limit the game prints as a number ("3.000000"), or ``None``."""
    number = re.fullmatch(r"([0-9]{1,6})(?:\.0*)?", (value or "").strip())
    return int(number[1]) if number else None


def one_command(text: str) -> str:
    """``text`` for the console of an Unreal Engine 3 game, which runs what follows ``|`` as
    another command and ignores what follows ``//``."""
    text = re.sub(r"\bhttps?://", "", text.replace("|", "/"), flags=re.IGNORECASE)
    return re.sub(r"/{2,}", "/", text)


def _count(value: str | None) -> int:
    try:
        return max(0, int(value or 0))
    except ValueError:
        return 0
