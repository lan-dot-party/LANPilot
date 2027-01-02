# Minecraft: Java Edition

| Game | Adapter | State |
|---|---|---|
| Minecraft: Java Edition (original server, Paper and others with the same RCON) | `minecraft` | implemented, verified against real servers with simple test clients |

Measured on 2026-12-31 on Linux with the original server **26.4.1** and **Paper 26.4.1** (build 94), both on Java 25. The
wording of the answers was also checked on the original servers **1.7.10, 1.12.2, 1.16.5 and 1.20.1**. The players were
small test clients that join, stay and read messages, on servers with `online-mode=false`. Bytes and examples:
[../protocols/minecraft.md](../protocols/minecraft.md).

Bedrock Edition is another game with another protocol. Its server has no remote control, so there is no adapter.

## Setting up the server

In `server.properties`, then restart the server:

```
enable-rcon=true
rcon.port=25575
rcon.password=<password>
enable-query=true
```

- **`enable-rcon` is off by default.** The port is TCP and separate from the game port (`server-port`, 25565).
- **`enable-query` is only needed for the LAN scan**, and also off by default. Without it, add the server by hand.
- `enable-status` has to stay `true` (the default): LANPilot reads the status the way the game's server list does. With
  `false` the server closes the connection, and LANPilot shows it as not reachable and names the setting.
- The password travels in clear text, and the RCON port gives full control over the server: keep it away from the players' network
  if you can.
- `broadcast-rcon-to-ops=true` (the default) shows operators in the game what LANPilot does, for example
  `[Rcon: Kicked Anna: …]`. What LANPilot only reads is not shown.
- Paper lets an address join only every 4 seconds (`connection-throttle: 4000` in `config/paper-global.yml`). That matters when
  several players come from the same address.
- On Java 25 the 1.12.2 server says that RCON is running, but nothing listens on the port. With Java 8 it works.

## Restarting

The server cannot restart itself; `stop` ends it. Tick "The server is started again automatically after stop" in LANPilot
only if something starts it again: systemd with `Restart=always`, a container's restart policy or a loop:

```bash
while true; do java -Xmx4G -jar paper.jar nogui; sleep 5; done
```

LinuxGSM starts the server once and only looks after it with its `monitor` job.

Measured on Paper with such a loop on a slow machine: `stop` was answered at once, the world was saved, and the server
answered again after 45 to 51 seconds.

## What the adapter does

- **Status** without a password: name (`motd`, as one line without colors), players, maximum, version. A server that is
  starting answers with an empty status or not at all; LANPilot then shows it as not reachable.
- **Load and difficulty** over RCON: ticks per second and milliseconds per tick from `tick query` (since 1.20.3), and
  `difficulty` (on 1.16.5 and newer; 1.12.2 does not tell). 20 ticks per second are normal; when a tick takes more than 50 ms, the game slows down. LANPilot calculates
  the ticks per second from the average time. If RCON does not work, the status goes on without them and LANPilot asks again after a minute.
- **Map:** a server has one world and no command to load another one. The world is the only entry of the map list, which shows
  whether RCON works, and which can carry a picture of your own. **The seed is not shown**: with it players could look up
  where everything is.
- **Players** from `list uuids`. Plain `list` puts the prefix of the player's team in front of the name. If a plugin has a
  `list` of its own, LANPilot asks `minecraft:list uuids`.
- **Kick and ban** by name. `ban` also removes the player, and the ban holds after a reconnect. **In a reason `@a`, `@p`
  and so on become the names of players**, so LANPilot leaves out the `@`. Names with other characters than
  `A–Z a–z 0–9 _ . + -` get no buttons. Lifting a ban: `pardon <name>` in the console.
- **Message to everyone** with `tellraw`, shown as `[Server] …`. `say` is not used, because it replaces `@a` and the like, too.
- **Console:** `stop` and `restart` are refused, everything else is sent as typed. Color codes are removed from the answer. The
  original server joins the lines of an answer without anything between them; this cannot be repaired afterwards.
- **Command list** from `help` (Paper: `minecraft:help`, before 1.13: all pages): 91 commands on the original server, 101 on Paper, commands of
  plugins included. The game has no descriptions; the ones of the common commands come with LANPilot.
- **LAN scan:** the query's handshake as a broadcast to UDP 25565–25569. Both test servers were found.

No game types, bots, limits or map rotation: there are no matches. The game rules can be changed in the console
(`gamerule keep_inventory true`; older versions write it `keepInventory`).

## Quirks

- An empty server stops its clock after 60 seconds (`pause-when-empty-seconds`). RCON goes on working, and `tick query` shows the
  last values.
- 1 of 25 logins on the 1.12.2 server ended with a closed connection, none on the current ones. LANPilot keeps its connection
  open and tries again with the next status.
- In offline mode, names that never joined are stored in lower case with `op` (`Made niemandx a server operator`).

## Open

- Real players with the game itself, and Bedrock players on a Java server (Geyser), whose names start with a character of
  their own.
- Spigot, Purpur, Fabric, Forge and NeoForge: they use the same RCON code, but none of them was tried.
- Whether versions before 1.7 work: they answer the status in another form, so probably not.

## Simulator

`lanpilot.testing.minecraft.MinecraftSimulator` answers like the original server, like Paper (`paper=True`) or like a
version before 1.13 (`old=True`), and hangs up when two RCON packets arrive together.
