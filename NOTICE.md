# Notices and provenance

LANPilot is released under the MIT License (see [LICENSE](LICENSE)). This file records
material that originates elsewhere, so the licensing of every part of the repository stays
traceable. Update it in the same change that brings such material in.

## Code derived from Discord-Gameserver-Notifier

[Discord-Gameserver-Notifier](https://github.com/lan-dot-party/Discord-Gameserver-Notifier) is
published under GPL-3.0. Portions written by the LANPilot maintainer may be reused here under
MIT by the author's own grant. Contributions to that project by other people are **not**
covered by this grant and must not be copied.

| LANPilot path | Origin | Author | Notes |
|---|---|---|---|
| _none yet_ | | | |

## Vendored third-party files

All paths are below `src/lanpilot/web/static/vendor/`. Each folder contains the project's
license file. The files are reproduced with `scripts/vendor_frontend.py`, which pins every
package to a version and to the npm registry's integrity hash.

| Path | Project | Version | License |
|---|---|---|---|
| `htmx/htmx.min.js` | [htmx](https://htmx.org) | 2.0.11 | 0BSD |
| `htmx-ext-sse/sse.min.js` | [htmx SSE extension](https://github.com/bigskysoftware/htmx-extensions) | 2.2.4 | 0BSD |
| `tom-select/tom-select.base.min.js`, `tom-select.min.css` | [Tom Select](https://tom-select.js.org) | 2.6.2 | Apache-2.0 |

## Data sources

Map preview images are not distributed with LANPilot, except those described below.
They are fetched at runtime from the sources an administrator enables and stay the property
of their respective owners.

| Path | Origin | License |
|---|---|---|
| `src/lanpilot/catalog/unreal-archive.json.gz` | index (map file name → first screenshot URL and title) built by `scripts/build_unreal_index.py` from the metadata in [unreal-archive-data](https://github.com/unreal-archive/unreal-archive-data); the revision is stored in the file | Unlicense (public domain) |
| `src/lanpilot/catalog/liandri.json.gz` | index (map name → screenshot path) built by `scripts/build_liandri_index.py` from the [Liandri Archives](https://unrealarchive.org/wikis/the-liandri-archives/) mirror; only names and paths are stored, the images are fetched at run time and re-encoded | CC BY-SA 3.0 (wiki text); the screenshots show Epic Games content and are not redistributed |
| `src/lanpilot/catalog/counterstrike.toml` | stock map names, written for LANPilot | MIT, like LANPilot |
| `src/lanpilot/catalog/same_files.toml` | which games have the same map file, compared by SHA-1 for LANPilot; only map names are stored | MIT, like LANPilot |

## Pictures of maps

**The pictures in `src/lanpilot/web/static/maps/` are not covered by LANPilot's MIT license.** They
show maps of commercial games and of the communities around them; the rights belong to the
publishers and authors, and LANPilot has no license for them. They are included because LANPilot's
online sources have no picture of these maps, and because many LAN parties have no internet.
LANPilot works without them: deleting a directory brings back the coloured placeholders. Rights
holders who want a picture removed can open an issue.

Where each picture comes from and who holds the rights is in
[`origins.tsv`](src/lanpilot/web/static/maps/origins.tsv), one line per file, which is part of
every package; a test fails if a picture is missing there. The directory is the game, the file name
is the map, with `_` for a character that is not safe in a file name. The column `kind` is

- `game`: a picture that is part of the game or of the map file; `source` is its place there,
- `web`: from a website; `source` is the address,
- `rendered`: a view calculated for LANPilot from the map file named in `source`, with the game's
  textures; where the server package has none, with the average colours stored in the map file.

A file name that ends in `~` stands for all maps whose name begins like it, and `~.webp` is a picture of
the game itself.

Some pictures of Half-Life 2 mods and Black Mesa come from Garry's Mod, which has small pictures of the maps of
other games; `source` says so.

Two games have free graphics, and the views of their maps are under the same licenses: the views of
`soldat` are drawn with the [OpenSoldat base package](https://github.com/opensoldat/base)
([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); authors in its `Credits.md`), those of
`teeworlds` with the data files of Teeworlds by Magnus Auvinen and contributors
([CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/)).

The pictures of `projectcars` that come from Wikimedia Commons are photographs of the real race
tracks, not views of the game. They are free works under the licenses named per file in the column
`rights` of `origins.tsv` (Creative Commons Attribution and Attribution-ShareAlike, CC0 and public
domain), which also names the photographers.

The pictures of `pvkii` from [its wiki](https://wiki.pvkii.com) are under
[CC BY 3.0](https://creativecommons.org/licenses/by/3.0/), like the wiki. The picture of `vintagestory` was
taken by Barrowisp for the [Vintage Story wiki](https://wiki.vintagestory.at) and is under
[CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/), which does not allow commercial use.

All were scaled down and encoded as WebP. The TOXIKK screenshots `docs/images/toxikk-server.png` and
`docs/images/toxikk-maps.png`, and `docs/images/dashboard.png`, show some of them. TOXIKK is no longer
maintained, and its website, the source of its pictures, may disappear.

## Screenshots of LANPilot

The screenshots in `docs/images/` show LANPilot itself. The map previews in them are not covered
by LANPilot's MIT license: they belong to the owners of the games (among them Valve Corporation,
Activision, Epic Games, Microsoft Corporation, Nadeo / Ubisoft and REAKKTOR).
