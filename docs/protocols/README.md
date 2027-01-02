# Protocol notes

What game servers send and expect, byte for byte, written so that other projects can use it, for
example [opengsq-python](https://github.com/opengsq/opengsq-python) or a Discord notifier. Each file
stands on its own: ports, the search in the LAN, requests and answers with real examples, pitfalls, and
what opengsq already knows. Addresses in the examples are `192.0.2.x`, names and Steam ids are changed.

How LANPilot uses a protocol is described in [../games/](../games/README.md).

| File | Protocol | Games |
|---|---|---|
| [`goldsrc.md`](goldsrc.md) | A2S_INFO and RCON on the GoldSrc engine: telling mods apart, two kinds of fragments, ReHLDS; the older queries (`details`) of servers from before Steam | Half-Life, its mods, Sven Co-op, Counter-Strike 1.5 |
| [`source.md`](source.md) | A2S_INFO and RCON on the Source engine: telling games and game types apart, Garry's Mod and the byte 0x16 | Garry's Mod, Left 4 Dead 1 and 2, Insurgency, Day of Infamy, Black Mesa, Half-Life Deathmatch: Source; No More Room in Hell, Zombie Panic! Source, Fistful of Frags, Team Fortress 2 Classified, Codename CURE, Dystopia, Empires, IOSoccer, Jabroni Brawl: Episode 3, Pirates, Vikings and Knights II, SourceForts Classic, Zombie Master: Reborn, BrainBread 2, Action: Source, Military Conflict: Vietnam |
| [`quake3.md`](quake3.md) | Status query and RCON of the Quake 3 engine: telling games apart, Medal of Honor's additional byte, limits, connecting for tests | Return to Castle Wolfenstein, Enemy Territory, ET: Legacy, Soldier of Fortune II, Medal of Honor: Allied Assault |
| [`quake.md`](quake.md) | Status query and RCON of Quake's other descendants: MVDSV's hashed password, DarkPlaces' signed commands, one status answer per second | Quake II, QuakeWorld, Warfork, Xonotic |
| [`minecraft.md`](minecraft.md) | Server list ping, query with broadcast search, RCON one packet at a time, the management server (JSON-RPC) | Minecraft: Java Edition, Paper |
| [`survival.md`](survival.md) | Avorion's LAN query and RCON, the RCON of ARK, Conan Exiles (with ids of its own) and Project Zomboid, Palworld's REST API, Rust's WebRcon, HumanitZ' RCON with ids of its own, Soulmask's pages and list of allowed addresses, The Isle's numbered commands, The Front's undocumented service port | ARK: Survival Evolved, Avorion, Conan Exiles, Project Zomboid, Palworld, Rust, HumanitZ, Soulmask, The Isle, The Front |
| [`sevendays.md`](sevendays.md) | Search in the LAN, information port without a password, telnet console: an end mark for answers, the log in between | 7 Days to Die |
| [`satisfactory.md`](satisfactory.md) | UDP query that works as a broadcast, HTTPS API: login, errors with HTTP 200, loading saved games | Satisfactory |
| [`eco.md`](eco.md) | Information over HTTP, RCON in ASCII with one packet at a time that closes the connection on long answers | Eco |
| [`battlefield.md`](battlefield.md) | The remote console of the first two Battlefield games: a login that sometimes fails with the right password, messages and answers; the GameSpy query and how to tell the games apart | Battlefield 1942, Battlefield Vietnam |
| [`sanandreas.md`](sanandreas.md) | The SA-MP query with RCON: answers without an end, changing the game mode, what open.mp does differently; Multi Theft Auto: search in the LAN, All-Seeing Eye query and its limit, functions over HTTP | San Andreas Multiplayer, open.mp, Multi Theft Auto: San Andreas |
| [`soldat.md`](soldat.md) | Soldat's admin console with its binary status, where an answer ends, and the status without a password on the file server | Soldat |
| [`teeworlds.md`](teeworlds.md) | Server information with tokens, also by broadcast, and the older form; the external console | Teeworlds 0.7, in parts DDraceNetwork |
| [`openra.md`](openra.md) | The search in the LAN, also during a match and with several servers on one machine; joining a lobby, its description, commands and where their answer ends; how to control the lobby without being part of the match | OpenRA: Red Alert, Tiberian Dawn, Dune 2000 |
| [`hypercharge.md`](hypercharge.md) | A console socket of Unreal Engine 4 without a login: one command per frame, answers as JSON without an end, the status from the properties of the game's objects, options that stay | HYPERCHARGE: Unboxed |
| [`scpsl.md`](scpsl.md) | The encrypted query: frames, login, numbers, kinds of answers, the commands for a status | SCP: Secret Laboratory |
| [`projectcars.md`](projectcars.md) | The rules in the Steam query, which describe the next race, and the HTTP API | Project CARS |
| [`colonysurvival.md`](colonysurvival.md) | The LAN announcement with its LZ4 blocks, and the RCON on the game port: an end for answers that have none, commands nobody answers | Colony Survival |
| [`luanti.md`](luanti.md) | Knocking, also by broadcast; reliable packets in three channels; joining with SRP, the list of players, chat commands and how to enclose an answer | Luanti (Minetest) |
| [`necesse.md`](necesse.md) | Status, also by broadcast; joining with a number of your own, packets in parts, chat commands and where their answer ends, who learns the owner's number | Necesse |
| [`vintagestory.md`](vintagestory.md) | Joining as a player on servers that do not check accounts, finding the right version, staying without entering the world, chat commands and where their answer ends, who learns a UID | Vintage Story |
| [`wurm.md`](wurm.md) | Calling methods over Java RMI byte by byte, without Java, and the methods for a status | Wurm Unlimited, the first half any server with RMI |
| [`unreal3.md`](unreal3.md) | Killing Floor 2's WebAdmin; Chivalry's RCon with its challenge, one connection at a time, and what the makers' description leaves out; a later version of the LAN beacon of Unreal Engine 3 | Killing Floor 2, Chivalry: Medieval Warfare |
| [`spark.md`](spark.md) | The web interface of the Spark engine: Digest login, requests and JSON, the connection that closes without notice, the limit of 32 words; the Steam query one port above the game | Natural Selection 2, NS2: Combat |
| [`unreal4.md`](unreal4.md) | RCON without an answer to empty commands, the ban after three wrong passwords, player lists, map changes; Squad's stray bytes behind an empty answer and its silence on a wrong password; Pavlov's console with JSON answers | Insurgency: Sandstorm, Operation: Harsh Doorstop, MORDHAU, Pavlov VR, Squad, Squad 44 |
| [`unreal-tournament-4.md`](unreal-tournament-4.md) | Unreal Engine 4 from the client's side: the search in the LAN, the handshake, packets in parts, objects with properties and calls; the beacon for a status without joining, and the remote console that only exists inside the game | Unreal Tournament 4, the first half any game of that engine |
| [`battleye.md`](battleye.md) | BattlEye RCon as Arma Reforger speaks it: answers as messages, strict numbers, loading a scenario; the Steam query that never changes | Arma Reforger |
| [`quakelive.md`](quakelive.md) | Steam query with the game types in the tags, remote console over ZeroMQ | Quake Live |
