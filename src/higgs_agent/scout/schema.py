"""Scout's tables, and the link between the existing catalog and them (build step 1).

docs/scout-spec.md "Data model", mapped onto the existing schema (catalog/db.py):

  stores       every store Scout knows, including rejected ones, so it never re-checks
               them: status candidate / review / approved / rejected / broken
  recipes      how to read each store (JSON); a new version on every re-learn
  scout_runs   one row per step run (discover, qualify, learn, ingest, refresh)
  products     existing table, new columns:
                 store_id          -> stores.id
                 origin            seed / scout / agent: who added the product (the spec
                                   calls it `source`, but products.source already says HOW
                                   a product was read: jsonld / html / llm / web)
                 first_seen, last_seen, price_checked_at
                 missing_runs      refreshes in a row the product was missing from (3 ->
                                   in_stock = false; nothing is ever deleted)
               url stays unique across the whole catalog (stricter than "per store").

link() fills `stores` from what the project already has: the stores in
config/stores.yaml (the seed stores the nightly scrape reads) and the discovery queue
(store_candidates, `higgs discover`). Then every product gets its store_id, and seed
products their first/last-seen times from scraped_at. It only adds and fills empty
values, so running it again changes nothing.

Run by `higgs scout init`, and at the start of every Scout command. Not by db.connect():
the nightly scrape and the web page work without these tables.

Pipeline position: [scout] -> catalog.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime

from higgs_agent.catalog import db
from higgs_agent.config import StoreConfig, load_stores

# Statuses of a store in Scout's pipeline (docs/scout-spec.md "Pipeline").
STATUSES = ("candidate", "review", "approved", "rejected", "broken")

# The discovery queue's statuses (catalog/db.py store_candidates) in Scout's terms:
# queued -> not checked yet; passed -> checked, waiting for approval; failed -> rejected
# (its reason kept); approved / added -> approved (added ones are in stores.yaml too).
CANDIDATE_STATUS = {
    "queued": "candidate",
    "passed": "review",
    "failed": "rejected",
    "approved": "approved",
    "added": "approved",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS stores (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    domain         TEXT NOT NULL UNIQUE,  -- bare domain, e.g. "pcshop.ge"
    name           TEXT,                  -- shown name (the domain until Qualify finds one)
    status         TEXT NOT NULL,         -- candidate | review | approved | rejected | broken
    qualify_score  REAL,                  -- 0-1 from Qualify's model call
    qualify_reason TEXT,                  -- one line: Qualify's reason, or why it was rejected
    found_via      TEXT,                  -- "seed" (config/stores.yaml), a search query, "chat", "web-form"
    created_at     TEXT NOT NULL,         -- ISO 8601, UTC
    updated_at     TEXT
);

CREATE TABLE IF NOT EXISTS recipes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    store_id     INTEGER NOT NULL REFERENCES stores(id),
    version      INTEGER NOT NULL,     -- 1, 2, ...: a new version on every re-learn
    recipe       TEXT NOT NULL,        -- JSON (docs/scout-spec.md "Recipes")
    success_rate REAL,                 -- share of pages the recipe read in its last run
    learned_at   TEXT NOT NULL,
    last_ok_at   TEXT,                 -- the last run that met the 80% success rate
    UNIQUE (store_id, version)
);

CREATE TABLE IF NOT EXISTS scout_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    step        TEXT NOT NULL,         -- discover | qualify | learn | ingest | refresh
    store_id    INTEGER REFERENCES stores(id),  -- NULL for discovery (no store yet)
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    found       INTEGER NOT NULL DEFAULT 0,  -- URLs, domains or products found
    added       INTEGER NOT NULL DEFAULT 0,
    updated     INTEGER NOT NULL DEFAULT 0,
    errors      INTEGER NOT NULL DEFAULT 0,
    model_calls INTEGER NOT NULL DEFAULT 0,  -- the spec's check: never one per product
    notes       TEXT
);
"""

# New products columns: (name, SQL type and default). ALTER TABLE ADD COLUMN can't add
# a UNIQUE or REFERENCES constraint to an existing table, so store_id is a plain integer
# (link() keeps it right) with an index.
PRODUCT_COLUMNS = (
    ("store_id", "INTEGER"),
    ("origin", "TEXT NOT NULL DEFAULT 'seed'"),  # every existing product is a seed product
    ("first_seen", "TEXT"),
    ("last_seen", "TEXT"),
    ("price_checked_at", "TEXT"),
    ("missing_runs", "INTEGER NOT NULL DEFAULT 0"),
)


def _now() -> str:
    """Current UTC time as ISO 8601 text, to the second."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def ensure_schema(conn: sqlite3.Connection) -> list[str]:
    """Create Scout's tables and add the new products columns where missing. Returns the
    columns it added (empty when already there). Side effect: alters the database."""
    conn.executescript(SCHEMA)
    existing = {row[1] for row in conn.execute("PRAGMA table_info(products)")}
    added = []
    for name, sql_type in PRODUCT_COLUMNS:
        if name not in existing:
            # SQLite adds a column without rewriting the table: instant even for 40k rows.
            conn.execute(f"ALTER TABLE products ADD COLUMN {name} {sql_type}")
            added.append(name)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_products_store_id ON products(store_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_products_origin ON products(origin)")
    conn.commit()
    return added


@dataclass
class LinkReport:
    """What link() did, and the state after it."""

    columns_added: list[str] = field(default_factory=list)
    stores_added: int = 0
    products_linked: int = 0  # products that got their store_id now
    seen_filled: int = 0  # products that got first/last-seen times now
    stores_by_status: dict[str, int] = field(default_factory=dict)
    products_by_origin: dict[str, int] = field(default_factory=dict)
    unlinked: int = 0  # products still without a store (should be 0)


def _add_store(
    conn: sqlite3.Connection, domain: str, status: str, reason: str | None, found_via: str,
    created_at: str,
) -> bool:  # fmt: skip
    """Insert a store unless its domain is already there (the first source wins).
    Returns True when it was added. Side effect: writes (no commit)."""
    cursor = conn.execute(
        "INSERT OR IGNORE INTO stores (domain, name, status, qualify_reason, found_via, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (domain, domain, status, reason or None, found_via, created_at),
    )
    return cursor.rowcount == 1


def seed_status(store: StoreConfig, products: int, scrape_notes: str | None) -> tuple[str, str]:
    """A config/stores.yaml entry as Scout sees it:
    - enabled, with products in the catalog: approved (the nightly scrape reads it);
    - enabled, but no product read (a JavaScript-only site, an expired certificate):
      broken, with the last scrape's notes, so Scout learns it again;
    - disabled: rejected, with its known status and notes as the reason ("blocked:
      Cloudflare challenge"), so Scout never re-checks it."""
    if store.enabled:
        if products == 0:
            return "broken", scrape_notes or store.notes or "no products read yet"
        return "approved", store.notes
    reason = ": ".join(part for part in (store.status, store.notes) if part)
    return "rejected", reason or "disabled in config/stores.yaml"


def link(conn: sqlite3.Connection, stores: list[StoreConfig] | None = None) -> LinkReport:
    """Build step 1 (module docstring): the schema, the stores the project knows, and
    every product linked to its store. Idempotent. Side effects: writes and commits."""
    report = LinkReport(columns_added=ensure_schema(conn))
    now = _now()

    # 1) The seed stores (config/stores.yaml), then the discovery queue, then any store
    #    that only appears in the products table (e.g. removed from the config since).
    counts = dict(conn.execute("SELECT store, COUNT(*) FROM products GROUP BY store").fetchall())
    notes = {s.domain: s.notes for s in db.load_store_statuses(conn).values()}
    for store in stores if stores is not None else load_stores():
        status, reason = seed_status(store, counts.get(store.domain, 0), notes.get(store.domain))
        report.stores_added += _add_store(conn, store.domain, status, reason, "seed", now)
    for c in db.load_candidates(conn):
        status = CANDIDATE_STATUS.get(c.status, "candidate")
        report.stores_added += _add_store(conn, c.domain, status, c.reason, c.source, c.found_at)
    for (domain,) in conn.execute(
        "SELECT DISTINCT store FROM products WHERE store NOT IN (SELECT domain FROM stores)"
    ).fetchall():
        report.stores_added += _add_store(
            conn, domain, "approved", "products in the catalog", "seed", now
        )

    # 2) Every product gets its store's id (only empty ones are filled).
    cursor = conn.execute(
        "UPDATE products SET store_id = (SELECT id FROM stores WHERE stores.domain = products.store) "
        "WHERE store_id IS NULL"
    )
    report.products_linked = cursor.rowcount
    # 3) Seen times: the catalog only knows when each product was last read (scraped_at),
    #    so that starts first_seen, last_seen and price_checked_at.
    cursor = conn.execute(
        "UPDATE products SET first_seen = COALESCE(first_seen, scraped_at), "
        "last_seen = COALESCE(last_seen, scraped_at), "
        "price_checked_at = COALESCE(price_checked_at, scraped_at) "
        "WHERE first_seen IS NULL OR last_seen IS NULL OR price_checked_at IS NULL"
    )
    report.seen_filled = cursor.rowcount
    conn.commit()

    # 4) The state after it, for the report.
    report.stores_by_status = dict(
        conn.execute(
            "SELECT status, COUNT(*) FROM stores GROUP BY status ORDER BY status"
        ).fetchall()
    )
    report.products_by_origin = dict(
        conn.execute("SELECT origin, COUNT(*) FROM products GROUP BY origin").fetchall()
    )
    report.unlinked = conn.execute(
        "SELECT COUNT(*) FROM products WHERE store_id IS NULL"
    ).fetchone()[0]
    return report
