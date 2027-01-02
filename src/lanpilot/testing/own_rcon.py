"""Simulators of games whose remote control is a protocol of its own.

They behave like the measured servers (docs/protocols/survival.md, unreal4.md, battleye.md):

* ``IsleSimulator``: The Isle: Evrima. TCP, binary. The server reads what has arrived about ten
  times a second and takes it for one packet, so a second command that comes with the first is lost.
  An address that logged in once stays authorised until the server ends, commands before a login
  get no answer, and kick, pause and unknown commands are never answered. ``command exit`` closes
  all connections; the server "comes back" at once. ``split`` writes long answers in pieces.
* ``PavlovSimulator``: Pavlov VR. TCP, the password as MD5, JSON answers ended by CR LF, no answer
  to a command it does not know, an empty line now and then (``sign_of_life``). ``SwitchMap`` says
  yes to everything; an unknown map ends in Datacenter, an unknown game type in Team Deathmatch.
  ``ignore_switches`` loses a switch (a real server does that while a map loads), ``loading`` makes
  ``ServerInfo`` fail.
* ``ReforgerSimulator``: Arma Reforger. The Steam query (UDP) names the scenario the server started
  with, however many others were loaded; ``restart_process()`` starts the program again. BattlEye
  RCon (UDP): commands run strictly in order, answers are messages that go one at a time, each
  until it is acknowledged, in parts of at most 1015 bytes, and the output of ``#ban`` comes
  behind the next command. ``drop`` swallows command datagrams, ``lose`` message datagrams,
  ``replay_old`` sends the message before again, ``noise`` and ``mangle`` damage the traffic.
* ``FrontSimulator``: The Front. The service port (TCP, text, no login) greets with ``Welcome to
  server`` and serves one connection at a time: a second one waits without a greeting until the
  first has closed. Answers end with an empty line, some commands have none (``stat foo``,
  ``acct``), an empty line makes the server hang up, a line over 1000 bytes kills the port
  (``dead``) until ``shutdown``, which closes every connection and brings the server back at once;
  ``acknowledges`` says whether ``shutdown acknowledged.`` arrives first. The Steam query (UDP, off
  with ``steam=False``) needs a challenge, calls the server by a number and says 200 places; the
  real name and the password flag are in its rules.

    async with IsleSimulator(password="secret") as server:
        adapter = IsleAdapter(
            IsleConnection(
                host="127.0.0.1", port=server.port, rcon_password=SecretStr("secret")
            )
        )
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import struct
import time
import zlib
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Callable
from types import TracebackType
from typing import Self, cast

A2S_QUERY = b"\xff\xff\xff\xffTSource Engine Query\x00"


class _Simulator(ABC):
    def __init__(self, password: str, players: dict[str, str]) -> None:
        self.password = password
        #: Name -> the id the game uses.
        self.players = players
        self.max_players = 8
        self.kicked: dict[str, str] = {}
        self.banned: dict[str, str] = {}
        self.messages: list[str] = []
        self.commands: list[str] = []
        self.stops = 0
        self.logins = 0
        self.bad_passwords = 0
        self.connections = 0
        self.port = 0

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.stop()

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...


# --- The Isle ----------------------------------------------------------------------------------


class _IsleSession(asyncio.Protocol):
    def __init__(self, server: IsleSimulator) -> None:
        self.server = server
        self.transport: asyncio.Transport | None = None
        self.host = ""
        self.authorised = False
        self._buffer = b""
        self._timer: asyncio.TimerHandle | None = None
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._writer: asyncio.Task[None] | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = cast(asyncio.Transport, transport)
        self.host = str(transport.get_extra_info("peername")[0])
        self.server.sessions.add(self)
        self.server.connections += 1
        self._writer = asyncio.get_running_loop().create_task(self._write())

    def data_received(self, data: bytes) -> None:
        self._buffer += data
        if self._timer is None:
            self._timer = asyncio.get_running_loop().call_later(self.server.tick, self._read)

    def connection_lost(self, exc: Exception | None) -> None:
        self.server.sessions.discard(self)
        if self._timer is not None:
            self._timer.cancel()
        if self._writer is not None:
            self._writer.cancel()

    def _read(self) -> None:
        self._timer = None
        data, self._buffer = self._buffer, b""
        self.server.handle(self, data)

    def say(self, text: str, *, then_close: bool = False) -> None:
        data = text.encode()
        step = self.server.split or len(data) or 1
        for start in range(0, len(data), step):
            self._queue.put_nowait(data[start : start + step])
        if then_close:
            self.hang_up()

    def hang_up(self) -> None:
        self._queue.put_nowait(None)

    async def _write(self) -> None:
        while (chunk := await self._queue.get()) is not None:
            assert self.transport is not None
            self.transport.write(chunk)
            if self.server.split:
                await asyncio.sleep(0.01)
        assert self.transport is not None
        self.transport.close()


class IsleSimulator(_Simulator):
    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "LANPilot test",
    ) -> None:
        """``players``: name -> the id the game uses."""
        super().__init__(password, dict(players or {}))
        self.name = name
        self.join_password = "secretjoin"  # noqa: S105
        #: Seconds between two looks at what has arrived.
        self.tick = 0.02
        #: Write answers in pieces of this many bytes (0: in one piece).
        self.split = 0
        #: Whether an address has to log in again on every connection.
        self.forgets_logins = False
        self.saves = 0
        self.sessions: set[_IsleSession] = set()
        self._authorised: set[str] = set()
        self._exiting = False
        self._server: asyncio.Server | None = None

    async def start(self) -> None:
        self._server = await asyncio.get_running_loop().create_server(
            lambda: _IsleSession(self), "127.0.0.1", 0
        )
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
        self.close_connections()
        await asyncio.sleep(0)

    def close_connections(self) -> None:
        for session in list(self.sessions):
            session.hang_up()

    def _known(self, session: _IsleSession) -> bool:
        return session.authorised or (not self.forgets_logins and session.host in self._authorised)

    def handle(self, session: _IsleSession, data: bytes) -> None:
        """Everything that has arrived is one packet: what follows its end is lost."""
        if not data:
            return
        end = data.find(b"\x00", 1)
        packet = data if end < 0 else data[:end]
        if packet[:1] == b"\x01":
            if packet[1:].decode("utf-8", "replace") == self.password or self._known(session):
                session.authorised = True
                self._authorised.add(session.host)
                self.logins += 1
                session.say("Password Accepted")
            else:
                self.bad_passwords += 1
                session.say("Incorrect Password", then_close=True)
        elif packet[:1] == b"\x02" and len(packet) >= 2 and self._known(session):
            number, text = packet[1], packet[2:].decode("utf-8", "replace")
            self.commands.append(f"{number:#04x} {text}".strip())
            answer = self.answer(number, text)
            if answer is not None:
                session.say(answer)
            if self._exiting:
                self._exiting = False
                self._authorised.clear()
                self.close_connections()

    def answer(self, number: int, data: str) -> str | None:
        """What the server says to a command; ``None``: nothing."""
        stamp = time.strftime("[%Y.%m.%d-%H.%M.%S] ")
        if number == 0x12:
            return (
                f"{stamp}ServerDetailsServerName: {self.name}, ServerPassword: "
                f"{self.join_password}, ServerMap: , ServerMaxPlayers: {self.max_players}, "
                f"ServerCurrentPlayers: {len(self.players)}, bEnableMutations: false, "
                "bEnableHumans: false, bServerPassword: true, bQueueEnabled: false, "
                "bServerWhitelist: false, bSpawnAI: true, bAllowRecordingReplay: true, "
                "bUseRegionSpawning: true, bUseRegionSpawnCooldown: true, "
                "RegionSpawnCooldownTimeSeconds: 0, ServerDayLengthMinutes: 1, "
                "ServerNightLengthMinutes: 0, bEnableGlobalChat: true\n"
            )
        if number == 0x40:
            if not self.players:
                return "PlayerList\n\n"
            ids = "".join(f"{key}," for key in self.players.values())
            names = "".join(f"{who.replace(',', '')}," for who in self.players)
            return f"PlayerList\n{ids}\n{names}"
        if number == 0x77:
            lines = "".join(f"Name: {who}, PlayerID: {key}\n" for who, key in self.players.items())
            return f"{stamp}PlayerData\n{lines}PlayerDataEnd\n"
        if number == 0x93:
            return f"{stamp}QueueEnabled: false, QueueLength: 0, PendingConnections: 0"
        if number == 0x50:
            self.saves += 1
            return f"{stamp}Game saved"
        if number == 0x10:
            self.messages.append(data)
            return f"{stamp}Announcement Sent: {data}"
        if number == 0x11:
            return f"{stamp}Direct Message"
        if number == 0x20:
            parts = data.split(",")
            if len(parts) < 4:
                return (
                    f"{stamp}Ban failed. Expected: PlayerName,PlayerID,Reason,Hours "
                    "(Hours 0 or less = permanent)"
                )
            self.banned[parts[1]] = parts[2]
            return f"{stamp}Player {parts[1]} banned permanently (not online)"
        if number == 0x24:
            if self.banned.pop(data, None) is None:
                return f"{stamp}Player {data} was not banned"
            return f"{stamp}Player {data} unbanned"
        if number == 0x30:
            parts = data.split(",")
            if len(parts) == 2 and all(parts):
                self.kicked[parts[0]] = parts[1]
                for who in [who for who, key in self.players.items() if key == parts[0]]:
                    del self.players[who]
            return None
        if number == 0x70:
            if data == "exit":
                self.stops += 1
                self._exiting = True
                return f"{stamp}Command exit execute result : Success"
            return f"{stamp}Command {data} execute result : False"
        return None


# --- Pavlov VR ---------------------------------------------------------------------------------

GAME_MODES = (
    "BR",
    "CTF",
    "CUSTOM",
    "DM",
    "GUN",
    "HIDE",
    "HNT",
    "INFECTION",
    "KH",
    "KOTH",
    "OITC",
    "PH",
    "PUSH",
    "SND",
    "TANKTDM",
    "TDM",
    "TTT",
    "TTTCLASSIC",
    "WW2GUN",
    "ZWV",
)
SOLO_MODES = ("DM", "GUN", "OITC")
KNOWN_MAPS = (
    "autumn",
    "bridge",
    "bunker",
    "carnival",
    "containeryard",
    "datacenter",
    "foundation",
    "haguenau",
    "harbor",
    "hospital",
    "industry",
    "japan",
    "killhouse",
    "ogcontainers",
    "sand",
    "santorini",
    "siberia",
    "stalingrad",
    "stalingrad_shack",
    "station",
    "containeryard_night",
    "datacenter_night",
    "industry_night",
    "sand_night",
    "santorini_night",
    "siberia_night",
    "stalingrad_night",
    "station_night",
)
PAVLOV_COMMANDS = (
    "AddMapRotation",
    "RemoveMapRotation",
    "Ban",
    "Banlist",
    "Kick",
    "MapList",
    "RefreshList",
    "InspectAll",
    "RotateMap",
    "ServerInfo",
    "SetBotDifficulty",
    "ShutdownServer",
    "SwitchMap",
    "Help",
)
PAVLOV_HELP = [
    "AddMapRotation MapID GameMode",
    "Ban UniqueID",
    "Banlist",
    "Kick UniqueID",
    "MapList",
    "RefreshList",
    "RotateMap",
    "ServerInfo",
    "SetBotDifficulty Easy|Normal|Hard",
    "ShutdownServer",
    "SwitchMap MapId GameMode",
]


class PavlovSimulator(_Simulator):
    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "LANPilot test",
    ) -> None:
        """``players``: name -> UniqueId."""
        super().__init__(password, dict(players or {}))
        self.name = name
        self.map = "datacenter"
        self.mode = "SND"
        self.rotation: list[tuple[str, str]] = [("datacenter", "SND"), ("bunker", "TDM")]
        #: ``ServerInfo`` fails like it does while a map loads.
        self.loading = False
        #: How many answers of ``ServerInfo`` fail after a switch.
        self.load_polls = 0
        #: Say yes to a switch, but stay where it is.
        self.ignore_switches = False
        #: An empty line before the next answer, as the server sends one every 30 seconds.
        self.sign_of_life = False
        #: Close the connection behind every answer.
        self.close_after_answer = False
        #: What the server says to a wrong or a right password instead of the usual.
        self.auth_reply: bytes | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._server: asyncio.Server | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
        self.drop_connections()
        await asyncio.sleep(0)

    def drop_connections(self) -> None:
        for writer in list(self._writers):
            writer.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writers.add(writer)
        try:
            writer.write(b"Password: ")
            digest = hashlib.md5(self.password.encode(), usedforsecurity=False)
            if await reader.readexactly(32) != digest.hexdigest().encode():
                self.bad_passwords += 1
                writer.write(self.auth_reply or b"Authenticated=0\r\n")
                await writer.drain()
                return
            self.logins += 1
            writer.write(self.auth_reply or b"Authenticated=1\r\n")
            while line := await reader.readline():
                text = line.decode("utf-8", "replace").strip("\r\n")
                self.commands.append(text)
                answer = self.handle(text)
                if self.sign_of_life:
                    writer.write(b"\r\n")
                if answer is not None:
                    writer.write(answer)
                    await writer.drain()
                    if self.close_after_answer:
                        return
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self._writers.discard(writer)
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()

    @staticmethod
    def encode(command: str, successful: bool = True, /, **fields: object) -> bytes:
        text = json.dumps({"Command": command, **fields, "Successful": successful}, indent="\t")
        return text.encode() + b"\r\n"

    def handle(self, line: str) -> bytes | None:
        """The answer to a line; ``None``: nothing."""
        words = line.split()
        wanted = words[0].lower() if words else ""
        name = next((item for item in PAVLOV_COMMANDS if item.lower() == wanted), None)
        arguments = words[1:]
        if name == "ServerInfo":
            if self.loading or self.load_polls > 0:
                self.load_polls = max(0, self.load_polls - 1)
                return self.encode(name, False)
            return self.encode(name, ServerInfo=self.info())
        if name == "MapList":
            maps = [{"MapId": key, "GameMode": mode} for key, mode in self.rotation]
            return self.encode(name, MapList=maps)
        if name == "AddMapRotation":
            self.rotation.append((arguments[0] if arguments else "", "".join(arguments[1:2])))
            return self.encode(name)
        if name == "RemoveMapRotation":
            entry = (arguments[0] if arguments else "", "".join(arguments[1:2]))
            if len(self.rotation) == 1:
                return self.encode(name)
            if entry in self.rotation:
                self.rotation.remove(entry)
                return self.encode(name)
            return self.encode(name, False)
        if name == "SwitchMap":
            if not self.ignore_switches:
                self.switch(arguments[0] if arguments else "", "".join(arguments[1:2]))
            return self.encode(name, SwitchMap=True)
        if name in ("RefreshList", "InspectAll"):
            listed = [self.player(who, key) for who, key in self.players.items()]
            return self.encode(
                name, **{"PlayerList" if name == "RefreshList" else "InspectList": listed}
            )
        if name in ("Kick", "Ban"):
            key = arguments[0] if arguments else ""
            present = [who for who, ident in self.players.items() if ident == key]
            if present:
                del self.players[present[0]]
                (self.kicked if name == "Kick" else self.banned)[key] = ""
            return self.encode(name, present != [], UniqueID=key, **{name: present != []})
        if name == "ShutdownServer":
            self.stops += 1
            return self.encode(name)
        if name == "Help":
            return self.encode(name, Help=PAVLOV_HELP)
        if name is not None:
            return self.encode(name)
        return None

    def switch(self, key: str, mode: str) -> None:
        small = key.lower()
        self.map = small if small in KNOWN_MAPS else "datacenter"
        self.mode = mode.upper() if mode.upper() in GAME_MODES else "TDM"
        self.load_polls = max(self.load_polls, 0)

    @staticmethod
    def player(name: str, key: str) -> dict[str, object]:
        return {
            "PlayerName": name,
            "UniqueId": key,
            "KDA": "3/1/2",
            "Score": "50",
            "Dead": False,
            "Cash": "3450",
            "TeamId": "1",
            "Ping": 39.857143402099609,
            "Gag": False,
        }

    def info(self) -> dict[str, object]:
        info: dict[str, object] = {
            "MapLabel": self.map,
            "MapName": self.map.replace("_", " ").title(),
            "GameMode": self.mode,
            "GameModeName": self.mode,
            "Mods": [],
            "ServerName": self.name,
            "Teams": self.mode not in SOLO_MODES,
        }
        if info["Teams"]:
            info |= {"Team0Score": "0", "Team1Score": "1"}
        return info | {
            "Round": "1",
            "RoundState": "Started",
            "PlayerCount": f"{len(self.players)}/{self.max_players}",
        }


# --- Arma Reforger -----------------------------------------------------------------------------

#: The file of a scenario and what the Steam query says for it.
SCENARIOS = (
    ("{ECC61978EDCC2B5A}Missions/23_Campaign.conf", "#AR-Campaign_ScenarioName_Everon"),
    ("{C700DB41F0C546E1}Missions/23_Campaign_Arland.conf", "#AR-MainMenu_ConflictArland_Name"),
    ("{59AD59368755F41A}Missions/21_GM_Eden.conf", "#AR-Editor_Mission_GM_Eden_Name"),
)
PART_BYTES = 1015
ECHO = "Processing Command: "


def packet(payload: bytes) -> bytes:
    body = b"\xff" + payload
    return b"BE" + struct.pack("<I", zlib.crc32(body)) + body


def payload_of(data: bytes) -> bytes | None:
    if len(data) <= 7 or data[:2] != b"BE" or data[6] != 0xFF:
        return None
    (crc,) = struct.unpack_from("<I", data, 2)
    return data[7:] if crc == zlib.crc32(data[6:]) else None


def parts_of(text: str) -> list[bytes]:
    """The messages of an output: cut at the last line break within the limit (the line break goes)
    or in the middle of a line that is longer."""
    rest, parts = text.encode(), []
    while rest:
        if len(rest) <= PART_BYTES:
            parts.append(rest)
            break
        cut = rest[:PART_BYTES].rfind(b"\n")
        if cut < 0:
            parts.append(rest[:PART_BYTES])
            rest = rest[PART_BYTES:]
        else:
            parts.append(rest[:cut])
            rest = rest[cut + 1 :]
    return parts


def a2s_info(
    name: str, map_name: str, game: str, players: int, most: int, version: str, port: int
) -> bytes:
    """What the server of Arma Reforger sends: no folder, app number 0, the game port behind."""
    texts = b"".join(text.encode() + b"\x00" for text in (name, map_name, "", game))
    return (
        b"\xff\xff\xff\xffI\x00"
        + texts
        + struct.pack("<HBBB", 0, players, most, 0)
        + b"dl\x00\x00"
        + version.encode()
        + b"\x00\xa1"
        + struct.pack("<H", port)
        + bytes(8)
        + b"\x00"
    )


class _Udp(asyncio.DatagramProtocol):
    def __init__(self, handler: Callable[[bytes, tuple[str, int]], None]) -> None:
        self.handler = handler
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        # No isinstance(): on Python 3.11 the transport is no DatagramTransport.
        self.transport = cast(asyncio.DatagramTransport, transport)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.handler(data, addr)


class _Client:
    """What the server knows about one address."""

    def __init__(self) -> None:
        self.expected = 0
        self.number = 0
        self.queue: deque[bytes] = deque()
        self.sent: tuple[int, bytes] | None = None
        self.timer: asyncio.TimerHandle | None = None
        self.last: bytes | None = None


class ReforgerSimulator(_Simulator):
    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "LANPilot test",
    ) -> None:
        """``players``: name -> identity. ``port``: the Steam query, ``rcon_port``: BattlEye."""
        super().__init__(password, dict(players or {}))
        self.name = name
        self.version = "1.9.0.42"
        self.game = "ArmaReforger"
        self.game_port = 52586
        self.rcon_port = 0
        self.scenarios: list[tuple[str, str]] = list(SCENARIOS)
        #: The file of the scenario that is loaded now.
        self.loaded = self.scenarios[0][0]
        #: A scenario is loading: ``#reload`` and ``#restart`` fail.
        self.loading = False
        self.restarts = 0
        #: Seconds before a message that is not acknowledged is sent again.
        self.resend = 0.05
        #: Ignore the first so many datagrams with a command.
        self.drop = 0
        #: Do not send the first so many datagrams with a message.
        self.lose = 0
        #: Send the message before again behind every message.
        self.replay_old = False
        #: Send every message twice.
        self.duplicate = False
        #: Sent before every datagram of the server.
        self.noise: list[bytes] = []
        #: Changes (or, with ``None``, swallows) every datagram of the server.
        self.mangle: Callable[[bytes], bytes | None] | None = None
        self._late: list[str] = []
        self._clients: dict[tuple[str, int], _Client] = {}
        self._rcon: _Udp | None = None
        self._query: _Udp | None = None

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        local = ("127.0.0.1", 0)
        transport, self._rcon = await loop.create_datagram_endpoint(
            lambda: _Udp(self._on_rcon), local_addr=local
        )
        self.rcon_port = transport.get_extra_info("sockname")[1]
        transport, self._query = await loop.create_datagram_endpoint(
            lambda: _Udp(self._on_query), local_addr=local
        )
        self.port = transport.get_extra_info("sockname")[1]

    async def stop(self) -> None:
        self._forget_clients()
        for end in (self._rcon, self._query):
            if end is not None and end.transport is not None:
                end.transport.close()

    def _forget_clients(self) -> None:
        for client in self._clients.values():
            if client.timer is not None:
                client.timer.cancel()
        self._clients.clear()

    def restart_process(self) -> None:
        """The program starts again: a new game port, no sessions, the first scenario."""
        self._forget_clients()
        self.game_port += 1
        self.loaded = self.scenarios[0][0]
        self.loading = False
        self._late.clear()

    # --- the Steam query ---------------------------------------------------------------

    def info(self) -> bytes:
        return a2s_info(
            self.name,
            self.scenarios[0][1],
            self.game,
            len(self.players),
            self.max_players,
            self.version,
            self.game_port,
        )

    def _on_query(self, data: bytes, addr: tuple[str, int]) -> None:
        if data.startswith(A2S_QUERY) and self._query is not None and self._query.transport:
            self._query.transport.sendto(self.info(), addr)

    # --- BattlEye ----------------------------------------------------------------------

    def _transmit(self, data: bytes, addr: tuple[str, int]) -> None:
        if self._rcon is None or self._rcon.transport is None:
            return
        for junk in self.noise:
            self._rcon.transport.sendto(junk, addr)
        changed = self.mangle(data) if self.mangle else data
        if changed is not None:
            self._rcon.transport.sendto(changed, addr)

    def _on_rcon(self, data: bytes, addr: tuple[str, int]) -> None:
        payload = payload_of(data)
        if payload is None or (len(payload) < 2 and payload[:1] != b"\x00"):
            return
        client = self._clients.get(addr)
        if payload[0] == 0:
            self._login(addr, payload[1:])
        elif client is None:
            return  # forgotten: no word
        elif payload[0] == 1:
            if self.drop > 0:
                self.drop -= 1
                return
            number = payload[1]
            self._transmit(packet(bytes((1, number))), addr)
            if number == client.expected:
                client.expected = (client.expected + 1) % 256
                self._command(addr, client, payload[2:].decode("utf-8", "replace"))
            # Before it: a repeated command is not run again. After it: lost.
        elif payload[0] == 2 and client.sent is not None and client.sent[0] == payload[1]:
            self._arrived(addr, client)

    def _login(self, addr: tuple[str, int], given: bytes) -> None:
        if given.decode("utf-8", "replace") != self.password:
            self.bad_passwords += 1
            self._transmit(packet(b"\x00\x00"), addr)
            return
        old = self._clients.pop(addr, None)
        if old is not None and old.timer is not None:
            old.timer.cancel()
        self.logins += 1
        self._clients[addr] = client = _Client()
        self._transmit(packet(b"\x00\x01"), addr)
        self._say(addr, client, [b"Logged In! Client ID: #0"])

    def _say(self, addr: tuple[str, int], client: _Client, texts: list[bytes]) -> None:
        client.queue.extend(texts)
        if client.sent is None:
            self._send_next(addr, client)

    def _send_next(self, addr: tuple[str, int], client: _Client) -> None:
        if not client.queue:
            return
        text = client.queue.popleft()
        number, client.number = client.number, (client.number + 1) % 256
        client.sent = (number, bytes((2, number)) + text)
        self._send_sent(addr, client)

    def _send_sent(self, addr: tuple[str, int], client: _Client) -> None:
        if client.sent is None:
            return
        data = packet(client.sent[1])
        if self.lose > 0:
            self.lose -= 1
        else:
            if self.replay_old and client.last is not None:
                self._transmit(packet(client.last), addr)
            self._transmit(data, addr)
            if self.duplicate:
                self._transmit(data, addr)
        client.timer = asyncio.get_running_loop().call_later(
            self.resend, self._send_sent, addr, client
        )

    def _arrived(self, addr: tuple[str, int], client: _Client) -> None:
        if client.timer is not None:
            client.timer.cancel()
            client.timer = None
        client.last = client.sent[1] if client.sent else None
        client.sent = None
        self._send_next(addr, client)

    def _command(self, addr: tuple[str, int], client: _Client, command: str) -> None:
        self.commands.append(command)
        due, self._late = self._late, []
        output = self.run(command)
        messages = [(ECHO + command).encode(), *(parts_of(output) if output else [])]
        messages += [text.encode() for text in due]
        self._say(addr, client, messages)

    def run(self, command: str) -> str:
        """The output of a command; ``""``: none."""
        name, _, rest = command.removeprefix("#").partition(" ")
        rest = rest.strip()
        name = name.lower()
        names = list(self.players)
        if name == "players":
            lines = [
                f"\n{at} ; {key} ; {who}" for at, (who, key) in enumerate(self.players.items(), 1)
            ]
            return "Players on server: [Player#] ; [Player UID] ; [Player Name]" + "".join(lines)
        if name == "missions":
            keys = [key for key, _ in self.scenarios if rest in key.lower()]
            if not keys:
                return f'No mission(s) matching filter "{rest}" found.'
            return f'Found {len(keys)} mission(s) matching filter "{rest}":\n' + "\n".join(keys)
        if name == "reload":
            if not rest:
                return "invalid parameters 'reload'"
            found = [key for key, _ in self.scenarios if rest in key.lower()]
            if self.loading or not found:
                return f"error 'reload {rest}'"
            self.loaded = found[0]
            return ""
        if name == "restart":
            if self.loading:
                return "error 'restart'"
            self.restarts += 1
            return ""
        if name == "kick":
            if not re.fullmatch(r"\d{1,6}", rest):
                return "Not Valid Player ID"
            if not 1 <= int(rest) <= len(names):
                return "Player not found"
            who = names[int(rest) - 1]
            self.kicked[self.players.pop(who)] = ""
            return f"Player '{who}' kicked!"
        if name == "ban":
            return self._ban(rest)
        if name == "shutdown":
            self.stops += 1
            return ""
        return f"unknown command '{command.removeprefix('#')}'"

    def _ban(self, rest: str) -> str:
        words = rest.split(maxsplit=3)
        if words[:1] == ["list"]:
            self._late.append(
                "Server has no bans to list." if not self.banned else "\n".join(self.banned)
            )
            return ""
        if words[:1] != ["create"] or len(words) < 3:
            return "invalid parameters 'ban'"
        names = list(self.players)
        if not re.fullmatch(r"\d{1,6}", words[1]) or not 1 <= int(words[1]) <= len(names):
            return "Player not found"
        who = names[int(words[1]) - 1]
        self.banned[self.players.pop(who)] = words[3] if len(words) > 3 else ""
        self._late.append(f"Player '{who}' banned!")
        return ""


# --- The Front ---------------------------------------------------------------------------------

FRONT_GREETING = b"Welcome to server\r\n\r\n"
FRONT_END = b"\r\n\r\n"
FRONT_CHALLENGE = b"\x0a\x0b\x0c\x0d"
FRONT_MAX_LINE = 1000
STEAM_HEADER = b"\xff\xff\xff\xff"
A2S_RULES_QUERY = STEAM_HEADER + b"V"


class FrontSimulator(_Simulator):
    def __init__(
        self,
        *,
        players: dict[str, str] | None = None,
        name: str = "LANPilot test",
        steam: bool = True,
    ) -> None:
        """``players``: name -> account. ``port``: the Steam query, ``service_port``: the text."""
        super().__init__("", dict(players or {}))
        self.name = name
        #: Whether the Steam query answers.
        self.steam = steam
        #: Whether ``shutdown acknowledged.`` arrives before the connection closes.
        self.acknowledges = True
        #: The service port was killed by a long line: connections come, no greeting.
        self.dead = False
        self.max_players = 8
        self.max_queue = 50
        self.threshold = 8
        #: How many wait for a place.
        self.queue_size = 0
        self.saves = 0
        #: How many datagrams the query port got, answered or not.
        self.queries = 0
        #: Changes to the rules of the Steam query.
        self.rule_changes: dict[str, str] = {}
        self.service_port = 0
        self._turn = asyncio.Lock()
        self._writers: set[asyncio.StreamWriter] = set()
        self._server: asyncio.Server | None = None
        self._query: _Udp | None = None

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self._server = await asyncio.start_server(
            self._handle, "127.0.0.1", 0, limit=FRONT_MAX_LINE * 64
        )
        self.service_port = self._server.sockets[0].getsockname()[1]
        transport, self._query = await loop.create_datagram_endpoint(
            lambda: _Udp(self._on_query), local_addr=("127.0.0.1", 0)
        )
        self.port = transport.get_extra_info("sockname")[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
        if self._query is not None and self._query.transport is not None:
            self._query.transport.close()
        self.drop_connections()
        await asyncio.sleep(0)

    def drop_connections(self) -> None:
        for writer in list(self._writers):
            writer.close()

    def restart_process(self) -> None:
        """The program starts again: the settings are the first ones, the port lives."""
        self.dead = False
        self.max_players, self.max_queue, self.threshold = 8, 50, 8
        self.drop_connections()

    # --- the service port --------------------------------------------------------------

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writers.add(writer)
        try:
            if self.dead:
                await reader.read()  # accepted, never greeted
                return
            async with self._turn:
                if self._killed():  # while it waited
                    await reader.read()
                    return
                writer.write(FRONT_GREETING)
                await writer.drain()
                await self._serve_lines(reader, writer)
        except (ConnectionError, OSError):
            pass
        finally:
            self._writers.discard(writer)
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()

    async def _serve_lines(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        while True:
            try:
                line = await reader.readline()
            except (ValueError, asyncio.LimitOverrunError):
                self.dead = True
                return
            if not line.endswith(b"\n"):
                return
            if len(line) > FRONT_MAX_LINE:
                self.dead = True
                return
            text = line.rstrip(b"\r\n").decode("utf-8", "replace")
            if not text:
                return  # an empty line: the server hangs up
            self.commands.append(text)
            words = text.replace('"', "").removeprefix("?").split()
            if words and words[0].lower().rstrip("?") == "shutdown":
                self.stops += 1
                self.saves += 1
                if self.acknowledges:
                    writer.write(b"shutdown acknowledged." + FRONT_END)
                    await writer.drain()
                self.restart_process()
                return
            answer = self.run(words)
            if answer is not None:
                writer.write(answer.encode() + FRONT_END)
                await writer.drain()

    def _killed(self) -> bool:
        return self.dead

    def run(self, words: list[str]) -> str | None:
        """The answer to a command; ``None``: nothing."""
        if not words:
            return "unsupport command"
        name, arguments = words[0].lower(), words[1:]
        if name == "queue":
            return self._queue(arguments)
        if name == "stat":
            if not arguments:
                return "err: need args"
            kinds = ("player", "charater", "npc", "supply", "construction", "vehicle", "resource")
            if arguments[0].lower() not in kinds:
                return None
            if arguments[0].lower() == "player":
                return str(len(self.players))
            return "1340" if arguments[0].lower() == "resource" else "0"
        if name == "save":
            self.saves += 1
            return "save complete"
        if name == "acct":
            if len(arguments) < 2 or arguments[0].lower() not in ("state", "kick"):
                return None
            return "unknown" if arguments[0].lower() == "state" else "ok"
        if name == "exec":
            return " ".join(arguments) + "  failed!"
        return "unsupport command"

    def _queue(self, arguments: list[str]) -> str:
        if not arguments:
            return (
                f"max player={self.max_players}, queue threshold={self.threshold}, "
                f"max queue={self.max_queue}, queue size={self.queue_size}, reserved=0, "
                f"lobby player=0, travel players=0, game players={len(self.players)}, gm num=0"
            )
        names = {
            "setmaxplayer": "max_players",
            "setmaxqueue": "max_queue",
            "setthreshold": "threshold",
        }
        field = names.get(arguments[0].lower())
        if field is None or len(arguments) != 2 or not arguments[1].isdecimal():
            return "invalid command"
        setattr(self, field, int(arguments[1]))
        return "ok"

    # --- the Steam query ---------------------------------------------------------------

    def info_answer(self) -> bytes:
        texts = b"".join(
            text.encode() + b"\x00"
            for text in ("90000000000000001", "CooolMap", "ProjectWar", "ProjectWar")
        )
        return (
            STEAM_HEADER
            + b"I\x11"
            + texts
            + struct.pack("<HBBB", 0, len(self.players), 200, 0)
            + b"dl\x00\x00"
            + b"1.0.0.0\x00"
        )

    def rules(self) -> dict[str, str]:
        return {
            "BeaconPort_i": "7972",
            "FServerInfoData_HasPWD_b": "true",
            "GameMode_s": "PVP",
            "ServerName_s": self.name,
            "P2PPORT": "7971",
        } | self.rule_changes

    def rules_answer(self) -> bytes:
        rules = self.rules()
        body = b"".join(f"{key}\x00{value}\x00".encode() for key, value in rules.items())
        return STEAM_HEADER + b"E" + struct.pack("<h", len(rules)) + body

    def _on_query(self, data: bytes, addr: tuple[str, int]) -> None:
        self.queries += 1
        if not self.steam or self._query is None or self._query.transport is None:
            return
        challenge = STEAM_HEADER + b"A" + FRONT_CHALLENGE
        if data == A2S_QUERY or data == A2S_RULES_QUERY + STEAM_HEADER:
            answer = challenge
        elif data == A2S_QUERY + FRONT_CHALLENGE:
            answer = self.info_answer()
        elif data == A2S_RULES_QUERY + FRONT_CHALLENGE:
            answer = self.rules_answer()
        else:
            return
        self._query.transport.sendto(answer, addr)
