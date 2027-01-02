# Project CARS: HTTP API and Steam query

Measured on 2027-01-01 with the Linux server build 91, without players. The API describes itself: `GET /api/help` lists every method with parameters and answers, without a password.

| Port | What |
|---|---|
| 27015/UDP (`hostPort`) | the game |
| 27016/UDP (`queryPort`) | Steam query (A2S), also by broadcast; folder `ProjectCARS` |
| 9000/TCP (`httpApiPort`) | HTTP API, with `enableHttpApi : true`; only on 127.0.0.1 unless `httpApiInterface` is `""` |
| 8766/UDP (`steamPort`) | Steam |

## Status without a password

**A2S_INFO:** name, track, `ProjectCARS`, `Project CARS`, players, places, whether a password is needed, version, and tags such as `running,servercontrolled,allowemptyjoin,password`. The track is cut off after 31 bytes.

**A2S_RULES** (with a challenge) has what a race is made of; without a session, that of the next one:

| Rule | Meaning |
|---|---|
| `TrackId` | number of the track, see `api/list/tracks` |
| `Race1Length` | laps, or minutes with the flag `TIMED_RACE` |
| `PreRaceLength` | minutes of practice, qualifying and warm-up together |
| `SessionFlags` | sum of the flags in `api/list/flags/session` |
| `VehicleClassId` | see `api/list/vehicle_classes` |
| `ControlsSetup` | 1 if the server sets up the race (`controlGameSetup`) |
| `EmptyJoinable` | 1 if a player can join while nobody is there |

`GET /api/list/tracks`, `/vehicles`, `/vehicle_classes`, `/enums` and others are open to everybody:

```json
{"result": "ok", "response": {"description": "All known track ids", "list": [{"id": 1300627020, "name": "Brands Hatch Indy", "gridsize": 32}]}}
```

Numbers can be negative.

## With a password

HTTP basic authentication. What is `private` or `admin` belongs to the groups of that name in `httpApiGroups`. Everything is a `GET`; the parameters are in the address.

| Path | Group | |
|---|---|---|
| `api/session/status?attributes=1&members=1&participants=1` | private | see below |
| `api/session/set_next_attributes?session_TrackId=1988984740` | admin | for the next session or the next lobby |
| `api/session/set_attributes?session_…` | admin | for the one that runs; with `copy_to_next=1` also for the next |
| `api/session/send_chat?message=…[&refid=…]` | admin | to all or to one |
| `api/session/kick?refid=…[&ban=<seconds>]` | admin | |
| `status` | private | everything as a web page |

`api/session/status` without a session: `{"state": "Idle", "name": "", "lobbyid": 0, "joinable": false, "max_member_count": 0, "now": 1798795184, "attributes": {…all 0…}, "members": [], "participants": []}`. By the API's own description
`state` is `Idle`, `Allocating` or `Running`, `attributes.SessionState` `None`, `Lobby`, `Loading`, `Race`, `PostRace` or `Returning`, and a member has `index`, `refid`, `steamid`, `state`, `name`, `jointime`, `host` and `attributes` with
`Ping`, `VehicleId` and others. (Not seen, nobody was on the server.)

- **Changes are always answered with `{"result": "ok"}`**, also for unknown names and numbers. Read the rules to see whether one was taken over. Text instead of a number is ignored; a number that is no track is taken.
- Refusals are web pages: 401 for a wrong password, 400 for a kick or a message without a session or a missing parameter. For an unknown path the connection is closed without an answer.
- The server answers between two ticks, which takes 0.3 to 0.6 seconds per request.
