"""Project CARS over the HTTP API of its dedicated server.

Protocol facts and how they were measured: docs/games/projectcars.md. What to know:

* The server has no race of its own. A session begins when the first player joins, with the "next
  attributes", and takes them again whenever everybody is back in the lobby. LANPilot sets these.
* The API cannot read the next attributes back, and answers "ok" to every value. The Steam query
  has the most important ones, so LANPilot looks there.
* The tracks are the maps; they have numbers, and the server lists them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from ipaddress import IPv4Network
from typing import Any

from pydantic import Field, SecretStr

from lanpilot.core.adapters import (
    Capability,
    CommandRejectedError,
    ConnectionSettings,
    DiscoveredServer,
    GameAdapter,
    LimitField,
    Limits,
    MapRef,
    Player,
    ServerStatus,
)
from lanpilot.core.transports import a2s
from lanpilot.core.transports.projectcars import STATUS, ProjectCarsApi
from lanpilot.games.common import QUERY_TIMEOUT_SECONDS, find_by_a2s, shown
from lanpilot.i18n import M

QUERY_PORT = 27016
STEAM_FOLDER = "ProjectCARS"
TIMED_RACE = 1 << 20  # of the session's flags
BAN_SECONDS = 10 * 365 * 24 * 3600  # the server only knows bans that end
MAX_TRACKS = 1000

LAPS = LimitField("race", M("Length of the race"), M("laps"), least=1, most=200)
MINUTES = replace(LAPS, unit=M("minutes"), most=600)

# What the API calls the states of a session.
STATES = {
    "Lobby": M("Lobby"),
    "Loading": M("Loading"),
    "Race": M("Race"),
    "PostRace": M("After the race"),
    "Returning": M("Back to the lobby"),
}


class ProjectCarsConnection(ConnectionSettings):
    port: int = Field(
        default=9000,
        title=M("API port"),
        description=M(
            "httpApiPort in server.cfg (TCP). It needs enableHttpApi : true, and httpApiInterface "
            'set to "" so that LANPilot reaches it.'
        ),
        ge=1,
        le=65535,
    )
    user: str = Field(
        default="lanpilot",
        title=M("User name"),
        description=M("From httpApiUsers; the user has to be in both groups, private and admin."),
        min_length=1,
        max_length=64,
    )
    password: SecretStr = Field(
        title=M("Password"),
        description=M("The user's password. It crosses the network in plain text."),
        min_length=1,
    )
    query_port: int = Field(
        default=QUERY_PORT,
        title=M("Query port"),
        description=M("queryPort in server.cfg (UDP)."),
        ge=1,
        le=65535,
    )


def _number(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _setting(rules: Mapping[str, str], name: str) -> int | None:
    try:
        return int(rules.get(name, ""))
    except ValueError:
        return None


class ProjectCarsAdapter(GameAdapter):
    id = "projectcars"
    name = "Project CARS"
    family = "projectcars"
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.BAN,
            Capability.LIMITS,
            Capability.CHAT,
            Capability.DISCOVER,
        }
    )
    connection_schema = ProjectCarsConnection

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, ProjectCarsConnection)  # noqa: S101 - see base class
        self._api = ProjectCarsApi(
            connection.host,
            connection.port,
            connection.user,
            connection.password.get_secret_value(),
        )
        self._query_address = (connection.host, connection.query_port)
        self._tracks: dict[str, str] = {}  # number -> name

    # --- status --------------------------------------------------------------------------

    async def _session(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """The session, and its attributes, which are all 0 while there is none."""
        session = await self._api.call(
            STATUS, {"attributes": "1", "members": "1", "participants": "0"}
        )
        attributes = session.get("attributes")
        return session, attributes if isinstance(attributes, dict) else {}

    async def _rules(self) -> dict[str, str]:
        return await a2s.query_rules(*self._query_address, QUERY_TIMEOUT_SECONDS)

    async def query(self) -> ServerStatus:
        session, attributes = await self._session()
        info = await a2s.query_info(*self._query_address, QUERY_TIMEOUT_SECONDS)
        if not self._tracks:
            await self.list_maps()
        running = session.get("state") == "Running"
        # The query cuts the name of a track off after 31 bytes, so its number counts.
        number = _number(attributes.get("TrackId")) if running else None
        if number is None:
            number = _setting(await self._rules(), "TrackId")
        name = self._tracks.get(str(number))
        state = attributes.get("SessionState")
        details: dict[str, str] = {}
        if not running:
            details[M("Session")] = M("Begins when somebody joins")
        elif isinstance(state, str) and state in STATES:
            details[M("Session")] = STATES[state]
        if info.version:
            details[M("Version")] = shown(info.version)
        return ServerStatus(
            name=shown(info.name, self.name),
            players=len(self._members(session)),
            max_players=info.max_players,
            map=MapRef(str(number), name) if name else None,
            password_protected=info.password,
            details=details,
        )

    # --- tracks --------------------------------------------------------------------------

    async def list_maps(self) -> Sequence[MapRef]:
        answer = (await self._api.call("list/tracks")).get("list")
        tracks: dict[str, str] = {}
        for item in answer[:MAX_TRACKS] if isinstance(answer, list) else []:
            if not isinstance(item, dict):
                continue
            number, name = _number(item.get("id")), shown(item.get("name") or "")
            if number is not None and name:
                tracks[str(number)] = name
        self._tracks = tracks
        return [MapRef(number, name) for number, name in tracks.items()]

    async def change_map(self, target: MapRef) -> None:
        if not self._tracks:
            await self.list_maps()
        if target.key not in self._tracks:
            raise CommandRejectedError(M("The server does not have this map."))
        # With the second attribute the players cannot choose another track in the lobby.
        await self._set({"TrackId": int(target.key), "ServerControlsTrack": 1})
        if _setting(await self._rules(), "TrackId") != int(target.key):
            raise CommandRejectedError(M("The server did not take over the map."))

    async def _set(self, attributes: Mapping[str, int]) -> None:
        """For the next session, and for the one that runs while it is in the lobby."""
        values = {f"session_{name}": f"{value:d}" for name, value in attributes.items()}
        await self._api.call("session/set_next_attributes", values)
        _, now = await self._session()
        if now.get("SessionState") == "Lobby":
            await self._api.call("session/set_attributes", values)

    # --- limits --------------------------------------------------------------------------

    async def read_limits(self) -> Limits:
        rules = await self._rules()
        length = _setting(rules, "Race1Length")
        timed = bool((_setting(rules, "SessionFlags") or 0) & TIMED_RACE)
        field = MINUTES if timed else LAPS
        fits = length is not None and field.least <= length <= field.most
        session, now = await self._session()
        waits = session.get("state") == "Running" and now.get("Race1Length") != length
        return Limits("", (field,), {field.key: length if fits else None}, pending=waits)

    async def set_limits(self, values: Mapping[str, int]) -> None:
        if LAPS.key in values:
            await self._set({"Race1Length": values[LAPS.key]})

    # --- players and chat ------------------------------------------------------------------

    @staticmethod
    def _members(session: Mapping[str, Any]) -> list[Player]:
        members = session.get("members")
        players = []
        for item in members if isinstance(members, list) else []:
            number = _number(item.get("refid")) if isinstance(item, dict) else None
            if number is None:
                continue
            attributes = item.get("attributes")
            ping = _number(attributes.get("Ping")) if isinstance(attributes, dict) else None
            players.append(
                Player(
                    id=str(number),
                    name=shown(item.get("name") or "") or str(number),
                    ping=None if ping is None else max(0, ping),
                )
            )
        return players

    async def list_players(self) -> Sequence[Player]:
        return self._members((await self._session())[0])

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._remove(player, {})

    async def ban(self, player: Player, reason: str = "") -> None:
        """For ten years; the server's own blacklist is a file."""
        await self._remove(player, {"ban": str(BAN_SECONDS)})

    async def _remove(self, player: Player, values: Mapping[str, str]) -> None:
        same = [item for item in await self.list_players() if item.id == player.id]
        if len(same) != 1 or same[0].name != player.name:
            raise CommandRejectedError(M("No player named {name} is online.", name=player.name))
        await self._api.call("session/kick", {"refid": same[0].id, **values})

    async def say(self, message: str) -> None:
        session, _ = await self._session()
        # Without a session the server refuses messages; nobody would read them either.
        if session.get("state") == "Running" and message.strip():
            await self._api.call("session/send_chat", {"message": message})

    # --- search in the LAN -------------------------------------------------------------------

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float = 1.5
    ) -> Sequence[DiscoveredServer]:
        found = await find_by_a2s(cls.id, STEAM_FOLDER, networks, wait, (QUERY_PORT,))
        # The answer does not name the port of the API.
        return [replace(item, port=None, values={"query_port": str(item.port)}) for item in found]
