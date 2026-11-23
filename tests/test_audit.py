"""Tests for scrapers/audit.py: the store coverage audit (catalog numbers; no network)."""

import pytest
from test_keyword import product

from higgs_agent.catalog import db
from higgs_agent.config import StoreConfig
from higgs_agent.scrapers.audit import AuditRow, audit, audit_table, is_gpu_url


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://pcshop.ge/shop/asus-dual-geforce-rtx-5060-oc-8gb/", True),
        ("https://zoommer.ge/en/video-cards/sapphire-radeon-rx-9060-xt", True),
        ("https://gamers.ge/ka/ვიდეო-ბარათი-msi-5070", True),
        ("https://pcshop.ge/shop/lenovo-legion-laptop-rtx-4060/", False),  # a laptop naming a GPU
        ("https://pcshop.ge/shop/gladius-gaming-pc-rtx-5050/", False),
        ("https://chip.ge/hdmi-to-vga-adapter", False),
    ],
)
def test_gpu_urls(url, expected):
    """GPU product pages are recognized by their slug; laptops and PCs that name a GPU
    are not counted as GPUs."""
    assert is_gpu_url(url) is expected


def test_catalog_numbers_per_store(catalog):
    """Each configured store gets a row with its catalog, in-scope and GPU counts; a
    disabled store shows its known status; the table ends with totals."""
    db.upsert(catalog, [
        product("MSI RTX 5060", 1599.0, store="pcshop.ge", category="pc_components", subcategory="gpu"),
        product("Desk lamp", 30.0, store="pcshop.ge", category="out_of_scope"),
    ])  # fmt: skip
    stores = [
        StoreConfig(domain="pcshop.ge"),
        StoreConfig(domain="alta.ge", enabled=False, status="blocked", notes="Cloudflare"),
    ]
    rows = audit(catalog, stores, network=False)
    assert rows[0] == AuditRow("pcshop.ge", "not scraped yet", 2, 1, 1, None, None, "")
    assert rows[1].status == "blocked (disabled)" and rows[1].note == "Cloudflare"
    table = audit_table(rows)
    assert table.splitlines()[-1].startswith("| **Total** | | **2** | **1** | **1** |")
