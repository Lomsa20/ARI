"""Tests for catalog/cloud_images.py: uploading product photos to the higgs-images Worker
and the page's cloud picture URLs. No network: the stores are FakeClient (test_images.py)
and the Worker is FakeWorker below; files go to tmp_path."""

import pytest
import requests
from test_images import FakeClient, png, with_image

from higgs_agent.catalog import cloud_images, db
from higgs_agent.catalog.cloud_images import cloud_url, pending_uploads, push, uploaded
from higgs_agent.catalog.images import fetch_thumbnails, image_key

BASE = "https://images.example.dev"


class FakeWorker:
    """Stands in for requests.Session talking to the Worker: records PUTs, answers
    201, or a given status for chosen keys."""

    def __init__(self, answers: dict[str, int] | None = None, down: bool = False):
        """answers: image key -> HTTP status; down: every PUT fails to connect."""
        self.answers, self.down, self.puts = answers or {}, down, []

    def put(self, url, data, headers, timeout):
        """Record the upload and answer like the Worker."""
        if self.down:
            raise requests.ConnectionError("no route")
        self.puts.append((url, data, headers["Authorization"]))
        response = requests.Response()
        response.status_code = self.answers.get(url.rsplit("/", 1)[1], 201)
        response._content = b"not an image" if response.status_code == 415 else b"{}"
        return response


def thumbnailed(catalog, tmp_path, urls: dict[str, bytes]):
    """Catalog products with these photos, thumbnailed into tmp_path ("ok" rows)."""
    db.upsert(catalog, [with_image(f"P{i}", u) for i, u in enumerate(urls)])
    fetch_thumbnails(catalog, client_factory=lambda: FakeClient(urls), root=tmp_path)


def test_uploads_originals_once_with_the_token(catalog, tmp_path):
    """Each thumbnailed photo is PUT to /o/<image_key> with the bearer token; a second
    run uploads nothing (resumable), and the page then knows the photo is in the cloud."""
    photo = png(800, 400)
    thumbnailed(catalog, tmp_path, {"https://a.ge/1.png": photo})
    worker = FakeWorker()
    store = FakeClient({"https://a.ge/1.png": photo})
    counts = push(catalog, base=BASE, token="t0k", session=worker,
                  client_factory=lambda: store, root=tmp_path)  # fmt: skip
    assert counts == {"uploaded": 1}
    url, data, auth = worker.puts[0]
    assert url == f"{BASE}/o/{image_key('https://a.ge/1.png')}"
    assert data == photo and auth == "Bearer t0k"  # the original, not the thumbnail
    assert pending_uploads(catalog) == []
    assert uploaded(catalog, ["https://a.ge/1.png", "https://b.ge/x.png"]) == {"https://a.ge/1.png"}


def test_falls_back_to_the_local_thumbnail(catalog, tmp_path):
    """A store that no longer serves the photo: the local 320 px thumbnail is uploaded
    instead, so the hosted page still gets a picture."""
    thumbnailed(catalog, tmp_path, {"https://a.ge/1.png": png(800, 400)})
    worker = FakeWorker()
    gone = FakeClient({}, fail={"https://a.ge/1.png"})
    assert push(catalog, base=BASE, token="t", session=worker,
                client_factory=lambda: gone, root=tmp_path) == {"uploaded": 1}  # fmt: skip
    assert worker.puts[0][1][:4] == b"RIFF"  # a WebP file: our thumbnail


def test_refused_photos_are_not_retried_but_network_failures_are(catalog, tmp_path):
    """415 (not an image) is permanent: skipped on later runs. A network failure is
    retried on the next run. Nothing is marked uploaded by mistake."""
    urls = {"https://a.ge/1.png": png(50, 50), "https://b.ge/2.png": png(60, 60)}
    thumbnailed(catalog, tmp_path, urls)
    refusing = FakeWorker({image_key("https://a.ge/1.png"): 415})
    store = lambda: FakeClient(urls)
    counts = push(catalog, base=BASE, token="t", session=refusing,
                  client_factory=store, root=tmp_path)  # fmt: skip
    assert counts == {"refused": 1, "uploaded": 1}
    db.upsert(catalog, [with_image("P3", "https://c.ge/3.png")])
    fetch_thumbnails(catalog, client_factory=lambda: FakeClient({"https://c.ge/3.png": png(9, 9)}),
                     root=tmp_path)  # fmt: skip
    down = FakeWorker(down=True)
    assert push(catalog, base=BASE, token="t", session=down,
                client_factory=lambda: FakeClient({"https://c.ge/3.png": png(9, 9)}),
                root=tmp_path) == {"failed": 1}  # fmt: skip
    assert pending_uploads(catalog) == ["https://c.ge/3.png"]  # retried, the 415 is not


def test_not_configured_sends_nothing(catalog, monkeypatch):
    """Without IMAGES_BASE_URL / IMAGES_UPLOAD_TOKEN nothing is sent (the CLI then says
    "skipped" and the nightly job goes on)."""
    monkeypatch.delenv("IMAGES_BASE_URL", raising=False)
    monkeypatch.delenv("IMAGES_UPLOAD_TOKEN", raising=False)
    with pytest.raises(ValueError):
        push(catalog, session=FakeWorker(down=True))


def test_the_page_uses_cloud_copies_only_for_uploaded_photos(tmp_path, monkeypatch):
    """On Render (no local thumbnails): an uploaded photo is served by the Worker at 160
    and 320 px; one not uploaded yet keeps the store's own URL; without IMAGES_BASE_URL
    nothing changes."""
    from higgs_agent.web import app

    monkeypatch.setattr(app, "THUMBS_DIR", tmp_path)  # no local thumbnails
    monkeypatch.setattr(cloud_images, "IMAGES_BASE_URL", BASE)
    url = "https://shop.ge/img/gpu.jpg"
    assert app.picture(url, cloud=True) == {
        "small": cloud_url(url, 160, BASE),
        "large": cloud_url(url, 320, BASE),
    }
    assert cloud_url(url, 160, BASE) == f"{BASE}/img/{image_key(url)}/160.webp"
    assert app.picture(url, cloud=False) == {"small": url, "large": url}
    monkeypatch.setattr(cloud_images, "IMAGES_BASE_URL", "")
    assert app.picture(url, cloud=True) == {"small": url, "large": url}
