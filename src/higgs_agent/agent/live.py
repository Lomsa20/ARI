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
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass

from higgs_agent.agent.tools import Check, read_price
from higgs_agent.catalog import db
from higgs_agent.catalog.models import Product
from higgs_agent.scrapers.http import Page, PoliteClient

LIVE_COUNT = 5  # top results checked live before the agent runs
LIVE_TIMEOUT_S = 3  # per page: a person is waiting; a slow store keeps its catalog price
# The whole live step: pages answering later (robots.txt first, the ~1 request/s pace of
# a store with several top results) keep their catalog price this time; their result
# still lands in the cache for the next search. Measured 2026-11-24: one step took 17 s.
LIVE_DEADLINE_S = 5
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
                # Approved stores only, each redirect checked (db.approved_host).
                PoliteClient(max_retries=1, timeout=LIVE_TIMEOUT_S, allowed_hosts=db.approved_host),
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
    deadline: float = LIVE_DEADLINE_S,
) -> list[Live]:
    """Check each product's store page now (cache first), in parallel across stores.

    Returns one Live per product, in the given order, within `deadline` seconds. Never
    raises: a failure or a page still loading at the deadline is a Check with an error.
    Side effects: up to len(products) page fetches; fills the cache.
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

    def store_worker(items: list[Product]) -> None:
        """One store's pages, one after another (its polite pace); each result is
        recorded as soon as it is read."""
        fetch = fetcher_factory(items[0].store)
        for p in items:
            started = time.monotonic()
            check = read_price(fetch, p.url)
            _cache[p.url] = (time.monotonic(), check)
            results[p.url] = Live(p, check, round(time.monotonic() - started, 2))

    if to_fetch:
        pool = ThreadPoolExecutor(max_workers=len(to_fetch))
        futures = [pool.submit(store_worker, items) for items in to_fetch.values()]
        wait(futures, timeout=deadline)  # the whole step's limit
        pool.shutdown(wait=False)  # late pages finish in the background (into the cache)
    for p in products:  # pages not read by the deadline: the catalog price stays
        results.setdefault(
            p.url, Live(p, Check(None, None, f"no answer within {deadline:g} s"), deadline)
        )
    return [results[p.url] for p in products]


def clear_cache() -> None:
    """Forget every cached live result (tests)."""
    _cache.clear()
