"""SQLite catalog: products, a full-text (FTS5) index, an LLM cache, and store statuses.

Tables:
  products      one row per product URL (the normalized schema in catalog/models.py)
  products_fts  FTS5 keyword index over name, brand, part numbers and specs; its rowid is
                the products rowid, and upsert() keeps the two in sync
  products_trigram  FTS5 trigram index over names: finds any 3+ character substring
                ("4060" inside "RTX4060Ti"), which word-based FTS can't; same rowids
  llm_cache     LLM extraction/classification results, so unchanged pages cost nothing
  store_status  last pipeline result per store (works / needs_fallback / blocked /
                unreachable); docs/stores.md is generated from it
  store_candidates  domains that might be stores we're missing: suggested on the web page
                or found by `higgs discover`; vetted and onboarded by scrapers/onboarding.py
  product_groups  which products are the same product across stores: written by
                catalog/grouping.regroup() (`higgs regroup`), read by the web page

Pipeline position: scrape -> [catalog] -> search -> agent. The pipeline writes here;
search (M2) and the agent (M3) read.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from higgs_agent.catalog.models import Product
from higgs_agent.config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    id                      TEXT PRIMARY KEY,      -- hash of the canonical URL
    url                     TEXT NOT NULL UNIQUE,  -- canonical URL: the upsert key
    store                   TEXT NOT NULL,
    name                    TEXT NOT NULL,
    brand                   TEXT,
    category                TEXT NOT NULL,
    subcategory             TEXT,
    price_gel               REAL,                  -- NULL = price unknown
    original_price_gel      REAL,
    in_stock                INTEGER,               -- 1 / 0 / NULL (unknown)
    part_numbers            TEXT NOT NULL DEFAULT '[]',  -- JSON list
    part_numbers_normalized TEXT NOT NULL DEFAULT '[]',  -- JSON list
    specs                   TEXT NOT NULL DEFAULT '{}',  -- JSON object
    description             TEXT,
    image_url               TEXT,
    source                  TEXT NOT NULL,         -- jsonld | llm | web
    scraped_at              TEXT NOT NULL,         -- ISO 8601, UTC
    group_key               TEXT NOT NULL DEFAULT '',
    condition               TEXT                   -- new / used / refurbished / open_box / NULL
);
CREATE INDEX IF NOT EXISTS idx_products_store ON products(store);
CREATE INDEX IF NOT EXISTS idx_products_category ON products(category);
CREATE INDEX IF NOT EXISTS idx_products_group ON products(group_key);

-- unicode61 splits text into words for any script (Georgian included);
-- remove_diacritics 2 makes accented and plain letters match.
CREATE VIRTUAL TABLE IF NOT EXISTS products_fts USING fts5(
    name, brand, part_numbers_normalized, specs,
    tokenize = 'unicode61 remove_diacritics 2'
);

-- The trigram tokenizer indexes every 3-character slice of the name, so a MATCH finds
-- substrings anywhere in a word, not just whole words or word prefixes.
CREATE VIRTUAL TABLE IF NOT EXISTS products_trigram USING fts5(
    name, tokenize = 'trigram'
);

CREATE TABLE IF NOT EXISTS llm_cache (
    key        TEXT PRIMARY KEY,  -- e.g. hash of URL + page content
    value      TEXT NOT NULL,     -- JSON result
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS store_candidates (
    domain     TEXT PRIMARY KEY,     -- bare domain, e.g. "newshop.ge"
    source     TEXT NOT NULL,        -- web-form | ddgs: "<query>"
    status     TEXT NOT NULL,        -- queued | passed | failed | approved | added
    reason     TEXT,                 -- why it failed, or what the checks found
    found_at   TEXT NOT NULL,
    checked_at TEXT
);

-- One row per product: the id of its cross-store group (catalog/grouping.py). Rebuilt
-- from scratch by `higgs regroup`; products scraped since then have no row yet.
CREATE TABLE IF NOT EXISTS product_groups (
    product_id TEXT PRIMARY KEY,
    group_id   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_product_groups_group ON product_groups(group_id);

CREATE TABLE IF NOT EXISTS store_status (
    domain          TEXT PRIMARY KEY,
    status          TEXT NOT NULL,  -- works | needs_fallback | blocked | unreachable
    discovery       TEXT,           -- sitemap | crawl | -
    product_count   INTEGER,
    jsonld_coverage REAL,           -- share of fetched product pages with usable JSON-LD
    notes           TEXT,
    checked_at      TEXT NOT NULL
);
"""

# Product fields stored as JSON text in SQLite (SQLite has no list/dict column types).
_JSON_FIELDS = ("part_numbers", "part_numbers_normalized", "specs")
_COLUMNS = (
    "id",
    "url",
    "store",
    "name",
    "brand",
    "category",
    "subcategory",
    "price_gel",
    "original_price_gel",
    "in_stock",
    "part_numbers",
    "part_numbers_normalized",
    "specs",
    "description",
    "image_url",
    "source",
    "scraped_at",
    "group_key",
    "condition",
)


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    """Open (and create if needed) the catalog database.

    `path=":memory:"` gives a throwaway database for tests. Several scrapers may write at
    the same time (threads, or separate `higgs scrape` processes, one per store), so:
      - timeout=30: a writer waits up to 30 s for another writer's lock instead of failing
        at once with "database is locked" (the default wait is 5 s);
      - WAL journal mode: readers (e.g. `higgs find`) don't block writers and vice versa.
    check_same_thread=False allows the connection to be created in one thread and used in
    another (tests and the CLI do this).
    """
    path = path or DB_PATH
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row  # rows behave like dicts: row["name"]
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode=WAL")  # stored in the file; harmless to repeat
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns that newer code expects to a catalog created by older code.

    CREATE TABLE IF NOT EXISTS leaves an existing table as it is, so a new column must be
    added with ALTER TABLE. Side effect: may alter the products table (and commits).
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(products)")}
    if "condition" not in columns:  # added 2026-11-23 (used / refurbished items)
        conn.execute("ALTER TABLE products ADD COLUMN condition TEXT")
        conn.commit()


def _now() -> str:
    """Current UTC time as ISO 8601 text, to the second."""
    return datetime.now(UTC).isoformat(timespec="seconds")


# ===== Products =====
def upsert(conn: sqlite3.Connection, products: list[Product]) -> int:
    """Insert products, or update the existing row with the same URL. Returns the count.

    Side effects: writes the products and products_fts tables and commits.
    """
    for p in products:
        # 1) The product row. ON CONFLICT(url) turns the insert into an update when the
        #    URL is already in the catalog (new price, stock, scraped_at, ...).
        values = p.model_dump()
        for key in _JSON_FIELDS:
            values[key] = json.dumps(values[key], ensure_ascii=False)
        values["in_stock"] = None if p.in_stock is None else int(p.in_stock)
        values["scraped_at"] = p.scraped_at.isoformat(timespec="seconds")
        updates = ", ".join(f"{c}=excluded.{c}" for c in _COLUMNS if c not in ("id", "url"))
        conn.execute(
            f"INSERT INTO products ({', '.join(_COLUMNS)}) "
            f"VALUES ({', '.join('?' * len(_COLUMNS))}) "
            f"ON CONFLICT(url) DO UPDATE SET {updates}",
            [values[c] for c in _COLUMNS],
        )
        # 2) The keyword index. FTS5 tables can't be upserted, so delete the old index
        #    row (same rowid as the product row) and insert a fresh one.
        rowid = conn.execute("SELECT rowid FROM products WHERE url = ?", (p.url,)).fetchone()[0]
        conn.execute("DELETE FROM products_fts WHERE rowid = ?", (rowid,))
        conn.execute(
            "INSERT INTO products_fts (rowid, name, brand, part_numbers_normalized, specs) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                rowid,
                p.name,
                p.brand or "",
                " ".join(p.part_numbers_normalized),
                "; ".join(f"{k}: {v}" for k, v in p.specs.items()),
            ),
        )
        # 3) The trigram index (names only), same delete-and-insert as above.
        conn.execute("DELETE FROM products_trigram WHERE rowid = ?", (rowid,))
        conn.execute("INSERT INTO products_trigram (rowid, name) VALUES (?, ?)", (rowid, p.name))
    conn.commit()
    return len(products)


def ensure_trigram_index(conn: sqlite3.Connection) -> int:
    """Add products missing from products_trigram (rows written before it existed).

    Returns how many were added. Side effects: writes products_trigram and commits.
    """
    cursor = conn.execute(
        "INSERT INTO products_trigram (rowid, name) SELECT rowid, name FROM products "
        "WHERE rowid NOT IN (SELECT rowid FROM products_trigram)"
    )
    conn.commit()
    return cursor.rowcount


def row_to_product(row: sqlite3.Row) -> Product:
    """Turn a products row back into a Product (JSON columns decoded)."""
    values = {key: row[key] for key in _COLUMNS}
    for key in _JSON_FIELDS:
        values[key] = json.loads(values[key])
    values["in_stock"] = None if values["in_stock"] is None else bool(values["in_stock"])
    return Product(**values)


def get_product(conn: sqlite3.Connection, url: str) -> Product | None:
    """The product with this canonical URL, or None."""
    row = conn.execute("SELECT * FROM products WHERE url = ?", (url,)).fetchone()
    return row_to_product(row) if row else None


def count_products(conn: sqlite3.Connection, store: str | None = None) -> int:
    """Number of searchable products (out_of_scope ones not counted), per store or in total."""
    sql = "SELECT COUNT(*) FROM products WHERE category != 'out_of_scope'"
    if store:
        return conn.execute(sql + " AND store = ?", (store,)).fetchone()[0]
    return conn.execute(sql).fetchone()[0]


# ===== LLM cache =====
def cache_get(conn: sqlite3.Connection, key: str) -> str | None:
    """Cached LLM result (JSON text) for `key`, or None."""
    row = conn.execute("SELECT value FROM llm_cache WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def cache_put(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Store an LLM result (JSON text) under `key`, replacing an older one. Commits."""
    conn.execute(
        "INSERT OR REPLACE INTO llm_cache (key, value, created_at) VALUES (?, ?, ?)",
        (key, value, _now()),
    )
    conn.commit()


# ===== Store statuses =====
@dataclass
class StoreStatus:
    """The pipeline's result for one store; one row of the docs/stores.md table."""

    domain: str
    status: str  # works | needs_fallback | blocked | unreachable
    discovery: str = "-"  # sitemap | crawl | -
    product_count: int = 0
    jsonld_coverage: float | None = None  # 0.0-1.0; None when no page was fetched
    notes: str = ""
    checked_at: str = ""


def save_store_status(conn: sqlite3.Connection, s: StoreStatus) -> None:
    """Record a store's latest pipeline result (replaces the previous one). Commits."""
    conn.execute(
        "INSERT OR REPLACE INTO store_status VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            s.domain,
            s.status,
            s.discovery,
            s.product_count,
            s.jsonld_coverage,
            s.notes,
            s.checked_at or _now(),
        ),
    )
    conn.commit()


def load_store_statuses(conn: sqlite3.Connection) -> dict[str, StoreStatus]:
    """All recorded store results, keyed by domain."""
    rows = conn.execute("SELECT * FROM store_status").fetchall()
    return {row["domain"]: StoreStatus(**dict(row)) for row in rows}


# ===== Store candidates (the discovery queue) =====
@dataclass
class StoreCandidate:
    """A domain waiting to be vetted, or the outcome of vetting it."""

    domain: str
    source: str
    status: str
    reason: str | None
    found_at: str
    checked_at: str | None


def add_candidate(conn: sqlite3.Connection, domain: str, source: str) -> bool:
    """Queue a domain for vetting. Returns False if it is already in the queue (any status).

    Side effect: inserts into store_candidates and commits.
    """
    cursor = conn.execute(
        "INSERT OR IGNORE INTO store_candidates (domain, source, status, found_at) "
        "VALUES (?, ?, 'queued', ?)",
        (domain, source, _now()),
    )
    conn.commit()
    return cursor.rowcount == 1


def candidates_since(conn: sqlite3.Connection, source: str, since: datetime) -> int:
    """How many candidates `source` queued at or after `since` (the page's daily cap on
    store suggestions counts "web-form" ones since midnight UTC)."""
    row = conn.execute(
        "SELECT COUNT(*) FROM store_candidates WHERE source = ? AND found_at >= ?",
        (source, since.isoformat(timespec="seconds")),
    ).fetchone()
    return row[0]


# ===== Approved stores (the only hosts the public site fetches) =====
def approved_domains(conn: sqlite3.Connection | None = None) -> set[str]:
    """The stores the site may fetch pages from (security review, 2026-11-26): the
    enabled stores in config/stores.yaml, plus Scout's approved stores (table `stores`,
    when Scout's tables exist), minus any marked blocked by a scraper run."""
    from higgs_agent.config import load_stores  # here: config imports nothing from db

    domains = {s.domain for s in load_stores() if s.enabled}
    if conn is not None:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "stores" in tables:
            domains |= {
                r[0] for r in conn.execute("SELECT domain FROM stores WHERE status = 'approved'")
            }
        domains -= {d for d, s in load_store_statuses(conn).items() if s.status == "blocked"}
    return domains


def host_approved(host: str, domains: set[str]) -> bool:
    """Whether a host belongs to an approved store: the domain itself or a subdomain of
    it ("www.pcshop.ge", "shop.pcshop.ge"), never a look-alike ("evilpcshop.ge")."""
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


_APPROVED_TTL_S = 600  # approved_host re-reads the approved stores every 10 minutes
_approved_cache: list = [0.0, set()]  # [when read (time.monotonic), the domains]


def approved_host(host: str) -> bool:
    """host_approved against the catalog's approved stores (data/catalog.db), re-read
    every _APPROVED_TTL_S seconds: the allowed_hosts check of the site's HTTP clients
    (live price checks, check_price, web search)."""
    if time.monotonic() - _approved_cache[0] > _APPROVED_TTL_S:
        conn = connect()
        try:
            _approved_cache[1] = approved_domains(conn)
        finally:
            conn.close()
        _approved_cache[0] = time.monotonic()
    return host_approved(host, _approved_cache[1])


def reset_approved_cache() -> None:
    """Make approved_host read the approved stores again on its next call (a store was
    just added by a suggestion)."""
    _approved_cache[0] = 0.0


def load_candidates(conn: sqlite3.Connection, status: str | None = None) -> list[StoreCandidate]:
    """Candidates, oldest first; only those with `status` when given."""
    sql = "SELECT * FROM store_candidates" + (" WHERE status = ?" if status else "")
    rows = conn.execute(sql + " ORDER BY found_at", (status,) if status else ()).fetchall()
    return [StoreCandidate(**dict(row)) for row in rows]


def update_candidate(
    conn: sqlite3.Connection, domain: str, status: str, reason: str | None = None
) -> None:
    """Record a vetting outcome for a candidate. Side effect: updates the row and commits."""
    conn.execute(
        "UPDATE store_candidates SET status = ?, reason = ?, checked_at = ? WHERE domain = ?",
        (status, reason, _now(), domain),
    )
    conn.commit()
