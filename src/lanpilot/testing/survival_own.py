"""Simulators of the survival games that have a remote control of their own.

They behave like the measured servers (docs/games/survival.md, docs/protocols/survival.md):

* ``SevenDaysSimulator``: 7 Days to Die. The telnet console, which mixes its log into the answers
  until told not to, the information on the game port (TCP) and the LAN search (UDP 11000).
* ``SatisfactorySimulator``: the HTTPS API with a certificate made on the spot, and the UDP query on
  the same port. ``load_delay`` is how long ``LoadGame`` takes to answer.
* ``EcoSimulator``: Source RCON with one packet per answer, which closes the connection instead of
  sending an answer of more than 4096 bytes, and the ``/info`` page of the web server.

Like the other simulators, ``port`` is the one the status is asked on where it is not TCP. A server
that was told to stop is started again at once, as under a service manager, except Satisfactory,
which stays down.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import functools
import json
import re
import secrets
import ssl
import struct
import tempfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Any, ClassVar

from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from lanpilot.testing.survival import RconSimulator, _Simulator, _WebSimulator

LOG_LINE = "2027-01-01T03:21:18 289.557 INF Executing command '{}' by Telnet from 192.0.2.7:60946"

# --- 7 Days to Die --------------------------------------------------------------------------


def split_arguments(line: str) -> tuple[list[str], str]:
    """The words of a console line and an error: words are split at spaces, and a word in quotes
    may contain spaces and, as ``""``, a quote."""
    words: list[str] = []
    word: str | None = None
    at = 0
    while at < len(line):
        char = line[at]
        if char == " ":
            if word is not None:
                words.append(word)
            word = None
        elif char == '"' and word is None:
            start, word = at, ""
            at += 1
            while True:
                if at >= len(line):
                    return words, f"Quotation started at position {start} was not closed"
                if line[at] == '"':
                    if line[at + 1 : at + 2] != '"':
                        break
                    at += 1
                word += line[at]
                at += 1
        else:
            word = (word or "") + char
        at += 1
    if word is not None:
        words.append(word)
    return words, ""


class SevenDaysSimulator(_Simulator):
    """``players``: name -> the number of the player in the world. ``rcon_port`` is the telnet
    port, ``game_port`` the one of the information, ``port`` the UDP port of the LAN search."""

    #: The commands with all their names and what the help says about them.
    COMMANDS = (
        (("admin",), "Manage user permission levels"),
        (("ban",), "Manage ban entries"),
        (("exit",), "closes the session"),
        (("getgamepref", "ggp"), "gets a game preference"),
        (("gettime", "gt"), "get the current game time"),
        (("help",), "Help on help"),
        (("kick",), "kicks a user from the server"),
        (("listplayers", "lp"), "lists all players"),
        (("loglevel",), "set log level for the connection"),
        (("saveworld", "sa"), "saves the world to disk"),
        (("say",), "Send a message to all connected clients"),
        (("shutdown",), "shuts down the game"),
    )
    #: Commands that need a world.
    NEED_GAME = frozenset(
        {"listplayers", "kick", "ban", "say", "gettime", "saveworld", "getgamepref", "admin"}
    )

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "Test",
        world: str = "Navezgane",
    ) -> None:
        super().__init__(password, dict(players or {}))
        self.max_players = 8
        self.name = name
        self.world = world
        self.game_port = 0
        #: Whether the world is still loading.
        self.loading = False
        #: Whether ``loglevel ALL false`` works.
        self.loglevel_works = True
        #: Whether the server reads commands and does not answer.
        self.deaf = False
        #: What is sent instead of the greeting, the information and the answer to the search.
        self.garbage: bytes | None = None
        #: What the information port sends instead of its information.
        self.info_raw: bytes | None = None
        #: Answers that replace the usual ones, by the first name of the command.
        self.raw: dict[str, str] = {}
        self.saves = 0
        self.info_connections = 0
        self._telnet: asyncio.Server | None = None
        self._info: asyncio.Server | None = None
        self._writers: dict[asyncio.StreamWriter, None] = {}

    async def _serve(self) -> int:
        self._telnet = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self._info = await asyncio.start_server(self._send_info, "127.0.0.1", 0)
        self.game_port = int(self._info.sockets[0].getsockname()[1])
        return int(self._telnet.sockets[0].getsockname()[1])

    async def stop(self) -> None:
        await super().stop()
        for server in (self._telnet, self._info):
            if server is not None:
                server.close()
        self.hang_up()

    def hang_up(self) -> None:
        for writer in list(self._writers):
            writer.close()

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or data:
            return None
        return self.garbage if self.garbage is not None else struct.pack("<I", self.game_port)

    def platform_id(self, name: str) -> str:
        number = self.players[name]
        return f"Steam_{76561198000000000 + (int(number) if number.isdigit() else 1)}"

    def information(self) -> bytes:
        values = {
            "GameType": "7DTD",
            "GameName": self.name,
            "GameHost": f"{self.name} Host",
            "GameMode": "GameModeSurvival",
            "LevelName": self.world,
            "ServerVersion": "V.3.50.16",
            "MaxPlayers": str(self.max_players),
            "CurrentPlayers": str(len(self.players)),
            "Port": str(self.game_port),
            "CurrentServerTime": "7000",
            "IsPasswordProtected": "True",
        }
        text = "".join(f"{key}:{value};\r\n" for key, value in values.items()).encode()
        return f"{len(text):05}\r\n".encode() + text

    async def _send_info(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.info_connections += 1
        data = self.information()
        if self.garbage is not None:
            data = self.garbage
        elif self.info_raw is not None:
            data = self.info_raw
        writer.write(data)
        with contextlib.suppress(ConnectionError):
            await writer.drain()
        writer.close()

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writers[writer] = None
        if self.garbage is not None:
            writer.write(self.garbage)
        writer.write(b"Please enter password:\r\n")
        failures, logged_in, logs, stops = 0, False, True, self.stops
        try:
            async for text in self._lines(reader):
                if not logged_in:
                    if text == self.password:
                        logged_in = True
                        writer.write(self.greeting().replace("\n", "\r\n").encode())
                        continue
                    failures += 1
                    self.bad_passwords += 1
                    if failures >= 10:
                        writer.write(b"Too many failed login attempts!\r\n")
                        break
                    writer.write(b"Password incorrect, please enter password:\r\n")
                elif not self.deaf:
                    answer, logs = self.run(text, logs)
                    writer.write(answer.replace("\n", "\r\n").encode())
                    if self.stops != stops:
                        self.hang_up()
                        break
                    if text.strip().lower() == "exit":
                        break
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self._writers.pop(writer, None)
            writer.close()

    @staticmethod
    async def _lines(reader: asyncio.StreamReader) -> AsyncIterator[str]:
        """The lines that are not empty. Like the real server, it takes only 64 characters of what
        arrives, and the rest when more does."""
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        line, held = "", ""
        while data := await reader.read(1024):
            text = decoder.decode(data)
            taken, held = held + text[:64], text[64:]
            for ch in taken:
                if ch not in "\r\n":
                    line += ch
                elif line.strip():
                    text, line = line.strip(), ""
                    yield text

    def greeting(self) -> str:
        return (
            "Logon successful.\n\n\n\n*** Connected with 7DTD server.\n"
            "*** Server version: V 3.5.0 (b16) Compatibility Version: V 3.5.0\n"
            "*** Dedicated server only build\n\n"
            f"Server IP:   Any\nServer port: {self.game_port}\nMax players: {self.max_players}\n"
            f"Game mode:   GameModeSurvival\nWorld:       {self.world}\nGame name:   {self.name}\n"
            "Difficulty:  1\n\n"
            "Press 'help' to get a list of all commands. Press 'exit' to end session.\n\n"
        )

    def run(self, line: str, logs: bool) -> tuple[str, bool]:
        """What one line makes the server send, and whether the connection gets log lines."""
        words, error = split_arguments(line)
        if error:
            return f"*** ERROR: {error}\n", logs
        if not words:
            return "", logs
        typed = words[0]
        name = next(
            (names[0] for names, _ in self.COMMANDS if typed.lower() in names),
            None,
        )
        if name is None:
            return f"*** ERROR: unknown command '{typed}'\n", logs
        text = f"{LOG_LINE.format(line)}\n" if logs else ""
        if name != "loglevel":
            self.commands.append(line)
        if self.loading and name in self.NEED_GAME:
            answer = f"*** ERROR: Command '{typed}' can only be executed when a game is started."
        elif name in self.raw:
            answer = self.raw[name]
        else:
            answer = self._command(name, words[1:])
        if name == "loglevel" and self.loglevel_works and words[1:3] == ["ALL", "false"]:
            logs = False
        return text + (answer + "\n" if answer else ""), logs

    def _find(self, wanted: str) -> str | None:
        """The player: the number of somebody in the world first, then a name."""
        for name, number in self.players.items():
            if wanted == number:
                return name
        return wanted if wanted in self.players else None

    def _command(self, name: str, arguments: list[str]) -> str:
        wrong = "*** ERROR: Wrong number of arguments"
        if name == "listplayers":
            lines = [
                f"{at}. id={number}, {who}, pos=(1.0, 2.0, 3.0), rot=(0.0, 0.0, 0.0), "
                f"remote=True, health=100, deaths=0, zombies=0, players=0, score=0, level=1, "
                f"pltfmid={self.platform_id(who)}, crossid=<unknown>, ip=192.0.2.9, ping=12"
                for at, (who, number) in enumerate(self.players.items())
            ]
            return "\n".join([*lines, f"Total of {len(lines)} in the game"])
        if name == "kick":
            if len(arguments) not in (1, 2):
                return wrong
            who = self._find(arguments[0])
            if who is None:
                return f'"{arguments[0]}" is not a valid entity id, player name or user id.'
            reason = arguments[1] if len(arguments) == 2 else ""
            del self.players[who]
            self.kicked[who] = reason
            return f"Kicking Player {who}: {reason}"
        if name == "ban":
            units = ("minutes", "hours", "days", "weeks", "months", "years")
            if arguments[:1] != ["add"] or len(arguments) not in (4, 5):
                return wrong
            if not arguments[2].isdigit() or arguments[3] not in units:
                return "*** ERROR: Invalid duration"
            who = self._find(arguments[1])
            if who is None:
                return f'"{arguments[1]}" is not a valid entity id, player name or user id.'
            reason = arguments[4] if len(arguments) == 5 else ""
            platform = self.platform_id(who)
            del self.players[who]
            self.banned[who] = reason
            return f"{platform} banned until 2127-01-01 00:00:00, reason: {reason}."
        if name == "say":
            if len(arguments) != 1:
                return wrong
            self.messages.append(arguments[0])
            return ""
        if name == "gettime":
            return "Day 1, 07:00"
        if name == "getgamepref":
            if arguments == ["ServerMaxPlayerCount"]:
                return f"GamePref.ServerMaxPlayerCount = {self.max_players}"
            return "*** ERROR: Unknown game pref"
        if name == "saveworld":
            self.saves += 1
            return "World saved"
        if name == "shutdown":
            self.stops += 1
            return "Shutting server down..."
        if name == "loglevel":
            return (
                "Disabling all loglevels on this connection." if arguments[1:] == ["false"] else ""
            )
        if name == "help":
            lines = [f" {' '.join(names)} => {text}" for names, text in self.COMMANDS]
            return "\n".join(["*** List of Commands ***", *lines])
        return ""


# --- Satisfactory ---------------------------------------------------------------------------

MAGIC = b"\xd5\xf6"


@functools.cache
def certificate() -> tuple[bytes, bytes]:
    """A self-signed certificate and its key, both PEM; made once per run of the tests."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return made.public_bytes(serialization.Encoding.PEM), pem


def stamp(minute: int) -> str:
    """A time like the server writes it in its list of saves; later minutes sort later."""
    return (datetime(2027, 1, 1, 2, tzinfo=UTC) + timedelta(minutes=minute)).strftime(
        "%Y.%m.%d-%H.%M.%S"
    )


class SatisfactorySimulator(_WebSimulator):
    """The API and the query on one port (``port`` and ``rcon_port`` are the same).

    ``players`` is unused: the server tells how many play (``connected``), not who.
    """

    #: The scope every function needs.
    FUNCTIONS: ClassVar[dict[str, str]] = {
        "QueryServerState": "Client",
        "EnumerateSessions": "Administrator",
        "SaveGame": "Administrator",
        "LoadGame": "Administrator",
        "RunCommand": "Administrator",
        "Shutdown": "Administrator",
    }

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        client_password: str = "",
        sessions: tuple[str, ...] = ("Alpha", "Beta"),
        name: str = "Satisfactory Test",
        load_delay: float = 0.0,
    ) -> None:
        super().__init__(password, {})
        self.client_password = client_password
        self.name = name
        self.load_delay = load_delay
        self.max_players = 4
        self.connected = 0
        #: Session -> name of a save -> its time.
        self.sessions = {
            session: {f"{session}_autosave_{at}": stamp(10 * n + at) for at in range(2)}
            for n, session in enumerate(sessions)
        }
        self.active: str | None = sessions[0] if sessions else None
        #: How many of the next ``SaveGame`` calls fail because the server is saving already.
        self.busy = 0
        self.saved: list[str] = []
        self.loaded: list[str] = []
        self.requests = 0
        self.calls: list[tuple[str, dict[str, Any]]] = []
        #: Whether the server reads requests and does not answer.
        self.silent = False
        #: What the API sends instead of its answers, and the query instead of its answer.
        self.raw_reply: bytes | None = None
        self.raw_query: bytes | None = None
        self.tokens: dict[str, str] = {}
        self._minute = 100
        self._ready = asyncio.Event()
        self._ready.set()
        self._tasks: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        self.rcon_port = await self._serve()
        self._udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: _QueryProtocol(self), local_addr=("127.0.0.1", self.rcon_port)
        )
        self.port = self.rcon_port

    async def _serve(self) -> int:
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        with tempfile.TemporaryDirectory() as folder:
            cert, key = certificate()
            (Path(folder) / "cert.pem").write_bytes(cert)
            (Path(folder) / "key.pem").write_bytes(key)
            context.load_cert_chain(Path(folder) / "cert.pem", Path(folder) / "key.pem")
        self._runner = web.ServerRunner(web.Server(self._handle), shutdown_timeout=0.1)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", 0, ssl_context=context).start()
        return int(self._runner.addresses[0][1])

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await super().stop()

    def expire_tokens(self) -> None:
        """The server forgets every token, as after it was claimed anew."""
        self.tokens.clear()

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or not data.startswith(MAGIC) or len(data) < 12:
            return None
        if self.raw_query is not None:
            return self.raw_query
        cookie = data[4:12]
        name = self.name.encode()
        state = 3 if self.active is not None else 1
        return (
            struct.pack("<2sBB8s", MAGIC, 1, 1, cookie)
            + struct.pack("<BIQB", state, 447000, 0, 2)
            + b"\x00\x01\x02\x03\x04\x05"
            + struct.pack("<H", len(name))
            + name
            + b"\x01"
        )

    @staticmethod
    def _error(status: int, code: str, text: str) -> web.Response:
        return web.json_response({"errorCode": code, "errorMessage": text}, status=status)

    def _state(self) -> dict[str, object]:
        return {
            "activeSessionName": self.active or "",
            "numConnectedPlayers": self.connected,
            "playerLimit": self.max_players,
            "techTier": 2,
            "activeSchematic": "None",
            "gamePhase": "/Game/FactoryGame/GamePhases/GP_Project_Assembly_Phase_1",
            "isGameRunning": self.active is not None,
            "totalGameDuration": 33,
            "isGamePaused": False,
            "averageTickRate": 29.6,
            "autoLoadSessionName": self.active or "",
        }

    def _sessions(self) -> dict[str, object]:
        sessions = [
            {
                "sessionName": session,
                "saveHeaders": [
                    {
                        "saveName": save,
                        "sessionName": session,
                        "playDurationSeconds": 0,
                        "saveDateTime": when,
                    }
                    for save, when in saves.items()
                ],
            }
            for session, saves in self.sessions.items()
        ]
        index = list(self.sessions).index(self.active) if self.active in self.sessions else -1
        return {"sessions": sessions, "currentSessionIndex": index}

    async def _handle(self, request: web.BaseRequest) -> web.StreamResponse:
        self.requests += 1
        if self.silent:
            await asyncio.sleep(3600)
        if self.raw_reply is not None:
            return web.Response(body=self.raw_reply)
        if request.method != "POST" or request.path != "/api/v1":
            return web.Response(status=404)
        try:
            body = json.loads(await request.read())
            function, data = str(body["function"]), body.get("data") or {}
        except (ValueError, KeyError, TypeError):
            return self._error(400, "bad_request", "Could not read the request")
        await self._ready.wait()
        if function == "PasswordLogin":
            return self._login(data)
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if token not in self.tokens:
            return self._error(401, "invalid_token", "Token is malformed")
        if function not in self.FUNCTIONS:
            return self._error(404, "bad_function", f"Function {function} does not exist")
        if self.FUNCTIONS[function] == "Administrator" and self.tokens[token] != "Administrator":
            return self._error(403, "insufficient_scope", "Token does not have the right scope")
        self.calls.append((function, data))
        if function == "QueryServerState":
            return web.json_response({"data": {"serverGameState": self._state()}})
        if function == "EnumerateSessions":
            return web.json_response({"data": self._sessions()})
        self.commands.append(function)
        handler = getattr(self, f"_{function.lower()}")
        answer: web.StreamResponse = await handler(data)
        return answer

    def _login(self, data: dict[str, Any]) -> web.Response:
        if "Password" not in data or "MinimumPrivilegeLevel" not in data:
            return self._missing()
        level = {self.password: "Administrator", self.client_password: "Client"}.get(
            data["Password"]
        )
        if level is None or not data["Password"]:
            self.bad_passwords += 1
            text = "Provided password did not match either Client or Admin passwords"
            return web.json_response({"errorCode": "wrong_password", "errorMessage": text})
        token = "ey" + secrets.token_hex(12)
        self.tokens[token] = level
        return web.json_response({"data": {"authenticationToken": token}})

    def _missing(self) -> web.Response:
        return web.json_response(
            {"errorCode": "missing_params", "errorMessage": "Missing parameter"}
        )

    async def _savegame(self, data: dict[str, Any]) -> web.Response:
        if "SaveName" not in data:
            return self._missing()
        name = str(data["SaveName"])
        if self.busy or not name or self.active is None:
            self.busy = max(0, self.busy - 1)
            text = "Failed to save game, game has a invalid filename"
            return web.json_response({"errorCode": "save_game_failed", "errorMessage": text})
        self._minute += 1
        self.sessions[self.active][name] = stamp(self._minute)
        self.saved.append(name)
        return web.Response(status=204)

    async def _loadgame(self, data: dict[str, Any]) -> web.Response:
        if "SaveName" not in data or "EnableAdvancedGameSettings" not in data:
            return self._missing()
        name = str(data["SaveName"])
        session = next((item for item, saves in self.sessions.items() if name in saves), None)
        if session is None:
            text = "Failed to load game, save not found"
            return web.json_response({"errorCode": "load_game_failed", "errorMessage": text})
        self.loaded.append(name)
        task = asyncio.create_task(self._load(session))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        await asyncio.shield(task)
        return web.Response(status=202)

    async def _load(self, session: str) -> None:
        self._ready.clear()
        try:
            await asyncio.sleep(self.load_delay)
            self.active = session
        finally:
            self._ready.set()

    async def _runcommand(self, data: dict[str, Any]) -> web.Response:
        command = data.get("Command")
        if not isinstance(command, str) or not command:
            return self._missing()
        result, known = "Unknown Console Command", False
        if command == "FG.DSAutoPause":
            result, known = 'FG.DSAutoPause = "true"      LastSetBy: Constructor\n', True
        elif re.match(r"(?:quit|exit)\b", command, re.IGNORECASE):
            self.stops += 1
            result, known = "", True
        return web.json_response({"data": {"commandResult": result, "returnValue": known}})

    async def _shutdown(self, data: dict[str, Any]) -> web.Response:
        self.stops += 1
        task = asyncio.create_task(self._go_down())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return web.Response(status=204)

    async def _go_down(self) -> None:
        await asyncio.sleep(0.05)
        self.query = False
        if self._udp is not None:
            self._udp.close()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None


class _QueryProtocol(asyncio.DatagramProtocol):
    def __init__(self, server: SatisfactorySimulator) -> None:
        self.server = server
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        answer = self.server.answer_query(data)
        if answer is not None and self.transport is not None:
            self.transport.sendto(answer, addr)


# --- Eco ------------------------------------------------------------------------------------

HELP = (
    "Admin commands:\n"
    "/chat -- Shows Commands related to chat.\n"
    "/helpful -- Shows all commands with all their help texts.\n"
    "/manage -- Shows commands for users administration.\n"
    "\nUser commands:\n"
    "/help (/?) text text(optional) -- Displays all the commands you have access to.\n"
)
MANAGE = (
    "/manage -- Shows commands for users administration.\n"
    "The following sub-commands are available:\n\n"
    "Admin commands:\n"
    "announce text announce(optional) -- Sends an announce to all players\n"
    "ban (/ban) text nameOrID(optional), text reason(optional), text time(optional) -- "
    "Shows list of banned users or bans a user.\n"
    "kick text nameOrID, text reason(optional) -- Kicks a user.\n"
    "maintenance text time, text message, text reason -- Schedules an automatic shutdown\n"
    "\nUser commands:\n"
    "players -- Shows the list of online players.\n"
)
CHAT = (
    "/chat -- Shows Commands related to chat.\n"
    "The following sub-commands are available:\n\n"
    "User commands:\n"
    "mute (/mute) text name -- Mutes a player.\n"
)
REASONS = ("Shutdown", "Restart", "Update")
MAX_PACKET = 4096


class EcoSimulator(RconSimulator):
    """``players``: names, as the web server tells them (RCON shows them in ASCII).
    ``rcon_port`` is the RCON port, ``port`` the one of the web server."""

    mirrors = False
    one_at_a_time = True

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: tuple[str, ...] = (),
        description: str = "My Eco Server",
        citizens: tuple[str, ...] = (),
    ) -> None:
        super().__init__(password, {name: name for name in players})
        self.description = description
        #: Who is known to the server, apart from those who are online.
        self.citizens = set(citizens)
        #: How far the server's clock is from the one of this computer.
        self.clock_offset = timedelta(0)
        #: Time, message and reason of the maintenance that is scheduled.
        self.maintenance: tuple[datetime, str, str] | None = None
        #: The commands as the server read them: in ASCII.
        self.seen: list[str] = []
        #: Values that replace those of ``/info``, and what it sends instead of JSON.
        self.info: dict[str, object] = {}
        self.raw_info: bytes | None = None
        #: The ``Date`` header instead of the time on the server's clock.
        self.date = ""
        self.web_requests = 0
        self._web: web.ServerRunner | None = None

    def now(self) -> datetime:
        """The time on the server's clock."""
        return datetime.now(UTC) + self.clock_offset

    async def start(self) -> None:
        self.rcon_port = await self._serve()

    async def _serve(self) -> int:
        self._web = web.ServerRunner(web.Server(self._handle), shutdown_timeout=0.1)
        await self._web.setup()
        await web.TCPSite(self._web, "127.0.0.1", 0).start()
        self.port = int(self._web.addresses[0][1])
        return await super()._serve()

    async def stop(self) -> None:
        await super().stop()
        if self._web is not None:
            await self._web.cleanup()
            self._web = None

    async def _handle(self, request: web.BaseRequest) -> web.StreamResponse:
        self.web_requests += 1
        headers = {"Date": self.date or format_datetime(self.now(), usegmt=True)}
        if self.raw_info is not None:
            return web.Response(body=self.raw_info, headers=headers)
        info: dict[str, object] = {
            "Description": self.description,
            "Version": "0.12.0.2",
            "OnlinePlayers": len(self.players),
            "OnlinePlayersNames": list(self.players),
            "DaysRunning": 3,
            "DaysUntilMeteor": 20,
            "HasMeteor": True,
            "HasPassword": False,
        }
        info.update(self.info)
        return web.json_response(info, headers=headers)

    def run(self, command: str) -> str:
        text = command.encode("ascii", "replace").decode().strip()
        self.seen.append(text)
        answer = self._answer(text).encode("ascii", "replace").decode()
        if len(answer.encode()) + 14 > MAX_PACKET:
            raise ConnectionResetError  # carried out, but the answer does not fit
        return answer

    def _answer(self, text: str) -> str:
        name, _, rest = text.removeprefix("/").partition(" ")
        name = name.lower()
        if name == "help":
            return HELP
        if name == "helpful":
            return "x" * 5000
        if name == "chat":
            return CHAT
        if name != "manage":
            return f"Unknown command: '{name}'. Type /? for a list of commands.\n"
        sub, _, arguments = rest.strip().partition(" ")
        sub = sub.lower()
        if not sub:
            return MANAGE
        if arguments.strip() == "?":
            return f"{sub} text argument -- Help for the sub-command {sub}.\n"
        if sub == "players":
            return f"Online: {', '.join(self.players)}\n"
        if sub == "announce":
            if not arguments.startswith(","):  # an empty first argument loses the message
                self.messages.append(arguments)
            return ""
        if sub in ("kick", "ban"):
            who, _, reason = arguments.partition(",")
            return self._kick(who, reason) if sub == "kick" else self._ban(who, reason)
        if sub == "maintenance":
            return self._maintenance(arguments)
        return f"Unknown command: '{sub}'. Type /? for a list of commands.\n"

    def _online(self, wanted: str) -> str | None:
        return next((name for name in self.players if name.casefold() == wanted.casefold()), None)

    def _kick(self, wanted: str, reason: str) -> str:
        who = self._online(wanted)
        if who is not None:
            self.remove(who, reason)
            return f"You have kicked {who}.\n"
        if wanted.casefold() in {name.casefold() for name in self.citizens}:
            return f"{wanted} is not online.\n"
        return f"Couldn't find any entry matching: {wanted}\n"

    def _ban(self, wanted: str, reason: str) -> str:
        who = self._online(wanted)
        if who is not None:
            self.remove(who, reason)
            self.banned[who] = reason
            return f"You have added {who} to the list of banned users.\n"
        if wanted.casefold() in {name.casefold() for name in self.citizens}:
            self.banned[wanted] = reason
            return f"You have added {wanted} to the list of banned users.\n"
        self.banned[wanted] = reason
        return (
            f"There is no existing citizen with username, steamid, or slgid '{wanted}'.\n"
            f"Added '{wanted}' to the list of banned users.\n"
        )

    def _maintenance(self, arguments: str) -> str:
        parts = arguments.split(",", 2)
        if len(parts) != 3:
            return "Invalid arguments.\n"
        try:
            when = datetime.fromisoformat(parts[0])
        except ValueError:
            return "Invalid time.\n"
        when = when if when.tzinfo is not None else when.replace(tzinfo=UTC)
        if self.maintenance is not None:
            return (
                "User maintenance already scheduled. Clear the existing user maintenance first.\n"
            )
        if when <= self.now():
            return "Maintenance cannot be in the past.\n"
        if parts[2] not in REASONS:
            options = ", ".join(REASONS)
            return f"Invalid maintenance reason: {parts[2]}. Valid options are [{options}]\n"
        self.maintenance = (when, parts[1], parts[2])
        self.stops += 1
        return "Maintenance scheduled.\n"
