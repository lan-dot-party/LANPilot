# Source: telling games and game types apart, RCON pitfalls

Measured on 2026-12-31 on dedicated servers of Garry's Mod, Left 4 Dead 1 and 2, Insurgency (2014), Day of
Infamy, Black Mesa, Half-Life Deathmatch: Source, No More Room in Hell, Zombie Panic! Source, Fistful of Frags, Team
Fortress 2 Classified, Codename CURE, Dystopia, Empires, IOSoccer, Jabroni Brawl: Episode 3, Military Conflict:
Vietnam, Pirates, Vikings and Knights II, SourceForts Classic, Zombie Master: Reborn and BrainBread 2, and on 2027-01-01 of Action: Source, without players. The basics are in the [Valve developer
wiki](https://developer.valvesoftware.com/wiki/Server_queries) (A2S_INFO, Source RCON); this file holds
what is not there.

## Ports and search

Status over UDP and RCON over TCP share the game port, by default 27015. `FF FF FF FF` + `TSource Engine Query`
+ `00` also works as a broadcast. All but Left 4 Dead, Codename CURE, Dystopia, Zombie Master: Reborn, Military Conflict: Vietnam and Action: Source answer with a challenge first
(`FF FF FF FF 41` + 4 bytes), which has to be appended to a second query. While a map loads, nothing is
answered, for up to 25 seconds.

## Which game is it?

| Game | Folder | Game name | App id | Game id (extra data) | Version |
|---|---|---|---|---|---|
| Half-Life Deathmatch: Source | `hl1mp` | `Half-Life Deathmatch: Source` | 360 | 360 | `11345314` |
| Garry's Mod | `garrysmod` | title of the game mode | 4000 | 4000 | `2026.04.29` |
| Left 4 Dead | `left4dead` | `L4D - Co-op - Normal` | 500 | – (no Steam id and no game id in the answer) | `1.0.4.5` |
| Left 4 Dead 2 | `left4dead2` | `Left 4 Dead 2` | 550 | 550 | `2.2.4.3` |
| Insurgency | `insurgency` | `Insurgency` | **0** | 222880 | `2.4.2.4` |
| Day of Infamy | `doi` | `DOI` | **0** | 447820 | `3.2.1.5` |
| Black Mesa | `bms` | `Black Mesa` | **0** | 362890 | `100002` |
| No More Room in Hell | `nmrih` | the rules: `NMRiH: Classic` | **0** | 224260 | `1.1.5.0` |
| Zombie Panic! Source | `zps` | with the version: `ZPS 3.3.1` | 17500 | 17500 | `3108` |
| Fistful of Frags | `fof` | the game mode: `Shootout` | **0** | 265630 | `649` |
| Team Fortress 2 Classified | `tf2classified` | `Team Fortress`, as Team Fortress 2 | **0** | 3545060 | `5208` |
| Codename CURE | `cure` | `Codename CURE` | **0** | 355180 | `5000002` |
| Dystopia | `dystopia` | `Dystopia` | 17580 | 17580 | `1.5.9.117` |
| Empires | `empires` | `Empires` | 17740 | 17740 | `2.39.4.3522` |
| IOSoccer | `iosoccer` | `IOSoccer` | **0** | 673560 | `1.0.1.02` |
| Jabroni Brawl: Episode 3 | `jbep3` | `Jabroni Brawl: Episode 3` | **0** | 869480 | `180` |
| Military Conflict: Vietnam | `vietnam` | the game mode: `Classic \| TeamDeathmatch` | **29070** | 1012110 | `1.38.0.0` |
| Pirates, Vikings and Knights II | `pvkii` | what is played: `PVKII: Booty` | 17570 | 17570 | `1.0.1.1` |
| SourceForts Classic | `sfclassic` | with the version: `SourceForts Classic V1.0 Release Candidate 7` | **0** | 243750 | `4630212` |
| Zombie Master: Reborn | `zombie_master_reborn` | with the version: `Zombie Master: Reborn b6` | **0** | 243750 | `6630498` |
| BrainBread 2 | `brainbread2` | `BrainBread 2` | **0** | 346330 | `1.0.5.1` |
| Action: Source | `ahl2` | `Action: Source` | **0** | 977050 | `0.0.08` |

An app id above 65535 does not fit: the field is 0 (on Military Conflict: Vietnam the lowest 16 bits, `1012110 & 0xFFFF`), and the full id stands in the extra data (flag `0x01`, 8
bytes, the lowest 24 bits are the app id). The folder tells the games apart as well, and it is the only way for SourceForts Classic and Zombie
Master: Reborn, which both carry the id of the Source SDK Base 2013 (243750). The game name is no
key: on Garry's Mod, Left 4 Dead, No More Room in Hell and Fistful of Frags it follows what is played.

## Which game type runs?

The extra data hold a list of tags (flag `0x20`), which some games use for it:

| Game | Where | Example |
|---|---|---|
| Garry's Mod | tag `gm:`, separated by spaces; the title is the game name | ` gm:terrortown gmc:pvp ver:261203` |
| Left 4 Dead | game name: game type and, in Co-op, the difficulty | `L4D - Versus` |
| Left 4 Dead 2 | one of the tags, separated by commas | `versus,empty,insecure` |
| Fistful of Frags | game name | `Shootout` |
| No More Room in Hell | one of the tags, separated by commas: `objective` or `survival` | `wave:early,spawning:active,survival,classic,ff:off,` |
| Insurgency, Day of Infamy | tag `g:`; `p:` is the playlist | `g:checkpoint,p:nwi/coop,t:classic,v:2424,pure:-1,battleye,` |
| Jabroni Brawl: Episode 3 | tag `gm:`, separated by commas: `br` Battle Royale, `tbr` Team Battle Royale, `dm` Deathmatch, `tdm` Team Deathmatch, `gg` Gun Game, `mgg` Multi Gun Game, `ig` InstaGib, `wa` Weapon Arena, `hh` Head Hunt, `hs` Hotspot, `fc` Fart Cops, `bd` Bonedemic, `hidden` Shidden, `ft` Freeze Tag, `cp` Team Mission, `svm`, `svt`, `as` Hunted, `gs` Giant Slayer, `rr` Rat Race, `coop`, `rc` Ricochet | `gm:br,empty,insecure` |
| Military Conflict: Vietnam | game name: game type and game mode | `Zombies \| Zombies` |
| Pirates, Vikings and Knights II | game name | `PVKII: Last Team Standing` |

Left 4 Dead shows other words than its variables: `z_difficulty Hard` reads `Advanced`. The order of the tags is
not fixed, an operator can add some (`sv_tags`), and the list may be cut off.

The end of an answer of Garry's Mod:

```
A0 0F                                                app id 4000
00 10 00 64 6C 00 00                                 0 of 16 players, 0 bots, dedicated, Linux, open, no VAC
32 30 32 36 2E 30 34 2E 32 39 00                     version "2026.04.29"
B1                                                   extra data: port, Steam id, tags, game id
87 69                                                port 27015
00 00 00 00 00 00 00 00                              Steam id (changed)
20 67 6D 3A 73 61 6E 64 62 6F 78 20 67 6D 63 3A      " gm:sandbox gmc:
6F 74 68 65 72 20 76 65 72 3A 32 36 31 32 30 33 00    other ver:261203"
A0 0F 00 00 00 00 00 00                              game id 4000
```

The order of the extra data is port (`0x80`, 2 bytes), Steam id (`0x10`, 8 bytes), SourceTV port and name
(`0x40`), tags (`0x20`), game id (`0x01`).

## RCON

Source RCON as documented, with one trap:

- **Garry's Mod closes the connection when a packet begins with the byte `16`.** It takes that for a TLS
  handshake and prints `tried to get banned using the HTTP(S) request to RCON`. A packet begins with its length, so
  every packet of 22 bytes is hit, that is every command and every **password** of 12 characters; also one of 278
  bytes (268 characters). One more null byte at the end, counted in the length, avoids it:

```
16 00 00 00 01 00 00 00 02 00 00 00 "mp_timelimit" 00 00          closed
17 00 00 00 01 00 00 00 02 00 00 00 "mp_timelimit" 00 00 00       answered
```

- Black Mesa lists variables with quotation marks in their names in `cvarlist`.
- **Zombie Panic! Source answers `status` with nothing.** `users` has the players:

```
<slot:userid:"name">
0:2:"Casus Magnum"
1:3:"Jessica Mannings"
2 users
```

  A name may hold quotation marks; the last one of the line ends it. `kickid <userid> <message>` takes the second number.
- No More Room in Hell knows `script`, but its output does not come back over RCON.
- **Military Conflict: Vietnam (server for Linux) runs every command and answers with empty packets**, as if
  the command had no output. The login works as usual, so a wrong password can be told:

```
0A 00 00 00 01 00 00 00 02 00 00 00 00 00       login accepted
0A 00 00 00 0C 00 00 00 00 00 00 00 00 00       the whole answer to "status"
```

  Whoever needs the players has to ask A2S_PLAYER, which answers with names and times. A2S_RULES was not answered, neither
  here nor on Jabroni Brawl.
- Jabroni Brawl prints `maps *` as ` PENDING: crossfire.bsp`, without the `(fs)` in between, and has no `users`.

## opengsq

opengsq-python reads A2S_INFO with its `Source` protocol, the tags and the game id included. Where the
app id is 0, use the game id or the folder. RCON was not compared.
