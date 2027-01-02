# Quake II, QuakeWorld, Quake Live, Warfork, Xonotic

| Game | Adapter | State |
|---|---|---|
| Quake II (3.20) | `quake2` | implemented, verified against a real server with players |
| QuakeWorld (MVDSV 1.10 with KTX 1.45) | `quakeworld` | implemented, verified against a real server without players |
| Warfork (2.15) | `warfork` | implemented, verified against a real server with bots |
| Xonotic (0.8.6) | `xonotic` | implemented, verified against a real server with bots |
| Quake Live (dedicated server 1069) | `quakelive` | implemented, verified against a real server with bots |

Quake III Arena and its closer relatives are in [quake3.md](quake3.md). What the servers send byte for
byte, also for other projects: [../protocols/quake.md](../protocols/quake.md) and
[../protocols/quakelive.md](../protocols/quakelive.md).

Measured on 2026-12-31 against servers installed through LinuxGSM on Debian 13. On all five every map
LANPilot offers was loaded once, on Warfork and Xonotic in every game type it is offered with, on
QuakeWorld and Quake Live with changing game types. The players of Quake II were real clients without a
screen. On the others kick was tried with bots (Quake Live, Xonotic, Warfork) or with connections that
never got past "connecting" (QuakeWorld).

**Not tried:** players on real clients on QuakeWorld, Warfork, Xonotic and Quake Live, so also not what
their address looks like in the player list of Warfork and Xonotic, and the ban on these; the chat
message as players see it on these.

## Setting up the server

| Game | Port | Password | Config (LinuxGSM) |
|---|---|---|---|
| Quake II | UDP 27910 | `set rcon_password "…"` | `serverfiles/baseq2/q2server.cfg` |
| QuakeWorld | UDP 27500 | `rcon_password "…"` | `serverfiles/ktx/qwserver.cfg` |
| Warfork | UDP 44400 | `set rcon_password "…"` | `serverfiles/basewf/wfserver.cfg` |
| Xonotic | UDP 26000 | `rcon_password "…"` | `serverfiles/xntserver/data/server.cfg` |
| Quake Live | UDP 27960, console TCP 28960 | `+set zmq_rcon_password …` **in the start parameters** | `lgsm/config-lgsm/qlserver/qlserver.cfg` |

- **Quake Live's remote console:** `zmq_rcon_enable`, `zmq_rcon_port` and `zmq_rcon_password` count only
  in the start parameters. LinuxGSM writes them into the configuration file, where the first two are "write
  protected" and the console stays off. With `zmq_rcon_enable 1` in the start parameters and the password only in the
  file, **the console is open to everybody without a password**; LANPilot recognizes that and refuses
  the server with a message.
- Quake Live answers the status query only with `sv_master 1`. For a LAN set `sv_serverType 1`; it then
  still logs in to Steam. Without the query LANPilot takes the status from the console.
- **QuakeWorld ends itself at the first large map** with the 32 MB it takes by default ("Not enough RAM
  allocated"): start it with `-mem 128`.
- QuakeWorld's `sv_crypt_rcon 1` (the default) needs clocks that agree to a minute. LANPilot has a
  setting for servers with `sv_crypt_rcon 0`.
- Quake II's configuration has to end with an empty line, or the engine glues the next start parameter
  to its last command.
- **Staying off the internet:** Quake II `public 0` and no `setmaster`; QuakeWorld no `setmaster` (in
  `ktx/server.cfg`); Warfork `sv_public 0`; Quake Live `sv_serverType 1`. Xonotic reports to its master
  servers *before* it reads `server.cfg`: put `sv_public 0` and empty `sv_master1` to `sv_master4` and
  `sv_masterextra1` to `sv_masterextra3` into `autoexec.cfg` in the same folder. It also sends match statistics to
  `stats.xonotic.org` (`g_playerstats_gamereport_uri ""` switches that off) and asks once for a signature of its key.

## Quake II

- **Status:** `status` without a password: `hostname`, `mapname`, `maxclients`, `needpass`, `timelimit`,
  `fraglimit`, then score, ping and name per player. There is no game type.
- **Commands arrive in words.** The server puts them together again without the quotation marks, so a
  value with spaces cannot be set. `;` separates nothing. `$name` is replaced by the value of that
  setting, `rcon_password` included, also in `say`: LANPilot takes the dollar signs out of messages.
- **Maps:** the server cannot list what its archives hold. `dir maps/*.bsp` shows unpacked maps only.
  LANPilot offers `q2dm1` to `q2dm8`, the unpacked ones and those of the rotation.
- **`map`** answers `Can't find maps/x.bsp` for a map that is missing. **`gamemap`** does not look first: the
  server then hangs for good, and so does `map` with a path in the name. LANPilot sends only `map`; players
  stay connected and join again by themselves.
- **Rotation:** `sv_maplist`, with commas instead of spaces. After a match the game plays the map behind
  the one that ran, or the first one if that is not in the list. A map in the list that the server does not
  have would hang it. With real players: q2dm1 to q2dm5 in the order that was set. On the scoreboard the game
  waits until a player presses a button.
- **Limits:** `timelimit` and `fraglimit` count at once and stay when the map changes.
- **Players:** `status`; `kick <number>` (with a reason it prints its usage); ban with `sv addip <address>`,
  until the server is started again.

## QuakeWorld

- **Status:** `status`, with the map in `map` and KTX's mode in `mode` (`2on2`, with variants behind it:
  `wipeout-wo-df`). Spectators are not in it. Limits that are 0 are left out.
- **Too many commands** in a second (`sv_rconlim`, 3 in nQuake's configuration, 10 by default) are
  refused like a wrong password. Each command counts twice when no `master_rcon_password` fits. LANPilot
  waits a second and tries once more. From then on it believes the refusal.
- Commands lose their quotation marks and get settings in place of `$name`, as on Quake II.
- **Maps:** `localinfo` has them under the numbers from 1000 on, after the command `check_maps`, which
  nQuake's configuration runs at the start (327 maps, in 8 packets). `ls` is not allowed with the normal password.
- **Modes:** they are commands for players. LANPilot sets `_k_last_xonx`, KTX's note of the last mode, to the
  number of the mode; the next map then starts with it. KTX does that only if the map is another
  one than before, so LANPilot loads `dm4` or `dm2` in between when only the mode changes. What
  `k_allowed_free_modes` forbids stays as it was, and LANPilot says so. LinuxGSM's configuration allows
  1on1 to 10on10, Free For All, Capture the Flag and HoonyMode.
- When the last player leaves, KTX goes back to its own mode and map (`k_defmode`, `k_defmap`).
- **Limits:** at once. KTX sets the time to 30 minutes if it is longer (`k_timetop`), or if there is no
  limit at all. Every map sets the limits of its mode again.
- **No rotation:** a match ends on its map; players choose the next one.
- **Players:** `status` over RCON has three lines per client; `kick <number> <reason>` and `addip <address>`.

## Warfork

- **Status:** `getstatus` as on Quake 3, with `gametype`, `clients` (bots included) and `g_match_time`
  (`Warmup`, `Countdown`, `00:15 / 15:00`, `Finished`). Bots are not in the list of players there, but in `status`.
- Every answer begins with `Rcon Packet <address of the sender>`; LANPilot leaves that line out. Answers
  end after 1400 bytes, so `cvarlist` shows only its beginning, and there is no filter.
- **Every `map` reads `configs/server/gametypes/<game type>.cfg` again**, with the limits, the list and the way
  it is played. When the game goes on by itself, all of that stays. LANPilot sets it again after a map
  change.
- **Rotation:** `g_maplist` counts only with `g_maprotation 1`; 0 (Clan Arena's default) stays on the
  map, 2 takes a random one.
  The game finds the map that runs **by the beginning of its name**: on `wfdm10` it takes `wfdm1` for it, if that comes
  first in the list, and goes on behind that. LANPilot begins the list where this does not happen. With both
  `wfdm1` and `wfdm2` among their longer namesakes there may be no such place; some maps are then left out.
- **`match restart`** works while the clock runs. During the warmup it left the server on the scoreboard for
  more than 40 seconds, so LANPilot loads the map again then.
- **Bots:** `g_numbots`, at once; `sv_skilllevel` 0 to 2 waits for the next map. Without a navigation
  file (the maps `pressure`, `return` and `shredder`) the server sets `g_numbots` back to 0.
- **Game types:** `g_gametypes_available` in the status says which ones the server allows. Race is not
  among LinuxGSM's.

## Xonotic

- **RCON:** `rcon_secure` is 1 on this server, so a plain password gets no answer. LANPilot signs every
  command for a challenge, which works with every setting. A wrong password gets no answer either; LANPilot
  then asks once more with a harmless command before it says so.
- **Status:** `getstatus`; the game type is the first part of `qcstatus`. **One answer per second and
  address**, whichever program asks. LANPilot asks up to three times. A LAN scan can miss a server that
  something on the same computer asked in the second before.
- **An empty server stands still** (`sv_autopause`). The game's own `gotomap` waits for a scoreboard, which
  does not end there. `changelevel` loads a map at once. **`map` with an unknown name ended the server's
  game for good**, `changelevel` does not.
- **Maps:** `maps` with their names. Their `.mapinfo` files say which game types they are made for; the game loads
  them with another one if the wanted one does not fit.
- **Limits:** `timelimit` and `fraglimit` are what the running match goes by; `fraglimit` counts the points of
  every game type. `timelimit_override` and `fraglimit_override` take the place of the map's own values
  from the next map on, whatever the game type. LANPilot therefore sets them again with every change of the game
  type once an operator has set limits, to -1 (the map's) where none are kept.
- **Rotation:** `g_maplist` in its order needs `g_maplist_votable 0` (no vote), `g_maplist_shuffle 0` and
  `g_maplist_selectrandom 0`. LANPilot sets these and puts the server's own values back later. Seen
  with bots: the next map of the list 20 seconds after the time limit. The game passes over maps that do not fit the
  game type, or the number of players. LinuxGSM's `sv_vote_gametype 1` lets players vote on the game type first.
- **Bots:** `bot_number` and `skill` 0 to 10. They wait for the first player unless `bot_join_empty` is 1.
- **Restart:** `resetmatch`. **Players:** `status 1`; `kick # <number> <reason>`; ban with `sv_cmd ban <address>
  86400`, a day.
- The server lists 6229 commands and settings, 2000 of them for the player's own computer; LANPilot leaves those out.

## Quake Live

- **The console** is ZeroMQ with name and password (see the protocol file). It prints chat and everything
  else as well; LANPilot cuts its own answer out with a marker. The server writes the password into its log with every
  connection.
- **Let no other program use the console while LANPilot does.** The server hangs or crashes after two clients were
  connected at the same time and both have left. LANPilot opens one connection and keeps it, also for "Test connection". If the
  console takes the password but does not answer, LANPilot says so; only a restart of the server helps.
- **Maps** are loaded with a *factory*, the game type with its rules: `map campgrounds duel`. Which map
  goes with which is in the game's `scripts/arenas.txt`; the server refuses others. Factories from the
  workshop or of your own are not offered.
- **Limits** count at once; every map change brings those of the factory again.
- **No rotation:** after a match the players vote between three maps from the file `sv_mapPoolFile`. Without
  votes the game took one of the three; what LANPilot had put into `nextmap` did not count.
- **Bots:** `bot_minplayers` fills the server up, `g_spSkill` 1 to 5. They need `bot_enable 1`, which counts from the
  next map; LANPilot sets it. In game types with teams they did not come to an empty server before the
  next map either.
- **Players:** `clientkick <number>`. There is no ban over the console; admins of the server
  (`access.txt`) can do it in the game.
