# HYPERCHARGE: Unboxed

| Game | Adapter | State |
|---|---|---|
| HYPERCHARGE: Unboxed | `hypercharge` | implemented, verified against a real server with its bots, without people |

Measured on 2027-01-01 with the Linux server 4.26.2-0 (Unreal Engine 4, build 242611380) as LinuxGSM installs it. Bytes and examples:
[../protocols/hypercharge.md](../protocols/hypercharge.md).

The server has a console socket (TCP), which is off by default. Add to the command line:

```
-UseConsoleSocket ConsoleSocketIP=<address of the server> ConsoleSocketPort=37015
```

Without `ConsoleSocketIP` it listens on `127.0.0.1` only, and LANPilot cannot reach it.

> **The console has no password.** Whoever reaches the port can change the map, read everything and end the server. Let only LANPilot's address through with a firewall on the
> server, and never open the port to the internet.

- **Status:** map, game type, people, places, difficulty, and the wave in co-op and survival. There is no command for it: LANPilot reads the properties of the game's objects with
  `getall`. The server does not tell its name, so the one you give it in LANPilot has to do. A query takes about a second, because the server handles one command per
  frame and has only five frames per second while nobody plays.
- **Maps:** the server cannot list them. LANPilot offers the 14 that come with it, each with the game types it has a part for (`Garden_Plague`, `Garden_CTB`, …). Every one of these combinations was loaded.
  The server starts other combinations as well, but then without what the game type needs. **Plague on Playground crashes the server** (two of two times),
  so LANPilot does not offer it.
- **A map change** takes four to ten seconds. LANPilot sends the map's full name (`/Game/Maps/Garden/Garden`): with the short one the server stands still for five seconds more while it searches its disk.
  All other options of the start line stay: difficulty, places, limits, map list.
- **From Team Deathmatch back to Deathmatch:** the option `TeamPlay` cannot be taken out again with the usual command. While nobody is connected, LANPilot loads the map with `open` instead, which starts with fresh options, and
  repeats the others. With people on the server it refuses, because `open` does not take them along. Other game types are not affected.
- **Restart** loads the running map again. The game has a command `RestartGame`, but it did nothing.
- **Players:** names, points, ping, team, and who is a bot. Seen with bots only; for people the same fields are read.
- **No kick, no ban:** the console has no command for either.
- **No bots in LANPilot:** `AddBot <number>` and `RemoveBot <number>` in the console change how many the server wants, but on the empty server none came, and those that played stayed. With the option `AutoBots` in the
  start line bots fill every place, also without people.
- **No limits in LANPilot:** `TimeLimit` (seconds) and `ScoreLimit` are options of the start line and count from the next map on. The server took them, but a round against each other needs a person to begin, so their effect was not seen.
- **No map rotation in LANPilot:** the server follows `MapList` of its start line. That it does was not seen either, for the same reason.
- **No message to everyone:** `Say` is accepted without an answer; whether anybody sees it is unknown.
- **Console:** commands of the engine and the game mode. LANPilot shows what the server logs while it carries a command out. Lines about the game may be among them.
- **Not found by the LAN scan:** the server did not answer the Steam query, and not the engine's LAN search on UDP 14001 either.
- In four minutes in LAN mode and a minute without, the server talked to nobody outside.

**Not tried:** real players, their rows in the list, what they see when the map changes, and the server for Windows.
