# Teeworlds

| Game | Adapter | State |
|---|---|---|
| Teeworlds 0.7 | `teeworlds` | implemented, verified against a real server with test clients |

Measured on 2027-01-01 with the Linux server 0.7.5 from the project's [release page](https://github.com/teeworlds/teeworlds/releases). LinuxGSM fetches it from Steam and wants a Steam
login for that; the files of the release do without. Bytes and examples: [../protocols/teeworlds.md](../protocols/teeworlds.md).

**Teeworlds 0.6 and DDraceNetwork (DDNet) are not supported.** DDNet has the same console, but neither a list of maps nor limits, and speaks the older status query. What differs is in the
protocol file.

The server has an "external console" (TCP), off by default. Add to its configuration and start it again:

```
ec_port 8303
ec_bindaddr "0.0.0.0"
ec_password "<password>"
```

- `ec_port` may be the number of the game port, because the game uses UDP. Without `ec_bindaddr` the console answers only on the server itself. `sv_rcon_password` is something else:
  the console inside the game.
- **The password and everything else cross the network in clear text.** After three wrong passwords on one connection the server hangs up, and bans the address if `ec_bantime` is set. LANPilot sends
  a wrong one only once. At most four programs can be connected.
- **Status:** from the question the game's own server browser asks (UDP 8303), without a password. Spectators are counted as players.
- **Maps:** the server cannot list them over this console. LANPilot offers the sixteen that come with 0.7.5 and those in `sv_maprotation`. A map of your own therefore has to be in that line.
  All sixteen were loaded, the `ctf` maps in CTF and the others in DM, TDM, LMS and LTS.
- **A map change takes effect at once** (`sv_map`), without the ten seconds of results that `change_map` shows. If the server does not have the map, it goes on with the running one, and LANPilot says so.
- **Game types:** DM, TDM, CTF, LMS and LTS go with any map, except that LANPilot refuses CTF on `dm…` and `lms…` maps, which have no flags. Modified servers may ignore the
  game type (not tried).
- **Restart the match** is `restart`, **Reload the level** is `reload`.
- **Limits:** `sv_scorelimit` and `sv_timelimit`, the same for all game types; they count in the running match. With a time limit of one minute and a player on the server the match ended after one minute, and ten
  seconds later the next map came. The score limit was only read back.
- **Map rotation:** LANPilot sets `sv_maprotation`, which lasts until the server ends. The server goes on behind the running map, after `sv_matches_per_map` matches. It was seen to follow LANPilot's order at the end of a
  match. Names with blanks cannot be in the list, which takes 767 characters. The server looks for the running map's name anywhere in the text, so a map whose name **ends** like another's (`xdm1`, `dm1`) can
  lead it astray (read in the source).
- **Players, kick, ban:** tried with two test clients, whose names had quotation marks in them and looked like a part of the answer. Players see the reason. A ban is for the **address** and lasts until the server ends
  or `unban` is used. It also shuts the console for that address, so do not ban somebody who plays on the computer LANPilot runs on.
- **Message:** `say`; the clients received it with umlauts. Quotation marks become apostrophes and backslashes slashes.
- **Console:** commands that end the server or change the console's own password, port or address are refused. Typing `password` or `sv_rcon_password` alone shows the value.
- **LAN scan:** a broadcast to UDP 8303 to 8310, like the game's own. It finds the game port; the port of the console has to be entered.
- With `sv_register 0` the test server sent nothing to the internet.

**Not tried:** the real game, modified servers, bots (the game has none).
