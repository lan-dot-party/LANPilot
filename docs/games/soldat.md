# Soldat

| Game | Adapter | State |
|---|---|---|
| Soldat (1.7.1) | `soldat` | implemented, verified against a real server with bots, without people |

Measured on 2027-01-01 with the Linux server 2.8.2 (game 1.7.1) as LinuxGSM installs it. Bytes and examples:
[../protocols/soldat.md](../protocols/soldat.md). Soldat 2 is another game, and the open-source successor OpenSoldat was not tried.

The server has an admin console on its game port (TCP 23073). It needs `Admin_Password` in the section `[NETWORK]` of `soldat.ini`; without one the server
does not start.

- **The password and everything else cross the network in clear text.** A wrong password closes the connection; no ban was seen. LANPilot sends a wrong one only once.
- **Status:** map, game type, people and places. The server does not tell its own name, so the one you give it in LANPilot has to do. Its answer has a field
  for "players need a password" that was 1 without one as well, so LANPilot does not show it. Bots are not counted as players; LANPilot tells them by the address `0.0.0.0`.
- **Maps:** the server cannot list them. LANPilot offers the 97 that come with it, and another one once it has seen it running or announced as the next. Every map was loaded
  once in the game type its name stands for (`ctf_`, `htf_`, `inf_`); the others belong to Deathmatch, Pointmatch, Teammatch and Rambomatch, and were all loaded in the first and a part of them
  in the other three.
- **A map change takes three to six seconds**: the server shows the result first. It says at once if it does not have the map. Names are case-sensitive on Linux.
- **Another game type** (`/gamemode`) begins at once with the first map of the server's own list, and the map you chose follows a few seconds later. The server
  **makes spectators of the bots**; LANPilot puts them back into the teams. Whether people have to choose a team again was not seen.
- **Restart the match** is `/restart`, which loads the running map again. There is no other kind of restart.
- **Score limit** (kills, points or flags): counts at once; two flags ended a match with a limit of 2. Every game type has its own, and a change of the game type brings back the one
  in `soldat.ini`. LANPilot does not offer 0, because the match then ended as soon as it began and stood still.
- **Time limit:** the match that runs keeps its time, and the new limit counts from the next map on; LANPilot says so. 0 is no limit. At a limit of one minute the match ended
  after a minute, and the next map came.
- **Bots:** LANPilot adds and removes them (`/addbot1`, `/kick`) and spreads them over Alpha and Bravo in team games. They stay when the map changes. Their skill is `Difficulty` in
  `soldat.ini`, and no command changes it.
- **No map rotation in LANPilot:** the server plays the list in `mapslist.txt`. `/addmap` and `/delmap` change it, also in the file, but no command shows it, so LANPilot could not tell
  what it would replace. The next map is on the server page.
- **Kick and ban** take the number of a player. The commands take names as well and hit everybody who fits, so LANPilot refuses if somebody has the number as a name. A ban lasts
  30 days. Both were tried on bots only.
- **Message:** `/say`. The server sends it the way it sends its own notices (read in the program); it was not seen in the game. LANPilot writes umlauts as two letters.
- **Console:** the server carries out a line only if it begins with a slash, so LANPilot adds one. The only exception, `SHUTDOWN`, ends the server; with the slash nothing happens.
- **Not found by the LAN scan:** the server answers nothing on UDP without a player's connection.
- The test server ran with `Connection=LAN`, `Lobby_Register=0` and `ASE_Register=0`. In seven minutes it talked to nobody outside but Steam (TCP).

**Not tried:** real players, their rows in the list, kicking and banning them, and the server for Windows.
