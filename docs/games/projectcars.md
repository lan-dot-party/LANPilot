# Project CARS

| Game | Adapter | State |
|---|---|---|
| Project CARS | `projectcars` | implemented; tracks and race length verified against a real server, everything that needs a player is not |

Measured on 2027-01-01 with the Linux server build 91 (protocol 137, game 1.0.1.37) as LinuxGSM installs it. Requests and answers: [../protocols/projectcars.md](../protocols/projectcars.md).

The server has an HTTP API, which is off by default and then reachable from the server itself only. In `server.cfg`:

```
enableHttpApi : true
httpApiInterface : ""
httpApiPort : 9000
httpApiUsers : {
    "lanpilot" : "<password>",
}
httpApiGroups : {
    "private" : [ "lanpilot" ],
    "admin" : [ "lanpilot" ],
}
controlGameSetup : true
```

The password crosses the network in clear text. Without `controlGameSetup` the first player on the server sets up the race, whatever LANPilot says.

- **The server has no race while nobody is there.** A session begins when the first player joins it from the game's server browser (`allowEmptyJoin : true`), with the settings prepared for the next one. LANPilot shows their track until then.
- **Tracks** are the maps; the server lists its 100. All of them were set once. A change counts from the next session or the next return to the lobby, and while the session is in the lobby at once. A race that runs is not interrupted.
  The players can then not choose another track.
- **Length of the race** in laps, or in minutes if the flag `TIMED_RACE` is set in the server's configuration.
- **After a restart** the server begins with the settings of its configuration again.
- **Players:** name and ping. **Kick**, and **ban** for ten years; the permanent list is the file of the option `blacklist`.
- **Message to everyone:** the server refuses messages while there is no session, so LANPilot sends none then.
- **No restart, no console, no map rotation in LANPilot:** the API has nothing for the first two. The add-on `sms_rotate`, which comes with the server, changes the settings after each race by a list of its own; if it is on (`luaApiAddons`), it overwrites what LANPilot chose.
- **LAN scan:** by the Steam query on UDP 27016.
- **The server has no LAN mode:** it logs on to Steam and is in the public list. Give it a password.

**Not tried:** everything with a player, because the game needs an account that owns it: the player list, kick, ban, messages, a track change in the lobby, and what the status says during a race. These follow the
description the API gives of itself.
