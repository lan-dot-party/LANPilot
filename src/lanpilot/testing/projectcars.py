"""Simulator of a Project CARS server, the way the measured server answered
(docs/games/projectcars.md): the HTTP API, and the Steam query over UDP.

    async with ProjectCarsSimulator(password="secret") as server:
        adapter = ProjectCarsAdapter(ProjectCarsConnection(host="127.0.0.1", port=server.port,
            query_port=server.query_port, password="secret"))

Without players it has no session, and refuses messages and kicks. ``join()`` begins one; no
session was measured, it follows what the API says about itself. Attributes the server does not
know are answered with "ok" and dropped, and the query cuts track names off.
"""

from __future__ import annotations

import asyncio
import struct
from types import TracebackType
from typing import Any, Self, cast

from aiohttp import web

from lanpilot.core.transports.projectcars import basic_auth
from lanpilot.testing.own_rcon import A2S_QUERY

LOOPBACK = "127.0.0.1"
CHALLENGE = b"\x01\x02\x03\x04"
HEADER = b"\xff\xff\xff\xff"
TRACKS = {
    1300627020: "Brands Hatch Indy",
    1988984740: "Brands Hatch GP",
    -103312908: "Willow Springs International Raceway",
    -1230356: "N\xfcrburgring GP",
}


class _Query(asyncio.DatagramProtocol):
    def __init__(self, server: ProjectCarsSimulator) -> None:
        self.server = server

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        # No isinstance(): on Python 3.11 the transport is no DatagramTransport.
        self.transport = cast(asyncio.DatagramTransport, transport)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if data.startswith(A2S_QUERY):
            shown = data[len(A2S_QUERY) :]
            answer = self.server.info()
        elif data[:5] == HEADER + b"V":
            shown, answer = data[5:], self.server.rules()
        else:
            return
        self.transport.sendto(answer if shown == CHALLENGE else HEADER + b"A" + CHALLENGE, addr)


class ProjectCarsSimulator:
    def __init__(
        self,
        *,
        user: str = "lanpilot",
        password: str = "secret",  # noqa: S107 - default of a test double
    ) -> None:
        self.port = 0
        self.query_port = 0
        #: Whether the user is in the group "admin".
        self.admin = True
        self.next = {"TrackId": 1300627020, "Race1Length": 3, "Flags": 656616}
        self.now: dict[str, int | str] = {}
        self.players: list[dict[str, Any]] = []
        self.kicked: list[tuple[int, int]] = []
        self.messages: list[str] = []
        self.requests: list[str] = []
        self.refused = 0
        #: Sent instead of the answer to every request.
        self.garbage: bytes | None = None
        #: Whether changes get lost.
        self.forgetful = False
        self._auth = basic_auth(user, password)
        self._runner: web.AppRunner | None = None
        self._udp: asyncio.DatagramTransport | None = None

    async def __aenter__(self) -> Self:
        app = web.Application()
        app.router.add_get("/api/{path:.+}", self._request)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, LOOPBACK, 0)
        await site.start()
        self.port = self._runner.addresses[0][1]
        self._udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: _Query(self), local_addr=(LOOPBACK, 0)
        )
        self.query_port = self._udp.get_extra_info("sockname")[1]
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if self._udp is not None:
            self._udp.close()
        if self._runner is not None:
            await self._runner.cleanup()

    def join(self, name: str, refid: int, ping: int = 20) -> None:
        if not self.players:
            self.now = {**self.next, "SessionState": "Lobby"}
        self.players.append(
            {"index": len(self.players), "refid": refid, "name": name, "attributes": {"Ping": ping}}
        )

    # --- Steam query -------------------------------------------------------------------------

    def info(self) -> bytes:
        track = TRACKS.get(self.next["TrackId"], "").encode()[:31]
        texts = (b"LAN race", track, b"ProjectCARS", b"Project CARS")
        return (
            HEADER
            + b"I\x11"
            + b"".join(text + b"\0" for text in texts)
            + struct.pack("<HBBB", 0, len(self.players), 16, 0)
            + b"dl\x01\x011.0.1.37\0\x00"
        )

    def rules(self) -> bytes:
        rules = {
            "ControlsSetup": 1,
            "Race1Length": self.next["Race1Length"],
            "SessionFlags": self.next["Flags"],
            "TrackId": self.next["TrackId"],
        }
        pairs = b"".join(f"{name}\0{value}\0".encode() for name, value in rules.items())
        return HEADER + b"E" + struct.pack("<H", len(rules)) + pairs

    # --- HTTP API ----------------------------------------------------------------------------

    async def _request(self, request: web.Request) -> web.Response:
        path, values = request.match_info["path"], dict(request.query)
        self.requests.append(path)
        if self.garbage is not None:
            return web.Response(body=self.garbage)
        if path == "list/tracks":
            rows = [{"id": n, "name": name, "gridsize": 16} for n, name in TRACKS.items()]
            return self._ok({"description": "All known track ids", "list": rows})
        right = request.headers.get("Authorization") == self._auth
        if not right or (path != "session/status" and not self.admin):
            self.refused += 1
            return web.Response(status=401, text="<h1>401 Unauthorized, Oops</h1>")
        match path:
            case "session/status":
                return self._ok(self._status())
            case "session/set_next_attributes":
                if not self.forgetful:
                    self._take(self.next, values)
                return self._ok(None)
            case "session/set_attributes":
                self._take(self.now, values)
                return self._ok(None)
            case "session/send_chat" if self.players and values.get("message"):
                self.messages.append(values["message"])
                return self._ok(None)
            case "session/kick":
                number = int(values["refid"])
                left = [item for item in self.players if item["refid"] != number]
                if len(left) < len(self.players):
                    self.players = left
                    self.kicked.append((number, int(values.get("ban", "0"))))
                    return self._ok(None)
        return web.Response(status=400, text="<h1>400 Bad Request, Oops</h1>")

    @staticmethod
    def _ok(response: dict[str, Any] | None) -> web.Response:
        return web.json_response({"result": "ok"} | ({"response": response} if response else {}))

    @staticmethod
    def _take(into: dict[str, Any], values: dict[str, str]) -> None:
        for name, value in values.items():
            known = name.removeprefix("session_")
            if known in into and value.lstrip("-").isdigit():
                into[known] = int(value)

    def _status(self) -> dict[str, Any]:
        running = bool(self.players)
        empty = {"TrackId": 0, "Race1Length": 0, "Flags": 0, "SessionState": ""}
        return {
            "state": "Running" if running else "Idle",
            "name": "",
            "attributes": self.now if running else empty,
            "members": self.players,
            "participants": [],
        }
