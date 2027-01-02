# San Andreas Multiplayer, open.mp, Multi Theft Auto

| Game | Adapter | State |
|---|---|---|
| San Andreas Multiplayer 0.3.7 | `samp` | implemented, verified against a real server with bots, without people |
| open.mp | `samp` | the same, with version 1.6.7.3218 |
| Multi Theft Auto: San Andreas 1.6 | `mta` | implemented, verified against a real server without people |

Measured on 2027-01-01 with the Linux servers, SA-MP and MTA as LinuxGSM installs them. Bytes and examples:
[../protocols/sanandreas.md](../protocols/sanandreas.md).

## SA-MP and open.mp

```
rcon_password something-else
rcon 1
query 1
gamemode0 grandlarc 1
gamemode1 lvdm 1
```

in `server.cfg`. `rcon 1` is what open.mp needs; with its `config.json` set `rcon.enable` and `rcon.password`. According to its makers SA-MP does not start with the password `changeme`. RCON shares the game port, and **the password crosses the network in plain text**.

- **Maps are game modes here.** The world is always San Andreas; what changes is the script in the folder `gamemodes`. LANPilot lists the entries `gamemode0` to `gamemode15` (open.mp: `pawn.main_scripts`). To offer
  more, add them there; on SA-MP the console can do it while the server runs: `gamemode2 rivershell 1`.
- **A change takes 12 seconds.** SA-MP does not answer at all meanwhile and is shown as not reachable; open.mp shows the old mode until then. Bots stay on the server.
- A mode whose file is missing is noticed on SA-MP and reported. **open.mp says nothing**: it stays with the old mode, and LANPilot can only go on showing that one.
- The status names the mode by the title it gives itself. LANPilot knows the titles of the modes that come with the servers and learns those of others when it loads them, until LANPilot is restarted. With a single mode in the list it takes that one. Where it does
  not know the file, it shows the title, and "Reload the level" asks to load a mode from the list first.
- **Players:** number, name, ping and score. Bots (NPCs) are marked; the status does not count them and shows fewer places instead.
- **Kick and ban** by number, tried on bots. Neither takes a reason. The ban is for the address and for good; `unbanip <address>` in the console is there to lift it (not tried).
- **Message to everyone:** `say`, shown as `* Admin: …`. Letters outside Windows-1252 become `?`.
- **Console:** LANPilot brings the list of commands. `exit`, and changes of the RCON password or of the switches for RCON and query, are refused. `varlist` shows the RCON password, which LANPilot covers, but
  **the server writes the answer with the password into its log**. LANPilot itself never asks for it.
- **No order of maps:** the server goes through its list when a game mode ends itself, and cannot be asked where it is. `gmx` loads the next one.
- **No time limit:** that is up to the script.
- **LAN scan:** the query as a broadcast to UDP 7777 to 7784.
- **Not tried:** people, and so their line in the list (`c` was only seen empty), and whether the message appears in the game.
- **Memory:** 15 MB. With `lanmode 1` and `announce 0` SA-MP sent nothing to the internet in seven minutes of recording.

`SampSimulator` in [`testing/sanandreas.py`](../../src/lanpilot/testing/sanandreas.py) answers like both servers.

## Multi Theft Auto

The server has no remote console. Its HTTP server, which players download maps from, also calls functions of the official resources, and with them LANPilot does everything.

1. Install the [official resources](https://mirror.multitheftauto.com/mtasa/resources/) (LinuxGSM asks for it) and leave `mapmanager`, `scoreboard` and `webadmin` in `mtaserver.conf`. For messages and the console add
   `<resource src="runcode" startup="1" protected="0"/>`.
2. In the server's console: `addaccount lanpilot <password>`, and for messages and the console `aclrequest allow runcode all`.
3. With the server stopped, give the account its rights in `acl.xml`:

```xml
<group name="LANPilot">
   <acl name="LANPilot"/>
   <object name="user.lanpilot"/>
</group>
<acl name="LANPilot">
   <right name="general.http" access="true"/>
   <right name="command.srun" access="true"/>
</acl>
```

**Do not use an account of the group Admin:** the server refuses those over HTTP unless their owner has just played from the same address. `command.srun` allows any Lua code; leave it out if messages and the
console are not needed. Everything crosses the network in plain text. Every account with `general.http` can kick and ban.

- **Maps:** every map with every game mode it is made for. Game modes without maps, such as `play`, are listed with their own name. All 121 that come with the official
  resources were loaded once, each within a second.
- A change takes up to two seconds. LANPilot waits for it and reports if the map does not come; the reason is in the server's `logs/server.log`.
- It loads maps also if they ask for more players than there are.
- **"Reload the level"** starts game mode and map again. There is no restart of the match alone.
- **Players:** name, team, score and ping from the resource `scoreboard`. Without it LANPilot takes the status query, which leaves colours out of the names; players with colours cannot be kicked then.
- **Kick and ban** over `webadmin`, with a reason. The ban is for the serial of the player's installation and for good. **Not tried with people**, only that a wrong name is refused.
- **Message to everyone:** as a line in the chat, over `runcode`.
- **Console:** Lua code, not the commands of the server's own console. `getPlayerCount()` prints the result with its type; with `return` in front it prints none. What the code may do is up to the rights of the resource `runcode`: reading the server's password or shutting it down was refused. The server logs every line.
- **No order of maps:** after a round the resource `mapcycler` lets the players vote, or follows its `mapcycle.xml`.
- **No time limit:** every game mode has its own settings.
- **The status query is rationed:** after five questions in six seconds the server is silent for a while. Two LANPilots or a monitor beside it can make it look as if it were gone.
- **LAN scan:** the question of the game's client to UDP 34219, and the status query to UDP 22126. It fills in the HTTP port as well.
- **Memory:** 0.1 GB, 80 MB on disk.
- **What leaves the network:** with `ase 0` the server did not contact the public list in seven minutes of recording. It asks its makers' update server when it starts (HTTP, `/sa/server/info/` and `/sa/server/ados/`, and HTTPS); nothing over UDP.

`MtaSimulator` in the same file answers like the measured server.
