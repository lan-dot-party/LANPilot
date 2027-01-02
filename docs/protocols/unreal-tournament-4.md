# Unreal Tournament 4: search in the LAN, beacon, joining, Rcon

Measured on 2027-01-01 with the Linux server of version 3525360 (Unreal Engine 4.15) and a client written for it; names of functions come from the symbols in the server's program. Nothing was copied from the engine's source.
opengsq does not know the game. The first three sections apply to other games of Unreal Engine 4 as well, with other numbers; the engine has changed details between versions.

| Port | What |
|---|---|
| 7777/UDP (`-port=`) | the game |
| 7787/UDP (`ListenPort` of `OnlineBeaconHost`) | beacons: questions without joining |
| 14808/UDP | search in the LAN, always this port, only with `-Lan` |

**For a status without a password** the LAN search is the simplest way, if broadcasts arrive. Over unicast only the beacon works, and it needs the packets of a real connection.

## Search in the LAN

16 bytes, all numbers big endian:

```
0a  ff  00 00 05 39  53 51  4c 41 4e 50 49 4c 4f 54
|   |   |            |      eight bytes that come back
|   |   |            "SQ"; an answer has "SR"
|   |   number of the game: 1337
|   platform: any
version
```

- It works as a broadcast and for a single address. With several servers on one machine a question to the address reaches only one.
- **The answer always goes to 255.255.255.255:14808**, whoever asked. To receive it, bind a socket with `SO_REUSEADDR` to exactly that address and port. Compare the eight bytes: answers to others arrive, too.
- 1337 is a default that other games may use. `GameMode` tells them apart.

```
< 0a 01 00 00 05 39 53 52 4c 41 4e 50 49 4c 4f 54       as above
  00 00 00 20 "0698…"                                   owner; texts have a length of four bytes and no null
  00 00 00 14 "[DS]example-2713975"                     machine and number of the process
  00 00 00 00  00 00 27 10                              free places, no use
  00 00 00 20 "0699…"                                   session
  c0 00 02 0a  00 00 1f 26                              address, port of the game
  00 00 27 10  00 00 00 00                              places, no use
  01 01 01 00 01 01 00 01 00 00                         ten flags
  0f 4c 35 bf                                           version
  00 00 00 18                                           number of settings
  00 00 00 0a "BeaconPort"  01  00 00 1f 27  02         name, type, value, and a byte without use
  00 00 00 08 "GameMode"    06  00 00 00 25 "/Script/UnrealTournament.UTDMGameMode"  03
  …
```

Types: 1 number (4 bytes), 6 text, 9 truth (1 byte). Settings worth reading: `BeaconPort`, `GameMode`, `GameName` ("Deathmatch"), `MapName`, `UT_SERVERNAME`, `UT_PLAYERONLINE` (people without bots), `UT_SPECTATORSONLINE`, `UT_MAXPLAYERS`,
`UT_MAXSPECTATORS`, `UT_SERVERFLAGS` (1: password), `UT_MATCHSTATE` (`WaitingToStart`, `InProgress`, `WaitingPostMatch`, `MapVoteHappening` …).

**Pitfall:** the settings are renewed when somebody joins or leaves, otherwise up to a minute late. After a map change on an empty server they describe the map before.

## Packets

Values are written bit by bit, the lowest bit of a byte first. Three ways to write a number: `n bits`; `below N`, as many bits as a number smaller than N needs, leaving out a bit that could only make it too large; `packed`,
groups of eight bits of which the lowest says whether another one follows and seven are the number. A text is a length of 32 bits (negative: UTF-16) and characters with a null. An object is a packed number.

**Handshake.** The first packet of the client is the bit 1, then 193 bits 0, then the end bit 1 (25 bytes). The server answers in the same form, with a cookie in the 193 bits. The client sends the packet back unchanged. There is no further answer: the next packets are ordinary ones.
Until then the server keeps nothing about the client. Repeat if nothing comes.

**Every other packet:**

```
1 bit 0 | 14 bits number of the packet | acknowledgements and bunches | 1 | 1
acknowledgement:  1 | 14 bits number | 1 bit: 8 bits follow (how long the server took) | packed (kB/s)
bunch:            0 | header | payload
```

The two end bits are followed by zeros up to the byte. Header of a bunch:

| Field | Size | |
|---|---|---|
| control | 1 | then: opens 1, closes 1, and if it closes: dormant 1 |
| paused | 1 | |
| reliable | 1 | |
| channel | below 10240 | 0: control, others: one object each |
| names, mapped, partial | 3 × 1 | |
| sequence | 10 bits | only if reliable; counts per channel |
| first, last | 2 × 1 | only if partial |
| kind of channel | below 8 | only if reliable or opening: 1 control, 2 object |
| length | below 4096 | in bits |

- Reliable bunches have to be put in order per channel; the server repeats them in new packets until they are acknowledged. At most 512 bytes per packet.
- **Parts:** the payloads are simply joined. Every part marked `names` starts with names of its own, which have to be read before joining. The mark `mapped` can be on a later part, but its list (16 bits count, packed numbers) is at the beginning of the whole.
- **Names:** 1 bit 0, 32 bits count, then each: packed number of the object; 8 bits flags; if flag 1: the same for the object around it (ends with number 0), then the text, and with flag 4 another 32 bits. The server tells a name once per connection.

## Joining

The control channel carries messages: 8 bits kind, then values. The client opens it with `Hello`.

| | Kind | Content |
|---|---|---|
| > | 0 Hello | 8 bits 1, 32 bits version **3525360** |
| < | 2 Upgrade | 32 bits; another version is needed |
| < | 3 Challenge | text |
| > | 5 Login | text "0", text with options, 32 bits 0 (no account) |
| < | 6 Failure | text: `NOTLOGGEDIN` (no `-Lan`), `NEEDPASS`, `BANNED`, `Server full.` |
| < | 1 Welcome | path of the map, class of the game type, text |
| > | 4 Netspeed | 32 bits, e.g. 30000 |
| > | 9 Join | nothing |

Options: `?Name=Example?VersionCheck=1?SpectatorOnly=1?Password=…`. Without `VersionCheck=1` the server asks to update. To leave, close channel 0; a client that vanishes keeps its place for a while.

The number of an account could be written into the login, and the server would not check it. Do not do that: it would be pretending to be somebody else.

## Objects

A bunch that opens a channel starts with the number of the object. If it is even, there follow: the number of what it was made from (its name is among those told), then optional place, direction, size and speed (each: 1 bit, then the value; a vector is `below 24` bits n, then
three numbers below 2^(n+2); a direction three times 1 bit and 16 bits). An odd number is a part of the map.

Then, and in all later bunches, come blocks: 1 bit properties, 1 bit "about the object itself", packed length, content.

- **Calls** (first bit 0): number of the function `below (fields + 1)`, packed length, parameters. A parameter is 1 bit "is there" and the value; a truth is its bit alone. Unknown calls can be skipped because of the length.
- **Properties** (first bit 1): 1 bit 0, then packed number and value, in rising order, up to the number 0. **Values have no length**, so reading ends at the first number whose type is not known.

| Made from | Number: property |
|---|---|
| every object | 5: owner (object) |
| `Default__UTPlayerState` | 16 score (float), 17 ping (8 bits, in 4 ms), 18 name, 19 number of the player (32 bits), 20 from the map before, 21 bot, 22 has left, 23 watches now, 24 came to watch (1 bit each), 25 start time (32 bits) |
| `Default__UTGameState`, `Default__UTCTFGameState` … | 16, 17 (objects), 18 (1 bit), 19 (float), 20 state of the match, 21 seconds (32 bits) |

Values at their default are not sent. The state of the match is a name: 1 bit 0, text, 32 bits (1 bit 1 and a packed number for names of the engine). Your own entry is the one whose owner is the number of your controller.

## Beacon: status without joining

Connect to the beacon's port in the same way, handshake included. After `Hello` the server sends 25 `BeaconWelcome`; answer with `Netspeed` and 26 `BeaconJoin` (text `UTServerBeaconClient`, 32 bits 0); the server sends 27 `BeaconAssignGUID`; answer with
28 `BeaconAck` (the text again). Then it opens a channel with an object of 27 fields. Call 22 (`ServerRequestInfo`, no parameters); the answer is call 16 (`ClientReceiveInfo`): 1 bit 1 and five texts. It takes a tenth of a second.

```
"Goal Score\t0\tTime Limit\t10\tAllow Overtime\tTrue\t"
"Genghis\t0\tnone\tKraagesh\t0\tnone\t"                  name, score, account
"Test"                                                    name of the server
"DM-Underland"
"/Script/UnrealTournament.UTGameMode"                     always this, not the game type
```

- Bots and people without an account look the same (`none`). Spectators are missing.
- In Capture the Flag `Time Limit` is the seconds of one half: `?TimeLimit=7` is told as 210.
- While the server loads a map nothing answers.

## Rcon

After joining, the first object is your controller, `Default__UTPlayerController`, with 189 fields. Calls to the server:

| Number | Function | Parameters |
|---|---|---|
| 100 | `ServerRconAuth` | password |
| 102 | `ServerRconExec` | console command |
| 103 | `ServerRconKick` | name or account, ban (truth), reason |
| 104 | `ServerRconMessage` | to whom (empty: all), text |
| 110 | `ServerSay` | text, team only (truth); from a spectator only spectators see it |
| 161 | `ServerRconMap` | map |
| 162 | `ServerRconNextMap` | map |

And from the server: 56 `ClientTravelInternal` (a map change begins; address), 92 `ClientReturnToLobby` (you were kicked), 93 `ClientSay` (speaker, text, kind; answers of the Rcon have no speaker), 129 a match is over.

```
> 104 "" "Hello"
  00 …                     blocks: 0 1, packed length, 104 below 190, packed length, 0 | 1 "Hello"
< "Rcon authenticated!"                     or "Rcon password incorrect or unset", "Rcon not authenticated"
< "Next map set to /Game/…/DM-Chill"        or "Rcon … doesn't exist"
```

- Commands run without an answer. To find out whether the server has a map, use 162 with the **full path**; it also becomes the next map. With a short name the server searches its disk and stands still for eight seconds.
- 161 takes no options. `servertravel <path>?Game=TDM?TimeLimit=10?GoalScore=20?BotFill=4?Difficulty=3` through 102 does. Options stay for later maps; an empty one (`?TimeLimit=`) brings the default back.
- 103 removes **everybody** with the name, and with `INVALID` everybody without an account. A ban only works for accounts.
- **Do not change the map within about 30 seconds after a match**, unless the server has `bSkipReportingMatchResults=True` ([why](../games/unreal-tournament-4.md#a-map-change-after-a-match-can-end-the-server)).
