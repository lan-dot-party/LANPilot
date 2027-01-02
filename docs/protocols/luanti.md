# Luanti (Minetest): search in the LAN, game connection, chat commands

Measured on 2027-01-01 with the Linux server 5.18.0 (protocol 54) and test clients, and repeated with 5.10.0 (protocol 46). Names and numbers of messages are those of the server's source
([networkprotocol.h](https://github.com/luanti-org/luanti/blob/5.18.0/src/network/networkprotocol.h), LGPL-2.1-or-later; only facts are taken from there, no code). `doc/protocol.txt` in the same place is from 2011.
opengsq does not know the game.

| Port | What |
|---|---|
| `port` in `minetest.conf`/UDP, 30000 by default | everything |

There is no query for the status and no remote console. A server tells its name, version and players only to those who have joined, or to the public list if `server_announce` is on. Without it, 5.18.0 sent
nothing to the internet in the first 75 seconds.

## Datagrams

Big-endian. Every datagram begins with

```
4f 45 74 03        always
00 01              u16 sender: 1 the server, 0 somebody without a number, otherwise the number the server gave
00                 u8 channel: 0, 1 or 2; each counts for itself
```

Then, by the first byte:

| Byte | What follows |
|---|---|
| `00` control | `00` and u16: acknowledges this number; `01` and u16: "this is your number"; `02`: ping; `03`: goodbye |
| `01` message | u16 number of the message, body |
| `02` piece | u16 number of the message that is split, u16 how many pieces, u16 index, data. Together they are a message as above, with its number |
| `03` reliable | u16 number, then one of the other three. Is repeated until it is acknowledged on the same channel, and read in order |

Reliable numbers begin with 65500 (`ffdc`) in both directions and go on with 0 after 65535. Who was silent for 30 seconds is dropped; both sides send a ping every five.

## Search in the LAN

A server answers everybody who knocks, also by broadcast. Knock: a reliable ping of somebody without a number.

```
> 4f457403 0000 00  03 ffdc  00 02
< 4f457403 0001 00  03 ffdc  00 01 9146      your number is 9146
< 4f457403 0001 00  00 00 ffdc               got it
```

The first answer shows that this is a Luanti server, and nothing else. It is not repeated unless one knocks again, and according to the source the server forgets the visitor after 30 seconds of silence. Nothing appears in the game or its log.

A little more without joining: the message 02 below, with a name. The answer has the version of the protocol, from which the version of the game follows (54: 5.18, 46: 5.10).

## Joining

Texts are a u16 length and UTF-8; *wide* texts a u16 number of units and UTF-16BE. All of it is sent reliably. The game uses channel 1 for joining and 0 for chat, but the server does not look at it. **Use one channel
for everything**, then the server reads in the order of sending.

| Message | From | Body |
|---|---|---|
| 02 | client | `ff` newest format of map data (the server takes the smaller one), u16 0, u16 oldest and u16 newest version of the protocol, name |
| 02 | server | u8 format, u16 0, u16 version of the protocol, **u32 ways to log in**, empty text |
| 50, or 51 and 52 | client | the password, see below |
| 60 | server | salt and challenge, after 51 |
| 03 | server | welcome: 28 bytes nobody needs here |
| 11 | client | language as a text, may be empty |
| 43 | client | u8 major, minor, patch, 0; text with the version; u16 version of the forms. The server does not check it; LANPilot sends 0.0.0 and its name |
| 0a | server | refused, at any time: u8 reason, text, u8 |

```
> 0002  ff 0000 0025 0036  0008 566563746f725f31      "Vector_1", protocols 37 to 54
< 0002  1d 0000 0036 00000004 0000                    the name is new
< 0002  1d 0000 0036 00000002 0000                    the name has a password
> 0011  0000
> 0043  00000000 0008 4c414e50696c6f74 0001           "LANPilot"
```

**11 and 43 can follow each other at once.** There is no need to wait for the descriptions of all blocks and objects or to ask for the pictures. The server sends the former anyway (40 kB with Minetest Game, 800 kB with Mineclonia),
in pieces, on the channel of everything else. From 43 on the visitor is in the world and **everybody reads "joined the game"**.

Reasons for 0a: 0 wrong password, 3 version, 5 name, 6 full, 8 the name is already there, 10 see text (kicked, banned, refused by a mod), 11 the server ends, 12 it crashed.

Who comes back at once after leaving is sometimes let in and then dropped with a goodbye and no reason, because the server has not finished with the last visit. A second later it works.

### Password

Ways to log in, as bits: 1 a very old form, 2 SRP, 4 a new name.

It is SRP-6a as in [RFC 5054](https://www.rfc-editor.org/rfc/rfc5054) with SHA-256, the group of 2048 bits and g = 2. Numbers are sent without zeros in front. What the RFC leaves open or this does differently:

- `x = H(salt | H(name in small letters ":" password))`.
- `k = H(N | g)` and `u = H(A | B)` with both filled up to 256 bytes.
- `K = H(S)`, `M = H( H(N) xor H(g) | H(name as typed) | salt | A | B | K )`, here without filling up (g is one byte).

For a new name the client sends message 50: salt, verifier `v = g^x`, u8 whether the password is empty. **Who comes first under a name chooses its password.** Otherwise 51: A and u8 1; the server answers with 60: salt
and B; then 52: M. The server answers a right proof with 03 but does not prove itself. Nothing after the login is encrypted or signed.

To check an implementation: name `Vector_1`, password `testtest`, salt `4d5017b128e60202c00ec7e9b756080f`; verifier, a challenge and the proof a real server accepted are in
[test_luanti.py](../../tests/test_luanti.py).

## Players

Message 56 from the server: u8 kind, u16 how many, names. Kind 0 is the whole list, oneself included, and comes once after joining; 1 somebody came, 2 somebody left. Names only: no ping, no address.

```
< 0056  00 0001 0008 566563746f725f31
```

Message 41: u16 how many, names of the privileges one has. It comes after joining and whenever they change.

## Chat and commands

Message 32 to the server is a wide text. A line that begins with `/` is a command, and only its sender gets the answer. Message 2f from the server: u8 1, u8 kind, two wide texts (the sender, always empty here; the line), u64 time.

```
> 0032  0009 002f006b00690063006b002000620065006e      "/kick ben"
```

- **Texts of the game carry marks for translation**: `ESC(T@__builtin)Kicked ESCFbenESCE.ESCE` is "Kicked ben." without the marks, colours are `ESC(c@#00ffff)`. Everything from ESC to the closing bracket, or ESC and one letter, can be dropped.
- **Where an answer ends:** a command gets any number of lines, often none. Message 18 (u16 length and a name) leaves a channel for mods. If one is not in it, nothing happens, and the server answers with message 58: u8 3 and the name.
  Sent before and after a command with two random names, it encloses the answer. It works whether mods may use channels or not, and is not counted as a chat line.
- **Limit:** five lines at once, then one per second (`chat_message_limit_per_10sec`). One too many is not executed; the answer is of kind 3 and begins with "You cannot send more messages". According to the source the server kicks after 50 of them in a row.
- Lines have at most 500 characters (`chat_message_max_size`).
- `/status` answers `# Server: version: 5.18.0 | game: Minetest Game | uptime: 3min 48s | max lag: 0.124s | clients: ben, lanpilot`, `/set max_users` answers `max_users = 4`. `/help` opens a window; `/help all -t` lists the commands as text.
- **`/ban` bans an address** and at once throws out everybody who has it, the one who typed it included.

## Who may do what

The player called like `name` in `minetest.conf` has all privileges the server itself knows, and may join a full server. Others get privileges with `/grant`; `server`, `ban`, `privs` and `password` also open a full server.
Everybody who has joined counts towards `max_users`.

## For a notifier

A status with players needs a visit, which everybody sees. Without one: knock, and take the version from message 02. Servers with `server_announce` are listed with players at `https://servers.luanti.org/list` (not tried).
