"""Tests for catalog/normalize.py: prices, part numbers, URLs, group keys, draft -> product."""

import logging

import pytest

from higgs_agent.catalog.models import ProductDraft, product_id
from higgs_agent.catalog.normalize import (
    build_product,
    canonical_url,
    display_name,
    group_key,
    normalize_part_number,
    parse_price,
    part_numbers_in_text,
    price_in_gel,
    query_part_numbers,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1 299,00 ₾", 1299.0),  # the spec's example: space thousands, comma decimals
        ("1999.00", 1999.0),
        (1999, 1999.0),
        ("1,299", 1299.0),  # comma as thousands separator
        ("1.299,00", 1299.0),  # European style
        ("45 GEL", 45.0),
        ("0.00", None),  # zero is "no price", not a free product
        (None, None),
        (True, None),  # booleans are not prices, even though bool is an int subclass
    ],
)
def test_price_normalization(raw, expected):
    """Stores write prices in many formats; all must become the same GEL number."""
    assert parse_price(raw) == expected


def test_non_gel_price_is_stored_as_unknown(caplog):
    """A price in another currency is not converted: stored as None and logged for review."""
    with caplog.at_level(logging.WARNING):
        assert price_in_gel("100", "USD", url="https://x.ge/p") is None
    assert "non-GEL price" in caplog.text
    # A missing currency means GEL: every store in scope is Georgian.
    assert price_in_gel("100", None, url="https://x.ge/p") == 100.0
    assert price_in_gel("100", "₾", url="https://x.ge/p") == 100.0


def test_part_number_normalization():
    """Matching form: uppercase, no spaces or hyphens, so user spelling doesn't matter."""
    assert normalize_part_number("esp32-wroom-32") == "ESP32WROOM32"
    assert normalize_part_number("2N 2222a") == "2N2222A"


def test_part_numbers_in_names_skip_units_and_standards():
    """Sizes (64GB) and standards (DDR5) mix letters and digits too but aren't part numbers."""
    assert part_numbers_in_text("Team T-CREATE 64GB (2 x 32GB) DDR5 6400Mhz") == []
    assert part_numbers_in_text("Transistor 2N2222A NPN") == ["2N2222A"]
    assert part_numbers_in_text("Beelink SER5 Max R7-7735U") == ["SER5", "R7-7735U"]


def test_query_part_numbers_join_split_codes():
    """Users type codes with spaces; neighbouring tokens are joined, but never across units."""
    assert "ESP32WROOM32" in query_part_numbers("esp32 wroom 32")
    assert "RTX4060" in query_part_numbers("RTX 4060 laptop")
    assert query_part_numbers("ESP32-WROOM-32") == ["ESP32WROOM32"]
    assert query_part_numbers("1TB SSD 10x") == []


def test_canonical_url_removes_tracking_only():
    """Tracking parameters create duplicate URLs; product parameters must survive."""
    url = "https://Shop.ge/p/1?utm_source=fb&fbclid=abc#reviews"
    assert canonical_url(url) == "https://shop.ge/p/1"
    assert (
        canonical_url("https://dac.ge/en/?product=4942&utm_medium=x")
        == "https://dac.ge/en/?product=4942"
    )


def test_group_key_prefers_manufacturer_code_over_name():
    """Same MPN in two stores -> same group, even if the names differ; SKUs are never used."""
    a = group_key("Gembird", ["KB-WPS-03"], "Gembird KB-WPS-03 Slim Wireless Black")
    b = group_key("GEMBIRD", ["KBWPS03"], "Gembird keyboard KB-WPS-03")
    assert a == b == "gembird|KBWPS03"
    # Without an MPN: the codes in the name, sorted, so word order doesn't matter.
    assert group_key("Beelink", [], "Beelink SER5 Max R7-7735U") == group_key(
        "beelink", [], "Mini PC R7-7735U SER5"
    )


def test_build_product_from_draft():
    """Draft -> Product: price parsed, codes collected in order, specs and category kept."""
    draft = ProductDraft(
        name="Gembird KB-WPS-03 Slim Wireless Black",
        price="59,00 ₾",
        currency="GEL",
        original_price="79",
        in_stock=True,
        brand="Gembird",
        part_numbers=["KB-WPS-03"],
        sku="I38907",
        breadcrumbs=["Peripherals", "Keyboards"],
    )
    url = "https://pcshop.ge/shop/gembird-kb-wps-03/?utm_source=x"
    product = build_product(
        draft,
        url=url,
        store="pcshop.ge",
        source="jsonld",
        category="peripherals",
        subcategory="keyboard",
    )
    assert product is not None
    assert product.url == "https://pcshop.ge/shop/gembird-kb-wps-03/"
    assert product.id == product_id(product.url)
    assert (product.price_gel, product.original_price_gel) == (59.0, 79.0)
    assert product.part_numbers == ["KB-WPS-03", "I38907"]  # MPN first, then SKU
    assert product.part_numbers_normalized == ["KBWPS03", "I38907"]
    assert product.specs["store_category"] == "Peripherals > Keyboards"
    assert product.group_key == "gembird|KBWPS03"


def test_size_combos_and_spec_classes_are_not_part_numbers():
    """'2x16GB', 'CL36' or 'AX3000' describe specs; real models like 'AX55' stay."""
    assert part_numbers_in_text("Kingston FURY 32GB (2x16GB) DDR5 6000MHz CL36") == []
    assert part_numbers_in_text("Beelink EQR6 R5-6600H 16GB/500GB") == ["EQR6", "R5-6600H"]
    assert part_numbers_in_text("TP-Link Archer AX55 AX3000") == ["AX55"]


def test_brand_and_mpn_come_from_the_spec_table_when_json_ld_lacks_them():
    """pcshop.ge's JSON-LD has no brand or MPN, but its spec table does."""
    draft = ProductDraft(
        name="Kingston FURY Beast 32GB",
        price=2299,
        sku="I38744",
        specs={"Brand": "Kingston", "Part Number": "KF568C34BWEAK2-32", "Barcode": "740617342871"},
    )
    product = build_product(
        draft,
        url="https://pcshop.ge/p",
        store="pcshop.ge",
        source="jsonld",
        category="pc_components",
        subcategory="ram",
    )
    assert product.brand == "Kingston"
    assert product.part_numbers[:2] == ["KF568C34BWEAK2-32", "I38744"]
    assert product.group_key == "kingston|KF568C34BWEAK232"


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("PS2 mouse interface socket (7106)L", "PS2 mouse interface socket"),  # edisonstore.ge
        ("Arduino Uno+usb (137)", "Arduino Uno+usb"),
        ("Apple MacBook Air 13 (2024)", "Apple MacBook Air 13 (2024)"),  # a year stays
        ("Resistor 1W (5%) 10K", "Resistor 1W (5%) 10K"),  # not at the end: kept
    ],
)
def test_display_name_drops_trailing_store_ids(name, shown):
    """Store item numbers like "(7106)L" mean nothing to people; years must survive."""
    assert display_name(name) == shown
