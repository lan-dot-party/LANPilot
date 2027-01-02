# Architecture

This document describes how LANPilot is built. It is the reference to read before touching
the code, and it is updated in every change that alters structure, interfaces or the data
model.

> **Implementation state:** phases 0–2 and 4–6 are complete, of phase 7 steps 7.1, 7.4 to 7.8 and ElDewrito, phase 3 (Trackmania) except
> TM2/TM2020, and of phase 8 the security review, the upgrade tests and the German
> interface (see [ROADMAP.md](ROADMAP.md)). Each section carries a state marker; what is
> still planned (more games, phase 7) is marked as such.

## Overview

```
 Browser ──HTTPS──▶ Reverse proxy ──HTTP──▶ LANPilot (FastAPI, one process)
                                              │
              ┌───────────────┬───────────────┼────────────────┬──────────────┐
              ▼               ▼               ▼                ▼              ▼
           web/ + auth/    core/actions    core/poller      maps/images     db/ (SQLite)
           (pages, SSE)    (authorise,     (status loop,    (provider
                            validate,       event bus)       chain, cache)
                            audit)
                               │               │
                               ▼               ▼
                         games/ adapters (one per game)
                               │
                               ▼
                         core/transports (RCON, GBXRemote, UWeb …)
                               │
                               ▼
                         Game servers on the LAN
```

LANPilot is **protocol-only**: it reaches game servers solely through their remote protocols.
There is no SSH access and no agent on the game hosts.

## Technology

_State: decided; web, database and configuration parts in use since step 1.1._

| Area | Choice | Reason |
|---|---|---|
| Language | Python ≥ 3.11 | existing protocol knowledge (opengsq), easy adapter authoring |
| Web | FastAPI + Uvicorn | async I/O fits UDP/TCP game protocols |
| Database | SQLite (WAL) via SQLAlchemy 2 async + Alembic | one process, few users, few writes |
| Frontend | Jinja2 + HTMX (with its SSE extension) + Tom Select, vendored | no Node build |
| Live updates | Server-sent events | one-way status stream is enough |
| Status queries | `opengsq` (A2S: own client) | MIT, covers nearly all games; its A2S parser inflates compressed answers without a limit |
| Crypto | `argon2-cffi`, `cryptography` | password hashing, credential encryption |
| HTTP client | `aiohttp` (already required by `opengsq`) | image fetching, the Unreal WebAdmin, Palworld's REST API, Satisfactory's HTTPS API, Eco's web server, the WebSockets of ElDewrito and Rust |
| Images | `Pillow` | re-encoding of fetched and uploaded images |

GPL-licensed libraries are not used (see [CONTRIBUTING.md](../CONTRIBUTING.md)).

## Package layout

_State: files marked ✔ exist; the rest is planned._

```
src/lanpilot/
  cli.py ✔      argparse commands: serve, db, user, secret, images, scan, config
  config.py ✔   Settings model and loader (defaults < TOML < environment)
  app.py ✔      create_app(settings): middleware, error handlers, routers, static mount
  i18n.py ✔     translations: M() messages, language choice, translate()
  locale/ ✔     lanpilot.pot and de/LC_MESSAGES/lanpilot.po/.mo (German catalogue)
  audit.py ✔    record(): add an audit entry to the caller's transaction
  web/
    health.py ✔              /healthz
    middleware.py ✔          HostCheck, OriginCheck, BodyLimit, SecurityHeaders (plain ASGI)
    deps.py ✔                DbSession, OptionalAuth, RequireAuth, RequireAdmin,
                             require_role(), csrf_protect
    templating.py ✔          Jinja2 environment, render(), fixed notice texts
    routes_auth.py ✔         /login, /logout
    routes_account.py ✔      / (dashboard), /cards, /account, /account/password, /account/language
    routes_admin_users.py ✔  /admin/users…
    routes_admin_servers.py ✔  /admin/servers…: list, add, edit, delete, test connection
    routes_admin_audit.py ✔    /admin/audit
    routes_admin_scan.py ✔     /admin/scan: the on-demand LAN scan
    routes_servers.py ✔        /servers/{id} and its actions
    routes_rotation.py ✔       /servers/{id}/rotation: the order of the maps, also as a file
    routes_events.py ✔         /events (server-sent events)
    serve.py ✔                 runs Uvicorn; ends the event streams when LANPilot stops
    routes_map_images.py ✔     /map-images/<file>, /admin/servers/{id}/maps
    templates/ ✔  pages plus the fragments _card, _grid, _server_live, _status
    static/ ✔     css/app.css, js/app.js, vendor/ (htmx, htmx-ext-sse, tom-select)
  core/
    adapters/base.py ✔      GameAdapter, Capability, data types, errors, validation
    adapters/schema.py ✔    connection schema -> form fields, public/secret split
    adapters/registry.py ✔  entry point discovery
    servers.py ✔            create/update/delete servers, credential storage, probe()
    runtime.py ✔            ServerManager: adapter instances, polling, serialised calls
    actions.py ✔            Actions: the only path that changes a game server; audit
    bots.py ✔               bot settings: checking what was entered, storing them as JSON
    limits.py ✔             time and score limits per game type: checking and storing them
    commands.py ✔           console commands: cleaning lists, what ends the server
    rotation.py ✔           order of the maps: checking, comparing and storing it
    maps.py ✔               stored map lists (names filled in from the catalogue), choose()
    catalog.py ✔            stock map catalogue: display names per game
    map_images.py ✔         image processing, cache directory, MapImageIndex
    image_sources.py ✔      Fetcher (the only outbound HTTP), Steam Workshop, GameBanana,
                            GameTracker, TrackMania Exchange, Unreal Archive
    image_lookup.py ✔       ImageLookup: source chain, remembered misses, background queue
    discovery.py ✔          helpers for discover(): broadcast, follow-up queries, bounds
    scan.py ✔               Scanner: one LAN scan on request, over every DISCOVER adapter
    events.py ✔             EventBus for live updates
    secrets.py ✔            key loading, SecretBox (AES-256-GCM)
    redaction.py ✔          keeps known secrets out of the log
    transports/a2s.py ✔           the A2S_INFO status query, and A2S_RULES (single datagram, bounded)
    transports/goldsrc_rcon.py ✔  RCON over UDP for GoldSrc servers
    transports/source_rcon.py ✔   RCON over TCP for Source and Source 2 servers
    transports/gbxremote.py ✔     GBXRemote 2 (XML-RPC over TCP) for Trackmania
    transports/uweb.py ✔          WebAdmin of Unreal servers: HTTP Basic auth, form parsing
    transports/chivalry.py ✔      Chivalry: Medieval Warfare: its own RCon (TCP), one connection per call
    transports/spark.py ✔         Natural Selection 2, NS2: Combat: web interface (HTTP Digest, JSON), one connection per request
    transports/refractor.py ✔     Battlefield 1942 and Vietnam: their remote console (TCP), open until a map is loaded
    transports/samp.py ✔          SA-MP and open.mp: query and RCON in one protocol (UDP)
    transports/mta.py ✔           Multi Theft Auto: functions of the server's resources over HTTP, one open connection
    transports/textconsole.py ✔   what the text consoles of Soldat and Teeworlds share: one line, one connection, hanging up when idle
    transports/soldat.py ✔        Soldat: admin console with its binary status (TCP)
    transports/teeworlds.py ✔     Teeworlds 0.7: external console (TCP), information with tokens (UDP)
    transports/openra.py ✔        OpenRA: a client in the lobby (TCP), LAN beacon (UDP)
    transports/consolesocket.py ✔  HYPERCHARGE: Unboxed: console socket with JSON answers (TCP)
    transports/scpsl.py ✔         SCP: Secret Laboratory: encrypted query (TCP)
    transports/projectcars.py ✔   Project CARS: HTTP API
    transports/luanti.py ✔  Luanti: reliable packets, login (SRP), a player who stays on the server and runs chat commands (UDP)
    transports/vintagestory.py ✔  Vintage Story: login without an account, a player who stays half way in and runs chat commands (TCP, Zstandard)
    transports/necesse.py ✔  Necesse: status, short visits as the owner over the game connection (UDP)
    transports/colonysurvival.py ✔  Colony Survival: RCON on the game port (TCP), LAN announcement (UDP, LZ4)
    transports/javarmi.py ✔       Java RMI: calls of methods, and a reader that only takes answers apart (TCP)
    transports/quake3.py ✔        getstatus and RCON of id Tech 3 servers (UDP)
    transports/quake.py ✔         its relatives: QuakeWorld and DarkPlaces RCON, status of Quake II and QuakeWorld
    transports/zmtp.py ✔          a ZeroMQ DEALER socket with name and password (ZMTP 3.0, TCP)
    transports/quakelive.py ✔     Quake Live's console on top of it
    transports/minecraft.py ✔     Minecraft: server list ping (TCP) and query (UDP)
    transports/avorion.py ✔       Avorion: the query of its LAN browser (UDP)
    transports/webrcon.py ✔       Rust: WebRcon (JSON over a WebSocket, aiohttp)
    transports/palworld.py ✔      Palworld: REST API (HTTP, aiohttp)
    transports/theisle.py ✔       The Isle: Evrima: numbered commands (TCP)
    transports/sevendays.py ✔     7 Days to Die: telnet console and information port (TCP)
    transports/satisfactory.py ✔  Satisfactory: HTTPS API (aiohttp) and status query (UDP)
    transports/eco.py ✔           Eco: status from its web server (HTTP)
    transports/thefront.py ✔      The Front: service port without a password (TCP)
    transports/pavlov.py ✔        Pavlov VR: console with JSON answers (TCP)
    transports/battleye.py ✔      BattlEye RCon as Arma Reforger speaks it (UDP)
    transports/dewrito.py ✔       ElDewrito: HTTP status server, RCON over a WebSocket (aiohttp)
    transports/ue3net.py ✔        game connection of Unreal Engine 3 servers (UDP), as a spectator
    transports/udk_beacon.py ✔    LAN beacon of one Unreal Engine 3 server (UDP 14001)
    transports/ue4net.py ✔        game connection and beacons of Unreal Engine 4 servers (UDP), as a spectator
    transports/ue4lan.py ✔        LAN search of Unreal Engine 4 servers (UDP 14808)
  games/demo.py ✔           simulated server
  testing/contract.py ✔     check_adapter() for adapter authors
  testing/goldsrc.py ✔      simulator of a GoldSrc server (status query and RCON)
  testing/source.py ✔       simulator of CS:Source, CS:GO and CS2 servers (query, Source RCON)
  testing/gbxremote.py ✔    simulator of TrackMania Forever and Sunrise servers (GBXRemote 2)
  testing/uweb.py ✔         simulators of the UT99/UT2004 WebAdmin + GameSpy query, and UT3
  testing/killingfloor2.py ✔  simulator of Killing Floor 2's WebAdmin, on top of the one of UT3
  testing/chivalry.py ✔     simulator of a Chivalry server (RCon, Steam query and LAN beacon)
  testing/battlefield.py ✔  simulator of both Battlefield servers (remote console and GameSpy query)
  testing/sanandreas.py ✔   simulators of SA-MP or open.mp, and of Multi Theft Auto (HTTP and queries)
  testing/textconsole.py ✔  simulators of Soldat and Teeworlds
  testing/openra.py ✔  simulator of an OpenRA server: lobby, start of a match, beacon; a client for tests
  testing/hypercharge.py ✔  simulator of HYPERCHARGE: Unboxed, which reads once per frame
  testing/scpsl.py ✔  simulator of the query of SCP: Secret Laboratory
  testing/projectcars.py ✔  simulator of a Project CARS server: HTTP API and Steam query
  testing/luanti.py ✔  simulator of a Luanti server: packets, login, players, chat commands
  testing/vintagestory.py ✔  simulator of a Vintage Story server: login, players, chat commands
  testing/necesse.py ✔  simulator of a Necesse server: status, joining, commands
  testing/colonysurvival.py ✔  simulator of a Colony Survival server: RCON and announcement
  testing/wurm.py ✔  simulator of a Wurm Unlimited server: RMI registry, interface and Steam query
  testing/spark.py ✔        simulator of a Spark server (web interface and Steam query)
  testing/lan.py ✔          simulators of the LAN discovery answers of Trackmania and Unreal
  testing/rcon_players.py ✔ players, kicks and bans for the RCON simulators
  testing/valve_bots.py ✔   bots of the RCON simulators (bot_quota and so on)
  testing/command_lists.py ✔  answers to cvarlist, cmdlist and /help for the simulators
  testing/valve_match.py ✔  limits, game modes, chat and nextlevel of the RCON simulators
  testing/quake3.py ✔       simulator of Quake 3, Call of Duty, Wolfenstein, SoF II and Medal of Honor
  testing/quake.py ✔        simulators of Quake II, QuakeWorld, Warfork, Xonotic and Quake Live
  testing/minecraft.py ✔    simulator of a Minecraft server (status, query and RCON), also as Paper and before 1.13
  testing/survival.py ✔     simulators of ARK, Avorion, Conan Exiles, HumanitZ, Project Zomboid, Palworld, Rust and Soulmask servers
  testing/unreal4.py ✔      simulators of Insurgency: Sandstorm, Operation: Harsh Doorstop, MORDHAU, Squad and Squad 44 servers
  testing/survival_own.py ✔ simulators of 7 Days to Die, Eco and Satisfactory servers
  testing/own_rcon.py ✔     simulators of The Isle, Pavlov VR, Arma Reforger and The Front, each with a remote control of its own
  testing/eldewrito.py ✔    simulator of an ElDewrito server (status server and RCON WebSocket)
  testing/ue3net.py ✔       server side of the Unreal Engine 3 game connection, with a bad network
  testing/toxikk.py ✔       simulator of a TOXIKK server (LAN beacon and game connection)
  testing/ue4net.py ✔       the server side of the Unreal Engine 4 game connection
  testing/ut4.py ✔          simulator of an Unreal Tournament 4 server (game, beacon, LAN search)
  auth/
    roles.py ✔      Role enum with ordering (viewer < operator < admin)
    passwords.py ✔  Argon2id hashing, policy, dummy verification
    users.py ✔      create, authenticate, set_password/role/active, delete; last-admin rule
    sessions.py ✔   create, load, end, purge; cookie naming
    throttle.py ✔   in-memory login throttle
  db/
    base.py ✔      declarative Base, naming convention, UTCDateTime column type
    models.py ✔    ORM models
    engine.py ✔    async engine with SQLite pragmas, session factory
    migrate.py ✔   upgrade(), current_revision(), head_revision(), pre-migration backup
    migrations/ ✔  Alembic environment and versions/ (shipped inside the package)
  games/valve/common.py ✔           GoldSrc and Source: status query, LAN scan (classify()),
                                    map name pattern, stats parser, RconPlayerControl,
                                    RconBots, RconLimits, RconChat
  games/valve/commands.py ✔         cvarlist and cmdlist, texts for GoldSrc commands
  games/valve/goldsrc.py ✔          GoldSrcAdapter: what every GoldSrc game shares
  games/valve/goldsrcmods.py ✔      Ricochet, Deathmatch Classic, Sven Co-op and the Half-Life mods
  games/valve/source.py ✔           SourceBase, SourceEngine, SourceAdapter, Source1Players,
                                    Source1PlayerControl: what Source games share
  games/valve/gametypes.py ✔        GameTypesInStatus: maps loaded with a game type
  games/valve/garrysmod.py ✔        Garry's Mod
  games/valve/conflictvietnam.py ✔  Military Conflict: Vietnam (its server answers no command)
  games/valve/jabroni.py ✔          Jabroni Brawl: Episode 3
  games/valve/insurgency.py ✔       Insurgency, Day of Infamy
  games/valve/left4dead.py ✔        Left 4 Dead, Left 4 Dead 2
  games/valve/halflife.py ✔         Half-Life DM, TFC, Day of Defeat, Opposing Force, CS: CZ
  games/valve/scripted.py ✔         ScriptedRotation: the map cycle file of the Source 1 games
  games/valve/sourcegames.py ✔      Day of Defeat: Source, HL2: Deathmatch, Team Fortress 2,
                                    HL Deathmatch: Source, Black Mesa
  games/valve/sourcemods.py ✔       No More Room in Hell, Zombie Panic!, Fistful of Frags, TF2
                                    Classified, Codename CURE, Dystopia, Empires, IOSoccer,
                                    Pirates, Vikings and Knights II, SourceForts Classic,
                                    Zombie Master: Reborn, BrainBread 2, Action: Source
  games/counterstrike/goldsrc.py ✔  Counter-Strike 1.6
  games/counterstrike/source.py ✔   CS:Source, CS:GO, CS2 (game modes, CS2's workshop maps)
  games/counterstrike/modes.py ✔    the game modes of CS:GO and CS2 and their stock maps
  games/unreal/limits.py ✔          UrlLimits: limits as options of the next level
  games/trackmania/common.py ✔      ChallengeAdapter: what the "challenge" generation shares
  games/trackmania/forever.py ✔     TrackMania Nations/United Forever
  games/trackmania/sunrise.py ✔     TrackMania Original, Sunrise (eXtreme), Nations ESWC
  games/trackmania/discovery.py ✔   finding Forever and Sunrise (UDP session query)
  games/unreal/commands.py ✔        the known console commands of UT99, UT2004, UT3, UT4, Killing Floor 2, TOXIKK
  games/unreal/common.py ✔          GameSpy status, map name, game class and URL option rules
  games/unreal/webadmin.py ✔        WebAdminAdapter: what UT99 and UT2004 share
  games/unreal/ut2004.py ✔, ut99.py ✔   Unreal Tournament 2004 and UT99
  games/unreal/ue3admin.py ✔        Ue3WebAdmin: what UT3 and Killing Floor 2 share
  games/unreal/ut3.py ✔             Unreal Tournament 3 (status and control over its WebAdmin)
  games/unreal/killingfloor2.py ✔   Killing Floor 2 (the same, with the map cycle in the server's file)
  games/unreal/chivalry.py ✔        Chivalry: Medieval Warfare (Steam query or LAN beacon, its own RCon)
  games/unreal/discovery.py ✔       LAN beacons of UT99, UT2004 and UT3 (and TOXIKK, Chivalry: find_beacons())
  games/battlefield/common.py ✔     BattlefieldAdapter: what both Battlefield games share
  games/battlefield/bf1942.py ✔, vietnam.py ✔, maps.py ✔, commands.py ✔   the two games, their stock maps and console commands
  games/sanandreas/samp.py ✔, mta.py ✔   San Andreas Multiplayer with open.mp, and Multi Theft Auto
  games/soldat.py ✔, teeworlds.py ✔   Soldat; Teeworlds 0.7
  games/openra.py ✔                 OpenRA: LANPilot as the host of the lobby; one class per game
  games/scpsl.py ✔, projectcars.py ✔   SCP: Secret Laboratory; Project CARS
  games/spark/common.py ✔           SparkAdapter: what Natural Selection 2 and NS2: Combat share
  games/spark/adapter.py ✔          the two games: bots, which map comes next, known console commands
  games/quake3/common.py ✔          Quake3FamilyAdapter, IpBanAdapter, NextMapRotation, status parsing, LAN scan
  games/quake3/commands.py ✔        cmdlist and cvarlist (dvarlist), texts for the commands
  games/quake3/quake3.py ✔          Quake III Arena
  games/quake3/callofduty.py ✔      Call of Duty 1, UO, 2, 4, World at War
  games/quake3/wolfenstein.py ✔     Return to Castle Wolfenstein, Enemy Territory, ET: Legacy with Omni-bot
  games/quake3/sof2.py ✔            Soldier of Fortune II
  games/quake3/medalofhonor.py ✔    Medal of Honor: Allied Assault
  games/quake/common.py ✔           QuakeAdapter: what the relatives of Quake 3 share, LAN scan
  games/quake/quake2.py ✔, quakeworld.py ✔, warfork.py ✔, xonotic.py ✔, quakelive.py ✔   one game each
  games/eldewrito.py ✔              ElDewrito (Halo Online)
  games/factorio/adapter.py ✔       Factorio (status, players, achievement-safe console, restart)
  games/factorio/lan.py ✔           Factorio LAN announcements and info reply
  games/minecraft/adapter.py ✔      Minecraft: Java Edition (status, players, message, console, restart)
  games/minecraft/commands.py ✔     its help, and texts for its commands
  games/survival/common.py ✔        one world per server: map list, opt-in restart, console instead of a silent query
  games/common.py ✔                 texts of a server, and the search with the Steam query, for games of several families
  games/survival/ark.py ✔, avorion.py ✔, colonysurvival.py ✔, conan.py ✔, eco.py ✔, humanitz.py ✔, luanti.py ✔, necesse.py ✔, palworld.py ✔, rust.py ✔, satisfactory.py ✔, sevendays.py ✔, soulmask.py ✔, thefront.py ✔, theisle.py ✔, vintagestory.py ✔, wurm.py ✔, zomboid.py ✔   one game each
  games/unreal4/common.py ✔         status from the Steam query and the console, console without the engine's quit
  games/unreal4/sandstorm.py ✔      Insurgency: Sandstorm: scenarios as levels with game types
  games/unreal4/harshdoorstop.py ✔  Operation: Harsh Doorstop: table of its maps, bots
  games/unreal4/mordhau.py ✔        MORDHAU: table of its maps and their titles, map list, bots
  games/unreal4/pavlov.py ✔         Pavlov VR: table of its maps, map rotation in the server's file
  games/unreal4/hypercharge.py ✔    HYPERCHARGE: Unboxed: table of its maps, status from the game's objects
  games/unreal4/squad.py ✔          Squad (layers, console only) and Squad 44 (table of its maps)
  games/arma/reforger.py ✔          Arma Reforger: table of its scenarios, remembers the one it loaded
  games/toxikk/adapter.py ✔         TOXIKK (status, maps, restart, players, kick, console)
  games/toxikk/session.py ✔         one visit to a TOXIKK server: controller, players, map vote
  games/toxikk/netfields.py ✔       numbers of its classes and fields, generated by
                                    scripts/build_toxikk_netfields.py from the game's packages
  games/ut4/adapter.py ✔            Unreal Tournament 4 (status, maps, restart, players, kick, bots, limits, console)
  games/ut4/session.py ✔            the question to its beacon, and one visit to the server
  games/ut4/maps.py ✔               its game types and the maps that come with it
  catalog/ ✔        <family>.toml: stock map names per adapter id; unreal-archive.json.gz:
                    Unreal Archive image index (package data)
  testing/ (planned) simulators for the other protocols
```

Dependency direction: `web` → `core` → `games` → `core/transports`. Transports know nothing
about games; adapters know nothing about HTTP or the database.

## Adapter interface

_State: implemented (step 1.3) in `core/adapters/`. Adapter authors import everything from
`lanpilot.core.adapters`._

Every game is a class deriving from `GameAdapter` (`base.py`). LANPilot creates one instance
per configured server and keeps it, so an adapter may hold a connection open; `close()`
releases it.

| Class attribute | Meaning |
|---|---|
| `id` | stable identifier stored with every server (`[a-z][a-z0-9_]{1,31}`) |
| `name` | display name, e.g. "Counter-Strike 1.6" |
| `family` | group of related games, e.g. `counterstrike`; names the catalogue file (images are per game, not per family) |
| `capabilities` | `frozenset[Capability]`; the user interface shows controls only for these |
| `connection_schema` | subclass of `ConnectionSettings` describing how to reach the server |
| `bot_options` | `BotOptions`: what can be set about bots; required with `BOTS`, else `None` |
| `common_game_types` | game types every listed map without a `game_type` can be loaded with |
| `unplayable_maps` | pattern of maps the server lists although nobody plays them (campaign, tests) |
| `limits_shared` | whether one set of variables holds the limits of all game types (Quake 3, Soldier of Fortune II, Medal of Honor) |
| `limits_saved_by_game` | whether the game itself saves its limits in its configuration file (UT99, UT3, Natural Selection 2, NS2: Combat) |
| `rotation_storage` | `RotationStorage`: where the server keeps the order of its maps; required with `ROTATION`, else `None` |
| `rotation_scope` | `RotationScope`: one list (`PLAIN`), one whose entries name a game type (`MIXED`) or one list per game type (`PER_GAME_TYPE`) |
| `rotation_takes_next` | whether `set_rotation()` can say which map comes next (not UT99, UT2004, UT3) |
| `rotation_hint` | what operators should know about the game's rotation |
| `chat_max_length` | the longest message `say()` takes |

| Capability | Method |
|---|---|
| `STATUS` (mandatory) | `query() -> ServerStatus` |
| `MAP_LIST` | `list_maps() -> Sequence[MapRef]` |
| `MAP_CHANGE` | `change_map(target: MapRef)` |
| `RESTART_SOFT`, `RESTART_HARD` | `restart(mode: RestartMode)` |
| `PLAYERS` | `list_players() -> Sequence[Player]` |
| `KICK`, `BAN` | `kick(player, reason)`, `ban(player, reason)` |
| `CONSOLE` | `console(command) -> str` |
| `COMMAND_LIST` | `list_commands() -> CommandList`: what can be typed into the console |
| `MANUAL_MAPS` | `look_up_map(key) -> MapRef`: confirm a map the server has but does not list |
| `LOAD_STATS` | no method: promises that `query()` fills `ServerStatus.load` |
| `BOTS` | `read_bots() -> BotSettings` and `set_bots(settings)`; optional hook `forget_bots()` |
| `LIMITS` | `read_limits() -> Limits` and `set_limits(values)`; optional hook `keep_limits(kept)` |
| `CHAT` | `say(message)`: a message of the server to everybody |
| `ROTATION` | `read_rotation() -> Rotation`, `set_rotation(maps, first, source)` and `rotation_file(maps, game_type) -> RotationFile`; optional hook `remember_maps(maps)`, classmethod `in_rotation(item)` |
| `DISCOVER` | classmethod `discover(networks, wait) -> Sequence[DiscoveredServer]` |

Methods of undeclared capabilities raise `UnsupportedError` (the base class does this).
`validate_adapter_class()` runs when an adapter is registered and rejects classes whose
declared capabilities and implemented methods disagree in either direction, so
`capabilities` can be trusted.

**Data types** (frozen dataclasses): `MapRef(key, name, game_type, extra)` where `key` is
what is sent back to the server and `extra` carries image lookup ids such as `uid` or
`workshop_id`; `Player(id, name, score, ping, team, bot, can_kick, can_ban)` where `id` is
what `kick()`/`ban()` need and `can_kick`/`can_ban` are false for entries the protocol cannot
remove (bots on UT99 and UT3, bots and players without a reported address for an IP ban);
`ServerStatus(name, players, max_players, map, game_type, password_protected, load, details)`
where `load` holds numbers (shown with one decimal) and `details` text facts such as a
version (line breaks kept, one list item per line), both shown on the server page;
`max_players` 0 means no limit: card and server page then show only the players, without a
bar;
`BotSettings(count, mode, level, pending)` where `mode` is `BotMode.FILL` (bots fill the server
up to `count` players and make room for people) or `FIXED` (`count` bots) and `level` a key of
`BotOptions.levels`; what `read_bots()` returns may have `None` for a mode or level LANPilot does
not offer, and `pending` when part of it waits for the next map (left out of comparisons);
`BotOptions(modes, levels, max_count, hint)`;
`Limits(game_type, fields, values, pending)`: what can be limited in the game type that runs, as
`LimitField(key, label, unit, least, most)`, and the values (0: no limit; `None`: something
LANPilot does not offer);
`CommandList(commands, complete)` of `ConsoleCommand(name, arguments, description, variable, cheat)`:
without the values of settings, because passwords are among them; `complete` is false if the game
cannot name all its commands;
`DiscoveredServer(adapter_id, host, port, name, game_type, values)` where `port` is `None`
when the scan cannot learn the remote-control port and `values` pre-fills further public
connection fields (a query port).

**Errors** (all derive from `AdapterError`; messages are shown to operators and must not
contain secrets): `ServerUnreachableError`, `AuthenticationError`, `CommandRejectedError`,
`ProtocolError`, `UnsupportedError`.

**Connection schema** (`schema.py`): a Pydantic model. `ConnectionSettings` provides `host`
(validated: host name or IP, no scheme, path or whitespace) and `port`. Supported field
types and the form control they become: `str` → text, `int` → number (with `ge`/`le` as
min/max), `bool` → checkbox, `Literal[...]` of strings → select, `SecretStr` → password.
`title` and `description` become label and help text. `describe_fields()` produces the form
fields, so a new adapter needs **no UI code**; `split_values()` separates public values from
secrets; `describe_errors()` turns validation errors into per-field messages without echoing
input. Defaults of secret fields never reach the form.

**Registry** (`registry.py`): adapters are discovered through the entry point group
`lanpilot.adapters`, bundled ones included (see `pyproject.toml`), so third parties ship
adapters as separate pip packages. A plugin that fails to load is logged and skipped;
duplicate ids are rejected. `app.state.registry` holds the registry.

**Contract** (`lanpilot.testing.contract.check_adapter`): exercises exactly the capabilities
an adapter declares against a simulator and checks that everything else is refused. Every
adapter's tests call it.

**Demo adapter** (`games/demo.py`, id `demo`): a simulated server with every capability
except ban and discover, and switchable behaviour (`normal`, `slow`, `offline`; wrong
password → `AuthenticationError`). Its bots and limits are forgotten with every map, which shows how
LANPilot sets them again; the console commands `endmatch` and `reboot` show the same for the map rotation. It is offered in the user interface only when
`enable_demo_adapter` is set.

Games without remote control get no adapter (decision of 2026-10-22): LANPilot is for
controlling servers, not for a status display alone.

### Restart semantics

| Mode | Meaning | Examples |
|---|---|---|
| Soft | restart the round or match, players stay connected | `sv_restart 1`, `mp_restartgame 1`, `RestartChallenge` |
| Hard | reload the level completely | `restart`, `changelevel <current>`, WebAdmin restart |

Terminating the server process ("quit") is deliberately not offered: LANPilot cannot start
processes, and a stopped server helps nobody.

### Bots

_State: implemented (step 7.8) in `core/bots.py`, `core/runtime.py`, `core/actions.py` and the
adapters. Only games that bring bots of their own have them; bot plugins are not supported._

Number and difficulty are set together. What an operator chose is stored with the server
(`servers.bots`) and **kept in place**: many servers load their own values with every map
(CS:GO's `gamemode_*.cfg`) or forget them when they restart. "Let the server decide" ends that;
nothing is sent then, and the running values stay until the server's configuration changes them.

LANPilot does not watch the settings all the time, because game servers log remote commands and
looking means joining on TOXIKK. `ServerRuntime.look_at_settings()` marks an **occasion**: the first
status, a server that is back, another map or game type, and a map change or reload LANPilot
sent itself. After an occasion the poll loop calls `_check_settings()` with that status and the
next one (three with its own changes, whose first comes too early). It goes through the kinds of
settings LANPilot keeps, bots and limits; each has a `Watch` that counts its attempts and a
`_KeptSettings` that knows how to read, compare and set it. For the bots:

- `read_bots()` equals the stored settings: nothing to do.
- It does not: `set_bots()`, audited as `server.restore_bots` by "(LANPilot)", and another look
  with the next status. After two attempts LANPilot stops until the next occasion and says so on
  the server page (`ServerState.bots_error`).
- An error: tried again with the next status, three times at most; a refused password ends it at
  once.
- Without stored settings it only reads, so the page can show what the server has.

`_check_settings()` runs after the status was published, under the server's lock and with a limit
of its own (15 s), so it delays neither the status nor a waiting page.

| Game | Number | Difficulty | A new difficulty takes effect |
|---|---|---|---|
| CS:Source, CS:GO, CS2 | fill or fixed: `bot_quota`, `bot_quota_mode` | `bot_difficulty` 0–3 | at once, the bots are replaced |
| Team Fortress 2 | fill or fixed: `tf_bot_quota`, `tf_bot_quota_mode` | `tf_bot_difficulty` 0–3 | at once, the bots are replaced |
| Jabroni Brawl | fill or fixed: `jb_bot_quota`, `jb_bot_quota_mode` | `jb_bot_difficulty` 0–3 | at once, the bots are kicked one by one and replaced |
| Condition Zero | fixed: `bot_quota` | `bot_difficulty` 0–3 | at once, the bots are replaced |
| Quake III Arena | fill: `bot_minplayers` (half of it in team modes) | `g_spSkill` 1–5 | at once, the bots are replaced |
| ET: Legacy (Omni-bot) | fill: `bot maxbots` | `bot difficulty` 1–6 | at once, the bots are replaced |
| UT99 | fill: `MinPlayers` (0–16) | `ChallengeBotInfo.Difficulty` 0–7 | for bots that join from then on |
| UT2004 | fill: `MinPlayers` (0–32) | `GameDifficulty` 0–7 | with the next map |
| UT3 | fill: `AddBots`, `KillBots` | `?Difficulty=` 0–7 | with the next map LANPilot loads |
| TOXIKK | fill: `AddBots`, `KillBots` | `?Difficulty=` 0–7 | with the next map LANPilot loads |
| Unreal Tournament 4 | fill, during a match only: `SetBotCount`, `KillBots` | `?Difficulty=` 0–7 | with the next map LANPilot loads |

UT3, UT4 and TOXIKK know the difficulty only as an option of the level, so their adapters remember
the settings and add `?NumPlay=…?Difficulty=…` when LANPilot changes the map or reloads the
level; `forget_bots()` drops them when an operator lets the server decide. The level is never
loaded just for the bots.

A Quake 3 server with bots can hang for good while it loads another map, so its adapter sends the
bots away before a change and gives the server the number back afterwards.

### Limits

_State: implemented (step 7.9) in `core/limits.py`, `core/runtime.py`, `core/actions.py` and the
adapters._

Operators set when a match ends: by time and by frags, captures, points or rounds. The numbers
belong to a **game type**, because 25 frags mean something else than 25 flags. `servers.limits`
keeps them as JSON, `{"game_types": {name: {key: value}}, "own": {…}}`, and LANPilot sets them
again on the same occasions as the bots, if the server runs that game type. In a game type nobody
has set limits for, the server's own values count. LANPilot changes no configuration file: values are
console variables or options of the next level. UT99 and UT3 save the options in their ini files
themselves (`limits_saved_by_game`); the page says so, and there the last values stay after an
operator lets the server decide.

- An operator sees and sets the limits of the game type that runs. The form carries its name; if
  the server runs another one by then, nothing is set. An empty field leaves a value alone.
- Where all game types share the variables (`limits_shared`, Quake 3), LANPilot remembers in `own`
  what the server had before the first change. It sets those values in the other game types and
  when the operator lets the server decide.
- Games that take limits only with a level get all kept ones through `keep_limits()`
  (`UrlLimits`, the Unreal games and TOXIKK): they add `?TimeLimit=…?GoalScore=…` to every level LANPilot
  loads, or empty options in a game type without kept limits, because options stay in the address.
  `read_limits()` then answers with the values that were set and `pending`.

| Game | Limits | Take effect |
|---|---|---|
| CS 1.5, CS 1.6, Condition Zero, CS:Source, TF2, TF2 Classified | `mp_timelimit`, `mp_maxrounds`, `mp_winlimit` | at once |
| CS:GO, CS2 | `mp_timelimit`, `mp_maxrounds` (not in Arms Race and Deathmatch; none in Danger Zone) | at once |
| Insurgency, Day of Infamy | `mp_timelimit`, `mp_maxrounds`, `mp_winlimit` (not when the people play together); the game type sets the rounds with every map | at once |
| Dystopia | `mp_timelimit`, `mp_rounds` | at once |
| Action: Source | `mp_timelimit`, `mp_fraglimit`, `mp_maxrounds` | at once |
| Black Mesa | `mp_timelimit` in seconds, `mp_fraglimit` | with the next match |
| Half-Life DM (also WON), HL DM: Source, Opposing Force, TFC, HL2:DM, Ricochet, Deathmatch Classic, The Specialists, Action Half-Life, BrainBread | `mp_timelimit`, `mp_fraglimit` | at once |
| Day of Defeat, DoD:S, Sven Co-op, Natural Selection, Vampire Slayer, No More Room in Hell, Zombie Panic!, Fistful of Frags, Codename CURE, Empires, Jabroni Brawl, Pirates, Vikings and Knights II, SourceForts Classic | `mp_timelimit` | at once |
| IOSoccer | `mp_timelimit_match` | at once |
| Zombie Master: Reborn | `mp_timelimit`, `zm_mp_roundlimit` | at once |
| BrainBread 2 | a time limit per kind of map, `mp_timelimit_arena` and so on, at least 10 minutes | at once |
| Quake III Arena | `timelimit`, `fraglimit` or `capturelimit` | at once |
| Return to Castle Wolfenstein, Enemy Territory, ET: Legacy | `g_userTimeLimit` and `timelimit`; the first also with every map change, because every map sets a time of its own | at once; in Stopwatch when the map starts again |
| Soldier of Fortune II | `timelimit`, `scorelimit` | at once |
| Medal of Honor | `timelimit`, `fraglimit` or `roundlimit` | at once |
| Quake II, QuakeWorld | `timelimit`, `fraglimit`; KTX allows 1 to 30 minutes | at once |
| Warfork | `g_timelimit`, `g_scorelimit` | at once; every map change by LANPilot brings the game type's own |
| Xonotic | `timelimit`, `fraglimit`, and both with `_override` for the next maps | at once |
| Quake Live | `timelimit` and `fraglimit`, `capturelimit`, `roundlimit` or `scorelimit` | at once; every map change brings the factory's own |
| Call of Duty (all) | `scr_<type>_timelimit`, `scr_<type>_scorelimit` | at once; the score of United Offensive's own game types with the next match |
| Battlefield 1942, Battlefield Vietnam | `admin.timeLimit` in seconds, for one round | at once; every map change brings the server's own |
| UT2004 (stock game types except Assault, Invasion, Last Man Standing) | `?TimeLimit=`, `?GoalScore=` | with the next map LANPilot loads |
| UT99 (all but Assault) | `?TimeLimit=`, `?FragLimit=` or `?GoalTeamScore=` | with the next map LANPilot loads |
| UT3 (the six stock game types) | `?TimeLimit=`, `?GoalScore=` | with the next map LANPilot loads |
| TOXIKK | `?TimeLimit=`, `?GoalScore=` | with the next map LANPilot loads |
| Unreal Tournament 4 | `?TimeLimit=`, `?GoalScore=` | with the next map LANPilot loads |
| Trackmania | `Set…Limit` and `SetNbLaps` of the mode | with the next track |

ElDewrito keeps its limits in the files of the game variants, Factorio, Minecraft and the survival games have no match, on Base Defense
a win or a defeat ends the map, Insurgency: Sandstorm and Operation: Harsh Doorstop take theirs from files or for one scenario, on Pavlov VR and Arma Reforger they belong to the console and the scenario, Left 4 Dead follows its campaigns, on Garry's Mod every game mode has settings
of its own, and Military Conflict: Vietnam does not answer what its limits are.

### Map rotation

_State: implemented (step 7.10) in `core/rotation.py`, `core/runtime.py`, `core/actions.py`,
`web/routes_rotation.py` and the adapters._

Operators set which maps are played and in which order. `servers.rotation` keeps the lists as JSON,
by game type ("" where the server has one list). A `KeptRotation` holds the maps, the list the
server had before (`own`, with the text it was read from in `own_source`), how far the list was
played (`position`) and which foreign list was already reported (`seen`). Entries are
map name and game type, not rows of `server_maps`, because those change when the list is read again.
A rotation is a circle: two lists that differ only in where they begin are the same.

How the list gets to the server (`RotationStorage`):

| Storage | Games | Way | Without LANPilot |
|---|---|---|---|
| `FILE` | CS 1.5, CS 1.6, Condition Zero, Half-Life DM (also WON), TFC, Day of Defeat, Opposing Force, Ricochet, Deathmatch Classic, Sven Co-op, Natural Selection, The Specialists, Action Half-Life, BrainBread, Vampire Slayer | `motd_write` into `mapcycle.txt` | stays |
| `FILE` | UT99, UT2004 | map lists of the WebAdmin, per game type; the game writes its ini file | stays |
| `FILE` | Killing Floor 2 | the active map cycle, on a page of the WebAdmin; the game writes its ini file | stays; players vote, too |
| `FILE` | Natural Selection 2, NS2: Combat | `setmapcycle` of the web interface; the game writes `MapCycle.json` | stays; Natural Selection 2 takes the first map after every round, so LANPilot turns the list after every map change |
| `MEMORY` | Call of Duty (all) | `sv_mapRotation`, `sv_mapRotationCurrent` | until the server restarts |
| `MEMORY` | TrackMania Forever and Sunrise | `RemoveChallengeList`, `AddChallengeList` | until the server restarts |
| `STEERED` | CS:Source, HL2:DM, DoD:S, TF2, HL DM: Source, TF2 Classified, Fistful of Frags | a map cycle file written by the console command `script`, named in `mapcyclefile` again after every map change; `nextlevel` would end the match with the first round | the server follows its own list, or goes on in LANPilot's order if its configuration leaves `mapcyclefile` alone |
| `STEERED` | CS:GO, CS2, Black Mesa, No More Room in Hell, Zombie Panic!, Codename CURE, Empires, IOSoccer, Jabroni Brawl, Pirates, Vikings and Knights II, SourceForts Classic, Zombie Master: Reborn, BrainBread 2, Action: Source, Insurgency, Day of Infamy | `nextlevel`, named again after every map change; on the last two with the game type and an empty `sv_playlist` | the server follows its own list |
| `STEERED` | Quake III Arena, Return to Castle Wolfenstein, Enemy Territory, ET: Legacy | `nextmap`, named again after every map change; `nextcampaign` while a campaign runs | the server follows its own list |
| `STEERED` | Battlefield 1942, Battlefield Vietnam | `admin.setNextLevel`, named again after every map change; the server cannot be asked for it, so the adapter remembers it until the console's connection ends, which every map change does | the server goes on in its own list behind the map it was told |
| `STEERED` | OpenRA | the adapter itself loads the map when a new lobby opens after a match, if LANPilot is the host | the server goes back to its first map |
| `MEMORY` | Medal of Honor | `sv_maplist`, and `nextmap` for the first one | until the server restarts |
| `MEMORY` | Quake II | `sv_maplist` | until the server restarts |
| `MEMORY` | Warfork | `g_maplist` with `g_maprotation 1` | until the next `map` command, which LANPilot follows up |
| `MEMORY` | Xonotic | `g_maplist` with `g_maplist_votable`, `g_maplist_shuffle` and `g_maplist_selectrandom` 0 | until the server restarts |
| `BY_HAND` | UT3, Chivalry | LANPilot reads the list and gives out the file | – |

TOXIKK, Unreal Tournament 4, ElDewrito and Quake Live have no fixed order (the players vote), on QuakeWorld a match ends on its map, Factorio, Minecraft and the survival games have no matches, Base Defense
does not change the map by the clock, Left 4 Dead and Garry's Mod change it by rules of their own, Dystopia
only follows its own file, as do Insurgency: Sandstorm and Operation: Harsh Doorstop, a scenario of Arma Reforger goes on until somebody loads another one, and Military Conflict: Vietnam does not tell which map comes next; the server page says so.

Another tool, for example a playbook, may change the list. LANPilot reads it on the same occasions
as bots and limits and when an operator opens the page, and compares (`rotation.standing()`):

| On the server | `MEMORY` | `FILE` |
|---|---|---|
| LANPilot's list | nothing to do | nothing to do |
| the list from before (`RETURNED`) | the server was restarted: set it again | ask |
| anything else (`DIFFERENT`) | ask | ask |

"Ask" means: nothing is sent, `server.rotation_differs` is audited once, and the page shows both
lists with the choice to set LANPilot's or to take over the server's. A `STEERED` server's own list
cannot be read, so a change of it goes unnoticed; the page says that. Trackmania mixes its own list
at every start if the match settings say so (`Rotation.shuffled`), so there the list from before is
recognised by its tracks, not by their order.

- After a map change by hand the rotation goes on behind that map; if the map is not in it, at the
  stored position.
- "Play next" is `set_rotation()` with another `first`; the match that runs goes on.
- "Let the server decide" gives the server its earlier list back, unless somebody has changed the
  list meanwhile.
- Nothing counts as set before it was read back.

### Chat

_State: implemented (step 7.9)._ `Actions.say()` reduces what an operator typed to one line of
printable text of at most `chat_max_length` characters and audits it. What could end the command
or start another one differs per engine, so each adapter makes the text harmless itself: Source
and CS2 read `;` as the next command and `//` as a comment, Quake 3 and Call of Duty show ASCII
only, UT3 and TOXIKK chain commands with `|`, in Trackmania `$` starts a formatting code, on Factorio
a line that starts with `/` is a command, in Minecraft's `say` `@a` stands for all players, Avorion and Project Zomboid group words with quotes, and ARK breaks letters outside ASCII. The contract test sends all of these.

### Map lists

Maps are stored per server in `server_maps` with a source marker:

- `protocol` – reported by the server (`maps *`, `GetChallengeList`, WebAdmin dropdown),
- `manual` – added by an administrator (games with `MANUAL_MAPS`).

Games that cannot list maps (`cod4`, `codwaw`) report the catalogue's stock maps
(`Catalog.keys()`) plus what their configuration names; these are stored as `protocol` rows.

The list is refreshed on demand and cached, so the searchable dropdown is instant. A map
change is only accepted for a map that is in this list.

**Maps added by hand** (implemented with step 3.2). On the "Maps of …" page
(`/admin/servers/{id}/maps`) an administrator enters a map key; `Actions.add_map()` (role
admin, audited as `server.add_map`) has the adapter confirm it with `look_up_map()` and
stores what the server answered (`maps.add_manual()`, source `manual`). A refresh of the
reported maps replaces only `protocol` rows and skips reported maps that exist as `manual`
rows, so an added map stays one entry, also once the server lists it. Removing an entry
(`server.remove_map`) only touches LANPilot's list, never the server's. `change_map()` must be
able to switch to every map `look_up_map()` returned.

## Protocols

_State: the ElDewrito transport and adapter are implemented and verified against a real
server without players (step 7.2). The Quake 3 transport and the `q3a`, `cod`, `coduo`, `cod2`, `cod4` and `codwaw` adapters
are implemented and
verified against real servers (step 7.1). GoldSrc RCON and the Counter-Strike 1.6 adapter are implemented and verified against
a real server (steps 2.1, 2.2). Source RCON and the CS:Source, CS:GO and CS2 adapters are
implemented and verified against real servers (step 2.3). GBXRemote and the TrackMania
Forever adapter are implemented and verified against a TMNF server (steps 3.1, 3.2). The rest
is planned (phases 3–4, 7). Player lists, kick, ban and the console (phase 5) are implemented
for all of them except player management on CS2; see the game documents for what was
measured._

| Protocol | Games | Implementation | State |
|---|---|---|---|
| Status query | all | `opengsq`; A2S_INFO: `core/transports/a2s.py` | A2S used by every GoldSrc and Source adapter (`games/valve/`, `games/counterstrike/`) |
| GoldSrc RCON (UDP) | Counter-Strike 1.6, Condition Zero, Half-Life DM, TFC, Day of Defeat, Opposing Force, Sven Co-op and eight more mods | `core/transports/goldsrc_rcon.py` | ✔ |
| Source RCON (TCP) | CS:Source, CS:GO, CS2, Day of Defeat: Source, HL2: Deathmatch, Team Fortress 2, Garry's Mod, Left 4 Dead 1 and 2, Insurgency, Day of Infamy, Black Mesa, HL Deathmatch: Source, No More Room in Hell, Zombie Panic! Source, Fistful of Frags, Team Fortress 2 Classified, Codename CURE, Dystopia, Empires, IOSoccer, Jabroni Brawl: Episode 3, Pirates, Vikings and Knights II, SourceForts Classic, Zombie Master: Reborn, BrainBread 2, Action: Source, Military Conflict: Vietnam, Factorio, Minecraft, ARK, Avorion, Conan Exiles, Project Zomboid, HumanitZ, Soulmask, Insurgency: Sandstorm, Operation: Harsh Doorstop, MORDHAU, Squad, Squad 44 | `core/transports/source_rcon.py` | ✔ |
| GBXRemote / XML-RPC (TCP 5000) | Trackmania | `core/transports/gbxremote.py`, encoding via `xmlrpc.client` | ✔ (TMNF measured) |
| UWeb WebAdmin (HTTP) | UT99, UT2004, UT3, Killing Floor 2 | `core/transports/uweb.py` (aiohttp, `html.parser`) | ✔ |
| Own RCon (TCP, binary) + A2S_INFO or LAN beacon | Chivalry: Medieval Warfare | `core/transports/chivalry.py`, `udk_beacon.py` | ✔ (with a simulated player) |
| Web interface (HTTP Digest, JSON) + A2S_INFO | Natural Selection 2, NS2: Combat | `core/transports/spark.py` (aiohttp), `a2s.py` | ✔ |
| Own remote console (TCP, binary) + GameSpy query (UDP) | Battlefield 1942, Battlefield Vietnam | `core/transports/refractor.py`, `opengsq` `GameSpy1` | ✔ (without players) |
| SA-MP query with RCON (UDP) | San Andreas Multiplayer, open.mp | `core/transports/samp.py` | ✔ (with bots) |
| Resource functions (HTTP Basic, JSON) + All-Seeing Eye query (UDP) | Multi Theft Auto: San Andreas | `core/transports/mta.py` (aiohttp), `opengsq` `ASE` | ✔ (without players) |
| Admin console (TCP) | Soldat | `core/transports/soldat.py` | ✔ (with bots) |
| External console (TCP) + information query (UDP) | Teeworlds 0.7 | `core/transports/teeworlds.py` | ✔ (with test clients) |
| game connection (TCP) + LAN beacon (UDP) | OpenRA | `core/transports/openra.py` | ✔ (with the real game) |
| GameSpy query (UDP) | UT99, UT2004 | `opengsq` `GameSpy1` | used by `ut99`, `ut2004` |
| Quake 3 RCON + getstatus (UDP) | Quake III Arena, Call of Duty 1, UO, 2, 4, World at War, Return to Castle Wolfenstein, Enemy Territory, ET: Legacy, Soldier of Fortune II, Medal of Honor | `core/transports/quake3.py` | ✔ |
| Quake II, QuakeWorld, Warfork and DarkPlaces RCON + status (UDP) | Quake II, QuakeWorld, Warfork, Xonotic | `core/transports/quake.py` | ✔ |
| ZeroMQ console (ZMTP 3.0, TCP) + A2S_INFO | Quake Live | `core/transports/zmtp.py`, `quakelive.py` | ✔ |
| Server list ping (TCP), GameSpy 4 query (UDP) | Minecraft: Java Edition | `core/transports/minecraft.py` | ✔ |
| LAN query (UDP) | Avorion | `core/transports/avorion.py` | ✔ |
| WebRcon (WebSocket, TCP) + A2S_INFO | Rust | `core/transports/webrcon.py` (aiohttp) | ✔ (without players) |
| REST API (HTTP) | Palworld | `core/transports/palworld.py` (aiohttp) | ✔ (without players) |
| BattlEye RCon (UDP) + A2S_INFO | Arma Reforger | `core/transports/battleye.py` | ✔ (without players) |
| Own console (TCP, JSON) | Pavlov VR | `core/transports/pavlov.py` | ✔ (without players) |
| Own RCON (TCP, binary) | The Isle: Evrima | `core/transports/theisle.py` | ✔ (without players) |
| Telnet console (TCP) + information port | 7 Days to Die | `core/transports/sevendays.py` | ✔ (without players) |
| HTTPS API (JSON) + UDP query | Satisfactory | `core/transports/satisfactory.py` (aiohttp) | ✔ (without players) |
| Source RCON + HTTP status | Eco | `source_rcon.py`, `core/transports/eco.py` (aiohttp) | ✔ (without players) |
| Service port (TCP, text) + A2S_RULES | The Front | `core/transports/thefront.py` | ✔ (without players) |
| Console socket (TCP, JSON, no login) | HYPERCHARGE: Unboxed | `core/transports/consolesocket.py` | ✔ (with bots) |
| Query (TCP, AES-GCM) | SCP: Secret Laboratory | `core/transports/scpsl.py` | ✔ (with dummies) |
| HTTP API + A2S | Project CARS | `core/transports/projectcars.py`, `a2s.py` | ✔ (without players) |
| game connection (UDP) | Luanti | `core/transports/luanti.py` | ✔ (with test clients) |
| game connection (TCP) | Vintage Story | `core/transports/vintagestory.py` | ✔ (with test clients) |
| game connection (UDP) | Necesse | `core/transports/necesse.py` | ✔ (with test clients) |
| RCON on the game port (TCP) + LAN announcement (UDP) | Colony Survival | `core/transports/colonysurvival.py` | ✔ (with test clients) |
| Java RMI (TCP) + A2S | Wurm Unlimited | `core/transports/javarmi.py`, `a2s.py` | ✔ (without players) |
| HTTP status + `dew-rcon` WebSocket (TCP) | ElDewrito | `core/transports/dewrito.py` (aiohttp) | ✔ (without players) |
| UE3 game connection + LAN beacon (UDP) | TOXIKK | `core/transports/ue3net.py`, `udk_beacon.py` | ✔ (without players on real clients) |
| UE4 game connection + beacon + LAN search (UDP) | Unreal Tournament 4 | `core/transports/ue4net.py`, `ue4lan.py` | ✔ (with test clients) |

**Layers.** A *transport* (`core/transports/`) speaks one protocol and knows nothing about
games; it turns protocol failures into the adapter errors. An *adapter* (`games/`) knows the
game's commands and parses their output. A *simulator* (`testing/`) reproduces the protocol
as a real server was observed to speak it, and the adapter's tests run against it. What was
observed is written down in `games/<game>.md` first.

**Patterns set by the first real adapter** (Counter-Strike 1.6, now `games/valve/goldsrc.py`), to be followed
by the next ones:

- Status comes from the password-less server query wherever the game has one, so a wrong
  remote-control password shows up as a control problem, not as "offline".
- A transport that was refused its password does not send it again: game servers ban
  addresses that keep trying.
- Everything that goes into a command is checked against a strict pattern in the adapter,
  directly before sending.
- Expensive or log-spamming extras (here: `stats`) are fetched at a slower pace than the
  status, inside `query()`, and never make the status fail.

**Source RCON** (`core/transports/source_rcon.py`). `opengsq` has a Source RCON client, but
it waits for a packet with the end marker's id, and CS2 puts that id on the command's output
too (all answers to packets that arrived together carry the last id), so it returns empty
text on CS2. The own transport sends the command and an empty end marker together and
collects every answer carrying either id until the empty answer with the marker's id that
follows at least one other answer; packets with other ids are skipped. Lines of the server
log, which CS:GO adds to every answer (the marker's included), are ignored for that check
and removed from the text. It keeps one TCP connection per adapter, logs in on first use,
opens a new connection after 60 s without a command and after any error; when a kept
connection turns out to be closed before any answer arrived (CS:GO closes them on every map
change), it sends the command once more on a new connection. It bounds packet size (64 KiB), answer size (1 MiB, every packet counted with its header), the packets one exchange reads (4096, skipped ones included) and command
length. Adapters hold the transport and release it in `close()`. Factorio answers every
command with exactly one packet and never answers an empty one, so with
`single_packet_answers=True` no end marker is sent and the first answer carrying the
command's id is the whole output. Minecraft closes the connection when two packets arrive together; with
`one_at_a_time=True` the command goes alone, and only if its first answer is full (4096 characters) an end marker of
an unknown type follows. Avorion and Project Zomboid call an empty command unknown; `mirrored_marker=True` uses an
empty RESPONSE_VALUE packet as the end marker, which they send back. Insurgency: Sandstorm and Operation: Harsh Doorstop answer in order but not to an
empty command; `marker_command` names a harmless one that marks the end. Conan Exiles gives every answer the id of the packet
before, which `previous_id=True` expects; HumanitZ gives ids of its own (`ignores_ids=True`). Squad and Squad 44 close the connection on a
wrong password without a word (`closes_when_refused=True`).

**WebRcon** (`core/transports/webrcon.py`). The password is the path of the address, and Rust bans an address after five
wrong ones. A refused password is therefore tried again only after ten minutes, and a middleware keeps aiohttp from
repeating the request the server hung up on. Commands get no end marker and unknown ones no answer, so `version` follows every command.

**The Isle, Pavlov VR, The Front, Arma Reforger** (`core/transports/theisle.py`, `pavlov.py`, `thefront.py`, `battleye.py`). What the four have in
common is that unknown commands get no answer, or that nothing marks the end of one, so a harmless second command follows wherever the protocol has no end
mark: The Isle's queue status, a made-up engine command on The Front, a made-up command on Reforger. The Front serves one connection at a time, so LANPilot closes
it after every command; the others are kept. Commands to Reforger are numbered and sent again until they are acknowledged, which is safe
because the server runs each number once.

**7 Days to Die** (`core/transports/sevendays.py`). Every connection to the console gets the server's log, so the first command switches that off. The end
of an answer is the error for a word LANPilot sends behind every command; it is random each time, so nobody in the game can write it. A connection that
turns out to be closed is opened again only if nothing of an answer had arrived.

**Satisfactory** (`core/transports/satisfactory.py`). The password becomes a token once, which is renewed on HTTP 401. Errors are read from the JSON, because they come with HTTP 200.
`LoadGame` answers only when the game has been loaded, so no answer within the time limit counts as accepted (`long=True`); `change_map()` and the restart save the running
game first and stop if that fails. The server's own certificate is not checked.

**Eco** (`games/survival/eco.py`). `SourceRcon` with `single_packet_answers`. The server closes the connection after a command whose answer is longer than its buffer, so the
console uses a new connection each time, on which nothing is sent twice. The restart is a maintenance at a time of day, which LANPilot takes from the clock in the server's HTTP answer.

**GBXRemote** (`core/transports/gbxremote.py`). One TCP connection per `GbxRemote`; on
connect it checks the greeting `GBXRemote 2` and calls `Authenticate`, unless it was created
without a login (Sunrise answers its status methods without one; TrackMania Forever answers
nothing without a login, so its status needs the password too). Calls carry handles from
`0x80000001`; frames with other handles (callbacks, abandoned calls) are skipped, at most 100
in a row. Answers are limited to 8 MB before `xmlrpc.client` parses them. Faults become
`GbxFaultError` (a `CommandRejectedError` with the server's text, cut to 200 printable
characters) and leave the connection usable; "Password incorrect." becomes an
`AuthenticationError` and stops further logins. `multicall()` batches calls through
`system.multicall`. A kept connection found closed before any answer is opened again and the
call repeated once, as for Source RCON.

**Trackmania, challenge generation** (`games/trackmania/common.py`). `ChallengeAdapter`
holds everything; `tmforever` (`forever.py`) and `tmsunrise` (`sunrise.py`) set
`status_needs_login` (Sunrise reads the status on a second connection without login, so a
wrong password does not look like "offline"), `soft_restart_method` (`RestartChallenge`,
`ChallengeRestart`), `check_method` (Forever only) and `image_lookup`. The map key is the
track's `FileName`; the display name has its formatting codes removed (`plain()`); `UId` and
environment go into `MapRef.extra`. A change is `ChooseNextChallenge` + `NextChallenge`
(which reorders the playlist; there is no other way), for a track added by hand preceded
by `InsertChallenge`; the soft restart `RestartChallenge`,
the hard restart a change to the current track. "Track unknown.", "Change in progress." and
"Permission denied." become operator messages. Players come from `GetPlayerList` (Forever
asks for struct version 1) with scores from `GetCurrentRanking`; kick and ban are `Kick` and
`Ban` by login (Forever passes the reason as the player's message, Sunrise takes none), and
"Login unknown." means the player has left. A ban lasts until the server restarts.

**UWeb** (`core/transports/uweb.py`). `UWebAdmin` sends every request with HTTP Basic
authentication (ISO-8859-1), never follows redirects, limits pages to 2 MB (and the parsers
to 50 000 elements, 20 000 table cells with `colspan` padding, tables nested 16 deep) and keeps the
session cookie (UT3 opens a day-long session for every request without it). 401 becomes an
`AuthenticationError` and stops further requests; adapters call `refuse()` when a WebAdmin
answers with its login form instead (UT3, Killing Floor 2). `parse()` turns a page into a `Page`: selects
(by name, else id) with their options, inputs, checked checkboxes and radio buttons,
definition lists (the text, and the `title` attribute, where Killing Floor 2 keeps the names), and tables (rows of cells with their text and inputs, a `colspan` cell
followed by empty cells so rows line up with the header). `table(page, *headers)` finds a
table by its header texts; `text_lines(html, element_id)` gives the text of a page or of one
element, with `<br>` as line breaks. Nothing of the page is ever executed or rendered.

**Unreal Tournament** (`games/unreal/`). Maps belong to game types: the map list holds every
installed map per game type the WebAdmin offers, with `game_type` = the game type's name and
`extra["game_class"]` = its class; layouts (`?LinkSetup=`) are the only URL options accepted
from a list. A change loads map and game type together; only the hard restart exists.
`WebAdminAdapter` (UT99, UT2004) reads the status from the GameSpy query and differs per game
in how it travels (`server_restart` form vs. `SwitchGameTypeAndMap`) and reloads; `ut3` reads
status, lists and changes through Epic's UT3 WebAdmin. After a map list was loaded, the
runtime polls once more at once, because adapters learn game type names from it.
Players: UT99 and UT2004 read the table on `current_players`, where each row has a kick and a
ban checkbox named after the player id, and remove a player by posting that page with the box
ticked; only boxes *before* the name cell are used, because UT99 does not escape names. UT3
lists everyone from the status page's scoreboard (with a bot flag) and the human players with
their key from `current/players`, where a kick or IP ban is a form post with that key. A kick
is checked against the page the server answers with. Console: UT99 and UT2004 post the
command to `current_console`; the answer lands in the WebAdmin's message log
(`current_console_log`), and the adapter returns the lines the log gained (`new_lines()`,
which copes with the log being a window over the last messages). UT3's `/console` answers on
the same page.
`Ue3WebAdmin` (`ue3admin.py`) holds what UT3 has in common with **Killing Floor 2**: the map list, the change with the
running options and mutators, removing players and the console. Killing Floor 2 only asks the game of a kicked player to
leave, so `kick_seconds` lets the check look at the player page again until the player is gone.

**Chivalry: Medieval Warfare** (`games/unreal/chivalry.py`). The RCon serves one connection at a time and greets every login with
the whole state, so `ChivalryRcon.session()` connects for every call, and tries again for three seconds if the place is taken. It
closes the connection for a wrong password, but also if it was busy for two seconds, so only the second refusal counts. The state has no
end mark (a pause ends it) and names the map the server started with, so the status comes from the Steam query or, in LAN mode, from
the LAN beacon; the adapter begins with the one that answered last. A change waits for the server's own announcement, a kick for the
message that the player has left. The map list is the rotation plus the catalogue.

**Natural Selection 2 and NS2: Combat** (`games/spark/`). `SparkWeb` opens a connection per request, because Combat closes each one without saying so, and turns the page
a loading server sends into `LoadingMapError`. Commands have no answer, so the adapter looks at the status: a change is done when loading begins, a kick when the
player is gone. The number of places comes from the Steam query, asked at most every 30 seconds, and is 0 for a hidden server. Settings are read from the map cycle, changed in
it and sent back whole, so mods and unknown fields stay. For Natural Selection 2 `read_rotation()` names the first map as the next one, as the server acts; after a map change that
is the wrong one, and the usual check sets the rotation again with the right map in front. `read_bots()` returns the mode `None` until LANPilot has set bots on the running map
(told by `uptime`), because with every map the server fills up by itself again.

**Battlefield 1942 and Battlefield Vietnam** (`games/battlefield/`). `BattlefieldAdapter` holds everything, the two games add names and how to tell them. `RefractorConsole` keeps its
connection open and counts the connections: the server closes them all when it loads a map, so another number means that the map named with `admin.setNextLevel` has
been used up. It looks at the server's key before it sends the login and asks for another one if the server would misread the password. A map is a
name, a game type and a mod; the keys of maps from mods that do not come with the game carry the mod in front. The server ignores maps it does not have, so a
map has to be in its own list or in `maps.py`, the stock maps with their game types, and `change_map()` waits until the status says that the round is over. The status has titles instead of names; for Battlefield Vietnam the catalogue translates them.

**San Andreas Multiplayer, open.mp and Multi Theft Auto** (`games/sanandreas/`). Two adapters without a common base. `SampServer` sends a `p` packet behind every RCON command: the servers send one packet per printed line, nothing for
commands that print nothing, and no end mark. Only that packet is repeated when the answer is missing, never the command. Game modes are the maps. The status has the title of the running mode, not its file, so the adapter finds the file by the titles
in the catalogue and learns further ones after `change_map()`, in memory only. SA-MP falls silent if the mode exists, which `change_map()` waits for; open.mp gives no sign. `MtaWeb` keeps one connection
open, because the server blocks addresses that open twenty in ten seconds. Functions that only read are called again if the server has closed it meanwhile, others are not. Text for the chat goes into Lua code with every byte written as a number.

**Soldat and Teeworlds** (`games/soldat.py`, `games/teeworlds.py`). Their consoles send every connection all that is printed on the server, and mark no end of an answer. `TextConsole` therefore closes a
connection after half a minute without a command, and each protocol has a mark of its own: behind a command Soldat is asked for its binary status (`REFRESHX`), Teeworlds to repeat a random word (`echo`). So every command on Soldat also
brings the state behind it. Neither server lists its maps; the adapters know those of the release. Soldat makes spectators of its bots when the game type changes, which `read_bots()` shows as missing bots, so that LANPilot sets them again. Its time
limit counts from the next map on; the adapter sees by the time left that another match has begun. Teeworlds loads a map between two reads from the network, so the answer to the next command tells whether it worked.

**OpenRA** (`core/transports/openra.py`, `games/openra.py`). The first client in the lobby is its host, so the adapter is a client that stays. `Visit` is one stay: it reads all the time, answers pings, keeps the description of the lobby (`Lobby`) and finds the end of an
answer with a command the server does not know. Packets with a frame other than 0 come from other clients unchecked and are dropped. `Host` keeps LANPilot's place with a task of its own, which also works between two polls: it says that LANPilot lacks the map, so that the server removes it before a match
instead of waiting for it in every frame; it starts the match when everybody is ready and hands the bots to a player; afterwards it tries every second to be the first in the new lobby and gives it map, options and bots of the last one. Meanwhile `look()` asks the beacon, from 25 ports if several
servers share it. The rotation is `STEERED`; the adapter keeps the next map until a lobby opens. Bots that do not fit on a map are `pending`. Some malformed commands end the server, so `console()` has a list of commands with a pattern for each. Removed by another host, LANPilot stays away for ten minutes.

**HYPERCHARGE: Unboxed** (`core/transports/consolesocket.py`, `games/unreal4/hypercharge.py`). The server takes whatever has arrived when a frame begins for one command, and its answers have no end and go to every connection. So
`ConsoleSocket` sends nothing before the last answer is there, marks the end with a question about a made-up class, and takes a value only from a line that names the property it asked for. It opens a connection for each
call of the adapter. There is no status command; the adapter reads the properties of the game's objects, whose path also names the map. Options of a map stay when the next one is loaded, so the way from team deathmatch
back to deathmatch is `open`, which the adapter uses only while nobody is connected.

**SCP: Secret Laboratory** (`core/transports/scpsl.py`, `games/scpsl.py`). `ScpslConsole` takes from `TextConsole` how a connection is kept, but closes it after seven seconds, before the server does. Messages are sealed with the
hash of the password and carry the server's own clock, which the greeting tells, so the two machines need not agree. The questions of a status are sent together, because an empty server works once per second, and `help` on a
random word marks the end. An answer counts for a question only if it begins with the command's name. After a restart command one answer is enough.

**Project CARS** (`core/transports/projectcars.py`, `games/projectcars.py`). The server holds the settings of the next session, and a session exists only while people are there. The API takes every value with "ok" and cannot read the next
settings back, so the adapter looks into the rules of the Steam query. A change goes to the next session, and to the running one only in the lobby. A refused password is remembered only from the status, because other calls also fail for
a user without admin rights.

**Wurm Unlimited** (`core/transports/javarmi.py`, `games/survival/wurm.py`). The server offers Java methods to other programs. `javarmi` writes a call and reads the answer without Java: `JavaReader` takes the serialized stream apart
into numbers, texts, maps and fields, with limits for depth and size, and never makes an object of a class the server names. The registry tells the port and number of the interface; its host is ignored, so the password
only goes to the address the operator has entered. After any error the adapter asks the registry again, because a server that was started again has another number.

**Necesse** (`core/transports/necesse.py`, `games/survival/necesse.py`). There is no remote console, so the adapter joins the game with the number of `-owner`, runs its commands in the chat and leaves, all within a fraction of a second. The
status needs no visit, and the two never overlap, because a visitor counts as a player. The number is the password, and the server tells it to others while LANPilot is there; hence the short visits, and its removal from every answer. Before the
first command a harmless one shows that chat still has the packet number LANPilot knows, which changes with the game's versions. A command is sent once; only the mark behind it is repeated.

**Luanti** (`core/transports/luanti.py`, `games/survival/luanti.py`). Here, too, the adapter joins the game and types into the chat, but it stays, because the server announces every visit to all players. `Link` is one connection: it numbers,
repeats, acknowledges and puts together, and throws away unread what LANPilot has no use for, above all the descriptions of all blocks. `LuantiServer` keeps the visit: it joins when it is needed first, and again only when the connection has
ended or the server is silent; a server that is merely busy still acknowledges packets, and is not left. The server takes a name only once, so a second adapter with the same address, name and password (the connection test of a server that is being watched) shares the visit. The password is proven with SRP and never sent. A command stands between two marks, which the server answers without counting them as chat
lines; a line beyond the server's limit is not executed and therefore sent again. There is no ban: the game bans addresses and would throw out LANPilot if it has the same one.

**Vintage Story** (`core/transports/vintagestory.py`, `games/survival/vintagestory.py`). The adapter joins as on Luanti and shares a visit in the same way, but stops before it asks for the world: the server then carries out its commands, sends
next to nothing and tells nobody. `_Visit` is one connection and reads all the time, above all to answer pings; packets above 1 MB are skipped, and what a compressed one says about its size is not believed. The server's refusal names the version it wants,
with which the adapter tries again. A UID that is still connected ends the old connection and the new one, so the adapter then comes a third time. Commands are carried out in order, and a line to a group that does not exist marks where an answer ends;
only the console waits longer, for commands that first ask the game's account server. The UID is the password: it is removed from every answer and every error.

**Colony Survival** (`core/transports/colonysurvival.py`, `games/survival/colonysurvival.py`). The server cannot be asked for its status; it announces itself in the LAN every half second, so the adapter listens on UDP 27101
(shared, for up to 1.3 seconds) and otherwise counts the players over RCON. RCON is `TextConsole` with binary packets: answers have no end and the server's log comes in between, so a random word in a harmless command marks the end.
Chat and commands are the same request, therefore `say()` never lets a message begin with `/`, and a ban is only sent for names that stand for one person.

**GoldSrc and Source games** (`games/valve/`, step 7.5). The engine code that came with
Counter-Strike is shared by every game on these engines. `GoldSrcAdapter`
(`goldsrc.py`) and `SourceAdapter` (`source.py`) hold everything (`GoldSrcEngine`, its base class, all but
limits and map rotation, for games without matches; `SourceEngine` is the same for Source, and its base `SourceBase`
leaves out what needs an answer from the console); a game is a subclass that
sets `id`, `name`, `family`, `image_lookup` and its round restart (`soft_restart_command`,
with `Capability.RESTART_SOFT`; `None` and no capability for Half-Life, TFC and Opposing
Force, which have none). `halflife.py` holds `hldm`, `tfc`, `dod`, `opfor` and `czero`, `goldsrcmods.py` `ricochet`, `dmc`,
`svencoop`, `ns`, `ts`, `ahl`, `brainbread`, `bdef` and `vs`, `won.py` `cs15` and `hlwon` (the server from before
Steam, with another status query, `status_query`, and another form of `kick`),
`sourcegames.py` `dods`, `hl2dm`, `tf2`, `hldms` and `blackmesa`, `sourcemods.py` `nmrih`, `zps`, `fof`, `tf2c`, `cure`,
`dystopia`, `empires`, `iosoccer`, `pvkii`, `sfclassic`, `zmr`, `brainbread2` and `actionsource`, `jabroni.py` `jbep3`,
`conflictvietnam.py` `mcv`, `games/counterstrike/` the four Counter-Strike
games. The LAN scan classifies A2S answers by app id (GoldSrc also by folder; free mods answer with Half-Life's app id; an answer without app id and with network
protocol 46 or less comes from before Steam) in `common.classify()`, one broadcast for all of them with two queries per
port, A2S_INFO and the older `details`; see [games/valve.md](games/valve.md).

Games that load a map *with* a game type (`insurgency`, `doi`, `l4d`, `l4d2`, `jbep3`, `mcv`) are `GameTypesInStatus`: a table of the
game types and their maps, the running one read from the status answer, and per game the way to
load it. `gmod` asks the server for its game modes instead.

**Counter-Strike on Source** (`games/counterstrike/source.py`). `SourceAdapter` holds
everything; `css`, `csgo` and `cs2` are small subclasses that set `id`, `name`,
capabilities (`LOAD_STATS` only for Source 1, CS2 prints nothing for `stats`) and the
`maps *` format (`PENDING:   (fs) <name>` on Source 1, bare names on CS2). CS2 adds workshop maps from `ds_workshop_listmaps` as `MapRef`s with
`extra = {"workshop": "1"}` (they win over the same name from `maps *`); `change_map()` sends
`ds_workshop_changelevel` for them. A change that CS2 refuses because it is still loading
a map raises `CommandRejectedError`. A hard
restart is `changelevel` to the current map, because `restart` is a cheat command on CS2.
`games/valve/common.py` holds what all GoldSrc and Source adapters share, among it
`RconPlayerControl`: players from `status` (`parse_status()` per engine), kick
by user id (`kick #<id>` on GoldSrc, `kickid <id>` on Source), ban by IP address (`addip 0
<ip>`, the kick, `writeip`) because LAN servers give every player the same Steam ID. A kick
message is reduced to letters, digits and a few punctuation marks (`safe_message()`) before it
becomes part of the command; user ids must be ASCII digits. `css` and `csgo` mix it in
(`Source1PlayerControl`), as do `dods`, `hl2dm`, `tf2`, `hldms`, `tf2c`, `fof`, `iosoccer` and `pvkii`; Black Mesa, Garry's Mod, Insurgency, Left 4 Dead,
Codename CURE, Dystopia, Empires, `jbep3`, `sfclassic`, `zmr`, `brainbread2` and `actionsource` have no `script` command, No More Room in Hell does not show its output; they take
`Source1Players`, without teams and scores (Garry's Mod asks in Lua). Zombie Panic! hides `status`, so its players
come from `users`, without a ban; `cs2` does not, its `status`
format is unmeasured. All of them have the console: the command goes to RCON as it is.

Bots: `RconBots` (`games/valve/common.py`) is mixed into `css`, `csgo`, `cs2`, `tf2`, `tf2c`, `jbep3` and `czero`,
which differ in the prefix of the variables, the command that removes the bots and whether there
is a quota mode. CS 1.6 has no bots: its server registers none of the variables. On CS:GO and CS2
the game changes the difficulty of single bots after every round (`sv_auto_adjust_bot_difficulty`);
setting a difficulty switches that off, and while it is on `read_bots()` returns no level.

Game modes: `GameModes` (`csgo`, `cs2`) reads `game_type` and `game_mode` over RCON when another
map runs and once a minute, because the status query does not tell them, and sets them before
`changelevel`; the server needs no restart for it. `modes.py` lists the modes with their stock maps;
other maps (workshop) go with every mode.

**Quake 3 engine family** (`core/transports/quake3.py`, `games/quake3/`). The transport
sends `getstatus` (one datagram, info string and player lines, parsed by its own bounded
parser) and RCON as `rcon "<password>" <command>` on the game port; output is the `print`
packets that arrive until 300 ms pass without one. It refuses passwords with spaces or
quotes and commands with line breaks, never sends a refused password again, and keeps a
minimum interval between commands (Quake 3, CoD 1, UO, CoD 2 and WaW drop RCON packets less
than 500 ms apart; the adapters use 700 ms, CoD4X needs none). `Quake3FamilyAdapter` holds
everything; `q3a`, `cod`, `coduo`, `cod2`, `cod4` and `codwaw` set `game_types` (`g_gametype` code → name), the restart commands
(`None` = load the current map again), whether the kick takes a reason, and
`_reported_maps()`: `dir maps bsp` (Quake 3), `dir maps/mp bsp` (CoD 1, UO), `dir maps/mp
d3dbsp` (CoD 2), the catalogue's
stock maps plus the maps of `sv_mapRotation` (CoD4 and WaW, which cannot list maps). The map list
holds every map once per game type with `extra["gametype"]` = the code, as the Unreal
adapters do; a change sends `g_gametype <code>` and `map <name>` and sets the previous game
type back if the map is missing. Map changes and restarts wait up to 15 s for the first
answer (the level loads before the server answers); afterwards the status is read, and a
different game type (the map is not made for the requested one) is reported as an error. Players come from `status`, whose header says how many
fields stand before and after the name; the player id is the slot, and kick and ban read
`status` again and act only if the slot still holds a player of that name. `IpBanAdapter`
(Quake 3) bans with `addip <ip>` and a kick; Call of Duty bans by player id, which LAN
players may share, so it has no ban. The LAN scan broadcasts `getstatus` to 20100–20103, 27960–27963 and
28960–28963 (with Medal of Honor's direction byte also to 12203–12206) once for all adapters (`find_servers()`, shared like the Counter-Strike
one) and sorts the answers by `gamename` and `version`.

`Pace` in the transport decides when the next packet may go out: a pause between two (`rcon_burst` 1) or, for the
engines that descend from ioquake3 (`rtcw`, `etlegacy`), several at once and then one per interval; there it also
counts status queries. `direction_byte` is Medal of Honor's additional byte. `NextMapRotation` (`q3a`, `rtcw`, `et`,
`etlegacy`) names the next map in `nextmap`. `map_game_types` lists the stock maps that are not made for every game type;
`_fits()` keeps such pairs out of the map list. `variable_patterns` splits a variable list that is too long to arrive
(`sof2`). `WolfensteinAdapter` keeps the time limit against the ones of the maps, `EnemyTerritoryAdapter` starts campaigns
with one `vstr`, and `ETLegacyAdapter` notes the bots it has set in a variable on the server, because Omni-bot answers
nothing.

**Relatives of Quake 3** (`core/transports/quake.py`, `games/quake/`). `Quake3Rcon` leaves its subclasses how a command is
packed (`_packet()`, `_transmit()`) and which part of an answer is text (`_parts()`): `QuakeWorldRcon` hashes the password with the time
and tries again when the server may only have been asked too fast, `DarkPlacesRcon` signs every command for a challenge on one
socket (`Conversation`), `WarforkRcon` drops the line with the sender. MD4 is in the module because OpenSSL no longer has it.
`QuakeAdapter` brings each status answer into Quake 3's keys (`renamed()`), so that `Quake3FamilyAdapter` does the rest; `rcon_class`,
`_choose_game_type()`, `variable_line` and `player_number` are its hooks for them. Xonotic takes kept limits through `keep_limits()`, because
its overrides count for every game type.

`QuakeLiveRcon` speaks ZeroMQ through `DealerSocket`, a client for just the part of ZMTP the server needs, so there is no
dependency on a ZeroMQ library. All adapters of one server share one connection (`_Console`), which is closed with the last of them, because the server
hangs after two clients were there at the same time. It cuts its answer out of the console's
stream with a marker. A command the server has taken is never sent twice.

**ElDewrito** (`core/transports/dewrito.py`, `games/eldewrito.py`). `get_info()` reads the
status server's JSON (`GET /`, at most 256 KB, optionally with the join password as HTTP Basic
`dorito:<password>`, without which a server that has one leaves out its players). `DewRcon`
opens a WebSocket with the subprotocol `dew-rcon`, sends the password as the first frame and
expects `accept` (`deny` is an `AuthenticationError` and stops further logins); then each
command is one frame and its answer the next frame (at most 1 MB). It keeps the connection,
opens a new one after 60 s without a command and once more when a kept one turns out to be
closed. Answers carry no request id, so the server must not push chat or console output
(`Server.SendChatToRconClients`, `Server.RconConsoleOutputEnabled`, both off by default). The
adapter lists every map of `Game.ListMaps` once per built-in game variant (the names are
case-sensitive and cannot be listed, so they are a fixed tuple) with `extra["gametype"]`; a
change goes to the lobby (`Game.Stop`, then `Game.Info` until it shows `mainmenu`), sends
`Game.GameType` and `Game.Map` with quoted, pattern-checked names, and `Game.Start` only when
`Server.ListPlayers` lists somebody, because a start without players resets the lobby to the
default map. The hard restart is the same without loading; there is no soft restart. Players
come from `Server.ListPlayers` (slot, name, UID, address; parsed from both ends because names
may contain quotes) with score and team from the status server, matched by UID unless several
players share it; kick and ban use the slot (`Server.KickIndex`, `Server.KickBanIndex`) after
checking that it still holds a player of that name, not the UID, which copied game folders
share. The console replaces the RCON password in answers (`help` prints it). The LAN scan
sends the server browser's query (opengsq's `ElDewrito.BROADCAST_QUERY`) to UDP 11774, keeps
answers of at least 121 bytes that start with `01 blam` (servers send 160; the query itself
comes back from LANPilot's own host), and reads the status server on the answering port
plus one.

**UE3 game connection** (`core/transports/ue3net.py`). For games whose administrators have to
join the game: LANPilot is a spectator that never plays. `Ue3Connection` does the handshake for a
`Dialect` (game id, engine versions, the text that answers the challenge), confirms every
package, acknowledges and repeats, and hands the data of replicated objects to a
`ChannelListener`; `call()` sends a function call, `wait_for()` processes what arrives until a
condition holds. `BitReader`/`BitWriter`, `read_value()`, `read_fields()` and `write_call()`
translate values by *kind* and by `NetClass`, a class's list of fields in the order of their
numbers. Bounds: datagrams of 2 KB, 4096 packages, 1024 bunches kept while an earlier one is
missing, strings checked against the data that is there; what cannot be read is dropped alone,
and more than 50 such cases end the connection. At most 100 bunches are sent past an
unacknowledged one, because the engine keeps 128. A datagram of another sender does not reach
the connected socket, and one without the session id is dropped.

**UDK beacon** (`core/transports/udk_beacon.py`). `query_beacon()` asks one server for its
status and picks the answer by nonce and game port. It listens on 255.255.255.255:14001, where
the servers answer, first asks the host, and asks the network segment only if that did not
bring the right server (several servers on one machine).

**Unreal Tournament 4** (`games/ut4/`, `core/transports/ue4net.py`, `ue4lan.py`). `Ue4Connection` is a subclass of `Ue3Connection`, which keeps the order of sending, repetition and timers; the handshake, the headers, bunches in parts and the names of objects are
its own. Unlike in Unreal Engine 3, calls carry their length and objects the name of what they were made from, so there is no table of all fields, only the numbers of the functions and properties LANPilot uses, for the one version there is. `query()` asks the
beacon (a small connection of its own) and the LAN search at the same time; the latter may fail. Everything else is a visit as a spectator, as on TOXIKK. The game type comes from the visits, because the LAN search can be a minute behind. A visit also tells the state
of the match: for 33 seconds after a match `change_map()` and `restart()` refuse, because the server would crash (`_let_it_report()`). `has_map()` asks for a map by making it the next one; `look_up_map()` puts the running one back afterwards. The maps are a list in
`maps.py`. Names are all a player has, so `_can_kick()` refuses those that would hit others.

**TOXIKK** (`games/toxikk/`). `query()` uses the beacon only. Everything else needs a `Session`,
one visit to the server: it recognises the own controller, the player entries, the teams and the
own map vote by the numbers of their classes, and refuses servers whose packages are not the ones
`netfields.py` was made from. The adapter opens a session when it needs one, logs in only for
commands, and leaves after 20 idle seconds. A missing map ends a TOXIKK server, so `change_map()`
looks every map up in the server's current map vote (`Session.map_list()`) before it sends the
name; afterwards it waits for the beacon to name the new map, at most 11 s because an action may
take 15. The kick works around the server's search by name before number (`_kick_target()`) and is
checked against the player list. Console commands return no output (the game discards it);
commands that end the server, load maps or run other commands are refused in every part of a `|`
chain. There is no ban: it would block an address LANPilot cannot see. The beacon tells how many
bots play and their difficulty, but not up to how many players the server fills, and an empty
server brings its bots in only bit by bit after a map was loaded; the adapter therefore remembers
what it set until the server loads another level (`_bots_hold`).

Research results for the games not yet implemented, including what is unverified, are in
[research/remote-control-protocols.md](research/remote-control-protocols.md).

## LAN scan

_State: implemented (phase 6) in `core/discovery.py`, `core/scan.py`,
`web/routes_admin_scan.py` and the adapters' `discover()`._

**Discovery** is a classmethod of an adapter with `DISCOVER`: given the configured networks
and how long to wait for broadcast answers, it finds servers of its game without a password
and returns `DiscoveredServer`s. `core/discovery.py` holds what does not depend on a game:
`broadcast()` sends datagrams to the directed broadcast address of every network (a /32
network is its own address, which the tests use with 127.0.0.1) from one socket, optionally
bound to a fixed and shared source port, and keeps at most 1024 answers, eight per host, only
from addresses inside the networks; `gather_found()` runs follow-up queries, 32 at a time and
five seconds each, and drops failures; `clean_text()` reduces
server-supplied names to 64 printable characters. Packets and parsers come from opengsq.

| Adapters | How they are found |
|---|---|
| `cs16`, `css`, `csgo`, `cs2` and the other Valve games; `cs15`, `hlwon` by `details`, whose answer already is the info | A2S_INFO broadcast, then `Source.get_info()` per answering address; `classify()` picks the game; one shared broadcast per scan (`find_servers()` joins concurrent calls) |
| `tmforever` | UDP session query (`TmForever`, Forever's checksum key) to 2350–2353, then the TCP info on the announced port |
| `tmsunrise` | the same per game id of Original, Sunrise and Nations ESWC, with Sunrise's key |
| `ut99` | `REPORTQUERY` to 8777–8786, then GameSpy on the announced query port |
| `ut2004` | LAN query to 10777, then the Unreal 2 details; GameSpy port = game port + 10 |
| `ut3` | UDK LAN beacon from UDP 14001 (`SO_REUSEADDR`) |
| `q3a`, `cod`, `coduo`, `cod2`, `cod4`, `codwaw` | `getstatus` broadcast to 27960–27963 and 28960–28963; `gamename`/`version` pick the game; one shared broadcast per scan |
| `eldewrito` | the server browser's `blam` query to UDP 11774, then the status server (HTTP) on the answering port + 1, which pre-fills the status port |
| `toxikk` | the same beacon as `ut3` with TOXIKK's game id; the answer names the game port |
| `ut4` | LAN search of Unreal Engine 4 on UDP 14808, answers by broadcast; the class of the game type tells whether it is this game, a setting the beacon's port |
| `kf2` | A2S_INFO to UDP 27015 and 27016, told by the folder; the WebAdmin's port stays open |
| `chivalry` | A2S_INFO to UDP 27015, 27016 and 7779, told by the folder, and the beacon of `ut3` in version 7; both name the game port |
| `ns2`, `ns2combat` | A2S_INFO to UDP 27016 to 27021, told by the folder; fills in the query port, the port of the web interface stays open |
| `bf1942`, `bfvietnam` | the GameSpy query to UDP 23000 to 23009; `gamename` or `nva_team_ratio` tells the game; fills in the query port, the port of the console stays open |
| `samp` | the game's own query to UDP 7777 to 7784 |
| `teeworlds` | the game's request for a token to UDP 8303 to 8310; the port of the console has to be entered |
| `mta` | the question of the game's client to UDP 34219, whose answer names the query port, and the short status to UDP 22126; that one fills in the HTTP port |
| `minecraft` | the GameSpy 4 handshake to UDP 25565–25569, then the full status from each server that answered; needs `enable-query=true` |
| `avorion` | the question of the game's LAN browser to UDP 27003; the answer has everything |
| `zomboid`, `rust`, `ark`, `soulmask`, `mordhau`, `sandstorm`, `harshdoorstop`, `squad44` | A2S_INFO to UDP 16261, 28015–28017, 27015 (three games), 27131, 27005 and 10037, told by the game folder |
| `conan` | A2S_INFO to UDP 27015; the folder is empty, so the title tells |
| `satisfactory` | the game's query to UDP 7777 |
| `sevendays` | the game's own search, an empty datagram to UDP 11000, then the information port; the telnet port stays open |
| `thefront` | A2S_INFO to UDP 27015, told by the folder, then A2S_RULES for the name |
| `reforger` | A2S_INFO to UDP 17777; the folder is empty, so the scenario's or the game's title tells |
| `factorio` | listens on UDP 34196 (`SO_REUSEADDR`) for at least 2.5 s for the servers' announcements, then the one-byte info request to each announced game port |

**Scanner** (`core/scan.py`, `app.state.scanner`). `Scanner.run()` calls every registered
adapter with `DISCOVER` (not the demo) concurrently, each with a limit of `timeout_seconds` +
15 s; one that fails or runs out of time is listed in `failed` and never fails the scan. Finds
are kept only if they name the adapter that reported them and lie inside the networks, are
deduplicated by adapter, host and port, capped at 512, sorted by game and address, and marked
`configured` when a server of that game with that host exists. One scan runs at a time;
another request gets `ScanBusyError`. Nothing is stored and nothing runs in the background.

**Page** (`/admin/scan`, administrators): the networks and the games a scan can find, a
button (`POST`, CSRF-protected, audited as `scan.run` with networks and counts) that runs the
scan while the request waits, and the result table. "Add" links to
`/admin/servers/new?adapter=…&name=…&c_host=…&c_port=…&c_<field>=…`; `new_server()` takes
only text, number and select fields of the schema from the query string (printable, at most
253 characters), never password fields, and the form is validated as usual on submit.
`lanpilot scan [--network CIDR]` prints the same result.

## Configuration and reverse proxy

_State: loading and validation implemented (step 1.1, `config.py`); trusted proxies are
passed to Uvicorn by `lanpilot serve`; the host, origin and cookie behaviour below since
step 1.2._

Precedence, lowest to highest: built-in defaults, the TOML file, environment variables
`LANPILOT_<SECTION>__<KEY>` (`LANPILOT_<KEY>` for top-level settings). The file is taken from
`--config`, else `$LANPILOT_CONFIG`, else `/etc/lanpilot/lanpilot.toml` if it exists; without
a file the environment alone must be sufficient. Empty environment values are ignored. Unknown
keys are rejected, and error messages never echo the offending value because it may be a
secret. The loader is a small function on top of Pydantic models; `pydantic-settings` is
deliberately not used, so list values can be plain comma-separated strings.

Top-level settings:

| Key | Meaning | Default |
|---|---|---|
| `data_dir` | directory for the SQLite database and the image cache | `/var/lib/lanpilot` |
| `secret_key` | key for encrypting server credentials: 32 random bytes, URL-safe base64 | unset |
| `secret_key_file` | file containing that key; must not be readable by group or others | unset |
| `log_level` | `debug`, `info`, `warning` or `error` | `info` |
| `auto_migrate` | upgrade the database schema when `lanpilot serve` starts | `true` |
| `enable_demo_adapter` | offer the simulated demo server | `false` |
| `enable_console` | let administrators send raw console commands | `false` |
| `default_language` | language when neither the user nor the browser picks one | `en` |

Exactly one of `secret_key` and `secret_key_file` must be set; `lanpilot serve` refuses to
start otherwise, before it touches the database.

Section `[server]`:

| Key | Meaning | Default |
|---|---|---|
| `bind`, `port` | address and port of the Uvicorn process | `127.0.0.1`, `9030` |
| `public_url` | address under which users reach LANPilot | required |
| `allowed_hosts` | additional accepted host names or IPs; wildcards are rejected | empty |
| `trusted_proxies` | IPs/networks whose `X-Forwarded-*` headers are honoured | `127.0.0.1` |

`public_url` is normalised (lower-case host, no trailing slash) and must not contain
credentials, a query or a fragment. `ServerSettings` derives from it: `public_origin`
(compared with the `Origin` header), `public_host` (compared with the `Host` header),
`is_https`, and `root_path` — a path in `public_url` such as `https://host/pilot` is the
sub-path LANPilot is served from, so there is no separate `root_path` setting.

Section `[polling]`:

| Key | Meaning | Default |
|---|---|---|
| `interval_seconds` | how often each server is asked for its status | `10` |
| `timeout_seconds` | how long LANPilot waits for an answer | `8` |

Section `[images]` (step 2.4): `online` (`true`), `sources` (comma list of
`steam_workshop`, `gamebanana`, `gametracker`, `tmx`, `unreal_archive`, `liandri`, in the order they are
asked, all by default; unknown names are rejected), `retry_days` (`7`). See "Map images".

Section `[scan]` (phase 6): `networks` (comma list of IPv4 networks,
normalised to the network address; empty, the default, offers no scan) and
`timeout_seconds` (`2`, between 0.5 and 10). See "LAN scan".

Section `[auth]`:

| Key | Meaning | Default |
|---|---|---|
| `session_idle_minutes` | a session ends after this much inactivity | `720` |
| `session_lifetime_hours` | a session ends this long after login, whatever happens | `168` |

Derived behaviour (implemented in `web/middleware.py` and `auth/sessions.py`):

- **Host check** – requests whose `Host` header names neither `public_host` nor an
  `allowed_hosts` entry (ports are ignored) are rejected with 400 and logged (protection
  against host header attacks and DNS rebinding). `/healthz` is exempt so local monitoring
  can call it by IP address.
- **Origin check** – every request with a method other than GET/HEAD/OPTIONS must carry an
  `Origin` (or, if absent, `Referer`) whose authority equals that of `public_url` or the
  request's own `Host` header; the latter covers access through `allowed_hosts`. Otherwise
  403. This protects the login form too, before any session exists.
- **Cookies** – `__Host-lanpilot_session` with `Secure` when `public_url` is `https://`
  (`__Secure-…` with `Path=<root_path>` under a sub-path). With `http://` (LAN without TLS)
  the cookie is `lanpilot_session` without `Secure`, with a warning at start-up and a banner
  on every page. Always `HttpOnly` and `SameSite=Lax`.
- **Redirects and links** are relative paths prefixed with `root_path`; nothing is built from
  the incoming `Host` header.
- **Client IP** for login throttling and the audit log is taken from `X-Forwarded-For` only
  when the request comes from a `trusted_proxies` entry.
- **Live updates** – SSE responses carry `X-Accel-Buffering: no`, so Nginx streams them
  without a dedicated `location` block. Other proxies need response buffering disabled for the
  events path; the reverse proxy documentation (step 1.9) lists the settings.

## Data model

_State: all tables below are implemented (migrations 0001–0011)._

| Table | Content |
|---|---|
| `users` | username (lower-case, unique), Argon2id hash, role, active flag, last login, chosen language (NULL: the browser's) |
| `sessions` | SHA-256 of the session token, user, CSRF token, created/last seen/expires, client IP and user agent |
| `servers` | name (unique), adapter id, host, port, `settings` (JSON of the other non-secret connection values), `credentials` (encrypted secrets or NULL), `enabled`, `bots` (JSON: the count, mode and level of bots LANPilot keeps in place; NULL: the server decides), `limits` (JSON: the limits LANPilot keeps in place, by game type; NULL: the server decides), `rotation` (JSON: the order of the maps LANPilot keeps, by game type; NULL: the server decides) |
| `server_maps` | server (cascade delete), `key`, `name`, `game_type` ("" if none), `source`, `extra` (JSON: track UId, workshop id); unique per server, key and game type |
| `map_images` | `game` (adapter id), `map_key` (lower-case; unique together), `filename` (random, unique), `provider` (`upload` or a source id), `source_url`, `width`, `height` |
| `map_image_misses` | `game`, `map_key` (unique together), `reason` (`not_found`, `removed`), `checked_at` |
| `audit_log` | time, actor id and copied actor name, action, target type and id, detail (JSON), client IP, success flag |
| `app_settings` | key/value settings changed at runtime |

Live server status is held in memory only.

Conventions: datetimes are timezone-aware in Python and stored as naive UTC (`UTCDateTime`);
naive values are rejected. Constraints are named through the metadata naming convention.
Connections set `journal_mode=WAL`, `foreign_keys=ON`, `busy_timeout=5000`.

### Migrations

Alembic migrations live in `src/lanpilot/db/migrations/versions/` and ship inside the wheel,
so an installed LANPilot upgrades its own database. `lanpilot serve` upgrades on start unless
`auto_migrate` is off, in which case it refuses to start with an outdated schema.
`migrate.upgrade()` first copies an existing database to
`lanpilot.db.backup-<timestamp>-<revision>` (mode 600) using SQLite's backup API. The database
file is mode 600, the data directory mode 700; the newest five backups are kept. A test
compares the models with the migrated schema, so a model change without a migration fails
CI. `tests/test_migrations.py` brings a database up one revision at a time and writes data
in the schema of each revision (`DATA`, one entry per migration, which a test enforces);
after the upgrade the data must be there, a stored password must decrypt, a session opened
before must still be valid and the pages must work. Every revision is also upgraded from in
one step, the way an installation that stopped there would be. For development, `alembic.ini` in the
repository root lets `alembic revision --autogenerate` find the migrations.

## Command line

_State: implemented as listed._

| Command | Purpose |
|---|---|
| `lanpilot serve` | migrate if needed, then run Uvicorn on `server.bind`:`server.port` |
| `lanpilot user create NAME [--role R]` | create a user (default role `admin`); the way the first administrator is made |
| `lanpilot user set-password NAME` | set a password and end that user's sessions; the recovery path for a lost admin password |
| `lanpilot user list` | list users with role and state |
| `lanpilot db upgrade` | create or upgrade the database, with backup |
| `lanpilot db current` | show the schema revision; exit code 1 if it is not the newest |
| `lanpilot secret generate-key [--output FILE]` | print a new encryption key, or write it to FILE with mode 600; never overwrites |
| `lanpilot config show` | print the effective configuration with secrets masked |
| `lanpilot images prefetch [--server ID]` | look online for the images of all stored maps that have none; prints what was found |
| `lanpilot scan [--network CIDR]` | look for game servers in `scan.networks` (or the given networks) once and print them |

`--config FILE` selects the configuration file. Configuration errors exit with code 2 and a
one-line message, other command errors with code 1. Password prompts read from the terminal;
`--password-stdin` reads one line from standard input for scripted use. User commands write
audit entries with the actor `(command line)`.

`GET /healthz` answers `{"status": "ok"}` or 503 `{"status": "error"}` after a `SELECT 1`. It
is the only unauthenticated endpoint besides the login page and reveals nothing else. The
interactive API documentation (`/docs`, `/openapi.json`) is disabled.

## Authentication and authorisation

_State: implemented (step 1.2)._

**Request pipeline**, outermost first: `RootPathMiddleware` (sets the sub-path of
`public_url` as the routing's root path; FastAPI's own argument for it is deprecated) →
`SecurityHeadersMiddleware` → `HostCheckMiddleware` →
`OriginCheckMiddleware` → `BodyLimitMiddleware` → routing → dependencies (`optional_auth` → `require_auth` →
`require_role` → `csrf_protect`) → handler.

- **Login** (`routes_auth.py`): throttle check, then `users.authenticate()`. Unknown and
  disabled users cost the same time as a wrong password (dummy Argon2 verification) and get
  the same message. On success expired sessions are purged, any session the browser already
  had is ended, and a new one is created.
- **Throttle** (`auth/throttle.py`): 5 failures per (user name, client) pair and 20 per
  client within 15 minutes; further attempts get 429 with `Retry-After`, even with the right
  password. A client is an IPv4 address or an IPv6 /64 (one host can pick any address in its
  /64). An account with 20 failures from any clients within the window is slowed down
  instead of locked: every attempt then waits 30 s after the last failure. `attempt()` checks and counts in one step, before the password is
  verified, so parallel requests cannot all pass; a right password takes its count back.
  Counters are in memory and bounded. The current-password check of a password change uses
  the same limits under its own key. Argon2 runs in worker threads, at most four at a time
  (`passwords.in_worker()`).
- **Sessions** (`auth/sessions.py`): the cookie holds a random token, the database only its
  SHA-256 hash. `load()` enforces the absolute and the idle limit and that the user is still
  active; `last_seen_at` is written at most once a minute.
- **Roles**: `viewer < operator < admin`. Routes declare the role they need with
  `require_role()`; `/admin/users` sets it on the router so no route below it can forget.
  The role is read from the user row on every request, so changes apply immediately.
- **CSRF**: `csrf_protect` compares the session's token with the `csrf_token` form field or
  the `X-CSRF-Token` header (for HTMX), in constant time. It is attached to every
  state-changing route; the origin check is the second, independent layer.
- **Not signed in**: GET requests are redirected to `/login?next=…`; other methods and HTMX
  requests get 401. `next` is only honoured if it is a path inside LANPilot (`safe_next`).
  `POST /logout` with a session that has already ended clears the cookie and redirects to
  the sign-in page; with a live session it needs the CSRF token.
- **User management rules** (`auth/users.py`): the last active administrator cannot be
  demoted, disabled or deleted; nobody can delete their own account; changing one's own
  password needs the current one; an administrator resetting someone's password, disabling
  or deleting a user ends that user's sessions; a password change ends all sessions and
  gives the current browser a new one. Service functions raise `UserError` before changing
  anything and never commit; the route adds the audit entry and commits once.
- **Passwords**: 10 to 256 characters, not equal to the user name. Argon2id with the
  library's default parameters; hashes are upgraded on login when the parameters change.
- **Audit**: logins (including failed ones; throttled ones once per address and window),
  logouts and every user change are recorded. Entries never contain passwords: a typed name
  that cannot be a user name is recorded as `(invalid name)`, console commands that look like
  they set a password without their arguments (`audited_command()`). Failed logins are kept up
  to 5000 entries (`audit.prune_failed_logins()`).

**Templates** are rendered through `templating.render()`, which supplies `auth`, `root`,
`insecure_transport`, `notice` and `version`. Autoescaping is on, undefined variables raise
errors. Messages after a redirect are selected by a `?notice=<key>` parameter from a fixed
table, so no request text is ever reflected. Pages work without JavaScript; the
Content-Security-Policy allows no inline scripts or styles.

## Server management

_State: implemented (step 1.4) in `core/servers.py` and `web/routes_admin_servers.py`._

- Administrators add a server by picking a game; the form is rendered from
  `describe_fields(adapter.connection_schema)` by `templates/admin/server_form.html`.
  Connection fields are named `c_<field>` in the form so they cannot collide with LANPilot's
  own fields (`name`, `enabled`). Fields outside the schema are ignored.
- `ServerInput` carries the raw form values; `create_server()` / `update_server()` validate
  them through the adapter's Pydantic schema and raise `ServerError` with per-field messages
  (never echoing input). A rejected form is re-rendered with the entries, minus passwords.
- Storage: `host` and `port` in their own columns, the remaining public values as JSON in
  `settings`, secrets encrypted in `credentials` (see Security).
- Editing: an empty password field keeps the stored value. If host or port change, stored
  passwords are not carried over and required ones must be entered again. The game of a
  server cannot be changed; delete and re-add instead.
- `load_connection()` rebuilds the validated connection object with decrypted secrets and
  registers them with the log redactor. `probe()` ("Test connection") creates a temporary
  adapter instance, queries the status and, if the game has `MAP_LIST`, asks for the map list
  to prove that the password works; it reports plain sentences and has an 8 s timeout.
- The demo adapter is only offered for new servers when `enable_demo_adapter` is set.
  A server whose adapter is no longer installed is listed as "not installed" and can only
  be deleted.
- Every create, update and delete is audited with name, game and address, never secrets.
- The start page `/` is the dashboard for every signed-in user (see "Frontend").

## Live state, actions and events

_State: implemented (step 1.5)._

**Runtime** (`core/runtime.py`). `ServerManager` (in `app.state.manager`) owns one
`ServerRuntime` per configured server: the adapter instance, an `asyncio.Lock`, and a poll
task. `ServerState` is the immutable snapshot pages render: identity, capabilities, `online`
(`None` before the first poll), `status`, `error` (why it is offline or unusable),
`control_error` (status works but remote control does not, typically a wrong password) and
timestamps. It never contains credentials. State lives in memory only.

- Each enabled server is polled every `polling.interval_seconds` (default 10) with
  `polling.timeout_seconds` (default 8). While a server is down the interval backs off up to
  six-fold; a little jitter spreads the polls of many servers.
- An adapter bug (unexpected exception) is logged and shown as an internal error; it never
  ends the loop.
- After a server first answers, its map list is fetched once and stored. That is also how a
  wrong password is noticed.
- `manager.reload(server_id)` is called after a server is created, edited or deleted;
  `manager.call(server_id, operation, seconds=…)` runs an operation under the server's lock,
  so polls and actions never interleave on one connection. `seconds` bounds the operation and
  starts once the lock is held; the wait for the lock is bounded separately
  (`LOCK_WAIT_SECONDS`, 30 s, then `ServerBusyError` → HTTP 503). `poll_now()` refreshes after
  an action.
- Servers that are disabled, whose adapter is missing or whose credentials cannot be
  decrypted get a runtime without adapter and an explanatory `error`.

**Map lists** (`core/maps.py`, table `server_maps`). The list a server reports is cached, so
the picker is instant and a map change can be validated. Reported entries are untrusted:
keys and names with non-printable characters, overlong values and duplicates are dropped,
and the list is capped at 5000. Rows carry a `source` (`protocol`, `manual`; `catalog` is
reserved for games that cannot list maps); a refresh replaces only the `protocol` rows.

**Actions** (`core/actions.py`, `app.state.actions`). `Actions._perform()` is the only code
path that changes a game server:

1. check the actor's role (again, independent of the route's dependency),
2. check that the server exists, is enabled, is set up correctly and has the capability,
3. run the operation through `manager.call()` with a 15 s limit (after the lock is taken),
4. write the audit entry, for success and for every refusal or failure,
5. trigger a fresh poll.

Failures become `ActionError(message, status)`; adapter error texts are passed on because
adapters guarantee they contain no secrets. `change_map()` takes the id of a `server_maps`
row and verifies it belongs to that server, and a game type only from the lists LANPilot has, so
no client-supplied text ever reaches a console command. Actions use their own database session; a failure can be rolled back
without invalidating the objects the web request holds. `Actor` carries plain values for the
same reason.

Bots: `set_bots()` (operator, `BOTS`) checks the values against the adapter's `bot_options` and the
server's player limit, sets them, reads them back, and stores them only if the server has taken
them. `release_bots()` (operator) clears what is stored; it sends nothing, so it says nothing about
the password either. Both change the runtime state inside the operation, under the server's lock,
so the poll loop cannot bring old settings back in between.

Limits: `set_limits()` and `release_limits()` (operator, `LIMITS`) work the same way, for the game
type the operator saw. `say()` (operator, `CHAT`) sends a chat message; the audit entry has its
text.

Map rotation (operator, `ROTATION`): `set_rotation()`, `play_next()`, `adopt_rotation()` (take over the
server's list) and `release_rotation()`; `look_at_rotation()` reads the list for the page and
`rotation_file()` makes the file. Only maps of the stored map list are accepted.

Players: `list_players()` reads the list under the server's lock (not audited, as it changes
nothing). The answer is shared for 3 s, and concurrent requests for the same server share one
query (single flight), so many open server pages cannot queue up in front of actions; a kick
or ban drops the shared list. The list is cleaned (`clean_players()`: at most 256 entries, printable names and teams of
at most 64 characters, entries without a usable or unique id dropped). `kick()` (operator,
`KICK`) and `ban()` (administrator, `BAN`) take the player's id and an optional reason; inside
the lock they list the players again and act only on someone who is there now and whose entry
allows it, because ids can be reused. The audit entry records id, name and reason. `console()`
(administrator, `CONSOLE`) refuses with 403 unless `enable_console` is set, accepts one
printable line of at most 500 characters, audits the command (first 200 characters) and
returns at most 64 KB of the answer. `list_commands()` (`COMMAND_LIST`) needs `enable_console`, too;
it changes nothing, so it is not audited. `clean_commands()` (`core/commands.py`) keeps at most 6000
entries with a name that is one word, each name once whatever its case, and cuts the texts; the
result is kept for ten minutes per adapter object, so a changed server is asked again.

**Routes** for the rotation (`web/routes_rotation.py`, operator): `GET /servers/{id}/rotation` asks the
server for its list; `POST` to it and to `/next`, `/adopt` and `/release`; `GET …/file` is the download,
with `original=1` the text the server had before.

**Routes** (`web/routes_servers.py`): `GET /servers/{id}` (any signed-in user),
`POST /servers/{id}/map`, `/restart`, `/bots`, `/bots/release`, `/limits`, `/limits/release`, `/say`,
`/maps/refresh` (operator, CSRF-protected). The forms for bots and limits are prefilled with the stored or last read settings; opening the
page asks the server nothing. On
success they redirect back with a notice; on failure they re-render the page with the
message and the fitting status code. `GET /servers/{id}/players` is the player list fragment
(`_players.html`, refetched on `sse:server-<id>`, at most every 3 s); `POST /servers/{id}/players/kick`
(operator) and `/players/ban` (administrator) act on it; the list shows only the buttons the
user's role, the adapter and the player's entry allow. `GET`/`POST /servers/{id}/console`
(administrator) is the console page (`console.html`); the answer is shown escaped in a
`<pre>`. The page loads `GET /servers/{id}/console/commands` (`_commands.html`) afterwards, because the
server has to be asked: the overview of all commands. `commandConsole()` in `app.js` takes the
suggestions for the command field from the rows of that table, so there is no second list, and a
failure to read it leaves the console usable. Commands that end the server carry a badge
(`ENDS_SERVER`). `GET /admin/audit` shows the newest 200 audit entries.

**Events** (`core/events.py`, `web/routes_events.py`). `EventBus` fans out `Event(kind,
server_id)` to subscribers through bounded queues; a subscriber that falls behind gets one
`resync` instead of a backlog. `GET /events` is a server-sent event stream with the event
names `server-<id>`, `servers` and `resync` and **no payload**: pages react by fetching what
they show through the normal routes, so nothing bypasses the access checks. The stream
authenticates with short-lived database sessions (the request dependency would pin a
connection for the stream's lifetime), allows eight streams per session, 16 per user (who may
be signed in many times) and 500 in all (`StreamLimit`), re-checks the session every 15 s,
also while events keep the stream busy, and ends when it is gone. It sends `X-Accel-Buffering: no`.

**Stopping** (`web/serve.py`). Uvicorn waits for open connections before it runs the
application's shutdown, and an event stream never ends by itself. `serve.Server` therefore calls
`EventBus.close()` first, which ends every stream; the browsers connect again after five seconds
or, while a proxy answers with an error, at growing intervals. Requests in progress get
`SHUTDOWN_TIMEOUT_SECONDS` (15) and are then cancelled. After that the lifespan stops the
`ServerManager`, so adapters leave their game servers properly.

## Languages

_State: implemented (step 8.3) in `i18n.py`, `locale/` and the templates._

The user interface is English and German. English texts are the message ids; the German
catalogue is `locale/de/LC_MESSAGES/lanpilot.po`, compiled to `lanpilot.mo` (both committed,
written by `scripts/update_translations.py` with Babel, which is a development dependency
only; at run time the standard library's `gettext` reads the `.mo`).

- **Choice** (`i18n.choose()`): the user's own choice (`users.language`, set on the account
  page), else the first language of the browser's `Accept-Language` LANPilot has (by
  quality), else `default_language`. `templating.render()` activates it for the request
  (a context variable) and sets `<html lang>`.
- **Templates** use `{{ _("…") }}` (Jinja2's i18n extension, newstyle gettext: values are
  escaped and inserted with `%(name)s`).
- **Messages from code** are created with `M("…{name}…", name=value)`: a `Message` is a
  `str` holding the English text with the values filled in, plus the id and the values. It
  travels as an exception message, a form label or a notice and is translated where it is
  shown (`{{ value | tr }}`, `i18n.translate()`): the id is looked up, then the values are
  inserted, translating values that are messages themselves. Values from users and game
  servers therefore never pass through a translation, and a broken translation falls back
  to English. `i18n.message_of(exc)` keeps a `Message` when an error is passed on.
- **What stays English:** log messages, the audit log's stored details, the command line,
  configuration errors, and whatever game servers send. A third-party adapter's plain
  English messages are shown translated if the catalogue happens to know them.

`tests/test_i18n.py` fails when a marked text is missing from the template catalogue or
the German one, when a translation is fuzzy or its placeholders differ, or when the `.mo`
does not match its `.po`.

## Frontend and live updates in the browser

_State: implemented (step 1.6)._

Pages are rendered on the server and work without JavaScript: every action is a normal form
post followed by a redirect. JavaScript adds two things for signed-in users only.

- **Live updates.** `home.html` and `server.html` wrap their content in
  `hx-ext="sse" sse-connect="/events"`. Elements refetch themselves when their event arrives:
  a dashboard card (`_card.html`, `GET /servers/{id}/card`) on `sse:server-<id>`, the whole
  grid (`_grid.html`, `GET /cards`) on `sse:servers` and `sse:resync`, and the
  state-dependent part of a server's page (`_server_live.html`, `GET /servers/{id}/live`).
  Forms are deliberately outside the refreshed parts, so an update never disturbs a
  half-made selection. The fragments are rendered by the same templates as the full pages.
- **Controls.** `server.html` shows them in two columns: maps and restart on the left; limits, chat
  and bots on the right. The map card has two tabs. "Change map" offers every map of the game type
  that runs, once; "Change game type" first the game type, then a map that goes with it
  (`maps.choose()`). `app.js` builds the tabs (`data-tabs`) and filters the second picker
  (`data-filter-by`); without JavaScript both forms stand below each other and the server checks
  the combination. If the server does not tell its game type, the second tab opens.
- **Map rotation.** `rotation.html` is a page of its own. `rotations()` in `app.js` moves entries by
  dragging or with the arrow buttons and adds maps from the picker; every entry is a hidden field
  `entry` with map name and game type, so the form posts the list in its order.
- **Searchable map picker.** `static/js/app.js` turns every `<select data-searchable>` into
  a Tom Select control. The picker must keep its height when focused (see the comment in
  `app.css`): if it grows, the submit button below moves and the first click on it is lost.

When a fragment request returns 401 (the session ended), `app.js` reloads the page, which
leads to the sign-in page.

**Content-Security-Policy.** No inline scripts, styles or event handlers anywhere; a test
checks the pages for them. htmx is configured through a `<meta name="htmx-config">` tag with
`allowEval`, `allowScriptTags` and `includeIndicatorStyles` off and `selfRequestsOnly` on.
Values that would need an inline style use elements or classes instead: the player count is
a `<progress>`, the map placeholder colour is one of six `tone-N` classes chosen by the
`tone` template filter.

**Vendored libraries** live in `static/vendor/` with their license files and are listed in
`NOTICE.md`. `scripts/vendor_frontend.py` reproduces them from the npm registry, pinned by
version and integrity hash; updating a library means editing that table and re-running the
script. Alpine.js, mentioned in early plans, is not used: nothing needs it so far.

Cards without an image show a coloured placeholder with the map name.

## Map images

Images from online sources may be GIF (`map_images.SOURCE_FORMATS`, first frame only); uploads
stay JPEG, PNG and WebP. Shipped indexes: `catalog/unreal-archive.json.gz` and
`catalog/liandri.json.gz` (built by `scripts/build_unreal_index.py` and
`scripts/build_liandri_index.py`).

_State: storage, delivery, upload and display implemented (step 1.7, `core/map_images.py`,
`web/routes_map_images.py`); online sources for Counter-Strike and the stock map catalogue
implemented (step 2.4, `core/image_sources.py`, `core/image_lookup.py`, `core/catalog.py`);
TrackMania Exchange for Trackmania (step 3.4), Unreal Archive for Unreal Tournament (step
4.5)._

An image belongs to a **game and a map key** (table `map_images`: adapter id and
lower-case key), not to one server: every server of that game with a map of that name
shows it. Games of one family do not share images, because their maps look different
(`de_dust2` in CS 1.6 and in CS2); this changed in migration 0007, which kept the images it
could attribute to a game and dropped the others.

The exception are maps that several games have as the very same file, such as Half-Life's maps in
its mods: `catalog/same_files.toml` lists them in groups (compared by checksum; the same name is
not enough), `catalog.games_with_same_map()` reads it. `map_images.picture_of()` decides what a
map shows: the game's own stored image, its bundled one, then the same two of each other game in
the group, and last the picture of the game itself, if LANPilot brings one. Nothing is copied: the
picture stays with its game, the admin page names it, and another upload replaces it for this game only. A map that borrows a picture is not looked up online.

- **Processing** (`process()`): only JPEG, PNG and WebP are accepted, at most 10 MB and 40
  megapixels (checked before decoding, so a small file cannot expand into a huge image). The
  image is decoded, rotated according to EXIF, converted to RGB, scaled into 1280×720 and
  encoded again as WebP. Nothing of the original file is kept: metadata and anything appended
  to the file are gone. This runs in a worker thread.
- **Storage**: `<data_dir>/map-images/<random>.webp`, directory mode 700, files mode 600.
  File names are random and generated by LANPilot; no path is ever built from a map name or
  an upload's file name. Replacing an image writes a new file and deletes the old one.
- **Lookup**: `MapImageIndex` (`app.state.map_images`) keeps (game, key) → file name in
  memory, loaded at start and updated on every change, so rendering cards needs no query.
  Templates call `map_image_url(adapter_id, key)`, which asks `picture_of()`.
- **Delivery**: `GET /map-images/<file>` for signed-in users. Only names that match the
  generated pattern and are in the index are served. Because the name changes with the
  image, responses are cached for a year (`private, immutable`).
- **Management**: `/admin/servers/{id}/maps` lists a server's maps with upload, replace and
  remove (administrators, CSRF-protected, audited). Maps are addressed by `server_maps` row
  id, checked to belong to the server. After a change `manager.announce()` makes open pages
  refetch.
- **Display**: `_card.html` and `_server_live.html` show the image of the current map, or the
  coloured placeholder with the map name when there is none.

**Online sources** (`core/image_sources.py`). `Fetcher` is the only code that talks to the
internet: HTTPS only, to the hosts of the configured sources only, redirects are never
followed, JSON answers are limited to 2 MB and images to 10 MB, 15 s per request, no proxy
from the environment, a `User-Agent` naming LANPilot. HTTP 404 and anything odd count as
"not here"; network errors, 429 and 5xx raise `FetchError` ("ask again later"). A source
(`ImageSource.find()`) turns a map into the URL of a candidate image and knows nothing about
games: adapters declare the identifiers a source needs in `GameAdapter.image_lookup`.

| Source | Lookup | Identifier from the adapter |
|---|---|---|
| `steam_workshop` | `GetPublishedFileDetails` for `MapRef.extra["workshop_id"]`, app id must match | `steam_app` |
| `gamebanana` | API search, only an upload in "Maps" of that game named exactly like the map; skipped for stock maps | `gamebanana` (game id) |
| `gametracker` | fixed thumbnail URL `…/160x120/<slug>/<map>.jpg` | `gametracker` (slug) |
| `tmx` | `/api/tracks?uid=…` on each listed site; screenshot if `HasImages`, else thumbnail if `HasThumbnail` | `tmx` (comma-separated TMX sites) |
| `unreal_archive` | the bundled index `catalog/unreal-archive.json.gz` (no request); then the image | `unreal_archive` (the game's name in the archive) |
| `liandri` | the bundled index `catalog/liandri.json.gz` (no request); then the image from the Liandri Archives mirror on `unrealarchive.org`; covers stock maps | `liandri` (the game's name, as in the index) |
| `steam_store` | `appdetails` on `store.steampowered.com` for `MapRef.extra["steam_store_app"]`; the `header_image` only if it lies on a Steam image host under that app's directory | – (the app id comes with the map) |

Values from answers are checked before use (GameBanana's image must lie under its own image
host with a plain file name; a TMX image URL is only built from the id TMX returned for
exactly that UId, because TMX answers unknown ids with a placeholder picture); map keys and slugs go into URLs only if they match
`[A-Za-z0-9_.-]{1,64}`.

**Lookup** (`core/image_lookup.py`, `app.state.image_lookup`). `ImageLookup.lookup()` asks
the sources in the configured order and stores the first image that can be fetched and
processed, through `MapImageIndex.store()` with the source's id as `provider` and the image
URL as `source_url`. A lookup without result is remembered in `map_image_misses`
(`not_found`); removing an image remembers `removed`. "Not found" is forgotten when LANPilot starts
with another version, other sources or other image identifiers than before
(`forget_not_found()`), so an update that brings a new source gets its chance at once. How hard to try depends on who asks:

| Who asks (`Reach`) | `not_found` | `removed` | after a network error |
|---|---|---|---|
| the poll, for each server's current map (`AUTOMATIC`) | skip for `retry_days` (and not queued again for an hour) | skip | skip for 10 min |
| LANPilot itself, for the other maps of a server's list (`BACKGROUND`) | skip for `retry_days` | skip | skip for 10 min |
| "look for all missing images", `lanpilot images prefetch` (`MISSING`) | ask again | skip | ask |
| "look online" for one map (`ONE`) | ask again | ask again | ask |

`ServerManager.on_map` reports the current map when it changes, and only a map the catalogue
knows or the server lists (the name comes from the server's status; a server inventing names
must not cause a lookup for each); `want()` queues a lookup
unless there is an image or one is queued already. `ServerManager.on_maps` reports every map list
that was read, and `want_listed()` queues its playable maps. Current maps and single requests go
first (a priority queue). Some servers report the running map in another spelling than they list it
(`dod_Anzio`, `dod_anzio`), so maps are compared without regard to case. One background task works through the
queue with a pause of 0.5 s between maps (a minute while no source can be reached), and calls `manager.announce()` after a find, so
open pages show the image. While idle it reads the index again every minute, which picks
up images stored by `lanpilot images prefetch` in another process. With `images.online`
off nothing is queued and no task runs.

**Catalogue** (`core/catalog.py`, `catalog/*.toml`). Display names of stock maps per
adapter id (`de_dust2 = "Dust II"`), loaded once per process and validated. `maps.replace_reported()`
fills in a name for every map the server reports without one, and the poll does the same for
the current map, so cards say "Dust II" and the picker "Dust II (de_dust2)". The catalogue
adds no maps by itself; an adapter whose protocol cannot list maps takes the stock maps of
its game from `Catalog.keys()` and reports them as its list (`cod4`, `codwaw`).

**Unreal Archive index.** `scripts/build_unreal_index.py` reads the archive's public-domain
metadata (one YAML file per upload, from a sparse clone of `unreal-archive-data`) and writes
game → lower-case map file name → first screenshot URL and title, gzip-compressed JSON (about
0.7 MB for 16 000 UT99, 5 000 UT2004 and 1 200 UT3 maps). An original upload wins over a
variation, then the earliest; map packs are left out because their screenshots are not tied
to a map (their order was compared with the maps: it does not match). The index is regenerated by hand and committed; its revision is stored inside.

**Bundled pictures.** `web/static/maps/<adapter id>/<lower-case map key>.webp` (`_` for characters
that are not safe in a file name) holds pictures that are part of LANPilot: the stock maps of
TOXIKK and maps of other games none of the online sources has a picture of. A name that ends in `~`
stands for every map that begins like it (`squad/albasrah_~.webp` for all layers of that level; the
longest beginning wins). `~.webp` alone is the picture of the game: for games with one world instead
of maps, and for servers that name no map. It is the last resort (`Picture.of_game`), does not stop
the online lookup, and the admin page says what it is. Only games whose maps are worlds or resources
on one map get one; a missing picture of a real map stays visible as missing. `origins.tsv` beside them names kind, source and owner of the rights of every file (a test compares it with the
directory; explained in `NOTICE.md`). `map_images.bundled_image()` finds them in a list read once from that directory,
so a map key never becomes part of a path. `picture_of()` falls back to them when a map has
no stored image; they need neither the database nor `images.online`, and as static files no
session. The lookup skips maps that have one. An uploaded image takes precedence, and removing
it brings the bundled picture back.

All other images are **not** shipped in the repository or the packages. `lanpilot images prefetch`
loads all images for the stored maps in advance. Details and verified endpoints:
[research/map-image-sources.md](research/map-image-sources.md).

**Orphaned files.** At start-up LANPilot deletes image files that no database row refers to
and that are older than an hour (the prefetch command may have written a file it has not
committed yet).

## Security

_State: implemented; reviewed in step 8.1. The threat model, the residual risks and the
findings of the review are in [security.md](security.md)._

- **Authentication** (1.2 ✔) – Argon2id; no default password, the first admin is created with
  `lanpilot user create`. Login throttling per IP and per username, uniform error message.
- **Sessions** (1.2 ✔) – server-side, token stored hashed, cookie `HttpOnly`, `Secure`,
  `SameSite=Lax`; idle and absolute expiry; a password change ends all sessions.
- **CSRF** (1.2 ✔) – token on every state-changing request, no changes via GET, origin check.
- **Authorisation** (1.5 ✔) – central in `core/actions.py`. Raw console and server credentials
  are `admin` only; the console can be disabled globally.
- **Server credentials** (1.3 ✔, `core/secrets.py`) – the secret fields of a connection are
  stored as one JSON object encrypted with AES-256-GCM (`SecretBox`, format `v1:<base64 of
  nonce + ciphertext>`), key outside the database. The ciphertext is bound to
  `server|<adapter id>|<host>|<port>` as associated data: copied to another server entry, or
  after the entry's address is changed, it no longer decrypts. Whoever can write to the
  database therefore cannot make LANPilot send a stored password to another host, and
  **changing a server's host, port or game requires entering its passwords again**. Secret
  fields are write-only and never sent back to the browser.
- **Log redaction** (1.3 ✔, `core/redaction.py`) – secrets are registered with a process-wide
  `redactor` when they are loaded or decrypted; the log formatter replaces them everywhere,
  tracebacks and Uvicorn's own lines included.
- **Command injection** (2.x onwards) – map names must be in the stored list and match a
  strict character set; transports reject `;`, quotes and line breaks; kick uses numeric ids.
- **Untrusted server data** (1.6 onwards) – autoescaping, strict Content-Security-Policy
  without inline scripts, size and time limits in all protocol clients, parser fuzz tests.
- **Request size** (1.7 ✔) – `BodyLimitMiddleware` rejects bodies over 256 KB with 413 before
  anything reads them (11 MB for the map image upload,
  `/admin/servers/{id}/maps/{map}/image`, only), and requests with a body but without
  `Content-Length` with 411.
- **Uploads** (1.7 ✔) – images are never stored as received; see "Map images".
- **LAN scan** (6 ✔) – on request by an administrator only, only inside the configured
  networks (answers from elsewhere are dropped), bounded in hosts, answers and time; names
  from answers are cleaned and escaped like all server data; pre-filled form values never
  reach password fields.
- **Outbound requests** (2.4 ✔, `core/image_sources.py`) – HTTPS only, to the hosts of the
  configured image sources only, redirects never followed, no proxy from the environment,
  size and time limits; values from answers are checked before use, and every image goes
  through the same re-encoding as uploads. `images.online = false` switches it off.
- **Operation** (1.8) – binds to `127.0.0.1` by default, TLS through a reverse proxy,
  dedicated system user, hardened systemd unit.
- **Supply chain** (0.4, 1.8) – pinned dependencies with hashes, Dependabot, `pip-audit`,
  CodeQL, secret scanning; Actions pinned by commit SHA with minimal permissions; releases
  with checksums.
- **Documented residual risk** – RCON, XML-RPC and WebAdmin transmit passwords unencrypted.

## Packaging

_State: implemented (step 1.8) in `packaging/` and `.github/workflows/release.yml`. The
workflow has built every package and passed the install, upgrade and removal test on all
seven distributions._

**One description, three formats.** `packaging/build.sh <deb|rpm|archlinux> <wheel>` builds
a package with [nfpm](https://nfpm.goreleaser.com) from `packaging/nfpm.yaml.in`.
`fetch-nfpm.sh` downloads nfpm pinned by version and checksum.

**The Python environment is inside the package.** `build.sh` creates a virtual environment,
installs the dependencies from `packaging/requirements.txt` with `--require-hashes` (exact
versions and the hash of every file; written by `scripts/lock_requirements.py`, updated by
Dependabot, one file for Python 3.11 to 3.14), then the wheel without dependencies, runs
`pip check`, removes pip and the activation scripts, rewrites
the scripts' interpreter path to `/opt/lanpilot` and recompiles the bytecode for that path.
The package then needs no internet access to install. Because the environment contains
compiled extensions for one Python version, each package depends on exactly that version
(`python3 (>= 3.13), python3 (<< 3.14)`, `python(abi) = 3.13`, …) and is built once per
distribution release in a container of that release.

| Path | Content |
|---|---|
| `/usr/bin/lanpilot` | wrapper; when run by root it switches to the `lanpilot` user, so files created through the command line stay writable for the service |
| `/opt/lanpilot/` | the Python environment, owned by root, never written at runtime |
| `/etc/lanpilot/lanpilot.toml` | configuration (`root:lanpilot`, 0640), never overwritten by an upgrade; `public_url` must be set before the first start |
| `/etc/lanpilot/secret.key` | encryption key (`lanpilot`, 0600) |
| `/var/lib/lanpilot/` | SQLite database and image cache (`lanpilot`, 0700) |
| `/usr/lib/systemd/system/lanpilot.service` | unit running as `lanpilot`, sandboxed (`systemd-analyze security`: 1.3) |
| `/usr/lib/sysusers.d/lanpilot.conf` | the system user |

**Install scripts** (`packaging/scripts/`), written to be safe to run again:

- `postinstall.sh` creates the user, fixes ownership of the configuration, **generates the
  encryption key only if none exists**, creates the state directory, and restarts the
  service if it is running. On a first install it prints the three steps to get started; it
  does not start the service, which could not run without `public_url`.
- `preremove.sh` stops and disables the service on removal, not on upgrade.
- `postremove.sh` leaves configuration, key and data in place; only `apt purge` deletes them.

**Upgrades.** The application code is package content, so the package manager replaces it;
nothing is rebuilt on the target system and no stale environment can remain. What still has
to happen on every upgrade is the service restart, so the post-install script is registered
for upgrades in every format (Arch needs a separate `postupgrade` entry). The database schema
is migrated when the service starts, after a backup.

**Pipeline** (`release.yml`, when a GitHub release is published, on pull requests touching `packaging/`, and
on demand): build the wheel, and a wheel of the version the upgrade test starts from (the newest
release tag before this commit; until the first release, `1cd36c0`, the first commit that
built packages) → build packages in containers, the older one with the packaging of its own
version for Debian 12 and 13, Ubuntu 24.04
and 26.04, Fedora 44, Rocky Linux 9 (with `python3.11`) and Arch → in a fresh container per
distribution run `packaging/test-install.sh`: install an older version, configure, create a
user, write a server and its map list into its database, start, sign in, **upgrade**, check
that the new version is in place, that key and configuration are untouched, that the
database is at the newest schema with the server, its maps and the user still there and
that signing in works, reinstall, remove, and purge on Debian → on a published
release attach everything with `SHA256SUMS` and a build provenance attestation to that release
(its notes are written in the GitHub web interface). The release tag must match `__version__`.
