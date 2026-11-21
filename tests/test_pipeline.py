"""End-to-end tests of scrapers/pipeline.py on a fake store (offline, stub LLM)."""

import requests
from conftest import StubLLM, fake_client, make_response

from higgs_agent.catalog import db
from higgs_agent.config import StoreConfig
from higgs_agent.scrapers.llm_extract import ExtractedProduct
from higgs_agent.scrapers.pipeline import TABLE_END, TABLE_START, run_store, write_report

SHOP = "https://shop.ge"
STORE = StoreConfig(domain="shop.ge")


def product_page(name: str, price: str, crumb: str) -> str:
    """A product page with JSON-LD: breadcrumb Home > `crumb`, one GEL offer."""
    return (
        '<html><head><script type="application/ld+json">'
        f'{{"@context": "https://schema.org", "@graph": ['
        f'{{"@type": "BreadcrumbList", "itemListElement": [{{"position": 1, "name": "Home"}},'
        f' {{"position": 2, "name": "{crumb}"}}]}},'
        f'{{"@type": "Product", "name": "{name}", "offers": {{"price": "{price}", "priceCurrency": "GEL"}}}}]}}'
        "</script></head><body></body></html>"
    )


def shop_routes() -> dict:
    """A tiny store: robots.txt -> sitemap -> 3 product pages.

    /product/1  Arduino with JSON-LD                -> saved
    /product/2  gold ring with JSON-LD (jewellery)  -> dropped by the scope check
    /product/3  transistor without JSON-LD          -> needs the LLM fallback
    """
    sitemap = (
        "<urlset>"
        + "".join(f"<url><loc>{SHOP}/product/{i}</loc></url>" for i in (1, 2, 3))
        + "</urlset>"
    )
    return {
        f"{SHOP}/robots.txt": make_response(
            f"{SHOP}/robots.txt",
            body=f"User-agent: *\nDisallow: /cart\nSitemap: {SHOP}/sitemap.xml",
            headers={"content-type": "text/plain"},
        ),
        f"{SHOP}/": "<html><body>home</body></html>",
        f"{SHOP}/sitemap.xml": sitemap,
        f"{SHOP}/product/1": product_page("Arduino Uno R3", "40.00", "Dev boards"),
        f"{SHOP}/product/2": product_page("REDBERRY gold ring", "700", "სამკაულები"),
        f"{SHOP}/product/3": "<html><body><h1>BC547 NPN transistor</h1><b>0.30 ₾</b>"
        "<button>კალათაში დამატება</button></body></html>",
    }


def test_store_without_llm_saves_jsonld_products_and_reports_the_rest(catalog):
    """JSON-LD pages are saved, out-of-scope ones dropped, the no-JSON-LD page waits for the LLM."""
    status = run_store(STORE, catalog, client=fake_client(shop_routes()))
    assert status.status == "works"  # 2 of 3 fetched pages had usable JSON-LD
    assert status.jsonld_coverage == 2 / 3
    assert status.product_count == 1
    assert (
        "1 pages waiting for the LLM fallback" in status.notes and "1 out of scope" in status.notes
    )
    product = db.get_product(catalog, f"{SHOP}/product/1")
    assert (product.category, product.subcategory, product.price_gel) == (
        "dev_boards",
        "arduino",
        40.0,
    )


def test_llm_fallback_fills_the_gap(catalog):
    """With an LLM, the page without JSON-LD becomes a product with source 'llm'."""
    llm = StubLLM(
        {
            "ExtractedProduct": ExtractedProduct(
                is_product_page=True,
                name="BC547 NPN transistor",
                price=0.3,
                currency="GEL",
                part_numbers=["BC547"],
            )
        }
    )
    status = run_store(STORE, catalog, client=fake_client(shop_routes()), llm=llm)
    assert status.product_count == 2
    transistor = db.get_product(catalog, f"{SHOP}/product/3")
    assert transistor.source == "llm"
    assert transistor.category == "electronic_components" and transistor.part_numbers == ["BC547"]


def test_blocked_store_is_skipped_on_the_next_run(catalog):
    """A bot challenge marks the store blocked; later runs don't contact it unless --recheck."""
    routes = shop_routes()
    routes[f"{SHOP}/"] = make_response(f"{SHOP}/", 403, "<title>Just a moment...</title>")
    assert run_store(STORE, catalog, client=fake_client(routes)).status == "blocked"

    second = fake_client(routes)
    assert run_store(STORE, catalog, client=second).status == "blocked"
    assert second.session.calls == []  # skipped without a single request

    third = fake_client(routes)
    run_store(STORE, catalog, client=third, recheck=True)
    assert third.session.calls  # --recheck tries again


def test_unreachable_store_is_retried_on_the_next_run(catalog):
    """TLS/DNS/connection failures may be temporary, so unlike blocked stores they are retried."""
    routes = {f"{SHOP}/robots.txt": requests.exceptions.SSLError("certificate has expired")}
    status = run_store(STORE, catalog, client=fake_client(routes))
    assert status.status == "unreachable" and "TLS" in status.notes

    again = fake_client(routes)
    run_store(STORE, catalog, client=again)
    assert again.session.calls == [f"{SHOP}/robots.txt"]


def dns_failure() -> requests.exceptions.ConnectionError:
    """The error requests raises when our own network (or DNS) drops out."""
    return requests.exceptions.ConnectionError("Failed to resolve 'shop.ge' (NameResolutionError)")


def test_short_network_outage_mid_run_is_waited_out(catalog):
    """A DNS failure in the middle of a run is paused and retried, not a dead store.

    On 2026-11-21 six stores were marked unreachable in the same minute because our network
    dropped for a moment; a long scrape must survive that.
    """
    routes = shop_routes()
    routes[f"{SHOP}/product/1"] = [dns_failure(), dns_failure(), routes[f"{SHOP}/product/1"]]
    status = run_store(STORE, catalog, client=fake_client(routes))
    assert status.status == "works" and status.product_count == 1


def test_long_outage_keeps_the_products_already_scraped(catalog):
    """An outage that outlasts every pause ends the run as unreachable, but the products
    fetched before it (still waiting in the unsaved batch) are written to the catalog."""
    routes = shop_routes()
    routes[f"{SHOP}/product/3"] = dns_failure()  # fails on every attempt
    status = run_store(STORE, catalog, client=fake_client(routes))
    assert status.status == "unreachable" and "DNS failure" in status.notes
    assert db.get_product(catalog, f"{SHOP}/product/1") is not None
    assert status.product_count == 1


def test_report_replaces_only_the_generated_table(catalog, tmp_path):
    """docs/stores.md keeps its hand-written notes; only the marked table is regenerated."""
    run_store(STORE, catalog, client=fake_client(shop_routes()))
    report = tmp_path / "stores.md"
    report.write_text(
        f"# Stores\n\nManual research notes.\n\n{TABLE_START}\nold table\n{TABLE_END}\n"
    )
    stores = [
        STORE,
        StoreConfig(domain="alta.ge", enabled=False, status="blocked", notes="Cloudflare"),
    ]
    write_report(catalog, report, stores)
    text = report.read_text()
    assert "Manual research notes." in text and "old table" not in text
    assert "| shop.ge | **works** | sitemap | 1 | 67% |" in text
    assert "| alta.ge | blocked | - | - | - | Cloudflare | - |" in text
