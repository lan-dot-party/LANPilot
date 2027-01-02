# ARK, Avorion, Conan Exiles, Project Zomboid, Palworld, Rust, HumanitZ, Soulmask, The Isle, The Front

Measured on 2026-12-31 on Linux: ARK 361.7, Avorion 2.6, Conan Exiles (Enhanced, Unreal Engine 5), Project Zomboid 42.23.0, Palworld 1.1.1 (`v1.1.1.106792`), Rust 2638, HumanitZ (build 50), Soulmask 1.1.15, The Isle: Evrima (December 2026), The Front 1.5.10. **No
players were on the servers**, because all these games need an account that owns them. What a list with players looks like was
read in the servers' programs or in the maker's documentation, and says so.

| Game | Status without a password | Remote control |
|---|---|---|
| ARK: Survival Evolved | A2S, UDP 27015 (`-QueryPort`) | Source RCON, TCP 27020 (`RCONPort`) |
| Avorion | its own query, UDP 27003 (`--query-port`) | Source RCON, TCP 27015 (`rconPort`) |
| Conan Exiles | A2S, UDP 27015 (`-QueryPort`) | Source RCON, TCP 25575 (`RconPort`), with ids of its own |
| Project Zomboid | A2S on the game port, UDP 16261 | Source RCON, TCP 27015 (`RCONPort`) |
| Palworld | – | REST API, TCP 8212 (`RESTAPIPort`); Source RCON, TCP 25575, deprecated |
| Rust | A2S on its own port, UDP 28017 (`server.queryport`) | WebRcon (WebSocket), TCP 28016 (`rcon.port`) |
| HumanitZ | none (Epic's service) | Source RCON, TCP 8888 (`RConPort`), with ids of its own |
| Soulmask | A2S, UDP 27015 (`-QueryPort`) | Source RCON, TCP 19000 (`-rconport`), only for listed addresses |
| The Isle | none (Epic's service) | its own protocol, TCP 8888 (`RconPort`) |
| The Front | A2S, UDP 27015 (`-QueryPort`) | service port without a password, TCP (`-OperationAddr`, `-ShutDownServicePort`) |

All passwords travel in clear text.

## ARK: Survival Evolved

### Status

A2S_INFO without a challenge, also as a broadcast. The folder is `ark_survival_evolved`, the app id 0, the long one at the end 346110. The
version is behind the name:

```
< FF FF FF FF 49 11 "LANPilot test - (v361.7)" 00 "TheIsland" 00 "ark_survival_evolved" 00 "ARK: Survival Evolved" 00 …
```

opengsq reads it with `Source`.

### RCON

- The login is answered with one packet of type 2, id -1 for a wrong password; then the connection closes. The same without a login.
- **One packet at a time.** Of packets that arrive together, none was answered. A command in two pieces is fine.
- Every answer is one packet, however long (6785 bytes were seen), and ends with ` \n `. Without an output: `Server received, But no response!! \n `, also for
  commands the server does not know. While it is busy (`SaveWorld`, `DestroyWildDinos`) the answer takes seconds.
- Text is read byte by byte: `ä` in UTF-8 becomes two broken letters.

| Command | Answer |
|---|---|
| `ListPlayers` | `No Players Connected`, else `0. <name>, <id>` per line (read in the program) |
| `KickPlayer <id>`, `BanPlayer <id>`, `UnbanPlayer <id>` | `<id> Kicked`, `Banned`, `Unbanned`, **whether the player exists or not** |
| `ServerChat <text>` | none; `GetChat` then shows `SERVER: <text>`, and everything only once |
| `SaveWorld` | `World Saved` |
| `DoExit` | the server ends, without saving first |

Recorded for seven minutes: UDP from the port behind the game port to Steam's servers (27017), and one connection to TCP 80. The server is on the
public list; no switch against it was found.

## Avorion

### Status query (UDP 27003)

This is what the game's LAN browser asks. Nothing about it is documented; the layout comes from the server's program and was
confirmed on the running server. All numbers are little-endian. A packet is five int32 and the payload:

| Bytes | Meaning |
|---|---|
| 0–3 | sender: 0 in a question, a number the server made up in an answer |
| 4–7 | 0 |
| 8–11 | kind, 0 here |
| 12–15 | length of the payload, at most 1004 |
| 16–19 | 0 |

The server fills its packets with zeros up to 1024 bytes. A question of 36 bytes is enough.

```
> 00000000 00000000 00000000 10000000 00000000    head: 16 bytes follow
  06000000 D2040000 0000000000404C40              6 = "who is there?", any number, any float64 (56.5)
< C2C30234 00000000 00000000 49000000 00000000    head: 73 bytes follow
  08000000 D2040000 0000000000404C40              8 = answer, the number and the float64 from the question
  17000000 "0/10;An Avorion Server;"              text behind its length: players/most;description;
  1B90D02021D04001                                Steam id of the server (uint64)
  A46A                                            game port, 27300
  0A000000 "192.0.2.77" A46A                      public address and port
  01                                              1: a password is needed to join
```

- **Search in the LAN: works as a broadcast** to UDP 27003. The answer comes from port 27003.
- The text has the `description` from `server.ini`, not the `name`. It may contain semicolons; only the last one is the end.
- **The address is the public one of the network the server stands in.** Do not show or pass it on.
- `--steam-query-port` (27020) is an A2S port, but nothing answered there with `isListed=false`. Whether it does with
  `isListed=true` was not tried, because that puts the server on the public list.
- A payload that begins with int32 10 is a request to shut down, which the server takes only from 127.0.0.1.
- Nothing left the network in seven minutes with `isListed=false` except one connection to Steam (TCP 27019).

opengsq does not know this query.

### RCON

- The login is answered with an empty packet of type 0 and one of type 2, id -1 if the password is wrong; then the connection closes.
- One packet per answer, however long (`/help` has 2126 bytes). Commands work with and without `/`.
- An empty command is answered with `Unknown command: ""`, so it is no good end marker. An empty packet of type 0 comes back twice,
  first empty, then with the body `00 00 00 01 00 00 00 00`, and after the answers to earlier commands. Other types: the connection closes.
- Packets of 5000 bytes: the connection closes. 1000 bytes were fine.

| Command | Answer |
|---|---|
| `/players` | `online players (0):\n`, then the names, joined with `, ` (read in the program) |
| `/playerinfo -s -i` | a line `<Steam id> <number> <name> ` per player who is online (read in the program); `-o` adds the others |
| `/kick <name, number or Steam id>` | `Player 76561197960265729 is not online.` |
| `/blacklist -a --id <Steam id>` | `User '' added to Blacklist`; `-r` removes, `-c` checks, `-l` lists only names |
| `/ban <name>` | `Player x not found.` – also for Steam ids |
| `/say <text>` | empty line. Double quotes group words; one alone gives `Could not parse command` |
| `/status` | load and update times, and **writes `profiling_stats.txt` into the server's folder every time** |
| `/stop [seconds] [message]` | empty line, the server saves and ends. `/stop x` ends it at once |

`server.ini` is written again when the server ends: change it while the server is stopped.

## Conan Exiles

### Status

A2S_INFO without a challenge, also as a broadcast. **The folder is empty**; tell the game by its title and the long app id at the end, 440900.

```
< FF FF FF FF 49 02 "LANPilot test" 00 "ConanSandbox" 00 00 "Conan Exiles" 00 00 00 00 08 00 64 6C 00 00 00 81 D3 1E 44 BA 06 …
```

The version is empty, and the flag for a password is 0 with one set. A2S_RULES and A2S_PLAYER had no answer. opengsq reads it with `Source`.

### RCON

- **Every answer has the id of the packet before**, and type 2: 0 for the login, the login's id for the first command, and so on.
- The login is answered with `Authenticated.` or, id -1, `Authentication failed.`; then the connection closes.
- **One command at a time**; two together: `Still processing previous command.` Answers take 0.5 to 1 second and are one packet each,
  however long (10 KB were seen). A command in two pieces gets no answer.
- **Karma:** about one command per second. Beyond a stock of 60 (`RconMaxKarma`): `Too many commands, try again later.`, for logins too, there with
  the id 42.
- Unknown commands: `Couldn't find the command: x. Try "help"`.

| Command | Answer |
|---|---|
| `listplayers` | `Idx \| Char name \| Player name \| User ID \| Platform ID \| Platform Name`, then a line per player, all columns filled up with blanks (read in the program) |
| `kickplayer userid <id> <message>`, `banplayer …` | `No player with user id x.`; also `index`, `name`, `platformid`, `player` |
| `listbans` | `Successfully executed: listbans`, and nothing else |
| `broadcast <text>` | `Message has been broadcast.` |
| `help` | `\t<command>\n\t\tUsage: <usage>\n` each |
| `GetServerSetting <name>` | `<name>=<value>`, **passwords too** |
| `sql <query>` | runs it on the world's database |
| `shutdown`, `restart` | `Successfully executed: …`; the server ends, which took up to five minutes, in which it accepts logins but answers nothing |

Recorded for seven minutes: one connection to TCP 7003, some to HTTPS, no UDP.

## Project Zomboid

### Status

A2S_INFO on the game port with a challenge, as on Source servers, also as a broadcast. A question to `UDPPort` (16262) is
answered from 16261.

```
< FF FF FF FF 49 11 "LANPilot test" 00 "Muldraugh, KY" 00 "zomboid" 00 "Project Zomboid" 00 00 00 00 10 00 64 6C 01 01
  "1.0.0.0" 00 B1 …  "hidden;vanilla;pvp;VERSION:42.23.0" 00 …
```

- Tell it by the folder `zomboid`; the app id in the answer is 0, the long one at the end 108600. The version is only in the tags; `hidden`
  means `Public=false`.
- A2S_RULES has `description`, `modCount`, `mods`, `open`, `public`, `pvp`, `version`.
- A server that is started with `-nosteam` has no A2S.
- opengsq reads it with `Source`.
- With `Public=false` and `UPnP=false`, recorded for seven minutes: one connection to Steam (TCP), three packets to Steam's relays (UDP
  27046, 27051). `UPnP=true` is the default and asks the router to open the ports.

### RCON

- Login as on Avorion. At most five connections; more are closed at once. Packets must be 10 to 4096 bytes long.
- Commands run on the main thread, which takes about 0.1 seconds. Answers are cut into packets of 4086 bytes of UTF-8, in the middle of a
  character if need be. **An empty answer sends no packet at all.**
- An empty packet of type 0 comes back twice, empty both times, after the answers to earlier commands: a good end marker. An empty command is
  answered with `Unknown command `. Other types are ignored.
- Words are split at spaces, except between double quotes; a quote cannot be written. No `/` in front.

| Command | Answer |
|---|---|
| `players` | `Players connected (0): \n`, then `-<name>\n` per player (read in the program; up to four per connection) |
| `kickuser "<name>" -r "<reason>"` | `User x doesn't exist.`; in the program also `User x kicked.` and `This user can't be kicked.` |
| `banuser "<name>" -r "<reason>"` | `System banned user x`, whether the user exists or not; `unbanuser "<name>"` lifts it |
| `servermsg "<text>"` | `Message sent.` |
| `showoptions` | `List of Server Options:\n`, then `* PublicName=…`, `* MaxPlayers=…`, `* Map=…`; passwords are left out |
| `help` | `* name : text`, in the language of the server's system |
| `quit` | `Quit`; the server saves and ends |

## Palworld

HTTP with JSON, basic authentication with the user `admin` (in any case) and `AdminPassword`. The maker's documentation:
<https://docs.palworldgame.com/category/rest-api>. Everything is below `/v1/api/`.

```
> GET /v1/api/info
< {"version": "v1.1.1.106792", "servername": "LANPilot test", "description": "", "worldguid": "…"}
> GET /v1/api/metrics
< {"currentplayernum": 0, "serverfps": 58, "serverfpsaverage": 59.49, "serverframetime": 17.23, "days": 0,
   "maxplayernum": 8, "basecampnum": 0, "uptime": 41}
> GET /v1/api/players
< {"players": []}
> POST /v1/api/announce {"message": "Hello"}
< 200, empty
```

- A player has `name`, `accountName`, `playerId`, `userId` (`steam_7656…`), `ip`, `ping`, `location_x`, `location_y`, `level`,
  `building_count` (documentation).
- `kick`, `ban` (`userid`, `message`) and `unban` (`userid`): 400 `Bad Request` for a kick of somebody who is not there. **`ban` of a
  Steam id that never played is accepted** and stays until `unban`.
- `save` needs no body. `shutdown` needs `waittime` of at least 1 (seconds), and takes `message`; it ended the server two seconds later. `stop` ends it at once (documentation).
- `settings` lists the configuration without the passwords, `game-data` is switched off by default (404).
- Wrong password: 401 `Unauthorized`. Ten in a row changed nothing. Unknown addresses: 404 with an error of Unreal Engine's.
- The server writes a log line for every request.
- **No search in the LAN**: nothing answered on the port of `-queryport` without `-publiclobby`, which puts the server on the public list.
- The program sends reports to its maker's error service (Sentry) as long as it runs; no switch for it was found.
- opengsq has `Palworld`, which reads name and players this way.

RCON (`RCONEnabled=True`) is deprecated and worse: all answers have id 0, only the first of several packets that arrive together is
read, a command that arrives in pieces gets no answer, and `Broadcast Hello world` shows `Hello`.

## Rust

### Status

A2S_INFO with a challenge, on a **port of its own**: `server.queryport`, by default 28017; 0 means the game port. It works as a broadcast. The
folder is `rust`, the app id 0, the long one at the end 252490. The tags have more: `mp5` most players, `cp0` players, `qp0` waiting,
`v2638` version, `gmvanilla` game mode. A2S_RULES has `fps`, `uptime`, `world.seed`, `world.size` and the addresses of the map and its picture, which the server
**uploads to its maker** when it has made a new map.

opengsq reads it with `Source`.

### WebRcon

JSON over a WebSocket; the password is the path.

```
> GET /<password>  with the usual WebSocket headers
> {"Identifier": 2, "Message": "playerlist", "Name": "LANPilot"}
< {"Message": "[]", "Identifier": 2, "Type": "Generic", "Stacktrace": ""}
```

- **A wrong password: the server closes the connection without an HTTP answer.** After five of them the address is banned for 300
  seconds (`rcon.maxpasswordfailures`, `rcon.banduration`), also with the right password (read in the program). Beware of HTTP libraries that repeat a request in that case: aiohttp does.
- The path is compared as it was sent, nothing is decoded: percent signs would have to be in the password itself.
- With passwords like `password`, `changeme` or none the server switches RCON off (read in the program).
- Every client also gets the log (`Identifier` 0) and the chat (`Identifier` -1, `Type` `Chat`, `Message` another JSON object).
- Answers carry the number of the command, in the order of the commands. Usually it is one; `save` sends four, `echo` two.
  **A command the server does not know gets no answer.** Sending `version` behind every command shows where an answer ends.
- Text that is not JSON closes the connection. While the server makes a map, connections are accepted, but answers take minutes.

| Command | Answer |
|---|---|
| `serverinfo` | JSON: `Hostname`, `MaxPlayers`, `Players`, `Queued`, `Joining`, `Map`, `Framerate`, `Memory`, `Uptime`, `Version` … |
| `playerlist` | JSON list: `SteamID` (text), `OwnerSteamID`, `DisplayName`, `Ping`, `Address`, `EntityId`, `ConnectedSeconds`, `ViolationLevel`, `Health`, `Position`, `IsMuted`, `TeamID` (read in the program) |
| `kick <Steam id> "<reason>"` | `Player not found`; in the program also `Kicked: <name>` |
| `ban <Steam id> "<reason>"` | the same; only for players who are there, saved at once. `banid <Steam id> "<name>" "<reason>"` bans anybody, `unban <Steam id>` lifts it |
| `say <text>` | empty; everything behind the space is the text, quotes and semicolons included |
| `find .` | all variables and commands, 290 KB. **Every variable with its value, secrets for other services included** |
| `quit` | none; the server throws everybody out, saves and ends. `restart <seconds> "<reason>"` counts down first |

## HumanitZ

### Status

None. The server opens its query port (`-queryport`) but answered neither A2S_INFO, A2S_RULES nor a broadcast. It registers with Epic Online Services.
opengsq has nothing for it.

### RCON

- The login is answered with an empty packet of type 0 and one of type 2, both with the login's id. **A wrong password is told by the type**, not by the id;
  then the connection closes:

  ```
  < id 1, type  0, "None"
  < id 1, type -1, "None"
  ```

- **Answers do not have the command's id** but 0, those to `save` and `fetchchat` 1. The type is 0, one packet each.
- **One packet at a time.** What arrives together with a command is lost, so no end marker works. A command in two pieces gets no answer.
- **Unknown commands get no answer**, an empty one neither. Upper and lower case do not matter.

| Command | Answer |
|---|---|
| `info` | see below |
| `Players` | `No players connected`, else the lines of `info` |
| `kick <id>` | `Player not found!`; `Player kicked!` (read in the program) |
| `ban <id>`, `unban <id>` | `Player banned! (Not connected)`, `Player unbanned!`, for anything |
| `fetchbanned` | `Empty!` |
| `admin <text>` | `Message sent!` |
| `sendadminmsgto <id> <text>` | `Target Player not found!` |
| `season winter`, `weather rain`, `settime 1200` | `Season updated!`, `Weather updated!`, `Time set to 1200.0` |
| `save` | `Game saved!` |
| `shutdown` | `Shutdown executed`; the server ends, without saving |
| `RestartNow` | `Restart requested!`; without players nothing happened |

```
> info
< Name: LANPilot test (Uptime: 1 minutes)\r\n0 connected.\r\nSeason: Autumn\r\nWeather: Select Preset\r\nTime: 8:22\r\n
  AI: Zombies=0  Human=0 Animal=0\r\nFPS: 60\r\nPlayers:\r\nNo players connected
```

`Weather` is `Select Preset` until somebody sets one. A player's line was put together from the server's blueprint, not seen:

```
\r\n<name> (<id>) Lv:<level> Clan:<clan> DPassed:<days>
```

Recorded for seven minutes: HTTPS to Epic's service and to the maker, no UDP.

## Soulmask

### Status

A2S_INFO, also as a broadcast. The folder and the title are `Soulmask`, the long app id at the end is 2646460. **The flag for a password is 0 with one
set**; the tags have it right (`PSW_s:1`):

```
< FF FF FF FF 49 11 "LANPilot test" 00 "Level01_Main" 00 "Soulmask" 00 "Soulmask" 00 00 00 00 0A 00 64 6C 00 01 "1.0.0.0" 00
  B1 … ",PSW_s:1,CGM_i:0,GREENGAME_s:0,B64_s:…" 00 …
```

A2S_RULES has more: `NO_s` (version), `pvp_i`, `PSW_s`, `AD_s` with the server's public address. opengsq reads it with `Source`.

### RCON

- **The address of the client has to be listed** under `[Server.SafeIP]` in Engine.ini. Others are connected and closed without a byte.
- The login is answered with one packet of type 2; a wrong password with id -1 and `The password not correct.`.
- **One command at a time**: of two packets that arrive together only the first is sure to be answered. An empty command closes the connection.
- Every answer is one packet with the command's id. Unknown: `nosuchcmd Not Found!`. Wrong arguments may give two packets (an error text and an empty one).
- **Answers longer than about 4000 bytes come in pages.** The connection then waits for a page number, `n` or `q`:

  ```
  \r\n\r\n=========QUERY INTERACTIVE MODE========\r\n|  PAGE:   1 of 6                     |\r\n|  Enter any number to goto that page.|\r\n
  |  Enter n to show next page.         |\r\n|  Enter q to exit interactive mode.  |\r\n=======================================
  ```

  A number answers with that page, `q` with `Query exited.`, and any other command is run.

| Command (short form) | Answer |
|---|---|
| `ShowHelp` (`help`) | three pages: `   4: SaveWorld\r\n\tAlia: sav\r\n\tDESC: …\r\n\tExample: …` |
| `List_OnlinePlayers` (`lp`) | see below |
| `List_AllPlayers` (`lap`) | the same with guild, level, time online, birthday |
| `SayToSystemChannel <text>` (`say`) | `send to all online players. Done.` |
| `Update_ServerPermissionList <list> <1 or 0> <accounts>` (`usp`) | `done.`; lists: 0 may join, 1 may not, 2 and 3 the same for addresses, 4 muted |
| `List_ServerPermissionList` (`lsp`) | all five lists with their state |
| `ServerFPS` (`fps`) | `Average FPS: 29.65\r\nPerformance level: Normal…` |
| `SaveWorld 1` (`sav`) | saves at once |
| `SaveAndExit <seconds>` (`close`, `exit`, `shutdown`) | `World is closing (110)...`; `StopCloseServer` (`cc`) takes it back |

```
> List_OnlinePlayers
< |              Account |                       PlayerName |                    PawnID |                       Position |
```

That is the heading, measured without players. The rows have the same columns, one per line (read in the program).

The same commands work in a console on TCP 18888 (`-EchoPort`), only from the machine itself.

Recorded for seven minutes: Steam's servers (TCP 27018–27024) and HTTPS.

## The Isle

Evrima, build of December 2026. Community descriptions of the commands exist (<https://github.com/Theislemanager/evrima-rcon>, no licence;
<https://www.npmjs.com/package/isle-evrima-rcon>, MIT); everything below was measured, or read in the server's program where it says so.

### Status

None. The server answers no Steam query and registers with Epic Online Services. opengsq has nothing for it.

### RCON

TCP, `RconPort` (8888 is the default in the log of older servers). No lengths, no numbers, no end of an answer:

```
> 01 "password" 00
< "Password Accepted"          or "Incorrect Password", then the connection closes
> 02 12 00                     command 0x12 without data
< "[2026.12.31-17.48.30] ServerDetailsServerName: LANPilot test, ServerPassword: secret, ServerMap: , ServerMaxPlayers: 8, …\n"
> 02 10 "Hello test" 00
< "[2026.12.31-17.52.22] Announcement Sent: Hello test"
```

- **The server looks for data about ten times a second and takes everything that is there for one packet.** A second command that comes with the first is lost, and
  one in two pieces is not understood. The `00` at the end may be missing.
- **To find the end of an answer** wait for its first bytes, then send `02 93 00`; its answer (`[…] QueueEnabled: false, QueueLength: 0, PendingConnections: 0`) comes behind
  the rest. If nothing comes for a second, the command has no answer, and the same question shows that the server is there.
- **The login counts for the address, until the server ends.** Afterwards another connection from there gets `Password Accepted` for any password, and commands work
  without a login. An address without one gets no answer at all.
- `ServerDetails` shows settings that are missing in `Game.ini` with random values, for example `ServerNightLengthMinutes: 414318768`.
- Text is UTF-8. A connection stays open while idle (20 seconds tried).

| Number | Data | Answer (after the time) |
|---|---|---|
| `10` | text | `Announcement Sent: <text>` |
| `11` | `<id>,<text>` | `Direct Message` |
| `12` | | `ServerDetails` and the settings, **with the join password** |
| `13` | | `Corpses wiped: 0 (…)` |
| `14` / `15` | / `<class>,…` | `Playables\n…` / `Playables updated: …` |
| `19` | | `Migrations are Off` |
| `1A` / `1B` | `<class>` | allow or forbid a class (read in the program) |
| `20` | `<name>,<id>,<reason>,<hours>` | `Player <id> banned permanently (not online)`; hours of 0 or less are for ever |
| `21` / `22` | / factor | `Spawncodes are Off` / `GrowthMultiplier is now 2.0` |
| `24` | `<id>` | `Player <id> unbanned`, `Player <id> was not banned` |
| `30` | `<id>,<reason>` | **never an answer; ignored unless both parts are there** (read in the program) |
| `40` | | see below |
| `50` | | `Game saved` |
| `60` | | nothing |
| `70` | command of the engine | `Command <text> execute result : Success` or `False`; `exit` ends the server |
| `77` | | `PlayerData\n`, a line per player, `PlayerDataEnd\n` |
| `81` / `82` / `83` | / `<id>` / `<id>` | `Whitelist is now On` / `New whitelist IDs: …` |
| `84`, `86`, `90` | | switches for global chat, humans, animals: `Global chat is now On` |
| `91` / `92` / `95` | classes / factor / number | `Disabled AI Classes …` / `AI Density multiplier set to 1.5` / `AI limit: 50, living AI: 0` |
| `93` | | see above |
| anything else | | nothing |

The list of players has no time in front. `PlayerList\n\n` is an empty one; with players (put together from the program):

```
PlayerList\n<id>,<id>,\n<name>,<name>,
```

The server takes commas out of the names, so both lines have the same number of entries. Community libraries know a third line with Epic's ids, which this version does not
have. A line of `PlayerData`: `Name: %s, PlayerID: %s, Gender: %s, Location: %s, Class: %s, Growth: %.2f, Health: %.2f, …`.

Recorded for seven minutes: HTTPS to Epic's and other services, no UDP.

## The Front

Version 1.5.10. The service port is not documented by the maker. Its commands were read in the server's program and tried on the running server.

### Status

A2S on `-QueryPort`, with a challenge, also as a broadcast. Three fields of A2S_INFO are of no use: the name is a number that changes with every start, the
places are always 200, and the password flag is always 0. The folder is `ProjectWar`, the app id 0:

```
< FF FF FF FF 49 11 "90000000000000001" 00 "CooolMap" 00 "ProjectWar" 00 "ProjectWar" 00 00 00 <players> C8 00 "dl" 00 01 "1.0.0.0" 00 B1 …
```

What is missing there stands in A2S_RULES (`FF FF FF FF 56 FF FF FF FF`, then again with the challenge), twelve pairs of texts in one packet, among them:

| Rule | Meaning |
|---|---|
| `ServerName_s` | the name |
| `FServerInfoData_HasPWD_b` | `true` with a password |
| `GameMode_s` | `PVP` (not tried: a PvE server) |
| `FServerInfoData_Tags_s`, `FServerInfoData_ModList_i` | tags, number of mods |
| `P2PPORT`, `BeaconPort_i` | game port, beacon port |

opengsq reads both with its Source query.

### Service port

TCP, lines of text, **no login**. `-ShutDownServicePort=<port>` opens it on 127.0.0.1 only; `-OperationAddr=<address>:<port>`, which no guide mentions, opens it
elsewhere.

```
< "Welcome to server\r\n\r\n"
> "queue\n"
< "max player=8, queue threshold=8, max queue=50, queue size=0, reserved=0, lobby player=0, travel players=0, game players=0, gm num=0\r\n\r\n"
> "stat npc\nexec lanpilot-1\n"
< "0\r\n\r\n" "lanpilot-1  failed!\r\n\r\n"
```

- **The end of an answer is `\r\n\r\n`.** Several commands can come together; they run in order.
- Some mistakes get no answer (`stat foo`, `acct`, `exec` without more). `exec` repeats its text, so a made-up one behind a command marks the end.
- **One connection at a time.** The next one is accepted, but greeted only when the first has closed. An idle one stays open (75 seconds tried).
- **An empty line closes the connection.** So do not end lines with `\r\n\r\n`.
- **A line of 1000 characters leaves the port dead** until the server is started again: connections are accepted and never greeted. 700 worked.
- Upper and lower case do not matter. The server drops `"`, `|` and everything outside ASCII, and `?` at the beginning.

| Command | Answer |
|---|---|
| `queue` | see above |
| `queue setmaxplayer <n>`, `setmaxqueue <n>`, `setthreshold <n>` | `ok` |
| `queue pri <account>` | `ok`; lets somebody pass the queue (read in the program) |
| `queue push`, `pushf`, `popf` | not tried |
| `stat player`, `charater` (sic), `npc`, `supply`, `construction`, `vehicle`, `resource` | a number |
| `save` | `save complete`, after one to three seconds |
| `acct state <account>` | `unknown` for somebody who is not there |
| `acct kick <account>` | `ok`, also for somebody who is not there |
| `exec <command>` | runs a command of the engine: `<command>  succeed!` or `<command>  failed!`, never its output |
| `shutdown` | saves the world and ends the server |
| `shb`, `disable` | `error, cmd args must be above 0.`; about the server's watchdog and a part of it (read in the program) |
| anything else | `unsupport command` |

There is no command that lists the players, and none for a message. `exec servertravel <map>` with an unknown map left the server without an answer for good.

Recorded for seven minutes: Steam's servers (TCP 27019–27022 and HTTPS), other HTTPS and HTTP, no UDP. The program also keeps trying a private address
(192.168.…, TCP 5021), probably left behind by its makers.
