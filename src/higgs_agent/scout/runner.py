"""Ingest and refresh: plain code follows a store's recipe (docs/scout-spec.md steps 4-5).

No model call here, ever (scout_runs.model_calls stays 0): the recipe already says how to
read the store. One run:

  1. access:    robots.txt and the home page (a bot challenge or a robots.txt that forbids
                the site stops the run; scrapers/pipeline.check_access)
  2. URLs:      the recipe's sitemaps / URL pattern / start pages (scrapers/discover.py)
  3. each page: fetch at Scout's pace (2 s per request, or the site's longer
                Crawl-delay; robots.txt checked for every URL; pages cached 6 hours),
                read with the recipe (JSON-LD, then its CSS selectors), categorize
                (catalog/categories.py rules: breadcrumb, name, URL) and normalize
                (catalog/normalize.build_product)
  4. validate:  the spec's rules: a name, a price above 0 and below 100,000 ₾, in GEL, a
                URL on the store's own domain, an absolute image URL; others are skipped
                and counted by reason
  5. save:      db.upsert, then Scout's columns: origin "scout" for products it added (a
                product the nightly scrape added stays "seed"), store_id, last_seen,
                price_checked_at, missing_runs 0
  6. refresh only, a full run that worked: products of this store missing from the
                store's URL list get missing_runs + 1; at 3 they become in_stock = false.
                Nothing is deleted.
  7. health:    success rate = valid products / pages fetched; below 80% the store becomes
                "broken" (it goes back to Learn); the recipe's success rate is recorded
  8. log:       one scout_runs row (found, added, updated, errors, model_calls = 0)

Pipeline position: [scout: ingest / refresh] -> catalog.
"""

from __future__ import annotations

import logging
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlsplit

import requests

from higgs_agent.catalog import db
from higgs_agent.catalog.categories import map_category
from higgs_agent.catalog.models import Product, ProductDraft
from higgs_agent.catalog.normalize import build_product, canonical_url, normalize_currency
from higgs_agent.config import RAW_DIR
from higgs_agent.scout.recipe import SCOUT_DELAY_S, Recipe, latest_recipe
from higgs_agent.scout.schema import ensure_schema
from higgs_agent.scrapers.discover import discover
from higgs_agent.scrapers.http import (
    BlockedError,
    PoliteClient,
    RobotsDisallowed,
    UnreachableError,
    host_of,
)
from higgs_agent.scrapers.jsonld import looks_like_product_page
from higgs_agent.scrapers.pipeline import check_access
from higgs_agent.scrapers.selectors import extract_product

log = logging.getLogger(__name__)

CACHE_HOURS = 6  # the spec: re-runs and retries within 6 hours don't fetch again
MIN_SUCCESS = 0.8  # below this share of readable pages the recipe counts as broken
MISSING_RUNS_OUT = 3  # missing from this many full refreshes in a row -> out of stock
MAX_PRICE = 100_000  # GEL; above is a parsing error (a phone number, a part code)
SAVE_BATCH = 25  # products per database write


@dataclass
class RunReport:
    """What one ingest or refresh run did."""

    step: str  # ingest | refresh
    store: str
    recipe_version: int
    found: int = 0  # product URLs the recipe listed
    fetched: int = 0  # pages fetched (or read from the 6-hour cache)
    valid: int = 0  # pages that gave a product passing validation
    added: int = 0  # new products in the catalog
    updated: int = 0  # existing products whose price or stock changed
    unchanged: int = 0  # existing products read again with the same price and stock
    changes: list[tuple[str, tuple, tuple]] = field(
        default_factory=list
    )  # name, (price, stock) before, after
    errors: int = 0  # pages that failed to load (or robots.txt forbade)
    skipped: Counter[str] = field(default_factory=Counter)  # reason -> pages
    missing: int = 0  # refresh: products missing from the store's list this run
    marked_out: int = 0  # refresh: ... of which reached 3 runs and went out of stock
    success_rate: float | None = None
    status: str = ""  # the store's status after the run
    notes: str = ""
    model_calls: int = 0  # always 0: the recipe runner never asks the model
    run_id: int = 0


def _now() -> str:
    """Current UTC time as ISO 8601 text, to the second."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def validate(product: Product, draft: ProductDraft, domain: str) -> str | None:
    """The spec's product rules; returns why the product can't be saved, or None."""
    currency = normalize_currency(draft.currency) if draft.currency else None
    if currency not in (None, "GEL"):
        return f"currency {currency}"  # a non-GEL price is skipped and logged
    if not product.name.strip():
        return "no name"
    if product.price_gel is None or not 0 < product.price_gel < MAX_PRICE:
        return "no valid price"
    host = host_of(product.url)
    if host != domain and not host.endswith("." + domain):
        return "URL on another domain"
    image = urlsplit(product.image_url or "")
    if image.scheme not in ("http", "https") or not image.netloc:
        return "no absolute image URL"
    return None


def start_run(conn: sqlite3.Connection, step: str, store_id: int | None) -> int:
    """Open a scout_runs row; returns its id. Side effect: writes and commits."""
    cursor = conn.execute(
        "INSERT INTO scout_runs (step, store_id, started_at) VALUES (?, ?, ?)",
        (step, store_id, _now()),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def finish_run(conn: sqlite3.Connection, report: RunReport) -> None:
    """Close the run's scout_runs row with its counts. Side effect: writes and commits."""
    conn.execute(
        "UPDATE scout_runs SET finished_at = ?, found = ?, added = ?, updated = ?, errors = ?, "
        "model_calls = ?, notes = ? WHERE id = ?",
        (_now(), report.found, report.added, report.updated, report.errors,
         report.model_calls, report.notes, report.run_id),
    )  # fmt: skip
    conn.commit()


def _save(conn: sqlite3.Connection, store_id: int, batch: list[Product], report: RunReport) -> None:
    """Upsert a batch, then set Scout's columns and count added / updated / unchanged.
    Side effects: writes and commits."""
    marks = ",".join("?" * len(batch))
    before = {
        row["url"]: (row["price_gel"], row["in_stock"])
        for row in conn.execute(
            f"SELECT url, price_gel, in_stock FROM products WHERE url IN ({marks})",
            [p.url for p in batch],
        )
    }
    db.upsert(conn, batch)
    now = _now()
    for p in batch:
        old = before.get(p.url)
        if old is None:
            report.added += 1
        elif old != (new := (p.price_gel, None if p.in_stock is None else int(p.in_stock))):
            report.updated += 1
            report.changes.append((p.name, old, new))
        else:
            report.unchanged += 1
        # A product Scout added is "scout"; one the nightly scrape added stays "seed".
        conn.execute(
            "UPDATE products SET store_id = ?, origin = CASE WHEN ? THEN 'scout' ELSE origin END, "
            "first_seen = COALESCE(first_seen, ?), last_seen = ?, price_checked_at = ?, "
            "missing_runs = 0 WHERE url = ?",
            (store_id, old is None, now, now, now, p.url),
        )
    conn.commit()


def _mark_missing(
    conn: sqlite3.Connection, store_id: int, listed: set[str], report: RunReport
) -> None:
    """Refresh: products of the store that its URL list no longer has get missing_runs + 1;
    at MISSING_RUNS_OUT they become out of stock. Nothing is deleted. Side effect: writes."""
    rows = conn.execute("SELECT url FROM products WHERE store_id = ?", (store_id,)).fetchall()
    gone = [row["url"] for row in rows if row["url"] not in listed]
    for url in gone:
        conn.execute("UPDATE products SET missing_runs = missing_runs + 1 WHERE url = ?", (url,))
    report.missing = len(gone)
    cursor = conn.execute(
        "UPDATE products SET in_stock = 0 WHERE store_id = ? AND missing_runs >= ? "
        "AND (in_stock IS NULL OR in_stock = 1)",
        (store_id, MISSING_RUNS_OUT),
    )
    report.marked_out = cursor.rowcount
    conn.commit()


def run_recipe(
    conn: sqlite3.Connection,
    domain: str,
    *,
    step: str = "ingest",
    limit: int | None = None,
    client: PoliteClient | None = None,
) -> RunReport:
    """Ingest (or refresh) one approved store with its newest recipe (module docstring).

    limit: read only this many product pages, spread over the store (a demo or test run;
    a limited run never applies the missing-product rule: its list is partial).
    client: the HTTP client (tests pass one with a fake session). Raises ValueError for a
    store that isn't approved or has no recipe. Side effects: network requests at Scout's
    pace, catalog writes, a scout_runs row, maybe the store's status.
    """
    ensure_schema(conn)
    store = conn.execute("SELECT * FROM stores WHERE domain = ?", (domain,)).fetchone()
    if store is None or store["status"] != "approved":
        raise ValueError(
            f"{domain}: not an approved store (status: {store['status'] if store else 'unknown'})"
        )
    found_recipe = latest_recipe(conn, store["id"])
    if found_recipe is None:
        raise ValueError(f"{domain}: no recipe yet (Learn writes one)")
    version, recipe = found_recipe
    config = recipe.store_config()
    client = client or PoliteClient(
        delay_s=SCOUT_DELAY_S, cache_dir=RAW_DIR, cache_max_age_s=CACHE_HOURS * 3600
    )
    report = RunReport(step, domain, version, run_id=start_run(conn, step, store["id"]))
    try:
        _run(conn, store["id"], recipe, config, client, report, limit)
    except (BlockedError, UnreachableError) as e:
        report.notes = f"stopped: {e}"[:300]
        _set_status(conn, store["id"], "broken", report.notes)
        report.status = "broken"
    except requests.RequestException as e:
        report.notes = f"no response: {e}"[:300]
        report.status = store["status"]  # a network hiccup: try again next time
    finish_run(conn, report)
    return report


def _run(
    conn: sqlite3.Connection, store_id: int, recipe: Recipe, config, client: PoliteClient,
    report: RunReport, limit: int | None,
) -> None:  # fmt: skip
    """Steps 1-7 of the module docstring for one store."""
    # ----- 1-2: access, then the product URLs the recipe lists -----
    check_access(client, config)
    found = discover(
        client, config, is_product_page=looks_like_product_page,
        max_urls=limit * 20 if limit else None,  # a sample needs only part of the sitemaps
    )  # fmt: skip
    if found.robots_blocked:
        raise BlockedError("robots.txt disallows the product pages")
    urls = found.urls
    report.found = len(urls)
    if limit:
        step = max(1, len(urls) // limit)  # spread the sample over the whole store
        urls = urls[::step][:limit]

    # ----- 3-5: read every page, validate, save in batches -----
    batch: list[Product] = []
    for url in urls:
        try:
            page = client.fetch(url)
        except (requests.RequestException, RobotsDisallowed) as e:
            log.debug("[%s] %s: %s", recipe.store, url, e)
            report.errors += 1
            continue
        report.fetched += 1
        draft, source = extract_product(page.text, page.url, config)
        if draft is None:
            report.skipped["recipe read nothing"] += 1
            continue
        mapped = map_category(draft.breadcrumbs, name=draft.name, url=page.url)
        category, subcategory = mapped or ("other", None)  # nightly classify places "other"
        product = build_product(draft, url=page.url, store=recipe.store, source=source,
                                category=category, subcategory=subcategory)  # fmt: skip
        problem = (
            "could not normalize" if product is None else validate(product, draft, recipe.store)
        )
        if problem:
            report.skipped[problem] += 1
            log.info("[%s] skipped %s: %s", recipe.store, url, problem)
            continue
        report.valid += 1
        batch.append(product)
        if len(batch) >= SAVE_BATCH:
            _save(conn, store_id, batch, report)
            batch = []
    if batch:
        _save(conn, store_id, batch, report)

    # ----- 7: health -----
    report.success_rate = round(report.valid / report.fetched, 3) if report.fetched else 0.0
    healthy = report.fetched > 0 and report.success_rate >= MIN_SUCCESS
    now = _now()
    conn.execute(
        "UPDATE recipes SET success_rate = ?, last_ok_at = CASE WHEN ? THEN ? ELSE last_ok_at END "
        "WHERE store_id = ? AND version = ?",
        (report.success_rate, healthy, now, store_id, report.recipe_version),
    )
    conn.commit()
    if healthy:
        report.status = "approved"
    else:
        reason = f"recipe v{report.recipe_version} read {report.valid}/{report.fetched} pages"
        _set_status(conn, store_id, "broken", reason)
        report.status = "broken"

    # ----- 6: refresh, a full run that worked: the missing-product rule -----
    if report.step == "refresh" and not limit and healthy:
        _mark_missing(conn, store_id, {canonical_url(u) for u in found.urls}, report)
    report.notes = f"{report.valid}/{report.fetched} pages valid; skipped: " + (
        ", ".join(f"{k} {v}" for k, v in report.skipped.items()) or "none"
    )


def _set_status(conn: sqlite3.Connection, store_id: int, status: str, reason: str) -> None:
    """Change a store's status, with the reason. Side effect: writes and commits."""
    conn.execute(
        "UPDATE stores SET status = ?, qualify_reason = ?, updated_at = ? WHERE id = ?",
        (status, reason, _now(), store_id),
    )
    conn.commit()
