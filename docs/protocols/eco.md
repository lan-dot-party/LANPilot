# Eco: server information and RCON

Measured on 2027-01-01 with the Linux server 0.14.3.3 beta, started with `-offline`, without players, because the game needs an account that owns it. What was
read in the server's program instead says so.

| Port (`Network.eco`) | What |
|---|---|
| 3000/UDP (`GameServerPort`) | the game |
| 3001/TCP (`WebServerPort`) | web page and API |
| 3002/TCP (`RconServerPort`) | RCON; refuses everybody while `RconPassword` is empty |

Nothing answers a search in the LAN. Recorded for seven minutes with `PublicServer` false and `-offline`: one connection to Steam (TCP 27020), one over TCP 443, and ten
UDP packets from the game port to port 3000 of one address on the internet.

## Information

`GET /info` on the web port, without a password:

```json
{"Description":"LANPilot test","OnlinePlayers":0,"TotalPlayers":0,"OnlinePlayersNames":[],"DaysRunning":0,"DaysUntilMeteor":29,
 "HasMeteor":true,"HasPassword":true,"Version":"0.14.3.3 beta release-1139","TimeSinceStart":40.8,"WorldSize":"0,52km²","IsPaused":false,
 "JoinUrl":"eco://connect/…", …}
```

- `Description` is `Name` from `Network.eco`. There is no limit of players in it.
- `TimeSinceStart` and `DaysRunning` are time in the world and stood still on the empty server.
- `WorldSize` is written in the language of the server's system.
- The `Date` header is the server's clock, which the restart below needs.

`/swagger/v1/swagger.json` lists the whole API. Most of it needs an API key and was not used.

## RCON

The one of Source, with limits. The server uses **one buffer of 4096 bytes for all connections** (read in the program):

- **One packet at a time**: of packets that arrive together only the first is read.
- Exactly one packet per answer, with the id of the question. The text ends with a line feed.
- **Is the answer too long for the buffer, the server closes the connection without a word, after it has carried out the command.** `helpful`, the list
  of all commands, always does that.
- Two connections at the same time can mix up their packets, in theory. Use one.
- **ASCII only**, in both directions: everything else becomes `?`.
- A wrong password is answered with the id -1. The connection stays open; further commands get no answer.
- Colours and links are removed from the answers.

Commands are those of the chat, with or without `/`. Arguments are separated by **commas**; a last argument that is text keeps its commas. `?` as an argument shows
the help.

| Command | Answer |
|---|---|
| `manage players` | `Online: ` and the names, joined with `, ` |
| `manage kick <name>,<reason>` | `You have kicked <name>.`, `<name> is not online.`, or `Couldn't find any entry matching: <name>` and the help |
| `manage ban <name>,<reason>` | `You have added <name> to the list of banned users.` For somebody unknown: `Added 'x' to the list of banned users.`, which does nothing |
| `manage unban <name>` | |
| `manage announce <text>` | nothing. Players read "rcon-client has made an announcement. …" |
| `manage save` | `Saving the world....` and the time it took |
| `manage maintenance <time>,<text>,Restart` | `Maintenance scheduled.` The server ends at that time. `Maintenance cannot be in the past.`, `User maintenance already scheduled. …` |
| `help`, `manage` | the groups of commands, the commands of a group: `ban (/ban) text nameOrID(optional), … -- Shows …` |

- **`manage kick` takes the next best**: a number is looked up as the number of anything in the world, then a name, then names that contain the text, and of
  several it takes one at random (read in the program). Send only whole names, never numbers.
- The time is a date and time of day on the server's clock; `2027-01-01T02:15:02Z` works in every time zone. The reasons are `Shutdown`, `Restart` and
  `Update`, which are also the exit codes 0, 3 and 4.

## opengsq

Does not know Eco.
