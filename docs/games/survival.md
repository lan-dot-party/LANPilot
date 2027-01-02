# Survival and building games: 7 Days to Die, ARK, Avorion, Colony Survival, Conan Exiles, Eco, HumanitZ, Luanti, Necesse, Palworld, Project Zomboid, Rust, Satisfactory, Soulmask, The Front, The Isle, Vintage Story, Wurm Unlimited

| Game | Adapter | State |
|---|---|---|
| 7 Days to Die | `sevendays` | implemented, verified against a real server without players |
| ARK: Survival Evolved | `ark` | implemented, verified against a real server without players |
| Avorion | `avorion` | implemented, verified against a real server without players |
| Colony Survival | `colonysurvival` | implemented, verified against a real server with test clients |
| Conan Exiles | `conan` | implemented, verified against a real server without players |
| Eco | `eco` | implemented, verified against a real server without players |
| HumanitZ | `humanitz` | implemented, verified against a real server without players |
| Luanti (Minetest) | `luanti` | implemented, verified against real servers with test clients |
| Necesse | `necesse` | implemented, verified against a real server with test clients |
| Palworld | `palworld` | implemented, verified against a real server without players |
| Project Zomboid | `zomboid` | implemented, verified against a real server without players |
| Rust | `rust` | implemented, verified against a real server without players |
| Satisfactory | `satisfactory` | implemented, verified against a real server without players; no list of players |
| Soulmask | `soulmask` | implemented, verified against a real server without players |
| The Front | `thefront` | implemented, verified against a real server without players; no list of players |
| The Isle | `theisle` | implemented, verified against a real server without players |
| Vintage Story | `vintagestory` | implemented, verified against real servers with test clients |
| Wurm Unlimited | `wurm` | implemented, verified against a real server without players |

Measured on 2026-12-31 on Linux: ARK 361.7, Avorion 2.6, Conan Exiles (Enhanced, Unreal Engine 5), Palworld 1.1.1, Project Zomboid 42.23.0, Rust 2638, HumanitZ (build 50), Soulmask 1.1.15, The Isle: Evrima (build of December 2026), The Front 1.5.10; on 2027-01-01: 7 Days to Die 3.5.0, Eco 0.14.3.3,
Satisfactory (build 588266). Bytes and examples: [../protocols/survival.md](../protocols/survival.md), for the last three
[sevendays.md](../protocols/sevendays.md), [eco.md](../protocols/eco.md) and [satisfactory.md](../protocols/satisfactory.md).

**Not tried: everything that needs a player on the server.** The games need an account that owns them. How the list of players looks was read in the
servers' programs (7 Days to Die, ARK, Avorion, Conan Exiles, Eco, HumanitZ, Project Zomboid, Rust, Soulmask, The Isle) or in the documentation (Palworld); kick and ban were only tried on
people who were not there.

## What they have in common

- **One world per server** and no command to load another one, except on Satisfactory. The world is the only entry of the map list, which shows whether the
  remote control works, and which can carry a picture of your own. No game types, bots, limits or map rotation.
- **Restart** ends the server. Tick "The server is started again automatically when it ends" in LANPilot only if something starts it
  again: systemd with `Restart=always`, a container's restart policy or a loop:

  ```bash
  while true; do ./start-server.sh; sleep 5; done
  ```

  Measured with such a loop on a slow machine: Avorion was back after 14 seconds, Palworld after 38, Project Zomboid after three
  minutes, Rust after 36 seconds, ARK after four minutes, Conan Exiles after six, HumanitZ after 48 seconds, Soulmask after five minutes, Satisfactory after 72 seconds, 7 Days to Die after two and a half minutes, Eco after four minutes, Necesse after 33 seconds, Luanti after six, Vintage Story after 79. LANPilot does not end the server from the console.
- **Status without a password** on all but Palworld, HumanitZ, Luanti, Satisfactory and Vintage Story. If the query does not answer, LANPilot asks the remote console instead,
  and tries the query again after a minute.
- The passwords travel in clear text (not on Luanti), and the remote control has full power over the server: keep its port away from the players' network
  if you can.

## 7 Days to Die

`serverconfig.xml`, then restart the server:

```xml
<property name="TelnetEnabled"  value="true"/>
<property name="TelnetPort"     value="8081"/>
<property name="TelnetPassword" value="<password>"/>
```

- Without a `TelnetPassword` the console takes only connections from its own computer.
- The **status** comes from the game port (TCP 26900, `ServerPort`), without a password. If nothing answers there, LANPilot asks the console.
- **Kick and ban** by the number the player has in the world. A ban lasts 100 years; lift it with `ban remove <user id>`, `ban list` shows the ids.
- **Message** to everyone in the chat. All letters arrive.
- **Console:** LANPilot switches the server's log off for its own connection, so that only answers appear. The list of commands comes from the server.
- **Restart:** LANPilot saves the world, then ends the server.
- **LAN scan:** the same search the game uses, UDP 11000. Of several servers on one computer it finds only one. The telnet port is not part of
  the answer, so check it in the form.
- After ten wrong passwords the server blocks the address for ten seconds. LANPilot asks only once.
- `ServerVisibility` 0 keeps the server out of the public list. Recorded for ten minutes like that: one connection to Steam (TCP 27019), no UDP. At its start it still wants an identity from Epic, and ends if it gets none;
  that happened in this test. `crossplatform=None` in `platform.cfg` together with `EACEnabled` false started it without; whether players can join such a
  server was not tried.
- **Memory:** 2 to 3 GB with the world Navezgane and nobody on it.

## ARK: Survival Evolved

`GameUserSettings.ini`, section `[ServerSettings]`, then restart the server:

```
RCONEnabled=True
RCONPort=27020
ServerAdminPassword=<password>
```

- LANPilot asks UDP 27015 for the status, the port of `-QueryPort`.
- **The server says "Kicked" and "Banned" for anybody**, there or not. LANPilot looks into the list of players first. Lift a ban with
  `UnbanPlayer <id>` in the console. The game takes no reasons.
- **Message** in the chat (`ServerChat`). Letters outside ASCII arrive broken, so LANPilot writes ä as ae and leaves out what has no
  such spelling. `Broadcast` opens a window that everybody has to close; it is left to the console.
- **Restart:** LANPilot saves the world, then ends the server.
- **Memory:** 5 GB on an empty island, and three minutes to start.
- There is no LAN mode: the server reports to Steam, so give it a password (`ServerPassword`).
- **LAN scan:** the Steam query as a broadcast to UDP 27015. The test server was found.
- ARK: Survival Ascended has no server for Linux and was not tried.

## Avorion

`server.ini` in the galaxy's folder, **while the server is stopped** (it writes the file again when it ends):

```
rconIp=0.0.0.0
rconPassword=<password>
rconPort=27015
```

- LANPilot asks UDP 27003 for the status, the port of the game's LAN browser. It is another one only if the server starts with `--query-port`.
- **The name in LANPilot is the `description`** from `server.ini`: the server does not tell its `name`.
- `isListed=false` keeps the server off the public list. `backups=true`, the default, writes backups to `~/.avorion` of the server's user.
- **Ban** puts the player's Steam id on the blacklist, takes it off the whitelist and throws the player out. Players without Steam have no
  ban button. Lift a ban with `/blacklist -r --id <Steam id>` in the console. The game takes no reasons.
- **Message:** backslashes become `/`, because they start a color, and `"` becomes `'`.
- LANPilot shows no load: `/status` has it, but writes a file on the server every time.
- **LAN scan:** broadcast to UDP 27003. The test server was found.

## Conan Exiles

`ConanSandbox/Saved/Config/LinuxServer/Game.ini`, then restart the server:

```
[RconPlugin]
RconEnabled=1
RconPassword=<password>
RconPort=25575
```

- LANPilot asks UDP 27015 for the status, the port of `-QueryPort`. It calls every server open, also one with a password, so LANPilot shows
  nothing about it.
- **About one command per second.** After 122 commands in 74 seconds the server refused commands and logins for a while; `RconMaxKarma=60`
  is the limit. LANPilot says so, and the status goes on without the console.
- **Kick and ban** by the user id of the game's service, with a reason. Lift a ban with `unbanplayer <id>` in the console.
- **Message** with `broadcast`.
- **Restart:** LANPilot sends `shutdown`. The server needed five minutes to end on a machine that was short of memory, and accepted logins without
  answering in that time. The command `restart` ends it too; LANPilot refuses both in the console.
- **`sql` in the console** works on the world's database: a wrong command destroys the world.
- **Memory:** 8.5 GB on an empty world.
- There is no LAN mode: the server reports to its maker, so give it a password (`ServerPassword` in `ServerSettings.ini`).
- **LAN scan:** the Steam query as a broadcast to UDP 27015, told by the title of the game. The test server was found.

## Eco

`Configs/Network.eco`, then restart the server:

```json
"WebServerPort": 3001,
"RconServerPort": 3002,
"RconPassword": "<password>",
```

- The **status** and the names of the players come from the web server (`/info`), without a password. The server tells no limit of players.
- **Kick and ban** by name, because the server tells nothing else about a player. RCON carries only ASCII and the server takes the next best name if it does not
  find one, so LANPilot offers both only for names of letters, digits, blanks, `.`, `_` and `-` that are not just a number. Lift a ban with
  `manage unban <name>`.
- **Message:** players read "rcon-client has made an announcement" and the text. LANPilot writes ä as ae and turns angle brackets, which would begin a tag, into
  round ones.
- **Console:** commands are those of the chat, for example `manage listusers`. The server closes the connection if its answer is longer than 4096 characters;
  LANPilot says so.
- **Restart** is the maintenance of the game: the server counts down ten seconds, saves and ends. Its exit code is 3, which systemd takes for a failure; use
  `Restart=always`.
- **No LAN scan:** nothing on the server answers a broadcast.
- The server wants an account of Strange Loop Games (`-userToken`). With `-offline` it starts without one.
- On Debian it needs the package `libgdiplus`, and ended without it after loading the mods ("The type initializer for 'Gdip' threw an exception").
- `UPnPEnabled` is on by default and asks the router to open the ports. Switch it off for a LAN party.
- **Memory:** 2 GB with a world of 0.52 km².
- With `PublicServer` false and `-offline` the server still keeps a connection to Steam, and sends a packet to a server of its maker every 40 seconds or so.

## HumanitZ

`GameServerSettings.ini` next to the server's program, then restart the server:

```
RCONEnabled=true
RConPort=8888
RCONPass="<password>"
```

- There is **no status query**: the server registers with Epic's service only. LANPilot reads everything over RCON, does not know the highest number of
  players, and the LAN scan does not find the server.
- **Load:** the server's frames per second. An empty server stands still and then shows thousands.
- **Status** also has the season, the weather and the time in the game.
- **Kick and ban** by the player's id; the game takes no reasons. A name that contains something like a second id gets no buttons. Lift a ban with
  `unban <id>` in the console, `fetchbanned` shows them.
- **Message** with `admin`; `<` and `>` become brackets, because they start formatting.
- **Restart:** LANPilot saves the world, then sends `shutdown`. `RestartNow` was answered with "Restart requested!" on an empty server and did
  nothing. LANPilot refuses both in the console.
- **Console:** the server does not answer commands it does not know; LANPilot says so after five seconds.
- There is no LAN mode: the server reports to its maker. Give it a password (`Password`); `SearchID` is what players look for.
- **Memory:** 4 GB after the start, 2 GB later.

## Palworld

`PalWorldSettings.ini`, then restart the server:

```
AdminPassword="<password>",RESTAPIEnabled=True,RESTAPIPort=8212
```

- LANPilot uses the REST API. RCON is deprecated by the maker, and cuts messages at the first space.
- There is **no console** and **no LAN scan**: the API has no free commands, and nothing on the server answers a broadcast.
- **Load:** frames per second and milliseconds per frame. An idle server shows about 60 and 17.
- **Restart:** LANPilot saves the world, then lets the server count down from three seconds with the message "The server restarts."
- Lifting a ban: `unban` in the API, or the ban list in the server's `Saved` folder. LANPilot has no button for it.
- The server writes a line into its log for every question, so for every status.
- The program was started on a CPU without AVX.

## Project Zomboid

`~/Zomboid/Server/<name>.ini`, then restart the server:

```
RCONPort=27015
RCONPassword=<password>
UPnP=false
```

- `UPnP=true` is the default and asks the router to open the ports: switch it off at a LAN party.
- A server started with `-nosteam` has no status query; LANPilot then reads name, maximum and map over RCON (tried), and the LAN scan does not find it.
- **Kick and ban** by name, with a reason. Names with a double quote cannot be sent and get no buttons. A ban is for the user name; lift it
  with `unbanuser "<name>"`. Administrators can be protected against both.
- **Message to everyone** with `servermsg`; `"` becomes `'`.
- The **command list** is the server's own `help`, in the language of the server's system.
- `RCONPort` has the same default as the game port of Source servers.
- **LAN scan:** the Steam query as a broadcast to UDP 16261. The test server was found.

## Rust

Start parameters: `+rcon.web 1 +rcon.port 28016 +rcon.password <password>`.

- **The password is part of an address.** Use letters, digits and simple punctuation, no spaces, `/`, `?`, `#` or `%`. The server switches RCON
  off for passwords like `password` or `changeme`.
- **After five wrong passwords the server bans the address for five minutes**, even with the right one (read in the server's program). LANPilot tries a refused
  password again only after ten minutes. If the right password is refused, wait five minutes, then save the server's settings in LANPilot again.
- The **query port** is 28017 unless `server.queryport` is set; with 0 it is the game port.
- **Load:** the server's frames per second, from `serverinfo`.
- **Kick and ban** by Steam id, with a reason. The game announces both in the chat. Lift a ban with `unban <Steam id>`.
- **Console:** Rust does not answer commands it does not know; LANPilot says so. `quit` and `restart` are refused.
- **Command list** from `find .`, 2440 entries. The answer has the values of all variables, some of them secret; LANPilot cuts the
  text off at the first parenthesis, so a few descriptions end early.
- A new map takes minutes, and the server uploads it with a picture to its maker. There is no LAN mode: the server
  shows up in the public list.
- **LAN scan:** the Steam query as a broadcast to UDP 28015–28017. The test server was found.

## Satisfactory

Nothing to configure: the API is always on, at the game port (TCP 7777). Claim the server once in the game ("Server Manager") and choose an admin password there; LANPilot
needs that one, not the password for players.

- **The map list holds the saved games.** "Change map" saves the running game as `LANPilot_…`, then goes on at the newest save of the chosen one. Without
  that save, everything since the last one would be lost.
- **Loading takes its time**, 50 seconds on the slow test computer, and the server answers nothing while it does. LANPilot shows it as unreachable until then.
- **No players, kick, ban or messages**: the API tells only how many people play.
- **Console:** `RunCommand` of the API. It reads and sets variables such as `FG.AutosaveInterval` and knows a few commands; there is no list, so LANPilot brings a short one.
- **Load:** the average tick rate. An idle server shows 30.
- **Restart:** LANPilot saves the game, then ends the server, which loads the same game again.
- **LAN scan:** the query on UDP 7777 as a broadcast.
- The connection is encrypted, but the certificate is the server's own and not checked: somebody who can pose as the server gets the password.
- New games are made in the game, not in LANPilot.
- **Memory:** 3 GB with a new game.
- Recorded for seven minutes: nothing left the network. The game has no public list of servers.

## Soulmask

Start parameters: `-rconpsw=<password> -rconport=19000 -rconaddr=0.0.0.0`. LinuxGSM sets none of them. In `WS/Saved/Config/LinuxServer/Engine.ini`, while
the server is stopped:

```
[Server.SafeIP]
IP=<address of LANPilot>
```

- **Without that entry RCON does not answer**: the server accepts the connection and closes it, and LANPilot says "The RCON connection was closed by the
  server". `Update_RconClientAddress 1 <address>` in the server's local console adds an address until the next restart.
- LANPilot asks UDP 27015 for the status, the port of `-QueryPort`.
- **There is no kick.** Ban puts the account on the list of blocked ones; whether that also throws out somebody who is playing could not be tried. Lift a
  ban with `Update_ServerPermissionList 1 0 <account>` in the console, `List_ServerPermissionList` shows the lists.
- **Message** with `SayToSystemChannel`.
- **Long answers come in pages**; LANPilot asks for all of them and puts them together.
- **Restart** with `SaveAndExit 1`, which saves the world. LANPilot refuses it in the console.
- **Memory:** 9 GB on an empty world, and four to five minutes to start.
- There is no LAN mode: the server reports to Steam, so give it a password (`-PSW`).
- **LAN scan:** the Steam query as a broadcast to UDP 27015. The test server was found.

## The Front

The remote control is a service port that no guide mentions. Add to the server's command line:

```
-OperationAddr=0.0.0.0:5003
```

- With the usual `-ShutDownServicePort=5003` alone the server opens the port for its own machine only.
- **There is no password.** Everybody who reaches the port can end the server, so let the firewall admit only LANPilot's address.
- **The server serves one connection at a time.** LANPilot closes its own after every command. While another program holds one, LANPilot says that the server does not
  greet it. A line of 1000 characters leaves the port dead until the server is started again; LANPilot only sends short ones.
- **Status:** name, PvP or PvE and the password flag from the Steam query, players and places from the service port. If only the Steam query answers, the number of
  places is missing, because the query says 200 on every server.
- **No list of players**, so no kick button and no ban. In the console: `acct kick <account>`; the server says "ok" for anybody. No command for a message was found either.
- **Restart:** the command `shutdown` saves the world and ends the server.
- **Console:** `queue`, `stat`, `save`, `acct`, `exec`. LANPilot refuses `shutdown`, `exec exit`, `exec quit` and `exec servertravel`; the last one left the test server without an answer
  for good.
- There is no LAN mode. Give it a password (`-ServerPassword`).
- **LAN scan:** the Steam query as a broadcast to UDP 27015. The test server was found on its own port.
- **Memory:** 8 GB without players, and about four minutes to start on a slow machine.

## The Isle

The Evrima version. `TheIsle/Saved/Config/LinuxServer/Game.ini`, then restart the server:

```
[/Script/TheIsle.TIGameSession]
bRconEnabled=true
RconPassword=<password>
RconPort=8888
```

- There is **no status query**: the server registers with Epic's service only. LANPilot reads everything over RCON, and the LAN scan does not find the server.
- **An address that has logged in once can control the server without a password until the server restarts.** So everything on LANPilot's machine can,
  and a wrong password in LANPilot goes unnoticed for as long.
- **Kick and ban** by the player's id. The server ignores a kick without a reason, so LANPilot always sends one ("Removed by an administrator" if none is
  given). It never says whether a kick worked. Lift a ban with `unban <id>` in the console.
- **Message** to everyone with `announce`.
- **Restart:** LANPilot saves the world, then sends the engine's command `exit`. The game has no command of its own for it.
- **Console:** the game's commands are numbers. LANPilot gives them the names the server's log uses, such as `announce Hello` or `setgrowthmultiplier 2`; arguments
  are separated by commas. `command <text>` runs a command of the engine; `command exit` is refused.
- `serverdetails` shows the join password. LANPilot leaves it out.
- There is no LAN mode, and the server needs the internet to start its session. Give it a password (`bServerPassword=true`, `ServerPassword`).
- **Memory:** 1.6 GB without players.

## Wurm Unlimited

Server 1.9.1.5, measured on 2027-01-01. Bytes and examples: [../protocols/wurm.md](../protocols/wurm.md).

The server has an interface for other programs, Java RMI, which is off by default. Start the server once, end it, then:

1. In `wurm.ini` of the world (`Creative/wurm.ini`), add `USE_INCOMING_RMI=true`.
2. Choose the password, which is **empty** at first, so that everybody who reaches the port owns the server:
   `sqlite3 Creative/sqlite/wurmlogin.db "UPDATE SERVERS SET INTRASERVERPASSWORD='<password>' WHERE LOCAL=1"`
3. `ip` has to be an address LANPilot reaches, not `0.0.0.0` or `127.0.0.1`.

LANPilot needs both ports, `rmiport` (7221) and `rmiregport` (7220). The password crosses the network in clear text, and the game's wiki warns against opening these ports to the internet; a firewall should let only LANPilot through.

- **Status:** by the Steam query: name, people, places, version.
- **Players:** names only. The server lists everybody without rights, and the members of a kingdom; LANPilot puts both together. Somebody with rights who belongs to a kingdom players have founded is missing.
- **No kick:** the interface has no method for it. **A ban** marks the account for 30 days and counts when the player comes back; who is online stays. LANPilot cannot lift it, so it ends by itself. It needs a login server (`loginserver=true`, LinuxGSM's default).
- **Message to everyone**, **restart** (if the server is started again automatically): the players are warned, and after 20 seconds the server saves and ends. A start took 21 seconds.
- **No console:** the interface has about 130 methods, but takes no commands.
- **LAN scan:** by the Steam query on UDP 27016. The server logs on to Steam and is in the public list; give it a password.

**Not tried:** real players. A ban was set on an account made for it, and lifted again.

## Colony Survival

Server 0.18.0.11, measured on 2027-01-01. Bytes and examples: [../protocols/colonysurvival.md](../protocols/colonysurvival.md).

The Steam download of the server (app 748090) needs no account, although LinuxGSM asks for one. In the JSON file the server starts with (`+server.config`), under `ServerSettings`:

```json
"ServerGamePort": 27005,
"RCONPassword": "<password>",
"ServerListPublicly": false,
"ServerListLAN": true,
"NetworkType": "SteamNonPublic"
```

With `"NetworkType": "SteamOnline"` and without `ServerListPublicly` the server enters itself in the public list. RCON has no port of its own: it uses the game port, over TCP. Password and commands cross the network in clear text.

- **Status:** the server tells the local network every half second its name, version, people, places and colonists, on UDP 27101. LANPilot listens there, without a password. It cannot be asked, so from another network, or when
  `ServerListLAN` is off, only the number of players is known, over RCON.
- **Players:** names only. The list has a place for a number of the player, but the server prints `Players+PlayerID` there, the name of a part of its program.
- **No kick:** there is no command for it. **A ban** goes by name and counts when the player comes back; who is online stays. LANPilot refuses it for a name that two people on the server have, that is a number (the
  server would take it for a Steam number) or that contains `"`. The server also looks among the players of earlier days: if one of them has the same name, it may find that one. `/blacklist remove <Steam ID>`
  in the console lifts a ban.
- **Message to everyone:** appears as `[Player 1]: …`, the server's own name.
- **Console:** commands begin with `/`; anything else is a chat message. **What a command answers is not told over RCON**, only that the server knew it. `/whitelist add` with the first entry locks everybody else out.
- **Restart** (if the server is started again automatically): the server saves and ends at once; it was back after 15 seconds.
- **LAN scan:** LANPilot listens for the announcements.
- **Memory:** 0.3 GB without players.

Tried with two test clients on LANPilot's own test server: list, message, ban by name and the refusal when the banned client came back. **Not tried:** the real game.

## Luanti

Formerly Minetest. Server 5.18.0 with Minetest Game, measured on 2027-01-01; joining, status, list and commands also on 5.10.0 (Debian 13), there with Mineclonia, too. Bytes and examples: [../protocols/luanti.md](../protocols/luanti.md).

Luanti has no remote console. Administrators join the game and type commands into the chat, and LANPilot does the same, without the game. In `minetest.conf`:

```
name = lanpilot
max_users = 21
```

`name` is the player with all privileges; here it is LANPilot's. Choose a password and enter both in LANPilot. **Connect LANPilot before others can reach the server:** the server does not know the name yet, LANPilot creates it with your password,
and until then whoever comes first under this name owns the server.

If you want to keep `name` for yourself, LANPilot needs a player of its own with the privileges `server` and `kick`: let it connect once, which creates the player, and type `/grant lanpilot server,kick` into the server's console or the chat.

- **LANPilot stays on the server.** The game announces everybody who comes or goes, so coming back for every look would fill the chat. Players see the message once, and a figure called `lanpilot` where new players appear. It does nothing and can
  be hit like any other.
- **It takes a player's place.** LANPilot leaves itself out when it shows players and places, so a server with `max_users = 21` has 20. A full server still lets in the player called `name`, and players with the privilege `server`.
- **One LANPilot per name.** A second installation, or a person who plays under the name, is refused.
- **Status:** the server's name, game, version, players, places. The map list is the world.
- **Players:** names only; the game tells neither ping nor address.
- **Kick** with a reason, which the player reads.
- **No ban.** The game bans an address and at once throws out everybody who has it. LANPilot cannot see addresses, so it could lock itself out, for example when somebody plays on the computer LANPilot runs on, and could then not undo it
  (this happened in the test). In the console `ban <name>` works; `unban <name>` lifts it, if need be on the server's own console.
- **Message to everyone:** appears as `<lanpilot> …`. A message that begins with `/` is put in quotation marks, so that it is no command.
- **Console:** with or without `/`. The player called `name` lacks some privileges of the game, such as `settime` or `teleport`; `/grantme all` gives them. The list of commands comes from the server, those of its game and mods included.
- **The server takes five chat lines at once and then one per second.** LANPilot waits when it has to, so several commands in a row take a second each.
- **Restart** (if the server is started again automatically): players are offered to join again.
- **LAN scan** on port 30000. The answer has no name.
- **Password:** LANPilot proves that it knows it and does not send it. What is said afterwards is not encrypted, as for all players. Very old accounts, from before SRP, do not work.
- **Mods** can change commands and refuse players. Apart from Mineclonia none was tried.
- **Memory:** 40 MB with an empty world.

Tried with up to three test clients on LANPilot's own test servers: list, kick, the ban above, message, a full server, a wrong password, the limit for chat lines, a fifth of all packets lost. **Not tried:** the real game.

## Necesse

Server 1.4.1, measured on 2027-01-01. Bytes and examples: [../protocols/necesse.md](../protocols/necesse.md).

Necesse has no remote console. Administrators join the game and type commands into the chat, and LANPilot does the same, without the game and without Steam. Start the server with a number of your choice:

```
StartServer-nogui.sh -world <name> -owner <random number with 12 to 18 digits>
```

and enter the same number in LANPilot, and the password for players if `cfg/server.cfg` has one.

- **The number works like a password.** Whoever joins with it owns the server, and the server asks for nothing else. So do not use your Steam ID, which is public (LANPilot refuses it), and not a name: everybody can choose a name. The number crosses the
  network in clear text, the server writes it into its log, moderators can see it with `/playernames`, and **a player with a manipulated game can read it while LANPilot is connected**. That is how the game works; LANPilot keeps its visits below a
  second and hides the number in everything it shows. Choose another one when you no longer trust it.
- **LANPilot needs a free player's place** for a moment whenever it lists players or sends something. On a full server it can only show the status. Set `slots` one higher than the number of people you expect. Players do not see LANPilot: it has no character.
- **Status:** players, places, version, difficulty, without joining. The servers have no name.
- **Players** with their ping. Somebody who is still choosing a character is called `player` and their number.
- **Kick** goes by name. If two people have the same name, only the first can be kicked.
- **A ban** holds for the player's number, which is the Steam ID, and is lifted with `unban <number>`; `bans` shows them. The server believes the number a client sends, so somebody with a manipulated game can come back with another one.
- **Message to everyone:** appears as `Server: …`. `"` becomes `'`.
- **Console:** with or without `/`. Cheats have to be sent twice; the server explains why: they switch off achievements in this world. The list of commands comes from the server.
- **Restart** (if the server is started again automatically): the server saves and ends.
- **LAN scan:** a question to the game port and to the ports the game itself searches.
- **After an update of the game** LANPilot tries whether chat still works as it knows it, before it sends a command. If not, only the status is left until LANPilot learns the new version.
- **Mods** change the connection; LANPilot repeats the sum the server tells. Not tried.
- **Memory:** 0.7 to 0.8 GB without players.

Tried with up to six test clients on LANPilot's own test server: list, kick, ban, the refusal when the banned client came back, message, a full server, two players of the same name. **Not tried:** the real game.

## Vintage Story

Server 1.22.8, measured on 2027-01-01; joining, status, list, kick, ban, message and commands also on 1.21.6 and 1.20.12. Bytes and examples: [../protocols/vintagestory.md](../protocols/vintagestory.md).

Vintage Story has no remote console. Administrators join the game and type commands into the chat, and LANPilot does the same, without the game and without an account.

**This only works on a server that does not check accounts.** Everybody can then pass themselves off as anybody whose UID they know, administrators included, and the game tells players the UIDs of others. That is how the game works, and may do for a LAN
party in a closed network. Do not open such a server to the internet. On a server that checks accounts, which is the default, LANPilot is refused.

1. Stop the server and set `"VerifyPlayerAuth": false` in `serverconfig.json`. `MaxClients` should be one higher than the number of players.
2. Start it. A dedicated server only lets in who is on its whitelist; `/serverconfig whitelistmode off` on its console opens it for all.
3. Add the server in LANPilot. Make up a UID for LANPilot's player: 16 to 64 random letters and digits. The connection test fails for now, because the player has no rights, but makes the server know it.
4. On the server's console: `/player LANPilot role sumod`, and for places and restart `/player LANPilot privilege grant controlserver`.
5. To use the whitelist: `/player LANPilot whitelist on`, then `/serverconfig whitelistmode on`.

- **The UID works like a password**, crosses the network in clear text, and **other players can learn it with a manipulated game**: those near the place where new players appear, and everybody when LANPilot leaves. LANPilot therefore stays, never shows
  the UID, and should have no more rights than above. Somebody who uses it can kick, ban and, with `controlserver`, end the server. If that happens, `/player LANPilot role suvisitor` on the console takes the rights away; then use another name and UID.
- **LANPilot stays on the server, but does not enter the world.** Players do not read that it came or went, and the clock of an empty server stands still as it should. An empty server stops for about a second whenever a visitor leaves, another
  reason to stay.
- **It takes a player's place.** LANPilot leaves itself out when it shows players and places. With `controlserver` it gets into a full server, too.
- **One LANPilot per UID.** A second installation with the same one throws out the first, again and again.
- **Status:** name, version, players; places only with `controlserver`. The map list is the world.
- **Players** with their ping; versions 1.20 and 1.21 do not tell the ping.
- **Kick and ban** go by name and hit everybody who has it, because names are not unique on such a server. A ban lasts 100 years, and is lifted with `unban <name>`; `list banned` shows them. It holds for the name and the UID, and whoever chooses another name
  and UID can come back.
- **Message to everyone:** appears as `LANPilot: …`. A message that begins with `/` or `.` is put in quotation marks, so that it is no command. One per second; LANPilot waits. `announce <text>` in the console shows a text in orange.
- **Console:** with or without `/`. Giving others a role or privileges (`/player`, `/op`) is left to the server's own console, because LANPilot's role may not do it. The list of commands comes from the server, those of its mods included.
- **Restart** (if the server is started again automatically): players read that the server shuts down.
- **No LAN scan:** the server does not answer anybody who has not joined.
- **After an update of the game** the server names its version and LANPilot joins with that one. If the connection itself changes, LANPilot has to learn it first.
- **Mods** were not tried.
- **Memory:** 1 GB with an empty world.

Tried with up to five test clients on LANPilot's own test servers: list, kick, ban, message, a full server, a wrong password, a player without rights, an old connection with the same UID. **Not tried:** the real game.

## Simulators

`lanpilot.testing.survival` has `ArkSimulator`, `AvorionSimulator`, `ConanSimulator`, `HumanitzSimulator`, `PalworldSimulator`, `RustSimulator`,
`SoulmaskSimulator` and `ZomboidSimulator`; `lanpilot.testing.own_rcon` has `FrontSimulator` and `IsleSimulator`;
`lanpilot.testing.survival_own` has `EcoSimulator`, `SatisfactorySimulator` and `SevenDaysSimulator`.
`lanpilot.testing.wurm` has `WurmSimulator`, `lanpilot.testing.colonysurvival` has `ColonySurvivalSimulator`,
`lanpilot.testing.necesse` has `NecesseSimulator`, `lanpilot.testing.luanti` has `LuantiSimulator`,
`lanpilot.testing.vintagestory` has `VintageStorySimulator`.
