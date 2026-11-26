"""Web search fallback: find products in Georgian stores that aren't in our catalog.

Used by `higgs find` when the catalog has no good match:
  1. Search the web with the ddgs package (free, no API key). backend="auto" lets ddgs
     use whichever search engines answer; " site:.ge" is added to the query so the
     engines return Georgian sites (without it, a query like "RTX 4060" returned no .ge
     result at all in our tests).
  2. Keep only Georgian store URLs (.ge domains, plus stores listed in config/stores.yaml
     such as veli.store), and skip stores known to block bots. Of those, only approved
     stores' pages are fetched (db.approved_domains: enabled in stores.yaml or approved
     by Scout); other Georgian domains become discovery candidates, never fetched.
  3. Fetch the top WEB_SEARCH_PAGES pages with our polite HTTP client (robots.txt,
     rate limit, every redirect's host checked against the approved stores) and read
     them with the same JSON-LD extractor the scraper uses.
  4. Return them as Product objects with source="web": shown as unverified web results,
     never written to the catalog.

Every failure (no engine answers, timeout, nothing usable found) raises
WebSearchUnavailable, so the caller can say "web search unavailable" and carry on.

Pipeline position: scrape -> catalog -> [search] -> agent (the agent's web_search node
in milestone M3 will reuse this).
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any

import requests

from higgs_agent.catalog import db
from higgs_agent.catalog.categories import map_category
from higgs_agent.catalog.models import Product
from higgs_agent.catalog.normalize import build_product, canonical_url
from higgs_agent.config import WEB_SEARCH_PAGES, WEB_SEARCH_TIMEOUT_S, load_stores
from higgs_agent.scrapers.http import (
    BlockedError,
    PoliteClient,
    RobotsDisallowed,
    UnreachableError,
    host_of,
)
from higgs_agent.scrapers.selectors import extract_product

log = logging.getLogger(__name__)

SEARCH_RESULTS = 10  # search results requested from the engines (before filtering)


class WebSearchUnavailable(RuntimeError):
    """The web search produced nothing usable (engines failed, timed out, or no products)."""


def _default_search(query: str, timeout: float) -> list[dict[str, Any]]:
    """Run the query through ddgs; returns [{'title', 'href', 'body'}, ...].

    Imported here so the rest of the project works even without the ddgs package.
    Raises ddgs.exceptions.DDGSException when no engine returns results.
    """
    from ddgs import DDGS

    return DDGS(timeout=int(timeout)).text(query, max_results=SEARCH_RESULTS, backend="auto")


def blocked_domains(conn: sqlite3.Connection | None) -> set[str]:
    """Stores we must not fetch: marked blocked in config/stores.yaml or by a scraper run."""
    blocked = {s.domain for s in load_stores() if s.status == "blocked"}
    if conn is not None:
        blocked |= {d for d, s in db.load_store_statuses(conn).items() if s.status == "blocked"}
    return blocked


def georgian_store_urls(results: list[dict[str, Any]], blocked: set[str]) -> list[str]:
    """Product-page candidates from search results: Georgian stores only, blocked ones out.

    Keeps .ge domains and the domains in config/stores.yaml (some Georgian stores use
    other endings, e.g. veli.store). One URL per store, in search-result order, so three
    pages from three different stores are fetched rather than three from one.
    """
    known = {s.domain for s in load_stores()}
    urls: list[str] = []
    stores_seen: set[str] = set()
    for result in results:
        url = canonical_url(str(result.get("href") or ""))
        host = host_of(url)
        if not host or host in blocked or host in stores_seen:
            continue
        if host.endswith(".ge") or host in known:
            stores_seen.add(host)
            urls.append(url)
    return urls


def search_web(
    request: str,
    *,
    conn: sqlite3.Connection | None = None,
    pages: int = WEB_SEARCH_PAGES,
    timeout: float = WEB_SEARCH_TIMEOUT_S,
    search: Callable[[str, float], list[dict[str, Any]]] = _default_search,
    client_factory: Callable[[], PoliteClient] | None = None,
    approved: set[str] | None = None,
    new_store: Callable[[str], Any] | None = None,
) -> list[Product]:
    """Find products for `request` on Georgian store pages (steps in the module docstring).

    Args:
        request: the user's request, e.g. "RTX 4060".
        conn: catalog connection, used only to know which stores are blocked.
        pages: how many store pages to fetch and read.
        timeout: seconds to wait for the search engines.
        search: the search function; tests pass a fake one instead of ddgs.
        client_factory: builds the HTTP client; tests pass one with a fake network.
        approved: the stores whose pages may be fetched (default db.approved_domains);
            any other Georgian site in the results is never fetched (security review,
            2026-11-26: a search result could point anywhere, and redirect further).
        new_store: receives each unknown Georgian domain found (a discovery candidate).
    Returns products with source="web". Raises WebSearchUnavailable when there are none.
    Side effects: requests to search engines and to up to `pages` store pages.
    """
    # Step 1: ask the search engines, with a hard time limit. ddgs's own timeout applies
    # per engine, and "auto" may try several, so the whole call runs in a worker thread
    # and we stop waiting after `timeout` seconds.
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        results = pool.submit(search, f"{request} site:.ge", timeout).result(timeout=timeout)
    except FutureTimeout as e:
        raise WebSearchUnavailable(f"search engines didn't answer within {timeout:g} s") from e
    except Exception as e:  # DDGSException, network errors: all mean "no web search"
        raise WebSearchUnavailable(f"search failed: {e}") from e
    finally:
        pool.shutdown(wait=False)  # don't block on a search thread that is still running

    # Step 2: Georgian store pages only, and of those only approved stores' pages are
    # fetched; the other Georgian domains are only noted as discovery candidates.
    approved = db.approved_domains(conn) if approved is None else approved
    urls: list[str] = []
    for url in georgian_store_urls(results, blocked_domains(conn)):
        if db.host_approved(host_of(url), approved):
            urls.append(url)
        elif new_store is not None:
            new_store(host_of(url))
    urls = urls[:pages]
    if not urls:
        raise WebSearchUnavailable("no approved store pages in the search results")

    # Step 3: read each page with the scraper's JSON-LD extractor. One quick attempt per
    # page (max_retries=1, 10 s timeout): this runs while a person waits for an answer.
    # allowed_hosts: a page that redirects off the approved stores isn't followed.
    client = (
        client_factory()
        if client_factory
        else PoliteClient(
            max_retries=1, timeout=10, allowed_hosts=lambda host: db.host_approved(host, approved)
        )
    )
    products: list[Product] = []
    for url in urls:
        try:
            page = client.fetch(url, use_cache=False)  # fresh prices
        except (requests.RequestException, RobotsDisallowed, BlockedError, UnreachableError) as e:
            log.info("web result %s skipped: %s", url, e)
            continue
        draft, _source = extract_product(page.text, page.url)  # JSON-LD, else store selectors
        if draft is None:  # e.g. a category page, or a store without JSON-LD
            continue
        category, subcategory = map_category(draft.breadcrumbs, name=draft.name, url=page.url) or (
            "other",
            None,
        )
        product = build_product(
            draft, url=page.url, store=host_of(page.url), source="web",
            category=category, subcategory=subcategory,
        )  # fmt: skip
        if product is not None:
            products.append(product)

    if not products:
        raise WebSearchUnavailable("no product data on the pages found")
    return products
