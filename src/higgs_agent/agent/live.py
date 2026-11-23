"""Live price check of the top results: code, not the model, reads their store pages now.

Before the agent thinks, the top LIVE_COUNT results' store pages are fetched in parallel
(one worker per store, so each store still gets at most ~1 request/s), each with a
LIVE_TIMEOUT_S limit, and their current price and stock are read with the scraper's
extractors (JSON-LD, else the store's CSS selectors). The page marks those offers
"checked live just now", shows "was X ₾" when the price changed, and "couldn't check
live" when a page didn't answer in time (the catalog price stays).

Results are cached for CACHE_SECONDS: a repeated search (or the agent's check_price on
the same page) doesn't fetch again.

Pipeline position: catalog -> search -> [agent, step 2: live check] -> user interface.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from higgs_agent.agent.tools import Check, read_price
from higgs_agent.catalog.models import Product
from higgs_agent.scrapers.http import Page, PoliteClient

LIVE_COUNT = 5  # top results checked live before the agent runs
LIVE_TIMEOUT_S = 3  # per page: a person is waiting; a slow store keeps its catalog price
CACHE_SECONDS = 900  # 15 minutes

_cache: dict[str, tuple[float, Check]] = {}  # url -> (when, result); shared by all requests


@dataclass
class Live:
    """One offer checked live."""

    product: Product  # the catalog offer that was checked
    check: Check  # what its page says now (price, stock) or why it couldn't be read
    seconds: float  # how long the fetch took (0 when it came from the cache)
    cached: bool = False

    @property
    def changed(self) -> bool:
        """True when the page's price differs from the catalog's."""
        old, new = self.product.price_gel, self.check.price
        return self.check.read and old is not None and new is not None and abs(old - new) >= 0.01


_clients: dict[str, tuple[PoliteClient, threading.Lock]] = {}  # store -> its client, reused
_clients_lock = threading.Lock()


def default_fetcher(store: str) -> Callable[[str], Page]:
    """A fetch function for one store: the store's own PoliteClient, kept for the whole
    server run so its robots.txt is read once and its ~1 request/s pace holds across
    searches (a lock lets one search at a time use it). One quick attempt with the
    LIVE_TIMEOUT_S limit, never the page cache."""
    with _clients_lock:
        if store not in _clients:
            _clients[store] = (
                PoliteClient(max_retries=1, timeout=LIVE_TIMEOUT_S),
                threading.Lock(),
            )
        client, lock = _clients[store]

    def fetch(url: str) -> Page:
        """Fetch one page with the store's client, one search at a time."""
        with lock:
            return client.fetch(url, use_cache=False)

    return fetch


def check_live(
    products: list[Product],
    *,
    fetcher_factory: Callable[[str], Callable[[str], Page]] = default_fetcher,
) -> list[Live]:
    """Check each product's store page now (cache first), in parallel across stores.

    Returns one Live per product, in the given order. Never raises: a failure is a Check
    with an error. Side effects: up to len(products) page fetches; fills the cache.
    """
    results: dict[str, Live] = {}
    to_fetch: dict[str, list[Product]] = {}  # store -> its products to fetch, in order
    now = time.monotonic()
    for p in products:
        hit = _cache.get(p.url)
        if hit and now - hit[0] < CACHE_SECONDS:
            results[p.url] = Live(p, hit[1], 0.0, cached=True)
        else:
            to_fetch.setdefault(p.store, []).append(p)

    def store_worker(items: list[Product]) -> list[Live]:
        """One store's pages, one after another (its polite pace)."""
        fetch = fetcher_factory(items[0].store)
        done = []
        for p in items:
            started = time.monotonic()
            check = read_price(fetch, p.url)
            done.append(Live(p, check, round(time.monotonic() - started, 2)))
            _cache[p.url] = (time.monotonic(), check)
        return done

    with ThreadPoolExecutor(max_workers=max(1, len(to_fetch))) as pool:
        for batch in pool.map(store_worker, to_fetch.values()):
            for live in batch:
                results[live.product.url] = live
    return [results[p.url] for p in products]


def clear_cache() -> None:
    """Forget every cached live result (tests)."""
    _cache.clear()
