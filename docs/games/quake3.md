# Quake 3 engine family: Quake III Arena, Call of Duty, Wolfenstein, Soldier of Fortune II, Medal of Honor

| Game | Adapter | State |
|---|---|---|
| Quake III Arena (1.32c; ioquake3 and similar should behave alike) | `q3a` | implemented, verified against a real server |
| Call of Duty (1.5) | `cod` | implemented, verified against a real server |
| Call of Duty: United Offensive (1.51) | `coduo` | implemented, verified against a real server |
| Call of Duty 2 (1.3) | `cod2` | implemented, verified against a real server |
| Call of Duty 4: Modern Warfare (CoD4X 1.8) | `cod4` | implemented, verified against a real server |
| Call of Duty: World at War (1.7) | `codwaw` | implemented, verified against a real server |
| Return to Castle Wolfenstein (iortcw 1.51c) | `rtcw` | implemented, verified against a real server |
| Wolfenstein: Enemy Territory (2.60b) | `et` | implemented, verified against a real server |
| ET: Legacy (2.86.2) | `etlegacy` | implemented, verified against a real server with bots |
| Soldier of Fortune II (1.02a, data 1.03) | `sof2` | implemented, verified against a real server |
| Medal of Honor: Allied Assault (1.11, Reborn patch 1.12 RC3.5) | `mohaa` | implemented, verified against a real server |
| Jedi Knight | – | see [Not implemented](#not-implemented) |

All of them speak the out-of-band UDP protocol of id Tech 3 on the game port: a status query
without password (`getstatus`) and RCON. The commands, the output of `status` and the way a
server lists its maps differ per game; the adapters share everything else
(`games/quake3/common.py`). What the servers send byte for byte, also for other projects:
[../protocols/quake3.md](../protocols/quake3.md).

Measured on 2026-10-21 against servers installed through LinuxGSM on Linux:

- Quake III Arena 1.32c (`Q3 1.32c linux-i386 May  8 2006`, protocol 68),
- Call of Duty 1.5 (`cod_lnxded`, protocol 6),
- Call of Duty 4 with CoD4X 1.8 (`CoD4 X - linux-i386 build 1154 May  1 2022`, protocol
  21/6). LinuxGSM installs CoD4X instead of the stock 1.7 server, and so do most LAN
  parties.
- Call of Duty: World at War 1.7 (`codwaw_lnxded`, protocol 101; LinuxGSM's package).

Everything below was observed on these servers unless marked otherwise.

## Setting up the server

| Game | Port (UDP) | RCON password | Config (LinuxGSM) |
|---|---|---|---|
| Quake III Arena | 27960 | `set rconpassword "…"` | `serverfiles/baseq3/q3server.cfg` |
| Call of Duty | 28960 | `set rconpassword "…"` | `serverfiles/main/codserver.cfg` |
| Call of Duty 4 | 28960 | `set rcon_password "…"` | `serverfiles/main/cod4server.cfg` |
| World at War | 28960 | `set rcon_password "…"` | `serverfiles/main/codwawserver.cfg` |

- LinuxGSM generates a password (`admin` + 8 characters). LANPilot needs it without spaces
  or quotes: the engines take the password as one word.
- LinuxGSM starts the servers with `+set dedicated 2` (internet: heartbeats to the master
  servers). On a LAN `dedicated 1` is enough; both answer LANPilot alike.
- **Call of Duty 1 needs `libstdc++.so.5` (32-bit)**, which Debian 13 no longer packages.
  On the test machine it came from Ubuntu's `libstdc++5_3.3.6-30ubuntu2_i386.deb`
  (checksum compared with Ubuntu's package index), unpacked into a folder of the server's
  own and passed with `LD_LIBRARY_PATH` to `./codserver start`.
- **World at War wants `rcon_password`; LinuxGSM's config template sets `rconpassword`**,
  which WaW ignores: every RCON command is then answered with `The server must set
  'rcon_password' for clients to use 'rcon'.` Rename the line.
- The WaW package is 6.5 GB compressed, about 2 GB of it single-player videos
  (`main/video/*.bik`) that a dedicated server does not need; on the test machine it was
  unpacked while downloading, without them (6.7 GB on disk).
- Call of Duty 1, CoD4 and WaW use the same default port; for the test they ran side by
  side with CoD 1 on 28962 and WaW on 28964.

## Status: `getstatus`

`FF FF FF FF getstatus\n` is answered with one datagram, without password:

```
FF FF FF FF statusResponse\n
\sv_hostname\LinuxGSM\mapname\q3dm17\g_gametype\0\sv_maxclients\16\g_needpass\0\…\n
0 0 "Sarge"\n
<score> <ping> "<name>"\n …
```

| Key | Quake 3 | CoD 1 | CoD4X | WaW |
|---|---|---|---|---|
| server name | `sv_hostname` (with colour codes `^1`…) | same | same | same |
| map | `mapname` | same | same | same |
| game type | `g_gametype` = `0` FFA, `1` Tournament, `3` TDM, `4` CTF (`2` is single player) | `dm`, `tdm`, `sd`, `re`, `bel`, `hq` | `dm`, `war`, `sd`, `sab`, `dom`, `koth` | `dm`, `tdm`, `sd`, `sab`, `dom`, `koth`, `ctf`, `twar` (War) |
| slots | `sv_maxclients` | same | same (32, of which `sv_privateClients` 2) | same |
| password | `g_needpass` `0`/`1` | `pswrd` `0`/`1` | `pswrd\1` **only when a password is set**; no key otherwise | `pswrd` `0`/`1` |
| game | `version` `Q3 1.32c …`, `gamename` `baseq3` | `gamename` `Call of Duty`, `shortversion` `1.5` | `gamename` `Call of Duty 4`, `version` `CoD4 X …` | `gamename` `Call of Duty: World at War`, `shortversion` `1` |

- Bots are listed among the players (`0 0 "Sarge"`), so the player count includes them.
- `getinfo <challenge>` answers `infoResponse` with fewer keys (`clients`, `hostname`,
  `gametype`; CoD4X also `pswrd`). LANPilot uses `getstatus`, which has everything.
- Colour codes: `^` followed by any character other than `^`; LANPilot removes them from
  names, as the engine's own `Q_CleanStr` does.

## RCON

- Request: `FF FF FF FF rcon "<password>" <command>\n`. The quoted password works on all
  three. **One command per packet**: `echo a; echo b` printed `a; echo b`, and a line break
  ends the command (`echo a\necho b` printed `a`).
- Answer: `FF FF FF FF print\n` + text, in packets of up to about 1000 bytes (`cvarlist`
  on Quake 3: six packets within 4 ms). There is no end marker; a map change printed three
  packets over 360 ms with gaps of about 100 ms. LANPilot waits until 300 ms pass without
  another packet.
- The console log of the command is part of the answer (`addbot` prints the bot's skill
  files; a map change prints the whole level load, including local file paths).
- **Wrong password**: `Bad rconpassword.` (Quake 3, CoD 1), `Bad rcon` (CoD4X),
  `Invalid password.` (WaW). No lockout
  was observed from localhost after eight wrong attempts in a row on CoD4X. LANPilot does not
  send a refused password again.
- **Rate limit: Quake 3, Call of Duty 1 and WaW drop every RCON packet that arrives less
  than 500 ms after the previous one, without an answer** – whoever sent it, and also
  packets with a wrong password. Measured with two commands sent 0 to 1 s apart: the second
  was lost up to 450 ms (Quake 3) and 500 ms (CoD 1; WaW in one of two tries), answered
  from 500 ms (Quake 3) and 550 ms (CoD 1, WaW). CoD4X answered every command, even sent
  at the same moment. LANPilot keeps 700 ms between its commands to these three; another
  RCON user at the same time can still make a command go unanswered ("The server did not
  answer").

## Maps and game types

| | Quake 3 | CoD 1 | CoD4X | WaW |
|---|---|---|---|---|
| list maps | `dir maps bsp`: all `.bsp`, also those inside the pk3 archives (36 on the test server) | `dir maps/mp bsp`: the 16 multiplayer maps (`dir maps bsp` lists the single-player levels) | **impossible**: no `dir` command (73 commands, see `cmdlist`), maps are fast files (`zone/english/mp_*.ff`); `which` finds no fast file | **impossible**: `dir` and `fdir` exist but find no fast file (`0 files listed`) |
| change map | `map <name>` | same | same | same |
| unknown map | `Can't find map maps/<name>.bsp` | `Can't find map maps/mp/<name>.bsp` | `^1Error: Can't find map <name>` + `A mod is required to run custom maps` | `^1Error: Can't find map "<name>".` + `A mod is required for custom maps` |
| change game type | `g_gametype <code>` (answer `g_gametype will be changed upon restarting.`), then `map` | same | same | same; an unknown type becomes `dm` at the next load (`g_gametype bogus is not a valid gametype, defaulting to dm`) |
| rotation | `vstr` chains (`set m1 "map q3dm1; set nextmap vstr m2"`) | `sv_mapRotation` (empty by default) | `sv_mapRotation` `gametype war map mp_backlot …`; `map_rotate` loads the next entry | `sv_mapRotation` `map mp_airfield map mp_asylum …` (all 23 maps in LinuxGSM's config) |
| soft restart | `map_restart` (match restarts, players stay) | `map_restart` (no `fast_restart` in CoD 1) | `fast_restart` (round restarts, level stays) | `fast_restart` |
| hard restart | `map <current>` | `map <current>` | `map_restart` (reloads the level, players stay) | `map_restart` (game type kept) |

- The map lists of `cod4` and `codwaw` are therefore the stock maps from LANPilot's
  catalogue (21 and 23) plus every map named in `sv_mapRotation`, which is where LAN
  parties configure custom maps.
- Every map is listed once per game type, as for Unreal Tournament; a change sets
  `g_gametype` and then loads the map. Map names that go into a command must match
  `[A-Za-z0-9_-]{1,64}`; game types must be one of the adapter's codes.
- **A pending game type**: `g_gametype` is latched until the next level load or
  `map_restart`. Quake 3 and CoD 1 drop a pending value when the running one is set again;
  so does WaW; **CoD4X does not** (`g_gametype sd` while `sd` runs and `dm` is pending left `dm`
  pending, and the next `map_restart` loaded `dm`; `gametype war` too). Setting another
  value replaces the pending one on all three. LANPilot sets the game type with every change,
  and puts the old one back when the map then turns out to be missing; on CoD4X the new one
  stays pending in that case and takes effect with the next restart.
- The cvar answer: `"g_gametype" is:"sd^7" default:"dm^7"` (Quake 3, CoD 1) and
  `"g_gametype" is: "sd^7" default: "dm^7" info: "Current game type^7"` + `latched: "dm"`
  (CoD4X).
- Map names in the catalogue: Quake 3's long names come from the arena scripts in
  `baseq3/pak*.pk3` (`longname`); those scripts also say which game types a map is made for
  (`type "ffa tourney team ctf"`), which LANPilot does not use – the server accepts any
  combination. CoD 1's arena file names its maps only by key; CoD4's names are the ones the
  game shows. WaW's come from the localized strings in its fast files
  (`zone/english/localized_common_mp.ff`, zlib-compressed after a 12-byte header): the
  `PATCH_*` name where the release renamed a map (`mp_kwai` "Banzai", `mp_stalingrad`
  "Corrosion", `mp_docks` "Sub Pens"), otherwise `MPUI_*`.

## Players: `status`

```
map: q3dm1
num score ping name            lastmsg address               qport rate
--- ----- ---- --------------- ------- --------------------- ----- -----
  0     0    0 Sarge^7               100 bot                       0 16384
```

- Columns: Quake 3 `num score ping name lastmsg address qport rate`; CoD 1 and WaW add
  `guid` before the name; CoD4X prints a header block (`hostname:`, `version :`, …, `map     :`) and
  the columns `num score ping playerid steamid name lastmsg address qport rate`. LANPilot
  reads the header to know how many fields come before and after the name (names may
  contain spaces, the other fields never do).
- `ping` is `CNCT` or `ZMBI` while a client connects or leaves (from the engine source,
  not observed). Bots have the address `bot`, ping 0; CoD4X bots have playerid and steamid
  `0`.
- **The slot (`num`) is reused** when a player leaves. LANPilot reads `status` again before a
  kick or ban and acts only if the slot still holds a player of that name.
- Bots to test with: Quake 3 `addbot <name> <skill>`; CoD4X `set scr_testclients <n>`, which
  needs the server started with `+set developer 1 +set developer_script 1`
  (`developer_script is write protected` otherwise). No bots on CoD 1; on WaW none were
  tried, so its player rows are unmeasured (the header was: as CoD 1).
- Human players were not available on any test server; their rows (address `ip:port`) are
  taken from the engine source and the CoD4X column layout.

### Kick and ban

| | Quake 3 | CoD 1 | CoD4X | WaW |
|---|---|---|---|---|
| kick | `clientkick <slot>` → `broadcast: print "Sarge^7 was kicked\n"` | `clientkick <slot>`; unknown slot `Client 3 is not active` | `clientkick <slot> <reason>` → `Player kicked: bot2 ^7id: 0` + `Reason: …`; unknown slot `Player 1 is not on the server` | `clientkick <slot>`; with a reason it prints `Usage: clientkick <client number>` and kicks nobody |
| ban | `addip <ip>` adds to `g_banIPs` (with `g_filterBan 1`, the default), then `clientkick`; `removeip <ip>` → `Removed.` | `banClient`, `banUser`, `tempBanClient` | `permban`, `tempban`, `banUser`, `banClient`, `unban` | `banClient`, `banUser`, `tempBanClient` |

- **LANPilot bans only on Quake 3**, by IP address. The ban lasts until the server restarts
  (the cvar is not saved). CoD 1, CoD4X and WaW ban by player id: on CoD4X, `permban 4 test ban`
  banned the bot with `id: 0` and `IP: bot` (`adminactions.log`), and bots all have id 0.
  LAN players without a key or Steam may share an id the same way, so one ban could lock
  out everyone; until that is measured with real players there is no ban for Call of Duty.
- CoD4X's reasons must not contain `" ; % / \` (its own usage text). LANPilot reduces a
  reason to letters, digits, spaces and `.,!?()_-`, at most 64 characters. Quake 3 and
  CoD 1 take no reason.

## Bots (Quake 3)

Measured on 2026-12-27 with Quake III Arena 1.32c, without people on the server.

- `bot_minplayers <n>`: the server fills up with bots until `n` players are there, and removes
  bots when there are more. It adds or removes **one every ten seconds**.
- **In the team modes the number counts per team**: `bot_minplayers 2` brought four bots in Capture
  the Flag. LANPilot takes the number as all players together and sends half of it, rounded up; 5
  players therefore become 6.
- At `bot_minplayers 0` the server stops looking after the bots, and those that play stay. LANPilot
  removes them with `kick allbots` (which also prints "Player allbots is not on the server").
- `g_spSkill` 1 to 5 ("I Can Win", "Bring It On", "Hurt Me Plenty", "Hardcore", "Nightmare!" in the
  game's menu) is the skill of bots that join from then on; the server's log shows it with each bot
  (`skill\ 5.00`). For a new one LANPilot removes the bots, and the server brings others.
- Both values stay over a map change; a change between a team mode and another one changes what
  the number means, so LANPilot sets it again.
- **An empty server whose time limit is over stays at the scoreboard** and brings no bots, until
  the match is restarted (`map_restart`) or a map is loaded.
- `bot_enable 0` (only read at the start) switches bots off; LANPilot then refuses to set any.
- The server keeps one place free (`sv_maxclients` − 1 bots at most, from the engine source).

- **A server with bots can hang for good while it loads a map** (1.32c): it uses a whole CPU core and
  answers nothing until it is restarted. Seen after two to four changes with three bots, also when
  the server changed the map by itself at the end of a match, and never without bots. LANPilot
  therefore sends `bot_minplayers 0` and `kick allbots` before a map change and the number
  afterwards; 15 changes between four game types in a row then went well. It cannot help when the
  server changes the map itself.

The Call of Duty games have no bots of their own.

## Limits and chat

Measured on 2026-12-28 without people on the servers.

- **Quake 3:** `timelimit`, `fraglimit` and `capturelimit` count at once (server log: "Timelimit hit.",
  "Fraglimit hit.", "Capturelimit hit.") and are part of the `getstatus` answer. All game types share
  them, and they stay over a map change. The engine saves the three by itself in `q3config.cfg`, its
  list of saved variables, as it does whoever changes them; what `q3server.cfg` sets wins at the next
  start. LANPilot remembers what the server had before it changed them
  and sets that in the game types an operator has not set limits for.
- **Call of Duty:** every game type has its own variables, `scr_<type>_timelimit` (minutes),
  `scr_<type>_scorelimit` and in some `scr_<type>_roundlimit`. The running match takes them over within
  two seconds; `ui_<type>_scorelimit` (Call of Duty, United Offensive, Call of Duty 2) or
  `ui_scorelimit` (4, World at War) shows it. Tried in every game type of all five games, with two
  exceptions: United Offensive's `bas`, `ctf` and `dom` read the score limit only when a match starts
  (`map_restart` is enough), and World at War's War takes at most 5.
- When the time is over the server goes on to the next map of `sv_mapRotation`; with an empty rotation
  it restarts the same map.
- Time limits may be fractions (`scr_sd_timelimit "2.5"`). LANPilot shows them as "set by the server"
  and sets whole minutes only.
- **Chat:** `say <text>`; the server prints nothing. `;` does not start another command. The
  tokenizer drops what follows `//`, the text travels between quotation marks, and Quake 3 replaces
  every character beyond ASCII with a dot (engine source). LANPilot sends plain ASCII ("ü" as "ue") to
  all games of the family. How it looks to a player has not been seen.

## Map rotation

Measured on 2026-12-28 without people on the servers.

- **Call of Duty** plays `sv_mapRotation` (`gametype war map mp_crash map mp_vacant …`; an entry without
  `gametype` keeps the running type). The game copies it to `sv_mapRotationCurrent`, takes the maps from
  there one by one and starts over when that is empty. Both can be set over RCON; LANPilot puts the
  part of the list that comes first into the second one. Words the game does not know are passed
  over.
  - 956 characters were taken by all five games. LANPilot stops at 950 and names a game type only
    where it changes if the list is longer otherwise.
  - Both variables are forgotten when the server restarts. Two map changes with game types were
    seen on all five games (`map_rotate`; on Call of Duty 2 also at the time limit).
- **Quake 3** runs the command in `nextmap` when a match is over. LANPilot sets
  `kick allbots; g_gametype 3; map q3dm19`: the bots go first, because the server can hang when it loads a
  map with them. The new map sets `nextmap` to `map_restart 0`, so it is set again after every
  change. Tried with `vstr nextmap`. An empty server stays at the scoreboard. When
  the server is to decide again, it gets back the value LANPilot has found (often `vstr m2` or alike).
- **As a file:** Call of Duty 2 and Quake 3 were started with LANPilot's line and file and
  played the maps in that order.

## Call of Duty: United Offensive and Call of Duty 2

Measured on 2026-10-21 against LinuxGSM's United Offensive 1.51 (`coduo_lnxded`, protocol
22) and Call of Duty 2 1.3 (`cod2_lnxded`, protocol 118). Both need `libstdc++.so.5` like
CoD 1. They use the protocol, `status` columns (with `guid`) and cvar answers described
above; what differs:

| | United Offensive (`coduo`) | Call of Duty 2 (`cod2`) |
|---|---|---|
| `gamename` | `CoD:United Offensive` (`shortversion` 1.51) | `Call of Duty 2` (`shortversion` 1.3) |
| RCON password | `rconpassword` | **`rcon_password`**: LinuxGSM's template sets `rconpassword`, and every command is then answered `The server must set 'rcon_password' …` |
| wrong password | `Bad rconpassword.` | `Invalid password.` |
| rate limit | 500 ms, as CoD 1 (lost up to 450 ms, answered from 500 ms) | the same |
| list maps | `dir maps/mp bsp`: 27 maps, its own 11 and the 16 of CoD 1 | `dir maps/mp d3dbsp`: 15 maps (`.d3dbsp` files) |
| unknown map | `Can't find map maps/mp/<name>.bsp` | `Can't find map maps/mp/<name>.d3dbsp` |
| game types | CoD 1's plus `bas` (Base Assault), `ctf` (Capture The Flag), `dom` (Domination) | `dm`, `tdm`, `sd`, `hq`, `ctf` |
| restarts | `map_restart` only, as CoD 1 | `fast_restart` and `map_restart`, as CoD4 |
| kick | `clientkick <slot>` | `clientkick <slot>`; with a reason it prints `Usage: clientkick <client number>` |
| pending game type | cleared by setting the running one | the same |

- **A level load answers only when it is done**: `map` was answered after 2.1–2.8 s
  (United Offensive, mp_kursk, mp_carentan, mp_berlin) and 2.2–2.8 s (CoD 2); one change to
  UO's mp_foy took longer than 3 s. LANPilot waits up to 15 s for the first packet of a map
  change or restart (3 s for other commands). Because the command returns after the load,
  the status read right after it is current.
- **A map that is not made for the game type falls back to Deathmatch**: UO loaded
  mp_sicily with Base Assault as `dm` (its arena file lists `dom ctf dm tdm sd re bel hq`
  for mp_sicily; Base Assault only for mp_foy, mp_italy, mp_kursk, mp_ponyri and
  mp_rhinevalley). WaW does the same with an unknown game type. LANPilot reads the status
  after a change and reports such a fallback as an error instead of success.
- Names in the catalogue: UO's maps by the places they show (its strings name them only in
  single-player texts); CoD 2's from `mp/CoD2maps.arena` (`longname` "Toujane, Tunisia").
- No bots on either; player rows are unmeasured.

## Wolfenstein: Return to Castle Wolfenstein, Enemy Territory, ET: Legacy

Measured on 2026-12-31 against LinuxGSM's iortcw 1.51c (`iowolfded.x86_64`, protocol 60), Enemy Territory
2.60b (`etded.x86`, protocol 84) and ET: Legacy 2.86.2 (`etlded`, protocol 84). No people were on the
servers; ET: Legacy had bots. For kicks and bans, connections were opened that never got past "connecting".

| | iortcw (`rtcw`) | Enemy Territory (`et`) | ET: Legacy (`etlegacy`) |
|---|---|---|---|
| `version` in `getstatus` | `iortcw 1.51c-MP linux-x86_64 …` | `ET 2.60b linux-i386 …` | `ET Legacy v2.86.2 linux-i386 …` |
| password flag | none (`getinfo` has `g_needpass`), LANPilot shows nothing | `g_needpass` | `g_needpass` |
| game types | `5` Objective, `6` Stopwatch, `7` Checkpoint | `2` Single-Map Objective, `3` Stopwatch, `4` Campaign, `5` Last Man Standing | the same and `6` Map Voting |
| rate limit | ten packets at once, then one per second | one RCON packet per 500 ms | as iortcw |
| wrong password | `Bad rconpassword.` | `Bad rconpassword.` | `Bad rconpassword` |
| kick | `clientkick <slot>` | `clientkick <slot>` | `clientkick <slot> [timeout]` |
| ban | `addip <ip>`, `removeip <ip>`, list in `g_banIPs` | the same | the same |

- **Setting up:** LinuxGSM's config for the two ET servers sets no `rconpassword`; add one. `dedicated 1`
  is a LAN server, 2 reports to the internet. Set `net_port` on the command line, because the configs load a
  map before their end.
- **The limit of iortcw and ET: Legacy counts every packet from one address, status queries included**, and
  whichever program sent it: of twelve commands 100 ms apart the first nine and the last were answered.
  LANPilot sends six at once and then one every 1.1 s. A map change with everything around it can take
  some seconds longer therefore.
- **Status rows:** iortcw prints `cl score ping name address rate`, with a colour code in front of the address
  and no port (` 0     0 CON An na           ^7192.0.2.5        25000`). ET: Legacy adds the column
  `lastConnectTime` and five lines before the table. Its bots have the address `bot`.
- iortcw writes a command it does not know **into the chat** (`broadcast: print "server: nosuchcmd"`), so a
  typing error in LANPilot's console is seen by the players.
- **Maps** come from `dir maps bsp`; iortcw's archives also hold the single-player chapters, which
  LANPilot does not offer. The arena scripts say which game types a map is made for. iortcw takes any
  combination at first and changes to Objective when the warmup is over (seen with `mp_depot` and
  Stopwatch), so stock maps are only offered with their own game types.
- **The time limit belongs to the map:** loading it, `map_restart` and the end of the warmup set `timelimit`
  to the value of the map's script. `g_userTimeLimit` replaces it (measured on all three; Last Man
  Standing takes at least 3). It counts for all game types, so LANPilot sends the value of the coming
  game type with every map change and with the next map, once an operator has set any. In Stopwatch,
  `timelimit` is the time of the first round while the second is played (engine source), so there
  LANPilot sets only `g_userTimeLimit`, and the limit counts from the next start of a map.
- **`nextmap`** works as in Quake 3 and also on an empty server: seen on iortcw and Enemy Territory after the
  time limit (99 and 149 s with a limit of one minute).
  Last Man Standing (Enemy Territory) and Checkpoint (iortcw) did not end on an empty server.
- **Map Voting** (ET: Legacy) ignores `nextmap`: without a vote the server takes a map at random (engine source; seen
  with bots) and stays in this game type. LANPilot's rotation leaves the game type out.

### Campaigns

A campaign (`4`) plays several maps in a row and starts only with its first one: Siwa Oasis (North Africa) or
Würzburg Radar (Central Europe) of the stock ones.

- **`g_gametype 4` and `map oasis` as two commands usually end as Single-Map Objective.** A moment after the
  first command the game looks at the map that still runs, finds that no campaign begins with it ("Map
  'battery' isn't a valid campaign start map, resetting game type to '2'") and takes the change back.
  In one step it works on both servers: `set lanpilot_map "g_gametype 4; map oasis"`, then `vstr lanpilot_map`.
  `vstr` answers nothing, so LANPilot looks up the map before and waits for the status to name it.
- Any other map becomes Single-Map Objective. LANPilot does not offer the other stock maps as a campaign.
- While a campaign runs its maps follow each other, and after the last one the game runs `nextcampaign`
  instead of `nextmap` (all three maps and the change behind them seen on ET: Legacy with bots; the empty Enemy
  Territory server stayed at the scoreboard of the second map). LANPilot uses the variable that counts. Campaigns are not part of LANPilot's rotation.
- `map <running map>` in the middle of a campaign ends it, so LANPilot's full restart sends `map_restart` there.

### Omni-bot (ET: Legacy)

- ET: Legacy brings Omni-bot 0.93 along, switched off. Start the server with
  `+set omnibot_enable 1 +set omnibot_path ./legacy/omni-bot`.
- `bot maxbots 5` fills up to five players, people included (within three seconds), `bot maxbots 2` sends three
  away, `bot maxbots 0` all. `bot minbots -1` switches off the number of bots that stay in any case.
- `bot difficulty 1` to `6` (default 4). Bots that play may keep their skill, so LANPilot sends them away
  (`bot kickall`) and new ones come. That they play better or worse has not been measured.
- The number and the difficulty stay over map changes and are saved in `omni-bot/et/user/omni-bot.cfg`.
- **Omni-bot prints its answers only to the server's own console.** LANPilot notes what it has set in the
  variable `lanpilot_bots` (`"5 4"`). After a restart of the server the note is gone; LANPilot then counts
  the bots that play. A change by hand (`/bot …`) goes unnoticed.

## Soldier of Fortune II

Measured on 2026-12-31 against LinuxGSM's server (`SOF2MP V1.02a linux-i386`, protocol 2004, with the data of 1.03),
without people.

- Port 20100. Protocol, `status` table and the limit of one RCON command per 500 ms are Quake 3's. LinuxGSM's
  config has an empty `rconpassword`.
- Game types are names: `dm`, `tdm`, `ctf`, `inf` (Infiltration), `elim` (Elimination), `dem` (Demolition).
  A map that is not made for the type becomes `dm`; LANPilot offers stock maps only with the types of
  their arena scripts.
- `dir maps bsp` lists 82 maps, most of them chapters of the single-player game, which LANPilot does not
  offer (they load, though).
- **Every piece of text is a packet of its own**, one per blank in front of a variable: `cvarlist` makes more than
  3000 packets in 30 ms and most of them are lost. LANPilot asks for `g_*`, `sv_*` and so on one after the other,
  and says that the list is not complete.
- `map_restart` answers nothing and takes effect after three to five seconds, together with a latched game type.
- `clientkick <slot> <reason>` shows the reason. `banip <ip>` keeps a player out, also after a restart, because the server writes
  `sof2mp.ban` (the file was seen, a restart not tried). The console command `banremove <ip>` lifts it, `banlist`
  shows all.
- `timelimit` and `scorelimit` count for all game types and stay over a map change. "Timelimit hit." was seen
  in the server's log; the score limit needs players.
- **No rotation:** the server goes on with the file named in `sv_mapcycle`, and no command writes it. LinuxGSM's
  config runs that file with `exec`, which does nothing; put `set sv_mapcycle "mapcycle.txt"` there instead.
  With `none` the match ends and the map stays.
- **Players on a network without internet wait about six seconds:** the server asks `master.sof2.ravensoft.com`
  about every address that connects, and the time counts as their ping. With LinuxGSM's `sv_maxping 250`
  it then refused with "Server is for low pings only". Set `sv_maxping 0`.
- No bots: `addbot` does nothing on this server.

## Medal of Honor: Allied Assault

Measured on 2026-12-31 against LinuxGSM's server (`mohaa_lnxded` 1.11 with the Reborn patch 1.12 RC3.5, protocol 8),
without people. Spearhead and Breakthrough have servers of their own and were not tried; the LAN scan leaves
them out.

- Port 12203 for the game and RCON (`seta rconPassword "…"`), 12300 for GameSpy's query, which LANPilot does
  not use.
- **Every packet has one more byte behind the four `FF`**: `02` to the server, `01` from it. Without it, or
  with another value, nothing comes back.
- Two commands at the same moment lose the second; 100 ms apart all were answered.
- `getstatus` has no password flag. Game types: `1` Free-For-All, `2` Team-Match, `3` Round-Based-Match,
  `4` Objective-Match.
- **Maps cannot be listed:** there is no `dir`, and `fdir` shows only the folder `maps/dm/` itself. LANPilot's list
  is the 11 stock maps and the maps in `sv_maplist`. Names contain the folder (`dm/mohdm1`,
  `obj/obj_team1`). Maps in `obj` load only as `4`, all others only as `1` to `3` ("Can't load objective map
  in non-objective game type").
- `restart` starts the match again without loading the map and without a latched game type; `map_restart` does
  not exist.
- **`sv_maplist`** is the order (`dm/mohdm2 obj/obj_team1 dm/mohdm3`): the server takes the map behind the
  running one, or the first if that is not in the list. Three changes were seen on an empty server with a
  time limit of one minute. The game type stays, also for a map in `obj`. 255 characters fit; a longer
  value empties the list. `nextmap` (only the name) comes first and is emptied afterwards; LANPilot
  uses it to say which map of the list is next.
- **A map in `sv_maplist` or `nextmap` that does not exist stops the server for good**: it ends the match, answers
  nothing any more, and only a restart of the process helps. The command `map` checks before it loads and is
  safe. LANPilot offers only maps it knows from the catalogue or from the server's own list.
- `timelimit`, `fraglimit` and `roundlimit` count for all game types. In Round-Based-Match the time limit did not end
  the match on an empty server within two minutes, in Free-For-All it did.
- `clientkick <slot>` kicks, with a reason it prints its usage. There is no command for a ban.

## Console

The raw console sends the command as it is, one per packet. Long answers arrive complete, except on
Call of Duty 2 and World at War.

**Command lists** (measured on 2026-12-29, the games above on 2026-12-31): `cmdlist` prints bare names (41 to 73), `cvarlist` flags, name
and value of every variable (191 on Quake 3, 640 on CoD4). Call of Duty 2 and World at War call it
`dvarlist`. The flag `C` marks cheats. `cvarlist sv_*` lists only names that begin so.

**Call of Duty 2 and World at War lose one character at every border between two packets**: `dvarlist` gave
`scr_dm_timeliit`, `dvarlist scr_*` the right `scr_dm_timelimit`. LANPilot leaves out the lines at the
borders and asks again for `g_*`, `scr_*` and `sv_*`, whose borders fall elsewhere. That found 258 of 260
and 1087 of 1111 variables; the overview says that there may be more. Other long answers of these two
games have the same gaps.

## LAN discovery

- The in-game browsers ask the first four ports from the default one. LANPilot broadcasts
  `getstatus` to UDP 20100–20103, 27960–27963 and 28960–28963 once per scan, with Medal of Honor's
  additional byte to 12203–12206, and tells the games apart by the answer: `gamename` `Call of Duty`, `CoD:United Offensive`, `Call of Duty 2`,
  `Call of Duty 4` or `Call of Duty: World at War`, otherwise a `version` starting
  with `Q3 ` or `ioq3` for Quake 3, `iortcw ` or `Wolf `, `ET 2`, `ET Legacy`, `SOF2MP` or
  `Medal of Honor Allied Assault` (other id Tech 3 games are not reported). `Wolf ` is the original
  Return to Castle Wolfenstein from memory; only iortcw was measured.
- Measured on the development instance over a /23: all servers on the LANPilot host were
  found with name, game type and game port (CoD 1 on 28962; WaW on 28964, outside the
  scanned ports, once 28964 was added for the test).

## Not implemented

- **Jedi Knight II / Jedi Academy**: LinuxGSM installs the engine (`jk2mvded` from JK2MV) but
  not the game's assets (`base/assets0.pk3`), which come only with the game; no test server.
