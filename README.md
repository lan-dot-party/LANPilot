# LANPilot

A web interface for monitoring and remote-controlling game servers at LAN parties: see every
server on one dashboard, change the map, set the map rotation, bots and limits, restart a match
and manage players without logging into each machine.

> **Status: stable, in active development.** Working games: **Counter-Strike** (1.6, Condition Zero,
> Source, Global Offensive, 2), **Half-Life** and its relatives (Deathmatch, Opposing Force, Team
> Fortress Classic, Day of Defeat, and Day of Defeat: Source, Half-Life 2: Deathmatch, Team Fortress
> 2), **TrackMania** (Nations/United Forever, Original, Sunrise, Nations ESWC), **Unreal Tournament**
> (99, 2004, 3), **Quake III Arena**, **Call of Duty** (1, United Offensive, 2, 4, World at War),
> **ElDewrito**, **Factorio** and **TOXIKK**. More games come next.
> Progress is tracked in [docs/ROADMAP.md](docs/ROADMAP.md), what is new in
> [CHANGELOG.md](CHANGELOG.md).

![The LANPilot dashboard with a card for each server](docs/images/dashboard.png)

## What LANPilot does

- **Dashboard** with one card per server: game, current map with a preview image, player
  count and status, updated live.
- **Maps and game types**: change the map from a searchable list of the maps installed on that
  server, or switch to another game type together with a map that goes with it.
- **Map rotation**: set which maps are played and in which order, or only which one comes next.
- **Bots**: how many play and how strong they are.
- **Limits**: how long a match takes and how many frags, points or rounds win it.
- **Message to everyone** in the game's chat.
- **Restart** the round or match, or reload the level.
- **Players**: a list with kick and ban.
- **Console** for administrators, with suggestions while typing and an overview of all commands.
- **LAN scan** on request: finds the game servers in the configured networks without
  passwords and adds them with a pre-filled form.
- **Map images** fetched from community sources, cached locally and pre-loadable for LAN
  parties without internet access. Pictures of over 3,000 maps no online source has
  come with LANPilot.
- **Accounts** with username and password, three roles (admin, operator, viewer) and an audit
  log of every action.
- **Interface in English and German**, chosen per user or by the browser.
- **Packages** for Debian/Ubuntu (`.deb`), Fedora/RHEL (`.rpm`) and Arch Linux.

What a server page offers depends on the game; [the table below](#what-works-with-which-game)
says which game can do what.

### The server page

Status, map and players, updated live:

![A server page: status with map preview, next map, bots and limits, and the players with kick and ban](docs/images/server.png)

Below them the controls. LANPilot remembers bots, limits and the map rotation and sets them again
after a map change or a restart of the server, until "Let the server decide" ends that:

![The controls: change map and game type, map rotation, restart, limits, message to everyone, bots](docs/images/server-controls.png)

### Map rotation

Drag the maps into the order they are to be played, or let one of them come next without ending
the running match. The list can be downloaded as the game's own configuration file, for the server
or for a playbook that sets it up.

![The map rotation of a Counter-Strike 1.6 server, with the finished mapcycle.txt](docs/images/map-rotation.png)

LANPilot compares its list with the one on the server. If somebody else changed that, for example
an Ansible playbook, LANPilot leaves it alone and asks:

![The server has another rotation: LANPilot's list and the server's side by side](docs/images/map-rotation-changed.png)

### Console

Administrators can send commands to the server directly, once `enable_console = true` is set in the
[configuration](docs/configuration.md). LANPilot suggests commands while they type; the arrow keys and
Enter, or Tab, take one:

![The console of a Counter-Strike: Source server with suggestions for "bot_"](docs/images/console.png)

"All commands" shows everything the server's console knows, with a search. Most games provide this list
themselves; for Unreal Tournament, Killing Floor 2, Natural Selection 2, Battlefield, San Andreas, Soldat, Teeworlds, OpenRA, HYPERCHARGE: Unboxed and TOXIKK, LANPilot brings the commands it knows.
Trackmania, Chivalry, Project CARS and Wurm Unlimited have no console.

![The overview of all commands, searched for "restart"](docs/images/console-commands.png)

## Design principles

- **Protocol-only.** LANPilot talks to game servers exclusively through their own remote
  protocols (RCON, XML-RPC, WebAdmin). It needs no SSH access and no agent on the game hosts.
  The consequence: it cannot start a stopped server process or read host CPU and memory.
- **Modular.** Every game is an adapter that declares what it can do. New games can be added
  without touching the user interface, including as separately installed Python packages.
- **Secure by default.** Stored server credentials are encrypted, everything requires a login,
  and data coming from game servers is treated as untrusted. LANPilot belongs behind a reverse
  proxy with HTTPS; plain HTTP on the network needs an explicit `allow_insecure_http = true`
  ([details](docs/reverse-proxy.md)). See [SECURITY.md](SECURITY.md).

## Game support

| Game | Remote protocol | State |
|---|---|---|
| Counter-Strike 1.6 | GoldSrc RCON (UDP) | **supported** ([details](docs/games/counter-strike.md)) |
| Counter-Strike: Source, CS:GO, CS2 | Source RCON (TCP) | **supported** ([details](docs/games/counter-strike.md)) |
| Half-Life Deathmatch, Team Fortress Classic, Day of Defeat, Opposing Force, CS: Condition Zero | GoldSrc RCON (UDP) | **supported** ([details](docs/games/valve.md)) |
| Ricochet, Deathmatch Classic, Sven Co-op, Natural Selection, The Specialists, Action Half-Life, BrainBread, Base Defense, Vampire Slayer | GoldSrc RCON (UDP) | **supported** ([details](docs/games/valve.md#half-life-mods)) |
| Counter-Strike 1.5, Half-Life Deathmatch (WON) on the server from before Steam | GoldSrc RCON (UDP) | **supported** ([details](docs/games/valve.md#half-life-and-counter-strike-without-steam)) |
| Day of Defeat: Source, Half-Life 2: Deathmatch, Team Fortress 2 | Source RCON (TCP) | **supported** ([details](docs/games/valve.md)) |
| Garry's Mod, Left 4 Dead, Left 4 Dead 2, Insurgency, Day of Infamy, Black Mesa, Half-Life Deathmatch: Source | Source RCON (TCP) | **supported** ([details](docs/games/valve.md#garrys-mod-left-4-dead-insurgency-black-mesa-and-more)) |
| No More Room in Hell, Zombie Panic! Source, Fistful of Frags, Team Fortress 2 Classified, Codename CURE, Dystopia, Empires, IOSoccer, Jabroni Brawl: Episode 3, Pirates, Vikings and Knights II, SourceForts Classic, Zombie Master: Reborn, BrainBread 2, Action: Source | Source RCON (TCP) | **supported** ([details](docs/games/valve.md#source-mods)) |
| Military Conflict: Vietnam | Source RCON (TCP), without answers on Linux | **supported**: status, map and game mode change, restart, chat message, console without output, LAN scan ([details](docs/games/valve.md#military-conflict-vietnam)) |
| TrackMania Nations/United Forever, TrackMania Original, Sunrise (eXtreme), Nations ESWC | GBXRemote / XML-RPC | **supported** ([details](docs/games/trackmania.md)) |
| TrackMania 2, Trackmania (2020) | GBXRemote / XML-RPC | planned, high priority |
| Unreal Tournament 99, 2004, 3 | WebAdmin (HTTP) + GameSpy query | **supported** ([details](docs/games/unreal-tournament.md)) |
| Killing Floor 2 | WebAdmin (HTTP) | **supported**, tried without real players: status with wave, map and game type change, restart, map rotation, players, kick/ban, chat message, console, LAN scan ([details](docs/games/killing-floor-2.md)) |
| Chivalry: Medieval Warfare | its own RCon (TCP) + A2S or LAN beacon (UDP) | **supported**, tried without real players: status, map change, restart, map rotation as a file, players, kick/ban, chat message, LAN scan ([details](docs/games/chivalry.md)) |
| Natural Selection 2, NS2: Combat | web interface (HTTP) + A2S (UDP) | **supported**, tried without real players: status, map change, restart, map rotation, time on a map, players, kick/ban, chat message, console without output, LAN scan; Natural Selection 2 also bots ([details](docs/games/natural-selection-2.md)) |
| Battlefield 1942, Battlefield Vietnam | the games' remote console (TCP) + GameSpy query (UDP) | **supported**, tried without real players: status, map and game type change, restart, map rotation, time limit, players, kick/ban, chat message, console, LAN scan ([details](docs/games/battlefield.md)) |
| San Andreas Multiplayer (SA-MP), open.mp | RCON in the query protocol (UDP) | **supported**, tried with bots only: status, game mode change, restart, players, kick/ban, chat message, console, LAN scan ([details](docs/games/sanandreas.md#sa-mp-and-openmp)) |
| Multi Theft Auto: San Andreas | HTTP functions of the official resources + All-Seeing Eye query (UDP) | **supported**, tried without players: status, map and game mode change, restart, players, kick/ban, chat message, console for Lua, LAN scan ([details](docs/games/sanandreas.md#multi-theft-auto)) |
| Soldat | its admin console (TCP) | **supported**, tried with bots only: status, map and game type change, restart, bots, limits, players, kick/ban, chat message, console ([details](docs/games/soldat.md)) |
| Teeworlds 0.7 | external console (TCP) + its own query (UDP) | **supported**: status, map and game type change, restart, limits, map rotation, players, kick/ban, chat message, console, LAN scan ([details](docs/games/teeworlds.md)) |
| OpenRA: Red Alert, Tiberian Dawn, Dune 2000 | game connection (TCP): LANPilot is the host of the lobby; LAN search (UDP) during a match | **supported**, Red Alert tried with the real game: status, map change, map rotation, bots, players, kick/ban, chat message, console, LAN scan; starts the match when everybody is ready, no control during a match ([details](docs/games/openra.md)) |
| Quake III Arena, Call of Duty, United Offensive, Call of Duty 2, Call of Duty 4 (CoD4X), World at War | Quake 3 RCON + getstatus (UDP) | **supported** ([details](docs/games/quake3.md)) |
| Return to Castle Wolfenstein, Wolfenstein: Enemy Territory, ET: Legacy, Soldier of Fortune II, Medal of Honor: Allied Assault | Quake 3 RCON + getstatus (UDP) | **supported** ([details](docs/games/quake3.md#wolfenstein-return-to-castle-wolfenstein-enemy-territory-et-legacy)) |
| Quake II, QuakeWorld (MVDSV with KTX), Warfork | Quake RCON + status query (UDP) | **supported** ([details](docs/games/quake.md)) |
| Xonotic | signed Quake RCON + getstatus (UDP) | **supported** ([details](docs/games/quake.md#xonotic)) |
| Quake Live | ZeroMQ console (TCP) + Steam query (UDP) | **supported** ([details](docs/games/quake.md#quake-live)) |
| Jedi Knight | Quake 3 RCON (UDP) | planned |
| ElDewrito (Halo Online) | WebSocket RCON + HTTP status | **supported** ([details](docs/games/eldewrito.md)) |
| Factorio | Source RCON (TCP) + LAN announcement | **supported**: status, players, kick/ban, chat message, console (refuses commands that disable achievements), opt-in restart, LAN scan ([details](docs/games/factorio.md)) |
| Minecraft: Java Edition (original server, Paper) | Source RCON (TCP) + server list ping | **supported**: status with load, players, kick/ban, chat message, console, opt-in restart, LAN scan ([details](docs/games/minecraft.md)) |
| 7 Days to Die | telnet console (TCP) + the server's information port | **supported**, tried without players: status, players, kick/ban, chat message, console, opt-in restart, LAN scan ([details](docs/games/survival.md#7-days-to-die)) |
| ARK: Survival Evolved | Source RCON (TCP) + A2S (UDP) | **supported**, tried without players: status, players, kick/ban, chat message, console, opt-in restart, LAN scan ([details](docs/games/survival.md#ark-survival-evolved)) |
| Arma Reforger | BattlEye RCon (UDP) + A2S (UDP) | **supported**, tried without players: status, scenario change, restart, players, kick/ban, console, LAN scan ([details](docs/games/arma.md)) |
| Avorion | Source RCON (TCP) + its LAN query (UDP) | **supported**, tried without players: status, players, kick/ban, chat message, console, opt-in restart, LAN scan ([details](docs/games/survival.md#avorion)) |
| Conan Exiles | Source RCON (TCP) + A2S (UDP) | **supported**, tried without players: status, players, kick/ban, chat message, console, opt-in restart, LAN scan ([details](docs/games/survival.md#conan-exiles)) |
| Eco | Source RCON (TCP) + its web server (HTTP) | **supported**, tried without players: status, players, kick/ban, message, console, opt-in restart ([details](docs/games/survival.md#eco)) |
| HumanitZ | Source RCON (TCP) | **supported**, tried without players: status with load, players, kick/ban, chat message, console, opt-in restart ([details](docs/games/survival.md#humanitz)) |
| HYPERCHARGE: Unboxed | its console socket (TCP, no password) | **supported**, tried with bots only: status, map and game type change, restart, list of players, console ([details](docs/games/hypercharge.md)) |
| SCP: Secret Laboratory | its query (TCP, encrypted) | **supported**, tried without people: status, restart of the round or the server, players, kick/ban, chat message, console ([details](docs/games/scpsl.md)) |
| Project CARS | HTTP API + Steam query | **supported**, tried without people: status, track, length of the race, players, kick/ban, chat message, LAN scan ([details](docs/games/projectcars.md)) |
| Insurgency: Sandstorm | Source RCON (TCP) + A2S (UDP) | **supported**, tried without players: status, map and game type change, restart, players, kick/ban, chat message, console, LAN scan ([details](docs/games/unreal4.md#insurgency-sandstorm)) |
| MORDHAU | Source RCON (TCP) + A2S (UDP) | **supported**, tried with bots only: status, map and game type change, restart, bots, map list for the players' vote, players, kick/ban, chat message, console, LAN scan ([details](docs/games/unreal4.md#mordhau)) |
| Operation: Harsh Doorstop | Source RCON (TCP) + A2S (UDP) | **supported**, tried with bots only: status, map change, restart, bots, players, kick/ban, chat message, console, LAN scan ([details](docs/games/unreal4.md#operation-harsh-doorstop)) |
| Palworld | REST API (HTTP) | **supported**, tried without players: status with load, players, kick/ban, chat message, opt-in restart ([details](docs/games/survival.md#palworld)) |
| Pavlov VR | its own console (TCP) | **supported**, tried without players: status with score, map and game type change, restart, map rotation, players, kick/ban, console ([details](docs/games/unreal4.md#pavlov-vr)) |
| Project Zomboid | Source RCON (TCP) + A2S (UDP) | **supported**, tried without players: status, players, kick/ban, chat message, console, opt-in restart, LAN scan ([details](docs/games/survival.md#project-zomboid)) |
| Rust | WebRcon (WebSocket) + A2S (UDP) | **supported**, tried without players: status with load, players, kick/ban, chat message, console, opt-in restart, LAN scan ([details](docs/games/survival.md#rust)) |
| Satisfactory | HTTPS API (TCP) + its query (UDP) | **supported**, tried without players: status with tick rate, change between saved games, console, opt-in restart, LAN scan; no list of players ([details](docs/games/survival.md#satisfactory)) |
| Colony Survival | own RCON (TCP) + LAN announcement (UDP) | **supported**, tried with test clients: status, players, ban (no kick), chat message, console without answers, opt-in restart, LAN scan ([details](docs/games/survival.md#colony-survival)) |
| Luanti (Minetest) | game connection (UDP): LANPilot stays on the server as a player | **supported**, tried with test clients: status, players, kick (no ban), chat message, console, opt-in restart, LAN scan; takes a player's place ([details](docs/games/survival.md#luanti)) |
| Necesse | game connection (UDP): LANPilot joins for a moment as the owner | **supported**, tried with test clients: status, players, kick, ban, chat message, console, opt-in restart, LAN scan; needs a free player's place ([details](docs/games/survival.md#necesse)) |
| Vintage Story | game connection (TCP): LANPilot stays on the server as a player | **supported**, tried with test clients: status, players, kick, ban, chat message, console, opt-in restart; only on servers that do not check accounts, takes a player's place, no LAN scan ([details](docs/games/survival.md#vintage-story)) |
| Wurm Unlimited | Java RMI (TCP) + Steam query | **supported**, tried without players: status, players, ban (no kick), chat message, opt-in restart, LAN scan ([details](docs/games/survival.md#wurm-unlimited)) |
| Soulmask | Source RCON (TCP) + A2S (UDP) | **supported**, tried without players: status, players, ban, chat message, console, opt-in restart, LAN scan ([details](docs/games/survival.md#soulmask)) |
| Squad | Source RCON (TCP) | **supported**, tried without players: status, map and game type change, restart, next map, players, kick/ban, message, console ([details](docs/games/unreal4.md#squad)) |
| Squad 44 (Post Scriptum) | Source RCON (TCP) + A2S (UDP) | **supported**, tried without players, so the map change is untested: status, restart, next map, players, kick/ban, message, console, LAN scan ([details](docs/games/unreal4.md#squad-44)) |
| The Front | its service port (TCP) + A2S (UDP) | **supported**, tried without players: status, console, opt-in restart, LAN scan; no list of players ([details](docs/games/survival.md#the-front)) |
| The Isle (Evrima) | its own RCON (TCP) | **supported**, tried without players: status, players, kick/ban, chat message, console, opt-in restart ([details](docs/games/survival.md#the-isle)) |
| Unreal Tournament 4 (`-Lan`) | the game's own connection, its beacon and LAN search (UDP) | **supported**, tried with bots and test clients, not with the real game: status, map and game type change, restart, bots, limits, chat message, players, kick, console without output, LAN scan ([details](docs/games/unreal-tournament-4.md)) |
| TOXIKK (LAN mode) | the game's own connection (UDP) + LAN beacon | **supported**: status, map and game type change, restart, bots, limits, chat message, players, kick, console without output, LAN scan, bundled map pictures ([details](docs/games/toxikk.md)) |
| Battlefield 2, Halo 1, Serious Sam | game-specific | planned |
| Renegade X, and games without any remote control | none usable ([why](docs/research/remote-control-protocols.md#other-games)) | not supported |

### What works with which game

| Game | Game types | Bots | Limits | Map rotation | Message |
|---|---|---|---|---|---|
| Counter-Strike 1.5 (`cs15`), Counter-Strike 1.6 (`cs16`) | – | – | ✔ | saved | ✔ |
| Counter-Strike: Condition Zero (`czero`) | – | ✔ | ✔ | saved | ✔ |
| Half-Life Deathmatch (`hldm`), Half-Life Deathmatch (WON) (`hlwon`), Opposing Force (`opfor`), Team Fortress Classic (`tfc`), Day of Defeat (`dod`) | – | – | ✔ | saved | ✔ |
| Ricochet (`ricochet`), Deathmatch Classic (`dmc`), Sven Co-op (`svencoop`), Natural Selection (`ns`), The Specialists (`ts`), Action Half-Life (`ahl`), BrainBread (`brainbread`), Vampire Slayer (`vs`) | – | – | ✔ | saved | ✔ |
| Base Defense (`bdef`) | – | – | – | – | ✔ |
| Counter-Strike: Source (`css`), Team Fortress 2 (`tf2`), Team Fortress 2 Classified (`tf2c`) | – | ✔ | ✔ | steered | ✔ |
| Counter-Strike: Global Offensive (`csgo`), Counter-Strike 2 (`cs2`) | ✔ | ✔ | ✔ | steered | ✔ |
| Day of Defeat: Source (`dods`), Half-Life 2: Deathmatch (`hl2dm`) | – | – | ✔ | steered | ✔ |
| Half-Life Deathmatch: Source (`hldms`), Black Mesa (`blackmesa`) | – | – | ✔ | steered | ✔ |
| No More Room in Hell (`nmrih`), Zombie Panic! Source (`zps`), Fistful of Frags (`fof`), Codename CURE (`cure`), Empires (`empires`), IOSoccer (`iosoccer`), Pirates, Vikings and Knights II (`pvkii`), SourceForts Classic (`sfclassic`), Zombie Master: Reborn (`zmr`), Action: Source (`actionsource`) | – | – | ✔ | steered | ✔ |
| Dystopia (`dystopia`) | – | ✔ | ✔ | – | ✔ |
| BrainBread 2 (`brainbread2`) | the map decides | – | ✔ | steered | ✔ |
| Jabroni Brawl: Episode 3 (`jbep3`) | ✔ | ✔ | ✔ | steered | ✔ |
| Insurgency (`insurgency`), Day of Infamy (`doi`) | ✔ | – | ✔ | steered | ✔ |
| Left 4 Dead (`l4d`), Left 4 Dead 2 (`l4d2`), Garry's Mod (`gmod`), Military Conflict: Vietnam (`mcv`) | ✔ | – | – | – | ✔ |
| Unreal Tournament 99 (`ut99`), 2004 (`ut2004`) | ✔ | ✔ | ✔ | saved | ✔ |
| Unreal Tournament 3 (`ut3`) | ✔ | ✔ | ✔ | file only | ✔ |
| Killing Floor 2 (`kf2`) | ✔ | – | – | saved | ✔ |
| Chivalry: Medieval Warfare (`chivalry`) | the map decides | – | – | file only | ✔ |
| Natural Selection 2 (`ns2`) | – | ✔ | ✔ | saved | ✔ |
| NS2: Combat (`ns2combat`) | the map decides | – | ✔ | saved | ✔ |
| Battlefield 1942 (`bf1942`), Battlefield Vietnam (`bfvietnam`) | ✔ | – | ✔ | steered | ✔ |
| Quake III Arena (`q3a`) | ✔ | ✔ | ✔ | steered | ✔ |
| ET: Legacy (`etlegacy`) | ✔ | ✔ | ✔ | steered | ✔ |
| Return to Castle Wolfenstein (`rtcw`), Wolfenstein: Enemy Territory (`et`) | ✔ | – | ✔ | steered | ✔ |
| Medal of Honor: Allied Assault (`mohaa`) | ✔ | – | ✔ | set again | ✔ |
| Warfork (`warfork`), Xonotic (`xonotic`) | ✔ | ✔ | ✔ | set again | ✔ |
| Quake Live (`quakelive`) | ✔ | ✔ | ✔ | – | ✔ |
| QuakeWorld (`quakeworld`) | ✔ | – | ✔ | – | ✔ |
| Quake II (`quake2`) | – | – | ✔ | set again | ✔ |
| Soldier of Fortune II (`sof2`) | ✔ | – | ✔ | – | ✔ |
| Multi Theft Auto: San Andreas (`mta`) | ✔ | – | – | – | ✔ |
| San Andreas Multiplayer, open.mp (`samp`) | – | – | – | – | ✔ |
| Soldat (`soldat`) | ✔ | ✔ | ✔ | – | ✔ |
| Teeworlds (`teeworlds`) | ✔ | – | ✔ | set again | ✔ |
| OpenRA: Red Alert (`openra_ra`), Tiberian Dawn (`openra_cnc`), Dune 2000 (`openra_d2k`) | – | ✔ | – | steered | ✔ |
| Call of Duty (`cod`), United Offensive (`coduo`), 2 (`cod2`), 4 (`cod4`), World at War (`codwaw`) | ✔ | – | ✔ | set again | ✔ |
| TrackMania Forever (`tmforever`), Original/Sunrise/Nations ESWC (`tmsunrise`) | ✔ | – | ✔ | set again | ✔ |
| Unreal Tournament 4 (`ut4`) | ✔ | ✔ | ✔ | – | ✔ |
| TOXIKK (`toxikk`) | ✔ | ✔ | ✔ | – | ✔ |
| ElDewrito (`eldewrito`) | ✔ | – | – | – | ✔ |
| MORDHAU (`mordhau`) | ✔ | ✔ | – | saved | ✔ |
| Squad (`squad`), Squad 44 (`squad44`) | ✔ | – | – | steered | ✔ |
| Pavlov VR (`pavlov`) | ✔ | – | – | saved | – |
| HYPERCHARGE: Unboxed (`hypercharge`) | ✔ | – | – | – | – |
| Project CARS (`projectcars`) | – | – | ✔ | – | ✔ |
| SCP: Secret Laboratory (`scpsl`) | – | – | – | – | ✔ |
| Arma Reforger (`reforger`) | ✔ | – | – | – | – |
| Operation: Harsh Doorstop (`harshdoorstop`) | – | ✔ | – | – | ✔ |
| Insurgency: Sandstorm (`sandstorm`) | ✔ | – | – | – | ✔ |
| 7 Days to Die (`sevendays`), ARK (`ark`), Avorion (`avorion`), Colony Survival (`colonysurvival`), Conan Exiles (`conan`), Eco (`eco`), Factorio (`factorio`), HumanitZ (`humanitz`), Luanti (`luanti`), Minecraft: Java Edition (`minecraft`), Necesse (`necesse`), Palworld (`palworld`), Project Zomboid (`zomboid`), Rust (`rust`), Soulmask (`soulmask`), The Isle (`theisle`), Vintage Story (`vintagestory`), Wurm Unlimited (`wurm`) | – | – | – | – | ✔ |
| Satisfactory (`satisfactory`), The Front (`thefront`) | – | – | – | – | – |

Map rotation:

- **saved**: the server keeps the list in its own file; it also counts without LANPilot.
- **set again**: the server forgets the list when it restarts; LANPilot then sets it again.
- **steered**: LANPilot names the next map after every map change. Without LANPilot the server
  follows its own list, and LANPilot does not notice when somebody changes that one.
- **file only**: LANPilot shows the list and provides the file; you put it on the server.
- **–**: the players choose the next map (TOXIKK, Unreal Tournament 4, ElDewrito, Quake Live, QuakeWorld), a win or a defeat ends the map (Base Defense), the server only follows its own file (Dystopia, Soldier of Fortune II, Insurgency: Sandstorm, Operation: Harsh Doorstop, HYPERCHARGE: Unboxed), a scenario goes on until somebody loads another one (Arma Reforger), an add-on of the server has the list (Project CARS), the game builds its level anew (SCP: Secret Laboratory), or there are no matches (7 Days to Die, ARK, Avorion, Colony Survival, Conan Exiles, Eco, Factorio, HumanitZ, Luanti, Minecraft, Necesse, Palworld, Project Zomboid, Rust, Satisfactory, Soulmask, The Front, The Isle, Vintage Story, Wurm Unlimited).

Every game except Project CARS and OpenRA can restart the match, the level or the server, and has a player list with kick (Colony Survival, Soulmask, Wurm Unlimited: ban only; The Front:
no list, kick in the console; HYPERCHARGE: Unboxed: a list, but no kick; Satisfactory: neither); all but these nineteen and SCP: Secret Laboratory change maps, or saved games on Satisfactory.

### TOXIKK

TOXIKK has no remote control of its own: its admin commands exist only inside the game.
LANPilot joins the server as a spectator, without the game and without Steam, and gives the
commands from there. The server has to run in LAN mode (`?bIsLanMatch=true`).

![A TOXIKK server with its map preview, bots, limits, map and game type change](docs/images/toxikk-server.png)

![The pictures of the TOXIKK maps, supplied with LANPilot](docs/images/toxikk-maps.png)

## Documentation

Packages for Debian/Ubuntu, Fedora/Rocky and Arch Linux are available from [repo.lan.party](https://repo.lan.party); the install steps are in [docs/installation.md](docs/installation.md).

- [docs/lan-party-guide.md](docs/lan-party-guide.md) – checklist for organisers: before, during and after the event
- [docs/installation.md](docs/installation.md) – packages, first start, backup, upgrade
- [docs/configuration.md](docs/configuration.md) – all settings, accounts and roles
- [docs/reverse-proxy.md](docs/reverse-proxy.md) – Nginx, Caddy, Traefik, or none
- [docs/adapters.md](docs/adapters.md) – adding support for a game, with bots, limits, map rotation
  and chat
- [docs/ROADMAP.md](docs/ROADMAP.md) – phases, numbered steps and current status
- [docs/architecture.md](docs/architecture.md) – how LANPilot is built
- [docs/security.md](docs/security.md) – threat model and residual risks
- [docs/games/](docs/games/) – protocol facts measured against real servers
- [docs/research/](docs/research/) – protocol and map image research notes
- [CONTRIBUTING.md](CONTRIBUTING.md) – development setup and contribution rules
- [SECURITY.md](SECURITY.md) – reporting vulnerabilities, security model

## Development quick start

Requires Python 3.11 or newer.

```bash
git clone https://github.com/lan-dot-party/LANPilot.git
cd LANPilot
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest
```

## Related projects

- [Discord-Gameserver-Notifier](https://github.com/lan-dot-party/Discord-Gameserver-Notifier) –
  discovers game servers on the LAN and announces them on Discord (read-only).

## License

[MIT](LICENSE), except for the bundled map pictures and the screenshots that show maps: they
belong to the owners of the games. Third-party material and code provenance are listed in
[NOTICE.md](NOTICE.md).
