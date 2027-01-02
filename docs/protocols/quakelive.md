# Quake Live: status and the ZeroMQ console

Measured on 2026-12-31 on the dedicated server for Linux (version 1069, `qzeroded.x64`), protocol 91.

## Status

Not Quake 3's: `getstatus` and `getinfo` get no answer. The server answers Steam's queries (A2S_INFO, A2S_PLAYER,
A2S_RULES) with a challenge on the game port, UDP 27960, if `sv_master` is 1; with `sv_serverType 1` (LAN) as well.
The query also works as a broadcast.

```
> FF FF FF FF 54 "Source Engine Query" 00
< FF FF FF FF 41 7D D4 A4 54
> FF FF FF FF 54 "Source Engine Query" 00 7D D4 A4 54
< FF FF FF FF 49 11 "A server" 00 "campgrounds" 00 "baseq3" 00 "Duel" 00  00 00  00 10 00 "dl" 00 01
  "1069" 00  B1  port (2) SteamID (8)  "duel" 00  GameID (8) = 282440
```

- The folder is `baseq3` and the 16-bit application id is 0; the 64-bit GameID at the end holds 282440.
- The field "game" is the base game type: `Free For All`, `Duel`, `Team Deathmatch`, `Clan Arena`, `Freeze Tag`, `Capture the Flag`,
  `One Flag CTF`, `Harvester`, `Attack and Defend`, `Domination`, `Red Rover`, `Race`.
- The tags tell more: `ffa`, `duel`, `tdm`, `clanarena`, `freezetag`, `ctf`, `oneflag`, `harvester`, `a&d`, `domination`, `redrover`,
  `race`; behind a comma `instagib`, `quadhog`, `infected`, `vampiric`.
- A2S_RULES has `g_factory` and `g_factoryTitle`, the limits, `g_gameState` (`PRE_GAME`, `COUNT_DOWN`, `IN_PROGRESS`) and the scores.

## The console

TCP, port `zmq_rcon_port` (28960 in the examples of the server's readme), ZeroMQ (ZMTP 3.0). The server is a `ROUTER`, the
client a `DEALER` with the mechanism `PLAIN`: user name `rcon` (any other should do, not tried), password `zmq_rcon_password`.

```
> FF 00 00 00 00 00 00 00 00 7F 03 00                          signature and version
< FF 00 00 00 00 00 00 00 01 7F 03 00 "PLAIN" 00 …             64 bytes
> "PLAIN" 00 …                                                 the rest of the 64 bytes
> 04 12 05 "HELLO" 04 "rcon" 06 "secret"
< 04 08 07 "WELCOME"
> 04 … 08 "INITIATE" 0B "Socket-Type" 00 00 00 06 "DEALER" 08 "Identity" 00 00 00 20 <32 characters>
< 04 … 05 "READY" 0B "Socket-Type" 00 00 00 06 "ROUTER" …
> 00 08 "register"                                             the first message only announces the client
> 00 07 "status" 0A
< 00 3F "zmq RCON command from <identity>: status" 0A
< 00 11 "map: campgrounds" 0A
```

- **The identity is needed.** Without one the server accepts everything and never answers.
- A wrong password: the server closes the connection. No message.
- **Mechanism `NULL` in the greeting means no password at all.** That happens when `zmq_rcon_password` stands only in a configuration
  file: enable, port and password count when the server starts, thus on the command line. Send your greeting in two steps, or a
  client that insists on `PLAIN` only sees a closed connection and cannot tell why.
- **End every command with a line feed.** The server puts it into the same buffer as the commands of the game. Without
  the line feed the game's next one is glued to it: `set bot_minplayers 3` became `set bot_minplayers 3addbot Sorlag 1`.
- A message is a command; `;` separates several. `$name` is not replaced.
- The answer comes in many small messages, often parts of a line. **Everything the console prints goes to every client**, chat
  included. There is no end marker: send `echo <something unique>` behind the command and read until it comes back.
- The server logs the password in clear text with every connection.
- **Two clients are one too many.** When two have been connected at the same time and both have left, the next one gets no
  answer, and neither does anybody after it (4 of 4 tries): the server hangs, once it crashed. One client after the
  other goes better, but with 0.3 seconds between them the 23rd hung it, too. Keep one connection open, and do not let
  several programs use the console. Only a restart of the server helps.
- The statistics (`zmq_stats_enable`, a `PUB` socket with JSON) were not looked at.

## Sources

Own measurements, `server_readme.txt` and `zmq_rcon.py`, which come with the server, and the specifications
[23/ZMTP](https://rfc.zeromq.org/spec/23/) and [24/ZMTP-PLAIN](https://rfc.zeromq.org/spec/24/).

## opengsq

opengsq-python's `Source` sends the status query (not tried here). It has nothing for the console.
