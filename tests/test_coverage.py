"""Tests for catalog/coverage.py: the per-category, per-store report in docs/coverage.md."""

from test_keyword import product

from higgs_agent.catalog import db
from higgs_agent.catalog.coverage import TABLE_END, TABLE_START, coverage_markdown, write_coverage


def test_counts_flags_and_probes(catalog):
    """Counts per store, 'none'/'few' flags, probe hits with their categories; products
    marked out_of_scope are left out of every number."""
    db.upsert(
        catalog,
        [
            product(
                "MSI GeForce RTX 5060",
                1599.0,
                store="pcshop.ge",
                category="pc_components",
                subcategory="gpu",
            ),
            product(
                "ASUS RTX 5070 Graphics Adapter",
                2299.0,
                store="pcshop.ge",
                category="cables_and_adapters",
            ),
            product(
                "HDMI cable 2m",
                15.0,
                store="chip.ge",
                category="cables_and_adapters",
                subcategory="hdmi",
            ),
            product("Chandelier", 300.0, store="elshop.ge", category="out_of_scope"),
        ],
    )
    text = coverage_markdown(catalog)
    assert "**3** searchable products from 2 stores" in text and "1 marked `out_of_scope`" in text
    assert "| pc_components | 1 | few | 1 |  |" in text  # pcshop 1, chip blank
    assert "| dev_boards | 0 | **none** |" in text
    assert "elshop" not in text  # its only product is hidden
    # The misfiled RTX card shows up as a probe hit in the wrong category.
    assert "| gpu | RTX | 2 | pc_components 1, cables_and_adapters 1 | pcshop 2 |" in text


def test_write_keeps_hand_written_notes(catalog, tmp_path):
    """The 'before' snapshot and notes outside the markers survive regeneration."""
    path = tmp_path / "coverage.md"
    path.write_text(f"# Coverage\n\nBefore: notes.\n\n{TABLE_START}\nSTALE TABLE\n{TABLE_END}\n")
    write_coverage(catalog, path)
    text = path.read_text()
    assert (
        "Before: notes." in text
        and "STALE TABLE" not in text
        and "### Products per category" in text
    )
