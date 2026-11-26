"""Tests for search/web.py with a fake search engine and a fake network (no ddgs calls)."""

import threading

import pytest
from conftest import fake_client
from ddgs.exceptions import DDGSException

from higgs_agent.search.web import WebSearchUnavailable, georgian_store_urls, search_web


def store_page(name: str, price: str) -> str:
    """A product page with JSON-LD, as a Georgian store would serve it."""
    return (
        '<html><head><script type="application/ld+json">'
        f'{{"@type": "Product", "name": "{name}", '
        f'"offers": {{"price": "{price}", "priceCurrency": "GEL", '
        '"availability": "https://schema.org/InStock"}}</script></head><body></body></html>'
    )


RESULTS = [
    {"href": "https://www.amazon.com/rtx-4060", "title": "Amazon"},  # not Georgian
    {"href": "https://alta.ge/rtx-4060", "title": "Alta"},  # Georgian, but blocked
    {"href": "https://gamers.ge/rtx-4060?utm_source=x", "title": "Gamers"},
    {"href": "https://gamers.ge/rtx-4060-oc", "title": "Gamers again"},  # same store
    {"href": "https://adashop.ge/rtx-4060", "title": "Adashop"},
    {"href": "https://veli.store/rtx-4060", "title": "Veli"},  # not .ge, but in our store list
]
ROUTES = {
    "https://gamers.ge/rtx-4060": store_page("Gamers RTX 4060", "1099"),
    "https://adashop.ge/rtx-4060": "<html><body>category page, no JSON-LD</body></html>",
    "https://veli.store/rtx-4060": store_page("Veli RTX 4060", "1149"),
}


def fake_search(results):
    """A stand-in for ddgs: records the query and returns canned results."""
    calls = []

    def search(query: str, timeout: float):
        """Record the query and return the canned results."""
        calls.append(query)
        return results

    search.calls = calls
    return search


def test_only_georgian_stores_one_page_each_blocked_skipped():
    """Amazon is not Georgian, alta.ge blocks bots, and a store gives one page at most."""
    urls = georgian_store_urls(RESULTS, blocked={"alta.ge"})
    assert urls == [
        "https://gamers.ge/rtx-4060",
        "https://adashop.ge/rtx-4060",
        "https://veli.store/rtx-4060",
    ]


def test_pages_become_web_products():
    """Top 3 store pages are read with the JSON-LD extractor; pages without it are skipped."""
    search = fake_search(RESULTS)
    products = search_web("RTX 4060", search=search, client_factory=lambda: fake_client(ROUTES))
    assert [(p.name, p.price_gel, p.store, p.source) for p in products] == [
        ("Gamers RTX 4060", 1099.0, "gamers.ge", "web"),
        ("Veli RTX 4060", 1149.0, "veli.store", "web"),
    ]
    assert search.calls == ["RTX 4060 site:.ge"]  # site:.ge makes engines return Georgian sites


def test_search_engine_errors_mean_unavailable():
    """ddgs raises DDGSException when every engine fails; that must not crash `find`."""

    def failing(query, timeout):
        """Fail the way ddgs does when every engine comes back empty."""
        raise DDGSException("No results found.")

    with pytest.raises(WebSearchUnavailable, match="No results found"):
        search_web("RTX 4060", search=failing)


def test_slow_search_engines_hit_the_timeout():
    """A hanging search engine must not freeze the demo: we stop waiting after `timeout`."""
    release = threading.Event()

    def hanging(query, timeout):
        """Hang like an engine that never answers."""
        release.wait(5)  # blocks until the test is over
        return RESULTS

    try:
        with pytest.raises(WebSearchUnavailable, match="didn't answer"):
            search_web("RTX 4060", search=hanging, timeout=0.2)
    finally:
        release.set()


def test_no_georgian_results_or_no_product_data_mean_unavailable():
    """Results without a Georgian store, or pages without product data, count as failure."""
    with pytest.raises(WebSearchUnavailable, match="no approved store"):
        search_web("x", search=fake_search(RESULTS[:2]))
    only_category = [{"href": "https://adashop.ge/rtx-4060"}]
    with pytest.raises(WebSearchUnavailable, match="no product data"):
        search_web(
            "x", search=fake_search(only_category), client_factory=lambda: fake_client(ROUTES),
            approved={"adashop.ge"},
        )  # fmt: skip


def test_only_approved_stores_are_fetched_and_the_rest_queued():
    """Security review items 4 and 6: a Georgian site that isn't an approved store is
    never fetched (a search result could point anywhere); it is only handed to new_store
    as a discovery candidate. A look-alike domain doesn't count as the approved one."""
    results = [
        {"href": "https://unknown-shop.ge/rtx-4060"},
        {"href": "https://evilgamers.ge/rtx-4060"},  # ends like gamers.ge, isn't it
        {"href": "https://gamers.ge/rtx-4060"},
    ]
    client = fake_client(ROUTES)
    queued = []
    products = search_web("RTX 4060", search=fake_search(results), client_factory=lambda: client,
                          approved={"gamers.ge"}, new_store=queued.append)  # fmt: skip
    assert [p.store for p in products] == ["gamers.ge"]
    assert queued == ["unknown-shop.ge", "evilgamers.ge"]
    assert not any("unknown-shop" in u or "evilgamers" in u for u in client.session.calls)
