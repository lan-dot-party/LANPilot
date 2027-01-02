# Spark engine: Natural Selection 2 and NS2: Combat

Measured on 2027-01-01 on Linux, Natural Selection 2 build 347 and NS2: Combat build 20150917, with bots and without people. Addresses are `192.0.2.x`. What is only
read in the games' scripts is marked as such.

| Port | Protocol | Purpose |
|---|---|---|
| 27015/UDP (`-port`) | the engine's own | game |
| game port + 1, 27016/UDP | A2S_INFO | status, without a password; silent with `-hidden` |
| 80/TCP (`-webport`; LinuxGSM 8080) | HTTP | web interface, only with `-webadmin` |

**opengsq:** the Steam query works with `Source` on the port above the game port. The web interface is not there.

## Steam query

A broadcast to the query port is answered, too. Natural Selection 2 sends a challenge first (`FF FF FF FF 41` and four bytes, to be repeated behind the query); Combat answers at
once.

| Field | Natural Selection 2 | NS2: Combat |
|---|---|---|
| folder | `Natural Selection 2` | `ns2combat` |
| game | `Natural Selection 2` | `Combat` |
| app number | 4920 | 0 |
| map | `ns2_summit` | `co_core` |
| players | people only | people only |
| bots | the bots, **not** part of the players as in Source games | 0 |
| password flag | right | right |
| extra data: port | the game port | the game port |
| keywords | `347\|ns2\|R\|221\|0\|…` (build, game, …) | `20150917\|combat\|V\|144\|…` |

Natural Selection 2, as it came (the server's Steam id set to zero):

```
FF FF FF FF 49 11
"LANPilot test" 00  "ns2_summit" 00  "Natural Selection 2" 00  "Natural Selection 2" 00
38 13                 app 4920
00 10 00              players 0, places 16, bots 0
6C 6C 01 01           dedicated, Linux, password, VAC
"1.0.0.0" 00
B1                    extra data: port, Steam id, keywords, game id
31 1F                 game port 7985
00 00 00 00 00 00 00 00
"…keywords…" 00
38 13 00 00 00 00 00 00
```

A2S_PLAYER came back empty although bots played. A2S_RULES of Natural Selection 2 has `tickrate`, `ent_count`, `AverageSkill`, the mods (`mods[000]`, hexadecimal, tab between
them) and the names of each team (`t1[000]` marines, `t2[000]` aliens), bots included.

## Web interface

`GET /` or form `POST /`, one parameter `request`, JSON as the answer.

**Login:** HTTP Digest (`qop="auth"`, MD5, the realm is the value of `-webdomain`):

```
HTTP/1.1 401 Unauthorized
WWW-Authenticate: Digest qop="auth", realm="192.0.2.5", nonce="1798762180"
```

No lockout after six wrong passwords. Natural Selection 2 also knows a token in a header (`-webtoken`) and a limit to one address (`-webreqip`); both are read in the
program, not tried.

**Combat closes the connection after every answer and does not say so**, also after the 401. A client that keeps connections sends its second request into a dead one and
gets "server disconnected", sometimes or always depending on the timing. Open a new connection for every request: then 1,000 of 1,000 worked.

| `request` | Answer |
|---|---|
| `json`, or anything unknown | the status, see below |
| `getmaplist` | `[{"name": "ns2_summit", "modId": "0"}, …]`, all maps the server has; `modId` is the Steam Workshop number in hexadecimal (scripts) |
| `getmapcycle` | `{"mode": "order", "time": 30, "maps": ["ns2_veil", …]}`; `mode` may be `random`, `time` is in minutes |
| `setmapcycle` with `data=<JSON>` | empty; the list counts at once and is saved as `MapCycle.json` |
| `getchatlist` | the last 20 messages: `{"id": 2, "player": "Admin", "message": "…", "steamId": 0, "team": 0, "teamOnly": false}` |
| `getbanlist` | `{"name": "Unknown", "id": 12345, "reason": "…", "time": 0}`; `time` is when the ban ends, 0 for never |
| `getperfdata` | one entry per minute, the last 30: `{"time": 1798761671, "players": 0, "tickrate": 60.04, "ent_count": 111}` |
| `getinstalledmodslist`, `getreservedslots` | mods; `{"amount": 0, "ids": []}` |

An entry of the map cycle can also be an object, `{"map": "ns2_x", "mods": ["4b430cc"]}` (scripts); the cycle as a whole may have `mods`, too. Natural Selection 2 answers a
POST that is too long with 413 (400 maps went through, 1,500 did not); Combat took 4,000.

The status, shortened:

```json
{"server_name": "LANPilot test", "map": "ns2_summit", "uptime": 73, "players_online": 3, "marines": 1, "aliens": 2,
 "marine_res": 60, "alien_res": 60, "frame_rate": 59.97, "game_started": false, "game_time": 0, "cheats": "false", "devmode": "false",
 "webdomain": "0.0.0.0", "webport": "8086",
 "player_list": [{"name": "[BOT] Loki", "steamid": 0, "isbot": "true", "team": 2, "iscomm": false, "score": 0, "kills": 0,
                  "assists": 0, "deaths": 0, "resources": 15, "ping": 0, "ipaddress": "0.0.0.0"}]}
```

- `uptime` counts from the start of the *map*. `isbot`, `cheats` and `devmode` are texts. Teams: 0 ready room, 1 marines, 2 aliens, 3 spectators.
- `steamid` is the account number, the one behind `[U:1:…]`, and 0 for bots.
- Combat has no `game_started` and `game_time`. The number of places is nowhere.

**While a map loads**, every request gets 200 and a page instead of JSON; a wrong password still gets 401:

```html
<html><head><meta http-equiv='refresh' content='5'></head><body>Loading server...
```

## Console commands

`GET /?request=json&command=Send&rcon=<command>`; the value of `command` does not matter. The answer is the status again. What the command prints is only on the server's own
console, so there is no way to see whether it exists.

- **More than 32 words behind the command's name, and it is dropped** without a word. The length does not matter (3,900 characters went through).
- Line breaks and tabs count as spaces; `;` and `&&` are text. One request is one command.
- Quotation marks do not hold words together, so a player whose name has a space can only be named by account.

| Command | Measured |
|---|---|
| `sv_changemap <map>` | loading begins after 0.3 to 0.5 seconds. Unknown map: Natural Selection 2 loads the next one of its cycle, Combat does nothing |
| `cyclemap` | the map behind the running one |
| `sv_reset` | begins the round again |
| `sv_say <text>` | message to everyone, cut after 120 characters |
| `sv_kick <account> [reason]` | with two that fit, the last one goes; 0 removed a bot |
| `sv_ban <account> <minutes> [reason]`, `sv_unban <account>` | 0 minutes: for good; also for accounts that are not there |
| `addbots <number>`, `removebots <number>` | at once. In Combat the bots are gone within two seconds while nobody plays |
| `sv_maxbots <number>` | fills up with bots to that many, only while people play (scripts) |
| `quit`, `exit` | nothing |

## The next map

When a round ends and `uptime` is at least `time` minutes, the server loads the next map 30 seconds later. In the order "order", **Natural Selection 2 (build 347) then takes the first map of the
list, whatever map ran**: the script calls the function for the next map without telling it the current one. Somebody who wants the maps in order has to put the next one in front, with
`setmapcycle`, after every change.
