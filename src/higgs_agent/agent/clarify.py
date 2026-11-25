"""When a request's constraints can't all be met, offer the two closest options and ask.

The chat's example (docs/redesign-spec.md, chat Results): "RTX 5060 under 2000 GEL", then
"okay what about laptop" -> "laptop RTX 5060 under 2000 GEL". No laptop with an RTX 5060
costs under 2,000 ₾, so the budget rule (search/budget.py) finds nothing within the
budget. Instead of one over-budget answer, the page shows:

  - keeps the part, over budget:   the cheapest laptop with an RTX 5060 (the budget
                                   rule's `over`);
  - fits the budget, weaker part:  the best laptop under 2,000 ₾, judged by the score of
                                   its graphics chip (config/performance.yaml);
  - a question with answers the chat can run as they are: "Keep RTX 5060, raise the
    budget" ("laptop RTX 5060"), "Keep 2,000 ₾, any GPU" ("laptop under 2000 GEL"),
    and "RTX 4050 is fine" (the chip of the second option, when it has one).

Code decides all of it (a model call costs 10-20 s on the laptop CPU, and these are
facts: prices and scores). Only for computers: a part over budget is just "nothing under
N; the cheapest is X", which the budget answer already says.

Pipeline position: catalog -> search -> agent -> [clarify] -> user interface.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from higgs_agent.agent.chat import constraints
from higgs_agent.catalog.models import Product
from higgs_agent.catalog.performance import gpu_chip, load_scores
from higgs_agent.search.budget import BudgetPick


def gpu_score(product: Product, laptop: bool) -> int:
    """The score of the graphics chip a computer's title names (its laptop version for a
    laptop), 0 when the title names none or the table doesn't have it."""
    found = gpu_chip(product.name, laptop=laptop)
    if found is None:
        return 0
    table = load_scores()["gpu"]
    entry = table.get(found[0]) or (table.get(found[1]) if found[1] else None)
    return int(entry["score"]) if entry else 0


def short_chip(product: Product) -> str | None:
    """The graphics chip a title names, as people say it: "RTX 4050", "RX 7600"."""
    found = gpu_chip(product.name)
    if found is None:
        return None
    return re.sub(r"^(?:GeForce|Radeon|Intel)\s+", "", found[0])


def clarify(
    request: str,
    budget: BudgetPick | None,
    search: Callable[[str], list[Product]],
) -> dict[str, Any] | None:
    """The two closest options and the question (module docstring), or None when it
    doesn't apply: not a computer with other words and a budget, or something fits.

    search(request) -> the good matches of a catalog search (the page's ranked list),
    used once, for the same kind of computer within the budget. Side effects: that
    search (SQLite, maybe one embedding call).
    """
    if budget is None or budget.best is not None or budget.over is None:
        return None  # something fits the budget (or there was no budget)
    chips = {c["kind"]: c for c in constraints(request)}
    kind, terms, limit = chips.get("kind"), chips.get("terms"), chips.get("budget")
    if not (kind and terms and limit and kind["key"].startswith("computers/")):
        return None

    # Option 2: the same kind of computer within the budget, in stock and new: the best graphics
    # chip first; among equals (most titles name no chip) the dearest, as the most
    # computer the budget buys (the cheapest would be a 349 ₾ office laptop).
    keep_budget = f"{kind['text']} {limit['text']}"
    laptop = kind["key"] == "computers/laptop"
    ceiling = budget.budget.limit_gel
    within = [
        p for p in search(keep_budget)
        if p.price_gel is not None and p.in_stock is not False
        and p.condition in (None, "new")  # like the budget rule: new unless "used" was asked
        and (ceiling is None or p.price_gel <= ceiling)
    ]  # fmt: skip
    best = max(within, key=lambda p: (gpu_score(p, laptop), p.price_gel or 0.0), default=None)

    # The answers the chat can run as they are (the page sends them as the request).
    options = [
        {"key": "raise_budget", "request": f"{kind['text']} {terms['text']}"},
        {"key": "keep_budget", "request": keep_budget},
    ]
    chip = short_chip(best) if best is not None else None
    if chip and chip.lower() not in terms["text"].lower():
        options.append({"key": "chip_ok", "chip": chip,
                        "request": f"{kind['text']} {chip} {limit['text']}"})  # fmt: skip
    return {
        "kind": kind["key"],
        "terms": terms["text"],
        "amount": limit["amount"],
        "from_price": budget.over.price_gel,  # the cheapest that keeps every word
        "keep_terms": budget.over,
        "keep_budget": best,
        "weaker": best is not None and gpu_score(best, laptop) < gpu_score(budget.over, laptop),
        "options": options,
    }
