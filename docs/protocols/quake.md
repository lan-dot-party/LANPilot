# Quake II, QuakeWorld, Warfork, Xonotic: status and RCON

Measured on 2026-12-31 on dedicated servers of Quake II (3.20), QuakeWorld (MVDSV 1.10 with KTX 1.45),
Warfork (2.15) and Xonotic (0.8.6, DarkPlaces), all on Linux. Quake III Arena and its relatives are in
[quake3.md](quake3.md), Quake Live in [quakelive.md](quakelive.md).

## Ports and search

Everything runs over the UDP game port, every datagram begins with `FF FF FF FF`, and the status query also
works as a broadcast.

| Game | Default port | Also ask | Query | How to tell the game |
|---|---|---|---|---|
| Quake II | 27910 | 27911–27913 | `status` | `gamedate` present, `protocol` 34 (35 and 36 on newer engines, not measured) |
| QuakeWorld | 27500 | 27501–27503, 28501–28504 (nQuake) | `status` | `*version`; KTX: `ktxver` |
| Warfork | 44400 | 44401–44403 | `getstatus` | `gamename` is `Warfork` |
| Xonotic | 26000 | 26001–26003 | `getstatus` | `gamename` is `Xonotic` |

## Status

```
> FF FF FF FF "status" 0A                                                                 Quake II
< FF FF FF FF "print" 0A "\mapname\q2dm1\needpass\0\maxspectators\4\gamedate\Oct 14 1998\gamename\baseq2"
  "\hostname\A server\maxclients\8\protocol\34\cheats\0\timelimit\30\fraglimit\30\dmflags\16"
  "\version\3.20 i386 Oct 14 1998 Linux\deathmatch\1" 0A
  '0 16 "Ann B"' 0A                                              score, ping, name; one line per player

> FF FF FF FF "status" 0A                                                                 QuakeWorld
< FF FF FF FF "n\maxfps\77\*version\MVDSV 1.10\*gamedir\qw\hostname\A server\ktxver\1.45\timelimit\10"
  "\deathmatch\3\mode\2on2\status\Standby\maxclients\4\map\dm4" 0A
  '1 0 0 999 "Ann B" "" 1 0' 0A 00                  user id, frags, minutes, ping, name, skin, two colours

> FF FF FF FF "getstatus" 0A                                                              Warfork
< FF FF FF FF "statusResponse" 0A "\version\2.15 x86_64 Nov 12 2024 Linux\g_gametypes_available\bomb ca ctf "
  "\g_match_time\Warmup\g_needpass\0\gamename\Warfork\mapname\wfdm1\protocol\26\sv_hostname\A server"
  "\sv_maxclients\16\sv_skilllevel\1\gametype\ca\clients\3\bots\3" 0A

> FF FF FF FF "getstatus" 0A                                                              Xonotic
< FF FF FF FF "statusResponse" 0A "\gamename\Xonotic\modname\data\gameversion\806\sv_maxclients\8\clients\3"
  "\bots\3\mapname\boil\hostname\A server\protocol\3\qcstatus\dm:0.8.6:P1:S5:F1:TINVALID:MXonotic::score!!"
  "\d0_blind_id\1 …" 0A
  '2 0 "[BOT]Airhead"' 0A
```

- **Quake II's and QuakeWorld's keys are not Quake 3's:** `hostname`, `maxclients`, `needpass`, and `map` on QuakeWorld.
- **QuakeWorld:** the answer ends with a zero byte. Limits of 0 are left out. `status` leaves out the spectators;
  `status 31` adds them, with `S` in place of the frags, and one more field per line. Watchers of other
  servers send `-9999` or a name that begins with `\s\` (from other projects, not measured). A client that is still
  connecting has ping 999.
- **QuakeWorld's letters:** the font has every character a second time at +128, in brown. Golden digits are
  18 to 27, brackets 16 and 17. Bytes 137 and 138 are such letters and not the tabulator and the line feed: who
  masks with 127 *before* splitting lines lets a name forge a line.
- **Warfork** counts the bots in `clients` and `bots` but has no lines for them.
- **Xonotic's `qcstatus`:** game type (`dm`, `tdm`, `ctf`, …), version, `P` number of changed settings, `S` free places, `F` flags,
  `T` terms of service, `M` mod, then the scores. Names carry colours as `^1` and `^xF80`; `^^` is the character.
- **DarkPlaces answers `getstatus` and `getinfo` once per second and address** (`net_getstatusfloodblockingtimeout`) and drops
  the rest without a word; the port of the sender does not matter. A second program on the same computer uses that up.
- Xonotic with `sv_public -1` answers no query from outside (from the engine's source, not measured).

## RCON

### Quake II and Warfork

```
> FF FF FF FF 'rcon "secret" status' 0A
< FF FF FF FF "print" 0A "map              : q2dm1" 0A "num score ping name            lastmsg address …"
```

- The password travels in clear text. A wrong one: `Bad rcon_password.` There is no end marker; an answer
  without output is an empty `print`.
- **Quake II** puts the words of the command together again with single spaces: quotation marks are lost, so
  `sv_maplist "a b"` sets `a`. It then replaces `$name` by the value of the setting. **`say $rcon_password`
  shows the password to everybody.** `gamemap` with a map that does not exist hangs the server.
- **Warfork** begins every answer with `Rcon Packet <address of the sender>:<port>` (`sv_showRcon`), keeps quotation marks,
  replaces nothing, and cuts answers after one packet of 1399 bytes.

### QuakeWorld (MVDSV)

With `sv_crypt_rcon 1`, the default, the password is replaced by a hash:

```
stamp  = time as 8 bytes, lowest first, in 16 capital hexadecimal digits        "6FFA356B00000000"
digest = SHA1("rcon " + password + stamp + " " + every word of the command followed by a space)
> FF FF FF FF "rcon " digest (40 capital hexadecimal digits) stamp " " command 0A
< FF FF FF FF "n" text 00
```

- The words are the engine's: what stands between quotation marks is one word, without the marks.
- The server's clock may differ by `sv_timestamplen` seconds (60). 32-bit servers send 4 bytes of time (from the source, not
  measured).
- Long answers come in packets of about 1340 bytes.
- **`Bad rcon_password.` is also the answer to too many commands:** `sv_rconlim` per second, from all addresses
  together (10 by default, 3 in nQuake). Every command counts twice, because the server also compares the password with
  `master_rcon_password`. Wait a second and try again before you believe it.
- As on Quake II quotation marks are lost and `$name` is replaced, also in `say`.

### Xonotic (DarkPlaces)

```
> FF FF FF FF "getchallenge"
< FF FF FF FF "challenge " challenge                                    11 characters here; more may follow behind a zero byte
> FF FF FF FF "srcon HMAC-MD4 CHALLENGE " digest (16 bytes) " " challenge " " command
< FF FF FF FF "n" text
```

- `digest` = HMAC-MD4 with the password as the key over `challenge " " command`, as 16 raw bytes. OpenSSL 3 no longer
  offers MD4.
- A challenge is good for one command, from the address *and port* that asked for it.
- This form works with every `rcon_secure`. With 0 and 1 the server also takes `srcon HMAC-MD4 TIME` with the seconds since
  1970 in place of the challenge; with 0 also `rcon password command`. Xonotic 0.8.6 has 1: the plain form
  gets no answer.
- **A wrong password gets no answer** on 0.8.6 (newer engines: `server denied rcon access to …`, from the source). Every accepted
  command gets at least an empty `n` packet, so silence after a challenge means a wrong password or a lost packet.
- Several commands fit into one packet with zero bytes between them (from the source). `;` separates nothing.
- `map` with an unknown name ends the running game, and the server never answers again. Use `changelevel`.

## Reports to master servers

Within more than an hour no packet left the network from Quake II (`public 0`, no `setmaster`), QuakeWorld (no `setmaster`) and
Warfork (`sv_public 0`, empty `masterservers`). Xonotic reports before it reads `server.cfg`; `sv_public 0` has to
stand in `autoexec.cfg`.

## Connecting, for tests

QuakeWorld: `getchallenge` is answered by `c` and a number; `connect 28 <qport> <number> "\name\x\spectator\0"` by `j`. The client
is then listed as "connecting" until it times out. Quake II works with a real client without a screen: Yamagi
Quake II with its software renderer and `SDL_VIDEODRIVER=dummy`.

## Sources

Own measurements. The hash of MVDSV, the challenge of DarkPlaces and KTX's modes were read in the published sources of
[MVDSV](https://github.com/QW-Group/mvdsv), [KTX](https://github.com/QW-Group/ktx),
[DarkPlaces](https://github.com/DarkPlacesEngine/DarkPlaces) and
[Warfork](https://github.com/Warfork/warfork-qfusion) (all GPL); no code was taken. MD4 is
[RFC 1320](https://www.rfc-editor.org/rfc/rfc1320).

## opengsq

opengsq-python has `Quake1` (QuakeWorld), `Quake2`, `Quake3` and `Warfork`, which send these queries (not tried here). None of them knows
the encrypted RCON of MVDSV and DarkPlaces, or that DarkPlaces answers only once per second.
