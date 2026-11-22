"""Tests for evaluate.py: scoring eval queries (in-memory catalog, no vectors)."""

from test_keyword import product

from higgs_agent.catalog import db
from higgs_agent.evaluate import report, run_eval


def test_hits_ranks_budget_and_expect_good(catalog, tmp_path):
    """A hit needs the expected category in the top k; expect_good rejects relaxed answers;
    budget violations and empty answers are counted."""
    db.upsert(
        catalog,
        [
            product("MSI GeForce RTX 5060", 1599.0, category="pc_components", subcategory="gpu"),
            product("HDMI cable 2m", 15.0, category="cables_and_adapters", subcategory="hdmi"),
        ],
    )
    queries = tmp_path / "queries.yaml"
    queries.write_text(
        """
- query: "RTX 5060"
  type: code
  expect_category: pc_components/gpu
- query: "RTX 5060 under 1000 GEL"
  type: chip
  expect_good: true
  expect_category: pc_components/gpu
- query: "RTX 5060 under 1000 GEL"
  type: budget
  expect_category: pc_components/gpu
- query: "qqqzzz"
  type: vague
  expect_category: pc_components/gpu
""",
        encoding="utf-8",
    )
    results = run_eval(catalog, queries, vectors=None)
    assert [(r.hit, r.rank, r.kind) for r in results] == [
        (True, 1, "match"),
        (False, None, "over_budget"),  # the chip got a relaxed answer: not a hit
        (True, 1, "over_budget"),  # shown as "over budget", so not a violation
        (False, None, "none"),
    ]
    assert sum(r.budget_violations for r in results) == 0 and results[3].empty
    assert "**2/4**" in report(results)
