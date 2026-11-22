"""Search evaluation: run eval/queries.yaml through the hybrid search and score it.

Each query names what a good answer contains. The query counts as a hit when one of
the first `top_k` (default 5) products meets every expectation:
  expect_category  "category" or "category/subcategory" the product must be filed in
  expect_name      regex the product name must match (case-insensitive)
  expect_good      true: the answer must be real matches, not a relaxed one ("closest",
                   "over budget"); used for the web page's example chips
Also checked: budget violations (a product above the request's budget shown as a good
match) and empty answers (the brief: "never an empty page").

`higgs eval` prints the table and writes eval/results.md.
Pipeline position: scrape -> catalog -> [search] -> agent (quality measurement).
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import yaml

from higgs_agent.config import ROOT
from higgs_agent.search.hybrid import VectorSearch, hybrid_search

QUERIES_FILE = ROOT / "eval" / "queries.yaml"
RESULTS_FILE = ROOT / "eval" / "results.md"


@dataclass
class QueryResult:
    """How one eval query went."""

    query: str
    type: str  # misspelled / code / vague / georgian / budget / exact
    hit: bool  # an expected product is in the top k
    rank: int | None  # 1-based rank of the first expected product
    kind: str  # the search's answer kind (match, closest, over_budget, ...)
    did_you_mean: str | None
    top: str  # the first product's name, for the report
    budget_violations: int  # good-match products priced above the request's budget
    empty: bool


def _matches(product, expect_category: str | None, expect_name: str | None) -> bool:
    """True if a product meets the query's expectations."""
    if expect_category:
        category, _, subcategory = expect_category.partition("/")
        if product.category != category or (subcategory and product.subcategory != subcategory):
            return False
    return not expect_name or re.search(expect_name, product.name, re.IGNORECASE) is not None


def run_eval(
    conn: sqlite3.Connection,
    path: Path = QUERIES_FILE,
    vectors: VectorSearch | None | str = "auto",
) -> list[QueryResult]:
    """Run every query in the file; returns one QueryResult each. Read-only (plus
    embedding calls when the vector index is used)."""
    entries = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    results = []
    for entry in entries:
        top_k = entry.get("top_k", 5)
        answer = hybrid_search(conn, entry["query"], limit=top_k, vectors=vectors)
        good_enough = answer.good or not entry.get("expect_good")
        rank = next(
            (
                i
                for i, p in enumerate(answer.products, start=1)
                if _matches(p, entry.get("expect_category"), entry.get("expect_name"))
            ),
            None,
        )
        if not good_enough:
            rank = None  # a relaxed answer doesn't count for a chip
        budget = answer.parsed.max_price
        violations = (
            sum(1 for p in answer.products if p.price_gel is None or p.price_gel > budget)
            if budget is not None and answer.good
            else 0
        )
        results.append(
            QueryResult(
                query=entry["query"],
                type=entry.get("type", "other"),
                hit=rank is not None,
                rank=rank,
                kind=answer.kind,
                did_you_mean=answer.did_you_mean,
                top=answer.products[0].name if answer.products else "",
                budget_violations=violations,
                empty=not answer.products,
            )
        )
    return results


def report(results: list[QueryResult]) -> str:
    """Markdown report: summary by query type, then one row per query."""
    by_type: dict[str, list[QueryResult]] = defaultdict(list)
    for r in results:
        by_type[r.type].append(r)
    hits = sum(r.hit for r in results)
    # Mean reciprocal rank: 1/rank of the first expected product (0 when missing).
    mrr = sum(1 / r.rank for r in results if r.rank) / max(len(results), 1)
    summary = (
        f"Run {datetime.now(UTC):%Y-%m-%d %H:%M} UTC: **{hits}/{len(results)}** queries with "
        f"an expected product in the top 5 (hit rate {hits / max(len(results), 1):.0%}), "
        f"MRR {mrr:.2f}, {sum(r.empty for r in results)} empty answers, "
        f"{sum(r.budget_violations for r in results)} budget violations."
    )
    lines = [
        summary,
        "",
        "| Type | Queries | Hits | Hit rate |",
        "|---|---:|---:|---:|",
    ]
    for kind, rows in sorted(by_type.items()):
        n = sum(r.hit for r in rows)
        lines.append(f"| {kind} | {len(rows)} | {n} | {n / len(rows):.0%} |")
    lines += [
        "",
        "| Query | Type | Hit | Rank | Answer | Did you mean | First result |",
        "|---|---|---|---:|---|---|---|",
    ]
    for r in results:
        lines.append(
            f"| {r.query} | {r.type} | {'yes' if r.hit else '**no**'} | {r.rank or '-'} | "
            f"{r.kind} | {r.did_you_mean or ''} | {r.top[:60].replace('|', '/')} |"
        )
    return "\n".join(lines)
