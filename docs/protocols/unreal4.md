# Insurgency: Sandstorm, Operation: Harsh Doorstop, MORDHAU, Pavlov VR, Squad, Squad 44

Measured on 2026-12-31 on Linux: Sandstorm 1.1.0.0 (build 374269), Harsh Doorstop 1.0.0.0 (build 91), MORDHAU Release 26 (revision 25635), Squad
10.7.1, Squad 44 2.6.1, Pavlov VR 1.0.33. **No people were on the servers**; Harsh Doorstop and MORDHAU were tried with bots.

| Game | Status without a password | Remote control |
|---|---|---|
| Insurgency: Sandstorm | A2S, UDP 27131 (`-QueryPort`) | Source RCON, TCP 27015 (`-RconListenPort`) |
| Operation: Harsh Doorstop | A2S, UDP 27005 (`-QueryPort`) | Source RCON, TCP 7779 (`-RCONPort`, needs `-EnableRCON`) |
| MORDHAU | A2S, UDP 27015 (`-QueryPort`), only with `bAdvertiseServerViaSteam=True` | Source RCON, TCP, no default (`RconPort` in Game.ini) |
| Pavlov VR | none | its own protocol, TCP 9100 (`RconSettings.txt`) |
| Squad | none any more | Source RCON, TCP 21114 (`Rcon.cfg`) |
| Squad 44 | A2S, UDP 10037 (`-QueryPort`), not with `IsLANMatch=true` | Source RCON, TCP 21114 (`Rcon.cfg`) |

Except on Pavlov VR, RCON is Valve's: `size, id, type` as int32, a body and two zero bytes. Passwords travel in clear text.

## Search in the LAN

A2S_INFO as a broadcast to the query port works for all with a query. Tell them by the folder: `sandstorm`, `Harsh Doorstop`, `mordhau`, `postscriptum`
(Squad 44). The app id in the answer is 0; the long one at the end is 581320, 736590, 629760 and 736220. opengsq reads them with `Source`.

## Insurgency: Sandstorm

### Status

A2S_INFO is answered at once, without a challenge. A2S_RULES and A2S_PLAYER had no answer.

```
< FF FF FF FF 49 11 "LANPilot test" 00 "Farmhouse" 00 "sandstorm" 00 "Insurgency: Sandstorm" 00 00 00 00 08 00 64 6C 01 01
  "1.1.0.0" 00 B1 … "V:374269,S:523,MatchServer_b:false" 00 …
```

The map is the level's name for commands. Neither the game type nor the scenario is in the answer.

### RCON

- The login is answered with one packet of type 2, id -1 for a wrong password. The third wrong one bans the address for 30 minutes:
  the server then accepts a connection and closes it.
- Every connection leaves a thread behind until the server ends, so keep one open.
- **An empty command gets no answer.** Every other command gets at least one packet, an empty one if there is nothing to say. Answers
  come in the order of the commands, cut into packets of 8178 bytes. A cheap command behind the real one marks the end: 12 of
  12 times its answer came after the four packets of the other.
- An empty packet of type 0 comes back once, but sometimes before the answer to an earlier command: no end marker.
- Unknown commands go to the engine's console and answer with an empty packet. **What begins with `quit` ends the server** ("Closing by
  request"), also `quit_nosuch`.

| Command | Answer |
|---|---|
| `help` | `\t<command> <arguments>\n\t\t<description>\n` each |
| `maps` | names of the levels, one per line |
| `scenarios [level]` | `Scenario_Hideout_Push_Security (level: Town, gamemode: Class'/Script/Insurgency.INSPushGameMode')` per line; 28 KB |
| `travelscenario <scenario>` | `Travelling to "/Game/Maps/Town/Town?Scenario=…"` or `Scenario "x" not found`. `Scneario_Citadel_TDM_Small` (sic) crashed the server, 2 of 2 |
| `gamemodeproperty MultiplayerScenario` | `MultiplayerScenario = "ScenarioMultiplayer'/Game/…/Scenario_Hideout_Push_Security.Scenario_Hideout_Push_Security'"` |
| `gamemodeproperty <name> <value>` | `RoundTime = "600" (was "300")` |
| `listgamemodeproperties [filter]` | `RoundTime = 300 (int32, Config)` per line; without a filter 100 KB, **with the password for joining** (`OptionsString`) |
| `listplayers` | see below |
| `kick <id, net id or name> [reason]`, `permban …`, `ban … <minutes>` | `Could not find player matching "x"`; success was not seen |
| `banid <net id> <minutes> <reason>` | `Player has been banned.`; `listbans`, `unban <net id>` |
| `say <text>`, `restartround [0 or 1]` | empty |

While a level loads: `No active gamemode.`, `Invalid gamestate`, `No available world`; then for about a second `MultiplayerScenario = "None"`.

**Player list.** The heading is measured:

```
ID\t | Name\t\t\t\t | NetID\t\t\t | IP\t\t\t | Score\t\t |\n===…===\n
```

The rows are not: according to [sandstorm-admin-wrapper](https://github.com/Joe-Klauza/sandstorm-admin-wrapper) (facts only, no code taken) all of them stand
behind each other on one line, five columns each, separated by tabs and a bar, and the computer's soldiers have the net id `None:INVALID`.

## Operation: Harsh Doorstop

### Status

A2S_INFO with a challenge. The map is its **title** ("Test Map (AAS)"), not the name commands take. Bots are not counted. The flag for a
password stayed 0 although one was set; A2S_RULES has it right, sooner or later: `REQUIRESPWD_b`. The rules also have `GameMode_s` ("Advance and Secure") and
`UGC_b` (mods). With `?bIsLanMatch=1` nothing answers; the server
then listens on UDP 14001, the port of the engine's own LAN search, which was not looked into.

### RCON

- The login is answered with an empty packet of type 0 and one of type 2, id -1 for a wrong password; then the connection closes.
- **Commands without output get no packet at all**, an empty command neither. Unknown ones: `Command not recognized: x`. Answers come in the order of
  the commands, so a command that always answers (`Bot.Autofill` alone) marks the end.
- An empty packet of type 0 is ignored, other types close the connection.
- Commands run once per frame: up to a second while the server sleeps.

| Command | Answer |
|---|---|
| `status` | see below |
| `servertravel <map>` | nothing, after 2 to 12 seconds; `ERROR: The map 'x' is either short package name or does not exist.` after 7 seconds in which the server stands still |
| `nextmap` | nothing; loads the next map of `MapCycle.cfg` |
| `kickid <number> "<reason>"` | `Player with id number '256' was successfully kicked from the server with reason 'x'` or `Failed to kick specified player by id number …` |
| `kick <name> [reason]`, `ban <name> [reason] [minutes]`, `banid <number> …` | the same way; words are grouped with double quotes |
| `addbots <n>`, `addteambots <team> <n>`, `removeteambots <team> <n>` | nothing |
| `net.AllowServerHibernation 0` | `net.AllowServerHibernation = "false"`; an empty server otherwise has no bots |
| `getall DFGameSession MaxPlayers` | `0) HDGameSession /…HDGameSession_1.MaxPlayers = 16`; `getall` reads any property, `Password` too |

```
> status
<

========================================
Server Name: LANPilot test
Local Address: 0.0.0.0:7877
Map: Construction Site [Khafji_Skirmish_ConstructionSite]
Game Mode: Advance and Secure [BP_HDGame_AdvanceAndSecure_C]
Is In Hibernation Mode: No
Match State: InProgress
Session State: InProgress
0 Human Players, 1 Bots, 0 Spectators
========================================
Id #	Player Name                                Unique Net Id
256	Bot 1                                                BOT
========================================
```

- A map without a title is shown without brackets: `Map: LamDong`.
- Between two maps the map is `Untitled_2` or the state `EnteringMap`; a `servertravel` is then ignored without a word.
- The answer with players has no line with the highest number of players.

## MORDHAU

### Status

A2S_INFO with a challenge, up to a minute after the start. The map is its **title**, not the name commands take, and some titles are German on any system;
the game type's title stands in the tags behind `N:`. The flag for a password is right. A2S_RULES had no answer.

```
< FF FF FF FF 49 11 "LANPilot test" 00 "Hochland" 00 "mordhau" 00 "Mordhau" 00 00 00 00 10 00 64 6C 01 01
  "702625635" 00 B1 … "C:1035,B:0,N:Duel" 00 …
```

### RCON

- The login is answered with one packet of type 2, id -1 for a wrong password.
- **One packet at a time.** Two that arrive together, or one in two pieces, close the connection. Every answer is one packet with the command's id.
- An empty or unknown command answers `Unknown command "x"\n`.
- The server can also push events (`listen chat`, `listen login`, …); not tried.

| Command | Answer |
|---|---|
| `info` | `HostName: …\nServerName: LANPilot test\nVersion: Release 26, Revision 25635, …\nGameMode: Team Deathmatch\nMap: Camp\n`: the same titles |
| `playerlist` | `There are currently no players present`, `There are 3 bots.`, and for people `<PlayFab id>, <name>, <ping> ms, team <n>` (read in the program) |
| `changelevel <file>` | `Successfully changed level` after 4 to 20 seconds, `Failed to change level` after 4. Bots are gone afterwards |
| `maplist` | `0: FFA_Camp\n1: TDM_Camp`, or `No entries found in map rotation.` |
| `addmap <file> <place> <true or false>` | `Added X to map rotation at index 0.`, with `true` also `Config: Added …`. With `false` the change is gone after the next map. Any name is taken |
| `removemap <file> <true or false>` | `Removed all entries of X from map rotation (1 removed)` |
| `addbots <n>`, `removebots <n>` | `There are now 3 bots.` |
| `kick <id> <reason>` | `Invalid PlayFab ID` for somebody who is not there |
| `ban <id> <minutes> <reason>` | `Ban processed successfully`, also for strangers; 0 minutes are forever. `unban <id>`: `Unban request processed successfully` |
| `banlist` | `0123456789ABCDEF, 0`, or `No banned players found in ban list` |
| `say <text>` | `Processed say command successfully for 0 clients` |
| `getmatchduration` | `There are 1200 seconds remaining.` |
| `stats` | `MinTickRate: 55\nMaxTickRate: 60\nAvgTickRate: 60\n…` |

## Pavlov VR

Version 1.0.33 (Unreal Engine 5.1). The commands are described at <https://pavlovwiki.com/index.php/Rcon_Overview_and_Commands>; what follows was measured.

### Status

No Steam query. The server opens a second UDP port, the game port plus 400, for a question the program calls `GetServerStatus`. It never answered here, and what was sent
stayed in the socket unread. opengsq has nothing for the game.

### RCON

TCP, the port of `RconSettings.txt`. Lines of text to the server, JSON back:

```
< "Password: "
> "5f4dcc3b5aa765d61d8327deb882cf99"        MD5 of the password, lower-case hex, no line break
< "Authenticated=1\r\n"                     or "Authenticated=0\r\n", then the connection closes
> "ServerInfo\n"
< {\n\t"Command": "ServerInfo",\n\t"ServerInfo":\n\t{\n\t\t"MapLabel": "datacenter",\n\t\t"MapName": "Datacenter",\n\t\t"GameMode": "SND",
  "GameModeName": "SND", "Mods": [], "ServerName": "LANPilot test", "Teams": true, "Team0Score": "0", "Team1Score": "1", "Round": "1",
  "RoundState": "Started", "PlayerCount": "0/8" }, "Successful": true }\r\n
```

- **The end of an answer is `\r\n`**; inside there is only `\n`. The MD5 protects nothing: whoever sees it can log in with it.
- **Every 30 seconds the server sends an empty line (`\r\n`) of its own accord**, also between a command and its answer. Skip it, or every later answer
  is taken for the one before.
- **Unknown and empty commands get no answer.** Upper and lower case do not matter.
- Keep 0.1 seconds between two commands. While a map loads, answers took up to nine seconds; between two maps `ServerInfo` has `"RoundState": "Rotating"`,
  or there is no `ServerInfo` in the answer and `"Successful": false`.
- Scores and teams are only there for game types with teams.

| Command | What is in the answer besides `Command` and `Successful` |
|---|---|
| `Help` | `"Help": ["AddMapRotation MapID GameMode", …]`, all 58 commands |
| `MapList` | the rotation: `"MapList": [{"MapId": "sand", "GameMode": "DM"}, …]` |
| `AddMapRotation <map> <type>` | nothing; always true, puts it at the end, also with an empty name |
| `RemoveMapRotation <map> <type>` | nothing; removes the first that fits, false if there is none; **true without doing it if it is the last one** |
| `SwitchMap <map> <type>` | `"SwitchMap": true`, **always** |
| `RotateMap` | `"RotateMap": true`; the server counts its place in the list itself, by number |
| `RefreshList` | `"PlayerList": [{"Username": …, "UniqueId": …}]` |
| `InspectAll` | `"InspectList": [{"PlayerName": …, "UniqueId": …, "KDA": "3/1/2", "Score": "50", "Ping": 39.857, "TeamId": "1", …}]` (from the wiki) |
| `Kick <id>`, `Ban <id>` | `"UniqueID": …, "Kick": false`; both false for somebody who is not there |
| `SetBotsEnabled true` | `"BotsState": true, "AppliedNow": true`; the bots play, but appear in no list and no count |
| `SetTimeLimit 600`, `SetMaxPlayers 8`, `SetBotDifficulty Hard` | the new value; saved in `Game.ini` |

- A map changes about four seconds after `SwitchMap`. An unknown map name loads Datacenter, an unknown game type Team Deathmatch. **A `SwitchMap` that arrives before the last map has finished
  loading is answered with true and lost**, although `ServerInfo` already names the new map.
- Game types: BR, CTF, CUSTOM, DM, GUN, HIDE, HNT, INFECTION, KH, KOTH, OITC, PH, PUSH, SND, TANKTDM, TDM, TTT, TTTCLASSIC, WW2GUN, ZWV (from the server's own configuration). `ServerInfo` calls TANKTDM `WW2TDM`.
- Maps: autumn, bridge, bunker, carnival, containeryard, datacenter, foundation, haguenau, harbor, hospital, industry, japan, killhouse, ogcontainers, sand,
  santorini, siberia, stalingrad, stalingrad_shack, station; range, ww2range, tutorial; with `_night`: containeryard, datacenter, industry, sand, santorini,
  siberia, stalingrad, station.

## Squad and Squad 44

### Status

Squad 10 opens its query port and never reads it: the questions pile up in the socket's queue. LAN mode, `ShouldAdvertise` and a password make no difference.
opengsq's `Source` therefore gets no answer; only RCON tells something.

Squad 44 answers A2S_INFO with a challenge. The map is the name commands take. **The flag for a password is 0 with one set**; A2S_RULES has `Password_b` right:

```
< FF FF FF FF 49 11 "LANPilot test" 00 "Veghel Offensive Random 01" 00 "postscriptum" 00 "postscriptum" 00 00 00 00 10 00 64 6C 00 00
  "dev" 00 B1 … "BUILDID:0,…,GameMode_s:Offensive,GameVersion_s:v2.6.1.566911" 00 …
```

### RCON

- The login is answered with an empty packet of type 0 and one of type 2. **A wrong password closes the connection without a byte.**
- Answers come in the order of the commands, in packets of up to 4090 bytes, cut after a line. **Unknown commands get no answer.**
- An empty packet of type 0 or 2 is answered with two empty ones, **and behind the second stand seven bytes that belong to no packet**:
  `00 00 00 01 00 00 00`. Skip them, or use a short command (`ShowNextMap`) as the end marker instead. Other types close the connection.
- **On Squad an error of an admin command arrives twice**, the second time as a packet of type 1 with id 0. Chat and events are said to
  arrive the same way ([SquadJS](https://github.com/Team-Silver-Sphere/SquadJS), facts only).
- At most five connections (`MaxConnections`); a new one closes the oldest.
- While a map loads the console waits, 10 to 15 seconds on a slow machine.

| Command | Answer |
|---|---|
| `ListCommands 1` | `AdminKickById <PlayerId> <KickReason> (Kicks a player with Id from the server)` per line |
| `ListPlayers` | see below |
| `AdminKickById <n> <reason>`, `AdminBanById <n> "0" <reason>` | `ERROR: Unable to find player with id (99)`; success was not seen. `"0"` is forever, `1d` a day |
| `AdminBroadcast <text>` | `Message broadcasted <text>`; a double quote at the end is lost |
| `AdminRestartMatch` | `Game restarted`; loads the map again and forgets the next one |
| `AdminEndMatch` | `Match ended`; nothing happened on an empty server |
| Squad: `ShowServerInfo` | JSON with `ServerName_s`, `MaxPlayers`, `PlayerCount_I` (a text), `Password_b`, `MapName_s`, which lags behind after a map change |
| Squad: `ShowCurrentMap` | `Current level is Al Basrah, layer is AlBasrah_AAS_v1, factions USMC MEI` |
| Squad: `ShowNextMap` | `Next map is not defined` or `Next level is Fallujah, layer is Fallujah_AAS_v1, factions USMC MEI` |
| Squad: `ListLayers` | `List of available layers :\nOskilRiver_Skirmish_v1\n…`, 230 layers |
| Squad: `AdminChangeLayer <layer> [factions]`, `AdminSetNextLayer …`, `AdminClearNextLayer` | `Change layer to X`, `Set next layer to X`, an empty packet; `ERROR: Unable to change layer : layer Not Found : X` |
| Squad 44: `ShowNextMap` | `Current map is Veghel Offensive Random 01, Next map is ` and the next one, if set; `/Game/Maps/TransitionMap` between two maps |
| Squad 44: `AdminChangeMap <map>`, `AdminSetNextMap <map>` | `Changed map to X`, `Set next map to X`; `ERROR: Unable to find a map using provided mapname X` |

`AdminChangeMap` on Squad 44 makes the map the next one and ends the match. On an empty server the match does not end, and the map stays.

**Player list.** The headings are measured, the rows were read in the programs:

```
----- Active Players -----
ID: 0 | Online IDs: EOS: 0002… steam: 7656… | Name: Anna | Team ID: 1 | Party ID: … | Squad ID: … | Is Leader: … | Role: … | Vehicle: …
----- Recently Disconnected Players [Max of 15] -----
ID: 1 | Online IDs: … | Since Disconnect: 01m.02s | Name: Bernd
```

Squad 44 has empty lines in between, and `ID: 0 | SteamID: 7656… | Name: Anna`, perhaps with more behind it.

## What left the network

Recorded for seven minutes each. Harsh Doorstop: one connection to Steam (TCP 27020); with
`?bIsLanMatch=1` only a few to TCP 80 at the start. Sandstorm: Steam (TCP 27024), several connections to
HTTPS and to TCP 11701 and 11704, and STUN (UDP 3478) from a port of its own.

MORDHAU with `bAdvertiseServerViaSteam=False`: HTTPS to Microsoft's addresses (PlayFab, by the program's texts), and single packets to
UDP 16000 of about ten machines, probably to measure the ping. Squad with
`IsLANMatch=true`: Epic's service and others over HTTPS, all the five minutes. Pavlov VR without a key of its maker: HTTPS only, no UDP. Squad 44 with `IsLANMatch=true`: its makers' file server (TCP 80 and 443) and Epic's service.
