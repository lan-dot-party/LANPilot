# Teeworlds: server information, external console

Measured on 2027-01-01 with the Linux server 0.7.5, with test clients, and compared with the [source](https://github.com/teeworlds/teeworlds) (free licence like zlib's).
What DDraceNetwork 20.3 does differently was measured as well. opengsq does not know the game.

| Port | What |
|---|---|
| 8303/UDP (`sv_port`) | the game and the information; the game looks on 8303 to 8310 in the LAN |
| `ec_port`/TCP | external console ("econ"), off by default |

## Information (0.7)

Two steps: get a token, then ask with it. Both requests may be sent again.

**1. Token.** A control packet of 519 bytes: header `04 00 00`, token `ff ff ff ff` (none yet), message `05`, four bytes of your own choice, and 508 zero bytes.
**Shorter requests are not answered**, so that nobody can use the server to flood others.

```
> 04 00 00  ff ff ff ff  05  01 02 03 04  (508 x 00)
< 04 00 00  01 02 03 04  05  d5 7a 25 e6                 the server's token
```

This request **also works as a broadcast**: every server answers with its token from its own address. Measured with a directed broadcast to the LAN.

**2. Information.** Header `21`, the server's token, your four bytes, then `ff ff ff ff "gie3"` and a number below 64 that comes back:

```
> 21  d5 7a 25 e6  01 02 03 04  ff ff ff ff 67 69 65 33  05
< 21  01 02 03 04  d5 7a 25 e6  ff ff ff ff 69 6e 66 33  05
  "0.7.5" 00  "Test" 00  "" 00  "dm1" 00  "DM" 00        version, name, host name, map, game type
  01  01  01  10  01  10                                 flags, level, players, places, clients, most clients
  "Anna" 00  "clan" 00  40  00  00                       for each client: name, clan, country, score, kind
```

- Flags: 1 a password is needed, 2 the score is a time. Level: 0 to 2, what the operator thinks of the players' skill.
- "Players" are without spectators, "clients" with them. Kind: 0 player, 1 spectator.
- **Numbers** have six bits in the first byte, and seven in every further one, low bits first. Bit 80 says that another byte follows, bit 40 of the first byte that the number is negative, and then it is
  `-1 - value`: `10` is 16, `80 01` is 64, `40` is -1.
- Texts are UTF-8. The token is good for some seconds (16 to 32 in the source).

## Information (0.6, DDraceNetwork)

One request, which a 0.7 server does not answer: ten bytes `ff`, `"gie3"`, a byte that comes back.

```
> ff ff ff ff ff ff ff ff ff ff 67 69 65 33 07
< ff ff ff ff ff ff ff ff ff ff 69 6e 66 33  "7" 00
  "0.6, 20.3" 00  "Test [0/128]" 00  "ctf1" 00  "DDraceNetwork" 00  "1" 00  "0" 00  "16" 00  "0" 00  "16" 00
```

Number, version, name, map, game type, flags, players, places, clients, most clients. **All numbers are texts here**, the one you sent as well. DDraceNetwork writes the real number of clients into the name, because this answer has room for 16 only. It also
answers the token request of 0.7, and then sends this same form.

## External console

`ec_port` and `ec_password` have to be set, and `ec_bindaddr` if it is to be reached from elsewhere. Lines of UTF-8 in clear text:

```
< Enter password:\n\0\0
> secret\r\n
< Authentication successful. External console access granted.\n\0\0
< [08:05:27][econ]: cid=0 authed\n\0\0
> sv_timelimit\r\n
< [08:05:30][server]: cid=0 cmd='sv_timelimit'\r\n\0
< [08:05:30][Console]: Value: 0\r\n\0
```

- **Each line is followed by one or two zero bytes.** The server ends lines the way your first line ended; before it knows that, with `\n`. Take zero bytes off the beginning of a line.
- Wrong password: `Wrong password 1/3.`; after the third the connection is closed, and the address banned for `ec_bantime` minutes if that is not 0. A banned address is hung up on without a word, and a **ban of
  a player counts for the console, too**. An open connection survives it.
- At most four connections. Who does not send a password is dropped after `ec_auth_timeout` seconds.
- **Everything that is printed comes to every connection**, as `[time][part of the server]: text`. What a player writes has the part `chat`. The part is the only thing that
  tells a server's line from a player's text, so look at it.
- **Answers have no end.** Send `echo <random word>` behind a command and wait for `[Console]: <random word>`.
- A setting typed alone shows `Value: …`, **passwords as well**. With a word it is changed, without an answer, and numbers that are too large are set to the largest one.
- `;` separates commands, `#` begins a comment, except in quotation marks. Inside them `\"` and `\\` stand for the character.
- Unknown commands: `[Console]: No such command: foo.`

```
> status
< [08:11:14][server]: id=0 addr=192.0.2.20:45807 client=705 name='Anna' score=0 \r\n\0
< [08:11:14][server]: id=1 addr=192.0.2.21:50112 connecting\r\n\0
```

A name has at most 16 letters and may contain anything but control characters, such as `' score=9`. Read the line from its end.

| Command | Effect |
|---|---|
| `sv_map <name>` | loads another map at once. If that fails, `[server]: failed to load map. mapname='…'` follows, and `sv_map` has the running map again |
| `reload` | loads the running map again |
| `change_map <name>` | ends the match, loads the map after ten seconds, and says nothing. Without a name: the next one of `sv_maprotation` |
| `sv_gametype <dm, tdm, ctf, lms, lts>` | counts from the next map on |
| `sv_maprotation "<name> <name>"` | separated by blanks, commas or semicolons |
| `kick <id> [reason]`, `ban <id or address> [minutes] [reason]` | 0 minutes is for good; bans are not saved. |
| `say <text>` | `*** text` in everybody's chat |

**DDraceNetwork** has the same login and the same zero bytes, but writes `2027-01-01 08:12:29 I config: Value: ctf1`, `I chatresp: No such command: foo.` and `I console: <word>` for `echo`. It answers up to a second late while nobody is on the
server, and has no `sv_timelimit`, `sv_scorelimit` or `sv_maprotation`.
