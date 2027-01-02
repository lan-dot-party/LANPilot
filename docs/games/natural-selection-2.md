# Natural Selection 2 and NS2: Combat

| Game | Adapter | State |
|---|---|---|
| Natural Selection 2 | `ns2` | implemented, verified against a real server with bots, without people |
| NS2: Combat | `ns2combat` | implemented, verified against a real empty server |

Measured on 2027-01-01 on Linux (Natural Selection 2 build 347, NS2: Combat build 20150917, both installed without a Steam account). Requests and examples:
[../protocols/spark.md](../protocols/spark.md).

Both games have the same web interface. It has to be switched on, on the server's command line:

```
-webadmin -webdomain <address> -webuser admin -webpassword <password> -webport 8080
```

- **`-webdomain`** is the address the interface listens on. Natural Selection 2 takes `0.0.0.0` (all addresses). NS2: Combat does not ("Couldn't get address for
  host 0.0.0.0") and then runs without the interface: give it the server's own address. LinuxGSM passes `0.0.0.0` as it comes, so set `ip` there.
- The password is not sent (HTTP Digest), everything else is in clear text. Nobody is locked out after wrong passwords (six tried); LANPilot sends a
  refused one only once.
- **Status:** name, map, players with team, score and ping, and frames per second. The number of places and whether joining needs a password come from
  the Steam query on the port above the game port. A server started with `-hidden` does not answer that query, and LANPilot then shows the players without the
  places. Bots are in the list of players, but take none of the places: 20 bots went onto a server for 16.
- **Maps:** the server's own list. Natural Selection 2 loads *another* map when it is told one it does not have, so LANPilot looks the name up
  first. Loading took 6 to 10 seconds (NS2) and 12 to 26 (Combat) on a slow machine; the server answers nothing else meanwhile.
- **Restart:** the round (`sv_reset`), or the map again.
- **Kick** and **ban** by Steam account; a ban is for good and saved by the server, and `sv_unban <account>` in the console takes it back. The commands did
  what they should with a bot and with an account that was not there; **no real player was on the servers.** Bots, and players of a server without Steam, all have
  the account 0 and cannot be removed.
- **Message to everyone:** up to 120 characters and 32 words. The game drops a command with more words without saying so, and LANPilot refuses it.
- **Console:** the interface does not return what a command prints, not even for one that does not exist. `quit` and `exit` do nothing.
- **Limit "Time on a map"** (`time` in `MapCycle.json`, minutes): when a round ends and the map has run for that long, the server loads the next one 30
  seconds later. Otherwise it plays on. 0 means never. Checked on Natural Selection 2 with 1 and with 30 minutes. The server saves the value itself.
- **Map rotation:** the server writes it into its `MapCycle.json`. Entries with mods keep them, and a map from the Steam Workshop that LANPilot adds gets its mod,
  as on the game's own page (that part comes from the game's scripts and was not tried).
  - **Natural Selection 2 always begins with the first map of its list again after a round**, whatever map ran: with the list Veil, Tram, Summit, Veil came after Tram.
    LANPilot therefore turns the list after every change, so that the next map stands in front; then Summit came. Without LANPilot only the order "random" gets
    the server through its list.
  - NS2: Combat goes on behind the running map. The command `cyclemap` did; the end of a round uses the same function, but was not tried, because it needs people.
- **Bots** (Natural Selection 2): a fixed number. They go with every map change, and LANPilot sends them again. The server itself fills up to 12 players as soon
  as somebody joins a team (`filler_bots` in `ServerConfig.json`); while LANPilot keeps a number, that is switched off. Bots alone do not begin a round.
  Their skill cannot be set from outside.
- **Bots in NS2: Combat** are not offered: the game removes them while nobody plays, and does not tell up to how many it fills. `sv_maxbots <number>` in the
  console sets that.
- **LAN scan:** the Steam query as a broadcast to UDP 27016 to 27021. It finds no hidden servers and does not tell the port of the web interface.
- **On the internet:** the games have no LAN mode. With `-hidden` a server is on no public list; Natural Selection 2 then does without Steam altogether and
  sent nothing out in seven minutes, NS2: Combat still talked to Steam. Whether people can join such a server was not tried.
- **Memory:** 1.0 GB (NS2) and 0.8 GB (Combat); on disk 3.8 and 11 GB.

`SparkSimulator` in [`testing/spark.py`](../../src/lanpilot/testing/spark.py) answers like the measured servers.
