"""Tests for catalog/categories.py: keyword mapping onto the taxonomy and scope rules."""

import pytest

from higgs_agent.catalog.categories import (
    TAXONOMY,
    in_scope,
    map_category,
    url_out_of_scope,
)


def test_every_rule_points_into_the_taxonomy():
    """A typo in a rule would create a category the agent and the LLM prompts don't know."""
    from higgs_agent.catalog.categories import _RULES

    for _, category, subcategory in _RULES:
        assert category in TAXONOMY
        assert subcategory is None or subcategory in TAXONOMY[category]


def test_deepest_breadcrumb_wins():
    """'PC Hardware > CPU': the specific level decides, not the generic one."""
    assert map_category(["Shop", "PC Hardware", "CPU"], name="Intel Core Ultra 9") == (
        "pc_components",
        "cpu",
    )
    # Brands at the end of a path ("... > ACER") are skipped until a level matches.
    assert map_category(["კომპიუტერები", "ლეპტოპები", "ACER"], name="Acer A315") == (
        "computers",
        "laptop",
    )


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Arduino Uno R3 (ATmega328P)", ("dev_boards", "arduino")),
        ("Transistor 2N2222A NPN TO-92", ("electronic_components", "transistor")),
        ("ESP32-WROOM-32D WiFi+BT module", ("dev_boards", "esp32")),
        ("LED Power Supply 75W 12V IP67", ("power", "power_module")),  # not a PC PSU
        ("Lenovo IdeaPad 3 Ryzen 5 8GB 512GB", ("computers", "laptop")),  # not the CPU
        ("Laptop charger 65W USB-C", ("power", "charger")),  # not a laptop
        ("HDMI to VGA adapter", ("cables_and_adapters", "hdmi")),
        ("TP-Link USB WiFi adapter", ("networking", "network_card")),  # not a cable adapter
        ("Kingston USB flash drive 64GB", ("pc_components", "storage")),  # not a USB cable
        ("Samsung LED monitor 24", ("peripherals", "monitor")),  # LED doesn't make it a diode
        ("Apple iPhone 13 Pro დამცავები", ("other", None)),  # phone accessories: outside
        ("Push-button 464 B 250V 16A", ("electronic_components", None)),
    ],
)
def test_name_rules(name, expected):
    """Rule order resolves the classic conflicts (charger vs laptop, flash drive vs USB...)."""
    assert map_category([], name=name) == expected


def test_unmatched_products_are_left_for_the_llm():
    """No rule knows 'Archer C6' is a router: None tells the pipeline to ask the LLM."""
    assert map_category([], name="TP-Link Archer C6 AC1200 Black") is None


def test_scope_rules():
    """Jewellery breadcrumbs are dropped everywhere; 'other' only in mixed stores."""
    assert not in_scope("other", ["სამკაულები", "ბეჭდები"], mixed_store=False)
    assert not in_scope("other", [], mixed_store=True)
    assert in_scope("other", [], mixed_store=False)  # tech stores keep uncategorized items
    assert in_scope("computers", ["Home", "Laptops"], mixed_store=True)


def test_url_scope_uses_word_boundaries():
    """'sport' must not match 'transport', nor 'iron' match 'environment'."""
    assert url_out_of_scope("https://ee.ge/sitemap/products/furniture-c26.xml")
    assert not url_out_of_scope("https://x.ge/en/transport-case-p1")
    assert not url_out_of_scope("https://x.ge/en/environment-sensor-p2")
