# OpenRA: lobby, start of a match, search in the LAN

Measured on 2027-01-01 with servers of release-20250330 (Red Alert, Tiberian Dawn, Dune 2000), release-20231010 and playtest-20261026, with test clients and the real game, and compared with
the [source](https://github.com/OpenRA/OpenRA) (GPL-3.0; nothing was copied). opengsq does not know the game.

| Port | What |
|---|---|
| 1234/TCP (`Server.ListenPort`) | the game; closed while a match runs |
| 35891/UDP | search in the LAN, always this port |

## Search in the LAN

The library is BeaconLib. The question is a length (two bytes, big endian) and a name:

```
> 00 0d  "OpenRALANGame"
< 00 0d  "OpenRALANGame"  75 22  01 d8  "Game:\n\tProtocol: 2\n\tName: Test\n\tAddress: 0.0.0.0:1234\n …"
```

Behind the name in the answer come two bytes that say nothing (a random number the library takes for a port) and the length of the text, all big endian. It works **as a broadcast and for a single address**, in the lobby and
while a match runs, without the password. After a match there is no answer for some seconds.

```
Game:
	Protocol: 2
	Name: Test
	Address: 0.0.0.0:1234           the port counts, the address is the sender's
	Mod: ra                         ra, cnc, d2k
	Version: release-20250330
	ModTitle: Red Alert
	Map: aa859cd271226ad4484e2c03cc2d6de9e24fde9d
	State: 2                        1 lobby, 2 match
	MaxPlayers: 7                   open places without those of bots
	Protected: True
	Players: 1                      without bots and spectators
	Spectators: 0
	Bots: 1
	Clients:
		Client@0:
			Name: Anna
			Team: 0
			IsAdmin: True
			IsSpectator: False
			IsBot: False
```

- **Several servers on one machine share the port.** A broadcast reaches all. A question to the address reaches one of them, chosen by address and port of the sender: ask from some twenty ports and take the answer with the right `Address`.
- The text has no map title and no score.
- `Server.AdvertiseOnLocalNetwork`, which LinuxGSM sets, is not an option of this release; the beacon is always on.

## Packets

Little endian. The server sends a length, the number of the client the packet comes from (0: the server, but also the first client), the number of a frame and the content; a client sends the same without its own number.
**The length counts the frame and the content, not the number of the client.**

```
< 0b 00 00 00  00 00 00 00  00 00 00 00  …              11 - 4 = 7 bytes of content
> 18 00 00 00               00 00 00 00  ff 07 "Command" 04 00 08 "spectate"
```

In the lobby the frame is 0. Packets of other clients with another frame are passed on **without a check**, so do not read them as the server's. Texts are UTF-8 behind their length, seven bits per byte, low ones first,
bit 80 for another byte. The content begins with its kind:

| Kind | Content |
|---|---|
| `fe` | handshake: name, text |
| `ff` | order: name, two bytes that say which fields follow (`0004` a text, `0020` four bytes), the fields |
| `20` | ping, every second: eight bytes. Answer with the same and one more byte (`00`) |
| `bf`, `65`, `10`, `76` | of a match: client gone, checksum, acknowledgement, speed |

After a minute without an answer the server removes a client.

## Joining

```
< 07 00 00 00  02 00 00 00                               version of the handshake, your number
< (fe) "HandshakeRequest"   "Handshake:\n\tMod: ra\n\tVersion: release-20250330\n\tAuthToken: …"
> (fe) "HandshakeResponse"  "Handshake:\n\tMod: ra\n\tVersion: release-20250330\n\tPassword: …\n\tOrdersProtocol: 21\nClient:\n\tName: Anna\n"
< (ff) "SyncMapPool"        "b53e25e0…, 7e767f4a…"        only if the server limits its maps
< (ff) "SyncInfo"           the lobby
< (ff) "FluentMessage"      somebody has joined
```

Mod and version have to be the server's, so repeat what it said. `OrdersProtocol` is 21 since release-20250303 and 20 in the two releases of 2023. Another one is refused without telling the right one; try again. No account is needed unless
`Server.RequireAuthentication` is on. Refusals are an order `ServerError` or, for the password, `AuthenticationError` with a name for the reason, then the connection ends:

`notification-` + `requires-password`, `incorrect-password`, `incompatible-protocol`, `incompatible-version`, `requires-authentication`, `no-permission-to-join`, `you-were-banned`,
`you-were-temp-banned`, `game-full`, `error-game-started`, `you-were-kicked`.

## The lobby

MiniYaml: `key: value`, one tab per level. `SyncInfo` has everything, `SyncLobbyClients`, `SyncLobbySlots` and `SyncLobbyGlobalSettings` have a part, which replaces the old one.

```
Client@2:
	Index: 2                        for commands; not used again before the next lobby
	Name: Anna                      at most 16 characters, without : # @ and the like
	State: NotReady                 Invalid (has not got the map), NotReady, Ready
	Slot: Multi0                    empty: a spectator
	Bot:                            the kind of bot; its name is then a key such as bot-rush-ai.name
	BotControllerClientIndex: 0     whose computer plays the bot
	IsAdmin: True                   the host
	Team: 0
Slot@Multi0:
	PlayerReference: Multi0
	Closed: False
	AllowBots: True
	Required: False
GlobalSettings:
	ServerName: Test
	Map: 9cbcf907bb8d8ab21a1f75f04dbdde0358088762
	AllowSpectators: True
	EnableSingleplayer: True
	Options:
		gamespeed:
			Value: default
			IsLocked: False
```

**Messages** are an order `FluentMessage` (`LocalizedMessage` in 2023) with a name and values; the wording is in the game's files. `Message` is plain text.

```
FluentMessage:
	Protocol: 1
	Key: notification-changed-map
	Arguments:
		Argument@0:
			Key: player
			Value: Anna
			Type: String
		Argument@1:
			Key: map
			Value: Maelstrom        the only place where the server names a map by its title
			Type: String
```

## Commands

An order `Command` with a text. Chat is an order `Chat`.

| Command | |
|---|---|
| `state Ready` / `NotReady` / `Invalid` | while "Ready", nothing else but `state` and `startgame` is accepted |
| `spectate`, `slot <place>` | |
| `map <key>` | everybody becomes "Invalid" until their game has loaded the map; the answer is `SyncInfo` and a message with the title |
| `option <name> <value>`, `reset_options` | everybody becomes "NotReady" |
| `slot_open`, `slot_close <place>` | `slot_open` also removes a bot |
| `slot_bot <place> <number> <kind>` | the number is that of the client whose computer plays the bot |
| `kick <number> <True: and ban>` | |
| `make_admin`, `make_spectator <number>`, `assignteams <count>`, `allow_spectators <True or False>` | |
| `startgame` | |

- All but the first two rows are for the host.
- **The server says nothing when it is done.** An unknown command is answered with `notification-unknown-server-command` and its text, to the sender only. Sent behind a command, it marks the end of its answer.
- **Send only complete commands with numbers that exist.** The server does not check all of them and ends on some.
- A client may send five chat messages in five seconds; then none is accepted for fifteen. For newcomers who are not the host the first five seconds are blocked, too.

## The start of a match

The match starts when all players and the host are ready, or when the host sends `startgame`. Then the server

1. removes every client that is still "Invalid" (`ServerError` with `notification-you-were-kicked`), and if this is the host, makes somebody else the host and removes the bots this client would have played,
2. sends `SyncInfo` and `StartGame`, and closes its port within a second. Until then connections are accepted, but not answered.

From here on every client has to send a packet for every frame, spectators as well, or the game stops for all. **A program that only wants to control the lobby should therefore stay "Invalid"**: it is removed in time.

When the last client has left, the server begins anew within four to seven seconds, with new numbers, its first map and standard options.
