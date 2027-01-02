# Unreal Engine 4 and 5: Insurgency: Sandstorm, Operation: Harsh Doorstop, MORDHAU, Pavlov VR, Squad, Squad 44

| Game | Adapter | State |
|---|---|---|
| Insurgency: Sandstorm | `sandstorm` | implemented, verified against a real server without players |
| Operation: Harsh Doorstop | `harshdoorstop` | implemented, verified against a real server with bots |
| MORDHAU | `mordhau` | implemented, verified against a real server with bots |
| Pavlov VR | `pavlov` | implemented, verified against a real server without players |
| Squad | `squad` | implemented, verified against a real server without players |
| Squad 44 (Post Scriptum) | `squad44` | implemented; the map change could not be tried, it needs a player |

Measured on 2026-12-31 on Linux: Sandstorm 1.1.0.0 (build 374269), Harsh Doorstop 1.0.0.0 (build 91), MORDHAU Release 26 (revision 25635), Squad
10.7.1, Squad 44 2.6.1, Pavlov VR 1.0.33 (Unreal Engine 5.1). Bytes and examples:
[../protocols/unreal4.md](../protocols/unreal4.md).

**Not tried: everything that needs a person on the server.** Kick was tried on bots (Harsh Doorstop), ban and the message to
everyone only as commands. How Sandstorm lists people comes from the documentation of another tool, how MORDHAU, Squad
and Squad 44 do it from the servers' programs.

## What they have in common

- **Status** from the Steam query (UDP), without a password; not on Squad and Pavlov VR, which have none. Which scenario runs, or which map by its name for commands, only the
  console tells. If the console does not answer, LANPilot shows the rest and tries again after a minute.
- **A map change takes 5 to 20 seconds** on a slow machine, in which the servers refuse or ignore another one. On Sandstorm and Harsh
  Doorstop LANPilot then says that the server is loading a map.
- **Everything that begins with `quit` or `exit` ends the server**, `quit_x` too (Sandstorm, measured). LANPilot refuses such lines
  in the console, as well as MORDHAU's `shutdown` and Squad's `AdminKillServer`.
- The password travels in clear text, and RCON has full power over the server.
- No limits, and no map rotation on Sandstorm and Harsh Doorstop: both follow files on the server (`MapCycle.txt`, `MapCycle.cfg`), which RCON does not show.

## Insurgency: Sandstorm

Start parameters: `-Rcon -RconPassword=<password> -RconListenPort=27015`, and `-QueryPort=27131`.

- **The third wrong password bans the address for 30 minutes**, the right password included. The server then closes every connection
  at once and LANPilot says "The RCON connection was closed by the server". A restart of the server lifts the ban.
  LANPilot sends a refused password only once.
- **Every connection costs the server a thread that never ends** (10 connections, 10 threads more). LANPilot keeps one
  connection open while it can.
- **Maps are scenarios**: a level with a game type and often a side ("Push (Security)") or a part of the level ("Firefight (East)"). LANPilot
  reads all of them from the server, 265 on a new one, mods included, and shows 20 levels with their game types. The names are the
  ones in the game: `Town` is Hideout, `Oilfield` is Refinery. The shooting range, the tutorial and a leftover of the makers are left out,
  and `Scneario_Citadel_TDM_Small` (sic), which crashed the server both times it was loaded. Every other level and game type was loaded once.
- **Restart the match** is `restartround` without swapping the sides. On the empty server no effect could be seen.
- **Kick and ban** by the id of the player's platform, with a reason. A ban is for good; lift it with `unban <id>` in the console, `listbans`
  shows them.
- The computer's soldiers are not in the player list.
- **Bots and limits** are properties of the game type (`listgamemodeproperties Bot`, `gamemodeproperty RoundTime 600`) and last
  until the scenario ends. Without people no match starts, so their effect could not be measured; LANPilot leaves them to the console.
  `listgamemodeproperties` without a filter also shows the password for joining.
- The server reports its name and public address to its maker's service, also with `?bIsLanMatch=1`. Give it a password for joining: that one goes
  into the map's address, `Farmhouse?Scenario=…?password=<password>`.
- **LAN scan:** the Steam query as a broadcast to UDP 27131. The test server was found.

## Operation: Harsh Doorstop

Start parameters: `-EnableRCON -RCONPort=7779 -RCONPassword=<password>`, and `-QueryPort=27005`.

- **An empty server sleeps** and removes its bots. As long as LANPilot keeps **bots**, it switches that off
  (`net.AllowServerHibernation 0`), and the bots play on their own. With 0 bots the server may sleep again. Bots stay over a
  map change. Their skill cannot be set.
- **At most five connections**, two in LinuxGSM's configuration (`MaxActiveConnections`). Commands wait for the next
  frame, which takes a second on a server that sleeps.
- **The server cannot list its maps.** LANPilot offers the 39 that come with the game; each was loaded once. Meuse-Argonne,
  which has no title in the game, is left out. A map from the workshop shows up in the list while it is played and the list is read again; change
  to others with `servertravel <map>` in the console.
- A map name the server does not have blocks it for seven seconds.
- **Kick and ban** by the number in the list, with a reason. Bots can only be kicked.
- **Password for joining**: `Password=` under `[/Script/DonkehFramework.DFGameSession]` and `[/Script/HDMain.HDGameSession]` in `Game.ini`. As a
  start parameter it did nothing. The Steam query calls the server open for a while even so, so LANPilot shows nothing about it.
- **LAN mode**: with `?bIsLanMatch=1` behind the map the server answers no Steam query. LANPilot then reads everything over RCON, and the LAN scan
  does not find the server.
- The server crashed once in about 60 map changes, on a machine with little memory left.
- **LAN scan:** the Steam query as a broadcast to UDP 27005. The test server was found.

## MORDHAU

`Mordhau/Saved/Config/LinuxServer/Game.ini`, **while the server is stopped** (it writes the file again when it ends), under
`[/Script/Mordhau.MordhauGameSession]`:

```
RconPassword=<password>
RconPort=27016
```

- **Status:** the Steam query on UDP 27015 (`-QueryPort`) answers only with `bAdvertiseServerViaSteam=True`. Without it LANPilot reads everything over RCON
  and does not know the highest number of players. The query begins up to a minute after the start.
- **Maps are files with the game type in front**: `TDM_Grad`, `FFA_Grad`. LANPilot has a table of 151 that come with the server; each was loaded once.
  Others show up when they stand in the rotation.
- **Console and Steam query tell titles only**, some of them in German ("Berggipfel" for Mountain Peak), also with `-culture=en` and on an English
  system. LANPilot knows those and the titles of maps it has loaded itself. Without the file's name it cannot restart the map and says so.
- **Bots** leave with every map change; LANPilot sends as many again. Their skill cannot be set.
- **Map rotation:** the list `MapRotation=` in Game.ini, which LANPilot changes for good (the server saves it when it ends). **The order does not count:** at the
  end of a match the server offers some maps of the list for a vote, or takes one of them itself. Measured with bots only.
- **Kick and ban** by the PlayFab id, with a reason. A ban is for good; lift it with `unban <id>` in the console, `banlist` shows them.
- **A map change takes 4 to 20 seconds**, 30 on a busy machine, in which RCON is silent. A map the server does not have blocks it for four.
- The server talks to PlayFab, a service for games, also with `bAdvertiseServerViaSteam=False`. Give it a `ServerPassword`.
- **LAN scan:** the Steam query as a broadcast to UDP 27015. The test server was found that way, with `bAdvertiseServerViaSteam=True`.

## Pavlov VR

`Pavlov/Saved/Config/RconSettings.txt`, a file that has to be made, then restart the server:

```
Password=<password>
Port=9100
```

- There is **no Steam query**; LANPilot reads everything over the console, and the LAN scan does not find the server.
- **Maps:** the console only names those of the rotation. LANPilot adds the 28 that come with the server, by day with twelve game types and by night with the
  three they are made for. All of them were loaded once. Maps from mod.io (`UGC…`) appear after they have been put into `Game.ini` and the
  map list was read again.
- **A map change can get lost.** The server says "true" to everything, also while it loads a map and forgets the new one. LANPilot looks for up to eleven seconds whether the
  map changes, and says so if not. An unknown map would end in Datacenter.
- **Map rotation:** the server writes every change into `Game.ini` itself. It counts its place in the list by number: a change by hand does not move it, and a
  new list goes on at the same place. So LANPilot cannot say what comes next.
- **Restart** loads the same map with the same game type again.
- **Kick and ban** by the player's id, without a reason. Lift a ban with `Unban <id>` in the console.
- **Bots** play, but the server neither lists nor counts them, so LANPilot has no control for them. In the console: `SetBotsEnabled true` fills the server up to its
  limit, `SetBotDifficulty Easy|Normal|Hard`. Both are saved in `Game.ini`, as is `SetTimeLimit <seconds>`.
- **No message to everyone:** the game has no command for it.
- **Command list** from the server's own `Help`. `ShutdownServer` is refused. Commands it does not know get no answer; LANPilot says so after ten seconds.
- `ServerInfo` names teams and scores, which LANPilot shows; not the password.
- **Without a key of the maker** (`ServerKey` in `Game.ini`) the server runs and can be controlled, but its maker's service refuses it, so it is missing from the list
  players choose a server from (the server's log says so).
- **Memory:** 1 to 2 GB.

## Squad

`SquadGame/ServerConfig/Rcon.cfg`, then restart the server:

```
Port=21114
Password=<password>
```

- **Squad has no status query any more.** Its query port is open, but the server never reads it, with and without `ShouldAdvertise` and LAN mode. LANPilot uses RCON
  alone, and the LAN scan does not find the server.
- **Maps are layers**: a level, a game type and a version. LANPilot reads them from the server, mods included. Layers for the makers' tests ("Automation") are hidden.
- **Map change** with `AdminChangeLayer`; the server picks the factions. For chosen ones use the console: `AdminChangeLayer Sumari_AAS_v1 USA RGF`.
- **Map rotation:** LANPilot names the next layer (`AdminSetNextLayer`) after every map change. **Restarting the match makes the server forget it.** A match on the empty server never
  ended, so that the server follows it could not be seen. `MapRotationMode` in Server.cfg decides what the server does by itself.
- **Kick and ban** by the number the player has at that moment, with a reason. A ban is for good; it goes into `Bans.cfg`.
- **Message** with `AdminBroadcast`: a text on everybody's screen, not in the chat.
- **At most five connections** (`MaxConnections`); a new one closes the oldest.
- **Bots:** `AdminSetSeedTargetPlayerCount` is meant to fill up seed layers. On the empty server none came; it is left to the console.
- `IsLANMatch=true` and `ShouldAdvertise=false` in Server.cfg are for LAN parties. The server still talks to Epic's and its makers' services over HTTPS.

## Squad 44

Formerly Post Scriptum. `PostScriptum/ServerConfig/Rcon.cfg` as on Squad.

- **Status:** the Steam query on UDP 10037 (`-QueryPort`), not with `IsLANMatch=true`; LANPilot then reads map and players over RCON, but neither the name nor the
  highest number of players. The query calls every server open, so LANPilot shows nothing about a password.
- **An empty server does not change the map.** `AdminChangeMap` ends the match, and a match that nobody plays cannot end: the map only becomes the next one, and
  LANPilot says so. With players it should change; that could not be tried.
- **The server cannot list its maps.** LANPilot offers 144 names; each was checked with `AdminSetNextMap`, which refuses unknown ones, but not loaded.
  Of the names in the server's own `MapRotation.cfg`, 160 are unknown to it, most of them "Offensive 01" and the like: they are called "Offensive Random 01" now.
- **Map rotation, kick, ban, message, connections** as on Squad. There is no command to take the next map back.
- **LAN scan:** the Steam query as a broadcast to UDP 10037. The test server was found without LAN mode.

## Simulators

`lanpilot.testing.unreal4` has `SandstormSimulator`, `HarshDoorstopSimulator`, `MordhauSimulator`, `SquadSimulator` and `Squad44Simulator`.
