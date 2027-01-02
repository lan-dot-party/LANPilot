# Satisfactory: UDP query and HTTPS API

Measured on 2027-01-01 with the Linux server of build 588266, without players, because the game needs an account that owns it. The maker describes
both in `CommunityResources/DedicatedServerAPIDocs.md`, which comes with the game but not with the server;
[the wiki](https://satisfactory.wiki.gg/wiki/Dedicated_servers/HTTPS_API) has a copy.

Both use the game port, 7777, over UDP and TCP.

## Query (UDP)

Little-endian. The client chooses eight bytes, which come back.

```
> D5 F6  00  01  <8 bytes>  01
  magic  poll version       end
< D5 F6  01  01  <the 8 bytes>
  03                         state: 1 no game loaded, 2 loading, 3 playing
  EA F9 08 00                build, 588266
  00 00 00 00 00 00 00 00    flags
  04                         number of sub states, three bytes each: id, version (uint16)
  00 0D 00  01 01 00  03 06 00  02 02 00
  0D 00 "LANPilot test"      name behind its length (uint16)
  01                         end
```

- **Works as a broadcast**, so it finds servers in the LAN.
- Without the end mark or with another version: no answer.
- Players, map and password are not in it.
- While a game loads, the server answers with state 2 for some seconds and then not at all.

## HTTPS API (TCP)

`POST /api/v1` with `{"function": "<name>", "data": {…}}`, `Content-Type: application/json`. The certificate is one the server made itself.

```
> {"function":"PasswordLogin","data":{"MinimumPrivilegeLevel":"Administrator","Password":"<password>"}}
< 200 {"data":{"authenticationToken":"ewoJInBsIjog….5E1C…"}}
```

The token goes into the header `Authorization: Bearer <token>`. It stayed valid after a further login and after the server was claimed.

- **Errors come with HTTP 200**, as `{"errorCode":"wrong_password","errorMessage":"…"}`. Only a bad token (401, `invalid_token`), too few rights (403,
  `insufficient_scope`) and an unknown function (404, `bad_function`) have a status of their own.
- Success without data is 202 or 204 with an empty body.
- Six wrong passwords in a row blocked nothing.
- A login as administrator with the password for players is answered with `wrong_password`.
- `missing_params` names what is missing, a good help for finding out parameters.

| Function | Notes |
|---|---|
| `HealthCheck` `{"ClientCustomData":""}` | no token; `{"health":"healthy"}` |
| `QueryServerState` | needs a token, the one of a player is enough: `activeSessionName`, `numConnectedPlayers`, `playerLimit`, `techTier`, `isGameRunning`, `totalGameDuration` (seconds), `averageTickRate` … |
| `EnumerateSessions` | the saved games: `sessions[].sessionName`, `.saveHeaders[].saveName`, `.saveDateTime` (`2027.01.01-02.10.23`, UTC) |
| `SaveGame` `{"SaveName"}` | answers when it is done (2–12 seconds). Writes over a save of that name. While the server is saving already: `save_game_failed`, "game has a invalid filename" |
| `LoadGame` `{"SaveName","EnableAdvancedGameSettings"}` | **answers when the game has been loaded**, here after 48 seconds |
| `CreateNewGame` `{"NewGameData":{…}}` | needs `SessionName`, `MapName`, `StartingLocation`, `bSkipOnboarding`, `GameModeSettings`, `AdvancedGameSettings`, `CustomOptionsOnlyForModding` |
| `RunCommand` `{"Command"}` | `{"commandResult":"Unknown Console Command","returnValue":false}`, or the value of a variable |
| `Shutdown` | 204, then the server ends |
| `ClaimServer` `{"ServerName","AdminPassword"}` | with the token of `PasswordlessLogin` `{"MinimumPrivilegeLevel":"InitialAdmin"}`, on a new server only |

- **While it loads, the server answers nothing**, not even the TLS handshake.
- A game that was never saved is not in `EnumerateSessions`, and **loading another one drops it**.
- The game loaded last is loaded again after a restart (`autoLoadSessionName`).
- Names of players, kick, ban and messages do not exist in the API. None of the console's commands did them either; the names `kick`, `help`, `server.Status` and
  `stat` are unknown.

## opengsq

Has `Satisfactory`: the query, and the API with a token for the number of players. `server.GenerateAPIToken` in the server's console makes such a token. It
does not search in the LAN.
