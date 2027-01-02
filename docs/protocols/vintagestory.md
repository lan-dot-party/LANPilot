# Vintage Story: game connection, chat commands

Measured on 2027-01-01 with the Linux server 1.22.8 (network version 1.22.6) and test clients, and repeated with 1.21.6 (network version 1.21.10) and 1.20.12 (1.20.8). What the server does with a packet was also read in its program, which is
proprietary; only facts are given here, no code. opengsq does not know the game.

| Port | What |
|---|---|
| `Port` in `serverconfig.json`/TCP, 42420 by default | everything below |
| the same/UDP | positions of players who have joined; does not answer anybody else |

There is no query for the status, no remote console and **no way to find a server by broadcast**. A server tells its name, version and players only to those who have joined, or to the public list if `AdvertiseServer` is on.

## Packets

```
00 00 00 19        u32 big endian: length of the message; the highest bit says that it is compressed
08 04 22 15 …      the message, in the encoding of Protocol Buffers
```

Compressed messages are one Zstandard frame. The server compresses what is above 1460 bytes (unless `CompressPackets` is off); nobody has to compress what they send. Before the login a server takes at most 5000 bytes in one packet.

A message has its kind as a number and its content in another field:

| From | Kind | Kind is in field | Content is in field | What |
|---|---|---|---|---|
| client | 1 | 1 | 2 | login |
| client | 2 | 1 | 6, may be left out | answer to a ping |
| client | 4 | 1 | 4 | chat line |
| client | 14 | 1 | 9, may be left out | goodbye |
| client | 34 | 1 | none | "send positions over TCP" |
| server | 1 | 90, left out | 1 | welcome |
| server | 2 | 90 | 2 | ping, once per second |
| server | 8 | 90 | 7 | chat line |
| server | 9 | 90 | 8 | refusal or end, with a text |
| server | 41 | 90 | 41 | about a player, here: who has left (field 8: their UID) |
| server | 73 | 90 | 73 | the player has a place in the world |
| server | 82 | 90 | 82 | the server is full, the player waits in a queue |

Numbers that are 0 and empty texts are left out. Negative numbers are sent as 32 bits (`ff ff ff ff 0f` is -1).

Somebody who sends anything but 1, 2, 14 or 34 before the login gets "Query complete" and is disconnected:

```
> 00000002 080f
< 00000015 d00509 42100a0e517565727920636f6d706c657465
```

That is the only answer without a password and shows little more than that this is a Vintage Story server.

## Login

Kind 1 with these fields:

| Field | What |
|---|---|
| 2 | name: 1 to 16 letters, digits, `_`, `-` |
| 3 | token of the game's account server, left out by LANPilot |
| 4 | password of the server |
| 6 | UID of the player |
| 7 | view distance in blocks |
| 9 | network version |

```
> 00000032 0801 122e 12084c414e50696c6f74 2206736563726574 32106b33587739516437527432566e384c70 3820 4a06312e32322e36
           1         name "LANPilot"      password "secret" UID "k3Xw9Qd7Rt2Vn8Lp"              32   "1.22.6"
< 0000001a d00509 42150a1350617373776f726420697320696e76616c6964          "Password is invalid"
```

The server checks the version first, then the password, the whitelist, bans, the name, and at last the account.

- **The network version has to be the server's.** It is not the version of the game: 1.22.8 has 1.22.6, 1.21.6 has 1.21.10, 1.20.12 has 1.20.8. The refusal names both, the player's first: `You: v1.22.8 (nv: 1.0.0) Server: v1.22.8 (nv: 1.22.6)`. The text is in the
  server's language and has markup, but in all 39 translations of 1.22.8 that have it the network versions stand alone in brackets, some of them in wide ones (`（nv：1.22.6）`).
- **The account:** with `VerifyPlayerAuth` on, which is the default, the server asks the game's account server whether the token belongs to the name and the UID. With it off, it **believes the name and the UID**. Only then can somebody join without
  an account, and then everybody can be anybody whose UID they know. Without a token the refusal is "Bad game session, try relogging".
- **Who comes a second time with the same UID throws out the first, and is then forgotten:** the server tells everybody, the newcomer included, that this UID has left (41), and sends neither a welcome nor a refusal. Anything but a ping's answer then
  gets "Query complete". The next attempt works. This also happens to somebody who comes back after their connection broke without the server noticing.
- On a full server one gets in all the same with the privilege `controlserver` or `ignoremaxclients`. Others get a place in the queue (82) if there is one, or the refusal.
- Packet 34 before the login keeps the server from trying UDP for ten seconds.

After the login the server sends the position of the spawn point (51), the welcome and, when a place in the world is found, 73. That took 0.1 seconds, and longer for the first visitor of a new world. Fields of the welcome: 1 network version, 3 name of the
server, 17 version of the game, 19 once for every mod (1 id, 2 name, 3 version), 20 settings of the world.

## Half way in

The real game now asks for the world (11), says that it has loaded it (26) and that the player plays (29). **Whoever stops before is "admitted"** and can stay that way for as long as they answer the pings:

- Commands work; what others say in the chat does not arrive.
- Nobody reads that they came or went, and the game's clock stands still on a server with nobody else.
- They count towards `MaxClients`.
- Apart from a ping per second the server sends very little: who stands near the spawn point, and where.

Packet 11 before 73 has arrived ends in an error on the server.

An empty server collects its garbage after the last visitor has left, which stopped the test server for 0.8 to 1.4 seconds each time. So it is better to stay than to come back for every look.

## Chat and commands

Kind 4 to the server and kind 8 from it have the same content: 1 the text, 2 the group, 3 the kind, 4 something for the game.

| Group | | Kind | |
|---|---|---|---|
| 0 | everybody | 0 | a command was successful |
| -1 | messages of the server | 1 | a command failed, or a line was refused |
| -3 | all groups at once: `/announce`, `/stop` | 2 | what one has said oneself |
| | | 3 | what somebody else has said |
| | | 4, 5, 7 | notice, to all groups, came or went |

```
> 00000019 0804 2215 0a0d2f6c69737420636c69656e7473 10ffffffff0f        "/list clients" in group -1
```

- A line that begins with `/` is a command. **Its answer comes in the group of the question**, so commands in group -1 keep their answers apart from the chat.
- A line that begins with `.` is for the game on the player's side; the server drops it without a word.
- Texts have markup that looks like HTML; `<` and `>` in what players write become `&lt;` and `&gt;`.
- Everybody may send one chat line per second (`ChatRateLimitMs`); one too early is refused. Commands are not counted.
- **Where an answer ends:** a command gets one line, two or none. Commands are carried out in order, and a line to a group that does not exist is refused at once, in group -1, and not written into the log. Sent behind a command, it marks the end.

```
> 0000000d 0804 2209 0a012d 1080a8d6b907                                "-" in group 2000000000
< 00000033 d00508 3a2e 0a244e6f20737563682067726f757020657869737473206f6e2074686973207365727665722e 10ffffffff0f 1801
           8           "No such group exists on this server."                                       -1           1
```

- An exception are commands about **players the server has never seen**: it asks the game's account server for the name first, and the answer comes later (0.5 seconds in the test).

### Commands for a status

| Command | Needs | Answer |
|---|---|---|
| `/self privileges` | `chat` | `You have 17 privileges: controlserver, chat, …` (in the server's language; the names are not translated) |
| `/list clients` | `readlists` | a headline and a line for each client, see below |
| `/stats` | `controlserver` | `Version: 1.22.8`, `Uptime: …`, `Players online: 3 / 4 (ben [35ms], LANPilot [0ms])` and more, always in English |

```
List of online Players
Admitted [4] LANPilot [::ffff:192.0.2.9]:43680 (0ms) (110s inactive)
Playing [10] ben [::ffff:192.0.2.7]:47282 (36ms) (179s inactive)
```

State, number of the connection, name, address, ping. Other states are `Connecting`, `Connected` and `Queued`. Versions 1.20 and 1.21 list only those who have asked for the world, as `[10] ben [::ffff:192.0.2.7]:47282`, without state and ping.

`/kick <name> [reason]`, `/ban <name> <number> <minute|hour|day|week|year> <reason>`, `/hardban <name>`, `/unban <name>`. **They hit everybody who has the name**, online or not; names are not unique on a server that does not check accounts. A ban holds
for the name and for the UID.

## Who learns a UID

With `VerifyPlayerAuth` off a UID is all that proves who somebody is, and the server gives it away. A test client that had joined was told LANPilot's UID

- with LANPilot's figure, when it was near the spawn point (34, and 55 every second), and
- **when LANPilot left, wherever it was** (41, the server sends it to everybody).

The game does not show it, but whoever reads along their own connection has it, and can then come back with it. This holds for the UID of every player, administrators included.

## For a notifier

A status needs a visit with an account or a server that does not check accounts, and with the privileges above. Servers with `AdvertiseServer` are listed with players at `https://masterserver.vintagestory.at/api/v1/servers/list` (not tried).

## Sources

- The server's own program, 1.22.8 (proprietary, read for facts only), and measurements on 1.22.8, 1.21.6 and 1.20.12.
- [vs-protocol](https://github.com/bluelightning32/vs-protocol), a plugin for Wireshark with a description of the packets from 2024 (GPL-2.0; nothing was copied).
- [Server configuration](https://wiki.vintagestory.at/Server_Config) and [list of commands](https://wiki.vintagestory.at/List_of_server_commands) in the game's wiki.
