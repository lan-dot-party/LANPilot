"""Vintage Story against the simulator (docs/protocols/vintagestory.md)."""

from __future__ import annotations

import asyncio
import struct
import time
from collections.abc import AsyncIterator

import pytest
import zstandard
from pydantic import SecretStr, ValidationError

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
)
from lanpilot.core.transports import vintagestory as transport
from lanpilot.core.transports.vintagestory import (
    COMMANDS,
    COMPRESSED,
    LOGIN,
    NOWHERE,
    VintageStoryServer,
    decode,
    encode,
    frame,
    number_of,
    say,
    text_of,
    unpack,
)
from lanpilot.games.survival import vintagestory as game
from lanpilot.games.survival.vintagestory import VintageStoryAdapter, VintageStoryConnection
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.vintagestory import INCOMPATIBLE, VintageStorySimulator

UID = "lanpilot-test-uid-0001"
OTHER_UID = "lanpilot-test-uid-0002"
PASSWORD = "lanpilot-test-password"
NO_SUCH_GROUP_PACKET = bytes.fromhex(
    "00000033d005083a2e0a244e6f20737563682067726f757020657869737473206f6e2074686973207365727665"
    "722e10ffffffff0f1801"
)

# The server's language has brackets and colons of its own.
LEFT, RIGHT, COLON = "\N{FULLWIDTH LEFT PARENTHESIS}", "\N{FULLWIDTH RIGHT PARENTHESIS}", "\uff1a"
CHINESE = (
    f"\u4e0d\u517c\u5bb9\u3002\n\u4f60{COLON}v <font>{LEFT}nv{COLON}{{theirs}}{RIGHT}</font>\n"
    f"\u670d\u52a1\u5668{COLON}v1.22.8 <font>{LEFT}nv{COLON}{{server}}{RIGHT}</font>"
)


def connect(
    server: VintageStorySimulator,
    *,
    uid: str = UID,
    name: str = "LANPilot",
    password: str = "",
    restarts: bool = True,
) -> VintageStoryAdapter:
    adapter = VintageStoryAdapter(
        VintageStoryConnection(
            host="127.0.0.1",
            port=server.port,
            player_name=name,
            player_uid=SecretStr(uid),
            password=SecretStr(password),
            restarts_itself=restarts,
        )
    )
    adapter._server._seconds = 0.5
    adapter._server._join_seconds = 1.0
    return adapter


@pytest.fixture(autouse=True)
async def quick(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    monkeypatch.setattr(transport, "PAUSE_SECONDS", 0.05)
    monkeypatch.setattr(game, "PATIENCE_SECONDS", 0.4)
    yield
    for visit in list(transport._VISITS.values()):
        visit.end()


@pytest.fixture
async def server() -> AsyncIterator[VintageStorySimulator]:
    async with VintageStorySimulator() as simulator:
        simulator.chat_interval = 0.0
        simulator.late_seconds = 0.1
        yield simulator


class Raw:
    """A client by hand, for what LANPilot never does."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader, self.writer = reader, writer

    @classmethod
    async def open(cls, server: VintageStorySimulator) -> Raw:
        return cls(*await asyncio.open_connection("127.0.0.1", server.port))

    @classmethod
    async def login(cls, server: VintageStorySimulator, name: str = "Raw", uid: str = UID) -> Raw:
        raw = await cls.open(server)
        raw.writer.write(transport.request(LOGIN, encode((2, name), (6, uid), (9, "1.22.6"))))
        return raw

    async def frames(self, wait: float = 0.2) -> list[bytes]:
        found = []
        try:
            while True:
                async with asyncio.timeout(wait):
                    head = await self.reader.readexactly(4)
                    found.append(
                        head
                        + await self.reader.readexactly(struct.unpack(">I", head)[0] & ~COMPRESSED)
                    )
        except (TimeoutError, asyncio.IncompleteReadError):
            return found

    async def packets(
        self, wait: float = 0.2
    ) -> list[tuple[int, list[tuple[int, transport.Value]]]]:
        found = []
        for data in await self.frames(wait):
            size = struct.unpack(">I", data[:4])[0]
            fields = decode(unpack(data[4:]) if size & COMPRESSED else data[4:])
            found.append((number_of(fields, transport.SERVER_KIND) or transport.WELCOME, fields))
        return found

    async def close(self) -> None:
        self.writer.close()
        await asyncio.sleep(0)


def kinds(packets: list[tuple[int, list[tuple[int, transport.Value]]]]) -> list[int]:
    return [kind for kind, _ in packets]


# --- the contract ---------------------------------------------------------------------------


async def test_contract(server: VintageStorySimulator) -> None:
    server.enter("ben")
    adapter = connect(server)
    await check_adapter(adapter)
    assert server.stops == 1
    assert server.compressed >= 2  # the welcome and the help


# --- bytes ----------------------------------------------------------------------------------


def test_messages_round_trip() -> None:
    message = encode((1, 5), (2, -1), (3, "héllo"), (4, b"\x00\xff"), (5, 300))
    fields = decode(message)
    assert fields == [(1, 5), (2, 0xFFFFFFFF), (3, b"h\xc3\xa9llo"), (4, b"\x00\xff"), (5, 300)]
    assert number_of(fields, 2) == -1
    assert number_of(fields, 99) == 0
    assert text_of(fields, 3) == "héllo"
    assert text_of(fields, 1) == ""  # a number is no text
    assert encode((2, -1)).hex() == "10ffffffff0f"
    assert decode(b"") == []


def test_the_refusal_as_measured() -> None:
    refusal = bytes.fromhex("42150a1350617373776f726420697320696e76616c6964")
    fields = decode(refusal)
    assert [number for number, _ in fields] == [8]
    body = fields[0][1]
    assert isinstance(body, bytes)
    assert text_of(decode(body), 1) == "Password is invalid"
    packet = bytes.fromhex("d00509") + refusal
    assert number_of(decode(packet), transport.SERVER_KIND) == 9
    assert encode((90, 9), (8, encode((1, "Password is invalid")))) == packet


def test_login_and_chat_as_measured() -> None:
    uid = bytes.fromhex("6b3358773951643752743256 6e384c70".replace(" ", "")).decode()
    login = transport.request(
        LOGIN, encode((2, "LANPilot"), (4, "secret"), (6, uid), (7, 32), (9, "1.22.6"))
    )
    assert login.hex() == (
        "000000320801122e12084c414e50696c6f74220673656372657432106b33587739516437527432566e384c70"
        "3820"
        "4a06312e32322e36"
    )
    assert say("/list clients", COMMANDS).hex() == (
        "00000019080422150a0d2f6c69737420636c69656e747310ffffffff0f"
    )
    assert say("-", NOWHERE).hex() == "0000000d080422090a012d1080a8d6b907"
    assert transport.request(transport.POSITIONS_BY_TCP).hex() == "000000020822"


@pytest.mark.parametrize("message", [b"\x0a", b"\x0a\x05ab", b"\x0b", b"\x08", b"\x80" * 11])
def test_malformed_messages(message: bytes) -> None:
    with pytest.raises(transport._MalformedError):
        decode(message)


def test_unpack() -> None:
    small = zstandard.ZstdCompressor().compress(b"hello")
    assert unpack(small) == b"hello"
    with pytest.raises(transport._MalformedError):
        unpack(b"this is not zstd")
    bomb = zstandard.ZstdCompressor().compress(bytes(2_000_000))
    assert len(bomb) < 1000
    with pytest.raises(transport._MalformedError):
        unpack(bomb)


def test_frames() -> None:
    assert frame(b"abc").hex() == "00000003616263"
    packed = frame(b"abc", compress=True)
    assert struct.unpack(">I", packed[:4])[0] & COMPRESSED
    assert unpack(packed[4:]) == b"abc"


# --- what a visitor who has not logged in may do --------------------------------------------


async def test_before_the_login(server: VintageStorySimulator) -> None:
    raw = await Raw.open(server)
    raw.writer.write(transport.request(transport.POSITIONS_BY_TCP))
    raw.writer.write(transport.request(transport.PONG))
    raw.writer.write(bytes.fromhex("00000002080f"))
    assert await raw.frames() == [
        bytes.fromhex("00000015d0050942100a0e517565727920636f6d706c657465")
    ]
    assert server.pongs == 1
    assert server.clients == []
    await raw.close()


async def test_the_server_answers_as_measured(server: VintageStorySimulator) -> None:
    server.ping_interval = 30.0
    raw = await Raw.login(server)
    packets = await raw.packets()
    assert kinds(packets) == [51, transport.WELCOME, transport.READY]
    welcome = dict(packets[1][1])[1]
    assert isinstance(welcome, bytes)
    content = decode(welcome)
    assert (text_of(content, 1), text_of(content, 3), text_of(content, 17)) == (
        "1.22.6",
        "LAN world",
        "1.22.8",
    )
    # A line to a group that does not exist is refused at once, and a dot is swallowed.
    raw.writer.write(say(".hello", 0) + say("-", NOWHERE))
    assert await raw.frames() == [NO_SUCH_GROUP_PACKET]
    raw.writer.write(say("/list clients", COMMANDS) + say("-", NOWHERE))
    [answer, mark] = await raw.frames()
    assert mark == NO_SUCH_GROUP_PACKET
    assert b"Admitted [1] Raw [::ffff:192.0.2.7]" in answer
    await raw.close()


# --- joining --------------------------------------------------------------------------------


async def test_lanpilot_stays(server: VintageStorySimulator) -> None:
    adapter = connect(server)
    server.enter("ben", ping=36)
    for _ in range(5):
        status = await adapter.query()
    assert (status.name, status.players, status.max_players) == ("LAN world", 1, 3)
    assert status.details == {"Version": "1.22.8"}
    assert server.joins == 1
    assert server.commands.count("stats") == 1
    await adapter.close()
    await asyncio.sleep(0.05)
    assert server.names() == ["ben"]
    assert transport._VISITS == {}


async def test_the_server_is_pinged(server: VintageStorySimulator) -> None:
    server.ping_interval = 0.05
    adapter = connect(server)
    await adapter.query()
    await asyncio.sleep(0.3)
    assert server.pongs >= 3
    await adapter.close()


async def test_a_wrong_password_is_tried_once(server: VintageStorySimulator) -> None:
    server.password = PASSWORD
    adapter = connect(server, password="lanpilot-test-wrong")
    for _ in range(3):
        with pytest.raises(AuthenticationError, match="password"):
            await adapter.query()
    assert server.logins == 1
    right = connect(server, password=PASSWORD)
    assert (await right.query()).players == 0
    await right.close()


async def test_a_full_server(server: VintageStorySimulator) -> None:
    server.max_clients = 2
    server.enter("a")
    server.enter("b")
    lacking = connect(server, uid=OTHER_UID)
    with pytest.raises(CommandRejectedError, match=r"queue is full \(2 max clients, 0 queue size"):
        await lacking.query()
    server.queue_size = 1
    with pytest.raises(CommandRejectedError, match="server is full"):
        await lacking.query()
    assert server.names() == ["a", "b"]
    adapter = connect(server)  # with controlserver one gets in all the same
    assert (await adapter.query()).players == 2
    await adapter.close()


@pytest.mark.parametrize(
    ("text", "error"),
    [
        (INCOMPATIBLE, None),
        (CHINESE, None),
        ("Incompatible. You: v1 ({theirs}) Server: v2 ({server})", None),
        # Every refusal names another version: the visit ends in an error and does not loop.
        ("Incompatible. You: (nv: {theirs}) Server: (nv: 1.{n}.0)", ProtocolError),
        # The same one again and again.
        ("Incompatible. You: (nv: {theirs}) Server: (nv: 9.9.9)", CommandRejectedError),
    ],
)
async def test_the_version_is_learned(
    server: VintageStorySimulator, text: str, error: type[Exception] | None
) -> None:
    server.network_version = "1.21.5" if error is None else "0.0.1"
    server.version_text = text
    adapter = connect(server)
    if error is not None:
        with pytest.raises(error):
            await adapter.query()
        assert server.joins == 0
        assert server.logins <= transport.JOIN_ATTEMPTS
        return
    assert (await adapter.query()).players == 0
    assert (server.logins, server.joins) == (2, 1)
    assert adapter._server._version == "1.21.5"
    await adapter.close()


async def test_refusals_are_shown_without_markup(server: VintageStorySimulator) -> None:
    for refusal in ("Bad game session, try relogging", "Auth server reports issue x"):
        server.account_refusal = refusal
        with pytest.raises(CommandRejectedError, match="VerifyPlayerAuth"):
            await connect(server).query()
    server.account_refusal = f"<b>Not welcome</b> here<br>for {UID}"
    with pytest.raises(CommandRejectedError) as info:
        await connect(server).query()
    assert "Not welcome here for ***" in str(info.value)
    assert UID not in str(info.value)
    assert "<" not in str(info.value)
    server.account_refusal = ""
    bad = VintageStoryServer("127.0.0.1", server.port, "bad name", UID, "", seconds=0.5)
    with pytest.raises(CommandRejectedError, match="not allowed characters"):
        await bad.command("self privileges")
    await bad.close()


async def test_a_login_that_is_forgotten_once(server: VintageStorySimulator) -> None:
    # The same UID is still connected: the server throws the old one out and forgets the login.
    old = await Raw.login(server, "Old")
    assert kinds(await old.packets()) == [51, transport.WELCOME, transport.READY]
    adapter = connect(server)
    adapter._server._join_seconds = 5.0
    started = time.monotonic()
    assert (await adapter.query()).players == 0
    assert time.monotonic() - started < 1.0
    assert (server.logins, server.joins) == (3, 2)
    [goodbye] = await old.packets()
    assert goodbye[0] == transport.GOODBYE
    assert text_of(decode(bytes(dict(goodbye[1])[8])), 1) == ""
    await adapter.close()


async def test_somebody_else_leaving_does_not_disturb(
    server: VintageStorySimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    admit = server._admit

    def noisy(client: object, name: str, uid: str) -> None:
        server._send(client, transport.LEFT, (transport.LEFT, encode((8, OTHER_UID))))  # type: ignore[arg-type]
        admit(client, name, uid)  # type: ignore[arg-type]

    monkeypatch.setattr(server, "_admit", noisy)
    adapter = connect(server)
    assert (await adapter.query()).players == 0
    assert server.logins == 1
    await adapter.close()


async def test_a_server_that_forgets_every_login(server: VintageStorySimulator) -> None:
    server.forgets_logins = True
    adapter = connect(server)
    started = time.monotonic()
    with pytest.raises(ProtocolError, match="does not let LANPilot in"):
        await adapter.query()
    assert time.monotonic() - started < 1.0
    assert server.logins == transport.JOIN_ATTEMPTS
    # The connection that was forgotten is not told anything else.
    raw = await Raw.login(server)
    assert kinds(await raw.packets()) == [transport.LEFT]
    raw.writer.write(say("/self privileges", COMMANDS))
    assert len(await raw.frames()) == 1  # "Query complete"
    await raw.close()


async def test_nothing_there(server: VintageStorySimulator) -> None:
    adapter = connect(server)
    await server.__aexit__(None, None, None)
    with pytest.raises(ServerUnreachableError, match="Nothing answers"):
        await adapter.query()


async def test_a_silent_server_is_left(
    server: VintageStorySimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.ping_interval = 30.0
    monkeypatch.setattr(transport, "SILENT_SECONDS", 0.1)
    adapter = connect(server)
    await adapter.query()
    await asyncio.sleep(0.2)
    await adapter.query()
    assert server.joins == 2
    await adapter.close()


async def test_a_server_that_was_restarted(server: VintageStorySimulator) -> None:
    adapter = connect(server)
    await adapter.query()
    server.forget()
    await asyncio.sleep(0.05)
    assert (await adapter.query()).players == 0
    assert server.joins == 2
    await adapter.close()


async def test_a_second_adapter_shares_the_visit(server: VintageStorySimulator) -> None:
    adapter, test = connect(server), connect(server)
    server.enter("ben")
    both = await asyncio.gather(*(item.query() for item in (adapter, test) * 3))
    assert {status.players for status in both} == {1}
    assert server.joins == 1
    await test.close()
    assert (await adapter.query()).players == 1  # the visit goes on
    assert server.joins == 1
    another = connect(server)
    await another.query()
    await adapter.close()
    await asyncio.sleep(0.05)
    assert (await another.query()).players == 1
    assert server.joins == 2
    await another.close()
    assert transport._VISITS == {}


async def test_garbage_from_the_server(
    server: VintageStorySimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = connect(server)
    await adapter.query()
    monkeypatch.setattr(transport, "MAX_FRAME_BYTES", 400)
    server.send_raw(frame(b"\x0a\xff"))  # a message that ends in the middle
    server.send_raw(struct.pack(">I", 1000) + bytes(1000))  # too large: skipped
    server.send_raw(struct.pack(">I", COMPRESSED | 5) + b"12345")  # not compressed at all
    assert (await adapter.console("self privileges")).startswith("You have 17 privileges")
    assert server.joins == 1
    await adapter.close()


async def test_an_answer_that_comes_too_late(server: VintageStorySimulator) -> None:
    adapter = connect(server)
    adapter._server._seconds = 0.4
    await adapter.console("self privileges")
    server.stall = 0.6
    with pytest.raises(ServerUnreachableError, match="does not answer"):
        await adapter.console("self privileges")
    server.stall = 0.0
    assert (await adapter.console("stats")).startswith("Version: 1.22.8")
    await adapter.close()


# --- players --------------------------------------------------------------------------------


async def test_players(server: VintageStorySimulator) -> None:
    number = server.enter("ben", ping=36)
    server.queue_size = 1
    server.max_clients = 3
    adapter = connect(server)
    await adapter.query()
    filler = server.enter("filler")
    queued = await Raw.login(server, "Other", OTHER_UID)  # it waits in the queue
    assert kinds(await queued.packets()) == [transport.QUEUED]
    connecting = await Raw.open(server)
    await asyncio.sleep(0.05)
    listing = "\n".join(await adapter._server.command("list clients"))
    assert "Queued [" in listing
    assert "Connecting [" in listing
    assert "Admitted [" in listing
    assert [(p.id, p.name, p.ping) for p in await adapter.list_players()] == [
        (str(number), "ben", 36),
        (str(filler), "filler", 0),
    ]
    await connecting.close()
    await queued.close()
    await adapter.close()


async def test_a_player_with_lanpilots_name(server: VintageStorySimulator) -> None:
    adapter = connect(server)
    server.enter("LANPilot")
    [same] = await adapter.list_players()
    assert same.name == "LANPilot"
    with pytest.raises(CommandRejectedError, match="same name"):
        await adapter.kick(same)
    assert server.kicked == []
    await adapter.close()


async def test_the_old_list(server: VintageStorySimulator) -> None:
    server.old_list = True
    adapter = connect(server)
    assert await adapter.list_players() == []
    assert server.commands.count("self privileges") == 1  # the list is empty: is it allowed?
    number = server.enter("zed")
    server.enter("LANPilot")
    assert [(p.id, p.name, p.ping) for p in await adapter.list_players()] == [
        (str(number), "zed", None),
        (str(number + 1), "LANPilot", None),
    ]
    assert (await adapter.query()).players == 2
    server.privileges[UID] = ["chat"]
    with pytest.raises(AuthenticationError, match="readlists, kick, ban"):
        await adapter.list_players()
    await adapter.close()


async def test_missing_privileges(server: VintageStorySimulator) -> None:
    server.privileges[UID] = ["chat", "readlists", "kick"]
    adapter = connect(server)
    assert (await adapter.query()).max_players == 0  # stats needs controlserver
    with pytest.raises(AuthenticationError, match="ban"):
        await adapter.list_maps()
    server.privileges[UID] = ["chat"]
    with pytest.raises(AuthenticationError, match="readlists"):
        await adapter.list_players()
    await adapter.close()


async def test_places_are_cached(server: VintageStorySimulator) -> None:
    adapter = connect(server)
    assert (await adapter.query()).max_players == 3
    server.max_clients = 6
    assert (await adapter.query()).max_players == 3
    await adapter.console("self privileges")  # a command may change them
    assert (await adapter.query()).max_players == 5
    await adapter.close()


# --- kick and ban ---------------------------------------------------------------------------


async def test_kick(server: VintageStorySimulator) -> None:
    adapter = connect(server)
    server.enter("ben")
    server.enter("eve")
    [ben, eve] = await adapter.list_players()
    await adapter.kick(ben, "be <b>nice</b>\n/stop\x07")
    assert server.kicked == [("ben", "be bnice/b /stop")]
    with pytest.raises(CommandRejectedError, match="ben"):  # gone already
        await adapter.kick(ben)
    assert server.stops == 0
    server.keeps_players = True
    with pytest.raises(CommandRejectedError, match="superior or equal"):
        await adapter.kick(eve)
    assert server.names().count("eve") == 1
    await adapter.close()


async def test_ban(server: VintageStorySimulator) -> None:
    adapter = connect(server)
    server.enter("ben")
    server.enter("eve")
    [ben, eve] = await adapter.list_players()
    await adapter.ban(ben, "cheating")
    await adapter.ban(eve)
    assert server.banned == [("ben", "cheating"), ("eve", "")]
    assert [c for c in server.commands if "ban" in c] == [
        "ban ben 100 year cheating",
        "hardban eve",
    ]
    assert await adapter.list_players() == []
    await adapter.close()


async def test_a_kicked_player_on_a_connection(server: VintageStorySimulator) -> None:
    adapter = connect(server)
    await adapter.query()
    raw = await Raw.login(server, "Rawr", OTHER_UID)
    await raw.packets()
    [player] = [p for p in await adapter.list_players() if p.name == "Rawr"]
    await adapter.kick(player, "out")
    goodbye = (await raw.packets())[-1]
    assert goodbye[0] == transport.GOODBYE
    assert b"You've been kicked by Player LANPilot, reason: out" in frame(encode(*goodbye[1]))
    await raw.close()
    await adapter.close()


# --- chat -----------------------------------------------------------------------------------


async def test_chat(server: VintageStorySimulator) -> None:
    adapter = connect(server)
    for text in (" /stop ", ".hi", "  ", "hello <b>"):
        await adapter.say(text)
    assert server.said == ['"/stop"', '".hi"', "hello <b>"]
    assert server.stops == 0
    await adapter.close()


async def test_chat_is_rate_limited(server: VintageStorySimulator) -> None:
    server.chat_interval = 0.04
    adapter = connect(server)
    await adapter.say("first")
    await adapter.say("second")  # refused, and said again after a pause
    assert (server.said, server.refused) == (["first", "second"], 1)
    server.chat_interval = 30.0
    with pytest.raises(CommandRejectedError, match="Rate limited to 1 chat message per 30 seconds"):
        await adapter.say("third")
    assert server.refused == 1 + transport.PATIENCE
    await adapter.close()


async def test_chat_of_others(server: VintageStorySimulator) -> None:
    raw = await Raw.login(server, "Rawr", OTHER_UID)
    await raw.packets()
    server.clients[0].state = "Playing"
    adapter = connect(server)
    await adapter.say("a < b")
    [(kind, fields)] = [item for item in await raw.packets() if item[0] == transport.SAID]
    content = decode(bytes(dict(fields)[7]))
    assert text_of(content, 1) == "<strong>LANPilot:</strong> a &lt; b"
    assert (number_of(content, 2), number_of(content, 3), kind) == (0, 3, transport.SAID)
    await raw.close()
    await adapter.close()


# --- console --------------------------------------------------------------------------------


async def test_console(server: VintageStorySimulator) -> None:
    server.replies["motd"] = '<font color="red">Hello</font> &amp; <i>bye</i><br>again'
    adapter = connect(server)
    assert await adapter.console("motd") == "Hello & bye\nagain"
    assert (await adapter.console(" / self  privileges")).startswith("You have 17")
    assert await adapter.console("announce hi") == ""  # the server says nothing
    assert server.announced == ["hi"]
    assert await adapter.console("nosuch") == "No such command exists"
    for command in ("stop", "/st/op", "/hardstop", "executeas x stop", "/ExecuteAs y /st/op"):
        with pytest.raises(CommandRejectedError, match="Restart"):
            await adapter.console(command)
    for command in ("a\nb", "x" * 2001, "/", " "):
        with pytest.raises(CommandRejectedError):
            await adapter.console(command)
    assert server.stops == 0
    assert "stop" not in server.commands
    await adapter.close()


async def test_a_command_that_answers_late(server: VintageStorySimulator) -> None:
    adapter = connect(server)
    assert await adapter.console("kick nobody") == "No such user online"
    server.late_seconds = 2.0
    assert await adapter.console("kick nobody") == ""  # patience is over
    await adapter.close()


async def test_a_missing_privilege_is_named(server: VintageStorySimulator) -> None:
    server.privileges[UID] = ["chat"]
    adapter = connect(server)
    assert (await adapter.console("stats")).splitlines() == [
        "Sorry, you don't have the privilege to use this command",
        "For help, type /help stats",
    ]
    await adapter.close()


async def test_the_uid_is_never_shown(server: VintageStorySimulator) -> None:
    server.replies["motd"] = f"Welcome, {UID}!"
    adapter = connect(server)
    assert await adapter.console("motd") == "Welcome, ***!"
    await adapter.close()
    server.account_refusal = f"Refused: {UID}"
    with pytest.raises(CommandRejectedError) as info:
        await connect(server).console("motd")
    assert UID not in str(info.value)
    assert "***" in str(info.value)


async def test_commands_of_the_server(server: VintageStorySimulator) -> None:
    adapter = connect(server)
    commands = {item.name: item for item in (await adapter.list_commands()).commands}
    assert commands["announce"].arguments == "<announcement message> [range]"
    assert commands["announce"].description == "Announce a server wide message in all groups."
    assert commands["autosavenow"].arguments == ""
    assert commands["autosavenow"].description == ""
    assert commands["ban"].arguments == "<player name> <duration> <reason>"
    assert len(commands) == 19
    await adapter.close()


# --- restart --------------------------------------------------------------------------------


async def test_restart(server: VintageStorySimulator) -> None:
    careful = connect(server, restarts=False)
    with pytest.raises(CommandRejectedError):
        await careful.restart(RestartMode.HARD)
    assert server.stops == 0
    adapter = connect(server)
    await adapter.restart(RestartMode.HARD)
    assert server.stops == 1
    assert (await adapter.query()).players == 0  # it joins again with the next question
    assert server.joins == 2
    await adapter.close()


async def test_restart_needs_controlserver(server: VintageStorySimulator) -> None:
    server.privileges[UID] = ["chat", "readlists", "kick", "ban"]
    adapter = connect(server)
    with pytest.raises(AuthenticationError, match="controlserver"):
        await adapter.restart(RestartMode.HARD)
    assert server.stops == 0
    await adapter.close()


# --- the form of the connection -------------------------------------------------------------


@pytest.mark.parametrize("uid", ["short", "lanpilot test uid 0001", "x" * 65, "abä" * 8])
def test_uids_that_are_refused(uid: str) -> None:
    with pytest.raises(ValidationError):
        VintageStoryConnection(host="192.0.2.1", player_uid=SecretStr(uid))


@pytest.mark.parametrize("name", ["", "two words", "x" * 17, "a/b", "äöü!"])
def test_names_that_are_refused(name: str) -> None:
    with pytest.raises(ValidationError):
        VintageStoryConnection(host="192.0.2.1", player_name=name, player_uid=SecretStr(UID))


def test_the_uid_is_needed() -> None:
    with pytest.raises(ValidationError):
        VintageStoryConnection(host="192.0.2.1")  # type: ignore[call-arg]
