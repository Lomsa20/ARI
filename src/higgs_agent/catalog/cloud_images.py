"""Product photos in the cloud: upload them to the higgs-images Worker (R2 + Cloudflare
Images, workers/images/) and give the web page their resized URLs.

The local thumbnails (catalog/images.py, data/thumbs/) exist only on the laptop; the
hosted page on Render has no data/ folder and showed the stores' own, full-size photos
(some stores refuse hotlinks). This module uploads one copy of each photo to R2 through
the Worker, which serves 160/320/640 px WebP or AVIF copies made by Cloudflare Images.

  - What is uploaded: the original photo, downloaded again politely (PoliteClient:
    robots.txt, ~1 request/s per store), so larger views stay sharp. If the store no
    longer serves it, the local 320 px thumbnail is uploaded instead.
  - Which photos: images the thumbnail step marked "ok" (no placeholders, no failures)
    and not uploaded yet. Each outcome is saved at once (`images.cloud_at`, `cloud_error`),
    so an interrupted run continues where it stopped.
  - Names: the Worker's key is image_key(url), the same 16-hex name as the local files.
  - Settings (.env, never in code): IMAGES_BASE_URL (the Worker's public address) and
    IMAGES_UPLOAD_TOKEN (the Worker's UPLOAD_TOKEN secret). Without IMAGES_BASE_URL the
    page behaves as before.

Run by `higgs push-images` (nightly, after `higgs thumbs`).

Pipeline position: scrape -> [catalog: thumbnails -> cloud] -> search -> web page.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import requests

import higgs_agent.config  # noqa: F401  (loads .env, so IMAGES_BASE_URL below is set)
from higgs_agent.catalog.images import (
    MAX_BYTES,
    THUMBS_DIR,
    ensure_schema,
    image_key,
    thumb_path,
)
from higgs_agent.scrapers.http import BlockedError, PoliteClient, UnreachableError, host_of

log = logging.getLogger(__name__)

# The Worker's public address, e.g. https://higgs-images.<account>.workers.dev; read at
# import (the web page) and again by push() (the CLI), from the environment / .env.
IMAGES_BASE_URL = (os.getenv("IMAGES_BASE_URL") or "").rstrip("/")
UPLOAD_TIMEOUT_S = 30  # one PUT of at most MAX_BYTES (8 MB) to the Worker
# The Worker's answers that mean "this file will never be accepted" (bad key, too large,
# not an image): not retried. Anything else (network, 5xx) is retried on the next run.
REFUSED = {400, 411, 413, 415}


# ===== Schema =====
def ensure_cloud_schema(conn: sqlite3.Connection) -> None:
    """Add the upload columns to the `images` table if it predates them.

    cloud_at: when the photo was uploaded (NULL = not yet); cloud_error: the last failure
    ("refused ..." = permanent, not retried). ALTER TABLE ADD COLUMN is instant in SQLite.
    Side effect: may write the database.
    """
    ensure_schema(conn)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(images)")}
    for name in ("cloud_at", "cloud_error"):
        if name not in columns:
            conn.execute(f"ALTER TABLE images ADD COLUMN {name} TEXT")
    conn.commit()


# ===== For the web page =====
def cloud_url(url: str, size: int, base: str | None = None) -> str:
    """The Worker's address of photo `url` resized to `size` px (WebP); `base` defaults
    to IMAGES_BASE_URL (looked up at call time, so tests can change it)."""
    base = IMAGES_BASE_URL if base is None else base
    return f"{base}/img/{image_key(url)}/{size}.webp"


def uploaded(conn: sqlite3.Connection, urls: list[str]) -> set[str]:
    """Which of these image URLs are in the cloud (uploaded). Read-only; an old catalog
    without the columns has none."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(images)")}
    if "cloud_at" not in columns:
        return set()
    found: set[str] = set()
    unique = sorted({u for u in urls if u})
    for start in range(0, len(unique), 500):  # SQLite limits the number of "?" per query
        chunk = unique[start : start + 500]
        found.update(
            row[0]
            for row in conn.execute(
                f"SELECT url FROM images WHERE cloud_at IS NOT NULL AND url IN "
                f"({','.join('?' * len(chunk))})",
                chunk,
            )
        )
    return found


# ===== Uploading =====
def pending_uploads(conn: sqlite3.Connection, limit: int | None = None) -> list[str]:
    """Image URLs to upload: thumbnailed fine ("ok"), not uploaded, not refused before.
    Read-only (after the schema check)."""
    ensure_cloud_schema(conn)
    rows = conn.execute(
        "SELECT url FROM images WHERE status = 'ok' AND cloud_at IS NULL "
        "AND (cloud_error IS NULL OR cloud_error NOT LIKE 'refused%') ORDER BY url"
    ).fetchall()
    urls = [r[0] for r in rows]
    return urls[:limit] if limit else urls


def photo_bytes(client: PoliteClient, url: str, root: Path = THUMBS_DIR) -> bytes | None:
    """The photo to upload: the original from the store, else the local 320 px thumbnail,
    else None. Never raises. Side effect: one polite request to the store."""
    # Step 1: the original, politely (robots.txt, the store's pace).
    try:
        if client.allowed(url):
            response = client._request(url)  # rate-limited GET with retries (scrapers/http.py)
            response.raise_for_status()
            if 0 < len(response.content) <= MAX_BYTES:
                return response.content
    except (requests.RequestException, BlockedError, UnreachableError) as e:
        log.debug("original of %s unavailable: %s", url, e)
    # Step 2: the store no longer serves it (or refuses us): our own thumbnail.
    local = thumb_path(url, 320, root)
    return local.read_bytes() if local.exists() else None


def upload(session: requests.Session, base: str, token: str, url: str, data: bytes) -> str | None:
    """PUT one photo to the Worker. Returns None on success, else the error text
    ("refused <status>" when the Worker will never accept it). Never raises; the token
    is never part of the error. Side effect: one HTTPS request."""
    try:
        response = session.put(
            f"{base}/o/{image_key(url)}",
            data=data,
            headers={"Authorization": f"Bearer {token}"},
            timeout=UPLOAD_TIMEOUT_S,
        )
    except requests.RequestException as e:
        return f"network: {type(e).__name__}"  # the class only: a message could echo headers
    if response.status_code == 201:
        return None
    if response.status_code in REFUSED:
        return f"refused {response.status_code}: {response.text[:60]}"
    return f"http {response.status_code}"


def save_upload(conn: sqlite3.Connection, url: str, error: str | None) -> None:
    """Record one upload's outcome. Side effect: writes and commits."""
    now = datetime.now(UTC).isoformat(timespec="seconds")
    conn.execute(
        "UPDATE images SET cloud_at = ?, cloud_error = ? WHERE url = ?",
        (None if error else now, error, url),
    )
    conn.commit()


def push(
    conn: sqlite3.Connection,
    *,
    base: str | None = None,
    token: str | None = None,
    limit: int | None = None,
    hosts_at_once: int = 8,
    client_factory: Callable[[], PoliteClient] = lambda: PoliteClient(max_retries=1, timeout=15),
    session: requests.Session | None = None,
    progress: Callable[[int, int], None] = lambda done, total: None,
    root: Path = THUMBS_DIR,
) -> dict[str, int]:
    """Upload every pending photo to the Worker. Returns counts: uploaded, refused,
    failed (retried next run), missing (no original and no local thumbnail).

    base/token default to IMAGES_BASE_URL / IMAGES_UPLOAD_TOKEN from the environment;
    either missing raises ValueError (nothing is sent). One worker per store (its own
    PoliteClient, so each store sees ~1 request/s), `hosts_at_once` stores in parallel,
    the same layout as images.fetch_thumbnails. Each outcome is saved at once.
    Side effects: requests to the stores and the Worker; writes to `images`.
    """
    # Step 1: settings. Read now, not at import, so .env changes apply to the next run.
    base = (base or os.getenv("IMAGES_BASE_URL") or "").rstrip("/")
    token = token or os.getenv("IMAGES_UPLOAD_TOKEN") or ""
    if not base or not token:
        raise ValueError("set IMAGES_BASE_URL and IMAGES_UPLOAD_TOKEN in .env")
    session = session or requests.Session()

    # Step 2: what to upload, grouped by store so each store keeps its own pace.
    urls = pending_uploads(conn, limit)
    by_host: dict[str, list[str]] = defaultdict(list)
    for url in urls:
        by_host[host_of(url)].append(url)
    counts: dict[str, int] = defaultdict(int)
    done = 0
    lock = threading.Lock()  # one shared connection and counters: one writer at a time

    def work(host_urls: list[str]) -> None:
        """Fetch and upload one store's photos in order, at that store's pace."""
        nonlocal done
        client = client_factory()
        for url in host_urls:
            data = photo_bytes(client, url, root)
            error = "missing" if data is None else upload(session, base, token, url, data)
            with lock:
                if data is not None:  # "missing" is not saved: the next thumbs run may fix it
                    save_upload(conn, url, error)
                if error is None:
                    counts["uploaded"] += 1
                elif error == "missing" or error.startswith("refused"):
                    counts[error.split()[0]] += 1  # "missing" / "refused"
                else:
                    counts["failed"] += 1  # network or 5xx: retried on the next run
                done += 1
                progress(done, len(urls))

    # Step 3: run the stores in parallel.
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=hosts_at_once) as pool:
        list(pool.map(work, by_host.values()))
    log.info("push-images: %s in %.0f s", dict(counts), time.monotonic() - started)
    return dict(counts)
