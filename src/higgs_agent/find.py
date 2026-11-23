"""`higgs find "<request>"`: the demo search command.

Flow for one request:
  1. Search the catalog (search/hybrid.py): exact part numbers, then products matching
     every word (with typo corrections, synonyms and both spellings of model codes),
     ranked together with substring and meaning-based matches.
  2. No good catalog match -> web search fallback (search/web.py), if enabled. When it
     fails or finds nothing, the user sees "web search unavailable" and then the catalog
     search's relaxed answer: matches above the budget ("Nothing under 1500 GEL; ... from
     1,599 GEL"), out-of-stock matches, or the closest products.
  3. Show the products as a table: name, price (GEL), store, in stock, URL, source.
  4. Optional (--ai): the AI pick (ai_pick.py): the local model chooses one of the table's
     products and a reason code; code writes the sentence.

This is a simple, deterministic stand-in for the LangGraph agent planned for milestone M3:
no LLM decides anything here; the optional summary only describes what was found.
Pipeline position: scrape -> catalog -> search -> [agent / user interface].
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from higgs_agent.catalog.models import Product
from higgs_agent.catalog.normalize import display_name
from higgs_agent.config import FIND_LIMIT, WEB_SEARCH_ENABLED
from higgs_agent.search.hybrid import VectorSearch, hybrid_search
from higgs_agent.search.web import WebSearchUnavailable, search_web

WEB_UNAVAILABLE = "web search unavailable"


@dataclass
class FindResult:
    """Outcome of one `find` request."""

    products: list[Product]  # what the table shows
    heading: str  # one line explaining where the products come from
    web_status: str = ""  # "", or WEB_UNAVAILABLE plus the reason


def find(
    conn: sqlite3.Connection,
    request: str,
    *,
    web: bool = WEB_SEARCH_ENABLED,
    limit: int = FIND_LIMIT,
    web_search: Callable[..., list[Product]] = search_web,
    vectors: VectorSearch | None | Literal["auto"] = "auto",
) -> FindResult:
    """Catalog first, web second (steps 1-2 of the module docstring).

    `web_search` and `vectors` are replaceable so tests never touch the network.
    Side effects: web requests, only when the catalog has no good match and `web` is on;
    one embedding call to the local Ollama when the vector index exists.
    """
    # Step 1: the catalog.
    found = hybrid_search(conn, request, limit=limit, vectors=vectors)
    if found.good:
        return FindResult(found.products, found.note)

    # Step 2: the web. The web query leaves out the budget phrase ("under 1500 GEL" only
    # confuses search engines); the budget is applied to the web products afterwards.
    parsed = found.parsed
    web_status = ""
    if web:
        try:
            products = web_search(parsed.search_text, conn=conn)
            if parsed.max_price is not None:
                products = [
                    p
                    for p in products
                    if p.price_gel is not None and p.price_gel <= parsed.max_price
                ]
            if not products:
                raise WebSearchUnavailable(f"no web product within {parsed.max_price:g} GEL")
            return FindResult(
                products[:limit],
                f"No good catalog match. Web search: {len(products)} product(s); "
                "prices and stock are from the store page right now, not verified by us",
            )
        except WebSearchUnavailable as e:
            web_status = f"{WEB_UNAVAILABLE} ({e})"
    # Step 3: the catalog's relaxed answer (over budget, out of stock, closest, or none).
    return FindResult(found.products, found.note, web_status)


# ===== Output =====
COLUMNS = ("Name", "Price (GEL)", "Store", "In stock", "URL", "Source")
NAME_WIDTH = 48  # long product names are cut so the table fits a terminal


def _cells(product: Product) -> tuple[str, ...]:
    """One table row as text. Unknown values are shown as '?', never guessed."""
    name = display_name(product.name)
    name = name if len(name) <= NAME_WIDTH else name[: NAME_WIDTH - 1] + "…"
    price = f"{product.price_gel:,.2f}" if product.price_gel is not None else "?"
    stock = {True: "yes", False: "no", None: "?"}[product.in_stock]
    source = "web" if product.source == "web" else "catalog"
    return (name, price, product.store, stock, product.url, source)


def format_table(products: list[Product]) -> str:
    """Plain-text table with aligned columns; prices right-aligned."""
    rows = [COLUMNS, *(_cells(p) for p in products)]
    widths = [max(len(row[i]) for row in rows) for i in range(len(COLUMNS))]

    def line(row: tuple[str, ...]) -> str:
        """One table line: cells padded to their column width."""
        cells = [
            cell.rjust(widths[i]) if i == 1 else cell.ljust(widths[i])  # column 1 = price
            for i, cell in enumerate(row)
        ]
        return "  ".join(cells).rstrip()

    separator = "  ".join("-" * w for w in widths)
    return "\n".join([line(rows[0]), separator, *(line(r) for r in rows[1:])])
