"""Simulator of a Vintage Story server, the way the measured one behaved (1.22.8, see
docs/protocols/vintagestory.md).

    async with VintageStorySimulator() as server:
        adapter = VintageStoryAdapter(VintageStoryConnection(host="127.0.0.1", port=server.port,
            player_uid="lanpilot-test-uid-0001"))

The player with the UID ``server.admin_uid`` has all privileges needed, everybody else only
``chat``; ``server.privileges`` overrides that per UID. Players without a connection come with
``enter()``. The server is there again at once after it was ended.
"""

from __future__ import annotations

import asyncio
import html
import re
import struct
import time
from dataclasses import dataclass, field
from types import TracebackType
from typing import Final, Self

from lanpilot.core.transports import vintagestory as transport
from lanpilot.core.transports.vintagestory import (
    CLIENT_FIELDS,
    CLIENT_KIND,
    COMMANDS,
    COMPRESSED,
    DONE,
    FAILED,
    GOODBYE,
    LEAVE,
    LEFT,
    LOGIN,
    NO_SUCH_GROUP,
    OWN,
    PING,
    PONG,
    POSITIONS_BY_TCP,
    QUEUED,
    READY,
    SAID,
    SAY,
    SERVER_KIND,
    WELCOME,
    Value,
    decode,
    encode,
    frame,
    number_of,
    text_of,
    unpack,
)

LOOPBACK = "127.0.0.1"
COMPRESS_ABOVE = 1460
MAX_BEFORE_LOGIN = 5000
MAX_PACKET = 1_000_000
ALL_GROUPS, NOTICE, OTHER = -3, 5, 3
SPAWN, PRESENT_STATES = 51, ("Admitted", "Playing")
CONNECTING, QUEUE, ADMITTED, PLAYING = "Connecting", "Queued", "Admitted", "Playing"
PRIVILEGES: Final = (
    *("controlserver", "chat", "build", "useblock", "buildblockfamily", "attackplayers"),
    *("attackcreatures", "freemove", "gamemode", "pickingrange", "give", "time", "setwelcome"),
    *("kick", "ban", "announce", "readlists"),
)
# "<code>/kick <i>&lt;player name&gt;</i> </code> :  text" is how the game writes its help.
# name: (arguments, description, privilege)
HELP: Final = {
    "announce": (
        ("<announcement message>", "[range]"),
        "Announce a server wide message in all groups.",
        "announce",
    ),
    "autosavenow": ((), "", "controlserver"),
    "ban": (("<player name>", "<duration>", "<reason>"), "Ban a player from the server", "ban"),
    "give": (("<item>", "[amount]"), "Give yourself or another player an item", "give"),
    "hardban": (("<player name>",), "Ban a player for good, by name and UID", "ban"),
    "help": (("[commandname]",), "Show the commands you may use", "chat"),
    "kick": (("<player name>", "[reason]"), "Kick a player from the server", "kick"),
    "list": (("<what>",), "List clients, bans or whitelisted players", "readlists"),
    "player": (
        ("<player name>", "<what>"),
        "Change the roles and rights of a player",
        "controlserver",
    ),
    "role": (("<role>", "<what>"), "Change the rights of a role", "controlserver"),
    "self": (("<what>",), "Show what the game knows about yourself", "chat"),
    "setwelcome": (("<message>",), "Set the message shown to new players", "setwelcome"),
    "stats": ((), "Show the version, uptime, players and memory of the server", "controlserver"),
    "stop": ((), "Save the world and shut the server down", "controlserver"),
    "time": (("<what>", "[value]"), "Read or change the time of the day in the world", "time"),
    "unban": (("<player name>",), "Lift a ban", "ban"),
    "weather": (("<what>", "[value]"), "Read or change the weather in the world", "controlserver"),
    "whitelist": (
        ("<what>", "[player name]"),
        "Manage the list of players allowed in",
        "controlserver",
    ),
    "worldconfig": (("<key>", "[value]"), "Read or change a setting of the world", "controlserver"),
}
INCOMPATIBLE = (
    'Incompatible Server Version.\nYou: v <font opacity="0.6">(nv: {theirs})</font>\n'
    'Server: v1.22.8 <font opacity="0.6">(nv: {server})</font>\n\n\n'
    "You would need to install v1.22.8 to join this server - you can download it<br>"
    'from the <a href="https://account.vintagestory.at/">client area</a>.'
)
SUPERIOR = "Can't kick or ban a player with a superior or equal group level"
NAME = re.compile(r"(\w|-){1,16}")


@dataclass(eq=False)
class Client:
    number: int
    endpoint: str
    writer: asyncio.StreamWriter | None = None  # None: a player the test has put there
    state: str = CONNECTING
    name: str = ""
    uid: str = ""
    ping: int = 0
    last_chat: float = float("-inf")
    seen: float = field(default_factory=time.monotonic)
    open: bool = True
    ping_task: asyncio.Task[None] | None = None


def _describe(name: str) -> str:
    arguments, text, _ = HELP[name]
    shown = "".join(f"<i>{html.escape(item, quote=False)}</i> " for item in arguments)
    return f"<code>/{name} {shown}</code> :  {text}"


class VintageStorySimulator:
    def __init__(self, *, admin_uid: str = "lanpilot-test-uid-0001") -> None:
        self.admin_uid = admin_uid
        self.port = 0
        #: Privileges by UID; the admin has all needed ones, everybody else only ``chat``.
        self.privileges: dict[str, list[str]] = {}
        self.server_name = "LAN world"
        self.network_version = "1.22.6"
        self.game_version = "1.22.8"
        self.password = ""
        self.max_clients = 4
        self.queue_size = 0
        #: Version 1.21 and older list only the players in the world.
        self.old_list = False
        #: The server asks the game's account server, which refuses with this text.
        self.account_refusal = ""
        #: The text of the version refusal, with ``{theirs}``, ``{server}`` and ``{n}`` (the
        #: number of refusals so far).
        self.version_text = INCOMPATIBLE
        self.ping_interval = 1.0
        self.chat_interval = 1.0
        #: How long the server takes to ask the account server about a name.
        self.late_seconds = 0.5
        #: Delay before the server looks at a chat line, as if it were busy.
        self.stall = 0.0
        #: Forgets every login, as the server does with a player who is already there: it sends
        #: the UID as somebody's who left, and nothing else.
        self.forgets_logins = False
        #: Kicks and bans nobody, and says that it may not.
        self.keeps_players = False
        #: Fixed answers to commands that are not in the help; a mod's, for example.
        self.replies: dict[str, str] = {}
        self.clients: list[Client] = []
        self.kicked: list[tuple[str, str]] = []
        self.banned: list[tuple[str, str]] = []
        self.banned_uids: set[str] = set()
        self.said: list[str] = []
        self.announced: list[str] = []
        self.commands: list[str] = []
        self.logins = 0
        self.joins = 0
        self.pongs = 0
        self.refused = 0
        self.stops = 0
        self.compressed = 0
        self._numbers = 0
        self._version_refusals = 0
        self._started = time.monotonic()
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._serve, LOOPBACK, 0)
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        assert self._server is not None
        self._server.close()
        self.forget()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self._server.wait_closed()

    def forget(self) -> None:
        """As if the process had been killed: nobody is told."""
        for client in list(self.clients):
            self._close(client)

    # --- players ---------------------------------------------------------------------------

    def enter(self, name: str, ping: int = 0) -> int:
        """A player in the world without a connection; returns the number of the client."""
        client = Client(self._next(), "", state=PLAYING, name=name, ping=ping)
        client.uid = f"simulated-{client.number}"
        client.endpoint = self._endpoint(client.number + 40000)
        self.clients.append(client)
        return client.number

    def leave(self, name: str) -> None:
        for item in [c for c in self.clients if c.writer is None and c.name == name]:
            self._close(item)

    def names(self) -> list[str]:
        return [item.name for item in self.clients if item.state in PRESENT_STATES]

    def privileges_of(self, uid: str) -> list[str]:
        if uid in self.privileges:
            return self.privileges[uid]
        return [*PRIVILEGES] if uid == self.admin_uid else ["chat"]

    def send_raw(self, data: bytes) -> None:
        """Bytes to everybody who is connected, as they are."""
        for client in self.clients:
            if client.writer is not None and not client.writer.is_closing():
                client.writer.write(data)

    def _next(self) -> int:
        self._numbers += 1
        return self._numbers

    @staticmethod
    def _endpoint(port: int) -> str:
        return f"[::ffff:192.0.2.7]:{port}"

    # --- packets ---------------------------------------------------------------------------

    def _send(self, client: Client, kind: int, *content: tuple[int, Value]) -> None:
        if client.writer is None or client.writer.is_closing():
            return
        head = [] if kind == WELCOME else [(SERVER_KIND, kind)]
        message = encode(*head, *content)
        big = len(message) > COMPRESS_ABOVE
        self.compressed += big
        client.writer.write(frame(message, compress=big))

    def _tell(self, client: Client, text: str, group: int = COMMANDS, kind: int = FAILED) -> None:
        numbers = ((2, group), (3, kind))
        body = encode((1, text), *(item for item in numbers if item[1]))
        self._send(client, SAID, (transport.SERVER_FIELDS[SAID], body))

    def _later(self, client: Client, text: str, group: int, kind: int) -> None:
        asyncio.get_running_loop().call_later(
            self.late_seconds, self._tell, client, text, group, kind
        )

    def _goodbye(self, client: Client, text: str) -> None:
        self._send(client, GOODBYE, (8, encode((1, text)) if text else b""))
        self._close(client)

    def _close(self, client: Client) -> None:
        was_open, client.open = client.open, False
        if client in self.clients:
            self.clients.remove(client)
        if was_open and client.state != CONNECTING:
            for other in self.clients:  # everybody is told who has left, with the UID
                self._send(other, LEFT, (LEFT, encode((8, client.uid))))
        if client.ping_task is not None:
            client.ping_task.cancel()
        if client.writer is not None:
            client.writer.close()

    def _track(self, task: asyncio.Task[None]) -> None:
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # --- connections -----------------------------------------------------------------------

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        current = asyncio.current_task()
        assert current is not None
        self._track(current)
        port = int(writer.get_extra_info("peername")[1])
        client = Client(self._next(), self._endpoint(port), writer)
        self.clients.append(client)
        try:
            while client.open:
                size = struct.unpack(">I", await reader.readexactly(4))[0]
                length = size & ~COMPRESSED
                if length > (MAX_PACKET if client.state != CONNECTING else MAX_BEFORE_LOGIN):
                    break
                data = await reader.readexactly(length)
                try:
                    fields = decode(unpack(data) if size & COMPRESSED else data)
                    kind = number_of(fields, CLIENT_KIND)
                    if kind == SAY and self.stall:
                        await asyncio.sleep(self.stall)
                    self._receive(client, kind, fields)
                except transport._MalformedError:
                    continue
        except (OSError, EOFError):
            pass
        finally:
            self._close(client)

    def _receive(self, client: Client, kind: int, fields: list[tuple[int, Value]]) -> None:
        client.seen = time.monotonic()
        body = dict(fields).get(CLIENT_FIELDS.get(kind, 0), b"")
        content = decode(body) if isinstance(body, bytes) else []
        if kind == PONG:
            self.pongs += 1
        elif kind == LEAVE:
            self._close(client)
        elif client.state == CONNECTING:
            if kind == LOGIN:
                self._login(client, content)
            elif kind != POSITIONS_BY_TCP:
                self._goodbye(client, "Query complete")
        elif kind == SAY and client.state in PRESENT_STATES:
            self._chat(client, content)

    def _login(self, client: Client, content: list[tuple[int, Value]]) -> None:
        self.logins += 1
        theirs = text_of(content, 9)
        name, password, uid = text_of(content, 2), text_of(content, 4), text_of(content, 6)
        taken = [item for item in self.clients if item.state in PRESENT_STATES]
        if self.forgets_logins:
            self._send(client, LEFT, (LEFT, encode((8, uid))))
            return
        if theirs != self.network_version:
            self._version_refusals += 1
            text = self.version_text.format(
                theirs=theirs, server=self.network_version, n=self._version_refusals
            )
            self._goodbye(client, text)
        elif password != self.password:
            self._goodbye(client, transport.WRONG_PASSWORD)
        elif name in [who for who, _ in self.banned] or uid in self.banned_uids:
            self._goodbye(client, "You have been banned from this server.")
        elif not NAME.fullmatch(name):
            self._goodbye(
                client,
                "Your playername contains not allowed characters or is not set. "
                "Are you using a hacked client?",
            )
        elif self.account_refusal:
            self._goodbye(client, self.account_refusal)
        elif len(taken) >= self.max_clients and "controlserver" not in self.privileges_of(uid):
            self._full(client, name, uid)
        else:
            olds = [item for item in self.clients if item.uid == uid and item.writer]
            for old in olds:
                self._goodbye(old, "")  # told to all others with the UID, this login too
            if not olds:
                self._admit(client, name, uid)

    def _full(self, client: Client, name: str, uid: str) -> None:
        waiting = [item for item in self.clients if item.state == QUEUE]
        if len(waiting) < self.queue_size:
            client.state, client.name, client.uid = QUEUE, name, uid
            self._send(client, QUEUED, (QUEUED, b""))
        else:
            self._goodbye(
                client,
                f"Server and Connection queue is full ({self.max_clients} max clients, "
                f"{self.queue_size} queue size). Please try again later.",
            )

    def _admit(self, client: Client, name: str, uid: str) -> None:
        client.state, client.name, client.uid = ADMITTED, name, uid
        self.joins += 1
        self._send(client, SPAWN, (SPAWN, b"\x08\x01\x10\x02"))
        world = encode((1, self.network_version), (3, self.server_name), (17, self.game_version))
        self._send(client, WELCOME, (1, world + encode((20, b"world settings " * 120))))
        self._send(client, READY)
        client.ping_task = asyncio.create_task(self._ping(client))
        self._track(client.ping_task)

    async def _ping(self, client: Client) -> None:
        while True:
            await asyncio.sleep(self.ping_interval)
            self._send(client, PING, (2, b""))

    # --- chat ------------------------------------------------------------------------------

    def _chat(self, client: Client, content: list[tuple[int, Value]]) -> None:
        text, group = text_of(content, 1).strip(), number_of(content, 2)
        if group > 0:
            self._tell(client, NO_SUCH_GROUP)
        elif text.startswith("/"):
            self._command(client, text, group)
        elif text and not text.startswith("."):
            self._say(client, text, group)

    def _say(self, client: Client, text: str, group: int) -> None:
        now = time.monotonic()
        if now - client.last_chat < self.chat_interval:
            self.refused += 1
            seconds = f"{self.chat_interval:g}"
            self._tell(
                client,
                f"Chat not sent. Rate limited to 1 chat message per {seconds} seconds",
                group,
            )
            return
        client.last_chat = now
        self.said.append(text)
        shown = text.replace("<", "&lt;").replace(">", "&gt;")
        line = f"<strong>{client.name}:</strong> {shown}"
        for other in self.clients:
            kind = OWN if other is client else OTHER
            if other is client or other.state == PLAYING:
                self._tell(other, line, group, kind)

    # --- commands --------------------------------------------------------------------------

    def _command(self, client: Client, text: str, group: int) -> None:
        self.commands.append(text[1:])
        words = text.split()
        name = words[0].replace("/", "").lower()
        rest = text[len(words[0]) :].strip()
        if name not in HELP and name not in self.replies:
            self._tell(client, "No such command exists", group)
        elif name in HELP and HELP[name][2] not in (*self.privileges_of(client.uid), ""):
            self._tell(client, "Sorry, you don't have the privilege to use this command", group)
            self._tell(client, f"For help, type <code>/help {name}</code>", group)
        elif name in self.replies:
            self._tell(client, self.replies[name], group, DONE)
        else:
            for line, kind in self._run(client, name, rest, group):
                self._tell(client, line, group, kind)

    def _run(self, client: Client, name: str, rest: str, group: int) -> list[tuple[str, int]]:
        word, _, more = rest.partition(" ")
        if name == "self" and word == "privileges":
            names = self.privileges_of(client.uid)
            return [(f"You have {len(names)} privileges: {', '.join(names)}", DONE)]
        if name == "list" and word == "clients":
            return [(self._client_list(), DONE)]
        if name == "stats":
            return [(self._stats(), DONE)]
        if name == "help":
            return [(self._help(word), DONE)]
        if name == "kick":
            return self._hit(client, word, more.strip(), group, ban=False)
        if name in ("ban", "hardban"):
            reason = " ".join(more.split()[2:]) if name == "ban" else ""
            return self._hit(client, word, reason, group, ban=True)
        if name == "announce":
            self.announced.append(rest)
            for other in self.clients:
                text = f'<strong><font color="orange">{rest}</font></strong>'
                self._tell(other, text, ALL_GROUPS, NOTICE)
            return []
        if name == "stop":
            self._stop(client)
        return []

    def _help(self, word: str) -> str:
        if word in HELP:
            return _describe(word)
        lines = "\n".join(_describe(name) for name in HELP)
        tail = "Type /help [commandname] to see more info about a command"
        return f"Available commands:\n\n{lines}\n\n{tail}"

    def _client_list(self) -> str:
        headline = "List of online Players\n"
        if self.old_list:
            shown = [item for item in self.clients if item.state == PLAYING]
            return headline + "".join(f"[{c.number}] {c.name} {c.endpoint}\n" for c in shown)
        now = time.monotonic()
        lines = []
        for position, item in enumerate(self.clients):
            head = f"{item.state} [{item.number}] {item.name} {item.endpoint} ({item.ping}ms)"
            if item.state == QUEUE:
                waiting = [c for c in self.clients[: position + 1] if c.state == QUEUE]
                lines.append(f"{head} | Queue position: ({len(waiting)})")
            else:
                lines.append(f"{head} ({int(now - item.seen)}s inactive)")
        return headline + "".join(line + "\n" for line in lines)

    def _stats(self) -> str:
        seconds = int(time.monotonic() - self._started)
        who = ", ".join(
            f"{item.name} [{item.ping}ms]" for item in self.clients if item.state in PRESENT_STATES
        )
        return (
            f"Version: {self.game_version}\n"
            f"Uptime: 0 days, 0 hours, {seconds // 60} minutes, {seconds % 60} seconds\n"
            "Players last online: 0 seconds ago\n"
            f"Players online: {len(self.names())} / {self.max_clients} ({who})\n\n"
            "Memory usage Managed/Total: 691.7Mb / 843.1 Mb\nLoaded chunks: 48"
        )

    def _hit(
        self, client: Client, name: str, reason: str, group: int, *, ban: bool
    ) -> list[tuple[str, int]]:
        if not name:
            return [("Missing argument: player name", FAILED)]
        if name == client.name or self.keeps_players:
            return [(SUPERIOR, DONE)]
        targets = [item for item in self.clients if item.name == name and item.state != CONNECTING]
        if not targets:
            self._later(client, "No such user online", group, FAILED)
            return []
        if ban:
            self.banned.append((name, reason))
            self.banned_uids.update(item.uid for item in targets)
        else:
            self.kicked.append((name, reason))
        for item in targets:
            if item.writer is None:
                self._close(item)
            else:
                self._goodbye(item, f"You've been kicked by Player {client.name}, reason: {reason}")
        if ban:
            return [("Player is now banned until 01.01.2127 15:28:24", DONE)]
        return [(f"{name} has been kicked by Player {client.name}", DONE)]

    def _stop(self, client: Client) -> None:
        self.stops += 1
        for other in list(self.clients):
            self._tell(other, f"{client.name} commenced a server shutdown", ALL_GROUPS, NOTICE)
        for other in list(self.clients):
            if other.writer is not None:
                self._goodbye(other, "Server shutting down - Shutdown via server command")
