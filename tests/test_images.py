"""Tests for catalog/images.py: thumbnails, resumable downloads, placeholders, the
largest image per card. Images are made in memory; no network; files go to tmp_path."""

import io

import requests
from PIL import Image
from test_keyword import product

from higgs_agent.catalog import db
from higgs_agent.catalog.images import (
    MAX_TRIES,
    PLACEHOLDER_LIMIT,
    best_images,
    fetch_thumbnails,
    image_stats,
    make_thumbnails,
    pending,
    thumb_path,
)


def png(width: int, height: int, color=(200, 30, 30)) -> bytes:
    """A real PNG of the given size."""
    out = io.BytesIO()
    Image.new("RGB", (width, height), color).save(out, "PNG")
    return out.getvalue()


class FakeClient:
    """Stands in for PoliteClient: serves canned image bytes, records requests."""

    def __init__(self, images: dict[str, bytes], fail: set[str] = frozenset()):
        """images: url -> bytes; fail: urls that time out."""
        self.images, self.fail, self.requested = images, fail, []

    def allowed(self, url):
        """robots.txt allows everything here."""
        return True

    def _request(self, url):
        """A response with the image, or a timeout."""
        self.requested.append(url)
        if url in self.fail:
            raise requests.Timeout("slow store")
        response = requests.Response()
        response.status_code, response._content = 200, self.images[url]
        return response


def with_image(name: str, url: str, **extra):
    """A product whose picture is `url`."""
    return product(name, 10.0, image_url=url, **extra)


def test_thumbnails_keep_the_aspect_and_two_sizes(tmp_path):
    """A 800x400 photo becomes 160x80 and 320x160 WebP files; the original size is kept
    (the largest image wins in a group)."""
    outcome = make_thumbnails(png(800, 400), "https://x.ge/a.png", tmp_path)
    assert (outcome.status, outcome.width, outcome.height) == ("ok", 800, 400)
    with Image.open(thumb_path("https://x.ge/a.png", 160, tmp_path)) as small:
        assert small.size == (160, 80) and small.format == "WEBP"
    with Image.open(thumb_path("https://x.ge/a.png", 320, tmp_path)) as large:
        assert large.size == (320, 160)


def test_not_an_image_fails(tmp_path):
    """An HTML error page instead of a photo is "failed", not a crash."""
    assert make_thumbnails(b"<html>404</html>", "https://x.ge/b.png", tmp_path).status == "failed"


def test_downloads_are_resumable_and_failures_retried(catalog, tmp_path):
    """Done images aren't fetched again; a failed one is retried on later runs, up to
    MAX_TRIES; out-of-scope products' images are skipped."""
    db.upsert(catalog, [
        with_image("A", "https://a.ge/1.png"), with_image("B", "https://b.ge/2.png"),
        with_image("Lamp", "https://a.ge/lamp.png", category="out_of_scope"),
    ])  # fmt: skip
    client = FakeClient({"https://a.ge/1.png": png(100, 100)}, fail={"https://b.ge/2.png"})
    counts = fetch_thumbnails(catalog, client_factory=lambda: client, root=tmp_path)
    assert counts["ok"] == 1 and counts["failed"] == 1
    assert pending(catalog) == ["https://b.ge/2.png"]  # only the failed one is left
    for _ in range(MAX_TRIES - 1):
        fetch_thumbnails(catalog, client_factory=lambda: client, root=tmp_path)
    assert pending(catalog) == []  # tried MAX_TRIES times: given up
    assert client.requested.count("https://a.ge/1.png") == 1
    assert "https://a.ge/lamp.png" not in client.requested


def test_placeholders_by_url_and_by_file(catalog, tmp_path):
    """An image URL on more than PLACEHOLDER_LIMIT products is never fetched; the same
    file under different URLs on that many products is marked a placeholder."""
    many = PLACEHOLDER_LIMIT + 1
    db.upsert(catalog, [with_image(f"P{i}", "https://shop.ge/no-photo.jpg") for i in range(many)])
    db.upsert(catalog, [with_image(f"Q{i}", f"https://shop.ge/logo-{i}.png") for i in range(many)])
    same = png(50, 50, (0, 0, 0))
    client = FakeClient({f"https://shop.ge/logo-{i}.png": same for i in range(many)})
    counts = fetch_thumbnails(catalog, client_factory=lambda: client, root=tmp_path)
    assert "https://shop.ge/no-photo.jpg" not in client.requested
    assert counts["placeholder"] == many and image_stats(catalog)["products_with_image"] == 0


def test_a_card_shows_its_largest_image(catalog, tmp_path):
    """Grouped stores: the biggest original wins; none thumbnailed -> None."""
    db.upsert(
        catalog, [with_image("S", "https://a.ge/s.png"), with_image("L", "https://b.ge/l.png")]
    )
    client = FakeClient({"https://a.ge/s.png": png(200, 200), "https://b.ge/l.png": png(1000, 800)})
    fetch_thumbnails(catalog, client_factory=lambda: client, root=tmp_path)
    assert best_images(
        catalog, [["https://a.ge/s.png", "https://b.ge/l.png"], ["https://c.ge/x.png"]]
    ) == [
        "https://b.ge/l.png",
        None,
    ]


def test_card_json_uses_local_thumbnails_else_the_stores_image(tmp_path, monkeypatch):
    """With the thumbnail on disk the page gets /thumbs/... paths for both sizes (as on
    the laptop); without it (Render: no data/thumbs) the store's own image URL; with no
    image, None (the category icon)."""
    from higgs_agent.catalog.grouping import Card
    from higgs_agent.catalog.images import thumb_url
    from higgs_agent.web import app

    monkeypatch.setattr(app, "THUMBS_DIR", tmp_path)
    p = product("X", 1.0)
    card = Card(id="g-x", product=p, offers=[p])
    url = "https://a.ge/1.png"
    assert app.card_json(card, url)["thumb"] == {"small": url, "large": url}
    small = tmp_path / thumb_url(url, 160).removeprefix("/thumbs/")
    small.parent.mkdir(parents=True)
    small.write_bytes(b"webp")
    thumb = app.card_json(card, url)["thumb"]
    assert thumb["small"].startswith("/thumbs/") and thumb["small"].endswith("-160.webp")
    assert app.card_json(card)["thumb"] is None
