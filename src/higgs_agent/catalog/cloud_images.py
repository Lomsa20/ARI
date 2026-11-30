"""Product photos in the cloud: upload them to the higgs-images Worker (R2 + Cloudflare
Images, workers/images/) and give the web page their resized URLs.

The local thumbnails (catalog/images.py, data/thumbs/) exist only on the laptop; the
hosted page on Render has no data/ folder and showed the stores' own, full-size photos
(some stores refuse hotlinks). This module uploads the laptop's finished thumbnails to R2
through the Worker, which serves them as they are.

  - What is uploaded (2026-11-30): the two local thumbnails, 160 and 320 px WebP, to
    PUT /t/<key>/<size>.webp. Not the originals: the Worker would resize them with
    Cloudflare Images, whose free plan allows 5,000 unique resizes a month, and the
    catalog has ~38,000 photos (x2 sizes). Ready thumbnails need no resizing at all, and
    no second download from the stores.
  - Free limits: the thumbnails are ~430 MB in all (R2's free storage is 10 GB);
    CLOUD_BUDGET_BYTES stops an upload past 5 GB. Two writes per photo (~77,000 the first
    time, then only new photos) against R2's 1 million free writes a month.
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
from higgs_agent.catalog.images import THUMBS_DIR, ensure_schema, image_key, thumb_path

log = logging.getLogger(__name__)

# The Worker's public address, e.g. https://higgs-images.<account>.workers.dev; read at
# import (the web page) and again by push() (the CLI), from the environment / .env.
IMAGES_BASE_URL = (os.getenv("IMAGES_BASE_URL") or "").rstrip("/")
UPLOAD_TIMEOUT_S = 30  # one PUT of a thumbnail (~5-30 KB) to the Worker
SIZES = (160, 320)  # the thumbnail widths the page uses (catalog/images.py makes both)
CLOUD_BUDGET_BYTES = 5_000_000_000  # stop uploading past 5 GB: half of R2's free 10 GB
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


def thumb_files(url: str, root: Path = THUMBS_DIR) -> dict[int, bytes] | None:
    """The photo's local thumbnails, {160: bytes, 320: bytes}, or None if either is
    missing (the next `higgs thumbs` run may make them). Reads files only."""
    paths = {size: thumb_path(url, size, root) for size in SIZES}
    if not all(p.exists() for p in paths.values()):
        return None
    return {size: p.read_bytes() for size, p in paths.items()}


def upload(
    session: requests.Session, base: str, token: str, url: str, size: int, data: bytes
) -> str | None:
    """PUT one thumbnail to the Worker. Returns None on success, else the error text
    ("refused <status>" when the Worker will never accept it). Never raises; the token
    is never part of the error. Side effect: one HTTPS request."""
    try:
        response = session.put(
            f"{base}/t/{image_key(url)}/{size}.webp",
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


def cloud_bytes(conn: sqlite3.Connection, root: Path = THUMBS_DIR) -> int:
    """Bytes already uploaded: the local thumbnails of every photo marked uploaded (the
    same files the Worker stores). Reads file sizes only."""
    ensure_cloud_schema(conn)
    total = 0
    for (url,) in conn.execute("SELECT url FROM images WHERE cloud_at IS NOT NULL"):
        for size in SIZES:
            path = thumb_path(url, size, root)
            total += path.stat().st_size if path.exists() else 0
    return total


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
    session: requests.Session | None = None,
    progress: Callable[[int, int], None] = lambda done, total: None,
    root: Path = THUMBS_DIR,
    budget: int = CLOUD_BUDGET_BYTES,
    uploads_at_once: int = 8,
) -> dict[str, int]:
    """Upload every pending photo's two thumbnails to the Worker. Returns counts:
    uploaded, refused, failed (retried next run), missing (no local thumbnails),
    over_budget (not sent: the cloud copies would pass `budget` bytes).

    base/token default to IMAGES_BASE_URL / IMAGES_UPLOAD_TOKEN from the environment;
    either missing raises ValueError (nothing is sent). `uploads_at_once` PUTs run in
    parallel (only to our own Worker: the stores are not contacted). Each outcome is
    saved at once, so an interrupted run continues where it stopped.
    Side effects: requests to the Worker; writes to `images`.
    """
    # Step 1: settings. Read now, not at import, so .env changes apply to the next run.
    base = (base or os.getenv("IMAGES_BASE_URL") or "").rstrip("/")
    token = token or os.getenv("IMAGES_UPLOAD_TOKEN") or ""
    if not base or not token:
        raise ValueError("set IMAGES_BASE_URL and IMAGES_UPLOAD_TOKEN in .env")
    session = session or requests.Session()

    # Step 2: what to upload, and how much is stored already (the free-storage budget).
    urls = pending_uploads(conn, limit)
    stored = cloud_bytes(conn, root)
    counts: dict[str, int] = defaultdict(int)
    done = 0
    lock = threading.Lock()  # one shared connection, counters and budget: one at a time

    def work(url: str) -> None:
        """Upload one photo's thumbnails (both sizes) and record the outcome."""
        nonlocal done, stored
        files = thumb_files(url, root)
        size = sum(len(b) for b in files.values()) if files else 0
        with lock:
            over = files is not None and stored + size > budget
            if files is not None and not over:
                stored += size  # reserved now, so parallel uploads can't pass the budget
        error: str | None = None
        if files is None:
            error = "missing"  # not saved: the next thumbs run may make them
        elif over:
            error = "over_budget"  # not saved: sent once the budget allows it
        else:
            for width, data in files.items():
                error = upload(session, base, token, url, width, data)
                if error:
                    break
        with lock:
            if error not in ("missing", "over_budget"):
                save_upload(conn, url, error)
            if error is not None and error not in ("missing", "over_budget"):
                stored -= size  # nothing (or not all) stored: the reservation is returned
            kind = "uploaded" if error is None else error.split()[0]
            known = ("uploaded", "missing", "over_budget", "refused")
            counts[kind if kind in known else "failed"] += 1  # network / 5xx: retried
            done += 1
            progress(done, len(urls))

    # Step 3: upload in parallel (small files, our own Worker).
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=uploads_at_once) as pool:
        list(pool.map(work, urls))
    log.info("push-images: %s in %.0f s, %.0f MB stored", dict(counts),
             time.monotonic() - started, stored / 1e6)  # fmt: skip
    return dict(counts)
