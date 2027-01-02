# San Andreas: SA-MP, open.mp and Multi Theft Auto

Measured on 2027-01-01 with the Linux servers SA-MP 0.3.7-R2, open.mp 1.6.7.3218 and Multi Theft Auto 1.6 (build 24159), with bots on the first two and without people on all three.
The SA-MP query has been described by its makers and in wikis; the order of the packets, the missing answers and the differences of open.mp are measured here.

## SA-MP and open.mp

One UDP port for the game, the query and RCON, 7777 by default. All numbers are little-endian, texts Windows-1252 (what the players' language uses).

```
> 53 41 4d 50  c0 00 02 0a  61 1e  69                 "SAMP", 192.0.2.10, port 7777, "i"
< 53 41 4d 50  c0 00 02 0a  61 1e  69  01 03 00 32 00 ...
```

- A question is `SAMP`, the server's address (4 bytes) and port (2 bytes), and a letter. The answer repeats these eleven bytes.
- **Neither server looks at address and port**: six zeros work as well. So does a broadcast: `SAMP`, six zeros and `i` to the network's broadcast address, UDP 7777, finds the servers in the LAN.
- `query 0` in `server.cfg` (`enable_query` in open.mp) switches the query off.

| Letter | Answer |
|---|---|
| `i` | password needed (1 byte), people (2), places (2), then three texts with a length of 4 bytes: server name, title of the game mode, language |
| `r` | number of rules (2), then name and value, each with a length of 1 byte |
| `c` | number of people (2), then name (length of 1 byte) and score (4, signed). Silent above 100 people, as documented by the makers |
| `d` | like `c` with the player's number (1) in front and the ping (4) behind. **open.mp never answers it** |
| `p` and 4 bytes | the same back |
| `x` | RCON, below |

Example of `i`, 0 people, 47 places:

```
< ... 69  01  00 00  2f 00  0e 00 00 00 "My LAN server!"  0d 00 00 00 "Grand Larceny"  00 00 00 00
```

- **Bots (NPCs) are in none of these lists**, and each of them takes one off the number of places.
- The title is what the running game mode calls itself. Nothing in the answers names its file.
- Telling the two servers apart: the rule `version` is `0.3.7-R2` or starts with `omp`.

### RCON

```
> "SAMP" address port  78  06 00 "secret"  07 00 "players"          length and password, length and command
< "SAMP" address port  78  0f 00 "ID\tName\tPing\tIP"
< "SAMP" address port  78  17 00 "3\tAnna\t19\t192.0.2.20"
```

- Needs `rcon_password`, in open.mp also `rcon 1` in `server.cfg` or `rcon.enable` in `config.json`. Otherwise there is no answer at all.
- **Every printed line is a packet of its own. A command that prints nothing gets no answer**, and neither does one that SA-MP does not know. Send a `p` packet behind the command: the server works through its packets
  in order, so the `p` that comes back marks the end. 400 out of 400 times no line came after it.
- Some lists end with an empty line, `players` does not. Nobody there: `players` prints nothing.
- A wrong password gets `Invalid RCON password.` and a line in the server's log; no ban was seen.
- SA-MP cuts commands off after 250 bytes.
- **Everything printed also goes into the server's log.** Typing a setting alone or `varlist` writes its value there, with `rcon_password` in plain text. Do not poll with them.
- Password and commands cross the network in plain text.

| Command | SA-MP | open.mp |
|---|---|---|
| `players` | number, name, ping, address, separated by tabs; **bots as well** | the same; its bots have the ping 4294967295 |
| `kick 3` | `Anna <#3 - 192.0.2.20> has been kicked.`, a wrong number prints nothing | `Anna<# 3 - 192.0.2.20> has been kicked.` |
| `ban 3` | `… has been banned.`, by address, kept in `samp.ban` | the same, kept in `bans.json` |
| `say text` | nothing; the game shows `* Admin: text` | the same |
| list of game modes | `gamemode0` … `gamemode15`, one setting each: `gamemode1 = "lvdm 1"  (string)`. The number is how often the mode is played; the first one is shown without it | `pawn.main_scripts = "grandlarc 1 lvdm 1" (strings)` |
| `changemode lvdm` | prints nothing, see below | the same |
| `gmx` | the next mode of the list; `changemode` does not move the place in the list | not measured |
| unknown command | nothing | `Unknown command or variable: …` |

**Changing the game mode** takes 12.2 seconds on both, whatever the mode. SA-MP is completely silent from 0.4 seconds after the command until the new mode runs. open.mp goes on answering, with the old title until
the new mode runs. If `gamemodes/<name>.amx` does not exist, both stay with the old mode without a word; SA-MP then goes on answering, which is how to notice. Modes need not be in the list. Bots stay on the server.

### opengsq

`Samp` in opengsq reads `i`, `d` and `r` with the same layouts. `get_players()` fails on open.mp, which does not answer `d`; `c` works on both. RCON is not in opengsq.

## Multi Theft Auto

| Port | What |
|---|---|
| 22003/UDP (`serverport`) | the game |
| 22126/UDP (always `serverport` + 123) | status query (All-Seeing Eye), no password |
| 22005/TCP (`httpport`, with `httpserver` 1) | HTTP server: downloads for the players, and functions of the resources |
| 34219/UDP | search in the LAN |

`ase 0` keeps the server out of the public list; the status query and the search in the LAN go on working. `donotbroadcastlan 1` is said to switch the search off (not tried).

### Search in the LAN

```
> 4d 54 41 2d 43 4c 49 45 4e 54 20 31 2e 36 00             "MTA-CLIENT 1.6\0" to UDP 34219, also as a broadcast
< 4d 54 41 2d 53 45 52 56 45 52 20 32 32 31 32 36 00       "MTA-SERVER 22126\0": the port of the status query
```

Version and final zero have to be there: `1.5` or no zero gets no answer. Nobody seems to have written this down; it was read in the server's program.

### Status query

One letter as the question. Texts have one byte in front that counts itself as well, so `04 6d 74 61` is `mta`.

| Question | Answer |
|---|---|
| `s` | `EYE1`, then the texts `mta`, game port, name, game type, map, version, `1` or `0` for a password, people, places; rules in pairs until the byte `01`; then the players |
| `b`, `r` | `EYE2`, `mta`, game port, name, game type, a text with the map and more separated by zeros, version; then people and places as one byte each, and names |
| `x` | `EYE3`, a shorter form |
| `v` | the version alone: `1.6` |

```
< "EYE1" 04 "mta" 06 "22003" 0f "My LAN server" 11 "Capture the Flag" 0b "ctf-canals" 04 "1.6" 02 "1" 02 "0" 03 "16" 01
```

- A player in `s` is a byte of flags (1 name, 2 team, 4 skin, 8 score, 16 ping, 32 time) and the texts for them.
- **Names come without their colours**: `#FF0000Anna` is sent as `Anna`, while the server's functions need the full name.
- Game type and map are titles, not the names of the resources (`Capture the Flag`, not `ctf`). They are free text that scripts can change; `None` without a map.
- The fifth text of `r` is `map`, `people/places`, build type, build number, two fields that are not readable text, the seconds since the start and, last, the **HTTP port**. The fields in the middle may contain anything but a zero.
- **More than five questions in six seconds and the server is silent for seven**, for the asking address. Found as constants in the program, and seen.
- opengsq reads `s` with its class `ASE`.

### Functions over HTTP

```
POST /mapmanager/call/getMapsCompatibleWithGamemode HTTP/1.1
Authorization: Basic …
Content-Type: application/json

["^R^ctf"]

HTTP/1.1 200 OK
content-type: text/html

[["^R^ctf-canals","^R^ctf-sewer"]]
```

- Every function that a resource exports with `http="true"` can be called. The arguments are a JSON list, the answer is the list of what the function returns. Resources are written `^R^name`, "nothing" is `0` or `false`.
- HTTP Basic with an account of the server (`addaccount name password` in its console), unencrypted. The account needs the right `general.http` in `acl.xml`.
- **Accounts in the group Admin are refused** with 401 and "Your IP address … is not associated with an authorized serial" unless their owner has played from the same address. Use an account outside that group.
- 401 also for functions that are not exported for HTTP. 404: the resource does not run. HTTP 200 with the text `error: not found`: it has no such function. HTTP 200 with `[]`, an empty list and not one in a list: the result was longer than 65535
  characters.
- **Twenty new connections in ten seconds, and the server ignores the address for a minute** (`httpdosthreshold`, exceptions in `http_dos_exclude`). Over one connection that stays open 60 calls went through in three seconds.
- An answer takes up to 45 ms, a frame of the server.

Functions of the resources that come with the server ([mtasa-resources](https://github.com/multitheftauto/mtasa-resources), MIT):

| Resource, function | What |
|---|---|
| `mapmanager/getCachedGamemodeList` | the game modes |
| `mapmanager/getMapsCompatibleWithGamemode(mode)` | its maps; an empty list for game modes without maps |
| `mapmanager/getRunningGamemode`, `getRunningGamemodeMap` | the resource, or `0` |
| `mapmanager/changeGamemodeByName(mode, map or false, true)` | `true` if the change begins. Names without `^R^` here. `true` at the end: also if the map wants another number of players. The new map runs after 0.3 to 1.5 seconds; for a moment there is none |
| `scoreboard/getScoreboardColumns`, then `getScoreboardRows` | the columns; rows like `["player", "#FF0000Anna", 3, 25]`, first players without a team, then each team as `["team", "Red", …]` followed by its players. The first call makes the server gather the rows, at most once a second |
| `webadmin/serverKickPlayer(name, reason)` | `false` if there is nobody with exactly this name |
| `webadmin/serverBanPlayer(name, reason, hours)` | by the serial of the game's installation; without hours for good |
| `runcode/httpRun(code)` | runs Lua code: `Command results: 2 [number], x [string]`, `Command executed!` or `Error: …`. Results come only for an expression; code that begins with `return` or has statements gets `Command executed!`. Needs the right `command.srun`, and once `aclrequest allow runcode all` in the server's console. Until then: `attempt to call a nil value` |

Kicking and banning did not need a right of their own: every account with `general.http` may do it. `admin/httpGetPlayerList`, which the resource announces, was not found on this server.

Sources: the three servers; for the search in the LAN and the limits of the query `deathmatch.so` of Multi Theft Auto; the Lua files of the resources. No code was taken over.
