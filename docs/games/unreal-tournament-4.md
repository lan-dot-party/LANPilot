# Unreal Tournament 4

| Game | Adapter | State |
|---|---|---|
| Unreal Tournament 4 (the free pre-alpha, last version 3525360) | `ut4` | implemented, verified against a real server with bots and test clients; not tried with the real game |

Measured on 2027-01-01 with the Linux server as LinuxGSM installs it (XAN-3525360, Unreal Engine 4.15). Players were played by LANPilot's own implementation of the game connection.
Bytes and examples: [../protocols/unreal-tournament-4.md](../protocols/unreal-tournament-4.md).

There is no remote control from outside. The game has one inside ("Rcon"): a player enters a password and then has commands. LANPilot does the same: it joins as a spectator, without the game and
without an account. This works for servers that run with **`-Lan`** only.

## Setting up the server

```
UnrealTournament DM-Outpost23?Game=DM?TimeLimit=15 -port=7777 -Lan
```

- **`-Lan`.** Without it the server wants an Epic account from everybody ("NOTLOGGEDIN", measured), which LANPilot cannot give and does not work around. Epic has switched its services for this game off.
- `UnrealTournament/Saved/Config/LinuxServer/Engine.ini`:

  ```
  [/Script/UnrealTournament.UTGameEngine]
  RconPassword=…

  [/Script/OnlineSubsystemUtils.OnlineBeaconHost]
  ListenPort=7787
  ```

  The second part is only needed for another port than 7787, for example with several servers on one machine.
- **`Game.ini`, strongly recommended:**

  ```
  [/Script/UnrealTournament.UTGameMode]
  bSkipReportingMatchResults=True
  ```

  See the next section. Then choose "The server does not report results" in LANPilot.
- LANPilot takes one of the places for spectators while it is connected (`?MaxSpectators=`, 7 by default), never a player's place. When all are taken it cannot join.
- Ports: UDP 7777 (game), UDP 7787 (beacon, for the status) and UDP 14808 (search in the LAN), and the answers to that search on UDP 14808 of the machine LANPilot runs on. Those are broadcasts: from another network segment, or
  from a container without the host's network, LANPilot does not see the number of places, whether there is a password, and how many of the players are bots. Everything else works.
- The Rcon password crosses the network in clear text. LANPilot sends a wrong one only once.

## A map change after a match can end the server

After every match the server tries to report the result to Epic. The address no longer exists, and it gives up after 30 seconds. **If the map has changed in the meantime, the server process crashes at that moment** (measured: map change
3 seconds after the end, crash 30 seconds after the end; with a change after 32 seconds nothing happens). This is a defect of the game and also happens without LANPilot: when everybody leaves after a match, the server loads the map again by
itself, and crashed.

`bSkipReportingMatchResults=True` prevents it (measured: no report, no crash). Without the setting LANPilot refuses to change the map or reload the level until 33 seconds after the match and says how long to wait. The 30 seconds
were measured on a machine that could not resolve the address; where there is no name server at all it may take longer, which is one more reason for the setting.

## What LANPilot does

| Function | How |
|---|---|
| Status | the game's beacon, without a password and without joining: name, map, rules, players with bots. The LAN search adds the places, the password mark and the number of people |
| LAN scan | LAN search by broadcast; it also tells the beacon's port |
| Map list | the 27 maps that come with the game, once per game type; all were loaded on a real server. The server cannot list its maps |
| Other maps | "Add a map" with the path the server knows it by, e.g. `/Game/Maps/DM-Example`, or `/Game/Maps/DM-Example?Game=TDM` for another type than the usual one of its prefix. LANPilot asks the server whether it has the map |
| Map change | `servertravel <path>?Game=<type>`, seven to nine seconds, four of them a countdown |
| Restart (hard) | the same map again. There is no soft restart |
| Players | the replicated player list: score, ping, bots and spectators marked. Pings come in steps of 4 ms |
| Kick | by name, then checked (two to three seconds) |
| Bots | `SetBotCount` and `KillBots` for the number, `?Difficulty=` with the next map |
| Limits | `?TimeLimit=` and `?GoalScore=` with the next map |
| Message | the function behind the game's `RconMessage`; arrived complete at a test client, umlauts included. How the game shows it has not been seen |
| Console | `RconExec`, without its output: the server throws it away |

Not offered:

- **Ban.** The game bans by account. Players of a LAN server have none, so the ban has no effect (measured).
- **Map rotation.** After a match the players vote.

LANPilot joins when it is needed and leaves 20 seconds after the last use. No message announces it, but it is in the list of spectators.

## Game types

| Name | `?Game=` | Maps | Time limit | Score limit |
|---|---|---|---|---|
| Deathmatch | `DM` | DM- | ✔ (one-minute match seen to its end) | ✔ (match seen to its end) |
| Team Deathmatch | `TDM` | DM- | ✔ | ✔ |
| Duel | `DUEL` | DM- | ✔ | ✔ |
| Showdown | `TEAMSHOWDOWN` | DM- | of a round | rounds |
| Duel Showdown | `SHOWDOWN` | DM- | of a round | rounds |
| Capture the Flag | `CTF` | CTF- | ✔, both halves together | captures |
| Blitz | `FLAGRUN` | FR- | – | – |
| Siege | `FLAGPVE` | FR- | – | – |

Of the types without a remark it was only seen that the server takes the limit, not that a match ends at it. Options stay for the following maps, in every game type, so LANPilot sends the limits of the type it loads, and empty options (which
bring the type's own values back) where it keeps none.

## Facts

- **Bots fill up, but only during a match.** Before it starts, the server fills up to a number of its own (six in Deathmatch), whatever LANPilot sets. `SetBotCount 3` means "the people who are there now, and three". The
  server removes bots one at a time. More bots than `MaxPlayers` are possible (12 on a server for 6).
- **Names:** the server removes spaces from names and replaces names with umlauts by "Player482".
- **A kick hits everybody of that name**, regardless of capitals, and two players can have the same one. LANPilot does not kick then. The word `INVALID` is what the server calls the missing account of every player: kicking somebody of that name would remove
  all, LANPilot included (measured), so LANPilot refuses that, too.
- **A map is looked up by its full path.** With a short name the game searches its disk, and the server stands still for eight seconds.
- A match starts when enough players are ready. `?MaxPlayerWait=5` on the command line starts it after five seconds with two players.
- The game type in the LAN search can be up to a minute old when nobody joins; LANPilot prefers what it has seen on its visits.
- **Console:** LANPilot refuses commands that end the server or change the map. `set` and `startmatch` do nothing on this server.
- In the server's log the only address outside the LAN is `ut-public-service-prod10.ol.epicgames.com`, where it wants to report results; after a crash it also tries `datarouter.ol.epicgames.com`. Neither could be reached.

**Not tried:** the real game (player list, kick, message on a player's screen), teams, custom maps, mods and mutators, servers for Windows, hubs.
