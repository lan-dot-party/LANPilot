# Killing Floor 2 and Chivalry: Medieval Warfare: Steam query, LAN beacon, WebAdmin and RCon

Measured on 2026-12-31 and 2027-01-01 on Linux with one server each, Killing Floor 2 (engine build 10897) and Chivalry (engine version 10246), without anybody playing. A test
client joined as a player. Addresses are `192.0.2.x`, names and Steam ids are changed. What is only read in the games' scripts is marked as such.

| Game | Port | Protocol | Purpose |
|---|---|---|---|
| Killing Floor 2 | 7777/UDP (`-Port`) | Unreal Engine 3 | game |
| | 27015/UDP (`-QueryPort`) | A2S_INFO | status, without a password; silent in LAN mode |
| | 8080/TCP (`ListenPort` in `KFWeb.ini`, `-WebAdminPort`) | HTTP | WebAdmin, off by default |
| Chivalry | 7777/UDP (`-Port`) | Unreal Engine 3 | game |
| | 27015/UDP (`-QueryPort`; LinuxGSM 7779) | A2S_INFO | status, without a password; silent in LAN mode |
| | 27960/TCP (`RConPort` in `[AOC.AOCRCon]`) | its own RCon | remote console, always on |
| both | 14001/UDP | Unreal Engine 3 LAN beacon | search in LAN mode (`?bIsLanMatch=true`) |

**opengsq:** the Steam query works with `Source`. The class `UDK` can read Chivalry's beacon with the three changes below. Neither the WebAdmin nor the RCon is there.

## Steam query

Both answer A2S_INFO at once, without a challenge:

| Field | Killing Floor 2 | Chivalry |
|---|---|---|
| folder | `kf2` | `chivalrymedievalwarfare` |
| game | `Killing Floor 2` | `Chivalry: Medieval Warfare` |
| map | `KF-BIOTICSLAB` (upper case) | `aoctd-frigid_p` (lower case) |
| version | `1150` | `1.0.0.1` |
| password flag | right | **0 although a password is set** |
| extra data: port | the game port | the game port |
| keywords | `d:4,e:1,a:0,l:0,…` | binary data |

The app number is 0 in both. Chivalry's map tells its game type: `AOCTO` Team Objective, `AOCTD` Team Deathmatch, `AOCLTS` Last Team Standing, `AOCFFA` Free For All,
`AOCKOTH` King of the Hill, `AOCCTF` Capture the Flag, `AOCDUEL` Duel.

## LAN beacon of Chivalry

The same beacon as Unreal Tournament 3 and TOXIKK, with another version. The query goes to UDP 14001 as a broadcast, 16 bytes, all numbers with the most significant byte
first:

```
07  01  4D 57 07 DB  "SQ"  <8 random bytes>
```

- **Version 7** (UT3: 5), platform 1, and the game id of UT3 (`4D 57 07 DB`). Of the versions 1 to 10 and the platforms 0, 1, 2, 4, 8 and 16 only this pair is answered.
- The answer goes to port 14001 of the network's broadcast address, whatever port the query came from, and begins with `07 00 4D 57 07 DB "SR"` and the same random bytes. The
  platform is **0**, not the 1 of the query, because this server runs on Linux.

```
C0 00 02 05                       address (an example; the measured server sent 0.0.0.0)
00 00 1E 61                       game port 7777
00 00 00 1F 00 00 00 00           free places: public 31, private 0
00 00 00 20 00 00 00 00           all places: public 32, private 0
00 01 01 01 01 01 01 01 00        nine flags
00 × 8                            owner's id
00 00 00 0D "LANPilot test"       name
00 00 00 00                       number of settings with a fixed choice
00 00 00 0F                       number of properties, each: id (4), type (1), value, 1 byte
50 00 00 00 04 00 00 00 0E "aoctd-frigid_p" 02      the map, in lower case
00 00 00 00 00 00                                   an empty one
50 00 00 01 01 00 00 00 04 02 …
```

- To read it with opengsq's `UDK`: `packet_version = 7`, `game_id = 0x4D5707DB`, and accept platform 0 in the answer. The map is property `0x50000000`; opengsq looks for UT3's
  `0x40000001`.
- Players = all places minus free places. Bots are not counted.
- UT3 servers answer queries of version 5 only, so one search does not find both.

**Killing Floor 2** listens on UDP 14001 in LAN mode too, but no query was answered: neither the id from its configuration (948179132) with versions 0 to 63 and platforms 0, 1 and
255, nor Chivalry's.

## Chivalry RCon

The makers described it in 2013: <https://tornbannerjira.atlassian.net/wiki/display/CHIVCOM/RCon+Protocol>. A message in either direction:

```
<type: 2 bytes> <length of the data: 4 bytes> <data>          most significant byte first
```

A text is its length (4 bytes) and UTF-8 without a final zero. A player is the 64-bit Steam ID.

### Login

```
< 00 00  00 00 00 0E  00 00 00 0A "BAPOOTYZIH"                 SERVER_CONNECT with a challenge of ten letters
> 00 02  00 00 00 2C  00 00 00 28 "DC4DBBB7…"                     PASSWORD: 40 hex digits, here for the password "Secret1"
< 00 01  00 00 00 00                                           SERVER_CONNECT_SUCCESS
```

The digits are SHA-1(admin password + challenge). What the description does not say:

- The password is `AdminPassword` in `[Engine.AccessControl]`. `RConPassword`, a name that is in the program, is not used. **An empty admin password is accepted**: SHA-1 of the
  challenge alone then logs in (read in the script).
- The digits must be **upper case**; lower case is a wrong password.
- The PASSWORD message must arrive **in one piece**: the server closes the connection if the first thing it reads is not exactly 50 bytes long.
- It has to arrive within two seconds of the server's own time. A server that stands still in between, for example while a player joins, closes the connection although the
  password is right.
- The answer to a wrong password is the end of the connection. There is no ban.
- Of every character of the password only the lower byte counts (read in the script).
- **One connection at a time.** Another one is accepted and closed at once, without a byte.
- After a map has begun to load, and while a player joins, the greeting takes up to 3.5 seconds.

### After the login

One message per entry, all at once, without an end mark:

```
< 00 04 …  01 10 00 01 00 00 00 01  00 00 00 04 "Anna"         PLAYER_CONNECT, for everybody on the server
< 00 09 …  00 00 00 13  00 00 00 0F "AOCFFA-Arena3_p"          MAP_CHANGED: place in the rotation, name
< 00 0A …  00 00 00 10 "AOCTO-Hillside_P"                      MAP_LIST, once per map of the rotation
```

- Bots, and the characters of some maps ("Filthy Peasant"), are players with the id 0.
- **MAP_CHANGED is not the running map.** The server looks its map up once after it was started and never again. If that map is not in the rotation the place is -1 (`FF FF FF FF`)
  and the name empty. The message that comes with a change names the same old map. Ask the Steam query or the beacon.
- The connection survives a change of the map.

### Events and commands

| Type | Name | Data | Notes |
|---|---|---|---|
| 3 | PLAYER_CHAT | id, text, team (4) | from the server |
| 5 | PLAYER_DISCONNECT | id | also for every bot at a change of the map |
| 6, 7 | SAY_ALL, SAY_ALL_BIG | text | both looked the same to the test client: a line in the chat |
| 8 | SAY | id, text | to one player (not tried) |
| 11 | CHANGE_MAP | text | an address: `AOCTO-Hillside_P`, with options behind `?`; `?restart` loads the running map again |
| 12 | ROTATE_MAP | – | the next map of the rotation |
| 13 | TEAM_CHANGED | id, team (4) | from the server |
| 14 | NAME_CHANGED | id, text | comes just before the PLAYER_CONNECT of somebody new; bots who join later send only this one |
| 15 | KILL | id, id, **weapon (text)** | the description leaves out the weapon |
| 16 | SUICIDE | id | not seen |
| 17 | KICK_PLAYER | id, reason | |
| 18 | TEMP_BAN_PLAYER | id, reason, seconds (4) | not tried |
| 19 | BAN_PLAYER | id, reason | Steam ID and address |
| 20 | UNBAN_PLAYER | id | |
| 21 | ROUND_END | winning team (4) | not seen |
| 22 | PING | id, ping (4) | not seen; the test client reports none |

- Commands are not answered. MAP_CHANGED follows a CHANGE_MAP at once, if the server accepts it; nothing does while it is already changing.
- **A kick only asks the client to leave.** The server tells the client that it was kicked and goes on serving it. PLAYER_DISCONNECT comes when it has really left.
- A map the server does not have makes it load the next one of the rotation.
- **SAY_ALL with more than 50 characters** is cut at the last space before the 51st. If there is none, the server's loop does not end; the message was lost, and the server went on
  after about a second. Send at most 50 characters at a time.
- `?NumPlay=<n>` in a CHANGE_MAP brings bots, one per second. The server appends its first number to every later address, and the last one counts.

## Killing Floor 2 WebAdmin

The WebAdmin of Unreal Tournament 3 with other pages. HTTP, one request per connection, one byte per character (ISO-8859-1), HTTP Basic with the user `Admin`. A request without valid
credentials gets the login form with status 200, not 401. The server sets a cookie `sessionid`; send it back, or every request opens a new session.

| Page under `/ServerAdmin` | Use |
|---|---|
| `GET /current/info` | status; `/current` answers with a redirect (302) to it |
| `GET /current/players` | players, each with a form that holds `playerid` and `playerkey` |
| `POST /current/players` | `playerid`, `playerkey`, `action` = `kick`, `banid`, `banip` or `sessionban` |
| `GET /current/change` | form with game types, maps, mutators and the options of the running address (`urlextra`) |
| `POST /current/change+data` | `ajax=1`, `gametype`: the maps of a game type. The `+` is part of the path; UT3 has `change/data` |
| `POST /current/change` | `gametype`, `map`, `mutatorGroupCount`, `urlextra`, `action=change` |
| `POST /current/chat` | `message`, `teamsay=-1` |
| `GET`, `POST /settings/maplist` | the active map cycle; to save: `maplistidx`, `mapcycle` (one map per line), `action=save` |
| `POST /console` | `command`; the answer is in the element `consoleResults`, below the repeated command |

```html
<dt>Server Name</dt> <dd>LANPilot test</dd>
<dt>Game type</dt>   <dd title="kfgamecontent.KFGameInfo_Survival">Survival</dd>
<dt>Map</dt>         <dd title="KF-BIOTICSLAB">Biotics Lab</dd>
<dt>Wave</dt>        <dd>0/4</dd>
<dt>Players</dt>     <dd>0/6</dd>
```

- The names for a change are in the `title`, but written differently: the forms use `KFGameContent.KFGameInfo_Survival` and `KF-BioticsLab`. The server does not mind.
- The key of a player: `256_0x0110000100000001_24.2664`, a number, the Steam ID in hex digits and the time of joining.
- A change is answered with "Changing the current game with the following url:". The WebAdmin is gone after about four seconds and back after ten to twelve.
- A field of more than 4096 characters is treated as if it had not been sent (`MaxValueLength`, `MaxLineLength` in `KFWeb.ini`).
- **A kick only asks the client to leave**, as in Chivalry; the page goes on listing the player until then.
- `getall KFGameInfo MapCycleIndex` in the console gives the place of the map the server chose last from the cycle, -1 before the first time.
