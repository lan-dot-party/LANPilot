# SCP: Secret Laboratory

| Game | Adapter | State |
|---|---|---|
| SCP: Secret Laboratory | `scpsl` | implemented, verified against a real server with dummies, without people |

Measured on 2027-01-01 with server 14.2.9 (LocalAdmin 2.5.16) as LinuxGSM installs it. Bytes and examples: [../protocols/scpsl.md](../protocols/scpsl.md).

The server has a "query", an encrypted console over TCP, which is off by default. In `config_gameplay.txt`:

```
enable_query: true
query_administrator_password: <at least 8 characters>
```

It listens on the number of the game port plus `query_port_shift` (0), on TCP; the game itself uses UDP. The password is the key of the encryption (AES-256-GCM), so it never crosses
the network, and nobody can read along. Everybody who knows it can do everything.

- **Status:** name, people, places, how long the round has lasted, and whether the whitelist is on. Colours in the name are taken out. Without players the server ticks once per second, so an answer
  takes up to a second.
- **No maps:** the game builds its one level anew for every round.
- **Restart, soft:** `/roundrestart` begins a new round and builds the level (about four seconds). **Hard:** `/softrestart` starts the program anew and tells the players to come back; it took 38 seconds.
- **Players:** name and number. The server does not tell ping or team. Dummies are not in the list, but in its count, so LANPilot counts the lines.
- **Kick and ban:** `/ban <number> <duration> <reason>`, where a duration of 0 only kicks. LANPilot bans for 50 years, by account and by address. To lift it, type `/unban id <user id>` and `/unban ip <address>` into the console;
  the lists are `UserIdBans.txt` and `IpBans.txt`. The server announces a ban to everybody unless `broadcast_bans` is false.
- **Message to everyone:** `/broadcast`, ten seconds long. Angle brackets become their wide forms, because the game would read them as colours and sizes.
- **Console:** commands that begin with `/` are those of the game's "remote admin" panel, the others belong to the server's console. LANPilot lists both with the server's own descriptions. Some commands have no answer.
- **No LAN scan:** the game server answers no search, and the query port greets only who connects over TCP.
- LANPilot goes by the server's clock, so a difference between the two machines does no harm (the server itself refuses messages that are more than two minutes off).
- The server writes two lines into its console for every new connection. LANPilot keeps one open while it is in use.
- The server talks to the game's central servers (HTTPS), also if it is not on the public list. It gets there only with a contact address and a verification by the makers.

**Not tried:** real players. Kick, ban and the answer to them were tried with dummies; the rows of the player list were read in the program.
