"""Tests for search/hybrid.py: a vague or misspelled request still finds related products.

The catalog is a small in-memory one; the meaning-based list comes from a fake vector
index (no Ollama, no Chroma), so every test runs offline.
"""

import pytest
from test_keyword import product

from higgs_agent.catalog import db
from higgs_agent.search.hybrid import hybrid_search
from higgs_agent.search.keyword import Filters


@pytest.fixture
def shop(catalog):
    """GPUs, an Arduino, a Georgian-named transistor, a laptop and a hidden chandelier."""
    items = [
        product("MSI GeForce RTX 5060 Ventus 2X 8GB", 1599.0, category="pc_components", subcategory="gpu", store="pcshop.ge"),
        product("Gigabyte GeForce RTX 5060 Gaming OC 8GB", 1749.0, category="pc_components", subcategory="gpu", store="pcshop.ge"),
        product("ASUS GeForce RTX 4060 Dual 8GB", 1199.0, category="pc_components", subcategory="gpu", store="comphouse.ge", in_stock=False),
        product("Laptop Lenovo LOQ (i5-12450HX/RTX4060/16GB)", 3599.0, category="computers", subcategory="laptop", store="megatechnica.ge"),
        product("Arduino Uno R3 (ATmega328P)", 27.0, category="dev_boards", subcategory="arduino", store="edisonstore.ge"),
        product("ბიპოლარული NPN ტრანზისტორი BC547", 0.3, ("BC547",), category="electronic_components", subcategory="transistor", store="edisonstore.ge"),
        product("Transistor 2N2222A NPN TO-92", 0.5, ("2N2222A",), category="electronic_components", subcategory="transistor", store="edisonstore.ge"),
        product("Crystal chandelier with RTX-style lights", 300.0, category="out_of_scope", store="elshop.ge"),
    ]  # fmt: skip
    db.upsert(catalog, items)
    return catalog


def names(result):
    """Product names of a result, for readable assertions."""
    return [p.name for p in result.products]


class FakeVectors:
    """A vector index stand-in: returns canned product ids for a query, nearest first."""

    def __init__(self, catalog, answers):
        """answers: query text -> product names (turned into ids via the catalog)."""
        self.ids = {r["name"]: r["id"] for r in catalog.execute("SELECT id, name FROM products")}
        self.answers = answers
        self.queries = []

    def search(self, query, k=50):
        """Record the query; return the ids of the canned names."""
        self.queries.append(query)
        return [self.ids[n] for n in self.answers.get(query, [])]


def test_glued_and_spaced_model_codes_are_the_same(shop):
    """'rtx4060' must find names written 'RTX 4060', and 'RTX 4060' names written 'RTX4060'.
    A chip alone means the part (2026-11-24, the user's rule): the graphics card, not the
    laptop with one inside; "laptop" in the request finds the laptop."""
    glued = names(
        hybrid_search(shop, "rtx4060", vectors=None, filters=Filters(in_stock_only=False))
    )
    spaced = names(
        hybrid_search(shop, "RTX 4060", vectors=None, filters=Filters(in_stock_only=False))
    )
    assert set(glued) == set(spaced) == {"ASUS GeForce RTX 4060 Dual 8GB"}
    laptop = names(
        hybrid_search(shop, "rtx4060 laptop", vectors=None, filters=Filters(in_stock_only=False))
    )
    assert "Laptop Lenovo LOQ (i5-12450HX/RTX4060/16GB)" in laptop


def test_typo_is_corrected_and_suggested(shop):
    """'arduno uno' finds the Arduino and offers 'did you mean "arduino uno"?'."""
    result = hybrid_search(shop, "arduno uno", vectors=None)
    assert result.good and names(result) == ["Arduino Uno R3 (ATmega328P)"]
    assert result.did_you_mean == "arduino uno"
    assert result.note.startswith('Did you mean "arduino uno"?')


def test_georgian_synonym_finds_products_by_category(shop):
    """'ვიდეო ბარათი' (graphics card) appears in no name; the synonym's category finds GPUs."""
    found = names(hybrid_search(shop, "ვიდეო ბარათი", vectors=None))
    assert "MSI GeForce RTX 5060 Ventus 2X 8GB" in found
    assert "Laptop Lenovo LOQ (i5-12450HX/RTX4060/16GB)" not in found


def test_english_word_finds_georgian_named_product(shop):
    """'transistor BC547' must find 'ბიპოლარული NPN ტრანზისტორი BC547' (exact code first)."""
    result = hybrid_search(shop, "transistor BC547", vectors=None)
    assert names(result)[0] == "ბიპოლარული NPN ტრანზისტორი BC547"
    assert result.kind == "exact"


def test_cheap_graphics_card_for_gaming_ranks_by_price(shop):
    """A vague request: 'graphics card' -> GPUs (synonym); 'for gaming' is context, so the
    card that also says Gaming comes first; 'cheap' orders the rest by price."""
    result = hybrid_search(shop, "cheap graphics card for gaming", vectors=None)
    assert names(result) == [
        "Gigabyte GeForce RTX 5060 Gaming OC 8GB",
        "MSI GeForce RTX 5060 Ventus 2X 8GB",  # the out-of-stock 4060 is hidden
    ]


def test_use_words_rank_but_are_not_required(catalog):
    """'SSD for a laptop': SSD names rarely say 'laptop', so 'laptop' only ranks. Georgian
    '-თვის' ("for") works the same way."""
    db.upsert(
        catalog,
        [
            product(
                "Samsung 990 EVO SSD 1TB NVMe",
                259.0,
                category="pc_components",
                subcategory="storage",
            ),
            product(
                "Kingston A400 SSD 480GB 2.5 for laptop and PC",
                99.0,
                category="pc_components",
                subcategory="storage",
            ),
        ],
    )
    result = hybrid_search(catalog, "SSD for a laptop", vectors=None)
    assert result.kind == "match"
    assert names(result) == [
        "Kingston A400 SSD 480GB 2.5 for laptop and PC",
        "Samsung 990 EVO SSD 1TB NVMe",
    ]
    assert hybrid_search(catalog, "SSD ლეპტოპისთვის", vectors=None).kind == "match"


def test_products_in_the_synonym_category_rank_first(catalog):
    """'პროცესორი' (processor): a real CPU beats a laptop whose name mentions its CPU."""
    db.upsert(
        catalog,
        [
            product(
                "Apple MacBook Air M5 10c CPU 16GB",
                3999.0,
                category="computers",
                subcategory="laptop",
            ),
            product("AMD Ryzen 5 8500G", 399.0, category="pc_components", subcategory="cpu"),
        ],
    )
    assert names(hybrid_search(catalog, "პროცესორი", vectors=None))[0] == "AMD Ryzen 5 8500G"


def test_a_stores_own_typo_does_not_hide_the_correction(catalog):
    """One charger is listed 'With Cabel'; 'hdmi cabel' should still become 'hdmi cable'."""
    items = [
        product(f"HDMI Cable {i}m", 10.0 + i, category="cables_and_adapters") for i in range(1, 25)
    ]
    items.append(product("Travel Adapter 45W With Cabel", 49.0, category="power"))
    db.upsert(catalog, items)
    result = hybrid_search(catalog, "hdmi cabel", vectors=None)
    assert result.did_you_mean == "hdmi cable" and names(result)[0].startswith("HDMI Cable")


def test_meaning_based_matches_when_no_word_matches(shop):
    """No word of 'something to play games on' is in the catalog; the vector index still
    finds a related product, labelled as a closest match."""
    vectors = FakeVectors(
        shop, {"something to play games on": ["Gigabyte GeForce RTX 5060 Gaming OC 8GB"]}
    )
    result = hybrid_search(shop, "something to play games on", vectors=vectors)
    assert result.kind == "closest" and names(result) == ["Gigabyte GeForce RTX 5060 Gaming OC 8GB"]
    assert result.hits[0].signals == ["meaning"]


def test_meaning_list_reorders_good_matches(shop):
    """Fusion: among the two RTX 5060 cards, the one the vector index also ranks first rises."""
    vectors = FakeVectors(shop, {"RTX 5060": ["Gigabyte GeForce RTX 5060 Gaming OC 8GB"]})
    result = hybrid_search(shop, "RTX 5060", vectors=vectors)
    assert names(result)[0] == "Gigabyte GeForce RTX 5060 Gaming OC 8GB"
    assert result.hits[0].signals == ["keywords", "substring", "meaning"]


def test_relaxation_steps(shop):
    """Each relaxed answer says what was relaxed instead of returning an empty page."""
    over = hybrid_search(shop, "RTX 5060 under 1000 GEL", vectors=None)
    assert over.kind == "over_budget" and over.relaxed == ["price"]
    assert (
        over.note == "Nothing under 1000 GEL; the cheapest catalog matches cost from 1,599.00 GEL"
    )

    elsewhere = hybrid_search(
        shop, "RTX 5060", vectors=None, filters=Filters(stores=["edisonstore.ge"])
    )
    assert elsewhere.kind == "outside_filters" and len(elsewhere.products) == 2

    sold_out = hybrid_search(shop, "ASUS Dual", vectors=None)
    assert sold_out.kind == "out_of_stock" and names(sold_out) == ["ASUS GeForce RTX 4060 Dual 8GB"]

    near = hybrid_search(shop, "MSI RTX 5060 Ventus Platinum", vectors=None)
    assert near.kind == "closest" and names(near) == ["MSI GeForce RTX 5060 Ventus 2X 8GB"]


def test_off_topic_products_never_appear(shop):
    """The chandelier mentions RTX but is out_of_scope: hidden from every search step."""
    for request in ("chandelier", "crystal chandelier lights", "RTX"):
        assert all("chandelier" not in n for n in names(hybrid_search(shop, request, vectors=None)))


def test_empty_request_browses_the_filters(shop):
    """The web page with only a category picked: that category's products, cheapest first."""
    result = hybrid_search(
        shop, "", vectors=None, filters=Filters(categories=["electronic_components"])
    )
    assert names(result) == ["ბიპოლარული NPN ტრანზისტორი BC547", "Transistor 2N2222A NPN TO-92"]


def test_nothing_related_is_said_plainly(shop):
    """Gibberish without an index: an honest empty answer."""
    result = hybrid_search(shop, "qqqzzz", vectors=None)
    assert result.kind == "none" and result.products == []


def test_category_matches_survive_many_word_matches(catalog):
    """'ლეპტოპი' (laptop): 70 stands named 'ნოუთბუქის სადგამი' (a laptop's stand) match the
    word; the real laptop matches only through the synonym's category and must still win."""
    stands = [
        product(
            f"UGREEN ნოუთბუქის სადგამი LP{i}",
            50.0 + i,
            category="computers",
            subcategory="laptop_accessory",
        )
        for i in range(70)
    ]
    laptop = product(
        "Lenovo IdeaPad Slim 3 15IRH10", 1899.0, category="computers", subcategory="laptop"
    )
    db.upsert(catalog, [*stands, laptop])
    result = hybrid_search(catalog, "ლეპტოპი 2500 ლარამდე", vectors=None)
    assert result.parsed.max_price == 2500 and names(result)[0] == laptop.name


def test_a_budget_searches_from_half_of_it(catalog):
    """ "iPhone 15 Pro under 2000" means a budget of 1000-2000 (the user's rule): a 5 GEL
    case doesn't count as a match; "cheap" keeps the lowest prices."""
    from higgs_agent.catalog import db
    from higgs_agent.search.hybrid import hybrid_search

    db.upsert(catalog, [product("Apple iPhone 15 Pro case", 5.0),
                        product("Apple iPhone 15 Pro 128GB", 1899.0)])  # fmt: skip
    hits = hybrid_search(catalog, "iphone 15 pro under 2000", vectors=None).hits
    assert [h.product.name for h in hits] == ["Apple iPhone 15 Pro 128GB"]
    cheap = hybrid_search(catalog, "cheapest iphone 15 pro under 2000", vectors=None).hits
    assert "Apple iPhone 15 Pro case" in [h.product.name for h in cheap]
