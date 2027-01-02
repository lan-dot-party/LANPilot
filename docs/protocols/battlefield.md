# Battlefield 1942 and Battlefield Vietnam: remote console, GameSpy query

Measured on 2027-01-01 with the Linux servers 1.612 and 1.21, without people, in Co-op with bots. Nobody ever wrote the console's protocol down in full;
what is not visible from outside was read in the servers' programs, which still have their symbols, and then tried. Both games speak exactly the same.

| Port | What |
|---|---|
| 4711/TCP (the last value of `admin.enableRemoteConsole`) | remote console, off without that line |
| 23000/UDP (`game.gameSpyPort`, `game.gameSpyLANPort`) | GameSpy query, no password |
| 14567/UDP (1942), 15567/UDP (Vietnam) (`game.serverPort`) | the game |

`game.ASEPort` (All-Seeing Eye, 14690) was not open with `game.serverInternet 0`.

## Remote console

All numbers are 32 bits, little-endian.

### Login

The server sends ten random bytes, the key. The client sends user name and password one after the other. Each is a number (the length with the final
zero), the letters, each XORed with the byte of the key at its place (the key starts again after ten), and a zero byte. The server answers with one
byte: 1, or 0 and it closes the connection.

```
< 1f a3 07 e2 55 90 3c d8 61 0e                     the key
> 06 00 00 00  7e c7 6a 8b 3b  00                   "admin"
> 07 00 00 00  6c c6 64 90 30 e4  00                "secret"
< 01
```

- **The final zero is not XORed.** The server reads the word up to the first zero *and then* XORs it.
- **So the right password fails whenever a letter equals its byte of the key**: it becomes a zero and cuts the word off. With a user name of 8 and a password of 16 letters
  that is up to every tenth login (1 in 255 for each letter). The client can see it before it answers: close the connection and get another key. The server seeds its random numbers
  with the time in whole seconds, so the next connection gets the same key until a second has passed.
- The server takes at most 32 bytes of each word, the zero included: 31 letters.
- Send every part in one piece. The server gives up if it finds only a part of a number or a word.
- **This is no protection**: whoever records the login can read the password.
- A wrong password is refused at once, and nothing is blocked afterwards.

### Commands

A message is the number of its texts, and each text is its length with the final zero, the letters (Latin-1) and a zero. Two texts make a command: the
service with a flag, and the line.

```
> 02 00 00 00
  11 00 00 00  43 6f 6e 73 6f 6c 65 4d 65 73 73 61 67 65 20 30 00     "ConsoleMessage 0"
  11 00 00 00  61 64 6d 69 6e 2e 76 6f 74 69 6e 67 54 69 6d 65 00     "admin.votingTime"
< 01 00 00 00
  03 00 00 00  36 30 00                                               "60"
```

- `ConsoleMessage 0`: every command is answered with one text, an empty one if it has no output. `ConsoleMessage 1`: no answer.
- There is also a service `ConsoleRun`, which takes single keystrokes for a terminal, and `ConsoleInfo`, which the server uses itself (next point).
- After `admin.enableConsoleInfoServer` the server sends its messages, for example the chat, to **all** connections: as further texts behind an answer, or as
  a message of their own. They begin with `Msg : `. Skip messages whose first text begins like that when you wait for an answer.
- Several commands can be sent at once, and several connections can be open.
- **When the server loads another map it closes all connections** and takes no new ones for 10 to 20 seconds.
- Answers take about 50 ms, a frame of the server.

Errors come as text: `Wrong syntax!`, `Unauthorized method!` (1942: `Unauthorised method!`), `Unknown object or method!`, `Too few arguments, the min no of arguments is
3!`, `Too many arguments, …`. Names of commands may be written in any case. Arguments are separated by blanks, `"…"` groups words, and there is no way to write a
quotation mark inside. `;` and `//` have no meaning. The short forms of `aliasedcommands.con` do not work here.

The remote console may not use every command. Nearly everything in `serversettings.con` (`game.server…`) is refused, reading as well.

| Command | Answer |
|---|---|
| `game.listMaps` | `Map:0 'berlin' Mod:bf1942 GPM:GPM_CQ\n` for every line of `maplist.con` |
| `game.listPlayers` | a line per player, see below |
| `admin.changeMap <map> <game type> <mod>` | nothing, also for a map the server does not have. If it has it, `gamemode` of the query is `end` at once, and the map is loaded after eleven seconds. The map need not be in `maplist.con` |
| `admin.setNextLevel <map> <game type> <mod>` | nothing; counts when the running map ends, also after several rounds. There is no command that tells it |
| `admin.runNextLevel` | nothing |
| `admin.restartMap` | nothing; the round starts again, connections stay |
| `admin.timeLimit [<seconds>]` | the value, 0 is none. Not minutes as in `game.serverGameTime` |
| `admin.kickPlayer <number>`, `admin.banPlayer <number> [<seconds>, round or perm]` | nothing, also for a number that is not there |
| `game.sayAll "<text>"` | nothing |

Game types: `GPM_CQ`, `GPM_COOP`, `GPM_CTF`, `GPM_TDM`, and `GPM_OBJECTIVEMODE` (1942) or `GPM_CCOMBAT`, `GPM_EVOL` (Vietnam).

Players:

```
Id:255 - Oscar Fullfoot is remote  is an AI bot.\n                                            1942, a bot
Id:254 - Nguy Quang-Tru is remote  is an AI bot  on team 1.\n                                 Vietnam, a bot
Id:3 - <name> is remote ip: 192.0.2.9:14567 hash:<32 hex digits>\n                            1942, a person (read in the program)
Id:3 - <name> is remote  on team 2.ip: 192.0.2.9:15567 hash:<32 hex digits>\n                 Vietnam, a person (read in the program)
```

- The name is free text: look for the **last** ` is remote `.
- `hash` is that of the CD key. People without a key of their own may share one.

## GameSpy query

Version 1: `\status\` to the query port. It works as a broadcast; the games' clients look on 23000 to 23009. The answer is one datagram here, with players it may be several,
each with `\queryid\<number>.<part>` and the last one with `\final\`.

```
> \status\
< \gamename\bfield1942\gamever\v1.612\averageFPS\0\content_check\1\dedicated\2\gameId\bf1942\gamemode\openplaying\gametype\conquest\hostname\LANPilot test
  \hostport\14567\mapId\BF1942\mapname\battle of britain\maxplayers\32\numplayers\0\password\0\…\tickets1\160\tickets2\188\…
  \teamname_0\axis\teamname_1\allied\final\\queryid\2.1
```

| | Battlefield 1942 | Battlefield Vietnam |
|---|---|---|
| How to tell it | `gamename` is `bfield1942` | no `gamename`; `game_id` is the mod (`bfvietnam`), and only this game has `nva_team_ratio` |
| Map | `mapname`, the map's name with blanks for `_` | `mapname`, a title that can be quite another name: `HUE 1968` for `hue`, `CAMBODIAN INCURSION` for `ho_chi_minh_trail_alt` |
| Mod | `mapId` (`BF1942`, `XPack1`, …) | `map_id` (`BFVietnam`, `BFV_WW2Mod`) |
| Tickets | `tickets1`, `tickets2` | `tickets_t0`, `tickets_t1` |
| `\info\`, `\rules\`, `\players\` | a part of the answer each | the whole status each |
| Version 2 and 3 queries (`fe fd …`) | an empty answer | answered |

- `gametype`: `conquest`, `coop`, `ctf`, `tdm`, `objectivemode`; in Vietnam also `customcombat` and, only read in the program, `evolution`.
- `gamemode`: `pre` before a round, `openplaying`, `end` after one or when another map was ordered.
- **`numplayers` does not count bots**, and bots are not in the list of players.
- The names of the players' values (`playername_0` in 1942, `player_0` in Vietnam, `score_`, `ping_`, `team_`, `kills_`, `deaths_`, `keyhash_`) were only read in the programs.
- **No answer for about ten seconds while a map is loaded.**
- Vietnam cuts the server's name off after 31 letters.

## opengsq

`GameSpy1` reads the status of both games (`get_status(False)`), and its source names Battlefield 1942 as an example. It drops players whose `keyhash` is there twice. The
remote console is not part of opengsq.
