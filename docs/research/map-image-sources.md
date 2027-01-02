# Research: map image sources

_Collected 2026-10-13; the Counter-Strike part was checked again on 2026-10-14. Endpoints
marked **[verified]** answered as described on that day; everything else is
**[unverified]** and must be checked before it is relied upon._

LANPilot shows a preview image of the current map. It knows the game, the map file name and,
for Trackmania, the track UId. Images are fetched on demand and cached. Pictures of maps no online source has are
bundled: first those of TOXIKK, since 2027-01-02 those of all games (decision of the maintainer; see
`NOTICE.md`).

## Trackmania – TMX / ManiaExchange

Best source: lookup by UId is exact. No API key. Send a descriptive `User-Agent`; the API
documentation (<https://api.mania.exchange/>) requires a `fields=` parameter and encourages
caching.

| Title | Host | Endpoint |
|---|---|---|
| TMNF | `tmnf.exchange` | `/api/tracks` |
| TMUF | `tmuf.exchange` | `/api/tracks` |
| Nations ESWC | `nations.tm-exchange.com` | `/api/tracks` |
| Sunrise | `sunrise.tm-exchange.com` | `/api/tracks` |
| Original | `original.tm-exchange.com` | `/api/tracks` |
| TM2 | `tm.mania.exchange` | `/api/maps` |
| TM2020 | `trackmania.exchange` | `/api/maps` |

All hosts answered their endpoint with 200. [verified]

- Lookup TMNF: `GET https://tmnf.exchange/api/tracks?fields=TrackId,TrackName,UId,HasThumbnail,HasImages&uid=<UId>`
  returns `{"More":false,"Results":[{"TrackId":…}]}`. [verified]
- Lookup TM2020: `GET https://trackmania.exchange/api/maps?fields=MapId,Name,MapUid&uid=<MapUid>`;
  `name=` works as a filter too. [verified]
- Image TMNF: `https://tmnf.exchange/trackshow/<TrackId>/image/1` (JPEG). [verified]
- Image TM2020: `https://trackmania.exchange/mapimage/<MapId>/1` and `/mapthumb/<MapId>`. [verified]
- TMNF, checked again 2026-10-14: the stock Nadeo tracks are on TMX with the same UId
  (`B11-Race` → TrackId 2312). `/trackshow/<id>/image/1` returned a 320×240 JPEG when the
  track `HasImages`, otherwise the 256×256 thumbnail; `/trackshow/<id>/thumbnail` is the
  thumbnail. **An id that does not exist returns 200 with an 800×800 placeholder**, so image
  URLs must only be built from an id the API returned. [verified]
- 2026-10-14: `sunrise.tm-exchange.com`, `original.tm-exchange.com` and
  `nations.tm-exchange.com` no longer resolve. Many Sunrise tracks are on `tmuf.exchange`
  with their original UId (named "TMS …"); 45 of 56 Sunrise eXtreme tracks were found there.
  The URL pattern on tmuf.exchange is the same as on tmnf.exchange. [verified]
- Stock Nadeo tracks: `name=A01-Race` found a track on TMNF; full coverage is [unverified].

## Unreal Tournament – Unreal Archive

Best source for UT99, UT2003, UT2004 and UT3 (tens of thousands of maps).

- <https://unrealarchive.org> is a static site without a JSON API. [verified]
- Data repository: <https://github.com/unreal-archive/unreal-archive-data>, one YAML file per
  item, license **Unlicense** (public domain) for the metadata. [verified]
- Path pattern:
  `content/<Game>/Maps/<Gametype>/<letter>/<h>/<h>/<hash6>/<name>_[<hash8>].yml`. [verified]
- Fields: `contentType: MAP`, `game`, `name`, `author`, `files[]` (with the map file name) and
  `attachments: [{type: IMAGE, url}]`; the image URLs point to an object store and returned a
  PNG. [verified]
- A path cannot be derived from a map name, and several uploads can share a name.
  **LANPilot needs a script that builds a slim index** (`game + file name → image URL`) from
  the repository. The index can be shipped; the images are fetched on demand.
- 2026-10-14: the repository is about 900 MB with history; a shallow sparse clone of the
  three games' `Maps` folders is 160 MB (29 739 UT99, 7 877 UT2004, 2 520 UT3 uploads).
  Image URLs are on `unreal-archive-img.s3.sgp.io.cloud.ovh.net` (110 on
  `ua-img.s3.us-west-002.backblazeb2.com`); screenshots were 256×256 to 640×512. [verified]
- **Stock maps are mostly missing** (no DM-Deck16][, DM-Deck17, DM-Deck): the archive collects
  community content. Of the test servers' maps it had 33 of 81 (UT99), 66 of 230 (UT2004)
  and 1 of 60 (UT3). `MapPacks` (bonus packs) have screenshots of the whole pack only, not
  per map. [verified]
- GameTracker has no working image pattern for Unreal Tournament. [verified, all probes 404]
- Extracting the embedded screenshot from map packages would need file access and is out of
  scope (LANPilot is protocol-only).

### Liandri Archives (stock maps)

- 2026-10-20: <https://unrealarchive.org/wikis/the-liandri-archives/> is a static mirror of
  the Unreal wiki (CC BY-SA 3.0). One page per map (`DM-Deck17.html`); the category pages
  `Category:Unreal_Tournament_maps.html` (122 maps), `Category:UT2004_maps.html` (111) and
  `Category:Unreal_Tournament_3_maps.html` (58) list them. [verified]
- Images lie under `w/images/` on the same host, mostly GIF (UT2004, 512×256), JPEG for
  UT99/UT3; the file names are irregular (`DM-Deck17.gif`, `Antalus-Screenshot.gif`), so the
  page must be read. Weapon plans (`*-Pickups.png`) and `Placeholder.png` are not
  screenshots. [verified]
- `scripts/build_liandri_index.py` builds `catalog/liandri.json.gz` from these pages. The
  originals at liandri.beyondunreal.com answer 403 and Fandom answers 402. [verified]
- Not covered: community map packs and UT99 `DM-Deck16][` (page without image).

## Counter-Strike

Ranked, best first:

1. **Steam Workshop** (CS:GO/CS2 workshop maps):
   `POST https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/` with
   `itemcount=1&publishedfileids[0]=<id>` works without a key and returns `preview_url`.
   [verified] The preview URL pointed to `images.steamusercontent.com` (JPEG). [verified
   2026-10-14 with item 3070288532] Neither CS2 nor CS:GO reports workshop ids over RCON in
   a usable form (see `games/counter-strike.md`), so this source only helps for maps whose
   adapter puts a `workshop_id` into `MapRef.extra`. Name search (`IPublishedFileService/QueryFiles`) needs an API
   key. [verified]
2. **GameBanana API v11** (custom maps):
   `GET https://gamebanana.com/apiv11/Util/Search/Results?_sSearchString=<map>&_idGameRow=<id>&_sModelName=Mod&_sOrder=best_match`.
   Game ids: Counter-Strike: Source = 2, Counter-Strike 1.6 = 4254, CS:GO = 4660,
   Counter-Strike 2 = 18134 (found with `_sModelName=Game`, 2026-10-14). Results carry
   `_aPreviewMedia._aImages[]` with `_sBaseUrl` (`https://images.gamebanana.com/img/ss/mods`)
   and `_sFile`; the constructed image URL loads (JPEG, up to a few hundred KB). [verified]
   The search is fuzzy: `de_dust2` returns `de_d2_remake`, `de_dust2_xmas08` and the like,
   so LANPilot only takes uploads named exactly like the map and does not ask for stock maps.
   Rate limits and terms are [unverified].
3. **GameTracker image CDN** (stock and popular maps, 160x120 only):
   `https://image.gametracker.com/images/maps/160x120/<game>/<map>.jpg`. Working game slugs:
   `cs`, `css`, `csgo`, `cod`, `cod2`, `cod4`, `q3`, `bf2`, `tf2`. [verified] There is no `cs2`
   slug; LANPilot uses the `csgo` pictures for CS2. Missing maps return 404. [verified again
   2026-10-14: 34 of 38 stock CS:GO maps had a picture] Terms of use are [unverified]; this is unofficial hotlinking,
   so it is the last resort and can be disabled.

Not usable: 17buddies (blocks automated requests) [verified]; HLstatsX:CE image packs (license
of the images unclear).

## TOXIKK

Checked on 2026-12-27:

- <https://toxikk.com/maps/> has a gallery of eight or nine 1280×720 screenshots for 11 of the
  12 stock maps, `/wp-content/gallery/map_<name>/<ABC>_<nn>.jpg`; `TT-Caliber` is missing. The
  footer reads "© by REAKKTOR. All rights reserved". [verified]
- The game holds a preview of every stock map: `LevelPrevs.*` in
  `UDKGame/Content/Toxikk/GFx/CRZGFx.upk`, 840×280, DXT1, LZO-compressed; `UDKGame.ini` assigns
  them to the maps (`PreviewImageMarkup`). [verified]
- GameTracker answered 404 for the slug `toxikk` (one map tried), the Fandom wiki 410. [verified]
- The game is no longer maintained and its website may go away, so the maintainer decided to
  bundle one picture per map instead of fetching them; see `NOTICE.md`.

## Other games

- 2026-12-28: LANPilot's sources were asked for all 1093 maps of 26 test servers; 140 had no picture.
  All pictures found were looked at: no placeholders, no other maps. The gaps, and where the pictures
  that are bundled now come from (`NOTICE.md`): [verified]
  - GameTracker files Opposing Force under `hl` (19 of 25 maps); United Offensive is `uo`, World at War
    `codww`, Condition Zero `czero`, TFC `tfc`. It has nothing for `contamination`, `rocket_frenzy`,
    ElDewrito, the "pro" maps of Quake 3 and 33 newer maps of TF2.
  - The Official Team Fortress Wiki answers its API (`/w/api.php`), but refuses more than about one
    request per second (429). Its search does not find file names of maps.
  - `half-life.fandom.com` and `unreal.fandom.com` answer their API; the image host answered 403.
    combineoverwiki.net asks for a JavaScript check. LANPilot does not get around either.
  - UT99 and UT2004 maps carry their preview picture in the map file (`LevelInfo.Screenshot`, 256×256 or
    512×256). Screenshots of Unreal Archive's map packs are not in the order of the maps: with two
    uploads of the same pack only 1 of 19 pictures belonged to the same map.
  - Sunrise's "Crazy" tracks have no thumbnail in the file and are not on TrackMania Exchange.
- 2027-01-02: the map files of 110 test servers were compared by SHA-1. Ricochet, DMC, TFC, Day of Defeat, Natural
  Selection, The Specialists, Vampire Slayer and the WON Half-Life server have Half-Life's maps as the same file, CS 1.5
  most of CS 1.6's, United Offensive all multiplayer maps of Call of Duty, ET: Legacy those of Enemy Territory. Team Fortress 2
  Classified has its own versions of 54 TF2 maps, Half-Life Deathmatch: Source its own of Half-Life's. The result is in
  `catalog/same_files.toml`. [verified]
- 2027-01-02: views can be computed from the map files when the server package has the textures. [verified]
  - Textures are inside the map file: QuakeWorld (only the 768-byte palette is missing, Half-Life has the same one).
  - Complete in the server files: Half-Life and its mods (WAD files, skies in `gfx/env`), Soldier of Fortune II, RtCW, Teeworlds,
    Black Mesa, Codename CURE, Dystopia, IOSoccer, Left 4 Dead 2, No More Room in Hell, Zombie Panic! Source, Insurgency.
    Half-Life 2's textures come with IOSoccer, Black Mesa and Pirates, Vikings and Knights II.
  - Missing, only the average colour of each surface is in the map file: Team Fortress 2, Fistful of Frags, Pirates, Vikings and
    Knights II, BrainBread 2, Empires, most of Jabroni Brawl: Episode 3, part of Action Half-Life 2.
  - Soldat's server has no graphics at all; the free OpenSoldat base package (CC BY 4.0) has them.
  - Most Black Mesa maps of the end (Xen) are lit by effects that are not in the map file; some views stay too dark to use.
  - Soldier of Fortune II's `arioche/*` maps are generated when they are played; the file has no landscape.
- 2027-01-02: of 4951 maps on the test servers of 99 games 3171 had no picture; 131 are left, and 133 show a picture of the
  game. What gave pictures: [verified]
  - **Game files:** `levelshots/` in RtCW, Warfork and Quake Live, `map.png` in OpenRA (the source package has the maps of all three
    mods), `materials/vgui/maps/` of Source mods, `KFGame/Web/images/maps/` of Killing Floor 2. Garry's Mod has 128x128 pictures of
    other games' maps. Unreal Engine 4 servers (MORDHAU, Pavlov, HYPERCHARGE, Sandstorm, UT4) come without textures.
  - **Steam announcements:** `https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/?appid=<id>&maxlength=0&count=500&feeds=steam_community_announcements`
    needs no key and has every announcement with its pictures; the heading above a picture names the map. Best source for MORDHAU,
    Chivalry, Harsh Doorstop, Sandstorm, Squad 44, BrainBread 2, Pavlov.
  - **Wikis that answer:** chivalry.wiki.gg, squad.wiki.gg, pavlovwiki.com, wiki.pvkii.com, wiki.empiresmod.com. wiki.gg answers 401 for
    wikis that do not exist. Steam's store API (`/api/appdetails?appids=<id>`) has screenshots of games with one world.
  - **Wikimedia Commons** has photographs of real race tracks for Project CARS; it answers 429 above one request in about 4 s.
  - **Not usable:** Fandom's image host (403), ArtStation, GameBanana for these games, Liandri's Unreal Tournament 4 pages (placeholders).
- 2027-01-02: no picture was found for these maps: [verified]
  - Project CARS: 40 layouts of fictional tracks (such as Azure Coast, Bannochbrae, Sakitto), Rouen, Ruapuna and Dubai Kartdrome.
  - MORDHAU: Camp, Moshpit, The Pit and Tourney (23 entries). Unreal Tournament 4: 22 maps.
  - TrackMania Sunrise: 11 "Crazy" tracks. HYPERCHARGE: 10, its store pictures have no names. Chivalry: 4. Single maps: Battlefield
    Vietnam `ia_drang`, Harsh Doorstop `krasnyvalley`, Pavlov `hospital`.
  - Nothing to show: credits and test maps (`credits`, `background*`, `itemtest_4team`, `test_jbgo`, `aas-testmap`, `kf-default`),
    and SoF2's generated `arioche/*`.
  - Multi Theft Auto: none of its 117 resources has a picture; they show the game's world.
- GameTracker slugs `cod`, `cod2`, `cod4`, `q3`, `bf2` work; `cod5` and `jk3` do not. [verified]
- No open-licensed multi-game image dataset was found.

## Rules for every provider

- Fetch only from an allow-list of hosts, with a size limit and a descriptive `User-Agent`.
- Rate-limit prefetch runs to a few requests per second.
- Store the image together with its provider and source URL; cache misses too.
- Every provider can be disabled in the configuration.
