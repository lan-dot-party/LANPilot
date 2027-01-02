import csv
import io
import re
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from lanpilot.auth.roles import Role
from lanpilot.config import Settings
from lanpilot.core import catalog, map_images
from lanpilot.core.adapters.registry import load_registry
from tests.conftest import ClientFactory, Query, UserFactory, csrf_token, sign_in
from tests.test_live import add_server, map_id, post, site, switch_user

__all__ = ["site"]  # fixture re-used from the live tests


def picture(size: tuple[int, int] = (64, 48), fmt: str = "PNG", **save: object) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buffer, fmt, **save)
    return buffer.getvalue()


def upload(
    client: TestClient, server_id: int, row_id: str, data: bytes, name: str = "map.png"
) -> tuple[int, str]:
    response = client.post(
        f"/admin/servers/{server_id}/maps/{row_id}/image",
        data={"csrf_token": csrf_token(client)},
        files={"image": (name, data, "application/octet-stream")},
    )
    return response.status_code, response.text


def images_dir(settings: Settings) -> Path:
    return settings.data_dir / "map-images"


def image_url(page: str) -> str:
    match = re.search(r'<img src="(/map-images/[^"]+)"', page)
    assert match, "no map image on the page"
    return match.group(1)


def test_upload_is_reencoded_stored_privately_and_shown(
    site: TestClient, query: Query, settings: Settings
) -> None:
    server_id = add_server(site, query)

    status, _ = upload(site, server_id, map_id(query, server_id, "dm_foundry"), picture())

    assert status == 303
    [(game, key, filename, provider, width, height)] = query(
        "SELECT game, map_key, filename, provider, width, height FROM map_images"
    )
    assert (game, key, provider, width, height) == ("demo", "dm_foundry", "upload", 64, 48)
    stored = images_dir(settings) / filename
    assert stat.S_IMODE(stored.stat().st_mode) == 0o600
    assert stat.S_IMODE(stored.parent.stat().st_mode) == 0o700
    with Image.open(stored) as image:
        assert image.format == "WEBP"

    # Foundry is the current map, so the dashboard card and the server page show the image.
    for path in ("/", f"/servers/{server_id}", f"/servers/{server_id}/card"):
        assert image_url(site.get(path).text) == f"/map-images/{filename}"

    response = site.get(f"/map-images/{filename}")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/webp"
    assert response.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_metadata_and_trailing_content_do_not_survive(
    site: TestClient, query: Query, settings: Settings
) -> None:
    server_id = add_server(site, query)
    exif = Image.Exif()
    exif[0x010E] = "SECRET-GPS-AND-CAMERA-DATA"  # ImageDescription
    payload = picture(fmt="JPEG", exif=exif) + b"<script>alert('polyglot')</script>"
    assert b"SECRET-GPS-AND-CAMERA-DATA" in payload

    assert upload(site, server_id, map_id(query, server_id, "dm_foundry"), payload)[0] == 303

    [(filename,)] = query("SELECT filename FROM map_images")
    stored = (images_dir(settings) / filename).read_bytes()
    assert b"SECRET-GPS-AND-CAMERA-DATA" not in stored
    assert b"<script>" not in stored


def test_large_images_are_scaled_down(site: TestClient, query: Query) -> None:
    server_id = add_server(site, query)

    upload(site, server_id, map_id(query, server_id, "dm_foundry"), picture((4000, 1000)))

    assert query("SELECT width, height FROM map_images") == [(1280, 320)]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "Choose an image file."),
        (b"this is not an image at all", "not a JPEG, PNG or WebP image"),
        (b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", "not a JPEG"),
        (picture(fmt="GIF"), "not a JPEG, PNG or WebP image"),
        (picture()[:40], "not a JPEG, PNG or WebP image"),
        (picture((9000, 9000), compress_level=9), "too many pixels"),
    ],
)
def test_unusable_uploads_are_rejected(
    site: TestClient, query: Query, settings: Settings, data: bytes, message: str
) -> None:
    server_id = add_server(site, query)

    status, page = upload(site, server_id, map_id(query, server_id, "dm_foundry"), data)

    assert status == 400
    assert message in page
    assert query("SELECT count(*) FROM map_images") == [(0,)]
    assert list(images_dir(settings).glob("*")) == []


def test_oversized_upload_is_refused_before_it_is_read(site: TestClient, query: Query) -> None:
    server_id = add_server(site, query)
    row_id = map_id(query, server_id, "dm_foundry")

    status, page = upload(site, server_id, row_id, b"x" * (12 * 1024 * 1024))

    assert status == 413
    assert "larger than 11 MB" in page
    assert query("SELECT count(*) FROM map_images") == [(0,)]


def test_file_just_over_the_image_limit_is_rejected(site: TestClient, query: Query) -> None:
    server_id = add_server(site, query)
    data = picture() + b"\0" * map_images.MAX_UPLOAD_BYTES

    status, page = upload(site, server_id, map_id(query, server_id, "dm_foundry"), data)

    assert status == 400
    assert "larger than 10 MB" in page


def test_replacing_and_removing_an_image(
    site: TestClient, query: Query, settings: Settings
) -> None:
    server_id = add_server(site, query)
    row_id = map_id(query, server_id, "dm_foundry")
    upload(site, server_id, row_id, picture())
    [(first,)] = query("SELECT filename FROM map_images")

    upload(site, server_id, row_id, picture((80, 80)))

    [(second,)] = query("SELECT filename FROM map_images")
    assert second != first
    assert [path.name for path in images_dir(settings).iterdir()] == [second]
    assert site.get(f"/map-images/{first}").status_code == 404
    assert site.get(f"/map-images/{second}").status_code == 200

    assert post(site, f"/admin/servers/{server_id}/maps/{row_id}/image/delete")[0] == 303

    assert query("SELECT count(*) FROM map_images") == [(0,)]
    assert list(images_dir(settings).iterdir()) == []
    assert site.get(f"/map-images/{second}").status_code == 404
    assert "<img" not in site.get(f"/servers/{server_id}/card").text


def test_image_is_shared_by_servers_of_the_same_game(site: TestClient, query: Query) -> None:
    first = add_server(site, query, "First")
    second = add_server(site, query, "Second", c_host="other.lan")

    upload(site, first, map_id(query, first, "dm_foundry"), picture())

    assert "<img" in site.get(f"/servers/{second}/card").text


def test_images_are_listed_on_the_management_page(site: TestClient, query: Query) -> None:
    server_id = add_server(site, query)
    upload(site, server_id, map_id(query, server_id, "ctf_canyon"), picture())

    page = site.get(f"/admin/servers/{server_id}/maps").text

    assert page.count("<img") == 1
    assert page.count("Upload image") == 6
    assert "Deathmatch, Team Deathmatch" in page  # one entry per map
    assert page.count("Replace image") == 1
    assert "Twin Forts" in page


def test_only_generated_file_names_are_served(
    site: TestClient, query: Query, settings: Settings
) -> None:
    server_id = add_server(site, query)
    upload(site, server_id, map_id(query, server_id, "dm_foundry"), picture())
    # A file that exists in the cache directory but was not registered by LANPilot.
    stray = images_dir(settings) / ("s" * 24 + ".webp")
    stray.write_bytes(picture(fmt="WEBP"))

    for name in (stray.name, "lanpilot.db", "..%2Flanpilot.db", "%2e%2e%2f%2e%2e%2f.env", "x.webp"):
        assert site.get(f"/map-images/{name}").status_code == 404


def test_images_need_a_session(site: TestClient, query: Query) -> None:
    server_id = add_server(site, query)
    upload(site, server_id, map_id(query, server_id, "dm_foundry"), picture())
    [(filename,)] = query("SELECT filename FROM map_images")

    switch_user(site, "vera")
    assert site.get(f"/map-images/{filename}").status_code == 200

    site.cookies.clear()
    assert site.get(f"/map-images/{filename}").status_code == 303


@pytest.mark.parametrize("username", ["olga", "vera"])
def test_only_admins_manage_images(site: TestClient, query: Query, username: str) -> None:
    server_id = add_server(site, query)
    row_id = map_id(query, server_id, "dm_foundry")
    switch_user(site, username)

    assert site.get(f"/admin/servers/{server_id}/maps").status_code == 403
    assert upload(site, server_id, row_id, picture())[0] == 403
    assert post(site, f"/admin/servers/{server_id}/maps/{row_id}/image/delete")[0] == 403
    assert query("SELECT count(*) FROM map_images") == [(0,)]
    assert "Map images" not in site.get(f"/servers/{server_id}").text


def test_upload_needs_csrf_token_and_a_map_of_that_server(site: TestClient, query: Query) -> None:
    first = add_server(site, query, "First")
    second = add_server(site, query, "Second", c_host="other.lan")
    foreign = map_id(query, second, "dm_foundry")

    no_token = site.post(
        f"/admin/servers/{first}/maps/{map_id(query, first, 'dm_foundry')}/image",
        files={"image": ("map.png", picture(), "image/png")},
    )
    assert no_token.status_code == 403
    assert upload(site, first, foreign, picture())[0] == 404
    assert upload(site, 999, foreign, picture())[0] == 404
    assert query("SELECT count(*) FROM map_images") == [(0,)]


def test_uploads_are_audited(site: TestClient, query: Query) -> None:
    server_id = add_server(site, query)
    row_id = map_id(query, server_id, "dm_foundry")
    upload(site, server_id, row_id, picture())
    post(site, f"/admin/servers/{server_id}/maps/{row_id}/image/delete")

    rows = query(
        "SELECT action, actor_name, target_id FROM audit_log WHERE action LIKE 'map_image.%'"
        " ORDER BY id"
    )

    assert rows == [
        ("map_image.upload", "root", "demo/dm_foundry"),
        ("map_image.remove", "root", "demo/dm_foundry"),
    ]


def test_body_without_declared_length_is_refused(site: TestClient) -> None:
    def chunks() -> object:
        yield b"username=root&password=x"

    response = site.post(
        "/login",
        content=chunks(),  # type: ignore[arg-type]
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )

    assert response.status_code == 411


def test_process_keeps_small_images_and_normalises_keys() -> None:
    result = map_images.process(picture((10, 20)))

    assert (result.width, result.height) == (10, 20)
    assert map_images.normalise_key("  DM-Deck16][ ") == "dm-deck16]["


# --- pictures LANPilot brings along ---------------------------------------------------------


def bundled_files() -> list[Path]:
    return sorted(map_images.BUNDLED_DIRECTORY.glob("*/*"))


def test_every_toxikk_stock_map_has_a_bundled_picture() -> None:
    keys = catalog.load().keys("toxikk")

    assert len(keys) == 12
    assert [path.name for path in bundled_files() if path.parent.name == "toxikk"] == [
        f"{key}.webp" for key in keys
    ]
    # The server spells map names its own way; the picture is found regardless.
    assert map_images.bundled_image("toxikk", "CC-Twin_Peaks") == (
        "/static/maps/toxikk/cc-twin_peaks.webp"
    )
    assert map_images.bundled_image("toxikk", "BL-MyMap") is None
    assert map_images.bundled_image("ut3", "BL-Dekk") is None
    assert map_images.bundled_image("toxikk", "../toxikk/bl-dekk") is None


def test_bundled_pictures_are_found_by_the_servers_spelling() -> None:
    for game, key, name in (
        ("ut99", "DM-Deck16][", "dm-deck16__"),
        ("ut2004", "CTF-CBP2-Skorbut", "ctf-cbp2-skorbut"),
        ("hldm", "contamination", "contamination"),
        ("eldewrito", "guardian", "guardian"),
        (
            "tmforever",
            "Campaigns/Nations/Red/D13-Race.Challenge.Gbx",
            "campaigns_nations_red_d13-race.challenge.gbx",
        ),
    ):
        assert map_images.bundled_image(game, key) == f"/static/maps/{game}/{name}.webp"


def origins() -> list[dict[str, str]]:
    with map_images.ORIGINS.open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file, delimiter="\t", quoting=csv.QUOTE_NONE))


def test_the_origin_of_every_bundled_picture_is_listed() -> None:
    listed = [row["file"] for row in origins()]

    assert listed == sorted(set(listed))
    assert listed == sorted(f"{path.parent.name}/{path.name}" for path in bundled_files())
    notice = (Path(__file__).parent.parent / "NOTICE.md").read_text("utf-8")
    assert "src/lanpilot/web/static/maps/origins.tsv" in notice


def test_origins_name_a_source_and_the_owner_of_the_rights() -> None:
    for row in origins():
        assert set(row) == {"file", "kind", "source", "rights"}, row
        assert all(value and value == value.strip() for value in row.values()), row
        assert row["kind"] in ("game", "web", "rendered"), row
        assert (row["kind"] == "web") == row["source"].startswith("https://"), row
        # Paths are those of the game, not of the computer somebody looked at it on.
        assert not row["source"].startswith(("/", "~")), row


@pytest.mark.parametrize("game", sorted({path.parent.name for path in bundled_files()}))
def test_bundled_pictures_are_small_and_carry_no_metadata(game: str) -> None:
    assert game in load_registry()
    for path in bundled_files():
        if path.parent.name != game:
            continue
        assert path.suffix == ".webp"
        name = path.stem.removesuffix(map_images.ANY_ENDING)
        assert name == map_images.UNSAFE_IN_FILENAME.sub("_", name), path
        assert path.stat().st_size < 250_000, path
        with Image.open(path) as image:
            image.load()
            assert image.format == "WEBP", path
            assert image.width <= 1280 and image.height <= 720, path
            assert not image.getexif() and "icc_profile" not in image.info, path


def test_bundled_pictures_do_not_bloat_the_package() -> None:
    assert sum(path.stat().st_size for path in bundled_files()) < 60_000_000


@pytest.fixture
def bundled_foundry(monkeypatch: pytest.MonkeyPatch) -> str:
    """A bundled picture for the demo game's current map."""
    url = "/static/maps/toxikk/bl-dekk.webp"
    monkeypatch.setattr(map_images, "_bundled", lambda: {("demo", "dm_foundry"): url})
    return url


def test_bundled_picture_is_shown_without_a_stored_image(
    site: TestClient, query: Query, bundled_foundry: str
) -> None:
    server_id = add_server(site, query)

    for path in ("/", f"/servers/{server_id}", f"/servers/{server_id}/card"):
        assert f'<img src="{bundled_foundry}"' in site.get(path).text

    response = site.get(bundled_foundry)
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/webp"

    page = site.get(f"/admin/servers/{server_id}/maps").text
    assert page.count("<img") == 1
    assert page.count("image supplied with LANPilot") == 1
    assert page.count("Replace image") == 1
    # It is part of LANPilot, so there is nothing to remove.
    assert "Remove image" not in page
    assert query("SELECT count(*) FROM map_images") == [(0,)]


def test_an_upload_replaces_the_bundled_picture_until_it_is_removed(
    site: TestClient, query: Query, bundled_foundry: str
) -> None:
    server_id = add_server(site, query)
    row_id = map_id(query, server_id, "dm_foundry")

    upload(site, server_id, row_id, picture())

    card = site.get(f"/servers/{server_id}/card").text
    assert image_url(card) and bundled_foundry not in card
    page = site.get(f"/admin/servers/{server_id}/maps").text
    assert "supplied with LANPilot" not in page
    assert page.count("Remove image") == 1

    assert post(site, f"/admin/servers/{server_id}/maps/{row_id}/image/delete")[0] == 303

    assert f'<img src="{bundled_foundry}"' in site.get(f"/servers/{server_id}/card").text


def test_bundled_picture_respects_the_root_path(
    make_client: ClientFactory, make_user: UserFactory, query: Query, bundled_foundry: str
) -> None:
    make_user("root", Role.ADMIN)
    client = make_client(
        LANPILOT_ENABLE_DEMO_ADAPTER="true",
        LANPILOT_SERVER__PUBLIC_URL="https://lanpilot.test/pilot",
    )
    sign_in(client, "root")
    server_id = add_server(client, query)

    assert f'<img src="/pilot{bundled_foundry}"' in client.get(f"/servers/{server_id}").text


# --- pictures of other games with the same map file -----------------------------------------


def test_games_with_the_same_map_file_exist() -> None:
    registry = load_registry()
    same = catalog._same_files()

    assert {game for game, _ in same} <= {adapter.id for adapter in registry.all()}
    assert catalog.games_with_same_map("dmc", "Boot_Camp")[0] == "hldm"
    assert "dmc" not in catalog.games_with_same_map("dmc", "boot_camp")
    assert catalog.games_with_same_map("cs16", "de_dust2") == ("cs15",)
    assert catalog.games_with_same_map("cs2", "de_dust2") == ()
    for (game, key), others in same.items():
        assert all(game in same[other, key] for other in others)


@pytest.mark.parametrize(
    "text",
    [
        "same = 1",
        "other = []",
        "[[same]]\ngames = ['a', 'b']",
        "[[same]]\ngames = ['a']\nmaps = ['x']",
        "[[same]]\ngames = ['a', 'a']\nmaps = ['x']",
        "[[same]]\ngames = ['a', 'b']\nmaps = ['X']",
        "[[same]]\ngames = ['a', 'b']\nmaps = ['x y']",
        "[[same]]\ngames = ['a', 'b']\nmaps = ['x']\n[[same]]\ngames = ['b', 'c']\nmaps = ['x']",
    ],
)
def test_malformed_list_of_same_maps_is_rejected(text: str) -> None:
    with pytest.raises(catalog.CatalogError):
        catalog.parse_same_files(text, "test.toml")


def test_own_pictures_come_before_those_of_other_games(monkeypatch: pytest.MonkeyPatch) -> None:
    bundled = {("hldm", "crossfire"): "/b/hldm.webp"}
    monkeypatch.setattr(map_images, "_bundled", lambda: bundled)
    index = map_images.MapImageIndex()

    def shown(game: str) -> tuple[str, str] | None:
        picture = map_images.picture_of(index, game, " Crossfire ")
        return (picture.path, picture.game) if picture else None

    assert shown("hldm") == shown("tfc") == ("/b/hldm.webp", "hldm")
    assert shown("hldms") is None  # a map of the same name, but another file
    index._set("hldm", "crossfire", "stored.webp")
    assert shown("hldm") == shown("tfc") == ("/map-images/stored.webp", "hldm")
    bundled["tfc", "crossfire"] = "/b/tfc.webp"
    assert shown("tfc") == ("/b/tfc.webp", "tfc")
    index._set("tfc", "crossfire", "own.webp")
    assert shown("tfc") == ("/map-images/own.webp", "tfc")
    assert shown("dod") == ("/map-images/stored.webp", "hldm")


def test_versions_of_a_place_share_its_picture(monkeypatch: pytest.MonkeyPatch) -> None:
    files = {
        ("squad", "oskil_~"): "/b/oskil.webp",
        ("squad", "oskil_night_~"): "/b/oskil-night.webp",
        ("squad", "oskil_night_aas_v1"): "/b/exact.webp",
        ("squad44", "best_~"): "/b/best.webp",
    }
    monkeypatch.setattr(map_images, "_bundled", lambda: files)

    assert map_images.bundled_image("squad", "Oskil_RAAS_v2") == "/b/oskil.webp"
    assert map_images.bundled_image("squad", "Oskil_Night_RAAS_v2") == "/b/oskil-night.webp"
    assert map_images.bundled_image("squad", "Oskil_Night_AAS_v1") == "/b/exact.webp"
    assert map_images.bundled_image("squad44", "Best Offensive 01") == "/b/best.webp"
    for game, key in (
        ("squad", "OskilRiver_AAS_v1"),
        ("squad", "Oskil"),
        ("squad", ""),
        ("squad", "~"),
        ("squad44", "Oskil_AAS_v1"),
    ):
        assert map_images.bundled_image(game, key) is None, key


def test_the_picture_of_a_game_is_the_last_resort(
    site: TestClient, query: Query, monkeypatch: pytest.MonkeyPatch
) -> None:
    server_id = add_server(site, query)
    files = {("demo", "~"): "/static/maps/demo/~.webp", ("demo", "dm_foundry"): "/b/foundry.webp"}
    monkeypatch.setattr(map_images, "_bundled", lambda: files)
    index = site.app.state.map_images  # type: ignore[attr-defined]

    foundry = map_images.picture_of(index, "demo", "dm_foundry")
    assert foundry is not None and not foundry.of_game
    for key in ("dm_reactor", ""):  # no map named: a server that is off, a game without maps
        picture = map_images.picture_of(index, "demo", key)
        assert picture is not None and picture.of_game and picture.path == files["demo", "~"]
    assert map_images.picture_of(index, "hldm", "crossfire2") is None

    page = site.get(f"/admin/servers/{server_id}/maps").text
    maps = page.count('class="map-entry"')
    assert page.count("image of the game") == maps - 1 > 1
    assert page.count("image supplied with LANPilot") == page.count("Replace image") == 1
    assert page.count("Upload image") == maps - 1


def test_a_picture_of_another_game_is_shown_and_named(
    site: TestClient, query: Query, monkeypatch: pytest.MonkeyPatch
) -> None:
    server_id = add_server(site, query)
    monkeypatch.setattr(catalog, "_same_files", lambda: {("demo", "dm_foundry"): ("hldm",)})
    index = site.app.state.map_images  # type: ignore[attr-defined]
    index._set("hldm", "dm_foundry", "k" * 24 + ".webp")

    assert image_url(site.get(f"/servers/{server_id}/card").text) == (
        "/map-images/" + "k" * 24 + ".webp"
    )
    page = site.get(f"/admin/servers/{server_id}/maps").text
    assert page.count("image of the same map in Half-Life Deathmatch") == 1
    assert "supplied with LANPilot" not in page
    # It belongs to the other game: this one can have its own, but not remove that one.
    assert page.count("Replace image") == 1 and "Remove image" not in page
