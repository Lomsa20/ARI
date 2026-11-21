"""Tests for search/keyword.py: request parsing and catalog keyword search."""

import pytest

from higgs_agent.catalog import db
from higgs_agent.catalog.models import Product
from higgs_agent.catalog.normalize import normalize_part_number
from higgs_agent.search.keyword import parse_request, search_catalog


def product(name: str, price: float | None, codes: tuple[str, ...] = (), **extra) -> Product:
    """A catalog product; `codes` become its (normalized) part numbers."""
    return Product(
        store=extra.pop("store", "shop.ge"),
        url=f"https://shop.ge/{abs(hash(name))}",
        name=name,
        category=extra.pop("category", "other"),
        price_gel=price,
        part_numbers=list(codes),
        part_numbers_normalized=[normalize_part_number(c) for c in codes],
        source=extra.pop("source", "jsonld"),
        **extra,
    )


@pytest.fixture
def shop(catalog):
    """A small catalog covering part numbers, GPUs, stock states and Georgian names."""
    db.upsert(
        catalog,
        [
            product("Transistor 2N2222A NPN TO-92", 0.5, ("2N2222A",)),
            product("2N2907 PNP transistor", 0.5, ("2N2907",)),
            product("ESP32-WROOM-32D module", 25.0, ("ESP32-WROOM-32D",)),
            product("MSI GeForce RTX 4060 Ventus 2X 8GB", 1099.0),
            product("Lenovo LOQ laptop RTX 4060 i5", 3299.0),
            product("MSI GeForce RTX 3050 6GB", 849.0),
            product("Gigabyte RTX 4060 Eagle (sold out)", 999.0, in_stock=False),
            product("RTX 4060 price on request", None),
            product("ლეპტოპის ჩანთა 15.6", 60.0),
            product("Laptop Lenovo LOQ (i5-12450HX/RTX4060/16GB)", 3599.0),
        ],
    )
    return catalog


def names(products: list[Product]) -> list[str]:
    """Product names, for readable assertions."""
    return [p.name for p in products]


@pytest.mark.parametrize(
    ("request_text", "budget"),
    [
        ("RTX 4060 under 1500 GEL", 1500.0),
        ("RTX 4060 max 1 500 ₾", 1500.0),
        ("RTX 4060 1500 ლარამდე", 1500.0),  # Georgian: "up to 1500 lari"
        ("მაქსიმუმ 1500 RTX 4060", 1500.0),  # Georgian: "at most 1500"
        ("RTX 4060", None),
        ("RTX 4060 laptop up to 32GB", None),  # a RAM size, not a budget
    ],
)
def test_budget_is_read_in_english_and_georgian(request_text, budget):
    """Users state budgets in both languages; the number must not end up as a keyword."""
    parsed = parse_request(request_text)
    assert parsed.max_price == budget
    assert parsed.keywords[:2] == ["rtx", "4060"]


def test_parse_request_finds_part_numbers_and_drops_stopwords():
    """'I need a cheap ESP32-WROOM-32' -> only the meaningful words, plus the code."""
    parsed = parse_request("I need a cheap ESP32-WROOM-32")
    assert parsed.keywords == ["esp32", "wroom", "32"]
    assert parsed.part_numbers == ["ESP32WROOM32"]


def test_exact_part_number_ranks_first(shop):
    """An exact code match beats keyword matches; 2N2907 must not show up for 2N2222A."""
    result = search_catalog(shop, "2N2222A")
    assert names(result.good) == ["Transistor 2N2222A NPN TO-92"]
    assert result.exact_part_numbers == 1


def test_all_keywords_must_match(shop):
    """'RTX 4060' finds the 4060s, not the RTX 3050; out-of-stock items are left out."""
    found = names(search_catalog(shop, "RTX 4060").good)
    assert "MSI GeForce RTX 4060 Ventus 2X 8GB" in found
    assert "Lenovo LOQ laptop RTX 4060 i5" in found
    assert "MSI GeForce RTX 3050 6GB" not in found
    assert "Gigabyte RTX 4060 Eagle (sold out)" not in found


def test_budget_excludes_expensive_and_unknown_prices(shop):
    """Under 1500 GEL: the 3299 laptop and the 'price on request' card can't qualify."""
    assert names(search_catalog(shop, "RTX 4060 under 1500 GEL").good) == [
        "MSI GeForce RTX 4060 Ventus 2X 8GB"
    ]


def test_partial_matches_miss_at_most_one_keyword(shop):
    """'MSI RTX 4060 Gaming X': nothing has all four words; the MSI 4060 misses only one."""
    result = search_catalog(shop, "MSI RTX 4060 Gaming X")
    assert result.good == []
    assert names(result.partial) == ["MSI GeForce RTX 4060 Ventus 2X 8GB"]


def test_short_requests_get_no_noise_partials(shop):
    """'RTX 9090' (2 keywords): an RTX 3050 shares only 'rtx', which is noise, not a match."""
    result = search_catalog(shop, "RTX 9090")
    assert result.good == [] and result.partial == []


def test_georgian_word_endings(shop):
    """'ლეპტოპი' (a laptop) must find 'ლეპტოპის ჩანთა' (a laptop's bag): endings differ."""
    assert names(search_catalog(shop, "ლეპტოპი ჩანთა").good) == ["ლეპტოპის ჩანთა 15.6"]


def test_spaced_query_finds_glued_codes(shop):
    """'RTX 4060' must also find a name that writes it as one word ('.../RTX4060/...')."""
    assert "Laptop Lenovo LOQ (i5-12450HX/RTX4060/16GB)" in names(
        search_catalog(shop, "RTX 4060").good
    )
