# Wurm Unlimited: Java RMI

Measured on 2027-01-01 with the Linux server 1.9.1.5, without players. The methods were read in the program. opengsq does not know the game; the Steam query works as usual. What is here about Java RMI holds for other servers written in
Java as well; it follows the specifications of [RMI](https://docs.oracle.com/javase/8/docs/platform/rmi/spec/rmi-protocol.html) and [serialization](https://docs.oracle.com/javase/8/docs/platform/serialization/spec/protocol.html).

| Port | What |
|---|---|
| 3724/TCP (`externalport`) | the game |
| 27016/UDP (`queryport`) | Steam query, also by broadcast: folder `wurmunlimitedserver`, the tags have `version=1.9.1.5;`. It has no rules, and no list of players |
| 7221/TCP (`rmiport`) | RMI registry with one entry, `wuinterface`, only with `USE_INCOMING_RMI=true` in the world's `wurm.ini` |
| 7220/TCP (`rmiregport`) | the object behind it. The names of the two options are the wrong way round. A second, empty registry answers here too, even without `USE_INCOMING_RMI` |
| 48020/TCP | connections between servers |

## A call

All numbers are big endian. Every call can have a connection of its own, which the server closes behind its answer:

| Bytes | Meaning |
|---|---|
| `4a 52 4d 49 00 02` | `JRMI`, version 2 |
| `4c` | one call per connection |
| `50` | call |
| `ac ed 00 05` | Java's serialization begins |
| `77 22` | 34 plain bytes follow |
| 22 bytes | number of the object; all 0 for the registry |
| 4 bytes | operation: 2 for "look up" in the registry, -1 for a method |
| 8 bytes | 4905912898345647071 for the registry, otherwise the number of the method |
| … | the arguments: a text is `74`, its length in two bytes and UTF-8; an `int` is `77 04` and four bytes |

**The number of a method** is made of the first eight bytes of a SHA-1, read from the back (little endian). It is taken over name and types as the JVM writes them, with the length in two bytes in front: `getPlayerCount(Ljava/lang/String;)I` is 889386702544156865.

The answer is `51`, `ac ed 00 05`, and a block of plain values: 1 for a result or 2 for an exception, 14 bytes for the server's housekeeping, and then the result if it is a plain value. Objects follow behind the block.

```
> … getPlayerCount, password
< 51 ac ed 00 05 77 13 01 <14 bytes> 00 00 00 00
> … getServerStatus, password
< 51 ac ed 00 05 77 0f 01 <14 bytes> 74 00 0f "Up and running."
```

**Looking up** `wuinterface` returns a proxy. In what its handler wrote are the text `UnicastRef`, host, port (four bytes), the object's number (22 bytes) and one more byte. The host is what the server takes for its own address, so stay with the address you have asked. The
object has another number after every start; the old one gets `java.rmi.NoSuchObjectException`.

Maps come as `java.util.HashMap`: besides its fields the class writes a block with two numbers, then key and value by turns. From the second one on, numbers as keys only refer to the description of their class.

## Methods

The interface has about 130. The first argument is always the "intra server password", the column `INTRASERVERPASSWORD` of the local server in `sqlite/wurmlogin.db`. **It is empty at first.** A wrong one ends with a `java.rmi.ServerException` caused by
`java.rmi.AccessException: Access denied.` An unknown method, also one with other types, with `java.rmi.UnmarshalException`.

| Method (the password left out) | Result |
|---|---|
| `int getPlayerCount()` | |
| `String getServerStatus()` | `Up and running.`, or `Shutting down in 12 seconds: Reason: …` |
| `String getUptime()`, `getWurmTime()` | `3 minutes`; `It is 10:06:46 on day of Tears in week 2 of …` |
| `Map<String, String> getPlayerIPAddresses()` | name and address of everybody online, without players who have rights |
| `Map<Integer, String> getKingdoms()`, `Map<Long, String> getPlayersForKingdom(int)` | number and name of everybody online in a kingdom |
| `void broadcastMessage(String)` | to everybody |
| `String ban(String name, String reason, int days)` | `Login server banned Testy: x for 1 days.` Only marks the account: who is online stays. Only on a login server (`loginserver=true`), otherwise a text that says so |
| `String pardonban(String name)`, `String addBannedIp(String ip, String reason, int days)`, `removeBannedIp(String ip)` | |
| `void startShutdown(String who, int seconds, String reason)` | warns the players, saves and ends the program |

There is none to throw somebody out. Others give money, change passwords, mail addresses and rights: whoever has the password owns the server.
