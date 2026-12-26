# Roadmap

LANPilot is built in phases. Steps are numbered so that status notes, issues and commits can
refer to them. A step is done when CI is green, the "Current status" section below names it
as done, and [architecture.md](architecture.md) describes any structural change it made.

## Current status

_Last updated: 2026-12-26_

| Phase | State |
|---|---|
| 0 – Foundation | done |
| 1 – Core and release pipeline | done |
| 2 – Counter-Strike | done |
| 3 – Trackmania | in progress |
| 4 – Unreal Tournament | done |
| 5 – Player management and console | done |
| 6 – On-demand LAN scan | done |
| 7 – More games | in progress |
| 8 – Hardening and 1.0 | done |

**Done:** 0.1–0.5, 1.1–1.9, 2.1–2.4, 4.1–4.5, 5.1–5.2, 6.1–6.2, 7.1, 7.4–7.7 and 8.1–8.5, which completes
phases 0, 1, 2, 4, 5, 6 and 8; 3.1, 3.2, 3.4 and 3.5; of 7.2 ElDewrito. Version 1.0.0 is released.

**Verified:** lint, type check and tests pass locally and in CI. The package workflow built
all seven distribution packages and ran the install, upgrade, reinstall and removal test for
each of them successfully (2026-10-13, in a private fork). CodeQL and dependency review are
skipped while the repository is private; they need a public repository.

All four Counter-Strike adapters were run against real servers (HLDS build 10211, CS:Source
11003710, CS:GO 1.38.8.1, CS2 1.41.9.0): status, map list, map change, both restarts and a
wrong password behaved as [games/counter-strike.md](games/counter-strike.md) describes; CS2
also with a workshop map. CS:Source, CS:GO and CS2 were also used through the web
interface.

Map images were found online on the development instance: the current map automatically,
and 34 of the 38 stock CS:GO maps through "look for all missing images" (GameTracker); the
Steam Workshop and GameBanana lookups were checked with a workshop map and two community
maps.

Unreal Tournament stock maps now get images from the Liandri Archives (source `liandri`): 174
of the 230 maps on the UT2004 test server are covered together with Unreal Archive.

The TrackMania Forever adapter was run against a TMNF server (build 2011-02-21): status,
track list, track change, both restarts, a change while loading and a wrong password behaved
as [games/trackmania.md](games/trackmania.md) describes. The TrackMania Sunrise adapter was run against a Sunrise eXtreme server
the same way.

The Unreal Tournament adapters were run against real servers (UT99 v469, UT2004 build 3369,
UT3 patch 5): status, map lists per game type, change of map and game type, level reload and
a wrong password behaved as [games/unreal-tournament.md](games/unreal-tournament.md)
describes; all three were also used through the web interface.

Phase 5 could only partly be run against real servers, because none of the test servers had
a human player and most of them start bots only when one joins. Measured: the consoles of
CS 1.6, UT99, UT2004 and UT3; UT3's scoreboard with bots (listed, not kickable); the player
lists of all three UT WebAdmins, TMNF and Sunrise when empty, and the answers of TMNF and
Sunrise to kicking or banning a login that is not there. The player rows, kick and ban
requests of the UT WebAdmins follow the games' own WebAdmin code and templates, those of
CS:Source and CS:GO the known `status` formats; the details are in the game documents. CS2
has the console but no player management: its `status` format has not been measured.

The LAN scan (phase 6) was run on the development instance over a /23 network: it found
CS2 on another host and, started one group after another on the LANPilot host, CS 1.6,
TMNF, Sunrise eXtreme, UT99, UT2004 and UT3 (the last with its server holding UDP 14001 on
the same host), each with name and game type; "add" opened the form pre-filled. A scan
takes about 2 s (the broadcast wait). What was measured is in
the game documents ("LAN discovery").

The security review (8.1) and its fixes are summed up in [security.md](security.md); the
A2S client that replaced opengsq's was checked against CS2 and CS 1.6, the package with the
hash-pinned dependencies was built and inspected locally.

The Quake 3 family adapters (7.1) were run against real servers (Quake III Arena 1.32c,
Call of Duty 1.5, CoD4X 1.8, World at War 1.7; in 7.4 United Offensive 1.51 and Call of
Duty 2 1.3): status, map list per game type, map and game type change,
both restarts, kick (bots), console, a wrong password and the LAN scan behaved as
[games/quake3.md](games/quake3.md) describes; Quake 3, CoD and CoD4 were also added from
the scan, WaW through the form, and all four used through the web interface. Bans and human players could not be tried.

The ElDewrito adapter (7.2) was run against an ElDewrito 0.7.1 server without players:
status, map list per game variant, map and game type change (also through the web interface
of the development instance), hard restart in the lobby, console with the password hidden,
the LAN scan (command line and web page) and a wrong password behaved as [games/eldewrito.md](games/eldewrito.md) describes. A running
game, the player list with players, kick and ban follow ElDewrito's source and still need a
player.

More GoldSrc and Source games (7.5) were run against real servers (HLDS build 10211 with
Half-Life DM, TFC, Day of Defeat, Opposing Force and Condition Zero; DoD:S, HL2:DM and TF2):
status, map list, map change, an unknown map, both restarts, console, LAN scan and a wrong
password behaved as [games/valve.md](games/valve.md) describes; TF2 also with bots and
through the web interface. Current Source servers do not answer the status query from
127.0.0.1, only from the LAN address.

The TOXIKK adapter (7.7) was run against a TOXIKK 1.2 server in LAN mode: status, LAN scan, map
list, change of map and game type (five game types), restart, a missing map, right, wrong and
empty passwords, a game password, the player list with bots and teams, kick, taken spectator
places, the console and a server restart behaved as [games/toxikk.md](games/toxikk.md)
describes. The other players were LANPilot's own connections; players on real game clients
could not be tried.

**In progress:** release 1.0.1 (with 7.1, 7.4, 7.5 and ElDewrito of 7.2), prepared on its own branch; releases are
published by the maintainer.

**Dropped (2026-10-22):** Renegade X gets no adapter. It switches RCON off on LAN servers, the
only ones its LAN broadcast announces. The reasons are in
[research/remote-control-protocols.md](research/remote-control-protocols.md#other-games).

**Dropped (2026-10-22):** monitoring-only games (7.3). LANPilot is for controlling servers; a
game without remote control gets no adapter.

**Next:** the rest of 7.2 (Battlefield 2, Halo 1, Serious Sam) when test servers exist. 3.3 (TM2/TM2020) is postponed: no test servers.
Player management should be checked with real players at the next LAN party (see
[Open points](#open-points)).

**Open questions:** see [Open points](#open-points).

## Scope

**In scope**

- Dashboard with one card per server: name, game, current map with image, players, status.
- Per server: change map (searchable list), soft restart, hard restart, player list with
  kick/ban, raw console. Only what the game supports is shown.
- Map list per server, cached in the database and refreshable on demand.
- Map images from online sources with a local cache and a "prefetch everything" action for
  offline LAN parties.
- User management with the roles `admin`, `operator` and `viewer`; audit log of all actions.
- `.deb`, `.rpm` and Arch packages built by GitHub Actions; complete documentation.

**Out of scope**

- Host access: starting or stopping processes, host CPU/RAM, reading map files from disk.
- MFA, anonymous access, scheduled actions, periodic network scans, installing game servers.
- Games without remote control: a status display alone is not offered (decision of
  2026-10-22).

**Consequences of being protocol-only**

- "Load" means the player count plus whatever the protocol itself reports (for example
  `stats` on Counter-Strike, `GetNetworkStats` on Trackmania).
- "Hard restart" means reloading the level completely. Terminating the server process is
  not offered, because LANPilot could not bring it back.
- Where a protocol cannot list installed maps (Call of Duty fast files, Trackmania tracks
  outside the playlist), the list comes from a bundled catalogue of stock maps plus manually
  maintained entries.

## Phases

### Phase 0 – Foundation

- **0.1** ✔ Working notes for AI-assisted development and `CLAUDE.md`.
- **0.2** ✔ `pyproject.toml` (hatchling, src layout), `ruff`, `mypy`, `pytest`, `.gitignore`,
  `.env.example`.
- **0.3** ✔ `README.md`, `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, `CHANGELOG.md`,
  `NOTICE.md`, this roadmap, `architecture.md`, research notes, issue and PR templates.
- **0.4** ✔ `.github/workflows/ci.yml` (lint, types, tests on Python 3.11–3.13, build) and
  `security.yml` (CodeQL, dependency review, pip-audit, secret scan), Dependabot.
- **0.5** ✔ Development deployment target prepared.

### Phase 1 – Core and release pipeline (v0.1)

- **1.1** ✔ Application skeleton, configuration (`lanpilot.toml` + `LANPILOT_*`, including
  `public_url`, `allowed_hosts`, `trusted_proxies`), database with migrations, CLI.
- **1.2** ✔ Login, sessions, CSRF with origin check, host check, roles, user management,
  security headers.
- **1.3** ✔ Adapter framework, registry, credential encryption, demo adapter (simulated server).
- **1.4** ✔ Create and edit servers with a form generated from the adapter's connection schema.
- **1.5** ✔ Poller, action layer with audit log, server-sent events.
- **1.6** ✔ Dashboard and server page (cards, searchable map list, restart buttons).
- **1.7** ✔ Map image basics: cache, placeholder, upload.
- **1.8** ✔ `release.yml`: build the wheel, then `.deb`, `.rpm` and Arch packages, install tests
  in Debian, Ubuntu, Fedora and Arch containers, upload to the GitHub release with checksums.
  The virtual environment is built per distribution in CI and shipped inside the package so
  that installation works without internet access. The post-install script creates the
  `lanpilot` system user, writes `/etc/lanpilot/lanpilot.toml` if absent and generates the
  credential encryption key (`lanpilot secret generate-key --output /etc/lanpilot/secret.key`)
  if none exists; an upgrade or reinstall never replaces an existing key. Removing the package
  keeps key, configuration and data; only a purge deletes them.
- **1.9** ✔ Documentation: installation, configuration, reverse proxy (Nginx, Caddy, Traefik,
  no proxy), "writing an adapter".

### Phase 2 – Counter-Strike (high priority, v0.2)

- **2.1** ✔ GoldSrc RCON transport (challenge, split response packets) with a simulator.
- **2.2** ✔ Counter-Strike 1.6 adapter: `maps *`, `changelevel`, `sv_restart`, `restart`,
  `status`, `stats`; verified against a real server; facts in `games/counter-strike.md`.
- **2.3** ✔ Source RCON transport and adapters for CS:Source, CS:GO and CS2, including CS2
  workshop maps; verified against real servers.
- **2.4** ✔ Stock map catalogue (display names of the stock maps of all four games); online
  image sources Steam Workshop, GameBanana and GameTracker with remembered misses,
  automatic lookup of the current map, "look for all missing images" and
  `lanpilot images prefetch`. Images belong to one game, not to a family of games.
  Verified against the real services on the development instance.

### Phase 3 – Trackmania (high priority, v0.3)

- **3.1** ✔ GBXRemote 2 transport (length and handle framing, callbacks skipped, multicall)
  with a simulator; the methods used were checked against `system.listMethods` of a real
  server.
- **3.2** ✔ TMNF/TMUF adapter (`GetChallengeList`, `ChooseNextChallenge` + `NextChallenge`,
  `RestartChallenge`), verified against a TMNF server. Map list: the playlist from the
  protocol plus tracks outside the playlist that administrators add by hand (confirmed by
  the server, loaded with `InsertChallenge`).
- **3.3** TM2/TM2020 adapter (`GetMapList`, `JumpToMapIdent`, `RestartMap`).
- **3.4** ✔ Image source TrackMania Exchange by track UId (TMNF and TMUF sites); 59 of the
  60 Nations tracks found on the development instance.
- **3.5** ✔ TrackMania Original, Sunrise and Nations ESWC share one dedicated server binary
  with GBXRemote 2 remote control: `tmsunrise` adapter, verified against Sunrise eXtreme and
  Nations ESWC (status without login, own restart method); Original not tested separately.

### Phase 4 – Unreal Tournament (high priority, v0.4)

- **4.1** ✔ **Measure first:** WebAdmin forms and authentication on real UT99, UT2004 and UT3
  servers; facts in `games/unreal-tournament.md`, reproduced by the simulators.
- **4.2** ✔ UWeb transport (HTTP Basic auth, tolerant HTML form parsing, session cookie kept)
  with simulators.
- **4.3** ✔ UT99 and UT2004 adapters: status from the GameSpy query, map list per game type
  from the WebAdmin, change of map and game type together, level reload; verified against
  real servers.
- **4.4** ✔ UT3 adapter (status from the WebAdmin, as UT3's LAN beacon cannot be used;
  verified against a real server). UT2003 was dropped by decision (2026-10-14).
- **4.5** ✔ Image source Unreal Archive: `scripts/build_unreal_index.py` builds the shipped
  index from the archive's public-domain metadata; images are fetched on demand.

### Phase 5 – Player management and console (v0.5)

- **5.1** ✔ Player list, kick and ban for the three priority families: CS 1.6, CS:Source and
  CS:GO over RCON (`status`, kick by user id, ban by IP address), TrackMania Forever and
  Sunrise over XML-RPC (by login), UT99, UT2004 and UT3 over the WebAdmin. Kick for
  operators, ban for administrators; both audited. Players the game cannot remove (such as
  bots on UT99 and UT3) are listed without buttons. Not CS2 (see the current status).
- **5.2** ✔ Raw console for `admin` only, audited, switched off unless `enable_console` is
  set: RCON games (all four Counter-Strike adapters) and the three UT WebAdmins.

### Phase 6 – On-demand LAN scan (v0.6)

- **6.1** ✔ Adapter method `discover()` without passwords, limited to the configured networks
  (`[scan] networks`): A2S_INFO broadcast for the four Counter-Strike games (told apart by
  app id, game and version), the UDP session query of the in-game LAN browser for
  TrackMania Forever and Sunrise (each with its own checksum key), the LAN beacons of UT99, UT2004 and UT3 (the last
  from UDP 14001); measured against real servers.
- **6.2** ✔ Scan page for administrators and `lanpilot scan`: result list with name, game,
  game type and address, "add" opens the server form pre-filled; credentials are entered
  there. One scan at a time, audited, no background scanning.

### Phase 7 – More games (v0.7+)

- **7.1** ✔ Quake 3 RCON family: transport (`getstatus`, RCON with the 500 ms limit of Quake 3
  and CoD 1), adapters `q3a`, `cod`, `cod4`, `codwaw` with maps per game type (CoD4 and WaW:
  catalogue and rotation), players, kick (Quake 3 also ban by IP), console and LAN scan, verified against
  real servers. Jedi Knight is left out (no test server: LinuxGSM installs no game data).
- **7.2** Battlefield 2, ElDewrito, Halo 1, Serious Sam, each after verifying the
  protocol. Renegade X was dropped by decision (2026-10-22). ✔ ElDewrito: adapter `eldewrito` (HTTP status, RCON over the `dew-rcon`
  WebSocket), maps per game variant, map change through the lobby, hard restart, players
  with kick and ban by slot, console and LAN scan; verified against a 0.7.1 server without
  players.
- **7.3** Dropped (2026-10-22): monitoring only (Age of Empires 1/2, Alien vs Predator 2, C&C
  Generals, F.E.A.R. 2, FlatOut 2, Stronghold, Supreme Commander, Warcraft III).
  These games have no known remote control, and LANPilot does not offer a status display
  alone.
- **7.4** ✔ Call of Duty 2 and United Offensive: adapters `cod2` and `coduo` on the Quake 3
  family of 7.1, verified against real servers; map changes wait for the level load and
  report a game type the map fell back from.
- **7.5** ✔ More games on Counter-Strike's engines: the engine code moved to `games/valve/`;
  adapters `hldm`, `tfc`, `dod`, `opfor`, `czero` (GoldSrc) and `dods`, `hl2dm`, `tf2`
  (Source) with everything the Counter-Strike adapters offer. Verified against real servers
  without players (status, map list and change, restarts, console, LAN scan, wrong
  password); see [games/valve.md](games/valve.md). TF2 also with bots (player list, kick)
  and through the web interface.
- **7.6** ✔ Factorio: status with the edition (base game or Space Age, Steam store picture)
  and the world's seed, details (version, planets, mods, map age, players, autosave), player
  list, kick and ban, a console that refuses every command that would turn off achievements,
  restart for servers that are started again automatically, LAN scan via the servers'
  announcements; measured against Factorio 2.1.24 ([games/factorio.md](games/factorio.md)).
- **7.7** ✔ TOXIKK: dropped on 2026-10-22 because its administration needs the game client, taken
  up again on 2026-12-26 with LANPilot speaking the game connection itself (`ue3net`): status and
  LAN scan over the LAN beacon, map and game type change, restart, players, kick, console without
  output; no ban, no soft restart ([games/toxikk.md](games/toxikk.md)).

### Phase 8 – Hardening and 1.0

- **8.1** ✔ Security review (web and authentication, protocols, packaging and operation),
  threat model and residual risks in [security.md](security.md); every finding fixed.
- **8.2** ✔ Upgrade tests with real data: `tests/test_migrations.py` (every revision, data in
  each revision's schema, LANPilot working on the result); the package upgrade test starts
  from a real older version (the last release, until then `1cd36c0`), built with its own
  packaging, and carries a server and its map list through the upgrade. Its first CI run
  failed on the older version's packaging (it ships `README.md`) and on Python 3.11 (the
  UDP simulators); both are fixed, the next run is still to be checked.
- **8.3** ✔ German user interface in addition to English: chosen per user, else by the
  browser, else `default_language`; every visible text marked and translated
  (`tests/test_i18n.py` keeps the catalogue complete).
- **8.4** ✔ Documentation complete: a guide for organisers ([lan-party-guide.md](lan-party-guide.md)),
  every document checked against the code.
- **8.5** ✔ Release 1.0: version 1.0.0, CHANGELOG section, merge into `main`, publish the
  GitHub release `v1.0.0` (the release workflow builds, tests and attaches the packages).

## Open points

- CS2: the test server hung twice while the workshop map `bhop_water` was loaded; the
  cause is probably that map. The idle limit of RCON connections is unmeasured.
- CS:GO workshop maps (`workshop/<id>/<name>`) are not supported yet.
- LAN scan: not measured against CS:Source, CS:GO, TrackMania Original and Nations ESWC
  servers, nor against a UT3 server on another host.
- UT3: the status needs the WebAdmin password; its LAN beacon (UDP 14001) only answers
  queries sent from that port.
- Unreal Tournament stock maps have no online image source (Unreal Archive holds community
  maps); they need uploaded images.
- TrackMania Original: covered by `tmsunrise` (same server binary), not tested separately.
- Player management with real players: kick and ban have not been run against a server
  with human players (none of the test servers had any). To check at the next LAN party,
  per game: the player list, a kick, a ban and that the ban holds after a reconnect.
- CS2 player management: needs the `status` format of a CS2 server with players.
- ElDewrito with a player: whether `Game.Start` starts the game set up in the lobby, the
  status while a game runs, and the `Server.ListPlayers` format, kick and ban (taken from the
  0.6 source); see [games/eldewrito.md](games/eldewrito.md#open).
- TOXIKK with players on real game clients, Arch Rivals, mods and custom maps; see
  [games/toxikk.md](games/toxikk.md#open).
- GameTracker and GameBanana: terms of use not confirmed; these image sources are therefore
  low priority and can be disabled individually.
