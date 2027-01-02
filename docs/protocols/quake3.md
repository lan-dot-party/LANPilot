# Quake 3 family: Wolfenstein, Soldier of Fortune II, Medal of Honor

Measured on 2026-12-31 on dedicated servers of Return to Castle Wolfenstein (iortcw 1.51c), Wolfenstein: Enemy
Territory (2.60b), ET: Legacy (2.86.2), Soldier of Fortune II (1.02a with the data of 1.03) and Medal of
Honor: Allied Assault (1.11 with the Reborn patch), all on Linux. The numbers for Quake III Arena and Call of
Duty are in [../games/quake3.md](../games/quake3.md).

## Ports and search

Everything runs over the UDP game port. The status query also works as a broadcast.

| Game | Default port | Also ask | `getstatus`: `version` begins with | Protocol |
|---|---|---|---|---|
| Return to Castle Wolfenstein | 27960 | 27961–27963 | `iortcw ` | 60 (`com_protocol` 61) |
| Enemy Territory | 27960 | 27961–27963 | `ET 2` | 84 |
| ET: Legacy | 27960 | 27961–27963 | `ET Legacy` | 84 |
| Soldier of Fortune II | 20100 | 20101–20103 | `SOF2MP` | 2004 |
| Medal of Honor: Allied Assault | 12203 | 12204–12206 | `Medal of Honor Allied Assault` | 8 |

`gamename` is no key: on these engines it is the folder of the mod (`main`, `etmain`, `legacy`), and Medal of
Honor does not send it. The `gamename` of `getinfo` says `wolfmp` and `et` (Enemy Territory and ET: Legacy alike).

## Status

```
> FF FF FF FF "getstatus" 0A
< FF FF FF FF "statusResponse" 0A
  "\version\ET 2.60b linux-i386 May  8 2006\mapname\oasis\g_gametype\4\sv_hostname\A server"
  "\sv_maxclients\20\sv_privateClients\4\g_needpass\0\timelimit\30\gamename\etmain" 0A
  '0 48 "^1Bo^7b"' 0A                                  score, ping, name; one line per player
```

- One datagram, no challenge. A client that is still connecting is listed with ping 999. Bots are listed like
  people.
- Password: `g_needpass`, `0` or `1`, on Enemy Territory, ET: Legacy and Soldier of Fortune II. iortcw has it only in
  `getinfo`, Medal of Honor in neither of the two.
- `sv_maxclients` counts the private slots in; in `getinfo` they are taken off (20 and 16).
- Game types: iortcw `5` Objective, `6` Stopwatch, `7` Checkpoint. Enemy Territory `2` Objective, `3` Stopwatch, `4` Campaign,
  `5` Last Man Standing; ET: Legacy also `6` Map Voting. Soldier of Fortune II `dm`, `tdm`, `ctf`, `inf`, `elim`, `dem`. Medal of Honor `1`
  Free-For-All, `2` Team-Match, `3` Round-Based-Match, `4` Objective-Match; it also sends the name as `g_gametypestring`.
- `omnibot_playing` on ET: Legacy was `0` although bots played.

### Medal of Honor: a byte for the direction

Behind the four `FF` stands `02` in packets to the server and `01` in its answers. A query without it, or with another
value, is not answered.

```
> FF FF FF FF 02 "getstatus" 0A
< FF FF FF FF 01 "statusResponse" 0A "\version\Medal of Honor Allied Assault 1.11 linux-i386 Jul 22 2004\mapname\dm/mohdm1…"
```

The server also answers GameSpy's first protocol on UDP 12300 (`net_gamespy_port`), and that names the game port:

```
> "\info\"
< "\gamemode\openplaying\maxplayers\14\numplayers\0\gametype\Objective-Match\mapname\obj/obj_team4"
  "\hostport\12203\hostname\A server\final\\queryid\3.1"
```

### Too many questions

iortcw and ET: Legacy count the packets of every address, status queries and RCON together: about ten at once, then
one per second. What is too much gets no answer: of 20 status queries within 0.6 s two came back (the
RCON commands before them counted, too). Enemy Territory and Soldier of Fortune II answered all 20, Medal of Honor ten.

## RCON

```
> FF FF FF FF 'rcon "secret" status' 0A                Medal of Honor: 02 behind the FF
< FF FF FF FF "print" 0A "map: oasis" 0A "num score ping name …" 0A …
```

One command per packet, no login, the password in clear text. The answer has no end mark. A wrong password gives
`Bad rconpassword.` (ET: Legacy without the dot).

| | Pause between two commands | Answer |
|---|---|---|
| iortcw, ET: Legacy | see above | packets of about 1000 bytes |
| Enemy Territory | 500 ms, else dropped (450 ms was too short) | the same |
| Soldier of Fortune II | 500 ms, else dropped (450 ms was too short) | **one packet per piece of text**, down to a single blank; `cvarlist` is more than 3000 of them within 30 ms |
| Medal of Honor | two at the same moment lose the second, 100 ms is enough | packets of about 1000 bytes |

The tables of `status`:

```
Enemy Territory, Soldier of Fortune II, Medal of Honor
num score ping name            lastmsg address               qport rate
  0     0 CNCT An na              2200 192.0.2.5:53205        4000 99999

iortcw: no port, a colour code in front of the address
cl score ping name            address                                 rate
 0     0 CON An na           ^7192.0.2.5                             25000

ET: Legacy
num score ping name                                lastmsg address               qport rate  lastConnectTime
  6     3    0 ^o[BOT]^7Bean^7                           0 bot                       0 16384 907150
```

Ports above 32767 are printed as negative numbers by Soldier of Fortune II and Medal of Honor (`192.0.2.5:-30043`).
`CNCT`/`CON` and `ZMBI`/`ZMB` stand in the ping column while a client connects or leaves; the name is
empty in the second case.

## Pitfalls

- A command iortcw does not know goes into the chat as `server: <text>`.
- Enemy Territory's campaign has to be set and loaded in one step; see [../games/quake3.md](../games/quake3.md#campaigns).
- Medal of Honor stops answering for good when `sv_maplist`, `nextmap` or `gamemap` name a map it does not have.
- Soldier of Fortune II asks an internet server about every address that connects and lets the player wait about
  six seconds if that does not answer.
- **Reports to master servers:** with `dedicated 1` and empty `sv_master1` to `sv_master5` no server reported to the
  internet within 15 and once more 25 minutes. Medal of Honor sent two packets to a GameSpy master (UDP 27900) after its
  start; on this server, with the Reborn patch, they went to 127.0.0.1. Soldier of Fortune II sent only the
  questions about addresses that connected, to UDP 20112.

## Connecting, for tests

A slot can be filled without the game, up to "connecting": `getchallenge`, then `connect "<userinfo>"` with `protocol`,
`challenge`, `qport` and `name`. Everything behind `connect ` is compressed with the engine's adaptive Huffman code,
with the length before it as two bytes, high byte first. On Medal of Honor the additional byte comes before. Soldier of
Fortune II answers the challenge only when it is asked again after six seconds. The server drops such a
client after its timeout.

## Sources

Own measurements. For the campaign and the time limit the published sources of
[Enemy Territory](https://github.com/id-Software/Enemy-Territory), [RTCW-MP](https://github.com/id-Software/RTCW-MP) and
[ET: Legacy](https://github.com/etlegacy/etlegacy), for the connection to Medal of Honor
[OpenMOHAA](https://github.com/openmoh/openmohaa) (all GPL) were read; no code was taken.

## opengsq

opengsq-python's `Quake3` sends `getstatus` and `getinfo` in the form of the first four games and should read
them (not tried). It has nothing for Medal of Honor's additional byte; its `GameSpy1` asks the same port 12300 the
server answers on, but sends `\info\xserverquery` (not tried).
