# Soldat: admin console, file server

Measured on 2027-01-01 with the Linux server 2.8.2 (game 1.7.1), with bots. The meaning of the fields was compared with the source of the successor
[OpenSoldat](https://github.com/opensoldat/opensoldat) (MIT), which has the same layout with other lengths. opengsq does not know the game.

| Port | What |
|---|---|
| 23073/UDP (`Port`) | the game; answered no status query of any kind (Steam, All-Seeing Eye, GameSpy, Quake) |
| 23073/TCP (the same number) | admin console, with `Admin_Password` |
| 23083/TCP (game port + 10) | file server for maps, **with the status in clear text, no password** |

There is no search in the LAN.

## Admin console

Lines of text that end with `\r\n`, in clear text. Letters beyond ASCII are one byte each (taken for Windows-1252, not verified).

```
< Soldat Admin Connection Established.\r\n
> secret\r\n
< Welcome, you are in command of the server now.\r\n
< List of commands available in the Soldat game Manual.\r\n
< Server Version: 2.8.2\r\n
```

A wrong password: `Invalid password.\r\n`, and the connection is closed. There is no need to wait for the greeting.

- **A command begins with `/`.** The server repeats it with the sender's address, then it may print something:

```
> /limit 5\r\n
< /limit 5 (192.0.2.10)\r\n
< kill/point/capture limit changed to 5\r\n
> /map nope\r\n
< /map nope (192.0.2.10)\r\n
< Map not found (nope)\r\n
```

- A line without the slash is only repeated. Two words are exceptions: `SHUTDOWN` ends the server, `REFRESH` and `REFRESHX` return the status.
- **Answers have no end.** Send `REFRESHX` behind a command: the line `REFRESHX` is the end of the answer. Accept it only as a whole line; a player's chat can end with that word, but has the name in front.
- **Everybody who is logged in gets what happens in the game** (`(1) Anna killed (2) Ben with Ak-74`, `Next map: ctf_Ash`, chat), also between the repeated command and its answer. Read all the time or hang up;
  do not leave a connection open that nobody reads.
- Commands that only ask, such as `/limit` and `/timelimit`, show the value. **`/password` without a word does not**: it takes the password away.

### REFRESHX

The line `REFRESHX\r\n` and 1992 bytes, all numbers little-endian. First the players in 32 columns: **all** names, then all hardware ids, and so on, in the order of the score. Texts are
Pascal strings: one byte with the length, then always the full room.

| Offset | Bytes | What |
|---|---|---|
| 0 | 32 × (1 + 24) | name |
| 800 | 32 × (1 + 11) | hardware id, empty for bots |
| 1184 | 32 × 1 | team: 0 none, 1 Alpha, 2 Bravo, 3 Charlie, 4 Delta, 5 spectators, **255: no player here** |
| 1216 | 32 × 2 | kills |
| 1280 | 32 × 1 | flags |
| 1312 | 32 × 2 | deaths |
| 1376 | 32 × 4 | ping |
| 1504 | 32 × 1 | number of the player, for `/kick` |
| 1536 | 32 × 4 | IP address, 0.0.0.0 for bots |
| 1664 | 32 × 4, 32 × 4 | position x, y (float) |
| 1920 | 4 × 4 | positions of the two flags |
| 1936 | 4 × 2 | points of the teams |
| 1944 | 1 + 16 | running map, **cut off behind 16 letters** |
| 1961 | 4 | time limit in ticks, 3600 a minute |
| 1965 | 4 | time left in ticks |
| 1969 | 2 | score limit |
| 1971 | 1 | game type: 0 Deathmatch, 1 Pointmatch, 2 Teammatch, 3 Capture the Flag, 4 Rambomatch, 5 Infiltration, 6 Hold the Flag |
| 1972 | 1, 1 | places for players, for spectators |
| 1974 | 1 | password needed? **Was always 1**, also without one |
| 1975 | 1 + 16 | next map |

The end of an answer of a server with the map `ctf_Ash`, ten minutes, a limit of 10 flags and 32 + 10 places:

```
07 63 74 66 5f 41 73 68 00 00 00 00 00 00 00 00 00   "ctf_Ash"
a0 8c 00 00  03 88 00 00                             36000 and 34819 ticks
0a 00  03  20 0a  01                                 10, Capture the Flag, 32 + 10, 1
07 63 74 66 5f 42 32 62 00 00 00 00 00 00 00 00 00   "ctf_B2b"
```

`REFRESH` is older and shorter, `REFRESH\r\n` and 1188 bytes. By their lengths (not tried with players) these are names, teams, kills, deaths, pings (one byte each), numbers, addresses, points, map, time limit, time left, score limit, game type.

### Commands worth knowing

| Command | Effect |
|---|---|
| `/map <name>` | the map ends, and three to six seconds later the other one begins; names are case-sensitive |
| `/restart`, `/nextmap` | the same with the running map, with the next one of `mapslist.txt` |
| `/gamemode <0-6>` | begins at once with the first map of `mapslist.txt`; bots become spectators |
| `/limit <n>` | counts at once. With 0 the match ended at once and stood still |
| `/timelimit <minutes>` | counts from the next map on; 0 is no limit |
| `/addbot<1-4> <file>` | a bot for a team, `/addbot` without a number for games without teams; the name is that of a file in `bots` |
| `/setteam<0-5> <number or name>` | moves a player |
| `/kick`, `/ban <number or name>` | hit **everybody** whose number or name fits; a ban lasts 30 days |
| `/addmap`, `/delmap <name>` | change the list of maps, and the file at once |
| `/loadcon` | reads `soldat.ini` again and begins with the first map |

## File server

For the maps a player lacks. Requests are lines between `STARTFILES` and `ENDFILES`. One of the files is the status, without a password:

```
> STARTFILES\r\nlogs/gamestat.txt\r\nENDFILES\r\n
< STARTFILES\r\n
< 00 00 00 bc  logs/gamestat.txt\r\n      the length of the file, big-endian
< 00 00 00 bc  In-Game Statistics\nPlayers: 1\nMap: ctf_Ash\nGamemode: Capture the Flag\nTimeleft: 8:38\n
               Team 1: 1\nTeam 2: 0\nTeam 3: 0\nTeam 4: 0\n
               Players list: (name/kills/deaths/team/ping)\nTerminator\n0\n0\n1\n0\n
< ENDFILES\r\n
```

- Every player takes five lines. `Players` counts bots as well, and nothing tells them apart.
- The name of the server is not in it, neither is the number of places.
- How often the file is written, and whether `Allow_Download=0` closes the port, was not examined.
