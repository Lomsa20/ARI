"""Tests for the search's scope (search/hybrid.py request_scope): a request for a kind of
product shows only that kind. "ვიდეო ბარათი 2000 ლარამდე" (graphics cards under 2000)
showed phones and cameras whose specs mention "video" and "card" (2026-11-24); "RTX 5060"
showed laptops and PCs with one inside; "PC with RTX 3060" should show PCs."""

import pytest
from test_keyword import product

from higgs_agent.catalog import db
from higgs_agent.search.hybrid import hybrid_search, request_scope
from higgs_agent.search.keyword import Filters, filter_sql
from higgs_agent.search.synonyms import concepts_with_synonyms


@pytest.fixture
def shop(catalog):
    """Graphics cards, a phone and an SD card whose specs say "video" and "card", a
    laptop and a PC with an RTX inside, a mouse, an SSD."""
    gpu = {"category": "pc_components", "subcategory": "gpu"}
    db.upsert(catalog, [
        product("MSI GeForce RTX 5060 Ventus 8GB", 1599.0, **gpu),
        product("Gigabyte Radeon RX 9060 XT 16GB", 1450.0, **gpu),
        product("ASUS Dual GeForce RTX 3060 12GB", 900.0, in_stock=False, **gpu),
        product("HMD 105 4G Dual Sim", 119.0, category="phones_and_accessories", subcategory="smartphone",
                specs={"ვიდეო": "HD ვიდეო ჩაწერა", "მეხსიერების ბარათი": "microSD"}),
        product("SanDisk 64GB Extreme SD card 4K video", 119.0, category="pc_components", subcategory="storage"),
        product("Lenovo LOQ 15 RTX 5060 laptop", 3999.0, category="computers", subcategory="laptop"),
        product("Gladius 5 Ryzen 5 5500 RTX 3060 RAM 16GB SSD 480GB", 1940.0, category="computers", subcategory="desktop"),
        product("Gladius 7 Ryzen 7 RTX 3060 RAM 32GB SSD 1TB", 2600.0, category="computers", subcategory="desktop"),
        product("Logitech wireless computer mouse M185", 39.0, category="peripherals", subcategory="mouse"),
        product("Kingston NV3 1TB NVMe SSD", 189.0, category="pc_components", subcategory="storage"),
    ])  # fmt: skip
    return catalog


def kinds(result) -> set[str]:
    """The categories/subcategories of a search's hits."""
    return {f"{h.product.category}/{h.product.subcategory}" for h in result.hits}


def test_a_product_type_shows_only_that_type(shop):
    """ "ვიდეო ბარათი 2000 ლარამდე": only graphics cards, not the phone or SD card whose
    specs mention "video" and "card" (the regression)."""
    result = hybrid_search(shop, "ვიდეო ბარათი 2000 ლარამდე", vectors=None)
    assert result.good and kinds(result) == {"pc_components/gpu"}


def test_a_chip_alone_means_the_part(shop):
    """ "RTX 5060": the graphics card, not the laptop with one inside."""
    result = hybrid_search(shop, "RTX 5060", vectors=None)
    assert [h.product.name for h in result.hits] == ["MSI GeForce RTX 5060 Ventus 8GB"]


def test_out_of_stock_parts_stay_parts(shop):
    """ "RTX 3060": the only card is out of stock; the answer says so and shows the card,
    not the PCs that contain one."""
    result = hybrid_search(shop, "RTX 3060", vectors=None)
    assert result.kind == "out_of_stock" and kinds(result) == {"pc_components/gpu"}


@pytest.mark.parametrize(
    "request_", ["pc with rtx 3060 under 2000", "კომპიუტერი RTX 3060 2000 ლარამდე"]
)
def test_a_computer_with_a_part(shop, request_):
    """ "PC with RTX 3060 under 2000": PCs whose title names the chip, within the budget;
    the part word isn't required (a PC's title doesn't say "GPU")."""
    result = hybrid_search(shop, request_, vectors=None)
    assert [h.product.name for h in result.hits] == [
        "Gladius 5 Ryzen 5 5500 RTX 3060 RAM 16GB SSD 480GB"
    ]


def test_a_laptop_with_a_chip(shop):
    """ "RTX 5060 laptop": laptops only."""
    assert kinds(hybrid_search(shop, "RTX 5060 laptop", vectors=None)) == {"computers/laptop"}


@pytest.mark.parametrize(
    ("request_", "expected"),
    [
        ("SSD for laptop", "pc_components/storage"),  # "for laptop" is context, not the product
        ("computer mouse", "peripherals/mouse"),  # an accessory noun after "computer"
    ],
)
def test_container_words_that_describe_another_product(shop, request_, expected):
    """A container word that only describes the product doesn't make it a computer."""
    assert kinds(hybrid_search(shop, request_, vectors=None)) == {expected}


def test_no_match_in_the_scope_falls_back_to_the_usual_search(shop):
    """A kind with nothing filed in it (a product filed wrongly): the usual search runs."""
    required = ["ssd"]
    targets, _ = request_scope(required, concepts_with_synonyms(required))
    assert targets == ["pc_components/storage"]
    shop.execute(
        "UPDATE products SET category = 'other', subcategory = NULL WHERE name LIKE 'Kingston%'"
    )
    shop.commit()
    result = hybrid_search(shop, "Kingston SSD", vectors=None)
    assert result.good and result.hits[0].product.name.startswith("Kingston")


def test_the_pages_category_filter_wins(shop):
    """A category chosen on the page is the scope; the search doesn't override it."""
    result = hybrid_search(
        shop, "RTX 5060", filters=Filters(categories=["computers"]), vectors=None
    )
    assert kinds(result) == {"computers/laptop"}


def test_filters_take_category_and_subcategory():
    """filter_sql accepts "category" and "category/subcategory" targets."""
    where, args = filter_sql(Filters(categories=["pc_components/gpu", "computers"]))
    assert "(p.category = ? AND p.subcategory = ?) OR (p.category = ?)" in where
    assert args[-3:] == ["pc_components", "gpu", "computers"]
