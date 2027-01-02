# 7 Days to Die: LAN search, server information, telnet console

Measured on 2027-01-01 with the Linux server 3.5.0 (b16), without players, because the game needs an account that owns it. What
was read in the server's program instead says so.

| Port | What |
|---|---|
| 26900/TCP (`ServerPort`) | information about the server, no password |
| 11000/UDP (fixed) | search in the LAN |
| 8081/TCP (`TelnetPort`) | telnet console; only with `TelnetEnabled`, and only on 127.0.0.1 without a `TelnetPassword` |
| 26900, 26902/UDP | the game |
| 8080/TCP (`WebDashboardPort`) | web page, off by default, not examined |

The Steam query (A2S) was not answered on UDP 26900–26903 with `ServerVisibility` 0. Whether a listed server answers it was not tried.

## Search in the LAN

The game sends an **empty datagram** to UDP 11000 of the multicast group 239.192.0.1. A directed broadcast and a packet to the server alone
work as well. The answer comes from port 11000 and is the game port, an int32 in little-endian:

```
> (0 bytes)
< 14 69 00 00            26900 = 0x6914
```

- Datagrams that are not empty are not answered (read in the program).
- The port is fixed, so **of several servers on one computer only the first one is found**.

## Information

Connect to the game port over TCP and read; nothing has to be sent. The server sends five digits, `\r\n`, as many bytes of text, and closes
the connection:

```
< 01820\r\n
< GameType:7DTD;\r\n
  GameName:Test;\r\n
  GameMode:Survival;\r\n
  GameHost:LANPilot test;\r\n          ServerName
  LevelName:Navezgane;\r\n             the world
  ServerDescription:;\r\n
  ServerVersion:V.3.50.16;\r\n         3.5.0 (b16)
  Platform:LinuxServer;\r\n
  SteamID:90000000000000000;\r\n
  IP:192.0.2.77;\r\n                   the PUBLIC address of the network
  MaxPlayers:8;\r\n
  CurrentPlayers:0;\r\n
  Port:26900;\r\n
  CurrentServerTime:7000;\r\n          1000 per hour since day 1, 00:00: this is day 1, 07:00
  IsPasswordProtected:True;\r\n
  EACEnabled:True;\r\n
  …
```

- Names of players are not in it.
- **Do not show or pass on `IP`.**
- Values are free text in UTF-8. Cut the last `;` of a line off, do not split at it.
- The port opens late: on a slow computer minutes after the console.
- The text has at most 32768 bytes; with a longer one (description, login text) the server sends `00000` (read in the program).

## Telnet console

Lines in UTF-8 that end with `\r\n`, in clear text. None of telnet's control codes are used.

```
< Please enter password:
> <password>
< Logon successful.
< (three empty lines)
< *** Connected with 7DTD server.
< *** Server version: V 3.5.0 (b16) Compatibility Version: V 3.5.0
  …
< Press 'help' to get a list of all commands. Press 'exit' to end session.
< (empty line)
```

A wrong one: `Password incorrect, please enter password:`. After `TelnetFailedLoginLimit` (10) wrong ones the address is blocked for
`TelnetFailedLoginsBlocktime` (10) seconds. Password and commands can be sent without waiting for the questions.

- **Of what arrives, the server reads only 64 characters, and the rest when something more arrives.** A longer line, or a command and an end mark together, gets
  no answer until then. Empty lines are ignored, so send `\r\n` every 0.1 seconds until the answer is there.
- **Everybody gets the server's log**, in between the answers and with every command: `2027-01-01T03:21:18 289.557 INF Executing command 'lp' by
  Telnet from 192.0.2.7:60946`. `loglevel ALL false` switches it off for this connection; its answer is `Disabling all loglevels on this connection.`
- **There is no end mark.** A command the server does not know makes a good one: behind every command send a word of your own, new and random each
  time, and read until `*** ERROR: unknown command '<word>'`. Commands are carried out one after the other, one per frame.
- While the world loads: `*** ERROR: Command 'lp' can only be executed when a game is started.`
- Arguments are separated by blanks. `"…"` groups words, `""` inside is a quotation mark, and a quote that stays open makes the command fail. `;` and `//`
  have no meaning.
- Lines may contain `\n` alone: long texts such as `help` are sent in one piece.

| Command | Answer |
|---|---|
| `listplayers`, `lp` | `Total of 0 in the game`; before it a line per player, see below |
| `kick <number> "<reason>"` | `Kicking Player <name>: <reason>`, or `"171" is not a valid entity id, player name or user id.` |
| `ban add <number> 100 years "<reason>"` | `Steam_… banned until …, reason: ….`, or the same error |
| `ban list`, `ban remove <user id>` | |
| `say "<text>"` | nothing |
| `gettime` | `Day 1, 07:00` |
| `getgamepref ServerMaxPlayerCount` | `GamePref.ServerMaxPlayerCount = 8` |
| `saveworld` | `World saved` |
| `shutdown` | `Shutting server down...`, then the connection closes |
| `help` | ` ban => Manage ban entries`, all names of a command in front of the arrow |

A player in `listplayers` (read in the program):

```
0. id=171, <name>, pos=(1.0, 2.0, 3.0), rot=(0.0, 0.0, 0.0), remote=True, health=100, deaths=0, zombies=0, players=0, score=0, level=1, pltfmid=Steam_…, crossid=EOS_…, ip=192.0.2.9, ping=12
```

- The name is free text in the middle of the line: **read the line from its end**, and compare the number of lines with the total.
- `kick` and `ban` look for the number of a player first, then for a user id, then for the whole name, then for a part of it. Use the number.

## Starting a server without Epic

`platform.cfg` says `crossplatform=EOS`. The server then asks Epic's service for an identity and **ends if it does not get one**; in this test Epic refused
for half an hour (`Failed creating DeviceId`). `crossplatform=None` and `EACEnabled` false start it without. If players can join then was not tried.

## opengsq

Does not know these protocols.
