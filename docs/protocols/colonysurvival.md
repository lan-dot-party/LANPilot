# Colony Survival: LAN announcement, RCON

Measured on 2027-01-01 with the Linux server 0.18.0.11 and test clients. The makers ship the source of their own small RCON client with the server
(`gamedata/help/colonyserverrcon_source`); it describes the packets, but not the announcement and not the pitfalls below. Names of fields were read in the server's program. opengsq does not know the game.

| Port | What |
|---|---|
| `ServerGamePort`/TCP, 27005 by default (27004 in LinuxGSM) | the game **and** RCON |
| 27101/UDP | the server sends its announcement there; it does not read requests |

There is no Steam query.

## Announcement

Every 500 ms, from `<address of the server>:27101` to `255.255.255.255`, to the broadcast address of its network and to the multicast group `224.0.59.95`, always port 27101, one set for every network card. So a listener in the same network
may get the same packet up to three times. **Listening is the only way to the status**; bind UDP 27101 with `SO_REUSEADDR`, because the game listens there too. Several servers on one machine differ by the game port inside.

```
21 32 BB 8D                 begin
65 00 00 00                 u32 little-endian: length of the rest, 101
C0 00 02 01                 the server's address, 192.0.2.1; 127.0.0.1 or an inner address is possible, better believe the sender
5F                          length of the next LZ4 block as a variable number, 95
F0 4E ...                   the block
00                          no further block
```

Each block holds up to 16384 bytes before packing and stands for itself (LZ4 block format, no frame). Put together:

| Bytes | Field |
|---|---|
| `BD 69` | u16 little-endian: game port, 27069 |
| `00 12 00 0B` | version as four signed variable numbers, 0.18.0.11 |
| 8 bytes | Steam number of the server |
| `1D` + 29 bytes | name: length as a variable number, then UTF-8 |
| `00` | players, signed variable |
| `08` | places, signed variable |
| `01` | a password is needed |
| `00` | mods change the game |
| `01 00 00 00` | version of the rest |
| `20` + 32 bytes | a number of this server that stays |
| `00 00 00 00` | u32: colonists |
| `00 00 00 00` | u32: number of mods, then for each its name and version as texts (cut off after 1400 bytes) |

Variable numbers have seven bits per byte, the lowest first; bit 80 says that another byte follows. In signed ones, bit 40 of the last byte makes the number negative (`3F` is 63, `C0 00` is 64, `7F` is -1).

## RCON

A packet in either direction: u32 little-endian length of the rest, then the rest. To the server the rest is `23`, a u32 for the kind and, for some, a text (length as a variable number, UTF-8). From the server it is `34`, a u32 and maybe a text.

| To the server | | From the server | |
|---|---|---|---|
| 0 | password | 0 | password accepted |
| 1 | chat message or command | 1 | password refused |
| 2 | save and end the server | 2 | a line of text |
| 3 | list of players | | |

```
> 0B 00 00 00  23  00 00 00 00  05 "hello"           login
< 05 00 00 00  34  00 00 00 00                       accepted
> 05 00 00 00  23  03 00 00 00                       players?
< 1A 00 00 00  34  02 00 00 00  14 "No connected players"
```

With players, one packet per line:

```
Connected players -> index: name | id | [x, y, z]
0 | Anna B | x | Players+PlayerID | [58, 199, 61]
1 | Ben | Players+PlayerID | [58, 199, 61]
```

The third column is no number but always this text, a mistake in the server. Names may contain ` | `, so read the line from its end.

Pitfalls:

- After the login the server sends **everything it logs**, in between the answers: `[2027-01-01_12-28-46][Log]:[Player 1]: /save`. Answers to the list have no such date in front.
- **The list has no end.** A chat message behind it has one: LANPilot sends `/time <random word>`, which only makes the server print its help to nobody, and waits for the line `[Player 1]: /time <random word>`. Requests are answered in order.
- A chat message that begins with `/` is a command. Its answer goes to the player who typed it, and the "player" behind RCON has no connection, so **it is lost**. A known command is repeated in the log, an unknown one (`/nosuch`) leaves no trace at all.
  Words are split at spaces, `"` and `'` hold them together, also in front: `"/stopserver"` is the command too.
- `/blacklist add <Steam number or name>` and `/whitelist add …` take whole names regardless of case. They count for the next login; nobody is thrown out.
- Kind 2 ends the server within a second: the connection is reset without an answer. `/stopserver` does the same.
- A wrong password is refused and the connection stays; no ban was seen. Anything but a login before the login closes the connection, and so does every packet when `RCONPassword` is empty.
- Connections from the machine itself (`127.0.0.1`) are logged in **without a password** (read in the program).

## For a status without a password

Listen on UDP 27101 for a second; name, people, places, version and whether a password is needed are all there. Nothing else answers without the password.
