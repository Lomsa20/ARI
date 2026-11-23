"""Tests for scrapers/selectors.py (CSS-selector extraction for stores without JSON-LD)
and the item condition (new / used / refurbished / open box) through to grouping."""

import gzip
import json
from pathlib import Path

import pytest
from test_keyword import product

from higgs_agent.catalog import db
from higgs_agent.catalog.grouping import Listing, compatible
from higgs_agent.catalog.normalize import build_product, normalize_condition
from higgs_agent.config import ExtractRules, load_stores
from higgs_agent.scrapers.jsonld import extract_jsonld
from higgs_agent.scrapers.selectors import extract_html, extract_product

FIXTURES = Path(__file__).parent / "fixtures"
STORES = {s.domain: s for s in load_stores()}


def fixture(store: str, number: int = 1) -> tuple[str, str]:
    """(html, url) of a saved real page."""
    folder = FIXTURES / store
    html = gzip.decompress((folder / f"product{number}.html.gz").read_bytes()).decode("utf-8")
    return html, (folder / f"product{number}.url").read_text().strip()


# ===== Real pages =====
def test_itworks_page_read_with_selectors():
    """itworks.ge has no JSON-LD: the selectors in config/stores.yaml read the name (its
    category prefix "ვიდეობარათი: " removed), price, old price, stock by branch (✓ in one
    branch = in stock), condition, article code, image and breadcrumbs."""
    html, url = fixture("itworks.ge")
    assert extract_jsonld(html, url) is None
    draft, source = extract_product(html, url, STORES["itworks.ge"])
    assert source == "html"
    assert (draft.name, draft.price, draft.original_price) == (
        "MSI RTX 5060 Ventus 2X V1 8GB",
        "1579",
        "1630",
    )
    assert draft.in_stock is True and normalize_condition(draft.condition) == "new"
    assert draft.sku == "8049" and draft.image_url.startswith(
        "https://itworks.ge/images/shopProducts/"
    )
    assert draft.breadcrumbs[-1] == "ვიდეო ბარათები - GPU"


def test_pclion_page_read_with_selectors():
    """pclion.ge (OpenCart): price from data-value, sold out from the disabled button,
    brand and condition from the spec table ("გახსნილი ყუთი" = open box)."""
    html, url = fixture("pclion.ge")
    draft, source = extract_product(html, url, STORES["pclion.ge"])
    assert source == "html" and draft.price == "2500.0000"
    assert draft.in_stock is False and draft.brand == "Asus"
    assert normalize_condition(draft.condition) == "open_box"
    product_ = build_product(
        draft,
        url=url,
        store="pclion.ge",
        source="html",
        category="pc_components",
        subcategory="gpu",
    )
    assert product_.price_gel == 2500.0 and product_.condition == "open_box"
    assert product_.group_key.endswith("|open_box")  # never grouped with new cards


def test_a_page_without_name_or_price_is_not_a_product():
    """A category page has no product title or price: no draft (not a fake product)."""
    rules = ExtractRules(name="h1.product-title", price=".price@data-value")
    assert (
        extract_html("<html><body><h1>Video cards</h1></body></html>", "https://x.ge/c", rules)
        is None
    )


# ===== Condition =====
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://schema.org/UsedCondition", "used"),
        ("http://schema.org/NewCondition", "new"),
        ("https://schema.org/RefurbishedCondition", "refurbished"),
        ("ახალი", "new"),
        ("მეორადი", "used"),
        ("გახსნილი ყუთი", "open_box"),
        ("Like new", "used"),
        (None, None),
    ],
)
def test_condition_words(raw, expected):
    """schema.org values, English and Georgian words map to four conditions."""
    assert normalize_condition(raw) == expected


def test_jsonld_item_condition_on_the_offer():
    """breezy.ge states UsedCondition on the offer; it reaches the product."""
    data = {
        "@type": "Product",
        "name": "Apple iPhone 13 128GB",
        "offers": {
            "price": "999",
            "priceCurrency": "GEL",
            "itemCondition": "https://schema.org/UsedCondition",
        },
    }
    html = f'<script type="application/ld+json">{json.dumps(data)}</script>'
    draft = extract_jsonld(html, "https://breezy.ge/en/smartphone/x")
    p = build_product(
        draft,
        url="https://breezy.ge/x",
        store="breezy.ge",
        source="jsonld",
        category="phones_and_accessories",
        subcategory="smartphone",
    )
    assert p.condition == "used" and p.group_key.endswith("|used")


def test_used_and_new_listings_never_group():
    """Cross-store matching keeps a used listing out of the new product's group."""
    new = Listing(
        "a",
        "pcshop.ge",
        "iPhone 13 MLPF3",
        "apple",
        "phones_and_accessories",
        "a",
        999.0,
        {"MLPF3"},
    )
    used = Listing(
        "b",
        "breezy.ge",
        "iPhone 13 MLPF3",
        "apple",
        "phones_and_accessories",
        "b",
        899.0,
        {"MLPF3"},
        "used",
    )
    assert compatible(new, Listing(**{**new.__dict__, "id": "c", "store": "zoommer.ge"}))
    assert not compatible(new, used)


def test_an_old_catalog_gets_the_condition_column(tmp_path):
    """A catalog created before the condition column is migrated when opened."""
    path = tmp_path / "old.db"
    conn = db.connect(path)
    conn.execute("ALTER TABLE products DROP COLUMN condition")
    conn.close()
    conn = db.connect(path)
    db.upsert(conn, [product("x", 1.0).model_copy(update={"condition": "used"})])
    assert conn.execute("SELECT condition FROM products").fetchone()[0] == "used"
