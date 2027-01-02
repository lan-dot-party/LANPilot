# Arma Reforger

| Game | Adapter | State |
|---|---|---|
| Arma Reforger | `reforger` | implemented, verified against a real server without players |

Measured on 2026-12-31 on Linux with version 1.9.0.42. Bytes and examples: [../protocols/battleye.md](../protocols/battleye.md).

**Not tried: everything that needs a player on the server.** How the list of players and the answers to kick and ban look was read in the server's
program and in the game's scripts.

Two sections of the server's JSON file, then restart the server:

```json
"a2s": { "address": "0.0.0.0", "port": 17777 },
"rcon": { "address": "0.0.0.0", "port": 19999, "password": "<password>", "permission": "admin" }
```

- Both ports are UDP. The password needs at least three characters and no spaces.
- **What other games call a map is a scenario** here, a place with its rules. LANPilot lists those the server names, 37 without mods, and shows their kind as
  the game type. **Loading one** works with a command that no guide mentions, `#reload`. All 37 were loaded once (the server crashed once in about 40 loads, and the same scenario worked the next time); it took 15 to 90 seconds on
  a slow machine, and the server says "error" to another change meanwhile.
- **Which scenario runs:** the server's status names the one it *started* with for as long as it runs. LANPilot shows the one it loaded itself. After a
  change by somebody else, or when LANPilot itself was restarted, the shown scenario can be wrong until the server is restarted or LANPilot loads one.
- **Restart** starts the scenario again (`#restart`). LANPilot does not end the server.
- **Kick and ban** by the player's number. LANPilot looks before whether that number still belongs to the same name. A ban is entered at the maker's online
  service; lift it with `ban remove <identity>` in the console, `ban list` shows them. The game shows no reason for a kick.
- **No message to everyone:** the server has no command for it. No bots, limits or rotation either.
- **Console:** `#` in front is optional. `shutdown` is refused.
- The server's log gets a line for every command, and one for the made-up command `#lanpilot-…` that marks the end of an answer. The status needs none.
- **LAN scan:** the Steam query as a broadcast to UDP 17777. The test server was found on its own port. It does not name the game, so a server with mods
  can stay undetected.
- `"visible": false` in the section `game` keeps the server out of the public list. It still reports to the maker's service.
- **Memory:** 5 to 7 GB. The program runs on a CPU without AVX.

`ReforgerSimulator` in [`testing/own_rcon.py`](../../src/lanpilot/testing/own_rcon.py) answers like the measured server.
