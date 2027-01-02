# SCP: Secret Laboratory: query

Measured on 2027-01-01 with server 14.2.9. The makers publish a [client library in C#](https://github.com/zabszk/SCP-SL-Remote-Query-Admin) (MIT). opengsq has a client for the game's public server
list, not for this.

| Port | What |
|---|---|
| 7777/UDP | the game |
| 7777/TCP (`query_port_shift` is added) | query, with `enable_query: true` |

There is no status without the password, and no search in the LAN. That the TCP port greets with exactly 38 bytes is a hint at the game.

## Frames

Numbers are big endian. Every frame is a length (2 bytes) and that many bytes.

**1. Server, in clear text:** length 36, then

| Bytes | Meaning | Example |
|---|---|---|
| 2 | largest frame the server takes (`query_rx_buffer_size`) | `10 00` = 4096 |
| 8 | its clock, seconds since 1970 | `00 00 00 00 6b 37 42 80` |
| 24 | random challenge | |
| 2 | it hangs up after that many milliseconds without a message | `27 10` = 10000 |

**From then on everything is sealed:** 32 random bytes (the nonce), then the message under AES-256-GCM with a tag of 16 bytes at its end. The key is the SHA-256 of the password in UTF-8. A nonce of 32 bytes is unusual (12 is the norm); the library has to support it.

**2. Client:** largest frame it takes (2), its clock (8), the challenge (24), flags (1), then

| Flag | Meaning |
|---|---|
| 1 | no answers of the admin panel |
| 2, 4 | send everything from the console / from the logs |
| 8 | answers of the admin panel with more details |
| 16 | give up rights: 8 bytes of permissions and 1 byte of kick power follow |
| 32 | a name for the logs follows, until the end |

**3. Messages, both directions:** number (4), clock (8), kind (1), text in UTF-8 until the end. The numbers of each side begin with 1 and grow by one. The server hangs up if a number is not the next one or a clock is more than `query_maximum_time_difference` (120 seconds) off.
A client can add the difference to the server's clock from the first frame.

| Kind | From the server |
|---|---|
| 0 | text of the console |
| 1 | error while carrying out |
| 2 | of the query itself: `Authentication successful!` |
| 3 | answer of the admin panel, serialized (flag 8) |
| 4, 5 | answer of the admin panel: done, refused |

Clients only send kind 0, a command.

## What to know

- **A wrong password** gets `Decryption failed!` in clear text, and without its length, then the connection ends. Who reads a length takes `De` for 17509 bytes. `Query server is full.` comes the same way instead of the first frame (`query_clients_limit`, 10).
- A frame larger than the client said it takes is dropped without a word.
- **No end of an answer, and some commands have none.** Commands are carried out in order, so `help <random word>` behind them marks the end: `Help for <word> isn't available!`.
- They are carried out once per tick: 60 times per second, once per second while nobody plays ("idle mode"). Several can be sent at once.
- While a round restarts, answers wait for about four seconds; the connection survives. After `/softrestart` it ends, and the port is closed for about 20 seconds.

## Commands

With `/` in front they are those of the admin panel; the answer begins with the command's name in capitals and `#`:

```
> /players
< (4) PLAYERS#<color=cyan>List of players (1):</color>\n- Anna: 76561190000000000@steam [2]\n
> /srvcfg
< (4) SRVCFG#Extended server configuration:\nServer name: …\nServer IP: auto\n…Server max players: 10\n…Whitelist: True\n…
> /roundtime
< (4) ROUNDTIME#Round time: 00:00:06.033        or (5) ROUNDTIME#The round has not started yet!
> /ban 2 0 Reason
< (4) BAN#Done! Kicked 1 player!                 0 players if there is none with this number
> /broadcast 10 Normal Hello
< (4) BROADCAST#Global broadcast sent.
> /nonsense
< (5) SYSTEM#Unknown command!
> nonsense
< (0) Command nonsense does not exist!
```

- The count in the player list includes dummies, which have no line. Names have no line breaks, angle or square brackets; the server takes them out.
- `/ban` needs a reason. Durations: minutes, or a number with `s m h d M y`.
- The second word of `/broadcast` is taken for its kind if it is `Normal`, `Truncated` or `AdminChat`; give it always.
- `help` lists the commands of the console, `/help` those of the panel: `<name> - <description> - Aliases: <a>, <b>`.
