"""Luanti against the simulator (docs/games/survival.md)."""

from __future__ import annotations

import asyncio
import random
import secrets
import struct
from collections.abc import AsyncIterator
from ipaddress import IPv4Network

import pytest
from pydantic import SecretStr, ValidationError

from lanpilot.core.adapters import (
    AuthenticationError,
    CommandRejectedError,
    Player,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
)
from lanpilot.core.transports import luanti as transport
from lanpilot.core.transports.luanti import (
    KNOCK,
    Link,
    LuantiServer,
    SrpClient,
    datagram,
    peer_given,
    plain,
    verifier,
)
from lanpilot.games.survival import luanti
from lanpilot.games.survival.luanti import LuantiAdapter, LuantiConnection
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.luanti import LuantiSimulator

PASSWORD = "correct horse"
# What a real server answered when a test client knocked and logged in. The secret number of the
# client was this one; the server accepted the proof.
GIVEN = bytes.fromhex("4f45740300010003ffdc00019146")
CHOSEN = 0x1234567890ABCDEF1234567890ABCDEF1234567890ABCDEF1234567890ABCDEF
SALT = bytes.fromhex("4d5017b128e60202c00ec7e9b756080f")
VERIFIER = bytes.fromhex(
    "a759990cc382ffcb8f7844d13a56b5df0eb1432d7a3dd45db9591df1b076708d3b099d119d76d566747637bb"
    "7dfb915e55d384f25f2f307a6d6d40f72756e07d1aa4df3a76ff88868fe947f6bb78b2c6fd8f87704bf95441"
    "985f86b738251c39db743ddd29d2bb9c7281b9d582103d5c24174d9fe4363f3c71c0524d179f85a41179b6a1"
    "50666fe8ced169f4a51d962f17c0abe51277d4a1fec22174012bac412901773bc2569c081673597fae359b24"
    "51650575da6d917577680040442656bcde64c7a3970180b15323ebf2f97934267ab47f0fee0a622e99033b50"
    "85b9de35b7d7ea48bd58c5b92f76445a5a4b55b7b9eeb78f50cefa2afe99269f032374c1"
)
CHALLENGE = bytes.fromhex(
    "1b64a92c5348829a781ec5fa32ddaaaf0d16752ba04679e22b65443cffc9b92b98ffef922e4aeae3eed65d6a"
    "3e881eaec85379cdd9a15d19387a8038a5163bc7686391fb4c81c570b6101871ac35ccf971da0cfe7913143a"
    "f436ce2d19200a6ad1010bf1d9afc14dc1337bda8a23dd7bf93cf1cd5d46dff45f489036b5ec088bb5329a81"
    "ee8cc1428bf493e8ba6cf54308ef5828a097b311732f5dc5c75c7b73a677d40a7a754033a8729b2c015be1c4"
    "ca50270472af1e2cefe0932d8690eb19df68163db5c341e89f9a831cc801ee32dc3cfd6447e21d09f3f5ad97"
    "1310dbf56d1d37012416a0393e87921a4ddbc89ae450b191a873ede9baba291c9d71b8f2"
)
PROOF = "df51c9fc4c71b4f87272a39b2f73537b2c3841d2e5d6b5c935e224e976a90181"


def connect(
    server: LuantiSimulator,
    name: str = "lanpilot",
    password: str = PASSWORD,
    *,
    restarts: bool = True,
) -> LuantiAdapter:
    adapter = LuantiAdapter(
        LuantiConnection(
            host="127.0.0.1",
            port=server.port,
            player_name=name,
            password=SecretStr(password),
            restarts_itself=restarts,
        )
    )
    adapter._server._seconds = 0.4
    return adapter


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transport, "RESEND_SECONDS", 0.05)
    monkeypatch.setattr(transport, "TICK_SECONDS", 0.02)
    monkeypatch.setattr(transport, "PAUSE_SECONDS", 0.05)
    monkeypatch.setattr(transport, "AGAIN_SECONDS", 0.05)
    monkeypatch.setattr(luanti, "KICK_SECONDS", 0.2)


@pytest.fixture
async def server() -> AsyncIterator[LuantiSimulator]:
    async with LuantiSimulator() as simulator:
        yield simulator


async def test_contract(server: LuantiSimulator) -> None:
    server.enter("ben")
    server.news = ["<ben> # Server: version: 1 | game: x | uptime: 1", "*** ben is here"]
    adapter = connect(server)
    await check_adapter(adapter)
    await adapter.close()
    assert server.stops == 1


# --- bytes ----------------------------------------------------------------------------------


def test_knocking_as_measured() -> None:
    assert KNOCK.hex() == "4f45740300000003ffdc0002"
    assert peer_given(GIVEN) == 0x9146
    for end in range(len(GIVEN)):
        assert peer_given(GIVEN[:end]) is None
    assert peer_given(b"\x00" + GIVEN[1:]) is None
    assert peer_given(bytes.fromhex("4f4574030001000000ffdc")) is None


def test_login_as_measured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(secrets, "randbits", lambda bits: CHOSEN)
    # The server made this salt and verifier when the name was new ...
    assert verifier("Vector_1", "testtest", SALT) == VERIFIER
    login = SrpClient("Vector_1", "testtest")
    assert login.first.hex().startswith("a90641f549f4d15a32a9cec052ac65f3")
    # ... and accepted this proof.
    assert login.answer(SALT, CHALLENGE).hex() == PROOF
    assert SrpClient("Vector_1", "other").answer(SALT, CHALLENGE).hex() != PROOF


@pytest.mark.parametrize(
    "challenge", [b"", b"\x00", transport.long(transport.PRIME), b"\xff" * 300]
)
def test_a_challenge_that_gives_the_password_away(challenge: bytes) -> None:
    with pytest.raises(ProtocolError):
        SrpClient("ben", "secret").answer(SALT, challenge)


def test_texts_without_marks() -> None:
    assert plain("\x1b(T@__builtin)Kicked \x1bFben\x1bE.\x1bE") == "Kicked ben."
    assert plain("\x1b(c@#00ffff)/kick\x1b(c@#fff) x") == "/kick x"
    assert plain("a\x1b") == "a\x1b"


# --- reliable packets -----------------------------------------------------------------------


class Ear:
    """A link whose other side is the test."""

    def __init__(self) -> None:
        self.heard: list[tuple[int, bytes]] = []
        self.sent: list[bytes] = []
        self.ended = 0
        self.link = Link(lambda number, body: self.heard.append((number, body)), self.end)
        self.link.start(self.sent.append)
        self.link.feed(GIVEN)
        self.heard.clear()
        self.sent.clear()

    def end(self) -> None:
        self.ended += 1

    def reliable(self, number: int, body: bytes, channel: int = 0) -> None:
        head = struct.pack(">BH", transport.RELIABLE, number % 65536)
        self.link.feed(datagram(transport.SERVER, channel, head + body))

    def said(self, number: int, text: bytes, channel: int = 0) -> None:
        self.reliable(number, b"\x01" + struct.pack(">H", transport.SAID) + text, channel)

    def pieces(self, first: int, message: int, body: bytes, size: int) -> None:
        data = struct.pack(">H", message) + body
        parts = [data[at : at + size] for at in range(0, len(data), size)]
        for index, part in enumerate(parts):
            self.reliable(first + index, struct.pack(">BHHH", 2, 7, len(parts), index) + part)


async def test_order_and_repetition() -> None:
    ear = Ear()
    assert ear.link.peer == 0x9146
    ear.said(65503, b"c")
    ear.said(65502, b"b")
    assert ear.heard == []
    ear.said(65501, b"a")
    ear.said(65502, b"b")  # its acknowledgement was lost
    assert [body for _, body in ear.heard] == [b"a", b"b", b"c"]
    assert len(ear.sent) == 4
    assert ear.sent[0] == datagram(0x9146, 0, bytes((0, 0)) + struct.pack(">H", 65503))
    # Another channel counts for itself, and numbers begin again after the last one.
    for number in range(65500, 65540):
        ear.said(number, b"x", 1)
    assert len(ear.heard) == 43
    ear.link.end()


async def test_messages_in_pieces() -> None:
    ear = Ear()
    ear.pieces(65501, transport.SAID, b"z" * 2000, 500)
    assert ear.heard == [(transport.SAID, b"z" * 2000)]
    ear.pieces(65506, 0x3A, b"z" * 2000, 500)  # nobody reads it
    assert len(ear.heard) == 1
    # A piece of something else in between ends the message.
    ear.reliable(65511, struct.pack(">BHHH", 2, 8, 3, 0) + struct.pack(">H", transport.SAID))
    ear.reliable(65512, struct.pack(">BHHH", 2, 9, 3, 1) + b"abc")
    ear.reliable(65513, struct.pack(">BHHH", 2, 8, 3, 2) + b"abc")
    assert len(ear.heard) == 1
    ear.link.end()


async def test_a_message_without_an_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transport, "MAX_MESSAGE_BYTES", 1000)
    monkeypatch.setattr(transport, "MAX_WAITING", 3)
    ear = Ear()
    ear.pieces(65501, transport.SAID, b"z" * 2000, 500)
    assert ear.heard == []
    for number in range(65510, 65520):  # one is missing, and more and more arrive
        ear.said(number, b"x")
    assert len(ear.link._channels[0].waiting) == 3
    ear.link.end()


async def test_rubbish_is_ignored() -> None:
    ear = Ear()
    chance = random.Random(1)  # noqa: S311
    for length in range(60):
        body = bytes(chance.randrange(256) for _ in range(length))
        ear.link.feed(body)
        for kind in range(3):
            ear.link.feed(datagram(transport.SERVER, kind, bytes((kind,)) + body[:1]))
        ear.link.feed(datagram(transport.SERVER, 9, body))
        ear.link.feed(datagram(77, 0, b"\x00\x03"))  # a goodbye, but not from the server
    assert (ear.ended, ear.heard) == (0, [])
    ear.link.feed(datagram(transport.SERVER, 0, b"\x00\x03"))
    assert ear.ended == 1


async def test_a_silent_server(monkeypatch: pytest.MonkeyPatch) -> None:
    ear = Ear()
    monkeypatch.setattr(transport, "SILENT_SECONDS", 0.05)
    await asyncio.sleep(0.15)
    assert ear.ended == 1


async def test_messages_that_make_no_sense() -> None:
    visit = transport._Visit(("192.0.2.1", 1, "a", "b"))
    chance = random.Random(2)  # noqa: S311
    for message in transport.WANTED:
        for length in range(40):
            visit._receive(message, bytes(chance.randrange(256) for _ in range(length)))
    assert len(visit.players) <= transport.MAX_PLAYERS


# --- joining --------------------------------------------------------------------------------


async def test_scan(server: LuantiSimulator, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(luanti, "GAME_PORT", server.port)
    [found] = await LuantiAdapter.discover([IPv4Network("127.0.0.1/32")], 0.1)
    assert (found.host, found.port, found.name) == ("127.0.0.1", server.port, None)
    assert server.joins == 0


async def test_lanpilot_stays(server: LuantiSimulator) -> None:
    adapter = connect(server)
    server.enter("ben")
    for _ in range(5):
        status = await adapter.query()
        assert [player.id for player in await adapter.list_players()] == ["ben"]
    assert (status.name, status.players, status.max_players) == ("LAN world", 1, 3)
    assert status.details == {"Version": "5.18.0", "Game": "Minetest Game"}
    server.leave("ben")
    server.enter("eve")
    assert [player.id for player in await adapter.list_players()] == ["eve"]
    assert server.joins == 1
    # What is asked with chat lines is not asked every time.
    assert server.commands == ["/status", "/set max_users", "/set server_name"]
    await adapter.close()
    await asyncio.sleep(0.05)
    assert server.names() == ["eve"]


async def test_the_first_visit_sets_the_password(server: LuantiSimulator) -> None:
    adapter = connect(server)
    await adapter.list_maps()
    assert server.logins == 0
    await adapter.close()
    await asyncio.sleep(0.05)
    again = connect(server)
    await again.list_maps()
    assert server.logins == 1
    await again.close()


async def test_a_wrong_password_is_tried_once(server: LuantiSimulator) -> None:
    first = connect(server)
    await first.query()
    await first.close()
    await asyncio.sleep(0.05)
    adapter = connect(server, password="wrong")
    for _ in range(3):
        with pytest.raises(AuthenticationError, match="password"):
            await adapter.query()
    assert server.logins == 1
    assert server.names() == []


async def test_missing_privileges(server: LuantiSimulator) -> None:
    adapter = connect(server, "ben")
    status = await adapter.query()  # the answers to /set are missing
    assert (status.name, status.max_players) == ("Luanti", 0)
    with pytest.raises(AuthenticationError, match="server, kick"):
        await adapter.list_maps()
    with pytest.raises(AuthenticationError):
        await adapter.restart(RestartMode.HARD)
    assert server.stops == 0
    await adapter.close()


async def test_a_full_server(server: LuantiSimulator) -> None:
    for name in ("a", "b", "c", "d"):
        server.enter(name)
    with pytest.raises(CommandRejectedError, match="full"):
        await connect(server, "ben").query()
    adapter = connect(server)
    assert (await adapter.query()).players == 4
    await adapter.close()


@pytest.mark.parametrize(
    ("reason", "text", "expected"),
    [
        (transport.ALREADY_THERE, "", "under LANPilot's name"),
        (transport.OWN_TEXT, "Your IP is banned.\n\x1b(c@red)x", "Your IP is banned"),
        (1, "", "reason 1"),
    ],
)
async def test_turned_away(server: LuantiSimulator, reason: int, text: str, expected: str) -> None:
    server.turned_away = (reason, text)
    with pytest.raises(CommandRejectedError, match=expected):
        await connect(server).query()
    server.turned_away = (transport.WRONG_VERSION, "")
    with pytest.raises(ProtocolError):
        await connect(server).query()


async def test_a_login_lanpilot_does_not_know(server: LuantiSimulator) -> None:
    server.ways = transport.OLD_PASSWORD
    with pytest.raises(ProtocolError):
        await connect(server).query()


async def test_nobody_there(server: LuantiSimulator) -> None:
    adapter = connect(server)
    await server.__aexit__(None, None, None)
    with pytest.raises(ServerUnreachableError, match="Nothing answers"):
        await adapter.query()


@pytest.mark.parametrize("name", ["", "two words", "ä", "x" * 21, "a\n", "Singleplayer", "a/b"])
def test_names_that_are_refused(name: str) -> None:
    with pytest.raises(ValidationError):
        LuantiConnection(host="192.0.2.1", player_name=name, password=SecretStr("x"))


def test_a_password_is_needed() -> None:
    with pytest.raises(ValidationError):
        LuantiConnection(host="192.0.2.1", password=SecretStr(""))


async def test_lost_packets(server: LuantiSimulator) -> None:
    chance = random.Random(3)  # noqa: S311
    server.lost = lambda: chance.random() < 0.2
    adapter = connect(server)
    adapter._server._seconds = adapter._server._join_seconds = 5.0
    server.enter("ben")
    assert (await adapter.query()).players == 1
    await adapter.kick((await adapter.list_players())[0])
    assert server.kicked == [("ben", "")]
    assert server.joins == 1
    server.lost = lambda: False
    await adapter.close()


# --- leaving and coming back ----------------------------------------------------------------


async def test_restart(server: LuantiSimulator) -> None:
    adapter = connect(server)
    await adapter.restart(RestartMode.HARD)
    assert server.stops == 1
    assert (await adapter.query()).players == 0
    assert server.joins == 2
    await adapter.close()
    careful = connect(server, restarts=False)
    with pytest.raises(CommandRejectedError):
        await careful.restart(RestartMode.HARD)
    assert server.stops == 1


async def test_a_server_that_was_killed(server: LuantiSimulator) -> None:
    adapter = connect(server)
    await adapter.query()
    server.forget()
    server.visitors.clear()
    await adapter.query()
    assert server.joins == 2
    await adapter.close()


async def test_a_second_connection_shares_the_visit(server: LuantiSimulator) -> None:
    adapter, test = connect(server), connect(server)
    await adapter.query()
    server.enter("ben")
    answers = await asyncio.gather(
        *(item.console(f"set a{n}") for n, item in enumerate((adapter, test) * 3))
    )
    assert answers == [f"a{n} = <not set>" for n in range(6)]
    assert (await test.query()).players == 1
    await test.close()
    assert (await adapter.query()).players == 1
    assert server.joins == 1
    # Another password is not believed because the right one is already there.
    wrong = connect(server, password="wrong")
    with pytest.raises(CommandRejectedError, match="under LANPilot's name"):
        await wrong.query()
    # The one who shared goes on alone when the other one has left.
    another = connect(server)
    await another.query()
    await adapter.close()
    await asyncio.sleep(0.05)
    assert (await another.query()).players == 1
    assert server.joins == 2
    await another.close()
    assert transport._VISITS == {}


async def test_a_busy_server_is_not_left(server: LuantiSimulator) -> None:
    adapter = connect(server)
    await adapter.query()
    [visitor] = server.visitors.values()
    answer, visitor.receive = visitor.receive, lambda message, body: None  # type: ignore[method-assign]
    visitor.link._receive = visitor.receive
    with pytest.raises(ServerUnreachableError):
        await adapter.query()
    visitor.link._receive = answer
    await adapter.query()
    assert server.joins == 1
    await adapter.close()


async def test_coming_back_too_soon(
    server: LuantiSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    joined, tries = server.joined, 0

    def slow(visitor: object) -> None:
        nonlocal tries
        tries += 1
        if tries == 1:  # the last visit has not quite ended yet
            visitor.link.goodbye()  # type: ignore[attr-defined]
        else:
            joined(visitor)  # type: ignore[arg-type]

    monkeypatch.setattr(server, "joined", slow)
    adapter = connect(server)
    await adapter.query()
    assert (tries, server.joins) == (2, 1)
    await adapter.close()


# --- commands -------------------------------------------------------------------------------


async def test_kick(server: LuantiSimulator) -> None:
    adapter = connect(server)
    server.enter("ben")
    server.enter("ben_2")
    [ben, other] = await adapter.list_players()
    await adapter.kick(ben, 'be "nice"\n/shutdown')
    assert server.kicked == [("ben", 'be "nice" /shutdown')]
    with pytest.raises(CommandRejectedError, match="ben"):
        await adapter.kick(ben)
    for name in ("lanpilot", "ben_2 x", "", "nobody"):  # not itself, and nobody else instead
        with pytest.raises(CommandRejectedError):
            await adapter.kick(Player(id=name, name=name))
    server.keeps_players = True
    with pytest.raises(CommandRejectedError, match="Failed to kick"):
        await adapter.kick(other)
    assert len(server.kicked) == 1
    await adapter.close()


async def test_a_message_is_never_a_command(server: LuantiSimulator) -> None:
    adapter = connect(server)
    await adapter.say(" /shutdown ")
    await adapter.say("hello")
    await adapter.say("  ")
    assert server.said == ['"/shutdown"', "hello"]
    assert server.stops == 0
    await adapter.close()


async def test_console(server: LuantiSimulator) -> None:
    adapter = connect(server)
    assert await adapter.console("set max_users 9") == "max_users = 9"
    assert (await adapter.query()).max_players == 8
    assert await adapter.console(" / nosuch x") == "-!- Invalid command: nosuch"
    assert (await adapter.console("/help")).startswith("Available commands:")  # no window
    assert await adapter.console("shutdown -1") == ""
    ends = ("shutdown", "/shutdown 0", "/ shutdown -1 -r", "shutdown -1 5", "shutdown 9 x", "/stop")
    for command in ends:
        with pytest.raises(CommandRejectedError):
            await adapter.console(command)
    for command in ("a\nb", "x" * 500):
        with pytest.raises(CommandRejectedError):
            await adapter.console(command)
    assert server.stops == 0
    await adapter.close()


async def test_commands_of_the_server(server: LuantiSimulator) -> None:
    adapter = connect(server)
    commands = {item.name: item for item in (await adapter.list_commands()).commands}
    assert commands["kick"].arguments == "<name> [<reason>]"
    assert commands["help"].description == "Get help for commands: all or one"
    assert commands["days"].arguments == ""
    assert (commands["me"].arguments, commands["me"].description) == ("<action>", "")
    await adapter.close()


async def test_too_many_lines(server: LuantiSimulator) -> None:
    server.allowance, server.per_second = 2.0, 20.0
    adapter = connect(server)
    for _ in range(4):
        assert await adapter.console("set max_users") == "max_users = 4"
    assert server.refused > 0
    server.per_second = 0.0
    for visitor in server.visitors.values():
        visitor.allowance = 0.0
    with pytest.raises(CommandRejectedError, match="no more chat lines"):
        await adapter.console("status")
    # The status shows what it knows and does not need chat.
    assert (await adapter.query()).players == 0
    await adapter.close()


async def test_a_mod_changes_the_answers(server: LuantiSimulator) -> None:
    server.status_line = "Welcome!"
    adapter = connect(server)
    await adapter.list_maps()
    server.settings["max_users"] = "many"
    status = await adapter.query()
    assert (status.name, status.max_players, status.details) == ("LAN world", 0, {})
    await adapter.close()


async def test_what_others_say_in_between(server: LuantiSimulator) -> None:
    connection = LuantiServer("127.0.0.1", server.port, "lanpilot", PASSWORD)
    await connection.players()
    server.everybody("<ben> before")
    answer = await connection.say("/set max_users")
    assert answer == ["max_users = 4"]
    await connection.close()
