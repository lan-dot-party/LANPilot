# Minecraft: Java Edition: status, query, RCON, management server

Measured on 2026-12-31 on Linux: original server 26.4.1 and Paper 26.4.1; the answers also on 1.7.10, 1.12.2, 1.16.5 and 1.20.1.

| What | Port | Switched on by | Password |
|---|---|---|---|
| Server list ping | TCP 25565 (`server-port`) | default (`enable-status`) | no |
| Query (GameSpy 4) | UDP 25565 (`query.port`) | `enable-query=true` | no |
| RCON | TCP 25575 (`rcon.port`) | `enable-rcon=true`, `rcon.password` | yes, clear text |
| Management server (JSON-RPC) | TCP, no default | `management-server-enabled=true` (since 1.21.9) | bearer token |

## Server list ping

A *varint* holds seven bits per byte, the lowest first; bit 0x80 says that more follow. A packet is the length of the rest, its
number, its fields. Strings are UTF-8 behind their length in bytes. Both requests may go out together:

```
> 14 00 FF FF FF FF 0F  0A "192.0.2.10"  63 DD  01     handshake: version -1, address, port (big-endian), 1 = status
> 01 00                                               status request
< 67 00 65 {"description":"A server","players":{"max":20,"online":0},"version":{"name":"26.4.1","protocol":779}}
```

- The version in the request does not matter for the status; -1 is what tools send.
- `description` is a string **or** a "text component": an object with `text` and `extra` (more components), or a list. 1.12.2 to
  1.20.1 send `{"text": "…"}`, 1.7.10 and 26.4.1 a plain string. Color codes (`§a`, `§l`) may stand in any of them, line breaks too.
- `players.sample` lists some of the players with their UUIDs: `{"id":"8071873f-…","name":"Anna"}`. It is missing while nobody plays.
- Paper writes its name into the version: `Paper 26.4.1`. `favicon` is a PNG as a data URL, so allow some 100 KB.
- **While 1.16.5 was starting it answered `{}`**, 1.20.1 closed the connection.
- With `hide-online-players=true` only `sample` is missing, the numbers stay. With `enable-status=false` the server closes the connection.

## Query

Every number is big-endian except the port in the short answer. The session (4 bytes, here 1) comes back; use only the bits `0F0F0F0F`.

```
> FE FD 09 00 00 00 01                                    handshake
< 09 00 00 00 01 "8805595" 00                             a number as text, may be negative
> FE FD 00 00 00 00 01 00 86 5C DB                        short status: the number as int32
< 00 00 00 00 01 "A server" 00 "SMP" 00 "world" 00 "0" 00 "20" 00 DD 63 "192.0.2.10" 00
> FE FD 00 00 00 00 01 00 86 5C DB 00 00 00 00            full status: four more bytes
< 00 00 00 00 01 "splitnum" 00 80 00
  "hostname" 00 "A server" 00 "gametype" 00 "SMP" 00 "game_id" 00 "MINECRAFT" 00 "version" 00 "26.4.1" 00
  "plugins" 00 "" 00 "map" 00 "world" 00 "numplayers" 00 "2" 00 "maxplayers" 00 "20" 00
  "hostport" 00 "25565" 00 "hostip" 00 "192.0.2.10" 00 00
  01 "player_" 00 00 "Anna" 00 "Bernd" 00 00
```

- **Search in the LAN: the handshake works as a broadcast** to UDP 25565. The number is only good for the address and port that asked,
  so ask each server again from the socket that will send the question. Servers without `enable-query` (the default) are not
  found that way; a dedicated server announces nothing by itself.
- What leaves the network, recorded for seven minutes from the start of a 26.4.1 original server and a Paper server, both with
  `online-mode=false`: no UDP from the game port. Over HTTPS they fetch the addresses of Mojang's services
  (`discovery.minecraftservices.com`, `api.minecraftservices.com`); Paper also asks `fill.papermc.io` for updates. None of this
  puts the server on a list.
- Texts are Latin-1 (`§` is `A7`).
- `plugins` is empty on the original server, on Paper `Paper on 26.4.1.build.94-beta`; plugins follow behind a colon (from the documentation, none was
  installed). `map` is the name of the world's folder.

## RCON

The packets of Source RCON (see [source.md](source.md)): size, id, type, text, two zero bytes, numbers little-endian. Login type 3, command
type 2, answer type 0. A wrong password gets id -1. Differences:

- **The server reads up to 1460 bytes at a time and expects exactly one whole packet in them.** Two packets that arrive together, or
  one in two pieces, close the connection, and nothing is executed. The usual trick, an empty command right behind the real one as an end marker, therefore
  fails. The longest command has 1446 bytes.
- **Answers are cut after 4096 characters** into several packets with the same id, without an end marker. If the first packet has 4096 characters,
  send another packet of a type nobody knows and read until its answer: type 100 gets `Unknown request 64`.
- Every command gets an answer, an empty one too. Text is UTF-8 in both directions.
- **The original server joins lines without a line break**: `The game is running normallyTarget tick rate: 20.0 per second.` Paper puts
  one between them in most answers. Do not split by lines.
- Paper's own commands answer with color codes (`§6TPS from last 1m, 5m, 15m: §a20.0`).
- A leading `/` is allowed. On Paper `minecraft:list` is the original command, even if a plugin has replaced `list`; the original server does not
  know that form.
- Every new connection writes two lines to the server's log. Keep it open.

```
> 0E 00 00 00 05 00 00 00 02 00 00 00 "list" 00 00
< 35 00 00 00 05 00 00 00 00 00 00 00 "There are 0 of a max of 20 players online: " 00 00
```

| Command | Answer |
|---|---|
| `list` | `There are 2 of a max of 20 players online: [Red] Anna, Bernd`: with the prefix of the team |
| `list uuids` | `There are 1 of a max of 20 players online: Anna (724ad266-8660-3a08-bd73-7604f9fd7785)`: the plain name |
| both before 1.13 | `There are 2/5 players online:Anna, Bernd` |
| `difficulty` (1.16.5 and newer; 1.12.2 only shows how to use it) | `The difficulty is Easy` |
| `tick query` (since 1.20.3) | `The game is running normallyTarget tick rate: 20.0 per second.`, line break, `Average time per tick: 0.4ms (Target: 50.0ms)Percentiles: P50: 0.2ms P95: 1.1ms P99: 1.8ms. Sample: 100` |
| `kick Anna reason` | `Kicked Anna: reason`; `No player was found`; 1.12.2: `Kicked Anna from the game: 'reason'`, `Player 'Anna' cannot be found`; 1.7.10: `That player cannot be found` |
| `ban Anna reason` | `Banned Anna: reason`; `Nothing changed. The player is already banned`; before 1.13: `Banned player Anna` |
| `help` | all commands with arguments, glued together: `/kick <targets> [<reason>]/kill [<targets>]…`; before 1.13 and on Paper in pages (Paper: `minecraft:help` for the whole list) |
| unknown | `Unknown or incomplete command. See below for errorxyz<--[HERE]`; before 1.13: `Unknown command. Try /help for a list of commands` |

**`@a`, `@p`, `@r`, `@s`, `@e` in `say` and in the reasons of `kick` and `ban` are replaced** by the names of players (or by nothing):
`kick Anna quiet @a` shows everybody's name. `tellraw @a {"text":"…"}` takes its text literally; escape `"` and `\` as in JSON.

## Management server

JSON-RPC 2.0 over a WebSocket, since 1.21.9 (tried on 26.4.1 only, without TLS). It is off by default, listens on `localhost` and
wants TLS with a keystore (`management-server-tls-enabled=false` switches that off). The token is `management-server-secret`, 40 letters and digits, sent as
`Authorization: Bearer <token>`; without it the answer is HTTP 401.

```
> {"jsonrpc":"2.0","id":1,"method":"minecraft:server/status"}
< {"jsonrpc":"2.0","id":1,"result":{"started":true,"version":{"name":"26.4.1","protocol":779}}}
> {"jsonrpc":"2.0","id":2,"method":"minecraft:serversettings/difficulty"}
< {"jsonrpc":"2.0","id":2,"result":"easy"}
> {"jsonrpc":"2.0","id":3,"method":"minecraft:server/system_message","params":[{"message":{"literal":"hi"},"overlay":false}]}
< {"jsonrpc":"2.0","id":3,"result":true}
< {"jsonrpc":"2.0","method":"minecraft:notification/players/joined","params":[{"id":"ea283120-…","name":"Anna"}]}
```

It sends events by itself (players joining and leaving, start, stop, saving, bans, operators), which makes it interesting for a notifier.
Other methods: `minecraft:players`, `players/kick`, `bans`, `allowlist`, `operators`, `gamerules`, `serversettings/…`, `server/save`,
`server/stop`. The server writes the whole description to `generated/reports/json-rpc-api-schema.json`:
`java -DbundlerMainClass=net.minecraft.data.Main -jar server.jar --reports`. LANPilot does not use it, because RCON works on every
version and needs no certificate.

## Sources

Own measurements; the documentation at [minecraft.wiki](https://minecraft.wiki/w/Java_Edition_protocol) (CC BY-SA, for finding the way, nothing copied) and
[docs.papermc.io](https://docs.papermc.io/paper/reference/server-properties).

## opengsq

opengsq-python 3.7 can do both status queries, tried on Paper 26.4.1: `Minecraft.get_status()` (server list ping),
`Minecraft.get_status_pre17()` and `GameSpy4.get_status()` (query, full status). It has no broadcast search for Minecraft. Its `Source` RCON
client was not tried here; check that it sends one packet at a time.
