"""`higgs find "<request>"`: the demo search command.

Flow for one request:
  1. Search the catalog (search/keyword.py): exact part numbers, then all-keyword matches.
  2. No good catalog match -> web search fallback (search/web.py), if enabled. When it
     fails or finds nothing, the user sees "web search unavailable" and then, if any:
     catalog matches above the budget ("Nothing under 1500 GEL; ... from 1,599 GEL"),
     or the closest catalog matches.
  3. Show the products as a table: name, price (GEL), store, in stock, URL, source.
  4. Optional (--ai): one call to a local model (qwen3:8b via Ollama, thinking off) writes
     a short recommendation that may use ONLY the products in the table.

This is a simple, deterministic stand-in for the LangGraph agent planned for milestone M3:
no LLM decides anything here; the optional summary only describes what was found.
Pipeline position: scrape -> catalog -> search -> [agent / user interface].
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from higgs_agent.catalog.models import Product
from higgs_agent.config import FIND_LIMIT, LOCAL_LLM_MODEL, OLLAMA_URL, WEB_SEARCH_ENABLED
from higgs_agent.search.keyword import parse_request, search_catalog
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
) -> FindResult:
    """Catalog first, web second (steps 1-2 of the module docstring).

    `web_search` is replaceable so tests never touch the network.
    Side effects: web requests, only when the catalog has no good match and `web` is on.
    """
    # Step 1: the catalog.
    parsed = parse_request(request)
    found = search_catalog(conn, parsed, limit=limit)
    if found.good:
        exact = (
            f", {found.exact_part_numbers} exact part-number match(es)"
            if found.exact_part_numbers
            else ""
        )
        return FindResult(found.good, f"Catalog: {len(found.good)} good match(es){exact}")

    # Step 2: the web (steps 3-4 below are the fallbacks when it gives nothing). The web query
    # leaves out the budget phrase ("under 1500 GEL" only confuses search engines); the
    # budget is applied to the web products afterwards instead.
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
    # Step 3: with a budget, say whether matches exist above it ("too expensive" is a
    # different answer from "not sold here"), and show the cheapest of them.
    if parsed.max_price is not None:
        unbudgeted = replace(parsed, max_price=None)
        # Fetch many matches (500) before sorting by price: the 10 most relevant are not
        # necessarily the 10 cheapest, and the heading promises the cheapest price.
        over = search_catalog(conn, unbudgeted, limit=500).good
        if over:
            over.sort(key=lambda p: p.price_gel if p.price_gel is not None else float("inf"))
            return FindResult(
                over[:limit],
                f"Nothing under {parsed.max_price:g} GEL; the cheapest catalog matches cost "
                f"from {over[0].price_gel:,.2f} GEL",
                web_status,
            )
    # Step 4: the closest catalog matches (all keywords but one).
    if found.partial:
        return FindResult(
            found.partial,
            "No good match; closest catalog products (not every word matched)",
            web_status,
        )
    return FindResult([], "Nothing found in the catalog", web_status)


# ===== Output =====
COLUMNS = ("Name", "Price (GEL)", "Store", "In stock", "URL", "Source")
NAME_WIDTH = 48  # long product names are cut so the table fits a terminal


def _cells(product: Product) -> tuple[str, ...]:
    """One table row as text. Unknown values are shown as '?', never guessed."""
    name = product.name if len(product.name) <= NAME_WIDTH else product.name[: NAME_WIDTH - 1] + "…"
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


# ===== Optional AI summary (--ai) =====
AI_PROMPT = (
    "You help people choose electronics from Georgian online stores. Write a short "
    "recommendation (3-5 sentences) for the request, using ONLY the products in the list. "
    "Never mention any product, price, store or link that is not in the list, and never "
    "invent specifications. Prices are in GEL. Products marked 'web' come from a live web "
    "search and are unverified: say so if you recommend one. If none of the products fits, "
    "say that plainly."
)


def make_local_llm(num_predict: int = 250) -> BaseChatModel:
    """qwen3:8b in Ollama with thinking switched off (reasoning=False).

    Without that, qwen3 writes a long <think> section first, which is slow on a laptop CPU
    and not wanted for a 3-5 sentence summary. temperature=0 keeps the answer repeatable.
    num_predict caps the answer in tokens: 250 (~3-5 sentences) for --ai, because on a
    laptop CPU every extra token costs time and a runaway answer would keep the user
    waiting for minutes; `higgs classify --local` passes more for its JSON lists.
    """
    from langchain_ollama import ChatOllama  # imported here: only needed with --ai

    return ChatOllama(
        model=LOCAL_LLM_MODEL,
        base_url=OLLAMA_URL,
        reasoning=False,
        temperature=0,
        num_predict=num_predict,
    )


def ai_recommendation(
    request: str, products: list[Product], llm: BaseChatModel | None = None
) -> str:
    """One LLM call: a short recommendation grounded in `products` only.

    The products are numbered in the prompt exactly as shown in the table. Returns the
    model's text, or a message saying why the AI summary is unavailable (Ollama not
    running, model not pulled). Side effect: one request to the local Ollama server.
    """
    if not products:
        return "AI recommendation skipped: there are no products to recommend."
    listing = "\n".join(
        f"{i}. {p.name} | {p.price_gel if p.price_gel is not None else 'price unknown'} GEL | "
        f"{p.store} | in stock: {_cells(p)[3]} | source: {_cells(p)[5]} | {p.url}"
        for i, p in enumerate(products, start=1)
    )
    try:
        llm = llm or make_local_llm()
        # The reply language is decided here, not left to the model: qwen3 sometimes
        # answered an English request in Georgian when the product names were Georgian.
        language = "Georgian" if re.search(r"[\u10d0-\u10ff]", request) else "English"
        answer = llm.invoke(
            [
                SystemMessage(f"{AI_PROMPT} Reply in {language}."),
                HumanMessage(f"Request: {request}\n\nProducts:\n{listing}"),
            ]
        )
    except Exception as e:  # noqa: BLE001 - Ollama down / model missing must not break `find`
        return (
            f"AI recommendation unavailable ({type(e).__name__}: {str(e)[:120]}). "
            f"Is Ollama running, and is the model pulled (ollama pull {LOCAL_LLM_MODEL})?"
        )
    text = answer.content if isinstance(answer.content, str) else str(answer.content)
    # Safety net in case a model ignores reasoning=False: drop any <think> block.
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
