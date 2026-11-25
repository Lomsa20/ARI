"""Tests for Scout (docs/scout-spec.md): step 1, its tables and the existing catalog linked
to them; step 2, the recipe runner (ingest, refresh). An in-memory catalog, fake store
pages (conftest.FakeSession); no network, no model."""

import pytest
from conftest import FakeSession
from test_keyword import product

from higgs_agent.catalog import db
from higgs_agent.catalog.models import Product
from higgs_agent.config import StoreConfig
from higgs_agent.scout.recipe import Recipe, latest_recipe, save_recipe
from higgs_agent.scout.runner import run_recipe
from higgs_agent.scout.schema import ensure_schema, link
from higgs_agent.scrapers.http import PoliteClient


def test_schema_adds_tables_and_product_columns_once(catalog):
    """The three tables and the new products columns appear; a second run adds nothing
    (ALTER TABLE only for missing columns)."""
    added = ensure_schema(catalog)
    assert added == [
        "store_id",
        "origin",
        "first_seen",
        "last_seen",
        "price_checked_at",
        "missing_runs",
    ]
    tables = {r[0] for r in catalog.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"stores", "recipes", "scout_runs"} <= tables
    assert ensure_schema(catalog) == []


def test_link_seeds_stores_and_links_every_product(catalog):
    """Seed stores come from the config (enabled = approved, disabled = rejected with its
    reason), queued and vetted domains from the discovery queue, and every product gets
    its store_id, origin "seed" and its seen times; running it again changes nothing."""
    db.upsert(catalog, [
        product("MSI RTX 5060", 1599.0, store="pcshop.ge"),
        product("HDMI cable", 12.0, store="chip.ge"),
        product("Old listing", 50.0, store="gone.ge"),  # a store no longer in the config
    ])  # fmt: skip
    db.add_candidate(catalog, "newshop.ge", "web-form")
    db.add_candidate(catalog, "bad.ge", 'ddgs: "laptop"')
    db.update_candidate(catalog, "bad.ge", "failed", "only 3 product URLs found")
    config = [
        StoreConfig(domain="pcshop.ge"),
        StoreConfig(domain="chip.ge"),
        StoreConfig(
            domain="alta.ge", enabled=False, status="blocked", notes="Cloudflare challenge"
        ),
        StoreConfig(domain="veli.store", notes="products rendered by JavaScript"),  # 0 products
    ]
    report = link(catalog, config)
    stores = {r["domain"]: dict(r) for r in catalog.execute("SELECT * FROM stores")}
    assert (
        stores["pcshop.ge"]["status"] == "approved" and stores["pcshop.ge"]["found_via"] == "seed"
    )
    assert stores["alta.ge"]["status"] == "rejected"
    assert stores["alta.ge"]["qualify_reason"] == "blocked: Cloudflare challenge"
    assert (
        stores["newshop.ge"]["status"] == "candidate"
        and stores["newshop.ge"]["found_via"] == "web-form"
    )
    assert (
        stores["bad.ge"]["status"] == "rejected"
        and "3 product URLs" in stores["bad.ge"]["qualify_reason"]
    )
    assert stores["gone.ge"]["status"] == "approved"
    # Enabled, but nothing read: broken (Scout learns it again), with the known reason.
    assert stores["veli.store"]["status"] == "broken"
    assert stores["veli.store"]["qualify_reason"] == "products rendered by JavaScript"
    assert report.products_linked == 3 and report.unlinked == 0
    assert report.products_by_origin == {"seed": 3}
    row = catalog.execute(
        "SELECT p.store_id, s.domain, p.first_seen, p.scraped_at FROM products p "
        "JOIN stores s ON s.id = p.store_id WHERE p.name = 'MSI RTX 5060'"
    ).fetchone()
    assert row["domain"] == "pcshop.ge" and row["first_seen"] == row["scraped_at"]

    again = link(catalog, config)
    assert (again.stores_added, again.products_linked, again.seen_filled) == (0, 0, 0)


def test_the_scraper_still_writes_products_after_the_migration(catalog):
    """The nightly scrape (db.upsert) doesn't know the new columns: a new product gets the
    defaults (origin seed) and the next link() gives it its store."""
    link(catalog, [StoreConfig(domain="pcshop.ge")])
    db.upsert(catalog, [product("New GPU", 999.0, store="pcshop.ge")])
    assert catalog.execute("SELECT origin, store_id FROM products").fetchone()[:] == ("seed", None)
    assert link(catalog, [StoreConfig(domain="pcshop.ge")]).products_linked == 1


# ===== Build step 2: the recipe runner (ingest, refresh), code only =====
SHOP = "https://shop.ge"


def shop_page(name: str, price: str, image: str | None = "https://shop.ge/img/1.jpg") -> str:
    """A product page the selector recipe can read: name, price, stock, picture."""
    img = f'<a class="fancybox shown"><img src="{image}"></a>' if image else ""
    return (
        f"<html><body><h1>ვიდეობარათი: {name}</h1>"
        f'<div id="current-price"><span class="amount">{price}</span></div>{img}'
        '<div id="stock-by-branches-container"><span class="in-stock">✓</span></div>'
        "</body></html>"
    )


def shop_routes(products: dict[int, str], robots_extra: str = "") -> dict[str, str]:
    """robots.txt (with its sitemap), the home page, the sitemap and the product pages."""
    urls = "".join(f"<url><loc>{SHOP}/p/{n}</loc></url>" for n in products)
    return {
        f"{SHOP}/robots.txt": f"User-agent: *\n{robots_extra}Sitemap: {SHOP}/sitemap.xml\n",
        f"{SHOP}/": "<html><body>shop</body></html>",
        f"{SHOP}/sitemap.xml": f'<?xml version="1.0"?><urlset>{urls}</urlset>',
        **{f"{SHOP}/p/{n}": page for n, page in products.items()},
    }


RECIPE = Recipe(
    store="shop.ge",
    product_urls={"url_pattern": r"/p/\d+"},
    extract={"method": "selectors", "selectors": {
        "name": "h1", "name_strip": r"^[^:]{1,40}:\s*", "price": "#current-price .amount",
        "in_stock": "#stock-by-branches-container .in-stock", "image": "a.fancybox.shown img@src",
    }},
)  # fmt: skip


@pytest.fixture
def shop(catalog):
    """shop.ge approved in Scout's stores, with the hand-written selector recipe. (Seeded
    with no products it starts "broken"; approved here, as the admin page will.)"""
    link(catalog, [StoreConfig(domain="shop.ge")])
    catalog.execute("UPDATE stores SET status = 'approved' WHERE domain = 'shop.ge'")
    store_id = catalog.execute("SELECT id FROM stores WHERE domain = 'shop.ge'").fetchone()[0]
    assert save_recipe(catalog, store_id, RECIPE) == 1
    return catalog


def run(conn, routes, step="ingest", **kwargs):
    """run_recipe with a fake session (no network); returns (report, the session)."""
    session = FakeSession(routes)
    return run_recipe(
        conn, "shop.ge", step=step, client=PoliteClient(session=session), **kwargs
    ), session


def test_ingest_follows_the_recipe_and_validates(shop):
    """Ingest reads every listed page with the recipe's selectors, keeps the valid
    products (origin scout, linked to the store), skips the rest by reason, and logs a
    scout_runs row with no model call."""
    pages = {n: shop_page(f"MSI RTX 50{n}0", f"{1000 + n} ₾") for n in range(1, 5)}
    pages[5] = shop_page("No picture", "99", image=None)
    report, _ = run(shop, shop_routes(pages))
    assert (report.found, report.fetched, report.valid, report.added) == (5, 5, 4, 4)
    assert report.skipped == {"no absolute image URL": 1}
    assert report.success_rate == 0.8 and report.status == "approved" and report.model_calls == 0
    rows = shop.execute(
        "SELECT name, price_gel, origin, store_id, in_stock FROM products ORDER BY name"
    ).fetchall()
    assert [r["name"] for r in rows][:2] == [
        "MSI RTX 5010",
        "MSI RTX 5020",
    ]  # "ვიდეობარათი:" stripped
    assert {r["origin"] for r in rows} == {"scout"} and all(r["store_id"] for r in rows)
    run_row = shop.execute(
        "SELECT step, found, added, model_calls, finished_at FROM scout_runs"
    ).fetchone()
    assert run_row[:4] == ("ingest", 5, 4, 0) and run_row[4]
    assert latest_recipe(shop, rows[0]["store_id"])[1].store == "shop.ge"


def test_refresh_updates_prices_and_marks_vanished_products_out_of_stock(shop):
    """A refresh writes a changed price; a product the store no longer lists counts one
    missing run per full refresh and goes out of stock at the third (never deleted)."""
    pages = {n: shop_page(f"MSI RTX 50{n}0", f"{1000 + n}") for n in range(1, 5)}
    run(shop, shop_routes(pages))
    pages[1] = shop_page("MSI RTX 5010", "950")  # a new price
    gone = pages.pop(4)  # no longer in the sitemap
    assert gone
    for attempt in range(1, 4):
        report, _ = run(shop, shop_routes(pages), step="refresh")
        assert report.missing == 1
        assert report.updated == (1 if attempt == 1 else 0)
    assert report.marked_out == 1
    row = shop.execute(
        "SELECT in_stock, missing_runs FROM products WHERE url = ?", (f"{SHOP}/p/4",)
    ).fetchone()
    assert (row["in_stock"], row["missing_runs"]) == (0, 3)
    price = shop.execute(
        "SELECT price_gel FROM products WHERE url = ?", (f"{SHOP}/p/1",)
    ).fetchone()[0]
    assert price == 950.0 and shop.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 4


def test_a_limited_run_never_marks_products_missing(shop):
    """A demo run reads part of the store: it can't tell what vanished, so it doesn't."""
    pages = {n: shop_page(f"MSI RTX 50{n}0", "1000") for n in range(1, 5)}
    run(shop, shop_routes(pages))
    report, _ = run(shop, shop_routes({1: pages[1], 2: pages[2]}), step="refresh", limit=1)
    assert report.missing == 0


def test_a_recipe_that_reads_nothing_makes_the_store_broken(shop):
    """Below 80% valid pages the store goes to "broken" (back to Learn), with the reason;
    a product the nightly scrape added stays origin "seed" when Scout re-reads it."""
    seed = Product(store="shop.ge", url=f"{SHOP}/p/1", name="MSI RTX 5010", category="other",
                   price_gel=1001.0, source="html")  # fmt: skip
    db.upsert(shop, [seed])
    pages = {1: shop_page("MSI RTX 5010", "1001"), 2: "<html><h1>changed layout</h1></html>"}
    report, _ = run(shop, shop_routes(pages))
    assert report.status == "broken" and report.success_rate == 0.5
    status, reason = shop.execute(
        "SELECT status, qualify_reason FROM stores WHERE domain = 'shop.ge'"
    ).fetchone()
    assert status == "broken" and "read 1/2 pages" in reason
    assert (
        shop.execute("SELECT origin FROM products WHERE url = ?", (f"{SHOP}/p/1",)).fetchone()[0]
        == "seed"
    )
    with pytest.raises(ValueError, match="not an approved store"):
        run(shop, shop_routes(pages))


def test_a_path_robots_txt_disallows_is_never_fetched(shop):
    """robots.txt says Disallow: /p/2; the sitemap lists it, but discovery drops it from
    the list, so it is never requested (the fetch would refuse it too)."""
    pages = {n: shop_page(f"MSI RTX 50{n}0", "1000") for n in range(1, 6)}
    report, session = run(shop, shop_routes(pages, robots_extra="Disallow: /p/2\n"))
    assert f"{SHOP}/p/2" not in session.calls
    assert (report.found, report.valid, report.errors) == (4, 4, 0)


def test_prices_in_another_currency_are_skipped():
    """A product priced in dollars is skipped with its currency as the reason."""
    from higgs_agent.catalog.models import ProductDraft
    from higgs_agent.catalog.normalize import build_product
    from higgs_agent.scout.runner import validate

    draft = ProductDraft(name="GPU", price="500", currency="USD", image_url="https://shop.ge/i.jpg")
    built = build_product(draft, url=f"{SHOP}/p/1", store="shop.ge", source="html",
                          category="other", subcategory=None)  # fmt: skip
    assert validate(built, draft, "shop.ge") == "currency USD"
