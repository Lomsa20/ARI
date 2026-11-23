"""Product images: local WebP thumbnails of each listing's photo.

The scraper stores each listing's original image URL (`image_url`: the JSON-LD image, else
og:image, else the store's image selector). This module downloads those images and keeps
two WebP thumbnails per image in data/thumbs/ (160 px for the result cards, 320 px for
sharp screens), so the page shows pictures without calling the stores and works offline.

  - Politeness: the scraper's PoliteClient (robots.txt, ~1 request/s per host, our User-
    Agent); hosts are fetched in parallel, each at its own pace.
  - Resumable: every image's outcome is saved at once in the `images` table, so an
    interrupted run continues where it stopped. Failed downloads are tried again on the
    next runs, up to MAX_TRIES.
  - Placeholders: an image URL, or a file (same SHA-1), shared by more than
    PLACEHOLDER_LIMIT products is a "no photo" picture or a logo: treated as no image.
  - Grouped products show the largest image among their stores (best_images()).

Run by `higgs thumbs` (the nightly job, after the scrape; first time: the backfill).

Pipeline position: scrape -> [catalog] -> search -> user interface (the cards' pictures).
"""

from __future__ import annotations

import hashlib
import io
import logging
import sqlite3
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import requests
from PIL import Image, UnidentifiedImageError

from higgs_agent.config import DATA_DIR
from higgs_agent.scrapers.http import BlockedError, PoliteClient, UnreachableError, host_of

log = logging.getLogger(__name__)

THUMBS_DIR = DATA_DIR / "thumbs"  # data/thumbs/<2 hex>/<16 hex>-160.webp and -320.webp
SIZES = (160, 320)  # px, the longer side; the card shows 160, sharp screens 320
PLACEHOLDER_LIMIT = 20  # an image (URL or file) on more products than this is a placeholder
MAX_TRIES = 3  # failed downloads are retried on later runs, at most this many times in all
MAX_BYTES = 8_000_000  # bigger downloads are not product photos we need
WEBP_QUALITY = 80  # good enough for 320 px; ~5-15 KB per thumbnail

SCHEMA = """
CREATE TABLE IF NOT EXISTS images (
    url        TEXT PRIMARY KEY,   -- the original image URL (products.image_url)
    status     TEXT NOT NULL,      -- ok / failed / placeholder
    sha1       TEXT,               -- of the downloaded file (finds shared placeholder files)
    width      INTEGER,            -- of the original, in px (the largest wins in a group)
    height     INTEGER,
    bytes      INTEGER,            -- size of both thumbnails on disk
    tries      INTEGER NOT NULL DEFAULT 0,
    error      TEXT,
    fetched_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_images_sha1 ON images(sha1);
-- Products are joined to their images by URL: without this index the placeholder check
-- compared every product with every image (44 minutes on the first backfill, 2026-11-24).
CREATE INDEX IF NOT EXISTS idx_products_image_url ON products(image_url);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the images table if needed. Side effect: may write the database."""
    conn.executescript(SCHEMA)


def image_key(url: str) -> str:
    """The file name stem for an image URL: 16 hex characters of its SHA-1."""
    return hashlib.sha1(url.encode()).hexdigest()[:16]


def thumb_path(url: str, size: int, root: Path = THUMBS_DIR) -> Path:
    """Where the `size` px thumbnail of an image URL lives (two-letter subfolders keep
    any one folder small)."""
    key = image_key(url)
    return root / key[:2] / f"{key}-{size}.webp"


def thumb_url(url: str, size: int) -> str:
    """The thumbnail's path as the web page requests it (served from /thumbs)."""
    key = image_key(url)
    return f"/thumbs/{key[:2]}/{key}-{size}.webp"


# ===== Which images to fetch =====
def placeholder_urls(conn: sqlite3.Connection) -> set[str]:
    """Image URLs shared by more than PLACEHOLDER_LIMIT products. Read-only."""
    rows = conn.execute(
        "SELECT image_url FROM products WHERE image_url IS NOT NULL AND image_url != '' "
        "GROUP BY image_url HAVING COUNT(*) > ?",
        (PLACEHOLDER_LIMIT,),
    ).fetchall()
    return {r[0] for r in rows}


def pending(conn: sqlite3.Connection, limit: int | None = None) -> list[str]:
    """Image URLs of searchable products that still need thumbnails: never tried, or
    failed fewer than MAX_TRIES times. Placeholder URLs are skipped. Read-only."""
    ensure_schema(conn)
    rows = conn.execute(
        """SELECT DISTINCT p.image_url FROM products p
           LEFT JOIN images i ON i.url = p.image_url
           WHERE p.image_url IS NOT NULL AND p.image_url != ''
             AND p.category != 'out_of_scope'
             AND (i.url IS NULL OR (i.status = 'failed' AND i.tries < ?))""",
        (MAX_TRIES,),
    ).fetchall()
    skip = placeholder_urls(conn)
    urls = [r[0] for r in rows if r[0] not in skip and r[0].startswith(("http://", "https://"))]
    return urls[:limit] if limit else urls


# ===== Download and resize =====
@dataclass
class Outcome:
    """What happened to one image."""

    url: str
    status: str  # ok / failed
    sha1: str | None = None
    width: int | None = None
    height: int | None = None
    bytes: int = 0
    error: str | None = None


def make_thumbnails(data: bytes, url: str, root: Path = THUMBS_DIR) -> Outcome:
    """Resize downloaded image bytes into the SIZES WebP thumbnails (aspect kept).

    Transparent images keep their transparency (the page puts a light tile behind them).
    Returns the Outcome; an unreadable file is "failed". Side effect: writes files.
    """
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            width, height = image.size
            mode = "RGBA" if image.mode in ("RGBA", "LA", "P") else "RGB"
            image = image.convert(mode)
            total = 0
            for size in SIZES:
                copy = image.copy()
                copy.thumbnail((size, size))  # shrinks only; keeps the aspect ratio
                path = thumb_path(url, size, root)
                path.parent.mkdir(parents=True, exist_ok=True)
                copy.save(path, "WEBP", quality=WEBP_QUALITY, method=4)
                total += path.stat().st_size
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as e:
        return Outcome(url, "failed", error=f"not an image: {str(e)[:80]}")
    return Outcome(url, "ok", hashlib.sha1(data).hexdigest(), width, height, total)


def download(client: PoliteClient, url: str, root: Path = THUMBS_DIR) -> Outcome:
    """Fetch one image politely and make its thumbnails under `root`. Never raises."""
    try:
        if not client.allowed(url):
            return Outcome(url, "failed", error="robots.txt disallows it")
        response = client._request(url)  # rate-limited GET with retries (scrapers/http.py)
        response.raise_for_status()
    except (requests.RequestException, BlockedError, UnreachableError) as e:
        return Outcome(url, "failed", error=str(e)[:120])
    if len(response.content) > MAX_BYTES:
        return Outcome(url, "failed", error=f"too large ({len(response.content)} bytes)")
    return make_thumbnails(response.content, url, root)


def save(conn: sqlite3.Connection, outcome: Outcome) -> None:
    """Record one image's outcome (tries counted). Side effect: writes and commits."""
    conn.execute(
        """INSERT INTO images (url, status, sha1, width, height, bytes, tries, error, fetched_at)
           VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
           ON CONFLICT(url) DO UPDATE SET status = excluded.status, sha1 = excluded.sha1,
               width = excluded.width, height = excluded.height, bytes = excluded.bytes,
               tries = images.tries + 1, error = excluded.error, fetched_at = excluded.fetched_at""",
        (outcome.url, outcome.status, outcome.sha1, outcome.width, outcome.height,
         outcome.bytes, outcome.error, datetime.now(UTC).isoformat(timespec="seconds")),
    )  # fmt: skip
    conn.commit()


def fetch_thumbnails(
    conn: sqlite3.Connection,
    *,
    limit: int | None = None,
    hosts_at_once: int = 8,
    client_factory: Callable[[], PoliteClient] = lambda: PoliteClient(max_retries=2, timeout=15),
    progress: Callable[[int, int], None] = lambda done, total: None,
    root: Path = THUMBS_DIR,
) -> dict[str, int]:
    """Download every pending image and make its thumbnails; then mark placeholders.

    One worker per image host (each with its own PoliteClient, so ~1 request/s per host),
    up to `hosts_at_once` hosts in parallel. Each result is saved at once (resumable).
    progress(done, total) is called after each image. Returns counts by status.
    Side effects: network requests, files in data/thumbs/, writes to `images`.
    """
    urls = pending(conn, limit)
    by_host: dict[str, list[str]] = defaultdict(list)
    for url in urls:
        by_host[host_of(url)].append(url)
    counts: dict[str, int] = defaultdict(int)
    done = 0
    lock = threading.Lock()  # one shared connection and counters: one writer at a time

    def work(host_urls: list[str]) -> None:
        """Fetch one host's images in order, at that host's polite pace."""
        nonlocal done
        client = client_factory()
        for url in host_urls:
            outcome = download(client, url, root)  # the slow part runs without the lock
            with lock:
                save(conn, outcome)
                counts[outcome.status] += 1
                done += 1
                progress(done, len(urls))

    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=hosts_at_once) as pool:
        list(pool.map(work, by_host.values()))
    counts["placeholder"] = mark_placeholder_files(conn)
    log.info("thumbnails: %s in %.0f s", dict(counts), time.monotonic() - started)
    return dict(counts)


def mark_placeholder_files(conn: sqlite3.Connection) -> int:
    """Images whose file (SHA-1) appears on more than PLACEHOLDER_LIMIT products under
    different URLs: a store's "no photo" picture. Marked "placeholder" (no image shown).
    Returns how many image URLs were marked. Side effect: writes and commits."""
    ensure_schema(conn)  # the products.image_url index makes this join fast
    rows = conn.execute(
        """SELECT i.sha1 FROM images i JOIN products p ON p.image_url = i.url
           WHERE i.status = 'ok' AND i.sha1 IS NOT NULL
           GROUP BY i.sha1 HAVING COUNT(*) > ?""",
        (PLACEHOLDER_LIMIT,),
    ).fetchall()
    marked = 0
    for (sha1,) in rows:
        marked += conn.execute(
            "UPDATE images SET status = 'placeholder' WHERE sha1 = ?", (sha1,)
        ).rowcount
    conn.commit()
    return marked


# ===== For the web page =====
def best_images(conn: sqlite3.Connection, groups: list[list[str]]) -> list[str | None]:
    """For each group of image URLs (one card's offers), the URL of its largest
    thumbnailed image (by original pixel area), or None. Read-only."""
    ensure_schema(conn)
    urls = sorted({u for group in groups for u in group if u})
    area: dict[str, int] = {}
    for start in range(0, len(urls), 500):  # SQLite limits the number of "?" per query
        chunk = urls[start : start + 500]
        for url, width, height in conn.execute(
            f"SELECT url, width, height FROM images WHERE status = 'ok' AND url IN "
            f"({','.join('?' * len(chunk))})",
            chunk,
        ):
            area[url] = (width or 0) * (height or 0)
    return [
        max((u for u in group if u in area), key=lambda u: area[u], default=None)
        for group in groups
    ]


def image_stats(conn: sqlite3.Connection) -> dict[str, int]:
    """Counts for the report: images by status, products with a picture, bytes on disk."""
    ensure_schema(conn)
    stats = dict(conn.execute("SELECT status, COUNT(*) FROM images GROUP BY status").fetchall())
    stats["bytes"] = conn.execute("SELECT COALESCE(SUM(bytes), 0) FROM images").fetchone()[0]
    stats["products_with_image"] = conn.execute(
        "SELECT COUNT(*) FROM products p JOIN images i ON i.url = p.image_url "
        "WHERE i.status = 'ok' AND p.category != 'out_of_scope'"
    ).fetchone()[0]
    stats["products"] = conn.execute(
        "SELECT COUNT(*) FROM products WHERE category != 'out_of_scope'"
    ).fetchone()[0]
    return stats
