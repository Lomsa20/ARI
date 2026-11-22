"""Tests for scrapers/onboarding.py: discovery, vetting and onboarding of new stores, with
a fake search engine and fake stores (no network)."""

import pytest
from conftest import fake_client, make_response

from higgs_agent.catalog import db
from higgs_agent.config import StoreConfig, load_stores
from higgs_agent.scrapers.onboarding import (
    ADDED_MARKER,
    DiscoverySettings,
    Vetting,
    add_to_config,
    approve,
    discover_candidates,
    process_queue,
    vet_store,
)

SHOP = "https://newshop.ge"


def product_page(name: str, price: str = "99.00", currency: str = "GEL") -> str:
    """A product page with schema.org JSON-LD."""
    return (
        '<html><head><script type="application/ld+json">'
        f'{{"@type": "Product", "name": "{name}", '
        f'"offers": {{"price": "{price}", "priceCurrency": "{currency}"}}}}'
        "</script></head><body></body></html>"
    )


def store_routes(
    n=50, page=None, robots="User-agent: *\nDisallow: /cart", home="<html>home</html>"
):
    """A fake store: robots.txt -> sitemap of n product URLs -> product pages.

    page(i) gives the HTML of product i (default: a GEL-priced SSD).
    """
    page = page or (lambda i: product_page(f"Kingston SSD NV3 {i}TB"))
    sitemap = (
        "<urlset>"
        + "".join(f"<url><loc>{SHOP}/product/{i}</loc></url>" for i in range(n))
        + "</urlset>"
    )
    routes = {
        f"{SHOP}/robots.txt": make_response(
            f"{SHOP}/robots.txt",
            body=f"{robots}\nSitemap: {SHOP}/sitemap.xml",
            headers={"content-type": "text/plain"},
        ),
        f"{SHOP}/": home,
        f"{SHOP}/sitemap.xml": sitemap,
    }
    routes.update({f"{SHOP}/product/{i}": page(i) for i in range(n)})
    return routes


SETTINGS = DiscoverySettings(queries=["computer parts", "broken query"], denylist=["on.ge"])


# ===== Discovery =====
def test_discovery_queues_new_georgian_domains_only(catalog):
    """Known stores, denylisted sites, non-.ge domains and duplicates are skipped; a failing
    query is reported and the run goes on."""

    def search(query, timeout):
        """Fake ddgs: results for the first query, an error for the second."""
        assert query.endswith(" site:.ge")
        if query.startswith("broken"):
            raise RuntimeError("No results found.")
        return [
            {"href": "https://pcshop.ge/shop/x"},  # already a store
            {"href": "https://news.on.ge/article"},  # denylisted parent domain
            {"href": "https://www.amazon.com/x"},  # not Georgian
            {"href": "https://www.NewShop.ge/en/p/1"},
            {"href": "https://newshop.ge/en/p/2"},  # same domain again
        ]

    run = discover_candidates(
        catalog, SETTINGS, search=search, stores=[StoreConfig(domain="pcshop.ge")]
    )
    assert run.queued == ["newshop.ge"] and run.failed_queries == ["broken query"]
    assert [(c.domain, c.source, c.status) for c in db.load_candidates(catalog)] == [
        ("newshop.ge", "ddgs: computer parts", "queued")
    ]


# ===== Vetting =====
def test_a_good_store_passes_every_check():
    """50 product URLs, JSON-LD with GEL prices on every page, all tech products."""
    result = vet_store("newshop.ge", SETTINGS, client=fake_client(store_routes()))
    assert result.passed, result.reason
    assert "JSON-LD 40/40" in result.reason and "GEL 40/40" in result.reason


@pytest.mark.parametrize(
    ("routes", "expected"),
    [
        (store_routes(robots="User-agent: *\nDisallow: /"), "blocked: robots.txt disallows"),
        (
            store_routes(home=make_response(f"{SHOP}/", 403, "<title>Just a moment...</title>")),
            "blocked: bot challenge",
        ),
        (store_routes(n=12), "only 12 product URLs found"),
        (
            store_routes(
                page=lambda i: "<html><body>Price 99 ₾ <button>Buy now</button></body></html>"
            ),
            "too few pages with product JSON-LD",
        ),
        (
            store_routes(page=lambda i: product_page(f"Kingston SSD {i}", currency="USD")),
            "too few GEL prices",
        ),
        (
            store_routes(page=lambda i: product_page(f"Oak dining table {i}")),
            "mostly not tech products",
        ),
    ],
    ids=["robots", "bot-challenge", "too-small", "no-json-ld", "not-gel", "not-tech"],
)
def test_each_check_can_fail_a_store(routes, expected):
    """Every check is enforced on its own, and the reason names it."""
    result = vet_store("newshop.ge", SETTINGS, client=fake_client(routes))
    assert not result.passed and expected in result.reason


# ===== Onboarding =====
@pytest.fixture
def config(tmp_path):
    """A copy-like stores.yaml with comments, as the real file has."""
    path = tmp_path / "stores.yaml"
    path.write_text(
        "# Stores (comment kept)\nstores:\n  - domain: pcshop.ge # PC parts\n", encoding="utf-8"
    )
    return path


def test_add_to_config_keeps_the_file_and_validates(config):
    """Appending keeps every comment; a store that breaks the file is rolled back."""
    store = add_to_config("newshop.ge", "added by test # with a hash", config)
    text = config.read_text()
    assert (
        store.domain == "newshop.ge" and "# Stores (comment kept)" in text and ADDED_MARKER in text
    )
    assert [s.domain for s in load_stores(config)] == ["pcshop.ge", "newshop.ge"]
    before = config.read_text()
    with pytest.raises(Exception):  # noqa: B017 - any parse/validation error must roll back
        add_to_config("bad: [domain", "x", config)
    assert config.read_text() == before


def test_auto_mode_adds_and_scrapes_and_logs(catalog, config, tmp_path):
    """approval: auto -> a passing store is added to stores.yaml and scraped; a failing one
    is recorded with its reason; both appear in the discovery log."""
    db.add_candidate(catalog, "newshop.ge", "web-form")
    db.add_candidate(catalog, "badshop.ge", "ddgs: computer parts")
    scraped = []
    log_path = tmp_path / "stores.md"
    decisions = process_queue(
        catalog,
        SETTINGS,
        vet=lambda d, s: Vetting(
            d == "newshop.ge", "all checks passed" if d == "newshop.ge" else "too few GEL prices"
        ),
        scraper=lambda stores, llm=None: scraped.extend(s.domain for s in stores),
        config_path=config,
        log_path=log_path,
    )
    assert [(d.domain, d.status) for d in decisions] == [
        ("newshop.ge", "added"),
        ("badshop.ge", "failed"),
    ]
    assert scraped == ["newshop.ge"]
    assert "newshop.ge" in [s.domain for s in load_stores(config)]
    log = log_path.read_text()
    assert "| badshop.ge | ddgs: computer parts | failed | too few GEL prices |" in log


def test_manual_mode_waits_for_approval(catalog, config, tmp_path):
    """approval: manual -> 'passed' and nothing added until `higgs stores approve`; a failed
    candidate can't be approved."""
    manual = SETTINGS.model_copy(update={"approval": "manual"})
    db.add_candidate(catalog, "newshop.ge", "web-form")
    db.add_candidate(catalog, "badshop.ge", "web-form")
    process_queue(
        catalog,
        manual,
        vet=lambda d, s: Vetting(
            d == "newshop.ge", "ok" if d == "newshop.ge" else "blocked: bot challenge"
        ),
        scraper=lambda stores, llm=None: None,
        config_path=config,
        log_path=tmp_path / "stores.md",
    )
    assert {c.domain: c.status for c in db.load_candidates(catalog)} == {
        "newshop.ge": "passed",
        "badshop.ge": "failed",
    }
    assert "newshop.ge" not in config.read_text()

    kwargs = {
        "scraper": lambda stores, llm=None: None,
        "config_path": config,
        "log_path": tmp_path / "stores.md",
    }
    assert "can't be approved" in approve(catalog, "badshop.ge", **kwargs)
    assert approve(catalog, "newshop.ge", **kwargs) == "newshop.ge added to stores.yaml and scraped"
    assert "newshop.ge" in [s.domain for s in load_stores(config)]
