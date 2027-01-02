# Necesse: status, search in the LAN, game connection

Measured on 2027-01-01 with the Linux server 1.4.1 and test clients; names of packets and fields were read in the server's program (Java, not obfuscated). The makers publish no description of the protocol.
opengsq does not know the game.

| Port | What |
|---|---|
| `port` in `server.cfg`/UDP, 14159 by default | the game, and the status without joining |
| 55169/UDP | the same once more, for searches in the LAN. If it is taken: 51868, 49745, 54198, 60631, 58737 or 61410, in this order |

There is no Steam query, no public list and no remote console. The dedicated server sent nothing to the internet in the first 90 seconds.

## Values

Big-endian. Texts are a u16 with the number of UTF-16 units, then UTF-16BE. A *block* is an i32 length and that many bytes.

**Yes/no values share a byte.** The first one opens a byte at its place; the next seven go into the following bits of *that* byte, also when other values have been written in between. The ninth opens a new byte.

## Packets

```
00                          bit 0: not split; bit 1: no time
00 01                       u16 number of the packet
...                         body
```

With bit 1 an i64 follows the number: when it was sent, in nanoseconds.

A body of more than 992 bytes is split. Each part is one datagram:

```
01                          bit 0: split
00 00 00 07                 i32 identifier, the same in all parts
00 00 00 03                 u16 index of this part, u16 number of parts
00 46                       only in the first part: u16 number of the packet (bit 1 of the first byte belongs to it)
...                         up to 992 bytes of the body
```

Nothing is acknowledged or repeated. Who needs to know whether something arrived has to ask.

The numbers are places in a list in the program, so **the later ones change with the versions**. In 1.4.1:

| Number | Packet | | Number | Packet |
|---|---|---|---|---|
| 0 | status | | 6 | joined |
| 1 | question for the status | | 7 | who are you? (the sender is not on the server) |
| 2 | ping | | 9 | other mods |
| 3 | join | | 10 | a password is needed |
| 5 | goodbye | | 89 | chat and commands |

## Status

Question, to the game port or as a broadcast to the ports for searches:

```
00 00 01  00 00  00 00 00 01
          u16 port to answer to, 0: the one the question comes from
                 i32, comes back in the answer
```

Answer, 58 bytes, from the port that was asked:

```
00 00 00
00 00 00 01                 the number of the question
01 02 03 04 05 06 07 08     i64, chosen at random when the world was made
00                          players, u8
06                          places, u8
4F                          yes/no values: password (bit 0), cheats (1), survival (2), hunger (3), no monsters (4), always PvP (5), outside characters (6), creative (7)
00 00 00 00                 i32, a sum over the mods; 0 without
00 05 00 31 00 2E 00 34 00 2E 00 31    version, "1.4.1"
02                          difficulty: casual, adventure, classic, hard, brutal
01 01                       what is lost by dying, how often there are raids
...                         more settings of the world
```

- **A server has no name**; the game itself lists "LAN Server".
- Everybody who is connected counts as a player, also without a character. The count is renewed twenty times a second.
- The answer from 55169 does not tell the game port. Joining over 55169 works as well. To recognise one server behind two ports, compare the number of the world.
- While the server saves the world to end, it goes on answering for two to three seconds.

## Joining

```
00 00 03
01 B6 9B 4B A6 30 F3 4E     i64, the number of the player: the game sends the Steam ID. Here 123456789012345678
00 00 00 00                 the sum over the mods, as in the status
C9 FB 4E B0                 Java's hashCode() of the password for players, here "secret"; 0 for none
00 05 00 31 ...             version, exactly as in the status
00                          yes/no: two settings of the player
00 00 00 05  FF 00 00 00 00 block: no additional content
```

**The server believes the number.** It asks neither Steam nor the client for a proof, and nothing is encrypted. 1 to 500 belong to the developers and are refused. The answer is one of:

- **6, joined:** i64 session, u8 slot, u8 places, i64 number of the world, yes/no "characters from other worlds allowed", yes/no "new here", and, if "new here" is set, u8 rights: 0 user, 1 creative settings, 2 moderator, 3 admin, 4 owner. Without it
  a description of the character can stand in between. More follows.
- **10:** a password is needed and none was sent. **9:** other mods.
- **5, goodbye:** u8 slot (255: nobody in particular), u8 reason, block. Reasons: 2 kicked (text), 3 no answer, 4 server stopped, 7 wrong password, 9 banned, 10 other version, 11 this number is already playing, 12 full, 13 left by themselves (text).

A join that is repeated from the same port gets another 6. Ping (2) has an i32 that has to be sent back; the first comes after two seconds. Who sends nothing at all is dropped after about 35 seconds.

To leave, send `00 00 05`, the slot, `0D` and a block with an empty text (`00 00 00 02 00 00`). **Any other reason is ignored**, and the place stays taken until the time is up. The server tells everybody about the goodbye, the sender included.

## Chat and commands

```
00 00 59                    89
00                          the own slot
00 00 00 0E                 block
00 00                       kind of text: 0 plain
00 05 00 2F 00 68 00 65 00 6C 00 70    "/help"
```

Kinds of texts: 0 plain; 1 one of the game's own: category, name, u16 count, and for each value its name and a block with a text; 2 several in a row: u16 count, blocks. `§` and a letter or `#` and hexadecimal digits are colours.

What the server says has slot 255. Commands begin with `/` and work without a character. Only the sender gets the answer, one packet for each line.

- **The rights:** the option `-owner <number>` of the server makes whoever joins with this number the owner. `-owner <name>` does the same for a name, which everybody can choose.
- **The end of an answer:** send `/help <a random word>` behind the command; the answer repeats the word (`… for <page/command> is not a number`). An unknown command would do as well, but makes the server forget that it waits for a confirmation: cheats
  have to be sent twice.
- **Forged answers:** `/me` is open to everybody and makes the server say `<name> <anything>` to all. A player called `Slot` can produce a line that looks like one of the list of players.
- `/players` answers with

  ```
  Players online: 2/6
  Slot 1: 572151549916377337 "[teleport=Ben]", latency: 12, level: [setlevel=surface],conn: 192.0.2.7:37403
  Slot 2: 123456789012345678 "[teleport=player123456789012345678]", latency: 0, level: [setlevel=surface],conn: 192.0.2.8:51939
  ```

  Somebody without a character is called `player` and their number. Names have letters, digits and spaces, up to 30 characters. They are meant to be unique, but two players who were new at the same time had the same one.
- `/kick "<name>" "<reason>"` takes no number. The server compares without regard to upper and lower case, and takes the first name that *contains* the text if none is equal. An empty reason in quotation marks is an error.
- `/ban <number or name>`: if the player is online, the **name** is banned and the player thrown out. If not, the text itself is banned. So a ban on a number needs the player to be gone.
- `/say "<text>"`: without quotation marks the server drops `"`, `'` and double spaces.
- `/stop` (also `/quit`, `/exit`) saves and ends the server.

## Who learns the number of an owner

The number is all that protects the server, and it gets around:

- Packet 66 with a slot is answered with the data of the player there (70), **the number included, for everybody who is on the server**. The game itself sends it when it hears of a slot it does not know, and it hears of a slot when that player answers
  a ping: the server announces the delay (69) to all. So stay for less than two seconds, or do not answer pings. Somebody with a program of their own can still ask for all slots all the time; this was tried and worked.
- Moderators see it in `/players` and, also later, in `/playernames`.
- The server writes it into its log with every join.

Use a random number that is used for nothing else, never a Steam ID.
