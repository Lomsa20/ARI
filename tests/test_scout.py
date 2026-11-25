"""Tests for Scout (docs/scout-spec.md), build step 1: its tables, and the existing catalog
linked to them. An in-memory catalog; no network, no model."""

from test_keyword import product

from higgs_agent.catalog import db
from higgs_agent.config import StoreConfig
from higgs_agent.scout.schema import ensure_schema, link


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
