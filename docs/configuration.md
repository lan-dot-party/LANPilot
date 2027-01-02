# Configuration

LANPilot reads its settings from a TOML file and from environment variables.

- **File:** the one given with `--config`, else `$LANPILOT_CONFIG`, else
  `/etc/lanpilot/lanpilot.toml` if it exists.
- **Environment:** `LANPILOT_<KEY>` for top-level settings and `LANPILOT_<SECTION>__<KEY>`
  (two underscores) for settings in a section, for example `LANPILOT_SERVER__PORT=9100`.
  Lists are comma separated. Environment variables override the file; empty ones are
  ignored. The packaged service also reads `/etc/lanpilot/lanpilot.env` if present.

`lanpilot config show` prints what is in effect, with secrets masked. Unknown settings
are rejected, so a typing error does not go unnoticed. Restart the service after a change.

## Settings

### Top level

| Key | Meaning | Default |
|---|---|---|
| `data_dir` | directory for the database and the map image cache | `/var/lib/lanpilot` |
| `secret_key_file` | file with the key that encrypts game server passwords; must be readable by the service user only | – |
| `secret_key` | the key itself, as an alternative to the file (meant for the environment) | – |
| `log_level` | `debug`, `info`, `warning` or `error` | `info` |
| `auto_migrate` | bring the database to the current schema when the service starts | `true` |
| `enable_demo_adapter` | offer a simulated game server for trying LANPilot out | `false` |
| `enable_console` | let administrators send raw console commands to game servers (each one is recorded in the audit log) | `false` |
| `default_language` | language of the user interface (`en` or `de`) when neither the user (under "Account") nor the browser chooses one of them | `en` |

Exactly one of `secret_key_file` and `secret_key` must be set. Create a key with
`lanpilot secret generate-key --output <file>`; the packages do this at installation.
**Losing the key means entering every game server password again.**

### `[server]`

| Key | Meaning | Default |
|---|---|---|
| `public_url` | the address under which users reach LANPilot, as typed into the browser | required |
| `bind` | address LANPilot listens on | `127.0.0.1` |
| `port` | port LANPilot listens on | `9030` |
| `allowed_hosts` | further host names or IPs under which LANPilot may be reached | none |
| `trusted_proxies` | IPs or networks of reverse proxies whose `X-Forwarded-*` headers are trusted | `127.0.0.1` |
| `allow_insecure_http` | allow an `http://` `public_url` while `bind` is not a loopback address | `false` |

`public_url` decides several things:

- LANPilot answers only requests whose `Host` is the one in `public_url` or one of
  `allowed_hosts`. Everything else gets "400 Invalid Host header".
- Requests that change something must come from pages of that address.
- With `https://` the session cookie is marked `Secure`. With `http://` it is not, and
  every page shows a warning, because passwords then travel unencrypted. LANPilot then also
  refuses to start if `bind` is reachable from other machines (anything but `127.0.0.1`,
  `::1` or `localhost`), unless `allow_insecure_http = true` says this is intended; and
  sessions end 12 hours after sign-in at the latest, whatever `session_lifetime_hours` says.
- A path, as in `https://tools.example.lan/lanpilot`, means LANPilot is served from that
  sub-path.

### `[auth]`

| Key | Meaning | Default |
|---|---|---|
| `session_idle_minutes` | a session ends after this much inactivity | `720` (12 hours) |
| `session_lifetime_hours` | a session ends this long after sign-in in any case | `168` (7 days; at most 12 hours with an `http://` `public_url`) |

### `[polling]`

| Key | Meaning | Default |
|---|---|---|
| `interval_seconds` | how often each game server is asked for its status | `10` |
| `timeout_seconds` | how long LANPilot waits for an answer | `8` |

Servers that do not answer are asked less often, up to six times the interval.

### `[images]`

| Key | Meaning | Default |
|---|---|---|
| `online` | look for map images on the internet | `true` |
| `sources` | which sources to ask, in this order | `["steam_workshop", "gamebanana", "gametracker", "tmx", "unreal_archive", "liandri", "steam_store"]` |
| `retry_days` | after no source had an image, wait this long before asking again | `7` |

The stock maps of TOXIKK and some maps no online source has a picture of come with one; those are
shown whatever is set here. With `online` on, LANPilot looks for images of all maps of every server
by itself, the current maps first. On a new server with hundreds of maps that takes a few minutes.
Administrators can ask again for all missing images of a server on its map image page,
and `lanpilot images prefetch` does the same for every server from the command line, for
example before a LAN party without internet. Found images are stored in the data
directory and shown from there; the internet is only needed while looking.

| Source | What it has | Used for |
|---|---|---|
| `steam_workshop` | the preview image of a Steam Workshop item | maps whose server reports the workshop id |
| `gamebanana` | screenshots of community maps | custom maps whose name matches an upload exactly |
| `gametracker` | 160×120 thumbnails of stock and popular maps | maps of the Valve games, Quake III Arena, Call of Duty, Enemy Territory, Soldier of Fortune II and Medal of Honor |
| `tmx` | TrackMania Exchange screenshots (320×240) or thumbnails | Trackmania tracks, found by their unique id |
| `unreal_archive` | screenshots of maps uploaded to Unreal Archive | Unreal Tournament maps, looked up in an index shipped with LANPilot; mostly community maps, few stock maps |
| `liandri` | screenshots from the Liandri Archives (the Unreal wiki) | Unreal Tournament stock maps, looked up in an index shipped with LANPilot; the wiki has hardly any community maps |
| `steam_store` | the header image of a game's or expansion's Steam store page | games whose "map" is the game edition, such as Factorio and Factorio: Space Age |

GameBanana is not asked for stock maps, because it holds remakes, not the originals. The
terms of use of GameBanana and GameTracker have not been confirmed; leave them out of
`sources` if that matters to you. Requests go only to the hosts of the configured sources,
over HTTPS, without following redirects; every image is decoded and encoded again before it
is stored. An image an administrator removes is not fetched again automatically.

### `[scan]`

| Key | Meaning | Default |
|---|---|---|
| `networks` | IPv4 networks the LAN scan looks in, e.g. `["192.168.1.0/24"]`; empty: no scan | empty |
| `timeout_seconds` | how long a scan waits for answers to its broadcasts | `2` |

Administrators start a scan under "Server setup" → "Scan the network" (or with
`lanpilot scan`); it runs once, never in the background, and takes a few seconds. It
finds Counter-Strike 1.5 and 1.6, CS:Source, CS:GO, CS2, the other GoldSrc and Source games
(Half-Life DM, also the version without Steam, TFC, Day of Defeat, Opposing Force, Condition Zero, DoD: Source, HL2:
Deathmatch, TF2; Ricochet, Deathmatch Classic, Sven Co-op, Natural Selection, The Specialists, Action
Half-Life, BrainBread, Base Defense, Vampire Slayer; Garry's Mod, Left 4 Dead 1 and 2, Insurgency, Day
of Infamy, Black Mesa, Half-Life Deathmatch: Source, No More Room in Hell, Zombie Panic! Source, Fistful of
Frags, Team Fortress 2 Classified, Codename CURE, Dystopia, Empires, IOSoccer, Jabroni
Brawl: Episode 3, Military Conflict: Vietnam, Pirates, Vikings and Knights II, SourceForts Classic, Zombie
Master: Reborn, BrainBread 2, Action: Source), TrackMania Forever, TrackMania
Original/Sunrise/Nations ESWC, UT99, UT2004, UT3, Unreal Tournament 4, Killing Floor 2, Chivalry: Medieval Warfare, Natural Selection 2, NS2: Combat, Battlefield 1942, Battlefield Vietnam, San Andreas Multiplayer, open.mp, Multi Theft Auto, Teeworlds, OpenRA, Project CARS, Quake III Arena, Call of Duty (1, United
Offensive, 2, 4, World at War), Return to Castle Wolfenstein, Enemy Territory, ET: Legacy, Soldier of Fortune II,
Medal of Honor: Allied Assault, Quake II, QuakeWorld, Quake Live, Warfork, Xonotic, Minecraft (with `enable-query=true`), ARK, Avorion, Colony Survival, Conan Exiles, Luanti, Necesse, Project Zomboid, Rust, Insurgency: Sandstorm, Operation: Harsh Doorstop, MORDHAU, Soulmask, Squad 44, The Front, Arma Reforger, 7 Days to Die, Satisfactory, Wurm Unlimited, ElDewrito and TOXIKK servers without a password and lists
name, game, game type and address; "Add" opens the server form with these values, and the
passwords are entered there.

The scan sends broadcasts, so LANPilot must be in the same network segment as the game
servers (a router does not forward them). Unreal Tournament 3, TOXIKK and Chivalry in LAN mode answer only to UDP
port 14001; the scan uses that port for a moment, which also works while such a server runs on
the LANPilot host. The status of the last two needs the same: their answers are broadcasts to that port. Unreal Tournament 4
does the same with UDP port 14808.

## Examples

Behind a reverse proxy on the same machine (the usual setup):

```toml
data_dir = "/var/lib/lanpilot"
secret_key_file = "/etc/lanpilot/secret.key"

[server]
public_url = "https://lanpilot.example.lan"
```

Directly reachable in the LAN, without TLS:

```toml
data_dir = "/var/lib/lanpilot"
secret_key_file = "/etc/lanpilot/secret.key"

[server]
public_url = "http://192.168.1.10:9030"
bind = "0.0.0.0"
allow_insecure_http = true
trusted_proxies = []
```

## Accounts and roles

| Role | May |
|---|---|
| `viewer` | see servers, maps, players and their status |
| `operator` | also change maps, read a server's map list again, restart matches, reload levels and kick players |
| `admin` | also ban players; manage users, servers and map images; scan the network; read the audit log; use the console (only with `enable_console`) |

The first administrator is created on the command line (`lanpilot user create NAME`,
optionally `--role viewer|operator|admin`; the default is `admin`), further accounts in the
web interface under "Users". Passwords have at least 10 characters. Each user chooses the
language of the interface (English, German, or as the browser prefers) on the "Account"
page.

**Console.** With `enable_console = true` (and a restart), administrators find a "Console"
link on the page of every server whose game has one (all but the Trackmania games). Commands go to the server as they are and are recorded in the
audit log; a command that sets a password is recorded without its arguments.
While you type, LANPilot suggests commands with a short description; the arrow keys and Enter, or Tab,
take one. "All commands" below the field shows everything the server's console knows, with a search.

## Game servers and their passwords

Remote-control passwords are stored encrypted and are never shown again. They are tied to
the server's game, host and port: after changing host or port, enter the password again.

The remote-control protocols of the games (RCON, XML-RPC, WebAdmin) send their passwords
**unencrypted** over the network. Use a dedicated password per server and keep game servers
and LANPilot in a network you trust.
