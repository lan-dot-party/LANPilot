# Running LANPilot at a LAN party

A checklist for organisers, from the week before to the evening after. Installation itself
is in [installation.md](installation.md), every setting in
[configuration.md](configuration.md).

## Before the event

**Where LANPilot runs.** On a machine in the same network as the game servers: the LAN scan
uses broadcasts, which routers do not forward, and the remote protocols send passwords in
clear text, so keep the way from LANPilot to the servers short. If the event network allows
it, put LANPilot and the game servers' admin ports into a network players cannot reach.

**HTTPS.** Put a reverse proxy with a certificate in front of LANPilot
([reverse-proxy.md](reverse-proxy.md)). Over plain HTTP, anyone on the network can read
session cookies and passwords, and LANPilot shows a warning on every page.

**Accounts.** Create the first administrator on the command line
(`lanpilot user create NAME`), then the others under "Users":

| Role | For | May |
|---|---|---|
| `viewer` | everyone who should only look | see servers, maps and players |
| `operator` | helpers at the admin desk | also change maps and game types, set the map rotation, bots and limits, write to everyone in the game, restart matches, reload levels, kick players |
| `admin` | the organisers | also ban players, manage servers, users and map images, read the audit log, use the console |

Every action is recorded in the audit log with who did it and from where. Each user picks
the language (English or German) on their "Account" page; otherwise the browser's
preference decides.

**Game servers.** Every server needs its remote control switched on, with a password of its
own (do not reuse one: LANPilot stores them encrypted, but the protocols send them in clear
text):

| Game | Switch on | LANPilot reaches |
|---|---|---|
| Counter-Strike 1.5 and 1.6, CS: Condition Zero, Half-Life DM (also the version without Steam), TFC, Day of Defeat, Opposing Force, Ricochet, Deathmatch Classic, Sven Co-op, Natural Selection, The Specialists, Action Half-Life, BrainBread, Base Defense, Vampire Slayer | `rcon_password` in `server.cfg` | UDP game port (27015) |
| CS:Source, CS:GO, CS2, DoD: Source, HL2: Deathmatch, TF2, Garry's Mod, Left 4 Dead, Left 4 Dead 2, Insurgency, Day of Infamy, Black Mesa, Half-Life Deathmatch: Source, No More Room in Hell, Zombie Panic! Source, Fistful of Frags, Team Fortress 2 Classified, Codename CURE, Dystopia, Empires, IOSoccer, Jabroni Brawl: Episode 3, Pirates, Vikings and Knights II, SourceForts Classic, Zombie Master: Reborn, BrainBread 2, Action: Source, Military Conflict: Vietnam | `rcon_password` | game port, UDP (status) and TCP (RCON); a server on the LANPilot host by its LAN address, not 127.0.0.1 |
| TrackMania Forever, Sunrise | `<authorization_levels>` in `dedicated_cfg.txt`; `xmlrpc_allowremote` for LANPilot's address | TCP XML-RPC port (5000) |
| UT99, UT2004 | WebAdmin (`UWeb.WebServer`, `ListenPort`), `AdminPassword` | TCP WebAdmin port, UDP GameSpy query port (UT99: game port + 1, UT2004: + 10) |
| UT3 | WebAdmin with `bHttpAuth=true` | TCP WebAdmin port |
| Killing Floor 2 | `bEnabled=true` in `KFWeb.ini`, `AdminPassword` in the server's `KFGame.ini` | TCP WebAdmin port (8080) |
| Chivalry: Medieval Warfare | `AdminPassword` in `[Engine.AccessControl]` of `UDKGame.ini`; **without one the console is open to everybody** | TCP RCON port (27960), UDP query port (27015); in LAN mode UDP 14001, from the same network segment |
| Natural Selection 2, NS2: Combat | `-webadmin -webdomain <address> -webuser admin -webpassword <password>` on the command line; NS2: Combat needs the server's own address, not `0.0.0.0` | TCP web interface port (80, LinuxGSM 8080), UDP query port (game port + 1, 27016) |
| Battlefield 1942, Battlefield Vietnam | `admin.enableRemoteConsole <user> <password> 4711` in `adminsettings.con`; at most 31 characters each, and **almost in clear text on the network** | TCP port of that line (4711), UDP GameSpy port (23000) |
| San Andreas Multiplayer, open.mp | `rcon_password` in `server.cfg`; open.mp also needs `rcon 1`, or `rcon.enable` in `config.json` | UDP game port (7777) |
| Multi Theft Auto | an account outside the group Admin with the rights `general.http` and `command.srun`, and the resource `runcode` ([how](games/sanandreas.md#multi-theft-auto)) | TCP HTTP port (22005) and UDP query port (22126) |
| Soldat | `Admin_Password` in `soldat.ini`, section `[NETWORK]` | TCP game port (23073) |
| Teeworlds 0.7 | `ec_port`, `ec_password` and `ec_bindaddr "0.0.0.0"` ([how](games/teeworlds.md)) | TCP `ec_port` and UDP game port (8303) |
| OpenRA | nothing but the server itself; `Server.QueryMapRepository=False` shows its maps. Connect LANPilot before the players, so that it is the host ([how](games/openra.md)) | TCP game port (1234) and UDP 35891 |
| Quake III Arena, Call of Duty (1, UO, 2, 4, WaW) | `rconpassword` (CoD 2, CoD4 and WaW: `rcon_password`) in the server's config, without spaces or quotes | UDP game port (27960, 28960) |
| Return to Castle Wolfenstein, Enemy Territory, ET: Legacy, Soldier of Fortune II, Medal of Honor: Allied Assault | `rconpassword` in the server's config, without spaces or quotes; LinuxGSM's configs for Enemy Territory and ET: Legacy have no such line | UDP game port (27960; 20100 for Soldier of Fortune II, 12203 for Medal of Honor) |
| Quake II, QuakeWorld, Warfork, Xonotic | `rcon_password` in the server's config, without spaces or quotes; QuakeWorld also needs a right clock | UDP game port (27910, 27500, 44400, 26000) |
| Quake Live | `+set zmq_rcon_enable 1 +set zmq_rcon_password …` in the **start parameters** (in the config alone the console is off, or open to everybody) | TCP `zmq_rcon_port` (28960) and UDP game port (27960) |
| Minecraft: Java Edition | `enable-rcon=true` and `rcon.password` in `server.properties`; `enable-query=true` for the LAN scan | TCP RCON port (25575) and TCP game port (25565) |
| 7 Days to Die | `TelnetEnabled`, `TelnetPort` and `TelnetPassword` in `serverconfig.xml` | TCP telnet port (8081) and TCP game port (26900) |
| ARK: Survival Evolved | `RCONEnabled=True`, `RCONPort` and `ServerAdminPassword` in `GameUserSettings.ini` | TCP RCON port (27020) and UDP query port (27015) |
| Arma Reforger | `a2s` and `rcon` with `password` and `"permission": "admin"` in the server's JSON file | UDP RCON port (19999) and UDP query port (17777) |
| Avorion | `rconPassword`, `rconPort` and `rconIp=0.0.0.0` in the galaxy's `server.ini`, while the server is stopped | TCP RCON port (27015) and UDP query port (27003) |
| Conan Exiles | `RconEnabled=1`, `RconPassword` and `RconPort` under `[RconPlugin]` in `Game.ini` | TCP RCON port (25575) and UDP query port (27015) |
| Eco | `RconPassword` and `RconServerPort` in `Configs/Network.eco` | TCP RCON port (3002) and TCP web port (3001) |
| HumanitZ | `RCONEnabled=true`, `RConPort` and `RCONPass` in `GameServerSettings.ini` | TCP RCON port (8888) |
| HYPERCHARGE: Unboxed | `-UseConsoleSocket ConsoleSocketIP=<address of the server> ConsoleSocketPort=37015`; **there is no password**, so let only LANPilot's address reach the port | TCP console port (37015) |
| SCP: Secret Laboratory | `enable_query: true` and `query_administrator_password` (at least 8 characters) in `config_gameplay.txt` | TCP game port (7777) |
| Project CARS | `enableHttpApi`, `httpApiInterface : ""` and a user in both groups in `server.cfg` ([how](games/projectcars.md)) | TCP API port (9000) and UDP query port (27016) |
| Insurgency: Sandstorm | `-Rcon -RconPassword=… -RconListenPort=27015` | TCP RCON port (27015) and UDP query port (27131) |
| MORDHAU | `RconPassword` and `RconPort` in `Game.ini`, while the server is stopped | TCP RCON port and UDP query port (27015) |
| Operation: Harsh Doorstop | `-EnableRCON -RCONPort=7779 -RCONPassword=…` | TCP RCON port (7779) and UDP query port (27005) |
| Palworld | `AdminPassword`, `RESTAPIEnabled=True` in `PalWorldSettings.ini` | TCP REST API port (8212) |
| Pavlov VR | `Password=…` and `Port=9100` in `RconSettings.txt` | TCP RCON port (9100) |
| Project Zomboid | `RCONPort` and `RCONPassword` in the server's `.ini` | TCP RCON port (27015) and UDP game port (16261) |
| Rust | `+rcon.web 1 +rcon.port 28016 +rcon.password …` | TCP RCON port (28016) and UDP query port (28017) |
| Satisfactory | claim the server in the game and choose an admin password | TCP and UDP game port (7777) |
| Colony Survival | `RCONPassword` in the server's JSON settings | TCP game port (27005); LANPilot hears the status on UDP 27101 |
| Luanti (Minetest) | `name = lanpilot` in `minetest.conf`, `max_users` one higher than the number of players; connect LANPilot before the players ([how](games/survival.md#luanti)) | UDP game port (30000) |
| Vintage Story | `"VerifyPlayerAuth": false` in `serverconfig.json`, `MaxClients` one higher than the number of players, and rights for LANPilot's player ([how, and what it means](games/survival.md#vintage-story)) | TCP game port (42420) |
| Necesse | `-owner <random number>` in the start line, and one place more than you have players ([how](games/survival.md#necesse)) | UDP game port (14159) |
| Wurm Unlimited | `USE_INCOMING_RMI=true` in `wurm.ini` and a password in the database ([how](games/survival.md#wurm-unlimited)) | TCP RMI ports (7221 and 7220) and UDP query port (27016) |
| Soulmask | `-rconpsw=… -rconport=19000 -rconaddr=0.0.0.0`, and LANPilot's address as `IP=…` under `[Server.SafeIP]` in `Engine.ini` | TCP RCON port (19000) and UDP query port (27015) |
| Squad, Squad 44 | `Port` and `Password` in `ServerConfig/Rcon.cfg` | TCP RCON port (21114); Squad 44 also UDP query port (10037) |
| The Front | `-OperationAddr=0.0.0.0:5003`; **there is no password**, so let only LANPilot's address reach the port | TCP service port (5003) and UDP query port (27015) |
| The Isle | `bRconEnabled=true`, `RconPassword` and `RconPort` in `Game.ini` | TCP RCON port (8888) |
| ElDewrito | `Server.RconPassword` in `dewrito_prefs.cfg` (not in `server.json`) | TCP RCON port (11776) and status port (11775) |
| TOXIKK | LAN mode (`?bIsLanMatch=true` in the start line), `AdminPassword` in `UDKGame.ini`; custom maps in the map vote (`UDKMapList.ini`) | UDP game port (7777) and UDP 14001, from the same network segment |
| Unreal Tournament 4 | `-Lan` in the start line, `RconPassword` in `Engine.ini`, `bSkipReportingMatchResults=True` in `Game.ini` ([why](games/unreal-tournament-4.md)) | UDP game port (7777), UDP 7787 and UDP 14808, from the same network segment |

Details per game, as measured: [games/](games/).

**The LAN scan** finds these servers without passwords. Set `[scan] networks` to the
event's networks, then "Server setup" → "Scan the network" lists what answers; "Add" opens
the form with host and ports filled in, and only the passwords remain to be entered. What
the scan sends:

| Game | Scan |
|---|---|
| Counter-Strike and the other GoldSrc and Source games | UDP broadcast to 27015–27020 and 26900–26905 |
| TrackMania | UDP broadcast to 2350–2353, then TCP to the game port |
| UT99 | UDP broadcast to 8777–8786, then the GameSpy query |
| UT2004 | UDP broadcast to 10777; the answer and a follow-up query use the query port (game port + 1) |
| UT3, TOXIKK | UDP broadcast from and to 14001 |
| Unreal Tournament 4 | UDP broadcast to and from 14808 |
| Killing Floor 2 | UDP broadcast to 27015 and 27016; not in LAN mode |
| Chivalry: Medieval Warfare | UDP broadcast to 27015, 27016 and 7779, and from and to 14001 |
| Natural Selection 2, NS2: Combat | UDP broadcast to 27016 to 27021; not with `-hidden` |
| Battlefield 1942, Battlefield Vietnam | UDP broadcast to 23000 to 23009 |
| San Andreas Multiplayer, open.mp | UDP broadcast to 7777 to 7784 |
| Multi Theft Auto | UDP broadcast to 34219 and 22126 |
| Teeworlds | UDP broadcast to 8303 to 8310 |
| OpenRA | UDP broadcast to 35891 |
| Project CARS, Wurm Unlimited | UDP broadcast to 27016 |
| Luanti (Minetest) | UDP broadcast to 30000 |
| Necesse | UDP broadcast to 14159, 55169, 51868, 49745, 54198, 60631, 58737 and 61410 |
| Colony Survival | nothing; listens on UDP 27101 |
| Quake III Arena, Call of Duty (1, UO, 2, 4, WaW) | UDP broadcast to 27960–27963 and 28960–28963 |
| Return to Castle Wolfenstein, Enemy Territory, ET: Legacy, Soldier of Fortune II, Medal of Honor: Allied Assault | UDP broadcast to 27960–27963, 20100–20103 and 12203–12206 |
| Quake II, QuakeWorld | UDP broadcast to 27910–27913; 27500–27503 and 28501–28504 |
| Warfork, Xonotic, Quake Live | UDP broadcast to 44400–44403; 26000–26003; 27960–27963, then the Steam query |
| Minecraft: Java Edition | UDP broadcast to 25565–25569, then the query |
| ARK, Conan Exiles, MORDHAU, Soulmask, The Front | UDP broadcast to 27015 |
| 7 Days to Die | UDP broadcast to 11000, then TCP to the game port |
| Arma Reforger | UDP broadcast to 17777 |
| Avorion | UDP broadcast to 27003 |
| Insurgency: Sandstorm, Operation: Harsh Doorstop | UDP broadcast to 27131; 27005 |
| Project Zomboid | UDP broadcast to 16261 |
| Rust | UDP broadcast to 28015–28017 |
| Satisfactory | UDP broadcast to 7777 |
| Squad 44 | UDP broadcast to 10037 |
| ElDewrito | UDP broadcast to 11774, then HTTP to the status port (11775) |

A firewall on the game servers has to let these in; on the LANPilot host the answers are
replies and pass a stateful firewall. TOXIKK and Chivalry in LAN mode are the exception: they answer scan and status
queries with a broadcast to UDP 14001, which a firewall on the LANPilot host has to let in, and Unreal Tournament 4 with one to UDP 14808.

**Map images** come from the internet. If the event has no internet access, load them
beforehand: add the servers at home or the day before, let LANPilot read their map lists,
then run `lanpilot images prefetch` (or "Look for all missing images online" per server).
The images are stored locally and shown without internet. Pictures of the stock maps of TOXIKK
and ElDewrito and of about 110 other maps no online source has come with LANPilot. Maps without an online image get
an uploaded one on the server's "Map images" page.

**Map rotation, bots and limits** can be set before the event: LANPilot stores them and sets them
again when a server restarts. If the servers are set up with a playbook, download the rotation as
a file and put it there; otherwise the playbook and LANPilot disagree, and LANPilot asks which list
counts. On the Source games, Quake III Arena and the Wolfenstein games the rotation is followed only while LANPilot runs.
Which game can do what: [README](../README.md#what-works-with-which-game).

**Try everything once:** "Test connection" for every server, one map change, one restart.
A wrong password shows up on the server's page while its status keeps working.

## During the event

- The dashboard updates by itself; nobody needs to reload.
- Map changes go only to maps in the server's list. A map that was copied onto a server
  later appears after "Read the map list from the server again".
- "Play next" on the "Map rotation" page brings a map forward without ending the running match;
  not on UT99, UT2004, UT3, Killing Floor 2 and Chivalry.
- "The server has another rotation" means that somebody changed the list on the server itself.
  LANPilot leaves it alone until an operator picks one of the two.
- "Message to everyone" appears in the game's chat, for example to announce the next tournament
  round.
- Kick and ban act on the player who is on the server at that moment. Counter-Strike bans
  by IP address, because LAN servers give every player the same Steam ID; TrackMania bans
  last until the server restarts. (Kick and ban have not yet been tried with real players;
  please report what you see.)
- The raw console is off unless `enable_console = true` is set, and then only for
  administrators. Leave it off unless someone needs it.
- If a server shows "offline", LANPilot keeps asking, less often, and picks it up again when
  it answers.

## After the event

- Disable or delete the helpers' accounts; their sessions end at once.
- The audit log keeps the record of the event.
- Back up `/var/lib/lanpilot` (database, images) and `/etc/lanpilot` (configuration, key)
  together: without the key, the stored server passwords cannot be read.
