# Changelog

All notable changes to this project are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Ricochet, Deathmatch Classic, Sven Co-op, Natural Selection, The Specialists, Action Half-Life, BrainBread, Base
  Defense and Vampire Slayer: status, map change, restart, players, kick, ban, message, console, LAN scan, and
  except on Base Defense limits and map rotation. Tried on real servers without players; see
  [docs/games/valve.md](docs/games/valve.md#half-life-mods).
- Garry's Mod, Left 4 Dead, Left 4 Dead 2, Insurgency, Day of Infamy, Black Mesa and Half-Life Deathmatch: Source:
  status, map change, restart, players, kick, ban, message, console and LAN scan; game types on the first five,
  limits and map rotation on the last four. Tried on real servers without players; see
  [docs/games/valve.md](docs/games/valve.md#garrys-mod-left-4-dead-insurgency-black-mesa-and-more).
- No More Room in Hell, Zombie Panic! Source, Fistful of Frags, Team Fortress 2 Classified, Codename CURE, Dystopia and
  Empires: status, map change, restart, limits, players, kick, message, console and LAN scan; map rotation on all but
  Dystopia, ban on all but Zombie Panic! Source, bots on Team Fortress 2 Classified and Dystopia. Tried on real
  servers without players; see [docs/games/valve.md](docs/games/valve.md#source-mods).
- IOSoccer, Jabroni Brawl: Episode 3, Pirates, Vikings and Knights II, SourceForts Classic, Zombie Master: Reborn and
  BrainBread 2: status, map change, restart, limits, map rotation, players, kick, ban, message, console and LAN scan;
  on Jabroni Brawl also game modes and bots. Military Conflict: Vietnam: status, map change with game modes, restart,
  message and LAN scan, because its server for Linux answers no command. Tried on real servers without players; see
  [docs/games/valve.md](docs/games/valve.md#source-mods).
- Counter-Strike 1.5 and Half-Life Deathmatch on the dedicated server from before Steam (WON, WON2): status, map change,
  restart, limits, map rotation, players, kick, ban, message, console and LAN scan. Tried on real servers without
  players; see [docs/games/valve.md](docs/games/valve.md#half-life-and-counter-strike-without-steam).
- Return to Castle Wolfenstein (iortcw), Wolfenstein: Enemy Territory, ET: Legacy, Soldier of Fortune II and Medal of
  Honor: Allied Assault: status, map change with game types, restart, limits, players, kick, message, console and LAN
  scan; map rotation on all but Soldier of Fortune II, ban on all but Medal of Honor, bots (Omni-bot) on ET: Legacy.
  Tried on real servers without players; see [docs/games/quake3.md](docs/games/quake3.md).
- Quake II, QuakeWorld (MVDSV with KTX), Quake Live, Warfork and Xonotic: status, map change, restart, limits, players,
  kick, message, console and LAN scan; game types on all but Quake II, map rotation on Quake II, Warfork and Xonotic, bots
  on Quake Live, Warfork and Xonotic, ban on all but Quake Live. The passwords of QuakeWorld and Xonotic do not
  travel over the network. Quake Live's console is reached by ZeroMQ, without a new dependency. Tried on real servers, on
  Quake II with players; see [docs/games/quake.md](docs/games/quake.md).
- Minecraft: Java Edition, on the original server and Paper: status with ticks per second, players, kick, ban, message,
  console with the server's own command list, LAN scan, and a restart for servers that are started again automatically.
  Tried on real servers with small test clients, the wording also on versions back to 1.7.10; see
  [docs/games/minecraft.md](docs/games/minecraft.md).
- Avorion, Palworld, Project Zomboid and Rust: status, players, kick, ban, message and a restart for servers that are started
  again automatically; console with the server's own command list on all but Palworld, load on Palworld and Rust, LAN scan on
  all but Palworld. Tried on real servers without players; see [docs/games/survival.md](docs/games/survival.md).
- ARK: Survival Evolved and Conan Exiles: status, players, kick, ban, message, console, LAN scan, and a restart for servers
  that are started again automatically. Tried on real servers without players; see
  [docs/games/survival.md](docs/games/survival.md).
- Insurgency: Sandstorm and Operation: Harsh Doorstop: status, map change, restart, players, kick, ban, message, console and
  LAN scan; game types on Sandstorm, bots on Harsh Doorstop. Tried on real servers without players; see
  [docs/games/unreal4.md](docs/games/unreal4.md).
- MORDHAU, Squad and Squad 44 (Post Scriptum): status, map and game type change, restart, the next maps, players, kick, ban,
  message and console, bots on MORDHAU, LAN scan on MORDHAU and Squad 44. Tried on real servers without players; see
  [docs/games/unreal4.md](docs/games/unreal4.md).
- HumanitZ and Soulmask: status, players, kick (HumanitZ), ban, message, console and a restart for servers that are started
  again automatically, LAN scan on Soulmask. Tried on real servers without players; see
  [docs/games/survival.md](docs/games/survival.md).
- Killing Floor 2: status with wave and difficulty, map and game type change, restart, map rotation, players, kick, ban, message, console and
  LAN scan over the game's WebAdmin. Chivalry: Medieval Warfare: status, map change, restart, map rotation as a file, players, kick, ban,
  message and LAN scan over the game's own RCon. Tried on real servers with a simulated player; see
  [docs/games/killing-floor-2.md](docs/games/killing-floor-2.md) and [docs/games/chivalry.md](docs/games/chivalry.md).
- Natural Selection 2 and NS2: Combat: status, map change, restart, map rotation, time on a map, players, kick, ban, message, console and LAN scan over the games'
  web interface, and bots for Natural Selection 2. Tried on real servers without people; see [docs/games/natural-selection-2.md](docs/games/natural-selection-2.md).
- Pavlov VR: status, map and game type change, restart, map rotation, players, kick, ban and console. Arma Reforger: status, scenario
  change, restart, players, kick, ban, console and LAN scan over BattlEye RCon. Tried on real servers without players; see
  [docs/games/unreal4.md](docs/games/unreal4.md) and [docs/games/arma.md](docs/games/arma.md).
- The Isle (Evrima): status, players, kick, ban, message and console. The Front: status, console and LAN scan. Both with a restart for
  servers that are started again automatically. Tried on real servers without players; see
  [docs/games/survival.md](docs/games/survival.md).
- 7 Days to Die: status, players, kick, ban, message, console with the server's own command list and LAN scan over its telnet console and information
  port. Eco: status, players, kick, ban, message and console over RCON and its web server. Satisfactory: status, change between saved games, console and LAN
  scan over its HTTPS API. All with a restart for servers that are started again automatically. Tried on real servers without players; see
  [docs/games/survival.md](docs/games/survival.md).
- Battlefield 1942 and Battlefield Vietnam: status, map and game type change, restart, map rotation, time limit, players, kick, ban,
  message, console and LAN scan over the remote console both servers have. Tried on real servers with bots, without people; see
  [docs/games/battlefield.md](docs/games/battlefield.md).
- San Andreas Multiplayer with its successor open.mp, and Multi Theft Auto: San Andreas: status, game mode or map change, restart, players, kick,
  ban, message, console and LAN scan; the first two over RCON in the query protocol, Multi Theft Auto over the HTTP functions of its official
  resources. Tried on real servers without people; see [docs/games/sanandreas.md](docs/games/sanandreas.md).
- Soldat and Teeworlds 0.7: status, map change with game types, restart, limits, players, kick, ban, message and console; bots on Soldat, map
  rotation and LAN scan on Teeworlds. Tried on real servers, on Soldat with bots, on Teeworlds with test clients; see
  [docs/games/soldat.md](docs/games/soldat.md) and [docs/games/teeworlds.md](docs/games/teeworlds.md).
- HYPERCHARGE: Unboxed: status, map change with game types, restart, list of players and console, over the server's console socket, which has no
  password. Tried on a real server with its bots; see [docs/games/hypercharge.md](docs/games/hypercharge.md).
- SCP: Secret Laboratory: status, restart of the round and of the server, players, kick, ban, message and console with the server's own list of commands, over its
  encrypted query. Tried on a real server with dummies; see [docs/games/scpsl.md](docs/games/scpsl.md).
- Project CARS: status, choice of the track, length of the race, players, kick, ban, message and LAN scan, over its HTTP API and the Steam query. Tried on a real
  server without players; see [docs/games/projectcars.md](docs/games/projectcars.md).
- Wurm Unlimited: status, players, ban, message, opt-in restart and LAN scan, over its Java RMI interface. Tried on a real server without players; see
  [docs/games/survival.md](docs/games/survival.md#wurm-unlimited).
- OpenRA (Red Alert, Tiberian Dawn, Dune 2000): status, map change, map rotation, bots, players, kick, ban, message, console and LAN scan. The game has no remote console, so LANPilot joins the empty lobby first and is its host. It starts the match when
  everybody is ready, is not part of it, and puts map, options and bots back afterwards. Nothing can be controlled during a match. Red Alert tried on a real server with the real game; see [docs/games/openra.md](docs/games/openra.md).
- Unreal Tournament 4: status, map and game type change, restart, bots, limits, players, kick, message, console without output and LAN scan. The game's remote console only exists inside the game, so LANPilot joins as a spectator while it is
  needed; the server has to run with `-Lan`. LANPilot does not change the map within half a minute after a match, because the server would crash; a setting of the server prevents that. Tried on a real server with bots and test clients, not with the real
  game; see [docs/games/unreal-tournament-4.md](docs/games/unreal-tournament-4.md).
- Vintage Story: status, players, kick, ban, message, console and opt-in restart. The game has no remote console, so LANPilot joins as a player with the right privileges, without entering the world. This only works on servers that do not check
  accounts (`VerifyPlayerAuth` off). Its player counts towards `MaxClients`. Tried on real servers (1.22, 1.21 and 1.20) with test clients; see [docs/games/survival.md](docs/games/survival.md#vintage-story).
  New dependency: `zstandard` (BSD license), because the server compresses what it sends.
- Luanti (Minetest): status, players, kick, message, console, opt-in restart and LAN scan. The game has no remote console, so LANPilot joins as a player with the right privileges, and stays, because
  every visit is announced to all players. Its player counts towards `max_users`. Tried on real servers (5.18 and 5.10) with test clients; see [docs/games/survival.md](docs/games/survival.md#luanti).
- Necesse: status, players, kick, ban, message, console, opt-in restart and LAN scan. The game has no remote console, so LANPilot joins for a moment as the server's owner, with a number
  you choose (`-owner`). It needs a free player's place for that. Tried on a real server with test clients; see [docs/games/survival.md](docs/games/survival.md#necesse).
- Colony Survival: status, players, ban, message, console, opt-in restart and LAN scan, over the RCON on its game port and its LAN announcement. Tried on a real server with
  test clients; see [docs/games/survival.md](docs/games/survival.md#colony-survival).
- Action: Source: status, map change, restart, limits, map rotation, players, kick, ban, message, console and LAN scan. Tried on a real server without players; see
  [docs/games/valve.md](docs/games/valve.md#source-mods).
- Pictures for over 3,000 more maps come with LANPilot and need no internet access: previews from the games' own files,
  pictures from the makers' websites, and views calculated from the map files. Games with one world, such as Minecraft,
  show a picture of the game. They are not covered by the MIT license; see [NOTICE.md](NOTICE.md).
- Maps that several games have as the very same file share their picture, for example Half-Life's maps in its mods: a
  picture found or uploaded for one game is shown in the others, unless they have their own.
- [origins.tsv](src/lanpilot/web/static/maps/origins.tsv): where each picture that comes with LANPilot is from and who
  holds the rights.
- [docs/protocols/](docs/protocols/README.md): what the servers send, for other projects.

### Changed

- For adapters: `GoldSrcEngine` holds what every GoldSrc game can do; `GoldSrcAdapter` adds limits and map
  rotation. The same on Source: `SourceEngine` and `SourceAdapter`; `Source1Players` has the players without the
  scripts that tell teams and scores, and `SourceBase` what works without answers from the console.

### Fixed

- GoldSrc: on a busy server LANPilot could take the first part of the map list for the whole list.
- Map rotation on servers with ReHLDS (common for Counter-Strike 1.6): LANPilot could not read the server's list.
- The LAN scan showed at most 8 servers of one host; now it is 32.
- With several dozen servers some map lists stayed empty after a start ("database is locked"). LANPilot now stores
  them one after the other and tries again if the database is busy.

## [1.3.1] - 2026-12-29

### Added

- Console: suggestions while typing a command, with what the command does, and "All commands", an
  overview of everything the server's console knows, with a search. Arrow keys and Enter or Tab take a
  suggestion. The list comes from the server itself on the Valve games, Quake 3, Call of Duty,
  ElDewrito and Factorio; UT99, UT2004, UT3 and TOXIKK cannot list their commands, so LANPilot brings
  a list of the known ones. Values of settings are never shown there, as passwords are among them.
- For adapters: `Capability.COMMAND_LIST` with `list_commands()`; see [docs/adapters.md](docs/adapters.md).

### Fixed

- CS2: long console answers such as `cvarlist` are shown instead of "malformed RCON packet": CS2 sends
  them in one packet, however long they are.

## [1.3.0] - 2026-12-28

### Added

- Map rotation: operators set which maps are played and in which order, and with "Play next" which one
  comes after the running match. LANPilot keeps the list and compares it with the server: after a
  restart it sets the list again; if somebody else changed it, for example a playbook, LANPilot
  leaves it alone, shows both lists and asks. The list can be downloaded in the form of the game's
  own configuration. Half-Life 1 games: LANPilot writes `mapcycle.txt` over RCON; UT99 and UT2004 save the
  list in their ini file; the Source games and Quake 3 follow it only while LANPilot runs; UT3 takes it
  only as a file. Not on TOXIKK, ElDewrito and Factorio. The database gets a new column (migration 0011).
- For adapters: `Capability.ROTATION`; see [docs/adapters.md](docs/adapters.md).
- "Change game type" is a tab of its own next to "Change map". The map list now shows only maps of the
  game type that is running, each once; the new tab first asks for the game type, then for a map
  that goes with it.
- Game modes of CS:GO and CS2 (Casual, Competitive, Wingman, Arms Race, Demolition, Deathmatch; CS:GO
  also Danger Zone, CS2 also Retakes and Rush) and of Trackmania (Time Attack, Rounds, Team, Laps, Cup).
  No restart of the server is needed.
- Limits: operators set how long a match takes and how many frags, points, captures or rounds win it.
  LANPilot keeps the values per game type and sets them again when it runs; the server's
  configuration files stay as they are, except on UT99 and UT3: these games save the limits in their
  ini files themselves. Not on ElDewrito and Factorio. The database gets a new column (migration 0010).
- "Message to everyone": operators write into the chat of every game.
- LANPilot looks for the images of all maps of a server by itself, not only for the current one.
  Opposing Force maps are looked up on GameTracker.
- Pictures for about 125 maps no online source has, among them all maps of ElDewrito, the community
  bonus packs of UT2004 and maps of Half-Life, Opposing Force and Team Fortress 2. They are not covered
  by the MIT license; see [NOTICE.md](NOTICE.md).
- For adapters: `Capability.LIMITS`, `Capability.CHAT`, `common_game_types` and `unplayable_maps`; see
  [docs/adapters.md](docs/adapters.md).
- Bots: operators set how many bots play and how strong they are, on CS:Source, CS:GO, CS2, Team
  Fortress 2, Condition Zero, Quake III Arena, UT99, UT2004, UT3 and TOXIKK. On CS:Source, CS:GO, CS2 and
  Team Fortress 2 the number either fills the server up or is fixed. LANPilot keeps the setting and
  sets it again after a map change or a restart of the server, until "Let the server decide" ends
  that. The database gets a new column (migration 0009).
- For adapters: `Capability.BOTS` with `read_bots()`, `set_bots()` and `bot_options`; see
  [docs/adapters.md](docs/adapters.md).
- TOXIKK (adapter `toxikk`): status and LAN scan over the LAN beacon; map and game type change,
  restart, player list, kick and console over the game's own network connection, which LANPilot
  joins as a spectator. TOXIKK has no other remote control. The server must run in LAN mode
  (`?bIsLanMatch=true`); see [docs/games/toxikk.md](docs/games/toxikk.md).
- Pictures of the 12 TOXIKK stock maps come with LANPilot and need no internet access. They are
  © REAKKTOR and not covered by the MIT license; see [NOTICE.md](NOTICE.md). An uploaded image
  takes precedence.
- `core/transports/ue3net.py` and `core/transports/udk_beacon.py`: the game connection and the
  LAN beacon of Unreal Engine 3 servers, without knowledge of a game.

- Player lists: the team on CS:Source, CS:GO, Team Fortress 2, Day of Defeat: Source, HL2: Deathmatch, CS 1.6
  and Condition Zero (people only on the last two) and of the bots on UT3; the score on the Source 1 games
  except CS:GO; a player list with kick on CS2. The ping on the Source 1 games is the one the scoreboard of
  the game shows.

### Changed

- A server's page shows its controls in two columns.
- Single-player chapters and test maps (`c1a0`, `of1a1`, `background01`, …) are no longer offered for a
  map change. "Maps and images" still lists them, and every map only once.
- Maps nothing was found for are no longer looked up again with every start of LANPilot, only after an
  update or a change of the image sources.

### Fixed

- Remote control of GoldSrc servers (CS 1.6, Half-Life and its mods) works again after the game server
  was restarted. Before, LANPilot had to be restarted, too.
- Quake III Arena servers with bots no longer hang when LANPilot changes the map: the bots leave before
  and come back afterwards.
- The current map of Day of Defeat: Source got no image, because the server spells it differently than
  in its map list.
- Umlauts sent to the WebAdmins of the Unreal Tournament games arrive.
- Stopping or restarting LANPilot no longer hangs while a page is open in a browser. The live
  updates of open pages kept the process waiting until systemd killed it after 90 seconds, so
  it did not leave the game servers properly either. Open pages connect again by themselves.
  Other requests in progress get 15 seconds.

## [1.2.0]

### Added

- `ServerStatus.details`: adapters can report text facts (a version, a list of mods), shown
  on the server page below the load values, one list item per line; labels and values made
  with `M()` are translated.
- Map image source `steam_store`: the header image of a game's or expansion's Steam store
  page, for games whose "map" is the game edition (the app id comes with the map). It is on
  by default; an installation that lists `images.sources` itself must add it.
- Factorio (adapter `factorio`): status with version, Space Age and map age, player
  list, kick and ban, a console that refuses every command that would turn off achievements,
  restart for servers marked as started again automatically, and a LAN scan. Source RCON has
  a single-packet mode for servers that answer every command with exactly one packet.
  Contributed by [@RichardGottschalk](https://github.com/RichardGottschalk) in
  [#25](https://github.com/lan-dot-party/LANPilot/pull/25).

### Changed

- A server without a player limit (`max_players` 0) shows only its players, without "/0"
  and without the bar, on the card, the server page and in the connection test.

## [1.1.0] - 2026-11-18

### Added

- Setting `server.allow_insecure_http` (see "Changed").

### Changed

- **Breaking:** with an `http://` `public_url`, LANPilot refuses to start when `bind` is
  reachable from other machines (anything but `127.0.0.1`, `::1` or `localhost`), because
  passwords and session cookies would cross the LAN unencrypted. An installation that is
  used directly over HTTP must add `allow_insecure_http = true` to `[server]`. Over plain
  HTTP sessions now end 12 hours after sign-in at the latest.
- Request bodies are limited to 256 KB; only the map image upload may send up to 11 MB.
- Updated dependencies: FastAPI 0.163.0, Starlette 1.10.0, SQLAlchemy 2.1.8, Alembic 1.20.1,
  Pydantic 2.14.3, OpenTelemetry API 1.45.2 and others; CI actions setup-python 7.1.0 and
  CodeQL 4.39.3.

### Security

- Counter-Strike: a player name with characters such as `\x0b` or U+2028 could forge a line
  in the `status` answer, with another player's id and an address of its choice, and so
  make a ban hit the wrong address. Answers are split at line feeds only, and a ban is
  refused when the server reports a player id twice. The same applies to the other GoldSrc
  and Source games, the Quake 3 family (kick and ban are refused when a slot appears twice)
  and ElDewrito.
- WebAdmin pages and XML-RPC answers are parsed in a worker thread, with lower size limits
  (512 KiB, 1 MiB): a hostile UT3 or Trackmania server could stall the whole panel for
  seconds on every poll.
- Player lists are shared for 3 seconds with one query per server at a time, and the action
  timeout starts once the server's lock is held: many open server pages could make map
  changes and kicks time out.
- The login throttle counts IPv6 clients by their /64 and slows down guessing at one
  account from many clients (cooldown after 20 failures); 20 failures per client instead
  of 30.
- A server form filled in from the network scan names the address the password will be
  sent to: any machine on the LAN can answer a scan.
- Event streams check the session every 15 seconds also while busy, and are limited to 16
  per user.

## [1.0.1] - 2026-10-21

### Added

- Map image source `liandri`: screenshots of Unreal Tournament stock maps from the Liandri
  Archives (index shipped with LANPilot, built by `scripts/build_liandri_index.py`). It is
  on by default; an installation that lists `images.sources` itself must add it. Online
  sources may now deliver GIF images (first frame); uploads still accept JPEG, PNG and WebP.
- Quake III Arena (`q3a`), Call of Duty (`cod`), United Offensive (`coduo`), Call of Duty 2
  (`cod2`), Call of Duty 4 (`cod4`, CoD4X) and Call of Duty: World at War (`codwaw`) over the
  Quake 3 protocol: status without password, maps per
  game type (CoD4 and WaW: stock maps and the map rotation), map and game type change, both
  restarts, players with kick (Quake 3 also ban by IP address), console and LAN scan. Map
  names for their stock maps; images from GameTracker. A map change that the server loads
  with another game type (the map is not made for it) is reported as an error.
- ElDewrito (`eldewrito`, Halo Online): status from the server's HTTP status server, control
  over its RCON WebSocket (`dew-rcon`): maps per built-in game variant, map and game type
  change, hard restart, players with kick and ban by IP address, and the console (which hides
  the RCON password that `help` prints), and LAN scan. Map names for the twelve stock maps.
- More games on Counter-Strike's engines, with everything the Counter-Strike adapters offer
  (status without password, map list and change, restarts, players with kick and ban by IP
  address, load values, console, LAN scan) and images from GameTracker and GameBanana:
  Half-Life Deathmatch (`hldm`), Team Fortress Classic (`tfc`), Day of Defeat (`dod`),
  Half-Life: Opposing Force (`opfor`) and Counter-Strike: Condition Zero (`czero`) on GoldSrc;
  Day of Defeat: Source (`dods`), Half-Life 2: Deathmatch (`hl2dm`) and Team Fortress 2
  (`tf2`) on Source. Half-Life, TFC and Opposing Force have no round restart, only the level
  reload.

### Changed

- The GoldSrc and Source engine code moved from `lanpilot.games.counterstrike` to
  `lanpilot.games.valve` (`common`, `goldsrc`, `source`); the Counter-Strike adapters keep
  their ids and modules.
- The translation catalogues name source files by their path in the repository
  (`src/lanpilot/...`) instead of the absolute path of the checkout they were extracted in.

## [1.0.0] - 2026-10-20

The first release.

### Added

- Project foundation: packaging metadata, lint/type/test tooling, contributor documentation,
  architecture and roadmap documents, CI and security workflows.
- Configuration from a TOML file and `LANPILOT_*` environment variables, including
  `server.public_url`, `server.allowed_hosts` and `server.trusted_proxies`.
- SQLite database with migrations that ship in the package; an existing database is backed up
  before its schema is changed.
- Commands `lanpilot serve`, `lanpilot db upgrade`, `lanpilot db current` and
  `lanpilot config show`; health endpoint `/healthz`.
- Accounts with the roles viewer, operator and admin; sign-in with throttling, server-side
  sessions, password change, and user management for administrators.
- Commands `lanpilot user create`, `lanpilot user set-password` and `lanpilot user list`.
- Request checks: `Host` header validation, origin check and CSRF tokens for state-changing
  requests, security headers including a strict Content-Security-Policy.
- Audit log of sign-ins and account changes.
- Adapter framework for game support: capabilities, connection schemas, discovery of adapters
  through the `lanpilot.adapters` entry point group, contract checks for adapter authors, and
  a simulated demo server (`enable_demo_adapter`).
- Server setup for administrators: add, edit and delete game servers through a form that is
  generated from the game's connection settings, and test the connection.
- Live status of every server (map, players, load), a page per server with map change,
  match restart and level reload for operators, and an audit log view for administrators.
- Dashboard with one card per server that updates itself without reloading, and a
  searchable map picker.
- Map preview images: administrators upload an image per map; it is scaled down, stripped
  of metadata and shown on the dashboard and the server page.
- Requests larger than 11 MB are refused.
- Packages for Debian, Ubuntu, Fedora, Rocky Linux and Arch that contain the complete Python
  environment and install without internet access; they create the service user and the
  encryption key and keep key, configuration and data across upgrades and removal.
- **Counter-Strike 1.6** support: status, map list, map change, round restart, level reload
  and server load (CPU, FPS) over RCON.
- **Counter-Strike: Source, CS:GO and Counter-Strike 2** support: status, map list (on CS2
  including downloaded workshop maps), map change, match restart and level reload over
  Source RCON; server load on CS:Source and CS:GO.
- Map images from the internet: LANPilot looks for a picture of each server's current map in
  the Steam Workshop, on GameBanana and on GameTracker, remembers maps without one, and can
  fetch all missing images in advance (button on the map image page, or
  `lanpilot images prefetch`). New configuration section `[images]`.
- Display names for the stock maps of all Counter-Strike games ("Dust II" for `de_dust2`).
- **TrackMania Nations/United Forever** support over GBXRemote: status (name, track, players,
  game mode, join password yes/no), track list, track change, round restart and track
  reload. Track images from TrackMania Exchange. Administrators can add track files that
  are on the server but not in its playlist; LANPilot checks them with the server and puts
  them into the playlist when an operator changes to one.
- **TrackMania Original, Sunrise (eXtreme) and Nations ESWC** support with the same
  features (one adapter, as these games share one server); their status needs no password.
- **Unreal Tournament 99, 2004 and 3** support over the WebAdmin: status (UT99/UT2004 from the
  GameSpy query, without password), map list per game type, change of map and game type
  together, and level reload. The map picker groups maps by game type.
- Map images for Unreal Tournament from Unreal Archive, through an index of the archive's
  public-domain metadata that ships with LANPilot (`scripts/build_unreal_index.py`).
- **Player management**: the server page lists the players (name, score, ping, team, bots
  marked) and refreshes the list live. Operators can kick a player, administrators can ban
  one (with an optional reason); both are recorded in the audit log. Supported for
  Counter-Strike 1.6, CS:Source and CS:GO (ban by IP address), TrackMania Forever and
  Sunrise, and Unreal Tournament 99, 2004 and 3; not yet for CS2.
- **Console** for administrators: send a raw command to a game server and see its answer
  (all Counter-Strike games and Unreal Tournament 99, 2004 and 3). Switched off unless
  `enable_console` is set; every command is recorded in the audit log.
- **LAN scan** for administrators ("Scan the network", `lanpilot scan`): looks once for
  Counter-Strike, TrackMania and Unreal Tournament servers in the networks of the new
  `[scan]` setting, without passwords, lists name, game, game type and address, and opens the
  server form pre-filled for a found server. Every scan is recorded in the audit log.
- **German user interface** in addition to English. Each user picks the language on the
  account page; otherwise the browser's preference decides, else the new setting
  `default_language`.

### Changed

- Map images belong to one game instead of a family of games: CS 1.6, CS:Source, CS:GO and
  CS2 each have their own picture of `de_dust2`. Existing images whose game cannot be told
  (uploaded Counter-Strike images in particular) are dropped by the database upgrade and have
  to be uploaded again; online images are found again by themselves.
- Documentation for installation, configuration, reverse proxies and writing a game adapter,
  a checklist for organisers of LAN parties (`docs/lan-party-guide.md`) and the threat model
  (`docs/security.md`).
- Server-sent events that tell open pages when a server's state changed.
- Encryption of game server credentials with a key outside the database
  (`secret_key` / `secret_key_file`, `lanpilot secret generate-key`); known secrets are
  redacted from the log.

### Security

- Security review with a threat model (`docs/security.md`). Fixed with it: the Counter-Strike
  status query uses an own A2S client that refuses compressed and split answers (the library
  used before inflated them without a limit, so one forged datagram could exhaust memory);
  the login throttle can no longer be bypassed with parallel requests, and password hashing
  runs at most four at a time; failed logins in the audit log are bounded; UT99 player pages
  with forged rows are refused; WebAdmin pages, Source RCON answers and GameSpy queries are
  bounded in size and time; LAN scan answers and follow-up queries are bounded per host; map
  images are looked up only for maps a server lists; console commands that set passwords
  are audited without their arguments; the current-password check of a password change is
  throttled; at most eight live-update streams per session.
- The packages install their Python dependencies from a hash-pinned lock file
  (`packaging/requirements.txt`); the installation guide explains how to verify a release's
  build attestation.
- The key file is written atomically; at most five database backups are kept; the
  `lanpilot` command run by root switches to the service user with a clean environment; a
  server form pre-filled from a link asks to check the host before a password is entered.
