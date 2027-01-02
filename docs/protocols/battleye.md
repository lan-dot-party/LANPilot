# Arma Reforger: Steam query and BattlEye RCon

Measured on 2026-12-31 on version 1.9.0.42 (Linux) with one server, without players. Addresses are `192.0.2.x`.

| Port | Protocol | Purpose |
|---|---|---|
| 2001/UDP (`bindPort`) | the game's own | game |
| 17777/UDP (`a2s.port`) | A2S_INFO | status, without a password; only if the server's JSON has the section `a2s` |
| 19999/UDP (`rcon.port`) | BattlEye RCon | remote console; only if the JSON has the section `rcon` with a password |

opengsq knows the Steam query (`Source`), but not BattlEye RCon.

## Status and search in the LAN

The server answers `FF FF FF FF "TSource Engine Query" 00` at once, without a challenge, also as a broadcast:

```
< FF FF FF FF 49 00 "LANPilot test" 00 "#AR-Campaign_ScenarioName_Everon" 00 00 "RallyDLC" 00
  00 00  00 08 00  "dl" 00 00 "1.9.0.42" 00  A1  6A CD  00 00 00 00 00 00 00 00  00
```

- **The folder is empty and the app number 0.** The field for the game names an add-on (`RallyDLC`, which comes with the server). To tell the
  game, look for an empty folder together with a map that begins with `#AR-` or that add-on; servers with mods may show neither.
- **The map is a key of the game's translations**, such as `#AR-Campaign_ScenarioName_Everon`, or plain text if a scenario has a plain title. The
  titles are in `Language/localization.en_us.conf` of the game's data.
- **It names the scenario the server started with, for as long as the program runs**, also after another one was loaded.
- The port (`6A CD`, 52586) is not the game port and changes with every start of the program.
- The flag for a password is 0 although the server has one.
- A2S_RULES answers with no rules, A2S_PLAYER with nobody.

## BattlEye RCon

BattlEye's own description: <https://www.battleye.com/downloads/BERConProtocol.txt>. Every packet:

```
"BE"  <CRC32 of everything behind it, little-endian>  FF  <payload>
```

| Payload | Direction | Meaning |
|---|---|---|
| `00 <password>` | to the server | login |
| `00 01` / `00 00` | from the server | accepted / wrong password |
| `01 <n> <command>` | to the server | command number n, from 0 after every login |
| `01 <n>` | from the server | acknowledgement, here always empty |
| `02 <n> <text>` | from the server | message number n, from 0 after every login |
| `02 <n>` | to the server | acknowledgement of a message |

What Reforger's server does with it (it has an implementation of its own):

- **The answer to a command comes as messages.** The first repeats the command, then comes its output, if it has any:

  ```
  > 01 00 "#players"
  < 01 00
  < 02 01 "Processing Command: #players"
  > 02 01
  < 02 02 "Players on server: [Player#] ; [Player UID] ; [Player Name]"
  > 02 02
  ```

- **Nothing marks the end.** What works: send a second command that does not exist, for example `#lanpilot-1`. The message `Processing Command:
  #lanpilot-1` comes after the whole answer. Exception: `#ban create`, `#ban remove` and `#ban list` ask an online service, and their
  output comes about half a second later, behind the second command's.
- **The numbers are followed strictly.** A command that arrives twice runs once, so sending again is safe. One whose number is too high is
  **acknowledged but never run**: send the next command only after the acknowledgement of the last one.
- **One message at a time.** The next one waits for the acknowledgement; without it the server repeats the message after some seconds.
- **A message has at most 1015 bytes of text.** Longer output is cut at the end of a line, and that line break is missing then; a
  single longer line is cut in the middle.
- A command runs about every half second; both together take 0.5 to 1.2 seconds.
- Every client gets the answers to its own commands only. At most 16 clients.
- After 45 seconds without a packet the server drops the client without a word. Log in again; an empty command (`01 <n>`) keeps the login.
- Six wrong passwords in a row had no consequences.
- Everything travels in clear text, the password too.

### Commands

With `#` or without, lower case only. `"permission": "monitor"` in the JSON allows only some of them.

| Command | Output |
|---|---|
| `#players` | the heading above, then `\n<number> ; <identity> ; <name>` per player (read in the program) |
| `#kick <number>` | `Player '<name>' kicked!` (read in the scripts), `Player not found`, `Not Valid Player ID` |
| `#ban create <number, identity or name> <seconds> [<reason>]` | `Player '<name>' banned!` (read in the scripts), `Player not found`; 0 seconds are for ever |
| `#ban remove <identity or name>` | `Ban removed!`, also for somebody who was not banned |
| `#ban list [<page>]` | `Server has no bans to list.`, else a list with 25 entries per page |
| `#missions [<part>]` | see below |
| `#reload <part>` | nothing if it works; `error 'reload …'` for an unknown name or while a scenario loads |
| `#restart` | nothing if it works; `error 'restart'` while a scenario loads |
| `#shutdown` | not tried; ends the server (read in the program) |
| anything else | `unknown command 'nosuch'` |
| arguments missing | `invalid parameters 'kick'` |

There is no command for a message to the players: `#say` is unknown.

```
> #missions cah_castle
< Found 1 mission(s) matching filter "cah_castle":\n{F1A1BEA67132113E}Missions/CAH_Castle.conf
> #reload {f1a1bea67132113e}missions/cah_castle.conf
```

**`#reload` loads another scenario**, the first one whose name contains the text. The server compares with the name in lower case, but takes
the text as it is: with a capital letter in it nothing is ever found, neither by `#reload` nor by `#missions`.
Loading took 15 to 90 seconds on a slow machine; the console goes on answering.

Recorded for seven minutes with `"visible": false`: only HTTPS, no UDP.
