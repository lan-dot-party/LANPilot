# Battlefield 1942, Battlefield Vietnam

| Game | Adapter | State |
|---|---|---|
| Battlefield 1942, The Road to Rome, Secret Weapons | `bf1942` | implemented, verified against a real server with bots, without people |
| Battlefield Vietnam, WWII Mod | `bfvietnam` | the same |

Measured on 2027-01-01 with the Linux servers 1.612 and 1.21 as LinuxGSM installs them. Bytes and examples:
[../protocols/battlefield.md](../protocols/battlefield.md).

Both servers have the same remote console, off by default. Add this line to `adminsettings.con` in the `settings` folder of the game's mod
(`mods/bf1942/settings`, `mods/bfvietnam/settings`) and start the server again:

```
admin.enableRemoteConsole <user> <password> 4711
```

- User name and password: at most 31 characters each, no blanks. **Both cross the network almost in clear text**, as does everything else. Use them for nothing else, and do
  not open the port to the internet. Version 1.3 of Battlefield 1942 and older could be crashed over this port without a password.
- The server writes `adminsettings.con` anew with every map, with the line in it.
- **The login fails now and then although the password is right** (a mistake of the server; with long passwords up to every tenth time). LANPilot sees that beforehand and
  waits a second for another try: 120 logins out of 120 worked.
- **Status:** from the GameSpy query on UDP 23000 (`game.gameSpyPort`), without a password. **Bots are not counted**, they are only in the list of players.
- **While the server loads a map, 10 to 20 seconds, it answers nothing at all**; the console closes. About eleven seconds pass between the order and the loading.
- **Maps:** first the lines of `maplist.con`, each with a game type and a mod, then the other maps that come with the server. It loads those as well, which no guide mentions; LinuxGSM's
  list for Battlefield 1942 has one map, and with that list maps of the expansions were loaded, too. Names with blanks are left out.
- Each of these maps was loaded once in every game type it has files for: 116 times in Battlefield 1942, 38 times in Battlefield Vietnam, 23 to 39 seconds each. Players need the
  expansion or mod a map belongs to; LANPilot shows it behind the name.
- **The server ignores a map it does not have without a word.** LANPilot therefore waits until the status says that the round has ended, and reports it if that does not happen within two
  seconds. One of the 38 changes in Battlefield Vietnam was lost like that (`ia_drang`, while several test programs were connected); later ones with the same map worked.
- Battlefield Vietnam names the running map by its title (`HUE 1968` for `hue`). LANPilot knows the titles of the maps that come with the game; of other maps it shows the
  title, without picking them out in the map list.
- Maps of a mod that does not come with the game are listed with its name in front (`DesertCombat/…`). No such mod was tried.
- **Restart the match** is `admin.restartMap`, the round starts again. **Reload the level** loads the running map again.
- **Map rotation:** LANPilot names the next map with `admin.setNextLevel` after every map change. The server cannot tell what it was told, so LANPilot remembers it until the
  console closes, which is when a map is loaded. The order survives the rounds and need not be in `maplist.con`; behind a map that is not, the server starts at the top of its list. In both games it was seen to come after the
  three rounds the server plays on each map, each ended by the time limit.
- **Time limit:** `admin.timeLimit`, for one round, in seconds; LANPilot shows minutes. A limit that has already passed ends the round at once. With the next map the
  server's own value is back (`game.serverGameTime`, in minutes), and LANPilot sets the limit again.
- **No score limit:** the server takes `admin.scoreLimit`, but in Co-op nothing happened at 1, with soldiers falling for more than two minutes. The other game types cannot be tried without
  people.
- **Players:** number, name and bots from the console, in Battlefield Vietnam also the team; points, ping and team of people from the GameSpy query, matched by name. Nobody played on the test servers: the form of these lines was read in the servers' programs.
- **Kick and ban** by the player's number; neither takes a reason. The ban is for the address and lasts for ever. There is another command for the CD key, but people without a key
  of their own may share one. Bans are lifted in the console: `admin.listBannedAddresses`, `admin.removeAddressFromBanList <address>`.
  **Not tried with people.** The commands have no effect on bots.
- **Bots** play in Co-op only. Number and skill are settings of `serversettings.con` (`game.serverCoopCpu`, `game.serverCoopAiSkill`) that the remote console may not touch, so LANPilot does
  not offer them.
- **Message to everyone:** `game.sayAll`. Letters outside Western Europe become `?`, double quotes single ones.
- **Console:** the server does not list its commands; LANPilot brings those the two programs allow for the remote console. The two that switch the console off or change its
  password are refused.
- **LAN scan:** the GameSpy query as a broadcast to UDP 23000 to 23009.
- **In LAN mode** (`game.serverInternet 0`) neither server sent anything to the internet in 15 minutes of recording.
- **Memory:** 0.1 GB each, 0.2 GB on disk.

`BattlefieldSimulator` in [`testing/battlefield.py`](../../src/lanpilot/testing/battlefield.py) answers like the measured servers.
