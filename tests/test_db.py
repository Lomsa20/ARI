"""Tests for catalog/db.py: upsert by URL, the FTS index, JSON columns, cache and statuses."""

from higgs_agent.catalog import db
from higgs_agent.catalog.models import Product


def make(url: str = "https://pcshop.ge/shop/ram/", price: float = 189.0, **extra) -> Product:
    """A RAM product with sensible defaults; keyword arguments override fields."""
    fields = {
        "store": "pcshop.ge",
        "url": url,
        "name": "Kingston FURY 32GB DDR5",
        "brand": "Kingston",
        "category": "pc_components",
        "subcategory": "ram",
        "price_gel": price,
        "source": "jsonld",
        "part_numbers": ["KF560C36BBEK2-32"],
        "part_numbers_normalized": ["KF560C36BBEK232"],
        "specs": {"capacity": "32 GB"},
    }
    fields.update(extra)
    return Product(**fields)


def test_upsert_updates_by_url(catalog):
    """Re-scraping a page updates its row (new price) instead of adding a duplicate."""
    db.upsert(catalog, [make(price=189.0)])
    db.upsert(catalog, [make(price=179.0, in_stock=False)])
    assert db.count_products(catalog) == 1
    product = db.get_product(catalog, "https://pcshop.ge/shop/ram/")
    assert product.price_gel == 179.0 and product.in_stock is False
    # JSON columns round-trip to lists and dicts.
    assert product.part_numbers == ["KF560C36BBEK2-32"] and product.specs == {"capacity": "32 GB"}


def test_fts_index_stays_in_sync(catalog):
    """The keyword index has exactly one row per product and finds it by part number."""
    db.upsert(catalog, [make(), make(), make(url="https://pcshop.ge/shop/other/")])
    assert catalog.execute("SELECT COUNT(*) FROM products_fts").fetchone()[0] == 2
    hits = catalog.execute(
        "SELECT rowid FROM products_fts WHERE products_fts MATCH ?", ('"KF560C36BBEK232"',)
    ).fetchall()
    assert len(hits) == 2


def test_llm_cache(catalog):
    """Cached LLM results are returned by key; unknown keys give None."""
    assert db.cache_get(catalog, "extract:abc") is None
    db.cache_put(catalog, "extract:abc", '{"name": "x"}')
    assert db.cache_get(catalog, "extract:abc") == '{"name": "x"}'


def test_store_status_round_trip(catalog):
    """The pipeline's per-store result is saved and read back for docs/stores.md."""
    status = db.StoreStatus("pcshop.ge", "works", "sitemap", 4101, 1.0, "", "2026-11-20 10:00")
    db.save_store_status(catalog, status)
    assert db.load_store_statuses(catalog) == {"pcshop.ge": status}
