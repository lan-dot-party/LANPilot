# GoldSrc: status query and RCON of the Half-Life mods

Measured on 2026-12-30 on dedicated servers of Ricochet, Deathmatch Classic, Natural Selection and The
Specialists (HLDS build 10211), BrainBread and Vampire Slayer (build 8684), Base Defense (build 6153),
Action Half-Life (ReHLDS 3.15.0.896) and Sven Co-op 5.26 (its own engine, build 10269). The basics are
in the [Valve developer wiki](https://developer.valvesoftware.com/wiki/Server_queries); this file holds
what is not there.

## Ports and search

Status and RCON share the UDP game port, by default 27015. `FF FF FF FF` + `TSource Engine Query` + `00`
also works as a broadcast. Servers answer with the info or first with a challenge (`FF FF FF FF 41` + 4
bytes), which has to be appended to a second query. Servers from before Steam need [another query](#servers-from-before-steam).

## Which game is it?

The 16-bit app id in the answer is not enough:

| Game | Folder | Game name | App id | Game id (extra data) | Protocol byte | Version |
|---|---|---|---|---|---|---|
| Ricochet | `ricochet` | `Ricochet` | 60 | 60 | 48 | `1.1.2.1/Stdio` |
| Deathmatch Classic | `dmc` | `DMC` | 40 | 40 | 48 | `1.1.2.3/Stdio` |
| Sven Co-op | `svencoop` | `Sven Co-op 5.26` | **0** | 225840 | 17 | `5.0.1.8` |
| Natural Selection | `ns` | `NS v3.2.0` | 70 | 70 | 48 | `1.1.2.2/Stdio` |
| The Specialists | `ts` | `The Specialists (DM)` | 70 | 70 | 48 | `1.1.2.2/Stdio` |
| Action Half-Life | `action` | `Action Teamplay w/o rounds` | 70 | 70 | 48 | `1.1.2.2/Stdio` |
| BrainBread | `brainbread` | `BrainBread` | 70 | 70 | 48 | `1.1.2.2/Stdio` |
| Base Defense | `bdef` | `Base Defense` | **0** | 632730 | 17 | `1.8.0.2/Stdio` |
| Vampire Slayer | `vs` | `Vampire Slayer` | 70 | 70 | 48 | `1.1.2.2/Stdio` |

- Free mods answer with the app id of Half-Life, 70. Only the **folder** tells them apart. The game name is
  no key: it holds a version (Natural Selection, Sven Co-op) or the running game type (The Specialists,
  Action Half-Life).
- An app id above 65535 does not fit: the field is 0, and the full id stands in the extra data (flag
  `0x01`, 8 bytes, the lowest 24 bits are the app id).
- The protocol byte is 17 on Sven Co-op and Base Defense, the value of Source servers. It does not tell
  the engine.

The answer of Sven Co-op:

```
FF FF FF FF 49 11                                    header, "I", protocol 17
53 76 65 6E 20 73 65 72 76 65 72 00                  "Sven server"
63 72 79 73 74 61 6C 00                              map "crystal"
73 76 65 6E 63 6F 6F 70 00                           folder "svencoop"
53 76 65 6E 20 43 6F 2D 6F 70 20 35 2E 32 36 00      game "Sven Co-op 5.26"
00 00                                                app id 0
00 10 00 64 6C 00 00                                 0 of 16 players, 0 bots, dedicated, Linux, open, no VAC
35 2E 30 2E 31 2E 38 00                              version "5.0.1.8"
B1                                                   extra data: port, Steam id, tags, game id
98 69                                                port 27032
00 00 00 00 00 00 00 00                              Steam id (changed)
00                                                   tags ""
30 72 03 00 00 00 00 00                              game id 0x037230 = 225840
```

## RCON

```
> FF FF FF FF "challenge rcon" 0A
< FF FF FF FF "challenge rcon 1234567890" 0A 00
> FF FF FF FF "rcon 1234567890 \"password\" maps *" 0A
< FF FF FF FF 6C <text> 00 00                        "l": printed text, once or several times
```

A text packet of more than 1400 bytes comes in fragments, and there are **two kinds**:

```
FE FF FF FF 06 00 00 00 02 FF FF FF FF 6C ...        HLDS, ReHLDS: packet id, one byte
FE FF FF FF 06 00 00 00 12 ...                       high half: index (0, 1), low half: count (2)

FE FF FF FF 04 00 00 00 02 00 FF FF FF FF 6C ...     Sven Co-op: packet id, two bytes
FE FF FF FF 04 00 00 00 02 01 ...                    first the count (2), then the index (0, 1)
```

A client can tell them apart without knowing the game: read as one byte, all fragments of the second
kind have the index 0, so the set never becomes complete; then read them the second way.

Pitfalls:

- **There is no end mark, and the parts can be far apart.** For `maps *` the server reads the head of
  every map file. On a busy host 525 ms passed between two packets of one answer (152 maps). A client that
  stops after 300 ms of silence gets half a list without noticing.
- `cmdlist` cuts names off after 16 characters, on Sven Co-op it does not.
- `maps *` prints a map of an old format as `OUTDATED:  <name>.bsp` (ReHLDS).
- `motd` prints the text file that `motdfile` names. ReHLDS refuses every plain name (`Unable to open
  motd.txt (contains illegal characters)`), because its check for absolute paths is the wrong way
  round; `/motd.txt` works and means the same file. `motd_write` works with the plain name.
- The server writes every RCON command into its console and log, **with the password**.

## Servers from before Steam

Measured on 2026-12-31 on Counter-Strike 1.5 and Half-Life with HLDS 3.1.1.1 (build 2615, network protocol 46), the
version WON2 communities use. It does not answer `TSource Engine Query`, `U` or `V` (players and rules of A2S) at all, but
older queries in plain text. They need no challenge and also work as a broadcast. A line feed, a zero byte or nothing may
end them.

| Query after `FF FF FF FF` | Answer after `FF FF FF FF` |
|---|---|
| `details` | `m`, see below |
| `info` | `C`: address, name, map, folder, game (texts), players, most players, protocol |
| `infostring` | `infostringresponse` `00` and `\key\value` pairs: `protocol`, `address`, `players`, `proxytarget`, `lan`, `max`, `bots`, `gamedir`, `description`, `hostname`, `map`, `type`, `password`, `os`, `secure`, on a mod also `mod`, `modversion`, `svonly`, `cldll` |
| `players` | `D`: count, then per player a number, name, frags (4 bytes), seconds (float) |
| `rules` | `E`: count (2 bytes), then name and value of every variable |
| `ping` | `j` `00` |

Current GoldSrc servers (HLDS 10211, 8684, 6153, ReHLDS, Sven Co-op; Condition Zero, Day of Defeat, Counter-Strike 1.6 and
others) answered neither `details` nor `infostring`. An answer to `details` with a protocol of 46 or less is therefore a
server from before Steam; Counter-Strike 1.6 on Steam is known to have begun with 47 (not measured), today it is 48.

The answer of Counter-Strike 1.5 to `details` (name changed):

```
FF FF FF FF 6D                                       header, "m"
30 2E 30 2E 30 2E 30 3A 32 37 30 31 35 00            address "0.0.0.0:27015": what the server is bound to, no use
4F 6C 64 20 4C 41 4E 00                              name "Old LAN"
64 65 5F 64 75 73 74 32 00                           map "de_dust2"
63 73 74 72 69 6B 65 00                              folder "cstrike"
43 6F 75 6E 74 65 72 53 74 72 69 6B 65 00            game "CounterStrike"
00 10 2E                                             0 of 16 players, protocol 46
64 6C                                                "d" dedicated, "l" Linux
00                                                   no password
01                                                   a mod: the seven fields that follow; 00 on Half-Life, without them
77 77 77 2E 63 6F 75 6E 74 65 72 2D 73 74 72 69 6B 65 2E 6E 65 74 00
                                                     web page "www.counter-strike.net"
00                                                   download page ""
00                                                   an empty text
01 00 00 00                                          version of the mod, 1
00 9E F7 0A                                          its size, 184000000 bytes
00                                                   1: only the server needs the mod
01                                                   1: the mod has a library of its own for players
00                                                   1: secured by VAC
00                                                   bots
```

An HLTV proxy counts as a player here, and `proxytarget` in `infostring` says how many there are. `status` over RCON shows
it with `hltv:0/128 delay:30` where players have their frags.

RCON is the one described above, with print packets of up to 1406 bytes. `kick #<user id>` is ignored without a word;
this server needs `kick # <user id>`. `motd_write` without a text crashes it.

With `sv_lan 1` it still sends a heartbeat (one byte) to UDP 27010 of its master servers, unless it was started with
`-nomaster`. One was caught in five and a half minutes.

## opengsq

opengsq-python reads A2S_INFO, so all nine games can be queried with its `Source` protocol. It returns the
app id as the 16-bit field; for Sven Co-op and Base Defense use the game id from the extra data, for the
mods the folder. GoldSrc RCON was not compared.

Servers from before Steam do not answer `Source`. opengsq has the class `WON` for them (`details`, `players`, `rules`), which
read both servers correctly. It is not made for finding out which of the two protocols a server speaks.
