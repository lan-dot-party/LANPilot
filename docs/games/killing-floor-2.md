# Killing Floor 2

| Game | Adapter | State |
|---|---|---|
| Killing Floor 2 | `kf2` | implemented, verified against a real server with a simulated player |

Measured on 2026-12-31 and 2027-01-01 on Linux (web server build 10897, server version 1150), without anybody playing. A small test client that speaks the
game's connection joined as a player for the list of players, chat, kick and ban. Bytes and pages:
[../protocols/unreal3.md](../protocols/unreal3.md#killing-floor-2-webadmin).

LANPilot uses the game's WebAdmin, a descendant of the one of [Unreal Tournament 3](unreal-tournament.md). It is off at first. Stop the server and set:

```ini
; KFWeb.ini
[IpDrv.WebServer]
bEnabled=true
ListenPort=8080

; PCServer-KFGame.ini, on Linux LinuxServer-KFGame.ini
[Engine.AccessControl]
AdminPassword=<password>
```

- The user is `Admin`. The password travels in clear text with every request. `bHttpAuth` in `KFWebAdmin.ini` can stay `false`: the server
  accepts the credentials in the request either way.
- **Status:** server name, map, game type, players, wave and difficulty from the page "Server Info". An empty server computes five times a second and
  needs two rounds for a page, so every request takes about 0.4 seconds.
- **Maps** per game type, with the titles the server has in its own language (`LANG` of the process on Linux). The server lists every map for every
  game type. All 43 were loaded once as Survival and once as Objective: all but `KF-Default`, which LANPilot leaves out, came up, in about 12 seconds. The
  other three game types were tried with four maps each.
- **Change and restart** keep the options and mutators of the running address. The WebAdmin is away for about six seconds while a map loads.
- **Players** with ping and kills; the kills are left out for names that are there twice.
- **Kick:** the server only asks the player's game to leave. LANPilot looks for up to six seconds whether the player is gone and says so if not. With the
  test client the player left when it obeyed and stayed when it did not; how quickly the real game leaves was not tried.
- **Ban** by the player's Steam ID, permanent, saved by the server. The banned client was refused when it came back. Lift it in the WebAdmin under
  "Access Policy", "Banned IDs". A player without an account cannot be banned.
- The game's code marks a server as "exiled" once somebody was removed over the WebAdmin. What the public server list makes of that was not tried.
- **Message to everyone** over the chat page; umlauts and characters such as `|`, `;`, `<` arrive as they are.
- **Map rotation:** LANPilot writes the active map cycle ("Settings", "Map Cycles"), which the server saves in its own file.
  - The server takes the entry behind the one it chose last; as long as it has not chosen any since it was started, the one behind the running map. LANPilot
    shows that map as the next one. Changing the map by hand does not move the place in the list.
  - **Players vote** at the end of a match, and their choice wins. `bDisableMapVote=true` in `[KFGame.KFGameInfo]` switches that off.
  - *Not seen on a server, only read in the game's scripts:* what happens at the end of a match. No match could be played without real players.
  - A cycle whose form is longer than 4096 characters is ignored without a message. LANPilot refuses such a list, from about 220 maps on.
- **Console:** `say`, `set`, `obj` and some others are forbidden by the game's own configuration (`denyConsoleCommands`). `getall` shows passwords
  to administrators. `exit` ends the server. `confighash` got no answer within 15 seconds.
- **No limits and no bots:** a match has waves, not a time limit, and the game has no bots.
- **LAN scan:** the Steam query as a broadcast to UDP 27015 and 27016. The WebAdmin's port is not in the answer; the form has the default. A server in LAN mode
  (`?bIsLanMatch=true`) does not answer it, and its LAN beacon stayed silent to every variant tried. Enter such a server by hand. The public server was asked directly, not
  by a scan.
- **In LAN mode** the server is on no public list. At its start it asks the maker's service (PlayFab) for data once; afterwards nothing left the network in
  seven minutes of recording. Without LAN mode it reports there and to Steam.
- **Memory:** about 0.5 GB when empty, 30 GB on disk.

`KF2Simulator` in [`testing/killingfloor2.py`](../../src/lanpilot/testing/killingfloor2.py) answers like the measured server.
