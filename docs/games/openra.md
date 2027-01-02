# OpenRA

| Game | Adapter | State |
|---|---|---|
| OpenRA: Red Alert | `openra_ra` | implemented, verified against a real server with the real game and with bots |
| OpenRA: Tiberian Dawn | `openra_cnc` | implemented, verified against a real server with test clients |
| OpenRA: Dune 2000 | `openra_d2k` | implemented, verified against a real server with test clients |

Measured on 2027-01-01 with the Linux servers of release-20250330, Red Alert as LinuxGSM installs it. Red Alert also with release-20231010 and with playtest-20261026,
which the next release will resemble. Bytes and examples: [../protocols/openra.md](../protocols/openra.md).

There is no remote console and no password for administrators. **Whoever joins an empty server first is the host** and decides about the map, the options, the bots and the start. So LANPilot
joins, as a spectator called "LANPilot", and stays in the lobby.

## Setting up the server

```
Server.ListenPort=1234  Server.Password=…  Server.QueryMapRepository=False  Server.EnableSingleplayer=True
```

- **LANPilot has to be there first.** Start the server, then look at it in LANPilot before you tell the players. If somebody else is the host, LANPilot shows who, and only watches and writes
  messages. It becomes the host when that one leaves, makes it the host in the lobby, or after the next match.
- `Server.Password` is the password for everybody, if there is one.
- **`Server.QueryMapRepository=False`** makes the server tell which maps it has, those in its folders. With the default (`True`) it takes any map and looks for unknown ones on the internet; LANPilot then offers the
  maps of release-20250330, and the server refuses the few that have changed in another release. `Server.MapPool` limits the maps in both cases. Servers before 2025 never tell their maps, and
  LANPilot only shows the one that is loaded.
- `Server.RequireAuthentication` and `Server.ProfileIDWhitelist` ask for an account of the game's forum, which LANPilot does not have.
- `Server.EnableSingleplayer=False`: a match needs two people.
- While a match runs, LANPilot needs UDP 35891 to see the server.

## What players notice

- LANPilot stands in the lobby as host and spectator, without taking a place. **The match starts by itself as soon as all players are ready.** Players choose their colour, side, team and place on the
  map themselves. They cannot change map, options or bots, because that is for the host; they ask whoever operates LANPilot.
- An operator can hand over: `make_admin <number>` in the console. That player is then the host until they leave or the next match is over.
- When a match starts, the lobby says that LANPilot has left, and one of the players becomes the host. This is how it should be: every client that is part of a match has to send something for each moment of it, or the
  game stops for all. The server removes clients that lack the map before it starts, and LANPilot always says that it lacks it. If a host has LANPilot removed, it stays away for ten minutes.
- After the match, when everybody has left it, the server starts a new lobby within about five seconds, with its first map and standard options. LANPilot tries to join every second; in
  the tests it was back within a second of the new lobby. It then puts **map, options and bots of the last match** back, or the next map of the rotation.

## Facts

- **Status:** in the lobby from the lobby itself; while a match runs from the beacon the game finds servers in the LAN with: players, bots, teams, map. The server takes no connections then, so map, bots, kick, chat and console
  have to wait. There is no score.
- **Maps** have a key of 40 digits, a checksum. LANPilot knows the titles of the 83, 80 and 43 maps of release-20250330 with their number of places, all loaded once. Of the playtest's 83 maps for Red Alert, 78
  had the same key. The title of any other map is learned when it is loaded. A map change takes a tenth of a second and makes everybody "not ready".
- **No restart:** nobody can end a match from outside.
- **Options** (console): `option` shows them all, `option <name> <value>` sets one. Measured for Red Alert: `gamespeed` slowest, slower, default, fast, faster, fastest; `timelimit` 0, 10, 20, 30, 40, 60, 90
  (minutes); `startingcash` 2500, 5000, 10000, 20000; `techlevel` infantryonly, low, medium, nosuperweapons, unrestricted; `startingunits` none, light, heavy; most others True or False (`fog`,
  `explored`, `crates`, `shortgame`, `cheats` …). The server says if it does not take a value.
- **Bots** are chosen by kind, not by strength: Rush, Normal, Turtle and Naval; Cabal, Watson and HAL 9001; Omnius, Vidious and Gladius. The computer of one of the players plays them, so LANPilot hands them to a player
  when the match starts. It always leaves one place free, because nobody could play otherwise; further bots wait for a larger map. Some maps admit none.
- **Map rotation:** the game has none. LANPilot loads the next map when a new lobby opens.
- **Kick** works in the lobby only, and the player can come back. **Ban** keeps the player's address out until everybody has left or the next match is over; then the server forgets it. `Server.Ban` is the lasting one.
- **Chat:** five messages in five seconds, then the server takes none for fifteen.
- **Console:** LANPilot only passes on commands that it can check, because the server ends on some malformed ones, whoever sends them. Numbers of players are those of the lobby; `kick 99 False` tells whether there is one.
- **LAN scan:** found by broadcast. Each game is found by its own adapter only.
- The password crosses the network in clear text. LANPilot sends a wrong one only once.
- The test server ran with `Server.AdvertiseOnline=False`. In the first 90 seconds it talked to nobody outside.

**Tried with the real game** (two clients of Red Alert, on a virtual screen): the lobby, chat, map, options, bots that build a base, the start, two matches, the next lobby, the ban.

**Not tried:** a match up to its regular end, people who hurry to be the first in the next lobby, maps that are not part of the game, servers for Windows, other mods (they need an adapter of their own).
