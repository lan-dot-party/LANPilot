# GoldSrc and Source games beyond Counter-Strike

Half-Life Deathmatch, Team Fortress Classic, Day of Defeat, Opposing Force and
Counter-Strike: Condition Zero (GoldSrc), Day of Defeat: Source, Half-Life 2: Deathmatch
and Team Fortress 2 (Source). Ricochet, Deathmatch Classic, Sven Co-op and six free mods have a
section of their own: [Half-Life mods](#half-life-mods), and so have
[Half-Life and Counter-Strike 1.5 on the server from before Steam](#half-life-and-counter-strike-without-steam),
[Garry's Mod, Left 4 Dead, Insurgency, Black Mesa and more](#garrys-mod-left-4-dead-insurgency-black-mesa-and-more)
and fourteen free games and mods on the Source engine: [Source mods](#source-mods).

These games run on the same engines as Counter-Strike and speak the same protocols: the
A2S status query, GoldSrc RCON over UDP or Source RCON over TCP, and the engine commands
`maps *`, `changelevel`, `restart`, `status`, `stats`, `kick`/`kickid`, `addip` and
`writeip`. Everything [counter-strike.md](counter-strike.md) says about the engines holds
for them; this file lists only what was measured per game and where the games differ.

Measured on 2026-10-22 on the development host: the GoldSrc games from one HLDS install
(app 90, build 10211, the five mods installed with `app_set_config 90 mod <folder>`), DoD:S
(app 232290), HL2:DM (app 232370) and TF2 (app 232250, `srcds_run_64`, build 11138802),
each started with `+sv_lan 1 +rcon_password <…>` on port 27016. None of them had human
players; the bots of Condition Zero stay out until a human joins, as on CS 1.6, TF2's bots
were used for the player list and the kick. TF2 was also added and used through the web
interface of the development instance.

## Adapters

| Adapter id | Game | Engine | Soft restart | Images (GameTracker, GameBanana id) |
|---|---|---|---|---|
| `hldm` | Half-Life Deathmatch | GoldSrc | – | `hl`, 34 |
| `tfc` | Team Fortress Classic | GoldSrc | – | `tfc`, 284 |
| `dod` | Day of Defeat | GoldSrc | `mp_clan_restartround 1` | `dod`, 11 |
| `opfor` | Half-Life: Opposing Force | GoldSrc | – | –, 262 |
| `czero` | Counter-Strike: Condition Zero | GoldSrc | `sv_restart 1` | `czero`, 7 |
| `dods` | Day of Defeat: Source | Source | `mp_restartgame 1` | `dods`, 10 |
| `hl2dm` | Half-Life 2: Deathmatch | Source | `mp_restartgame 1` | `hl2dm`, 5 |
| `tf2` | Team Fortress 2 | Source | `mp_restartgame 1` | `tf2`, 297 |

The hard restart is `restart` on GoldSrc and a `changelevel` to the current map on Source,
as for Counter-Strike. Every adapter has the map list, map change, players with kick and ban
by IP address, load values from `stats`, the console and the LAN scan.

Code: `games/valve/goldsrc.py` and `games/valve/source.py` hold the engine code (moved there
from `games/counterstrike/`), `games/valve/halflife.py` and `games/valve/sourcegames.py` the
games, `games/valve/common.py` the status query, the LAN scan and the player control.

## Status query (A2S_INFO)

| Game | folder | game | app id | version | protocol |
|---|---|---|---|---|---|
| Half-Life Deathmatch | `valve` | `Half-Life` | 70 | `1.1.2.2/Stdio` | 48 |
| Team Fortress Classic | `tfc` | `Team Fortress Classic` | 20 | `1.1.2.2/Stdio` | 48 |
| Day of Defeat | `dod` | `Day of Defeat` | 30 | `1.1.2.6/Stdio` | 48 |
| Opposing Force | `gearbox` | `Opposing Force` | 50 | `1.1.2.2/Stdio` | 48 |
| Condition Zero | `czero` | `Condition Zero` | 80 | `1.0.0.3/Stdio` | 48 |
| Day of Defeat: Source | `dod` | `Day of Defeat` | 300 | `11003710` | 17 |
| Half-Life 2: Deathmatch | `hl2mp` | `Half-Life 2 Deathmatch` | 320 | `10889068` | 17 |
| Team Fortress 2 | `tf` | `Team Fortress` | 440 | `11138802` | 17 |

The LAN scan tells the games apart by app id; a GoldSrc answer must also carry the game's
folder, and an answer without app id (the old GoldSrc layout) is classified by folder alone
(`classify()` in `games/valve/common.py`). All GoldSrc and Source adapters of one scan share
one broadcast.

**The current Source servers (DoD:S, HL2:DM, TF2) do not answer the status query from
127.0.0.1.** From the host's LAN address they answer as usual (first with a challenge,
`FF FF FF FF 41 …`, which the A2S client handles). RCON over TCP answers on both. A server
running on the LANPilot host must therefore be added with the host's LAN address, not with
`127.0.0.1`. While the Steam libraries are still starting, `status` already answers and
shows `udp/ip  : ?.?.?.?:?`; the status query only answers once the log says `Assigned
anonymous gameserver Steam ID`.

## GoldSrc games

- `maps *` lists every map twice (once per search path), names with `.bsp`, as on CS 1.6.
  Half-Life Deathmatch lists the single-player maps of the game (`c1a0` and so on) too:
  they are on the server and could be loaded. TFC and Day of Defeat list them and the maps of
  Half-Life Deathmatch as well, which have no starting places for their teams. LANPilot does not
  offer any of these for a map change (`UNPLAYABLE` in `games/valve/common.py`).
- `changelevel <map>` answers with the `…_unload.cfg`/`…_load.cfg` lines and changes at
  once; an unknown map answers `changelevel failed: '<map>' not found on server.`
- `restart` reloads the level; `stats` and `status` print the engine formats of CS 1.6.
- `kick #<userid>` for an unknown user id prints nothing.
- Round restart: only Condition Zero has `sv_restart` (as on CS 1.6). Half-Life, TFC and
  Opposing Force have neither `sv_restart` nor any other round restart (`cvarlist
  sv_restart` lists none, `cvarlist mp_` neither), so their adapters offer only the hard
  restart. Day of Defeat has `mp_clan_restartround`; on a server without players the value
  stays at 1, also across a map change, because no round runs. The restart itself still
  has to be seen with players.
- HLDS writes every RCON command to its console and log **with the password**
  (`rcon <challenge> "<password>" <command>`). Whoever can read the server's console or log
  can read the password.

### Condition Zero: bots

Measured on 2026-12-27 (build 10211), without people, with `bot_join_after_player 0` for the test:

- `bot_quota <n>` is the number of bots and counts at once, up and down. There is no
  `bot_quota_mode`; `bot_quota_match` is a variable of its own (0) that LANPilot does not touch.
- With `bot_quota 16` on a server with 16 places 15 bots join: `bot_auto_vacate` keeps one free.
- `bot_difficulty` 0 (the default) to 3 is for bots that join afterwards; `bot_kick` removes all bots
  and sets `bot_quota` to 0. LANPilot does that for a new difficulty and sets the quota again.
- The values stay over a map change (`"bot_quota" is "3"` is how the console prints them).
- `status` lists the bots as on CS 1.6: `"Waldo" 7 BOT …`.

## Half-Life mods

Measured on 2026-12-30 with the servers LinuxGSM installs, `sv_lan 1`, without players. The contract test
of LANPilot (`lanpilot.testing.contract`) passed on all nine.

| Adapter id | Game | Folder, app id | Server | GameBanana id | Limits | Map rotation |
|---|---|---|---|---|---|---|
| `ricochet` | Ricochet | `ricochet`, 60 | HLDS 10211 | 270 | time, frags | ✔ |
| `dmc` | Deathmatch Classic | `dmc`, 40 | HLDS 10211 | 558 | time, frags | ✔ |
| `svencoop` | Sven Co-op 5.26 | `svencoop`, 0 | own engine, 10269 | 54 | time | ✔ |
| `ns` | Natural Selection 3.2 | `ns`, 70 | HLDS 10211 | 152 | time | ✔ |
| `ts` | The Specialists 3.0 | `ts`, 70 | HLDS 10211 | 62 | time, frags | ✔ |
| `ahl` | Action Half-Life | `action`, 70 | ReHLDS 3.15 | 1218 | time, frags | ✔ |
| `brainbread` | BrainBread 1.3.37 | `brainbread`, 70 | HLDS 8684 | 39 | time, frags | one map late |
| `bdef` | Base Defense | `bdef`, 0 | HLDS 6153 | 6368 | – | – |
| `vs` | Vampire Slayer VI | `vs`, 70 | HLDS 8684 | 5345 | time | ✔ |

GameTracker files the maps of all of them under `hl`, but knows none of the ones tried from Action Half-Life
and BrainBread. The status answers and what they mean for telling the games apart are in
[../protocols/goldsrc.md](../protocols/goldsrc.md), as well as the fragments of Sven Co-op and the
half second between two parts of `maps *`, for which LANPilot waits longer (`MAP_LIST_QUIET_SECONDS`).

- Status, map list, map change, `restart`, `stats`, `say`, `addip`, `listip`, `writeip`, `cmdlist`, `cvarlist`
  and the refusal of a wrong password are those of the engine, as on Half-Life. The format strings of the
  player list in the engine libraries are the same on all builds; no player was seen.
- **Time limit:** with `mp_timelimit 1` the map changed after one minute, on Ricochet, The Specialists and
  Vampire Slayer after two. On Base Defense nothing happened within four minutes: the game ends with a win or
  a defeat. There LANPilot offers neither limits nor the order of the maps.
- **Frag limit:** `mp_fragsleft` follows `mp_fraglimit` as on Half-Life (9999 without players, 7 on Action
  Half-Life). Natural Selection, Vampire Slayer and Base Defense do not use it; on the co-op game Sven Co-op LANPilot
  leaves it out. Vampire Slayer has `mp_roundlimit`, whose effect needs players.
- **Which map comes next** is decided by Sven Co-op and BrainBread when a map *begins*, by the others when it
  ends. On Sven Co-op `mp_nextmap_cycle` holds the name and can be set, so LANPilot does that with a new
  order, and the game then goes on behind that map. `mp_nextmap` was ignored when the time was over.
  BrainBread has no such variable: a new order counts from the map after the next one.
- **Every map of Sven Co-op sets its own time limit** when it loads (0 on campaign maps, 30 to 99 on others).
  LANPilot sets kept limits again after a map change.
- **Map cycle on ReHLDS** (Action Half-Life, also common for Counter-Strike 1.6): `motd` refuses a plain file
  name, LANPilot then reads the file as `/mapcycle.txt`.
- Natural Selection and Action Half-Life allow settings such as `"\minplayers\4"` behind a map. They hold
  characters LANPilot does not send, so writing a new order leaves only the names of the maps.
- **Round restart:** The Specialists have `restartround`, Vampire Slayer `sv_restart` and `sv_restartround`. On an
  empty server nothing showed whether they work, so LANPilot offers only the hard restart; the
  console takes them.
- **Bots:** The Specialists (`addbot`), Action Half-Life (`mp_bots`) and Vampire Slayer (`mp_minbots`, `mp_maxbots`)
  have some. None joined the empty dedicated servers, so LANPilot does not offer them.

Running the servers:

- BrainBread 1.3.37 does not start with the library that comes along (`undefined symbol:
  __cxa_throw_bad_array_new_length`): remove `libstdc++.so.6` from the server's folder and start it with
  `LD_PRELOAD` on the 32-bit `libstdc++.so.6` of the system.
- Vampire Slayer crashed about once in twenty map changes ("Segmentation fault"), after `changelevel` as well
  as after `restart`. Let a service manager start it again.

## Half-Life and Counter-Strike without Steam

Before Steam, Half-Life used the service WON for its server list and its keys. LAN parties still run
Counter-Strike 1.5 this way, today mostly through the community's replacement WON2. Measured on 2026-12-31 with the
two servers LinuxGSM installs (`cswon`, `hlwon`): HLDS 3.1.1.1, build 2615 of 2003, network protocol 46, started with
`-insecure -noipx` and `sv_lan 1`. The contract test of LANPilot passed on both.

| Adapter id | Game | Folder | Soft restart | Limits | Map rotation | Images |
|---|---|---|---|---|---|---|
| `cs15` | Counter-Strike 1.5 | `cstrike` | `sv_restart 1` | time, rounds, wins | ✔ | those of CS 1.6 |
| `hlwon` | Half-Life Deathmatch (WON) | `valve` | – | time, frags | ✔ | those of `hldm` |

Code: `games/valve/won.py`. What is different from the Steam version:

- **The status query is another one.** The server does not answer A2S_INFO, only the older `details`; the fifteen
  current GoldSrc servers tried at the same time do not answer that one. The LAN scan therefore asks both. The answer is
  in [../protocols/goldsrc.md](../protocols/goldsrc.md#servers-from-before-steam).
- **`kick #5` does nothing, and the server does not say so.** It wants a space: `kick # 5`. Tried with an HLTV proxy:
  the first form left it on the server, the second removed it. With a message the server's log shows the whole command
  as the reason.
- **`motd_write` without a text crashes the server** and empties the file `motdfile` names (three of three). LANPilot
  always sends the maps with it, but nobody should type it into the console.

The same as on the Steam version: `maps *`, `changelevel` (also the refusal of an unknown map), `restart`, `stats`, `say`,
`addip`, `listip`, `writeip`, the map cycle over `motd_write`, the longest line (510 bytes were answered, 511 not),
`cmdlist` and `cvarlist`, and a server that writes the password into its log with every command.

- **Time limit:** on the empty servers the next map came late with `mp_timelimit 1`: after three minutes on Half-Life
  and after five on Counter-Strike 1.5, once `mp_timeleft` had long been 0. Both games then went on with the maps LANPilot had
  set, in that order. LinuxGSM's configuration sets `mp_timelimit` again with every map; LANPilot puts kept limits back.
- **Round restart:** the log of the empty CS 1.5 server shows `Restart_Round_(1_second)` and `Round_Start`.
- An HLTV proxy counts as a player in the status answer. The player list leaves it out, as on the Steam version.
- No bots: neither game registers variables for them.
- Not seen: a player in the list, a ban, and the teams of CS 1.5, which LANPilot reads from the player's model as on
  CS 1.6 (`user <id>` prints the same lines).
- **The server announces itself even with `sv_lan 1`:** within five and a half minutes the Half-Life server sent one
  byte to each of the five master servers of WON2 it had found. The start parameter `-nomaster` empties that list.
- Other games on this server (Team Fortress Classic, Ricochet and Deathmatch Classic come along) were not tried, and
  the scan does not list them.

## Source games

DoD:S and HL2:DM answer RCON exactly like CS:Source (the same engine build 11003710 for
DoD:S): `maps *` prints `PENDING:   (fs) <map>` without `.bsp`, `changelevel` to a known map
prints nothing, an unknown map answers `Failed to find map <map>`, `kickid` for an unknown
id answers `userid "<id>" not found`, `stats` prints the Source 1 columns (`CPU`,
`In_(KB/s)`, … `FPS` …). The `status` header names the player columns `# userid name
uniqueid connected ping loss state  adr`, as on CS:Source.

- `mp_restartgame <seconds>` exists on both ("game will restart in the specified number of
  seconds"); `mp_restartround` exists on HL2:DM, `mp_clan_restartround` on DoD:S. A server
  without players hibernates, and the value then stays set until the server wakes up.
- DoD:S and HL2:DM have no bots to play against: DoD:S has the cheat `bot`, HL2:DM `hl2mp_bot_add`, whose
  bots stand around. They were used for the player lists.
- **Teams and scores** come from a line of script, as on CS:Source
  ([counter-strike.md](counter-strike.md#counter-strike-source)), measured with bots on 2026-12-28.
  TF2: 2 Red, 3 Blue; DoD:S: 2 Allies, 3 Axis; HL2:DM: 0 without `mp_teamplay`, else 2 Combine, 3 Rebels
  (these two not seen). The score is `m_iFrags`; on TF2 and DoD:S this is not the number of the
  game's own scoreboard, which also counts captures.
  The ping is calculated as on CS:Source; the scripts answer here too, but no person was connected.

### Team Fortress 2

- RCON answers like the other Source games; `status` has an extra `account :` line (`not
  logged in  (No account specified)`) and `tags`, which the parser skips.
- `maps *` lists 238 maps, among them `background01` (the menu background) and
  `itemtest`; they stay in the stored list, but LANPilot does not offer them.
- **A map change takes 25 seconds and more** (about 40 s with four bots): the server
  answers neither the status query nor RCON while it loads, so LANPilot shows it as
  "offline" for that time. `changelevel` itself answers at once (empty).
- `mp_restartgame 1` is carried out also on an empty server: the value is back at 0 a few
  seconds later.
- Bots (`tf_bot_add <n>`) join only with `tf_bot_join_after_player 0`, and not on maps
  without a navigation mesh (`pl_badwater` on the test server). In `status` they read `#
  <userid> "<name>" BOT active`, as on CS:Source; LANPilot lists them as bots, kicks them
  (`kickid`; with `tf_bot_quota` set, the server adds a new bot at once) and refuses to ban
  them (no IP address).

- **Number and difficulty** (measured 2026-12-27, `koth_viaduct`): `tf_bot_quota` and
  `tf_bot_quota_mode` (`normal`, `fill`, `match`) work like CS:Source's `bot_quota`, and so does
  `tf_bot_difficulty` (0 to 3, default 1, for bots that join afterwards). `tf_bot_kick all` removes the
  bots and sets the quota to 0, but only if there were any; without `all` it does nothing.
  An empty server hibernates (`tf_allow_server_hibernation 1`) and takes no bots in until a person
  joins. With both switched off for the test, bots came once the map was loaded with a quota or one
  bot was there; a quota set on a server that had been empty since the map was loaded brought
  none within 20 seconds. The values stay over a map change.

## Garry's Mod, Left 4 Dead, Insurgency, Black Mesa and more

Measured on 2026-12-31 with the servers LinuxGSM installs, `sv_lan 1`, without people. The contract test of
LANPilot passed on all seven, and every game type LANPilot offers was loaded once through the adapter.

| Adapter id | Game | Folder, app id | Server | GameTracker, GameBanana id | Game types | Limits | Map rotation |
|---|---|---|---|---|---|---|---|
| `hldms` | Half-Life Deathmatch: Source | `hl1mp`, 360 | 11345314 | `hl`, 1378 | – | time, frags | map cycle file |
| `blackmesa` | Black Mesa | `bms`, 0 | 100002 | –, 12 | – | time, frags | `nextlevel` |
| `insurgency` | Insurgency (2014) | `insurgency`, 0 | 2.4.2.4 | `insurgency2014`, 5237 | 14 | time, rounds, wins | `nextlevel` |
| `doi` | Day of Infamy | `doi`, 0 | 3.2.1.5 | –, 5531 | 12 | time, rounds, wins | `nextlevel` |
| `l4d` | Left 4 Dead | `left4dead`, 500 | 1.0.4.5 | `l4d`, 222 | 3 | – | – |
| `l4d2` | Left 4 Dead 2 | `left4dead2`, 550 | 2.2.4.3 | `left4dead2`, 3456 | 5 | – | – |
| `gmod` | Garry's Mod | `garrysmod`, 4000 | 2026.04.29 | `garrysmod`, 73 | from the server | – | – |

`maps *`, `changelevel`, `stats`, `say`, `cvarlist`, `kickid`, `addip` and the refusal of a wrong password are
those of the engine. How the status answers tell the games and the game types apart is in
[../protocols/source.md](../protocols/source.md). The player lists of Insurgency, Day of Infamy and Left 4
Dead have the rate before the address, as on CS:GO. No person was on any of the servers.

The maps of each game type (`games/valve/insurgency.py`, `left4dead.py`) come from the games' own files:
`maps/<map>.txt` on Insurgency and Day of Infamy, the mission files on Left 4 Dead. The server does not tell
them. Maps LANPilot does not know are offered with every game type.

### Half-Life Deathmatch: Source

- Teams, scores, ping and the map cycle file work over the command `script`, as on HL2:DM.
- **On an empty server the game's clock stands still** (`script printl(Time())` gave 1.005 twice, five seconds
  apart), and there are no bots. So neither the end of the time nor the frag limit was seen; both variables
  can be set and read. What was seen is the order of the maps: with `mp_mapcycle_empty_timeout_seconds 20` the
  empty server went from one map of LANPilot's file to the next.
- `mp_restartgame 1` stays at 1 there, so LANPilot offers only the hard restart.

### Black Mesa

- An engine from before the command `script`: players have neither teams nor scores in LANPilot.
- **`mp_timelimit` is a number of seconds**, not minutes. The game reads it when a match begins, after a warm-up
  of 30 seconds (`mp_warmup_time`), also on an empty server: 45 changed the map 85 seconds after it was loaded
  (30 + 45 + 10 for the scores). Set to 5 or 100 in the middle of the match it changed nothing for that match.
- `nextlevel` waits for the end of the match, unlike on CS:Source, and is empty again after it.
- `mp_restartgame` exists, but the game did not act on it, with a bot in the match either.
- `maps *` lists 110 maps; 12 are for multiplayer (`dm_…`), the campaign and the menu backgrounds are left out.
- `cvarlist` holds variables with quotation marks in their names, which LANPilot leaves out.
- `bot_add` needs `sv_cheats 1`; the bots stand around.

### Insurgency and Day of Infamy

- `changelevel <map> <game type>` loads a map with a game type. **A game type the map does not have is replaced
  without a word** (`contact infiltrate` became Skirmish). The status answer names the one that runs, and the
  places follow it: 32, or 6 when the people play together against the game.
- **A playlist wins over every order.** `sv_playlist` lets only its own maps and game types through; for
  `changelevel embassy push` the server loaded `verticality_night` with Conquer. LinuxGSM sets `nwi/coop` on
  Insurgency. LANPilot empties the variable before it changes the map or names the next one; the
  configuration sets it again with the next map, so the server is as before afterwards.
- `nextlevel "<map> <game type>"` holds for one change. With the playlist back in place `nextlevel` was ignored
  and a map of the playlist came. LANPilot therefore empties the playlist each time it names a map.
- `mp_restartgame 1` is carried out (the value is back at 0 a few seconds later).
- **The game type sets `mp_maxrounds` anew with every map**; `mp_winlimit` stays, `mp_timelimit` too unless the
  configuration sets it. LANPilot sets kept limits again after a map change. Without people no match
  begins, so no limit was seen to end one.
- A map change takes 15 to 25 seconds, in which the server answers nothing.
- **`changelevel_next` can crash the server of Insurgency** ("Crashing...") when it follows another map change too
  soon: five times out of five 18 seconds after a map change from Survival to Ambush, not after 30 seconds.
  `changelevel` went well after 18 seconds, too. LANPilot does not send `changelevel_next`.
- Bots exist (`ins_bot_add`, `doi_bot_add`; `ins_bot_quota`, `doi_bot_quota`), but the quota brought none on an
  empty server. LANPilot does not offer them; the game types against the game bring their own.

### Left 4 Dead

- The game goes along its campaigns by itself, so LANPilot offers neither limits nor an order of the maps.
- **Left 4 Dead:** `mp_gamemode coop`, `versus` or `survival`, then `changelevel`. An unknown game type is refused
  (`Invalid mp_gamemode value`). Versus has maps of its own (`l4d_vs_…`), except in the later campaigns.
- **Left 4 Dead 2** hides `mp_gamemode`, and `changelevel` ignores a game type behind the map. Only `map <map>
  <game type>` changes it, which starts the server's game anew: people have to join again. LANPilot uses it
  only when the game type changes. An unknown game type becomes Co-op.
- Places: 4, in Versus and Scavenge 8. The difficulty is `z_difficulty` in the console.

### Garry's Mod

- **The server closes the connection when an RCON packet begins with the byte 0x16**, which it takes for the
  start of TLS. That is every packet of 22 bytes, so every command *and every password* of 12 characters,
  and of 268. LANPilot makes such a packet one null byte longer (`avoid_tls_byte`), which the server accepts.
- Game modes: `gamemode <name>` chooses the one for the next map. LANPilot asks the server for its game modes with a
  line of Lua (`lua_run`), so added ones show up too. Maps are not bound to a game mode.
- Teams and scores also come from a line of Lua, tried with a bot (`bot`), which was also kicked.
- `mp_timelimit 1` did nothing: the game changes maps only where a game mode asks for it, with settings of its
  own (Trouble in Terrorist Town: `ttt_round_limit`, `ttt_time_limit_minutes`). Hence no limits and no order.

## Source mods

Measured on 2026-12-31 with the servers LinuxGSM installs, `sv_lan 1`, without people. The contract test of
LANPilot passed on all fifteen, and every map they list was loaded once (Action: Source on 2027-01-01).

| Adapter id | Game | Folder, app id | Server | GameTracker, GameBanana id | Limits | Map rotation | Soft restart | Teams, scores |
|---|---|---|---|---|---|---|---|---|
| `nmrih` | No More Room in Hell | `nmrih`, 0 | 1.1.5.0 | –, 124 | time | `nextlevel` | – | – |
| `zps` | Zombie Panic! Source | `zps`, 17500 | 3108 | –, 119 | time | `nextlevel` | – | – |
| `fof` | Fistful of Frags | `fof`, 0 | 649 | –, 1999 | time | map cycle file | – | yes |
| `tf2c` | Team Fortress 2 Classified | `tf2classified`, 0 | 5208 | `tf2`, 5418 | time, rounds, wins | map cycle file | `mp_restartgame 1` | yes |
| `cure` | Codename CURE | `cure`, 0 | 5000002 | –, 5483 | time | `nextlevel` | – | – |
| `dystopia` | Dystopia | `dystopia`, 17580 | 1.5.9.117 | –, 143 | time, rounds | – | `map_restart` | – |
| `empires` | Empires | `empires`, 17740 | 2.39.4.3522 | –, 231 | time | `nextlevel` | – | – |
| `iosoccer` | IOSoccer | `iosoccer`, 0 | 1.0.1.02 | –, 6705 | length of a match | `nextlevel` | `sv_restart 0` | yes |
| `jbep3` | Jabroni Brawl: Episode 3 | `jbep3`, 0 | 180 | –, 6716 | time | `nextlevel` | `mp_restartgame 1` | – |
| `mcv` | Military Conflict: Vietnam | `vietnam`, 29070 | 1.38.0.0 | –, 17687 | – | – | `mp_restartgame 1` | – |
| `pvkii` | Pirates, Vikings and Knights II | `pvkii`, 17570 | 1.0.1.1 | –, 236 | time | `nextlevel` | – | yes |
| `sfclassic` | SourceForts Classic 1.0 RC7 | `sfclassic`, 0 | 4630212 | `hl2dm`, 142 | time | `nextlevel` | – | – |
| `zmr` | Zombie Master: Reborn b6 | `zombie_master_reborn`, 0 | 6630498 | `hl2dm`, 353 | time, rounds | `nextlevel` | `roundrestart` | – |
| `brainbread2` | BrainBread 2 | `brainbread2`, 0 | 1.0.5.1 | –, 5681 | time per kind of map | `nextlevel` | – | – |
| `actionsource` | Action: Source | `ahl2`, 0 | 0.0.08 | – | time, frags, rounds | `nextlevel` | – | – |

`maps *`, `changelevel`, `stats`, `say`, `cvarlist`, `kickid` and the refusal of a wrong password are those of
the engine (but not on Military Conflict: Vietnam). A map change takes 2 to 15 seconds, at most 50.

- **An empty server sleeps**: the clock of the game stands still and bots are thrown out again. On No More Room in
  Hell, Fistful of Frags, Codename CURE, Empires and Action: Source no way was found to keep it awake, so the end of a match, bots
  and a round restart were not seen there. `mp_restartgame` stays at 1 on them and LANPilot does not offer it.
- `nextlevel` was tried with `changelevel_next` and with `mp_mapcycle_empty_timeout_seconds`: No More Room in Hell,
  Zombie Panic!, Codename CURE, Empires and Team Fortress 2 Classified take the map it names, once.
  **Fistful of Frags and Dystopia ignore it** and go on in their map cycle file.

  So do IOSoccer, Jabroni Brawl, Pirates, Vikings and Knights II, SourceForts Classic, Zombie Master: Reborn and
  BrainBread 2. Action: Source took it with `changelevel_next`.
- Pirates, Vikings and Knights II and SourceForts Classic sleep as well: the end of a match and a round restart were not
  seen, the latter is not offered. `mp_mapcycle_empty_timeout_seconds` took the map named in `nextlevel`.

### Zombie Panic! Source

- **`status` answers nothing over RCON**; the game prints a list of its own to the server's console only. LANPilot
  takes the players from `users`, which has ids and names, but neither pings, addresses nor whether a player is a
  bot. Without addresses there is no ban.
- With two bots of the developers (`sv_zps_bot_enable 1`, needs `sv_cheats 1`) `mp_timelimit 1` changed the map
  after 66 seconds to the one in `nextlevel`; one bot was kicked. `mp_restartgame 1` did nothing.

### No More Room in Hell

- The command `script` works, but its output goes to the server's console only (with `developer 1`), not to RCON. So there are neither
  scores nor a map cycle file.
- The status answer names the rules (`NMRiH: Classic`) and, in its tags, `objective` or `survival`; the map
  decides which.

### Fistful of Frags

- `mapcyclefile` can name a file written by a script, and `changelevel_next` follows it. The configuration sets it
  back with every map; LANPilot names it again, as on CS:Source.
- **The server leaves maps that do not fit**, a few seconds after they are loaded and to the next one of its cycle:
  the maps for 12 players (`fof_…_12`) when it has more places, those with horses (`fofhr_…`) unless
  `fof_sv_allow_horse_riding_maps` is 1, and those for Teamplay (`tp_…`) in Shootout. LANPilot then shows the map the
  server went to; the reason is only in the server's log (`WARNING! …`).
- The game mode (`fof_sv_currentmode`, 1 Shootout, 2 Teamplay, 3 Break Bad, 4 Elimination, 5 Versus, 6 Course) could not
  be chosen over RCON: the server configuration sets it again while the map loads. For another mode change it
  there. `vs_…` and `cm_…` maps stayed in Shootout, but are made for modes of their own.
- Teams by number: 2 Vigilantes, 3 Desperados, 4 Bandidos, 5 Rangers, 6 Zombies (as the game names them; no player seen).
- The server crashed once while it loaded `tp_snowy`.

### Team Fortress 2 Classified

- Bots, limits and scripts are those of Team Fortress 2: `tf_bot_quota`, `tf_bot_quota_mode`,
  `tf_bot_difficulty`, `tf_bot_kick all`. Bots only came with `tf_bot_join_after_player 0` and
  `tf_allow_server_hibernation 0`.
- Up to four teams: 2 Red, 3 Blue, 4 Green, 5 Yellow, all seen with bots.
- **Scripts write their files to `vscript_io`**, not to `scriptdata`. With a file `mapcyclefile` does not find, the
  server loads the same map over and over.
- With `mp_timelimit 1` and bots a match ended one minute after the start of the round ("Reached Time Limit"), or
  went into sudden death first (`mp_stalemate_enable`), and the map from LANPilot's file followed.

### Dystopia

- The server ignores `nextlevel` also at the end of a match: with bots and a time limit of 1 it went to the next map
  of `mapcycle.txt`. That file cannot be written over RCON, so LANPilot offers no order of the maps.
- `map_restart` starts the map again; `mp_restartgame` does nothing. With bots, their number doubled after it
  until the next map.
- `mp_rounds` is the number of rounds. The configuration sets it and `mp_timelimit` again with every map.
- `bot_quota` is the number of bots (0 to 16). They came only with `bot_quota_nohuman 1` and
  `sv_hibernate_when_empty 0`, otherwise they wait for people. Their skill is a range (`bot_skill_min`, `bot_skill_max`), which LANPilot leaves alone.
- The server reports matches to `dystopia-stats.com`, also without a token (it is refused then).

### Codename CURE and Empires

- Codename CURE has `bot_quota` for the bots that fill up the squad; none came on the empty server, so LANPilot does
  not offer it. The difficulty is `sv_difficulty` (0 to 3) in the console.
- Empires: `emp_tutorial_2015_fix` is a tutorial and left out. `emp_coast` took over two minutes to load the
  first time.

### IOSoccer

- A match has a length, `mp_timelimit_match` (0.1 to 90 minutes, breaks and extra time not counted), and no
  `mp_timelimit`. With 1 and a goal scored, the match ended after 90 seconds and the map from `nextlevel` followed;
  a draw went on into a penalty shoot-out that bots never finish.
- `sv_restart 0` starts the match again, with 0:0 on the clock and the score. `mp_restartgame` does nothing.
- Teams: 2 Home, 3 Away. Two goalkeepers of the server are always there and count as players and bots.
- `sv_matchinfojson` prints the state of the match in the console.

### Jabroni Brawl: Episode 3

- `jb_sv_gamemode <mode>` names the game mode for the next map that is loaded, and stays. An unknown one becomes
  `battleroyale`.
  The status answer has it as a short tag, `gm:br`; every mode was run once and its tag noted.
- The map cycle the game ships with says for every map the modes it is meant for; LANPilot's table is made from it.
  The server loads any map with any mode. Modes without a map there that the server has (`test`,
  `survival`, `scihunt`, `hazardcourse`, `cooperative`) are left to the console.
- `maps *` prints `PENDING: crossfire.bsp`, without the `(fs)` of the other games. There is neither `users` nor
  `script`, so no teams and scores. `status` has the slot behind the user id, as CS:GO.
- Bots: `jb_bot_quota`, `jb_bot_quota_mode`, `jb_bot_difficulty` (0 Easy to 3 Jabroni). `bot_kick` is for bots of another
  kind and does not touch them, and a quota of 0 removes them one after another. LANPilot therefore kicks each of them
  for a new difficulty; the server fills up again. An empty server sleeps, and no bot
  comes, until `sv_hibernate_when_empty 0` and the next map.
- The server crashed once while it loaded `jb_fof_depot`; three later tries went well.
- With bots, `mp_timelimit 1` and Deathmatch, the map changed to the one in `nextlevel` after four minutes: the game first
  finishes its round. Players may vote on the next mode and map (`jb_sv_voting_enabled`); how a vote and `nextlevel`
  get on was not seen.

### Military Conflict: Vietnam

- **The server for Linux answers no command.** RCON takes the password, every command runs, but the output only goes to the
  server's own console; the answer packets are empty. Starting it with `-usercon`, as LinuxGSM does, changes nothing.
  The server for Windows was not tried.
- So LANPilot offers what needs no answer: map change with game mode, restart, messages and the console, without
  output and with a bundled list of commands. There are neither players, limits, bots, load values nor a map rotation,
  although the commands would work. A server that does not have a map says nothing either; the status then shows the
  old map.
- The maps are a table from the game's `gamemodes.txt`. If a server does answer `maps *`, its list counts.
- `game_type` and `game_mode` count for the next map, as on CS:GO, and stay. The status names both: `Classic | Conquest`.
  Every mode of the table was loaded once. "Classic | Skirmish(unused)", "Training" and "Fun" are left out.
- `mp_restartgame 1` restarts the match (seen in the server's console). With `mp_timelimit 1` the map changed after 104
  seconds to the one in `nextlevel`, but LANPilot could not tell whether a name was taken.
- Bots play also without people (`sv_hibernate_zombie_mode`), and the status counts them.

### Pirates, Vikings and Knights II

- When a map begins, the server writes the next map of its own cycle into `nextlevel`. A name set afterwards counts.
- Teams: 2 Pirates, 3 Vikings, 4 Knights, 5 Lord, as the server's scripts name them. What is played follows from the
  map's name (`bt_` Booty, `te_` Territory, `lts_` Last Team Standing); the status answer names it.
- `bot_quota` brought no bot on the empty server, so LANPilot does not offer it.

### Zombie Master: Reborn, SourceForts Classic and BrainBread 2

- Zombie Master: `bot` adds a bot, which keeps the server awake. `mp_timelimit 1` then changed the map after one minute,
  and `zm_mp_roundlimit 1` when the round was over. `roundrestart` restarts the round (and counts as one), `mp_restartgame` does nothing.
- SourceForts Classic: the server knows `map_restart` and `mp_restartround`; nothing showed whether they work.
  The status shows the server's own name, `Sourceforts Classic 1.0 [BUILD]`, whatever `hostname` in the configuration says.
- BrainBread 2: the first letters of a map decide what is played: `bba_` Arena, `bbc_` Objective, `bbd_`
  Deathmatch, `bbe_` Elimination, `bbs_` Story. Each kind has its own time limit (`mp_timelimit_arena`,
  `…_objective`, also for Story, `…_deathmatch`, `…_elimination`) of at least 10 minutes; a smaller number is not taken. With bots
  (`bot_add_human`, needs `sv_cheats 1`) the map changed after 10 minutes to the one in `nextlevel`.
  `changelevel_next` did nothing.

### Action: Source

- The Steam download of the server (app 985050) needs no account, although LinuxGSM asks for one: `steamuser="anonymous"` in
  its configuration is enough.
- `bot_quota`, `bot_add` and `mp_restartgame` exist, but nothing happens on the empty server, so LANPilot offers neither bots nor
  a round restart. `mp_timelimit`, `mp_fraglimit` and `mp_maxrounds` take their values; the end of a match was not seen.
- Modes such as "Capture the Briefcase" (`mp_allowctb`) or VIP (`mp_allowvip`) are switches in the configuration and can be set in the console.

### Not possible without an account: Blade Symphony, Nuclear Dawn

Steam gives their servers (apps 228780 and 111710) to everybody, but not the maps and the rest of the game they need: those belong to
the game itself (apps 225600 and 17710). So both could not be tried.

### Not possible: Double Action: Boogaloo

LinuxGSM lists it, but the Steam download for Linux (app 317800) has no server library (`dab/bin/server_srv.so`), only
the one for Windows. The server crashes at the start. Other projects run the Windows server under Wine.

## Limits and chat

Measured on 2026-12-28 without people on the servers.

| Game | Limits | Seen |
|---|---|---|
| Half-Life DM, Opposing Force, TFC | `mp_timelimit`, `mp_fraglimit` | the map changes when the time is over; `mp_fragsleft` follows the frag limit |
| Day of Defeat | `mp_timelimit` | the map changes; the game has no `mp_fraglimit` |
| DoD:S | `mp_timelimit` | the map changes after 60 s with `1`. `mp_winlimit` and `mp_fraglimit` exist, but their effect was not seen |
| HL2:DM | `mp_timelimit`, `mp_fraglimit` | `timeleft` follows the time limit; the map changed as soon as the only bot had reached the frag limit |
| TF2 | `mp_timelimit`, `mp_maxrounds`, `mp_winlimit` | the server's log: "Reached Win Limit", "Reached Round Limit"; the map changes when the time is over |

They count at once. Opposing Force, DoD:S and HL2:DM load the values of their configuration with the next
map, the others keep them. Opposing Force also has `mp_ctf_capture` for its CTF maps; it needs
players to be tried, so LANPilot leaves it alone.

Chat: `say <text>`, on GoldSrc as on CS 1.6, on Source as on CS:Source
([counter-strike.md](counter-strike.md#limits-and-chat)).

## Map rotation

As on Counter-Strike ([counter-strike.md](counter-strike.md#map-rotation)): the GoldSrc games get their
`mapcycle.txt` over `motd_write`, the Source games a map cycle file written by a script. With `nextlevel`
set, TF2 changed the map after the first round that was won; without it the round ended and the match
went on. All three took the next map from the file when the time was over (2026-12-28, with bots).

## Command lists

Measured on 2026-12-29 on all twelve servers.

- **Source and Source 2** print commands and variables in one list with `cvarlist`: name, value (`cmd` for a
  command), flags, help text. 1219 (DoD:S) to 2033 (TF2) entries; the flag `cheat` marks what needs
  `sv_cheats 1`. CS2 has longer columns and writes the flags without quotes.
- **CS2 sends the whole answer in one RCON packet**: 361 KB for `cvarlist`, 730 KB for `find a`.
- **GoldSrc** has `cmdlist` and `cvarlist`, both without help texts; LANPilot brings texts for the common
  ones. **`cmdlist` cuts names off after 16 characters** (`richpresence_gam`). LANPilot completes the
  names known from the games' libraries and marks others, for example those of plugins. Sven Co-op prints
  the full names.
- `cvarlist` prints the value of `rcon_password`. LANPilot keeps no values.

## Open

- Bots with people on the server: that they make room, and their skill in a game.
- Players: the player list, kick and ban follow the engine formats measured with CS 1.6
  and CS:Source; none of these servers had a player.
- The round restarts of Day of Defeat, DoD:S and HL2:DM with players.
- Everything that needs people or a running match on the games of 2026-12-30 and 2026-12-31, foremost the
  limits of Insurgency, Day of Infamy and Half-Life Deathmatch: Source.
- TF2 workshop maps (`workshop/<id>`) are not handled.
