"""Tests for web/suggest.py: a suggested store is checked at once and added when it
passes. Fake vetting and scraping, a temporary store list: no network."""

import socket

from higgs_agent.catalog import db
from higgs_agent.scrapers.onboarding import Vetting
from higgs_agent.web.suggest import SuggestionWorker, public_address, status


def fake_dns(*addresses):
    """A getaddrinfo stand-in answering with the given addresses."""
    return lambda host, port, proto=0: [(socket.AF_INET, 0, 0, "", (a, port)) for a in addresses]


def test_only_public_addresses_are_checked():
    """The server fetches what a stranger typed: a domain pointing at this machine, a
    private network or the cloud's metadata address is refused before any request."""
    assert public_address("shop.ge", fake_dns("93.184.216.34"))
    for inside in ("127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254"):
        assert not public_address("evil.ge", fake_dns(inside)), inside
    assert not public_address("mixed.ge", fake_dns("93.184.216.34", "10.0.0.5"))

    def no_such(host, port, proto=0):
        """Like DNS for a domain that doesn't exist."""
        raise socket.gaierror("not found")

    assert not public_address("nothing.ge", no_such)


def test_a_store_that_passes_is_added_and_scraped(catalog, tmp_path):
    """Passed vetting: appended to the store list, marked added, and a first limited
    scrape runs (no LLM); the page's status then says "added" with the product count."""
    stores = tmp_path / "stores.yaml"
    stores.write_text("stores:\n  - domain: pcshop.ge\n")
    scraped = []
    worker = SuggestionWorker(
        lambda: catalog, vet=lambda d: Vetting(True, "all checks passed"),
        scraper=lambda stores, **kw: scraped.append(([s.domain for s in stores], kw)),
        config_path=stores,
    )  # fmt: skip
    db.add_candidate(catalog, "newshop.ge", "web-form")
    assert worker.process("newshop.ge") == "added"
    assert "newshop.ge" in stores.read_text()
    assert scraped == [(["newshop.ge"], {"llm": None, "limit": 200})]
    assert status(catalog, "newshop.ge", worker) == {
        "status": "added", "domain": "newshop.ge", "products": 0}  # fmt: skip


def test_a_store_that_fails_keeps_its_reason(catalog, tmp_path):
    """Failed vetting: nothing is added; the reason is what the page shows."""
    stores = tmp_path / "stores.yaml"
    stores.write_text("stores:\n  - domain: pcshop.ge\n")
    worker = SuggestionWorker(lambda: catalog, vet=lambda d: Vetting(False, "only 3 product pages"),
                              config_path=stores)  # fmt: skip
    db.add_candidate(catalog, "tiny.ge", "web-form")
    assert worker.process("tiny.ge") == "failed"
    assert "tiny.ge" not in stores.read_text()
    assert status(catalog, "tiny.ge", worker)["reason"] == "only 3 product pages"


def test_reasons_are_said_plainly():
    """The page shows the vetting reason without its counts and jargon."""
    from higgs_agent.web.suggest import plain_reason

    raw = "too few pages with product JSON-LD (0/40) [40 pages: JSON-LD 0/40, GEL 0/0]"
    assert plain_reason(raw) == "too few pages with product data we can read (0/40)"
