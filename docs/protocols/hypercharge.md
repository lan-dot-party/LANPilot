# HYPERCHARGE: Unboxed: console socket

Measured on 2027-01-01 with the Linux server 4.26.2-0 (Unreal Engine 4.26), with the game's bots. The makers mention the switch in a
[guide from 2020](https://steamah.com/hypercharge-unboxed-dedicated-server-parameters-guide-how-to-set-server/) as experimental, without the protocol. opengsq does not know the game.

| Port | What |
|---|---|
| 7777/UDP (`-Port`) | the game |
| 37015/TCP (`ConsoleSocketPort=`) | console socket, only with `-UseConsoleSocket`; listens on 127.0.0.1 unless `ConsoleSocketIP=` is given. **No login** |
| 14001/UDP | the engine's LAN search. Did not answer headers of the usual form (version 0 to 23, game id 0 and 1) |
| 27015/UDP (`-QueryPort`) | nothing listened there, with and without `?bIsLanMatch=1` |

So there is no way to ask for the status without the console, and none to find servers in the LAN.

## Commands

Plain ASCII, no length, no line end needed.

- **What the server reads at once is one command.** It reads once per frame: 20 times per second, about five times while nobody plays, and not at all for seconds while a map loads. Two commands sent
  within a frame arrive as one: `getall UBGameState CurrentMode\ngetall …` answers the first and ignores the rest, `servertravel … ` takes the rest for a part of the map's options. A command split over two packets
  becomes two wrong ones. Send the next command only after the answer to the last.
- 3000 bytes in one command were fine. Bytes above 127 arrive as `?` each.
- Case does not matter. `quit` ends the server and closes the connection.

## Answers

Everything the server logs **while it carries out a command** goes to **all** connections, one JSON object per line, each followed by a NUL byte:

```
> getall UBGameState MatchState
< {"D":"0) UBGameState /Game/Maps/Garden/Garden.Garden:PersistentLevel.UBGameState_2147482138.MatchState = WaitingToStart","C":"None","V":5}\0
> getall Nonsense
< {"D":"Unrecognized class Nonsense","C":"LogExec","V":3}\0
```

`D` is the text with the usual escapes of JSON, `C` the log category (`None` for the output of commands), `V` the verbosity (3 display or warning, 5 log).

- **No end, and often no answer at all**: unknown commands, `AddBot`, `servertravel` say nothing when they work. To find the end, send `getall` with a made-up class name afterwards (half a second later,
  see above) and wait for `Unrecognized class <name>`. Names are cut off at 256 characters.
- **One line per frame** is sent, from a queue that all connections share. `listprops UBGameState *` prints 1200 lines, which blocks the socket for everybody for a minute, also after reconnecting.
- Lines of other clients and of the game come in between. For a value, accept only category `None` and the property you asked for.

## The status

`getall <class> <property>` prints one line per object: `<n>) <class> <path>.<property> = <value>`. Without such a property the line ends after the path, without such an object nothing comes. Subclasses are included.
`listprops <class> *` shows all properties.

| Question | Value |
|---|---|
| `UBGameMode NumPlayers`, `NumBots`, `MaxBots` | people, bots, and how many bots the server wants. **The path names the map**: `/Game/Maps/Garden/Garden.Garden:PersistentLevel.UBGameModeWaves_…`; during a change it is `/Game/Maps/Transition.Transition:…` |
| `UBGameMode OptionsString` | all options of the map: `?Name=Player?Game=WV?Difficulty=1?MapList=Garden,Kitchen?MaxPlayers=4?bIsLanMatch=1` |
| `UBGameSession MaxPlayers` | places |
| `UBGameState CurrentMode` | `Waves`, `Survival`, `Deathmatch`, `Plague`, `Zones`, `CTB`, `FreeRoam`, `SpinnerArena`, `TankBattle` |
| `UBGameState bIsTeamPlay` | `True` in team deathmatch and capture the battery |
| `UBGameState Difficulty` | `Easy`, `Normal`, `Hard`, `Nightmare` for `Difficulty=0` to `3` |
| `UBGameState CurrentWave` | from 0 on, 255 for none |
| `UBGameState MatchState` | `WaitingToStart` until somebody is there, `InProgress`, as in the engine |
| `UBGameModePvP MaxTime`, `MaxScore` | the limits that count, 600 seconds and 15 without options |
| `UBPlayerState PlayerNamePrivate`, `bIsABot`, `Ping`, `Team`, `Owner` | one line per player; **with `Owner = None` it is nobody any more**, such as the bots a game type with fewer places has no use for, which stay in the list; the number at the end of the path belongs to the player. The engine stores a quarter of the ping. `Team` is `Player` or `Enemy`, and stays after a change to a game type without teams |
| `UBPlayerState Scores` | `(Score=0,Deaths=1,Infections=0,Rank=0,Award=None,Wins=0,Losses=0)`. `Score` alone stays 0 |

## Changing the map

```
> servertravel /Game/Maps/Garden/Garden?Game=DM
```

- The full name of the map. With the short one (`Garden`) the server searches its disk, which takes five seconds in which it does nothing else.
- `ERROR: The map '<name>' is either short package name or does not exist.` if there is none, otherwise no answer. The connection stays open.
- **Options that are not named keep their value, and none can be removed.** Flags such as `TeamPlay` and `AutoBots` count as soon as they are there, `TeamPlay=0` and `-TeamPlay` do not help.
  `open <map>?<options>` starts without the old options; the engine does not take the players along (not seen).
- `Game=`: `WV` co-op, `SV` survival, `FR` free roam, `DM` and `TDM` deathmatch (with teams only if `TeamPlay` is there, also with `TDM`), `PL` plague, `ZO` or `KOTH` zones, `CTB` capture the battery, `SA` spinner arena,
  `TB` tank battle, `CL` collector. The server has the list in `getall GameMapsSettings GameModeClassAliases SHOWDEFAULTS`.
- Folder and name differ for some maps: `Arcade/Airhockey_Shuffle`, `Attic/Attic_Daytime`, `Hallway/Hallway_Hard`, `Hallway/Hallway_Simple`, `Shed/Shed_Arena`, `Toystore/ToyPalace`. The others are `Bathroom`, `Garage`, `Garden`,
  `KidsBedroom`, `Kitchen`, `NYApartment`, `Playground`, `Shed`, each in a folder of the same name.
- `Playground` with `PL` crashes the server.
