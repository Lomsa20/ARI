"""Store coverage audit: products in our catalog vs. product pages on each store's site.

For every store in config/stores.yaml, one row: how many products we have (all, in our
tech categories, and GPUs), and how many product pages the store's own sitemaps list
(read with the scraper's discover(), the same exclusions as a real run, but no crawling:
an audit shouldn't fetch thousands of pages). GPUs on the site are estimated from the
product URLs ("rtx-5060", "radeon", "ვიდეო-ბარათი"), leaving out laptops and PCs that
name a GPU. Disabled stores show their known status and no site numbers.

`higgs audit` writes the table into docs/audit.md between its markers; the "before"
snapshot and findings above the markers are hand-written.

Pipeline position: [scrape] -> catalog -> search -> agent (how much of the market we see).
"""

from __future__ import annotations

import logging
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from higgs_agent.config import RAW_DIR, ROOT, StoreConfig, load_stores
from higgs_agent.reports import replace_generated
from higgs_agent.scrapers.discover import discover
from higgs_agent.scrapers.http import PoliteClient
from higgs_agent.scrapers.jsonld import looks_like_product_page

log = logging.getLogger(__name__)

AUDIT_REPORT = ROOT / "docs" / "audit.md"
TABLE_START, TABLE_END = "<!-- audit-table:start -->", "<!-- audit-table:end -->"

# A GPU product URL: GPU words in the slug, but not a laptop or PC that names its GPU.
_GPU_URL = re.compile(
    r"rtx|gtx|geforce|radeon|(?<![a-z])rx-?\d{3,4}|video-?card|graphics-?card|ვიდეო-?ბარათ",
    re.IGNORECASE,
)
_NOT_A_GPU_URL = re.compile(
    r"laptop|notebook|ლეპტოპ|ნოუთბუქ|desktop|computer|კომპიუტერ|gaming-pc|\bpc\b|monitor",
    re.IGNORECASE,
)


@dataclass
class AuditRow:
    """One store's coverage numbers."""

    domain: str
    status: str  # works / needs_fallback / blocked / unreachable / disabled ... (store_status)
    catalog: int  # products in our catalog
    in_scope: int  # of those, in a tech category (not out_of_scope)
    gpus: int  # of those, filed as GPUs
    site: int | None  # product URLs the store's sitemaps list (None: not read)
    site_gpus: int | None  # of those, URLs that look like a GPU
    note: str = ""

    @property
    def coverage(self) -> str:
        """Catalog products as a share of the site's product URLs ("-" if unknown)."""
        return f"{self.catalog / self.site:.0%}" if self.site else "-"


def is_gpu_url(url: str) -> bool:
    """True if a product URL looks like a graphics card (not a laptop/PC naming one)."""
    return bool(_GPU_URL.search(url)) and not _NOT_A_GPU_URL.search(url)


def catalog_counts(conn: sqlite3.Connection) -> dict[str, tuple[int, int, int]]:
    """Store -> (products, in tech categories, GPUs) from the catalog. Read-only."""
    rows = conn.execute(
        """SELECT store, COUNT(*), SUM(category != 'out_of_scope'),
                  SUM(category = 'pc_components' AND subcategory = 'gpu')
           FROM products GROUP BY store"""
    ).fetchall()
    return {r[0]: (r[1], r[2] or 0, r[3] or 0) for r in rows}


def site_count(store: StoreConfig) -> tuple[int | None, int | None, str]:
    """(product URLs, GPU-like URLs, note) from the store's sitemaps.

    Never raises: a failure is the note. Side effects: sitemap requests at the polite
    rate (sitemaps are always fetched fresh).
    """
    client = PoliteClient(delay_s=store.delay, cache_dir=RAW_DIR, max_retries=2)
    try:
        found = discover(client, store, is_product_page=looks_like_product_page, crawl_budget=0)
    except Exception as e:  # noqa: BLE001 - one store's failure is a note in its row
        return None, None, f"sitemaps not read: {str(e)[:80]}"
    if found.method != "sitemap":
        return None, None, "no usable sitemap"
    return len(found.urls), sum(is_gpu_url(u) for u in found.urls), ""


def audit(
    conn: sqlite3.Connection, stores: list[StoreConfig] | None = None, *, network: bool = True
) -> list[AuditRow]:
    """One AuditRow per store, in config order.

    network=False skips the sitemaps (catalog numbers only; tests use it). Stores are
    read in parallel: each has its own host and rate limit.
    """
    stores = stores if stores is not None else load_stores()
    counts = catalog_counts(conn)
    status = dict(conn.execute("SELECT domain, status FROM store_status").fetchall())

    def row(store: StoreConfig) -> AuditRow:
        """Catalog numbers plus (enabled stores only) the site's."""
        catalog, in_scope, gpus = counts.get(store.domain, (0, 0, 0))
        state = status.get(store.domain) or (
            store.status if not store.enabled else "not scraped yet"
        )
        if not store.enabled:
            return AuditRow(
                store.domain,
                f"{state} (disabled)",
                catalog,
                in_scope,
                gpus,
                None,
                None,
                store.notes or "",
            )
        site, site_gpus, note = site_count(store) if network else (None, None, "")
        if store.mixed and site:
            note = (
                note + "; " if note else ""
            ) + "general store: the site count includes non-tech departments"
        return AuditRow(store.domain, state, catalog, in_scope, gpus, site, site_gpus, note)

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(row, stores))


def audit_table(rows: list[AuditRow]) -> str:
    """The rows as a markdown table, with a totals row."""

    def num(value: int | None) -> str:
        """A count with thousands separators, or "-"."""
        return "-" if value is None else f"{value:,}"

    lines = [
        "| Store | Status | Catalog | In tech categories | GPUs | Site product pages | Site GPU pages (est.) | Catalog / site | Notes |",
        "|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r.domain} | {r.status} | {num(r.catalog)} | {num(r.in_scope)} | {num(r.gpus)} | "
            f"{num(r.site)} | {num(r.site_gpus)} | {r.coverage} | {r.note} |"
        )
    site_rows = [r for r in rows if r.site]
    lines.append(
        f"| **Total** | | **{sum(r.catalog for r in rows):,}** | **{sum(r.in_scope for r in rows):,}** | "
        f"**{sum(r.gpus for r in rows):,}** | **{sum(r.site for r in site_rows):,}** | "
        f"**{sum(r.site_gpus or 0 for r in site_rows):,}** | | |"
    )
    return "\n".join(lines)


def write_audit(conn: sqlite3.Connection, path: Path = AUDIT_REPORT) -> list[AuditRow]:
    """Run the audit and write its table into docs/audit.md (creating the file if needed).

    Side effects: sitemap requests; writes `path`. Returns the rows.
    """
    rows = audit(conn)
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    table = f"Generated by `higgs audit` on {stamp}.\n\n{audit_table(rows)}"
    replace_generated(path, TABLE_START, TABLE_END, table, "Store coverage audit")
    return rows
