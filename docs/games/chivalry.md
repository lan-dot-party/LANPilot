# Chivalry: Medieval Warfare

| Game | Adapter | State |
|---|---|---|
| Chivalry: Medieval Warfare | `chivalry` | implemented, verified against a real server with bots and a simulated player |

Measured on 2026-12-31 and 2027-01-01 on Linux (dedicated server, engine version 10246), without anybody playing. A small test client that speaks the game's
connection joined as a player for chat, kick and ban. Bytes and examples: [../protocols/unreal3.md](../protocols/unreal3.md#chivalry-rcon).

The server has a remote console of its own that hardly any guide mentions. In `PCServer-UDKGame.ini`:

```ini
[Engine.AccessControl]
AdminPassword=<password>

[AOC.AOCRCon]
RConPort=27960
```

- **It is always on, and the password is the admin password.** The setting `RConPassword` in the server's files does nothing. With an empty
  `AdminPassword`, which is how the server comes, **anybody who can reach TCP port 27960 can log in**. Set one.
- The password travels as a hash with a fresh challenge; everything else is in clear text.
- **One connection at a time.** LANPilot connects for every call and leaves again, so other tools get their turn. If one of them stays connected, LANPilot
  says so.
- **Status:** from the Steam query, or in LAN mode (`?bIsLanMatch=true`) from the LAN beacon, which LANPilot only hears in the same network segment. The
  console cannot tell the running map: it goes on naming the one the server started with. The number of players leaves out bots. The query says "no
  password" although the server has one, so LANPilot shows nothing about it.
- **Maps:** the console names those of the rotation. The other maps that come with the game are in LANPilot's
  [catalogue](../../src/lanpilot/catalog/unreal.toml), 123 in all; each was loaded once, in 9 to 12 seconds. The game type is part of the name
  (`AOCTO-…`: Team Objective). If the server does not have a map, it loads the next one of its rotation instead.
- The server ended once in about 150 changes, at a reload of `AOCLTS-Moor_p`; four more reloads of that map worked.
- **Restart** loads the running map again.
- **Players:** names only; ping, score and team are not part of what a login tells. Bots, and the peasants of some maps, have the id 0 and cannot be removed.
- **Kick:** the server only asks the player's game to leave. LANPilot waits up to six seconds for the server to report it and says so if it does not. With
  the test client the player left when it obeyed and stayed when it did not; how quickly the real game leaves was not tried. The player sees the reason.
- **Ban** by Steam ID and address, permanent, saved by the server as `Bans=` in `[AOC.AOCAccessControl]`. The banned client was refused when it came back, as was
  another one from the same address. The console has a command to lift a ban, but LANPilot has no page for that: remove the line while the server is stopped.
- **On Linux the server works with a copy of its configuration**, in `~/.local/share/TornBanner/Chivalry/UDKGame/Config/`. The bans are only there. When the
  file in the server's own folder is changed, the copy is made anew, **and the bans are gone** (measured). Copy the `Bans=` lines over if you need them.
- **Message to everyone:** the server splits a message after 50 characters, in a loop that finds no end without a space; such a message was lost. LANPilot
  splits it itself.
- **Map rotation:** the `Maplist=` lines of `[AOC.AOCGame]`. The console can read them but not change them, so LANPilot offers the finished file. The server
  does not tell which map comes next. Players can vote for another one.
- **Bots** are not offered. `?NumPlay=4` behind a map's name brings four, but the server adds the first number it got to every later address, and that
  one counts: the number cannot be changed again until the server is restarted.
- **No console page and no limits:** the protocol has nine commands and no free text, and a limit could be set but never read.
- **LAN scan:** the Steam query as a broadcast to UDP 27015, 27016 and 7779 (LinuxGSM), and the LAN beacon on UDP 14001.
- **In LAN mode** the server is on no public list. In seven minutes of recording it held two TCP connections to port 80, as other games with Steam do, and sent no
  UDP to the internet.
- **Memory:** 0.2 GB when empty, 1.3 GB on disk.

`ChivalrySimulator` in [`testing/chivalry.py`](../../src/lanpilot/testing/chivalry.py) answers like the measured server.
