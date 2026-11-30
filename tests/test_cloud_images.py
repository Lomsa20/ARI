"""Tests for catalog/cloud_images.py: uploading the local thumbnails to the higgs-images
Worker and the page's cloud picture URLs. No network: thumbnails are made from in-memory
images (FakeClient, test_images.py), the Worker is FakeWorker below; files go to tmp_path."""

import pytest
import requests
from test_images import FakeClient, png, with_image

from higgs_agent.catalog import cloud_images, db
from higgs_agent.catalog.cloud_images import cloud_url, pending_uploads, push, uploaded
from higgs_agent.catalog.images import fetch_thumbnails, image_key

BASE = "https://images.example.dev"


class FakeWorker:
    """Stands in for requests.Session talking to the Worker: records PUTs, answers
    201, or a given status for chosen image keys."""

    def __init__(self, answers: dict[str, int] | None = None, down: bool = False):
        """answers: image key -> HTTP status; down: every PUT fails to connect."""
        self.answers, self.down, self.puts = answers or {}, down, []

    def put(self, url, data, headers, timeout):
        """Record the upload and answer like the Worker (.../t/<key>/<size>.webp)."""
        if self.down:
            raise requests.ConnectionError("no route")
        self.puts.append((url, data, headers["Authorization"]))
        response = requests.Response()
        response.status_code = self.answers.get(url.split("/")[-2], 201)
        response._content = b"not a WebP file" if response.status_code == 415 else b"{}"
        return response


def thumbnailed(catalog, tmp_path, urls: dict[str, bytes]):
    """Catalog products with these photos, thumbnailed into tmp_path ("ok" rows)."""
    db.upsert(catalog, [with_image(f"P{i}", u) for i, u in enumerate(urls)])
    fetch_thumbnails(catalog, client_factory=lambda: FakeClient(urls), root=tmp_path)


def test_uploads_the_two_local_thumbnails_once(catalog, tmp_path):
    """Each photo's 160 and 320 px thumbnails go to /t/<key>/<size>.webp with the token
    (no original, so Cloudflare never resizes: its free plan has 5,000 resizes a month for
    ~38,000 photos); a second run sends nothing, and the page knows the photo is uploaded."""
    thumbnailed(catalog, tmp_path, {"https://a.ge/1.png": png(800, 400)})
    worker = FakeWorker()
    assert push(catalog, base=BASE, token="t0k", session=worker, root=tmp_path) == {"uploaded": 1}
    key = image_key("https://a.ge/1.png")
    assert [p[0] for p in worker.puts] == [f"{BASE}/t/{key}/160.webp", f"{BASE}/t/{key}/320.webp"]
    assert all(data[:4] == b"RIFF" and auth == "Bearer t0k" for _, data, auth in worker.puts)
    assert push(catalog, base=BASE, token="t0k", session=worker, root=tmp_path) == {}
    assert uploaded(catalog, ["https://a.ge/1.png", "https://b.ge/x.png"]) == {"https://a.ge/1.png"}


def test_refused_photos_are_not_retried_but_network_failures_are(catalog, tmp_path):
    """415 is permanent: skipped on later runs. A network failure is retried on the next
    run. Nothing is marked uploaded by mistake."""
    urls = {"https://a.ge/1.png": png(50, 50), "https://b.ge/2.png": png(60, 60)}
    thumbnailed(catalog, tmp_path, urls)
    refusing = FakeWorker({image_key("https://a.ge/1.png"): 415})
    counts = push(catalog, base=BASE, token="t", session=refusing, root=tmp_path)
    assert counts == {"refused": 1, "uploaded": 1}
    db.upsert(catalog, [with_image("P3", "https://c.ge/3.png")])
    fetch_thumbnails(catalog, client_factory=lambda: FakeClient({"https://c.ge/3.png": png(9, 9)}),
                     root=tmp_path)  # fmt: skip
    down = FakeWorker(down=True)
    assert push(catalog, base=BASE, token="t", session=down, root=tmp_path) == {"failed": 1}
    assert pending_uploads(catalog) == ["https://c.ge/3.png"]  # retried, the 415 is not


def test_the_free_storage_budget_is_never_passed(catalog, tmp_path):
    """Past the budget (5 GB by default, half of R2's free 10 GB) nothing more is sent;
    the photo stays pending for a later run."""
    thumbnailed(catalog, tmp_path, {"https://a.ge/1.png": png(300, 300),
                                    "https://b.ge/2.png": png(300, 300)})  # fmt: skip
    worker = FakeWorker()
    one = sum(len(b) for b in cloud_images.thumb_files("https://a.ge/1.png", tmp_path).values())
    counts = push(catalog, base=BASE, token="t", session=worker, root=tmp_path, budget=one + 10)
    assert counts == {"uploaded": 1, "over_budget": 1} and len(worker.puts) == 2
    assert len(pending_uploads(catalog)) == 1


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
