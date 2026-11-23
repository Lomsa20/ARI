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
from dataclasses import dataclass
from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from higgs_agent.catalog.models import Product
from higgs_agent.catalog.normalize import display_name
from higgs_agent.config import (
    AI_MAX_TOKENS,
    AI_PRODUCTS,
    FIND_LIMIT,
    LOCAL_LLM_KEEP_ALIVE,
    LOCAL_LLM_MODEL,
    OLLAMA_URL,
    WEB_SEARCH_ENABLED,
)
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


# ===== Optional AI summary (--ai) =====
# Kept short on purpose: on a laptop CPU the model reads ~35-40 prompt tokens/s, so every
# sentence here costs time on every request (config.py AI_PRODUCTS notes the numbers).
AI_PROMPT = (
    "Recommend the best product for the request in at most 2 sentences, using ONLY the "
    "numbered products. Never mention a product, price or store that is not in the list, "
    "and never invent specifications. Prices are in GEL. A product marked 'web' is from a "
    "live web search and unverified: say so if you recommend it. If none fits, say so."
)


def make_local_llm(num_predict: int = AI_MAX_TOKENS, model: str = LOCAL_LLM_MODEL) -> BaseChatModel:
    """The local model (qwen3 in Ollama) with thinking switched off (reasoning=False).

    Without that, qwen3 writes a long <think> section first, which is slow on a laptop CPU
    and not wanted for a 2-sentence pick. temperature=0 keeps the answer repeatable.
    num_predict caps the answer in tokens (a runaway answer would keep the user waiting);
    `higgs classify --local` passes more for its JSON lists. keep_alive keeps the model
    loaded between requests, so a pick after a pause doesn't start with a reload.
    """
    from langchain_ollama import ChatOllama  # imported here: only needed with --ai

    return ChatOllama(
        model=model,
        base_url=OLLAMA_URL,
        reasoning=False,
        temperature=0,
        num_predict=num_predict,
        keep_alive=LOCAL_LLM_KEEP_ALIVE,
    )


# Extra instruction for the web page, which turns "[2]" into a link to product 2.
CITE_INSTRUCTION = " Refer to products only in square brackets, like [2], best first."


def ai_messages(
    request: str, products: list[Product], *, cite: bool = False
) -> list[SystemMessage | HumanMessage]:
    """The prompt for a recommendation grounded in `products` only (numbered from 1).

    Only the first AI_PRODUCTS products, in a compact form: name (store id removed, cut
    to 60 characters), price, store, plus "web" / "out of stock" when they apply. URLs
    and the other columns were left out: the model needs none of them to choose, and
    each costs prompt time. cite=True asks for "[n]" references (the web page links them
    to the result cards). The reply language is decided here, not left to the model:
    qwen3 sometimes answered an English request in Georgian when the product names were
    Georgian.
    """
    lines = []
    for i, p in enumerate(products[:AI_PRODUCTS], start=1):
        price = f"{p.price_gel:g} GEL" if p.price_gel is not None else "price unknown"
        extra = " | web" if p.source == "web" else ""
        extra += " | out of stock" if p.in_stock is False else ""
        lines.append(f"{i}. {display_name(p.name)[:60]} | {price} | {p.store}{extra}")
    listing = "\n".join(lines)
    language = "Georgian" if re.search(r"[\u10d0-\u10ff]", request) else "English"
    system = AI_PROMPT + (CITE_INSTRUCTION if cite else "") + f" Reply in {language}."
    return [
        SystemMessage(system),
        HumanMessage(f"Request: {request}\n\nProducts:\n{listing}"),
    ]


def strip_think(text: str) -> str:
    """Remove a <think>...</think> block, in case a model ignores reasoning=False."""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


def ai_unavailable(error: Exception) -> str:
    """The message shown when the local model can't answer (Ollama down, model missing)."""
    return (
        f"AI recommendation unavailable ({type(error).__name__}: {str(error)[:120]}). "
        f"Is Ollama running, and is the model pulled (ollama pull {LOCAL_LLM_MODEL})?"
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
    try:
        llm = llm or make_local_llm()
        answer = llm.invoke(ai_messages(request, products))
    except Exception as e:  # noqa: BLE001 - Ollama down / model missing must not break `find`
        return ai_unavailable(e)
    text = answer.content if isinstance(answer.content, str) else str(answer.content)
    return strip_think(text)
