"""The generic scraping pipeline: one store (or all of them) into the catalog.

Steps for each store (names from the project spec):
  1. check_access          robots.txt and the home page. A bot challenge marks the store
                           blocked; a TLS/DNS/connection failure marks it unreachable.
  2. discover              product URLs from sitemaps, or a crawl (discover.py)
  3. fetch                 download each page politely (http.py), cached in data/raw
  4. extract_jsonld        schema.org Product data (jsonld.py); stores without it: their
                           CSS selectors from config/stores.yaml (selectors.py)
  5. extract_llm_fallback  pages without usable JSON-LD go to the LLM (llm_extract.py),
                           capped per store and cached
  6. normalize             prices, part numbers, URL, category (keyword rules, then the
                           LLM for leftovers), and the IT-and-electronics scope check
  7. store                 upsert into the catalog by URL (catalog/db.py)
Afterwards the store's status is saved and the table in docs/stores.md is regenerated.

Status rules:
  works           at least half of the fetched product pages have usable JSON-LD
  needs_fallback  fewer than half: most products need the LLM fallback (or no product
                  URLs were found)
  blocked         bot challenge or robots.txt: skipped on later runs (unless --recheck)
  unreachable     TLS, DNS or connection failure: retried on every run. Mid-run failures
                  are first waited out (OUTAGE_WAITS_S); products saved so far are kept.

Pipeline position: [scrape] -> catalog -> search -> agent.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import requests
from langchain_core.language_models import BaseChatModel

from higgs_agent.catalog import db
from higgs_agent.catalog.categories import OUT_OF_SCOPE_CATEGORY, keep_product, map_category
from higgs_agent.catalog.db import StoreStatus
from higgs_agent.catalog.models import Product
from higgs_agent.catalog.normalize import build_product
from higgs_agent.config import (
    DB_PATH,
    LLM_PAGES_PER_STORE,
    RAW_DIR,
    STORES_REPORT,
    StoreConfig,
    load_stores,
    user_agent,
)
from higgs_agent.reports import replace_generated
from higgs_agent.scrapers.discover import discover
from higgs_agent.scrapers.http import (
    BlockedError,
    Page,
    PoliteClient,
    RobotsDisallowed,
    UnreachableError,
)
from higgs_agent.scrapers.jsonld import looks_like_product_page
from higgs_agent.scrapers.llm_extract import (
    cached_categories,
    classify_products,
    extract_with_llm,
)
from higgs_agent.scrapers.selectors import extract_product

log = logging.getLogger(__name__)

SAVE_BATCH = 25  # products per database write (and per category-classification round)
MAX_ERRORS_IN_A_ROW = 10  # stop a store when this many pages fail in a row
LLM_FAILURES_TO_GIVE_UP = 3  # LLM errors in a row before the fallback is switched off
# Pauses before retrying a page after a connection failure in the middle of a run, about
# 18 minutes in total. The store answered at the start, so a sudden DNS or connection
# failure is most likely our own network dropping out (this happened on 2026-11-21: six
# stores failed in the same minute); waiting it out beats abandoning a 4-hour scrape.
OUTAGE_WAITS_S = (30, 60, 120, 300, 600)


@dataclass
class RunStats:
    """Counters for one store run; they end up in the docs/stores.md notes."""

    fetched: int = 0  # product pages downloaded (or read from the cache)
    jsonld: int = 0  # ...with usable JSON-LD, or read with the store's CSS selectors
    html: int = 0  # ...of those, read with the CSS selectors (scrapers/selectors.py)
    llm: int = 0  # ...extracted by the LLM fallback
    llm_calls: int = 0  # real LLM calls (cache hits are free and not counted)
    llm_skipped: int = 0  # pages that needed the LLM but it was off or over budget
    not_products: int = 0  # pages the LLM said aren't product pages
    out_of_scope: int = 0  # products marked out_of_scope (dropped in mixed stores)
    errors: int = 0  # pages that failed (404, timeout, ...)
    saved: int = 0  # products written to the catalog


# ===== Step 1: access check =====
def check_access(client: PoliteClient, store: StoreConfig) -> None:
    """Fetch robots.txt and the home page; raise if the store can't be scraped.

    Raises BlockedError (bot challenge, robots.txt forbids the whole site, or HTTP 401/403
    on the home page) or UnreachableError (TLS, DNS or connection failure).
    Side effects: up to two requests.
    """
    home = store.base_url + "/"
    rules = client.robots(home)  # first contact: TLS/DNS problems surface here
    if rules is not None and not rules.can_fetch(home, user_agent()):
        raise BlockedError("robots.txt disallows the whole site")
    try:
        client.fetch(home, use_cache=False)  # a bot challenge raises BlockedError here
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code in (401, 403):
            raise BlockedError(f"home page answers HTTP {e.response.status_code}") from e
        # Other errors on the home page (e.g. 404) don't stop us: the sitemap may still work.


# ===== Steps 2-7 for one store =====
def run_store(
    store: StoreConfig,
    conn: sqlite3.Connection,
    *,
    llm: BaseChatModel | None = None,
    limit: int | None = None,
    llm_budget: int = LLM_PAGES_PER_STORE,
    use_cache: bool = True,
    recheck: bool = False,
    client: PoliteClient | None = None,
) -> StoreStatus:
    """Scrape one store into the catalog and record its status.

    Args:
        store: the store's config/stores.yaml entry.
        conn: catalog database connection.
        llm: chat model for the fallback and classification; None = no LLM this run.
        limit: scrape only this many product pages, spread over the whole store (testing).
        llm_budget: max LLM extraction calls for this store in this run (cost control).
        use_cache: read/write cached pages in data/raw (development).
        recheck: also try stores recorded as blocked.
        client: HTTP client to use (tests pass a fake one).
    Returns the StoreStatus that was saved. Side effects: network requests, LLM calls,
    catalog writes.
    """
    # A store recorded as blocked is skipped: hammering a bot wall is pointless and rude.
    # Unreachable stores are deliberately NOT skipped: certificates and servers get fixed.
    previous = db.load_store_statuses(conn).get(store.domain)
    if previous and previous.status == "blocked" and not recheck:
        log.info(
            "[%s] skipped: blocked on %s (use --recheck to try again)",
            store.domain,
            previous.checked_at,
        )
        return previous

    client = client or PoliteClient(delay_s=store.delay, cache_dir=RAW_DIR if use_cache else None)
    stats = RunStats()
    try:
        # ----- Step 1: access -----
        check_access(client, store)

        # ----- Step 2: discover product URLs -----
        found = discover(
            client,
            store,
            is_product_page=looks_like_product_page,
            # With a limit we don't need every sitemap: about 20x the limit is plenty.
            max_urls=limit * 20 if limit else None,
        )
        log.info("[%s] %d product URLs via %s", store.domain, len(found.urls), found.method)
        if found.robots_blocked:
            raise BlockedError("robots.txt disallows the product pages")
        urls = found.urls
        if limit:
            # Spread the sample over the whole list: the first N URLs often come from one
            # category, which would make the run unrepresentative.
            step = max(1, len(urls) // limit)
            urls = urls[::step][:limit]

        # ----- Steps 3-7 -----
        _scrape_pages(store, conn, client, urls, stats, llm, llm_budget)
    except BlockedError as e:
        return _save_status(conn, store, "blocked", "-", stats, str(e))
    except UnreachableError as e:
        return _save_status(conn, store, "unreachable", "-", stats, str(e))
    except requests.RequestException as e:
        # robots.txt or the home page kept timing out (single pages are handled inside
        # _scrape_pages): treat the store as unreachable, so it is retried next run.
        return _save_status(conn, store, "unreachable", "-", stats, f"no response: {e}"[:200])

    # ----- Status -----
    coverage = stats.jsonld / stats.fetched if stats.fetched else None
    notes = _notes(stats, found.notes)
    if not found.urls:
        status = "needs_fallback"
        notes = "no product URLs found: set sitemap or start_urls in config/stores.yaml. " + notes
    elif coverage is not None and coverage >= 0.5:
        status = "works"
    else:
        status = "needs_fallback"
    return _save_status(conn, store, status, found.method, stats, notes, coverage)


def _scrape_pages(
    store: StoreConfig,
    conn: sqlite3.Connection,
    client: PoliteClient,
    urls: list[str],
    stats: RunStats,
    llm: BaseChatModel | None,
    llm_budget: int,
) -> None:
    """Steps 3-7 for every URL: fetch, extract, normalize, store (in batches)."""
    batch: list[tuple[Product, bool]] = []  # (product, no rule matched: needs the LLM)
    errors_in_a_row = 0
    llm_failures = 0

    for url in urls:
        # ----- Step 3: fetch -----
        try:
            page = _fetch_through_outages(client, url, store.domain)
        except UnreachableError:
            # The outage outlasted every pause: save what we have, then let run_store()
            # mark the store unreachable (it is retried on the next run).
            if batch:
                _save_batch(store, conn, batch, stats, llm)
            raise
        except (requests.RequestException, RobotsDisallowed) as e:
            log.debug("[%s] %s: %s", store.domain, url, e)
            stats.errors += 1
            errors_in_a_row += 1
            if errors_in_a_row >= MAX_ERRORS_IN_A_ROW:
                log.warning(
                    "[%s] %d errors in a row; stopping this store", store.domain, errors_in_a_row
                )
                break
            continue
        errors_in_a_row = 0
        stats.fetched += 1

        # ----- Step 4: JSON-LD, else the store's CSS selectors (config `extract:`) -----
        draft, source = extract_product(page.text, page.url, store)
        if draft:
            # Selector pages count as structured data: they need no LLM and the status
            # ("works" at 50%) should say so.
            stats.jsonld += 1
            stats.html += source == "html"
        else:
            # ----- Step 5: LLM fallback (only if allowed and within budget) -----
            if llm is None or stats.llm_calls >= llm_budget:
                stats.llm_skipped += 1
                continue
            try:
                draft, called_llm = extract_with_llm(llm, conn, page.url, page.text)
                llm_failures = 0
            except Exception as e:  # noqa: BLE001 - any provider error: keep scraping
                llm_failures += 1
                log.warning("[%s] LLM extraction failed for %s: %s", store.domain, url, e)
                if _is_auth_error(e) or llm_failures >= LLM_FAILURES_TO_GIVE_UP:
                    log.error("[%s] LLM fallback switched off for this run", store.domain)
                    llm = None
                stats.llm_skipped += 1
                continue
            stats.llm_calls += int(called_llm)
            if draft is None:
                stats.not_products += 1
                continue
            stats.llm += 1
            source = "llm"

        # ----- Step 6: normalize -----
        mapped = map_category(
            draft.breadcrumbs, name=draft.name, url=page.url, url_rules=store.url_categories
        )
        category, subcategory = mapped or ("other", None)  # "other" for now; LLM may refine
        product = build_product(
            draft,
            url=page.url,
            store=store.domain,
            source=source,
            category=category,
            subcategory=subcategory,
        )
        if product is None:
            stats.errors += 1
            continue
        batch.append((product, mapped is None))

        # ----- Step 7: store, in batches -----
        if len(batch) >= SAVE_BATCH:
            llm = _save_batch(store, conn, batch, stats, llm)
            batch = []
    if batch:
        _save_batch(store, conn, batch, stats, llm)


def _fetch_through_outages(client: PoliteClient, url: str, domain: str) -> Page:
    """Fetch one page; if the connection fails mid-run, pause and try again.

    Waits OUTAGE_WAITS_S between attempts. Raises UnreachableError when the failure
    outlasts every pause, plus everything client.fetch() raises. Side effects: network
    requests, and sleeping for up to ~18 minutes during an outage.
    """
    for wait in OUTAGE_WAITS_S:
        try:
            return client.fetch(url)
        except UnreachableError as e:
            log.warning("[%s] connection lost (%s); retrying in %d s", domain, e, wait)
            time.sleep(wait)
    return client.fetch(url)  # last attempt: an UnreachableError now ends the store's run


def _save_batch(
    store: StoreConfig,
    conn: sqlite3.Connection,
    batch: list[tuple[Product, bool]],
    stats: RunStats,
    llm: BaseChatModel | None,
) -> BaseChatModel | None:
    """Categorize leftovers, apply the scope rule, and upsert the batch.

    Products no keyword rule could place get an earlier LLM answer from the cache (free,
    so also in --no-llm runs), else one LLM call for the whole batch when an LLM is given.
    Returns the LLM to keep using (None if it failed with an auth error).
    """
    leftovers = [product for product, needs_llm in batch if needs_llm]
    answers = cached_categories(conn, leftovers)
    uncached = [product for product in leftovers if product.id not in answers]
    if uncached and llm is not None:
        try:
            answers |= classify_products(llm, conn, uncached)
        except Exception as e:  # noqa: BLE001 - classification is optional; never fatal
            log.warning("[%s] category classification failed: %s", store.domain, e)
            if _is_auth_error(e):
                llm = None

    keep = []
    for product, _ in batch:
        if product.id in answers:
            product.category, product.subcategory = answers[product.id]
        if product.category == OUT_OF_SCOPE_CATEGORY:
            stats.out_of_scope += 1  # kept (hidden from search) unless the store is mixed
        if keep_product(product.category, mixed_store=store.mixed):
            keep.append(product)
    stats.saved += db.upsert(conn, keep)
    return llm


def _is_auth_error(error: Exception) -> bool:
    """True for "bad API key" errors (HTTP 401/403): every later call would fail too."""
    return getattr(error, "status_code", None) in (401, 403)


def _notes(stats: RunStats, discovery_notes: list[str]) -> str:
    """Short human-readable summary for the docs/stores.md notes column."""
    parts = []
    if stats.html:
        parts.append(f"{stats.html} pages read with CSS selectors")
    if stats.llm:
        parts.append(f"{stats.llm} pages via LLM")
    if stats.llm_skipped:
        parts.append(f"{stats.llm_skipped} pages waiting for the LLM fallback")
    if stats.not_products:
        parts.append(f"{stats.not_products} non-product pages")
    if stats.out_of_scope:
        parts.append(f"{stats.out_of_scope} out of scope")
    if stats.errors:
        parts.append(f"{stats.errors} fetch errors")
    parts.extend(n for n in discovery_notes if "could not read" not in n)
    return "; ".join(parts)


def _save_status(
    conn: sqlite3.Connection,
    store: StoreConfig,
    status: str,
    discovery: str,
    stats: RunStats,
    notes: str,
    coverage: float | None = None,
) -> StoreStatus:
    """Save and return the store's status row."""
    result = StoreStatus(
        domain=store.domain,
        status=status,
        discovery=discovery,
        product_count=db.count_products(conn, store.domain),
        jsonld_coverage=coverage,
        notes=notes,
        checked_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
    )
    db.save_store_status(conn, result)
    log.info(
        "[%s] %s: %d products saved this run, %d in catalog",
        store.domain,
        status,
        stats.saved,
        result.product_count,
    )
    return result


# ===== Several stores =====
def run_stores(
    stores: list[StoreConfig], *, workers: int = 1, db_path: Path = DB_PATH, **options: object
) -> list[StoreStatus]:
    """Run the pipeline for several stores, then regenerate docs/stores.md.

    Stores run in parallel threads when workers > 1. Each store keeps its own rate limit,
    and each thread opens its own database connection (SQLite serializes the writes).
    `options` are passed to run_store (llm, limit, llm_budget, use_cache, recheck).
    """

    def run_one(store: StoreConfig) -> StoreStatus:
        """Run one store with its own database connection (runs inside a worker thread)."""
        conn = db.connect(db_path)
        try:
            return run_store(store, conn, **options)  # type: ignore[arg-type]
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        results = list(pool.map(run_one, stores))
    conn = db.connect(db_path)
    write_report(conn)
    conn.close()
    return results


# ===== docs/stores.md =====
TABLE_START = (
    "<!-- stores-table:start (generated by `higgs scrape`; edit config/stores.yaml instead) -->"
)
TABLE_END = "<!-- stores-table:end -->"


def status_table(conn: sqlite3.Connection, stores: list[StoreConfig] | None = None) -> str:
    """Markdown table of every store in config/stores.yaml with its latest status.

    Enabled stores show the pipeline's last result; disabled stores show the status and
    notes written in config/stores.yaml. `stores` overrides the file (tests).
    """
    statuses = db.load_store_statuses(conn)
    rows = [
        "| Store | Status | Discovery | Products | JSON-LD coverage | Notes | Checked (UTC) |",
        "|---|---|---|---|---|---|---|",
    ]
    for store in stores if stores is not None else load_stores():
        s = statuses.get(store.domain)
        if s is None:
            status = store.status or ("not checked yet" if store.enabled else "disabled")
            rows.append(f"| {store.domain} | {status} | - | - | - | {_cell(store.notes)} | - |")
            continue
        coverage = "-" if s.jsonld_coverage is None else f"{s.jsonld_coverage:.0%}"
        notes = "; ".join(n for n in (store.notes, s.notes) if n)
        rows.append(
            f"| {store.domain} | **{s.status}** | {s.discovery} | {s.product_count} | {coverage} "
            f"| {_cell(notes)} | {s.checked_at} |"
        )
    return "\n".join(rows)


def _cell(text: str) -> str:
    """Make text safe inside a markdown table cell."""
    return re.sub(r"\s+", " ", text.replace("|", "/")).strip()


def write_report(
    conn: sqlite3.Connection, path: Path = STORES_REPORT, stores: list[StoreConfig] | None = None
) -> None:
    """Replace the generated table in docs/stores.md, keeping everything else in the file.

    The table sits between the TABLE_START/TABLE_END markers; hand-written research
    notes elsewhere in the file are left untouched. Side effect: writes the file.
    """
    replace_generated(path, TABLE_START, TABLE_END, status_table(conn, stores), "Stores")
