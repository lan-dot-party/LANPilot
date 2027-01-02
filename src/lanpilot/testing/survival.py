"""Simulators of the servers of the games in ``lanpilot.games.survival``.

They behave like the measured servers (docs/games/survival.md, docs/protocols/survival.md):

* ``ArkSimulator``: the Steam query (UDP) and RCON, which reads one packet at a time, says so if a
  command has no answer, and "kicks" people who are not there.
* ``AvorionSimulator``: the status query of the game's LAN browser (UDP) and RCON.
* ``ConanSimulator``: the Steam query without a folder, and RCON whose answers carry the id of the
  packet before. With ``tired`` it refuses commands and logins.
* ``HumanitzSimulator``: RCON whose answers carry the id 0 or 1, and none for an unknown command. A
  wrong password gets the packet type -1.
* ``ZomboidSimulator``: the Steam query (UDP, off with ``steam=False``) and RCON, which answers in
  packets of 4086 bytes and sends nothing for an empty answer.
* ``SoulmaskSimulator``: the Steam query (join password only in its tags) and RCON, which answers
  at most one packet per command, in pages of about 4 KB, and not at all to an address that is not
  on its list (``blocked=True``).
* ``PalworldSimulator``: the REST API.
* ``RustSimulator``: the Steam query and WebRcon. It hangs up on a wrong password without an HTTP
  answer, does not answer unknown commands, and mixes its log into everything.

Avorion and Zomboid call an empty command unknown and send an empty RESPONSE_VALUE packet twice.
A server that was told to stop "comes back" at once, as under a service manager.

    async with AvorionSimulator(password="secret") as server:
        adapter = AvorionAdapter(
            AvorionConnection(
                host="127.0.0.1",
                port=server.port,
                rcon_port=server.rcon_port,
                rcon_password=SecretStr("secret"),
            )
        )
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import shlex
import struct
from abc import ABC, abstractmethod
from types import TracebackType
from typing import Self, cast

from aiohttp import BasicAuth, WSMsgType, web

AUTH, AUTH_RESPONSE, EXECCOMMAND, RESPONSE_VALUE = 3, 2, 2, 0
CHALLENGE = b"\x01\x02\x03\x04"
A2S_QUERY = b"\xff\xff\xff\xffTSource Engine Query\x00"


def a2s_info(
    name: str,
    map_name: str,
    folder: str,
    players: int,
    most: int,
    version: str,
    tags: str,
    *,
    private: bool = True,
) -> bytes:
    texts = b"".join(text.encode() + b"\x00" for text in (name, map_name, folder, folder.title()))
    return (
        b"\xff\xff\xff\xffI\x11"
        + texts
        + struct.pack("<HBBB", 0, players, most, 0)
        + b"dl"
        + bytes((private, 1))
        + version.encode()
        + b"\x00\x20"
        + tags.encode()
        + b"\x00"
    )


class _Udp(asyncio.DatagramProtocol):
    def __init__(self, server: _Simulator) -> None:
        self.server = server
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        # No isinstance(): on Python 3.11 the transport is no DatagramTransport.
        self.transport = cast(asyncio.DatagramTransport, transport)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        answer = self.server.answer_query(data)
        if answer is not None and self.transport is not None:
            self.transport.sendto(answer, addr)


class _Simulator(ABC):
    def __init__(self, password: str, players: dict[str, str]) -> None:
        self.password = password
        #: Name -> the id the game uses.
        self.players = players
        self.max_players = 10
        #: Whether the status query answers.
        self.query = True
        self.kicked: dict[str, str] = {}
        self.banned: dict[str, str] = {}
        self.messages: list[str] = []
        self.commands: list[str] = []
        self.stops = 0
        self.bad_passwords = 0
        self.connections = 0
        self.port = 0
        self.rcon_port = 0
        self._udp: asyncio.DatagramTransport | None = None

    async def start(self) -> None:
        self.rcon_port = await self._serve()
        self._udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: _Udp(self), local_addr=("127.0.0.1", 0)
        )
        self.port = self._udp.get_extra_info("sockname")[1]

    async def stop(self) -> None:
        if self._udp is not None:
            self._udp.close()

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
    async def _serve(self) -> int:
        """Start the remote control and return its port."""

    def answer_query(self, data: bytes) -> bytes | None:
        return None

    def remove(self, wanted: str, reason: str = "") -> str | None:
        """Throw out the player with this name or id; returns the name."""
        for name, number in self.players.items():
            if wanted in (name, number):
                del self.players[name]
                self.kicked[name] = reason
                return name
        return None


# --- RCON: Avorion and Project Zomboid ------------------------------------------------------


class NoAnswer(Exception):  # noqa: N818 - not an error
    """Raised by ``RconSimulator.run`` for a command that gets no packet at all."""


class RconSimulator(_Simulator):
    #: The body of the second packet that answers an end marker.
    mirror_body = b""
    #: Whether a command without output gets a packet.
    answers_empty = True
    #: Whether an empty packet of type 0 comes back, and an empty command is answered.
    mirrors = True
    #: Whether a second packet that arrives together with the first is dropped.
    one_at_a_time = False
    #: Whether an answer carries the id of the packet before, and type 2.
    previous_id = False
    #: Whether a wrong password is told by the type -1.
    refused_type = False
    #: Whether the server has had enough commands for now.
    tired = False
    #: Whether the login is answered by an empty RESPONSE_VALUE packet first.
    login_first = True
    #: Whether an empty command ends the connection.
    empty_closes = False
    #: Whether the connection is accepted and closed without a byte.
    blocked = False
    #: Whether a second packet that arrives together with the first ends the connection.
    closes_together = False
    #: Whether a wrong password ends the connection without an answer.
    refused_closes = False
    #: Whether an empty command is answered like an empty RESPONSE_VALUE packet, and the bytes that
    #: follow the second of the two packets.
    empty_mirrored = False
    mirror_tail = b""
    #: How many connections at most stay open; the oldest ones are closed (0: no limit).
    max_connections = 0
    REFUSED = b""  # the body of the answer to a wrong password
    TIRED = b"Too many commands, try again later."
    split_at = 1 << 20

    def __init__(self, password: str, players: dict[str, str]) -> None:
        super().__init__(password, players)
        self._server: asyncio.Server | None = None
        self._writers: dict[asyncio.StreamWriter, None] = {}

    async def _serve(self) -> int:
        self._server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        return int(self._server.sockets[0].getsockname()[1])

    async def stop(self) -> None:
        await super().stop()
        if self._server is not None:
            self._server.close()
        self.hang_up()

    def hang_up(self) -> None:
        for writer in list(self._writers):
            writer.close()

    @abstractmethod
    def run(self, command: str) -> str:
        """The answer; raise ``NoAnswer`` for a command the server does not answer."""

    def answer_id(self, command: str, packet_id: int) -> int:
        return packet_id

    def extra_packets(self, command: str, answer: str) -> list[tuple[int, int, str]]:
        """Packets (id, type, body) that arrive before the answer without being one."""
        return []

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        if self.blocked:
            writer.close()
            return
        self._writers[writer] = None
        while 0 < self.max_connections < len(self._writers):
            self._writers.pop(oldest := next(iter(self._writers)))
            oldest.close()
        logged_in = False
        stops = self.stops

        previous = 0

        def send(packet_id: int, packet_type: int, body: bytes = b"") -> None:
            if self.previous_id and packet_id != -1:
                packet_id, packet_type = previous, AUTH_RESPONSE
            data = struct.pack("<ii", packet_id, packet_type) + body + b"\x00\x00"
            writer.write(struct.pack("<i", len(data)) + data)

        try:
            while self.stops == stops:
                (size,) = struct.unpack("<i", await reader.readexactly(4))
                data = await reader.readexactly(size)
                if self.one_at_a_time:
                    together = b""
                    with contextlib.suppress(TimeoutError):
                        async with asyncio.timeout(0.01):
                            together = await reader.read(1 << 16)
                    if together and self.closes_together:
                        return
                packet_id, packet_type = struct.unpack_from("<ii", data)
                body = data[8:-2].decode(errors="replace")
                if self.previous_id and packet_type == AUTH and body == self.password:
                    if self.tired:
                        packet_id = previous = 42
                    logged_in = not self.tired
                    text = self.TIRED if self.tired else b"Authenticated."
                    send(packet_id, AUTH_RESPONSE, text)
                elif packet_type == AUTH:
                    logged_in = body == self.password
                    self.bad_passwords += not logged_in
                    if not logged_in and self.refused_closes:
                        return
                    if self.login_first and not self.previous_id:
                        send(packet_id, RESPONSE_VALUE)
                    if self.refused_type:
                        send(packet_id, AUTH_RESPONSE if logged_in else -1, b"None")
                    else:
                        send(
                            packet_id if logged_in else -1,
                            AUTH_RESPONSE,
                            b"" if logged_in else self.REFUSED,
                        )
                if not logged_in or (self.empty_closes and not body and packet_type == EXECCOMMAND):
                    return
                if not self.mirrors and not body:
                    continue
                if packet_type == RESPONSE_VALUE or (
                    self.empty_mirrored and packet_type == EXECCOMMAND and not body
                ):
                    send(packet_id, RESPONSE_VALUE)
                    send(packet_id, RESPONSE_VALUE, self.mirror_body)
                    writer.write(self.mirror_tail)
                elif packet_type == EXECCOMMAND:
                    self.commands.append(body)
                    try:
                        reply = self.run(body)
                    except NoAnswer:
                        reply = None
                    if reply is not None:
                        answer = reply.encode()
                        for other_id, other_type, extra in self.extra_packets(body, reply):
                            send(other_id, other_type, extra.encode())
                        if answer or self.answers_empty:
                            for start in range(0, max(len(answer), 1), self.split_at):
                                part = answer[start : start + self.split_at]
                                send(self.answer_id(body, packet_id), RESPONSE_VALUE, part)
                await writer.drain()
                previous = packet_id
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self._writers.pop(writer, None)
            writer.close()


class ArkSimulator(RconSimulator):
    mirrors = False
    one_at_a_time = True

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "My ARK",
    ) -> None:
        """``players``: name -> Steam id."""
        super().__init__(password, dict(players or {}))
        self.name = name
        self.saves = 0

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or not data.startswith(A2S_QUERY):
            return None
        count, most = len(self.players), self.max_players
        tags = ",OWNINGID:90300000000000001,NUMOPENPUBCONN:8,LEGACY_i:0"
        title = f"{self.name} - (v361.7)"
        return a2s_info(title, "TheIsland", "ark_survival_evolved", count, most, "1.0.0.0", tags)

    def run(self, command: str) -> str:
        name, _, rest = command.partition(" ")
        name = name.lower()
        if name == "listplayers":
            lines = [f"{at}. {who}, {key}" for at, (who, key) in enumerate(self.players.items())]
            return "\n" + "\n".join(lines) + " \n " if lines else "No Players Connected \n "
        if name in ("kickplayer", "banplayer"):
            gone = self.remove(rest)
            if name == "banplayer":
                self.banned[gone or rest] = ""
            return f"{rest} {'Banned' if name == 'banplayer' else 'Kicked'} \n "
        if name == "serverchat":
            self.messages.append(rest)
        elif name == "saveworld":
            self.saves += 1
            return "World Saved \n "
        elif name == "doexit":
            self.stops += 1
            return "Exiting... \n "
        return "Server received, But no response!! \n "


class AvorionSimulator(RconSimulator):
    mirror_body = b"\x00\x00\x00\x01\x00\x00\x00\x00"

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        description: str = "An Avorion Server",
    ) -> None:
        """``players``: name -> Steam id, "0" for somebody without Steam."""
        super().__init__(password, dict(players or {}))
        self.numbers = {name: str(number) for number, name in enumerate(self.players, 1)}
        self.description = description
        self.blacklist: list[str] = []
        self.whitelist: list[str] = []

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or len(data) < 36 or struct.unpack_from("<i", data, 20) != (6,):
            return None

        def text(value: str) -> bytes:
            return struct.pack("<i", len(value.encode())) + value.encode()

        payload = (
            struct.pack("<i", 8)
            + data[24:36]
            + text(f"{len(self.players)}/{self.max_players};{self.description};")
            + struct.pack("<QH", 90300000000000001, 27000)
            + text("192.0.2.77")
            + struct.pack("<HB", 27000, 1)
        )
        packet = struct.pack("<iiiii", 872596418, 0, 0, len(payload), 0) + payload
        return packet.ljust(1024, b"\x00")

    def run(self, command: str) -> str:
        try:
            name, *arguments = shlex.split(command.removeprefix("/"))
        except ValueError:
            return f"Could not parse command '{command}'\n"
        except IndexError:
            name, arguments = "", []
        if name == "players":
            return f"online players ({len(self.players)}):\n" + ", ".join(self.players)
        if name == "playerinfo" and arguments == ["-s", "-i"]:
            lines = [
                f"{steam} {self.numbers[item]} {item} " for item, steam in self.players.items()
            ]
            return "\n".join([*lines, ""])
        if name == "kick" and arguments:
            wanted = next((n for n, i in self.numbers.items() if i == arguments[0]), arguments[0])
            gone = self.remove(wanted)
            return f"{gone} has been kicked.\n" if gone else f"Player {wanted} is not online.\n"
        if name in ("blacklist", "whitelist") and arguments[1:2] == ["--id"]:
            entries = self.blacklist if name == "blacklist" else self.whitelist
            title, known = name.title(), arguments[2] in entries
            if arguments[0] == "-a":
                entries.append(arguments[2])
                return f"User '' added to {title}\n"
            if known:
                entries.remove(arguments[2])
            return f"User '' {'removed from' if known else 'not on'} {title}\n"
        if name == "say":
            self.messages.append(" ".join(arguments))
            return "\n"
        if name == "help":
            return (
                "/ban: Ban a player from the server\n/kick: Kick a player from the server\n"
                "/stop: Stops the server\n/w: Send a private message to a player\n"
            )
        if name == "stop":
            self.stops += 1
            return "\n"
        return f'Unknown command: "{name}". To see all available commands type "/help"\n'


class ConanSimulator(RconSimulator):
    mirrors = False
    one_at_a_time = True
    previous_id = True

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, tuple[str, str]] | None = None,
        name: str = "My Conan",
    ) -> None:
        """``players``: name of the character -> name and id of the account."""
        people = dict(players or {})
        super().__init__(password, {who: key for who, (_, key) in people.items()})
        self.accounts = {who: account for who, (account, _) in people.items()}
        self.name = name

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or not data.startswith(A2S_QUERY):
            return None
        texts = f"{self.name}\0ConanSandbox\0\0Conan Exiles\0".encode()
        counts = struct.pack("<HBBB", 0, len(self.players), self.max_players, 0)
        return b"\xff\xff\xff\xffI\x02" + texts + counts + b"dl\x00\x00\x00\x00"

    def run(self, command: str) -> str:
        name, _, rest = command.partition(" ")
        name = name.lower()
        if self.tired:
            return self.TIRED.decode()
        if name == "listplayers":
            heading = ("Char name", "Player name", "User ID", "Platform ID", "Platform Name")
            rows = [
                (who, self.accounts[who], key, "76561197960265729", "Steam")
                for who, key in self.players.items()
            ]
            widths = [max(map(len, column)) for column in zip(heading, *rows, strict=True)]
            return "".join(
                f"{number:>3} | " + " | ".join(map(str.ljust, row, widths)) + "\n"
                for number, row in zip(
                    ("Idx", *map(str, range(99))), (heading, *rows), strict=False
                )
            )
        if name in ("kickplayer", "banplayer") and rest.startswith("userid "):
            _, wanted, *reason = rest.split(" ", 2)
            gone = self.remove(wanted, "".join(reason))
            if gone is None:
                return f"No player with user id {wanted}."
            if name == "banplayer":
                self.banned[gone] = "".join(reason)
            return f"Successfully executed: {name}"
        if name == "broadcast":
            self.messages.append(rest)
            return "Message has been broadcast."
        if name == "help":
            return (
                "Commands:\n\tShutdown\n\t\tUsage: shutdown\n\trestart\n\t\tUsage: restart\n"
                "\tlistplayers\n\t\tUsage: listplayers\n\tBanPlayer\n\t\tUsage: banplayer "
                "(index|name|userid|platformid|player) <identification> <message>"
            )
        if name == "shutdown":
            self.stops += 1
            return "Successfully executed: shutdown"
        return "Couldn't find the command: " + name + '. Try "help"'


class HumanitzSimulator(RconSimulator):
    mirrors = False
    answers_empty = False
    one_at_a_time = True
    refused_type = True

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "My HumanitZ",
    ) -> None:
        super().__init__(password, dict(players or {}))
        self.name = name
        self.clans: dict[str, str] = {}
        self.weather = "Select Preset"

    def answer_id(self, command: str, packet_id: int) -> int:
        return 1 if command == "save" else 0

    def run(self, command: str) -> str:
        name, _, rest = command.partition(" ")
        name = name.lower()
        if name == "info" and not rest:
            people = [
                f"{who} ({key}) Lv:3 Clan:{self.clans.get(who, '')} DPassed:12"
                for who, key in self.players.items()
            ]
            listed = "\r\n" + "\r\n".join(people) if people else "No players connected"
            return (
                f"Name: {self.name} (Uptime: 1 minutes)\r\n{len(people)} connected.\r\n"
                f"Season: Autumn\r\nWeather: {self.weather}\r\nTime: 8:5\r\n"
                f"AI: Zombies=0  Human=0 Animal=0\r\nFPS: 60\r\nPlayers:\r\n{listed}"
            )
        if name in ("kick", "ban") and rest:
            gone = self.remove(rest)
            if gone is None:
                return "Player not found!" if name == "kick" else "Player banned! (Not connected)"
            if name == "ban":
                self.banned[gone] = ""
                return "Online player banned and kicked!"
            return "Player kicked!"
        if name == "admin" and rest:
            self.messages.append(rest)
            return "Message sent!"
        if name == "weather" and rest:
            self.weather = rest.title()
            return "Weather updated!"
        if name == "save" and not rest:
            return "Game saved!"
        if name in ("restartnow", "shutdown") and not rest:
            self.stops += 1
            return "Restart requested!" if name == "restartnow" else "Shutdown executed"
        return ""


class ZomboidSimulator(RconSimulator):
    answers_empty = False
    split_at = 4086

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: tuple[str, ...] = (),
        name: str = "My Zomboid Server",
        steam: bool = True,
    ) -> None:
        super().__init__(password, {player: player for player in players})
        self.name = name
        self.query = steam
        self.protected: set[str] = set()

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or not data.startswith(A2S_QUERY):
            return None
        if data[len(A2S_QUERY) :] != CHALLENGE:
            return b"\xff\xff\xff\xffA" + CHALLENGE
        count, most = len(self.players), self.max_players
        tags = "hidden;vanilla;pvp;VERSION:42.23.0"
        return a2s_info(self.name, "Muldraugh, KY", "zomboid", count, most, "1.0.0.0", tags)

    def run(self, command: str) -> str:
        # How the server splits: words, or whatever stands between two quotes.
        words = [
            word.replace('"', "")
            for word in re.findall(r"([^\"]\S*|\".*?\")\s*", command, re.IGNORECASE)
        ]
        name, arguments = words[0].lower() if words else "", words[1:]
        if name == "players":
            lines = "".join(f"-{player}\n" for player in self.players)
            return f"Players connected ({len(self.players)}): \n{lines}"
        if name in ("kick", "kickuser", "banuser") and (
            len(arguments) == 1 or (len(arguments) == 3 and arguments[1] == "-r")
        ):
            reason = arguments[2] if len(arguments) == 3 else ""
            ban = name == "banuser"
            if arguments[0] in self.protected:
                return f"This user can't be {'banned' if ban else 'kicked'}."
            gone = self.remove(arguments[0], reason)
            if ban:
                self.banned[arguments[0]] = reason
                return f"System banned user {arguments[0]}"
            return f"User {arguments[0]} {'kicked.' if gone else 'doesn' + chr(39) + 't exist.'}"
        if name == "servermsg" and len(arguments) == 1:
            self.messages.append(arguments[0])
            return "Message sent."
        if name == "showoptions":
            return (
                "List of Server Options:\n* Map=Muldraugh, KY\n"
                f"* MaxPlayers={self.max_players}\n* PublicName={self.name}\n* Mods=\n"
                "* ServerWelcomeMessage=Welcome! <LINE> MaxPlayers=99"
            )
        if name == "help":
            return (
                "List of server commands : \n* additem : Give an item to a player. "
                + "x" * 4100
                + "\n"
                "* createhorde2 : UI_ServerOptionDesc_CreateHorde2\n"
                '* kick : Kick a user. Use: /kickuser "username" -r "reason"\n'
                "* quit : Save and quit the server"
            )
        if re.match(r"quit\b", command, re.IGNORECASE):
            self.stops += 1
            return "Quit"
        return f"Unknown command {command}"


class SoulmaskSimulator(RconSimulator):
    mirrors = False
    one_at_a_time = True
    login_first = False
    empty_closes = True
    REFUSED = b"The password not correct."
    HEADING = ("Account", "PlayerName", "PawnID", "Position")
    FOOTER = (
        "\r\n\r\n=========QUERY INTERACTIVE MODE========\r\n{page}|\r\n"
        "|  Enter any number to goto that page.|\r\n"
        "|  Enter n to show next page.         |\r\n"
        "|  Enter q to exit interactive mode.  |\r\n"
        "======================================="
    )
    #: Name, aliases and description of the commands ShowHelp lists.
    COMMANDS = (
        ("Disconnect", "q dc quit", "Close the manage conn."),
        ("ShowHelp", "help ?", "View Help."),
        ("SaveAndExit", "close exit shutdown", "After the number of seconds, save and exit."),
        ("List_OnlinePlayers", "lp", "List the players that are online."),
        ("SayToSystemChannel", "say", "Send a message to all players."),
        ("Update_ServerPermissionList", "usp", "Change a list of accounts."),
        ("List_ServerPermissionList", "lsp", "Show a list of accounts."),
        ("ServerFPS", "fps", "Show the frames per second."),
        ("SaveWorld", "sav", "Save the world."),
    )

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "My Soulmask",
        join_password: bool | None = True,
        blocked: bool = False,
        page_size: int = 3900,
    ) -> None:
        """``players``: name -> account. ``join_password``: the tag of the query, None for none."""
        super().__init__(password, dict(players or {}))
        self.name = name
        self.join_password = join_password
        self.blocked = blocked
        self.page_size = page_size
        self._pages: list[str] = []
        self._at = 0
        self._owner = 0  # the connection the pages belong to

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or not data.startswith(A2S_QUERY):
            return None
        count, most = len(self.players), self.max_players
        tag = "" if self.join_password is None else f",PSW_s:{int(self.join_password)}"
        tags = f"SOULMASK,VER_s:1.0{tag},PVE_s:0"
        return a2s_info(
            self.name, "Level01_Main", "Soulmask", count, most, "1.0.0.0", tags, private=False
        )

    def run(self, command: str) -> str:
        if self._pages and self._owner == self.connections:
            word = command.strip().lower()
            if word.isdigit() or word == "n":
                last = len(self._pages) - 1
                return self._page(min(max(int(word) - 1 if word != "n" else self._at + 1, 0), last))
            self._pages = []
            if word == "q":
                return "Query exited."
        text = self._answer(command)
        lines = text.split("\r\n")
        pages: list[list[str]] = [[]]
        for line in lines:
            if pages[-1] and len("\r\n".join([*pages[-1], line])) > self.page_size:
                pages.append([])
            pages[-1].append(line)
        if len(pages) == 1:
            return text
        self._pages, self._owner = ["\r\n".join(page) for page in pages], self.connections
        return self._page(0)

    def _page(self, at: int) -> str:
        self._at = at
        page = f"|  PAGE: {at + 1:3} of {len(self._pages)}".ljust(37)
        return self._pages[at] + self.FOOTER.format(page=page)

    def _answer(self, command: str) -> str:
        name, _, rest = command.strip().partition(" ")
        key = name.lower()
        if key in ("lp", "list_onlineplayers"):
            rows = [self.HEADING] + [
                (number, who, f"PawnID_{at}", "X=1.0 Y=2.0 Z=3.0")
                for at, (who, number) in enumerate(self.players.items(), 1)
            ]
            widths = (20, 32, 25, 30)
            return "\r\n".join(
                "| "
                + " | ".join(cell.rjust(width) for cell, width in zip(row, widths, strict=True))
                + " |"
                for row in rows
            )
        if key in ("say", "saytosystemchannel"):
            self.messages.append(rest)
            return "send to all online players. Done."
        if key in ("usp", "update_serverpermissionlist"):
            *_, account = rest.split()
            self.banned[account] = ""
            return "done."
        if key in ("lsp", "list_serverpermissionlist"):
            return "\r\n".join(["Blocked accounts:", *self.banned])
        if key in ("saveandexit", "close", "exit", "shutdown"):
            self.stops += 1
            return "World is closing (110)..."
        if key in ("showhelp", "help", "?"):
            return "\r\n" + "\r\n\r\n".join(
                f"{at:4}: {title}\r\n\tAlia: {alias}\r\n\tDESC: {what}\r\n\tExample: "
                for at, (title, alias, what) in enumerate(self.COMMANDS)
            )
        if key in ("serverfps", "fps"):
            return "ServerFPS: 30.0"
        if key in ("saveworld", "sav"):
            return "done."
        return f"{name} Not Found!"


# --- HTTP: Palworld and Rust ----------------------------------------------------------------


class _WebSimulator(_Simulator):
    def __init__(self, password: str, players: dict[str, str]) -> None:
        super().__init__(password, players)
        self._runner: web.ServerRunner | None = None

    async def _serve(self) -> int:
        self._runner = web.ServerRunner(web.Server(self._handle), shutdown_timeout=0.1)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        return int(self._runner.addresses[0][1])

    async def stop(self) -> None:
        await super().stop()
        if self._runner is not None:
            await self._runner.cleanup()

    @abstractmethod
    async def _handle(self, request: web.BaseRequest) -> web.StreamResponse: ...


class PalworldSimulator(_WebSimulator):
    """``players``: name -> user id. ``rcon_port`` is the port of the REST API."""

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "Default Palworld Server",
    ) -> None:
        super().__init__(password, dict(players or {}))
        self.name = name
        self.saves = 0
        #: Answers that replace the usual ones, by the last part of the address.
        self.raw: dict[str, bytes] = {}

    async def _handle(self, request: web.BaseRequest) -> web.StreamResponse:
        name = request.path.removeprefix("/v1/api/")
        try:
            login = BasicAuth.decode(request.headers.get("Authorization", ""), encoding="utf-8")
        except ValueError:
            login = BasicAuth("")
        if (login.login.lower(), login.password) != ("admin", self.password):
            self.bad_passwords += 1
            return web.Response(status=401, text="Unauthorized")
        if request.method == "GET":
            return web.Response(body=self._read(name), content_type="application/json")
        self.commands.append(name)
        values = json.loads(await request.read() or b"{}")
        done = self._write(name, values)
        return web.Response(status=200 if done else 400, text="" if done else "Bad Request")

    def _read(self, name: str) -> bytes:
        if name in self.raw:
            return self.raw[name]
        players = [
            {
                "name": player,
                "accountName": player.lower(),
                "playerId": "AFAFD830000000000000000000000000",
                "userId": user,
                "ip": "192.0.2.5",
                "ping": 12.6,
                "level": 7,
            }
            for player, user in self.players.items()
        ]
        answers: dict[str, object] = {
            "info": {"version": "v1.1.1.106792", "servername": self.name, "description": ""},
            "metrics": {
                "currentplayernum": len(self.players),
                "serverfps": 58,
                "serverframetime": 17.25,
                "days": 3,
                "maxplayernum": self.max_players,
            },
            "players": {"players": players},
        }
        return json.dumps(answers[name], indent="\t").encode()

    def _write(self, name: str, values: dict[str, object]) -> bool:
        text = str(values.get("message", ""))
        if name == "announce" and text:
            self.messages.append(text)
        elif name == "save":
            self.saves += 1
        elif name == "shutdown" and isinstance(values.get("waittime"), int):
            self.stops += 1
        elif name in ("kick", "ban"):
            user = str(values.get("userid", ""))
            gone = self.remove(user, text)
            if name == "ban" and user.startswith("steam_"):
                self.banned[user] = text
                return True
            return gone is not None
        else:
            return False
        return True


class RustSimulator(_WebSimulator):
    """``players``: name -> Steam id."""

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "My Rust Server",
    ) -> None:
        super().__init__(password, dict(players or {}))
        self.name = name
        #: What the server sends to every client before an answer.
        self.log = "Saving complete"
        #: Answers that replace the usual ones, by command.
        self.raw: dict[str, tuple[str, ...]] = {}

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or not data.startswith(A2S_QUERY):
            return None
        if data[len(A2S_QUERY) :] != CHALLENGE:
            return b"\xff\xff\xff\xffA" + CHALLENGE
        count, most = len(self.players), self.max_players
        tags = "mp10,cp0,ptrak,qp0,v2638,gmvanilla"
        return a2s_info(self.name, "Procedural Map", "rust", count, most, "2638", tags)

    async def _handle(self, request: web.BaseRequest) -> web.StreamResponse:
        if request.raw_path != f"/{self.password}":
            self.bad_passwords += 1
            if request.transport is not None:
                request.transport.close()
            return web.Response()
        self.connections += 1
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            if message.type is not WSMsgType.TEXT:
                break
            asked = json.loads(message.data)
            await self._send(socket, 0, self.log)
            for answer in self.run(asked["Message"]):
                await self._send(socket, asked["Identifier"], answer)
            if self.stops and asked["Message"] == "quit":
                await socket.close()
        return socket

    async def _send(self, socket: web.WebSocketResponse, number: int, text: str) -> None:
        if not socket.closed:
            answer = {"Message": text, "Identifier": number, "Type": "Generic", "Stacktrace": ""}
            await socket.send_str(json.dumps(answer, indent=2))

    def run(self, command: str) -> tuple[str, ...]:
        name, _, rest = command.partition(" ")
        if command != "version":  # the marker behind every command
            self.commands.append(command)
        if command in self.raw:
            return self.raw[command]
        if name == "version":
            return ("Protocol: 2638.291.1\nBranch: release",)
        if name == "serverinfo":
            info = {
                "Hostname": self.name,
                "MaxPlayers": self.max_players,
                "Players": len(self.players),
                "Map": "Procedural Map",
                "Framerate": 230.0,
            }
            return (json.dumps(info, indent=2),)
        if name == "playerlist":
            found = [
                {"SteamID": steam, "DisplayName": player, "Ping": 23, "Address": "192.0.2.5:5000"}
                for player, steam in self.players.items()
            ]
            return (json.dumps(found, indent=2),)
        if name in ("kick", "ban"):
            wanted, *reasons = shlex.split(rest)
            gone = self.remove(wanted, " ".join(reasons))
            if gone is None:
                return ("Player not found",)
            if name == "ban":
                self.banned[wanted] = " ".join(reasons)
                return (f"Kickbanned User: {wanted} - {gone}",)
            return (f"Kicked: {gone}",)
        if name == "say":
            self.messages.append(rest)
            return ("",)
        if name == "save":
            return ("Saved 745 ents.", "Saving complete", "")
        if name == "quit":
            self.stops += 1
            return ()
        if command == "find .":
            return (
                "Variables:\n"
                " nexus.secretkey  (Generated) Shared secret key (must match) (hidden-key)\n"
                " server.hostname          (Generated) Server name (My (own) server)\n"
                " server.maxplayers  (10)\n"
                "\nCommands:\n"
                " global.kick(  ) (Generated) Kicks the player (with a reason)\n"
                " global.quit(  ) (Generated) Quits the application\n"
                " server.save(  ) Force save the current game\n",
            )
        return ()
