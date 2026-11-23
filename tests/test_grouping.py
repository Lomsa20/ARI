"""Tests for catalog/grouping.py: which listings in different stores are the same product.

Each case comes from a real near miss or a real false positive found while measuring the
rule on the catalog (2026-11-23).
"""

import pytest
from test_keyword import product

from higgs_agent.catalog import db
from higgs_agent.catalog.grouping import group_members, match_keys, regroup


def listing(name, price, store, *, brand=None, category="networking", key=None, codes=()):
    """A stored product as a scraper leaves it: a strict group_key of its own by default."""
    p = product(name, price, codes, store=store, brand=brand, category=category)
    p.group_key = key if key is not None else f"{store}|{name}"  # unique: no strict match
    return p


def grouped(conn, a, b) -> bool:
    """True if two products ended up in the same cross-store group."""
    keys = match_keys(conn, [a.id, b.id])
    return keys[a.id] == keys[b.id]


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        # Near misses the strict key missed: one store has no brand, the other an MPN.
        (
            listing("MikroTik hAP lite WiFi Router (RB941-2nD)", 107.0, "comphouse.ge"),
            listing("RB941-2nD MikroTik hAP lite 4xLAN", 67.24, "elshop.ge", brand="MikroTik"),
            True,
        ),
        (
            listing(
                "Logitech MK540 Advanced Wireless",
                189.0,
                "pcshop.ge",
                brand="Logitech",
                category="peripherals",
            ),
            listing(
                "LOGITECH MK540 Black/L920-008686",
                149.99,
                "ee.ge",
                brand="LOGITECH",
                category="peripherals",
            ),
            True,
        ),
        # Real false positives the guards must stop:
        (  # a chipset code is not a model
            listing(
                "Gigabyte B650M GAMING PLUS WIFI",
                499.0,
                "pcshop.ge",
                brand="Gigabyte",
                category="pc_components",
            ),
            listing(
                "Gigabyte B650M D3HP",
                590.0,
                "gamers.ge",
                brand="Gigabyte",
                category="pc_components",
            ),
            False,
        ),
        (  # different lengths of one cable series
            listing(
                "UGREEN AV119 3.5 mm Cable, 50 cm",
                13.0,
                "comphouse.ge",
                brand="UGREEN",
                category="cables_and_adapters",
            ),
            listing(
                "UGREEN AV119 Aux 2m Black",
                8.5,
                "ee.ge",
                brand="UGREEN",
                category="cables_and_adapters",
            ),
            False,
        ),
        (  # different brands sharing a battery standard; the known brand isn't in the name
            listing(
                "GP Battery, 9V, 6LR61, Ultra Alkaline",
                10.0,
                "comphouse.ge",
                brand="GP",
                category="power",
            ),
            listing("Battery G5001 DURACELL 6LR61 9.0V", 14.8, "dac.ge", category="power"),
            False,
        ),
        (  # one laptop code, many configurations: computers keep the strict key
            listing(
                "Lenovo LOQ 15IRX10", 3399.0, "pcshop.ge", brand="Lenovo", category="computers"
            ),
            listing(
                "Lenovo LOQ 15IRX10 Core i7, 32GB",
                4879.0,
                "comphouse.ge",
                brand="Lenovo",
                category="computers",
            ),
            False,
        ),
        (  # "11-in-1" is a feature
            listing(
                "UGREEN CM639 11-in-1 Hub",
                169.0,
                "pcshop.ge",
                brand="UGREEN",
                category="cables_and_adapters",
            ),
            listing(
                "UGREEN 11-in-1 USB-C Docking Station",
                167.0,
                "comphouse.ge",
                brand="UGREEN",
                category="cables_and_adapters",
            ),
            False,
        ),
        (  # more than 3x apart: an accessory or a variant, not the same product
            listing("TP-Link TL-MR100 LTE Router", 119.0, "pcshop.ge", brand="TP-Link"),
            listing("TP-Link TL-MR100 antenna kit", 19.0, "zoommer.ge", brand="TP-Link"),
            False,
        ),
    ],
    ids=[
        "missing-brand",
        "mpn-vs-name",
        "chipset",
        "cable-length",
        "battery-brands",
        "laptop",
        "n-in-1",
        "price-gap",
    ],
)
def test_shared_code_links_only_compatible_listings(catalog, a, b, same):
    """A shared strong code joins two stores' listings unless a guard objects."""
    db.upsert(catalog, [a, b])
    regroup(catalog)
    assert grouped(catalog, a, b) is same


def test_generic_codes_and_same_store_listings_never_link(catalog):
    """A code naming 4+ products in one store is generic; one store never matches itself."""
    many = [
        listing(f"Keystone NX5E1 jack {i}", 3.0, "elshop.ge", category="electronic_components")
        for i in range(4)
    ]
    other = listing("NX5E1 keystone jack", 3.5, "comphouse.ge", category="electronic_components")
    db.upsert(catalog, [*many, other])
    regroup(catalog)
    assert not any(grouped(catalog, m, other) for m in many)
    assert not grouped(catalog, many[0], many[1])


def test_strict_groups_are_kept_and_regroup_is_repeatable(catalog):
    """Listings sharing a strict key stay together; a second run gives the same ids; a
    product scraped after the run still finds its group through its strict key."""
    a = listing("Anker Nano 30W", 50.0, "pcshop.ge", key="anker|a2337", category="power")
    b = listing("Anker 511 Nano charger", 55.0, "zoommer.ge", key="anker|a2337", category="power")
    db.upsert(catalog, [a, b])
    first = regroup(catalog)
    ids = match_keys(catalog, [a.id, b.id])
    assert first.groups_before == first.groups_after == 1 and ids[a.id] == ids[b.id]
    regroup(catalog)
    assert match_keys(catalog, [a.id, b.id]) == ids

    late = listing("Anker Nano 30W white", 52.0, "ee.ge", key="anker|a2337", category="power")
    db.upsert(catalog, [late])  # no product_groups row yet
    members = {row["store"] for _, row in group_members(catalog, [ids[a.id]])}
    assert members == {"pcshop.ge", "zoommer.ge", "ee.ge"}
