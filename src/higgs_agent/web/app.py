"""The parts finder web page: a FastAPI server for one static page (part C).

Endpoints:
  GET  /                    the page (static/index.html): Home, or the agent's Results
                            with ?q=; CSS, JS and fonts under /static
  GET  /browse              the same page as the Browse screen (plain search, no agent)
  GET  /api/meta            categories and stores with product counts, example queries,
                            the AI model's name
  GET  /api/search          catalog results at once, grouped across stores, with the
                            query's category counts
  GET  /api/stream          server-sent events from the AI agent (agent/graph.py): each
                            tool call as it starts and ends (tool_start, tool_done), its web
                            results (web_start, web), its answer (ai_done) or ai_error,
                            then "done". Without the AI, only web results, and only when
                            the catalog has no good match.
  GET  /api/chat            one chat turn (server-sent events): the merged request with
                            its chips, then the agent's events; the result is stored
  GET  /api/conversations   the chat's conversations (sidebar); /{thread}: one's turns
  POST /api/suggest-store   "Know a store we're missing?": queue a domain for vetting

Why two requests: catalog results take ~0.1 s, the agent 20-45 s on a laptop CPU (more
with a web search). The page shows the catalog at once and lets the agent's steps stream
in afterwards over one EventSource connection (server-sent events: plain HTTP, one-way,
built into every browser, unlike WebSockets).

Everything the page shows comes from the catalog or the store pages. The agent's answer
is a sentence code writes from a template; it cites products by their number in the
lists the model saw ("[2]"), and the page drops any citation that isn't on the page.

Public-site guards (web/guard.py; security review, 2026-11-26): rate limits on agent
turns (a friendly "busy" event over them), inputs over 200 characters refused (a
"too_long" event or a 400 with that code), guest sessions (each browser sees only its own
history and conversations), a daily cap on store suggestions, and generic error codes to
the browser (details only in the server's log).

Pipeline position: scrape -> catalog -> search -> [user interface]. Started by `higgs web`
(or `./run.sh web`). The CLI keeps working alongside it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlencode

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders

from higgs_agent.agent.chat import (
    Memory,
    constraints,
    merge_request,
    rewrite_request,
    thread_memory,
)
from higgs_agent.agent.clarify import clarify
from higgs_agent.agent.graph import AGENT_MAX_TOKENS, MAX_THREAD_CHARS, Answer, run_agent
from higgs_agent.agent.live import Live, check_live
from higgs_agent.agent.tools import CHECK_TIMEOUT_S, Found, Toolbox
from higgs_agent.ai_pick import agent_model_name, ai_unavailable, make_agent_llm
from higgs_agent.catalog import cloud_images, db
from higgs_agent.catalog.categories import OUT_OF_SCOPE_CATEGORY, TAXONOMY
from higgs_agent.catalog.grouping import MATCH_KEY_SQL, Card, group_products
from higgs_agent.catalog.images import THUMBS_DIR, best_images, thumb_url
from higgs_agent.catalog.models import Product
from higgs_agent.catalog.normalize import display_name
from higgs_agent.config import (
    AGENT_LOCAL,
    LOCAL_LLM_KEEP_ALIVE,
    LOCAL_LLM_MODEL,
    OLLAMA_URL,
    SEMANTIC_SEARCH_ENABLED,
    WEB_SEARCH_ENABLED,
    load_stores,
)
from higgs_agent.scrapers.http import Page, PoliteClient
from higgs_agent.search.budget import BudgetPick
from higgs_agent.search.hybrid import BUDGET_FLOOR, HybridResult, VectorSearch, hybrid_search
from higgs_agent.search.keyword import Filters, filter_sql, parse_request
from higgs_agent.search.web import WebSearchUnavailable, search_web
from higgs_agent.web import history
from higgs_agent.web.guard import (
    MAX_INPUT_CHARS,
    SUGGESTIONS_PER_DAY,
    GuestSession,
    Limits,
    client_ip,
    too_long,
)
from higgs_agent.web.suggest import SuggestionWorker
from higgs_agent.web.suggest import status as suggest_status
from higgs_agent.web.timings import PickTimes

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
RESULT_LIMIT = 24  # cards per page
SEARCH_TOP = 240  # hits a text search ranks (10 pages); a search that fills them says "Top N"
CACHE_SECONDS = 600  # a ranked list is reused this long, so pages 2, 3, ... slice the same list
CACHE_SIZE = 32  # ranked lists kept (one per query + filters + sort)

# Example chips under the search box. Each one must return good results (they are also
# in eval/queries.yaml as type "chip", so `higgs eval` checks them).
EXAMPLES = [
    "Arduino Uno",
    "RTX 5060 under 2000 GEL",
    "ვიდეო ბარათი 2000 ლარამდე",
    "HDMI კაბელი",
    "BC547 transistor",
    "უსადენო მაუსი",
    "27 inch monitor under 600 GEL",
    "ESP32",
]

# The result orders the page offers: relevance (the search's ranking), price low to high,
# price high to low, most stores first, newest (most recently added to the catalog) first.
Sort = Literal["relevance", "price", "price_desc", "stores", "newest"]

# A manufacturer code worth showing: 5+ characters with at least one letter and one digit.
_MODEL_CODE = re.compile(r"^(?=.*[A-Za-z])(?=.*\d)[\w./-]{5,}$")

# A domain typed into the "Know a store we're missing?" box, after removing "https://",
# "www." and any path: labels of letters, digits and hyphens joined by dots.
_DOMAIN = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$")


# ===== Browsing without a query =====
def browse_page(
    conn: sqlite3.Connection, filters: Filters, sort: str, page: int, size: int
) -> tuple[list[Card], int, int]:
    """One page of cards for a search without words (only filters, maybe a budget).

    Paged in SQL, one card per product group (catalog/grouping.py MATCH_KEY_SQL): a group
    is listed when any of its listings meets the filters, and its card then shows every
    store. Orders: "price" (cheapest in-stock listing first), "price_desc" (dearest
    first), "newest" (the group's most recently added listing first: a product's rowid
    never changes, because db.upsert updates in place) or "stores" (sold by the most
    stores first, then in stock, then cheapest). Every order ends with the group key,
    so no card repeats or disappears between pages. A page past the end gives the last.
    Returns (cards, total cards, the page actually shown). Read-only.
    """
    where, args = filter_sql(filters)
    # keyed: every searchable listing with its group key; counts: stores per group;
    # matching: the groups with a listing that meets the filters, with their sort values.
    ctes = f"""WITH keyed AS (
            SELECT p.id, p.store, {MATCH_KEY_SQL} AS k FROM products p
            LEFT JOIN product_groups g ON g.product_id = p.id
            WHERE p.category != 'out_of_scope'),
        counts AS (SELECT k, COUNT(DISTINCT store) AS n FROM keyed GROUP BY k),
        matching AS (
            SELECT keyed.k, MIN(p.id) AS first_id,
                   MIN(CASE WHEN p.in_stock IS NOT 0 THEN p.price_gel END) AS best,
                   MAX(p.in_stock IS NOT 0) AS available, MAX(p.rowid) AS added
            FROM products p JOIN keyed ON keyed.id = p.id
            WHERE {where} GROUP BY keyed.k)"""
    total = conn.execute(f"{ctes} SELECT COUNT(*) FROM matching", args).fetchone()[0]
    pages = max(1, -(-total // size))  # ceiling division
    page = min(max(page, 1), pages)
    order = {
        "price": "best IS NULL, best, matching.k",
        "price_desc": "best IS NULL, best DESC, matching.k",  # unknown prices still last
        "newest": "added DESC, matching.k",
    }.get(sort, "counts.n DESC, available DESC, best IS NULL, best, matching.k")
    rows = conn.execute(
        f"""{ctes} SELECT p.* FROM matching JOIN counts ON counts.k = matching.k
            JOIN products p ON p.id = matching.first_id
            ORDER BY {order} LIMIT ? OFFSET ?""",
        [*args, size, (page - 1) * size],
    ).fetchall()
    # One listing per group: group_products adds the other stores' offers to its card.
    cards = group_products(conn, [(db.row_to_product(r), ["filters"]) for r in rows])
    return cards, total, page


def sort_cards(cards: list[Card], sort: str, added: dict[str, int] | None = None) -> list[Card]:
    """Cards in the chosen order; "relevance" keeps the ranking. The card id is the last
    tie-breaker, so equal prices always come in the same order. added: card id -> when it
    entered the catalog (its newest listing's rowid; see added_order), for "newest"."""
    if sort == "price":
        return sorted(
            cards, key=lambda c: (c.best.price_gel is None, c.best.price_gel or 0.0, c.id)
        )
    if sort == "price_desc":  # dearest first; unknown prices still last
        return sorted(
            cards, key=lambda c: (c.best.price_gel is None, -(c.best.price_gel or 0.0), c.id)
        )
    if sort == "newest" and added is not None:
        return sorted(cards, key=lambda c: (-added.get(c.id, 0), c.id))
    if sort == "stores":
        # Most distinct stores first, then in stock, then cheapest.
        return sorted(
            cards,
            key=lambda c: (
                -len({o.store for o in c.offers}),
                c.best.in_stock is False,
                c.best.price_gel is None,
                c.best.price_gel or 0.0,
                c.id,
            ),
        )
    return cards


def added_order(conn: sqlite3.Connection, cards: list[Card]) -> dict[str, int]:
    """Card id -> the rowid of its newest listing: a product's rowid is fixed when it is
    first stored (db.upsert updates rows in place), so a larger one was added later.
    Read-only."""
    ids = [o.id for c in cards for o in c.offers]
    rowids: dict[str, int] = {}
    for start in range(0, len(ids), 500):  # SQLite caps the number of ? parameters
        chunk = ids[start : start + 500]
        marks = ",".join("?" * len(chunk))
        rowids.update(conn.execute(f"SELECT id, rowid FROM products WHERE id IN ({marks})", chunk))
    return {c.id: max((rowids.get(o.id, 0) for o in c.offers), default=0) for c in cards}


@dataclass
class ResultPage:
    """One page of a search, as the page shows it."""

    result: HybridResult
    cards: list[Card]  # this page's cards
    total: int  # cards in the whole search; with `top`, only the top-ranked ones
    top: bool  # True: the ranking stopped at SEARCH_TOP hits, so `total` isn't everything
    page: int  # the page shown (a page past the end becomes the last one)
    pages: int


# ===== JSON for the page =====
def offer_json(product: Product) -> dict[str, Any]:
    """One store row of a card."""
    return {
        "store": product.store,
        "url": product.url,
        "price": product.price_gel,
        "original_price": product.original_price_gel,
        "in_stock": product.in_stock,
        "checked": product.scraped_at.date().isoformat(),
        "source": "web" if product.source == "web" else "catalog",
    }


def picture(image: str | None, cloud: bool = False) -> dict[str, str] | None:
    """A card's picture URLs ({small, large}) for an image `best_images` chose (one the
    thumbnail table marks good: not a placeholder, not failed), or None (the category
    icon).

    In order: the local thumbnails (160 and 320 px, served from /thumbs) when `higgs
    thumbs` made them, as on the laptop; the higgs-images Worker's copies when the photo
    was uploaded (`cloud`, see catalog/cloud_images.py) and IMAGES_BASE_URL is set, as on
    Render, which has no data/thumbs (gitignored, 371 MB); otherwise the store's own image
    URL. The page swaps any picture that fails to load (a store refusing hotlinks) for the
    category icon (app.js renderThumb), so none shows broken.
    """
    if not image:
        return None
    small = thumb_url(image, 160)
    if (THUMBS_DIR / small.removeprefix("/thumbs/")).exists():
        return {"small": small, "large": thumb_url(image, 320)}
    if cloud and cloud_images.IMAGES_BASE_URL:
        return {
            "small": cloud_images.cloud_url(image, 160),
            "large": cloud_images.cloud_url(image, 320),
        }
    if image.startswith(("https://", "http://")):
        return {"small": image, "large": image}
    return None


def card_json(card: Card, image: str | None = None, cloud: bool = False) -> dict[str, Any]:
    """One result card. `cheapest` is the store row to highlight (None if no prices).

    image: the original URL of the card's picture (the largest among its stores, see
    catalog/images.best_images); the page gets its local thumbnails, its cloud copies
    (`cloud`: uploaded to the higgs-images Worker), the store's URL, or none.
    """
    best = card.best
    thumb = picture(image, cloud)
    return {
        "id": card.id,
        "name": display_name(card.product.name),
        "stores": len({o.store for o in card.offers}),
        "category": card.product.category,
        "subcategory": card.product.subcategory,
        # Only codes that mix letters and digits (V531-012R): bare store SKUs ("11708",
        # "A2") mean nothing to a buyer.
        "part_numbers": [c for c in card.product.part_numbers if _MODEL_CODE.match(c)][:3],
        "image": card.product.image_url,
        "thumb": thumb,  # thumbnails, else the store's image URL, or None: category icon
        "offers": [offer_json(o) for o in card.offers],
        "cheapest": best.url if best.price_gel is not None else None,
        "min_price": best.price_gel,
        "signals": card.signals,
    }


def message_json(result: HybridResult, count: int) -> dict[str, Any]:
    """What the page says above the results, as a key plus values, so it can be worded in
    Georgian or English (the page has the texts). `note` is the English line from search."""
    params: dict[str, Any] = {"count": count}
    if result.kind == "over_budget":
        params["max"] = result.parsed.max_price
        params["cheapest"] = result.products[0].price_gel if result.products else None
    return {"key": result.kind, "params": params, "note": result.note}


# ===== The app =====
class StoreSuggestion(BaseModel):
    """Body of POST /api/suggest-store."""

    domain: str = Field(max_length=200, description="A store's domain or URL, as typed")


def normalize_domain(text: str) -> str | None:
    """'https://www.NewShop.ge/en/x' -> 'newshop.ge'; None if it isn't a domain."""
    text = text.strip().lower()
    text = re.sub(r"^[a-z]+://", "", text).split("/")[0].split("?")[0].split(":")[0]
    text = text.removeprefix("www.")
    return text if _DOMAIN.match(text) else None


def create_app(
    *,
    connect: Callable[[], sqlite3.Connection] = db.connect,
    web_search: Callable[..., list[Product]] = search_web,
    # The agent's model: Ollama's qwen3:8b locally, the LLM_PROVIDER model when hosted.
    make_llm: Callable[[], Any] = lambda: make_agent_llm(num_predict=AGENT_MAX_TOKENS),
    vectors: VectorSearch | None | Literal["auto"] = "auto",
    web_enabled: bool = WEB_SEARCH_ENABLED,
    fetch_page: Callable[[str], Page] | None = None,
    pick_times: PickTimes | None = None,
    limits: Limits | None = None,
    suggestions_per_day: int = SUGGESTIONS_PER_DAY,
    suggestions: SuggestionWorker | None = None,
) -> FastAPI:
    """Build the FastAPI app. The arguments let tests swap in an in-memory catalog, a fake
    web search, a fake LLM, no vector index and a fake page fetch (the agent's
    check_price), so no test touches the network. pick_times: where the AI answer
    times are kept (default data/ai_pick_times.json). limits: the agent turns' rate
    limits (web/guard.py; tests pass looser ones); suggestions_per_day: the store
    suggestions accepted per day."""
    times = pick_times or PickTimes()
    limits = limits or Limits()
    # Checks suggested stores at once, one at a time (web/suggest.py).
    suggestions = suggestions or SuggestionWorker(connect)
    log_to_console()
    app = FastAPI(title="ARI", docs_url=None, redoc_url=None)
    app.add_middleware(GuestSession)  # request.state.session: the browser's guest session

    app.add_middleware(CacheRules)  # Cache-Control for browsers and Cloudflare
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    # Product thumbnails made by `higgs thumbs` (catalog/images.py): local, so the page
    # shows pictures without calling the stores and works offline.
    THUMBS_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/thumbs", StaticFiles(directory=THUMBS_DIR), name="thumbs")

    def filters_from(
        category: list[str], store: list[str], min_price: float | None,
        max_price: float | None, in_stock: bool,
    ) -> Filters:  # fmt: skip
        """The page's filter panel as search Filters."""
        return Filters(
            max_price=max_price,
            min_price=min_price,
            categories=[c for c in category if c in TAXONOMY],
            stores=store,
            in_stock_only=in_stock,
        )

    cache: dict[tuple[str, str, str], tuple[float, HybridResult, list[Card], bool]] = {}

    def ranked(q: str, filters: Filters, sort: str) -> tuple[HybridResult, list[Card], bool]:
        """A text search's cards, all of them, in the chosen order, plus whether the
        ranking was cut at SEARCH_TOP. Cached for CACHE_SECONDS: every page of a search
        slices the same list, even if the meaning-based list timed out on one request.
        Blocking (SQLite, one embedding call): runs in a worker thread."""
        key = (q.strip(), repr(filters), sort)
        hit = cache.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            return hit[1], hit[2], hit[3]
        conn = connect()
        result = hybrid_search(conn, q, filters=filters, limit=SEARCH_TOP, vectors=vectors)
        cards = group_products(conn, [(h.product, h.signals) for h in result.hits])
        added = added_order(conn, cards) if sort == "newest" else None
        cards = sort_cards(cards, sort, added)
        capped = len(result.hits) >= SEARCH_TOP
        if len(cache) >= CACHE_SIZE:  # drop the oldest entry
            cache.pop(min(cache, key=lambda k: cache[k][0]))
        cache[key] = (time.monotonic(), result, cards, capped)
        return result, cards, capped

    def category_counts(q: str, filters: Filters) -> list[dict[str, Any]] | None:
        """Cards per category for a text search, without the page's category filter (so
        the other categories show what choosing them would give); None when browsing
        without words (the page then shows the catalog's counts from /api/meta). The
        ranking is cached, so with no category chosen this costs nothing extra.
        Blocking: runs in a worker thread."""
        parsed = parse_request(q)
        if not parsed.keywords and not parsed.part_numbers:
            return None
        _result, cards, _capped = ranked(q, replace(filters, categories=[]), "relevance")
        counts: dict[str, int] = {}
        for card in cards:
            counts[card.product.category] = counts.get(card.product.category, 0) + 1
        # In the taxonomy's order, like /api/meta, so the list doesn't jump between searches.
        return [{"key": c, "count": counts[c]} for c in TAXONOMY if counts.get(c)]

    def search_page(q: str, filters: Filters, sort: str, page: int = 1) -> ResultPage:
        """One page of results: a ranked text search, or browsing when the request has no
        words (empty, or only a budget). Blocking: runs in a worker thread."""
        parsed = parse_request(q)
        if not parsed.keywords and not parsed.part_numbers:
            # Browse: the filters (plus a budget from the request), paged in SQL.
            browse_filters = replace(filters)
            if parsed.max_price is not None and browse_filters.max_price is None:
                browse_filters.max_price = parsed.max_price
                if browse_filters.min_price is None and not parsed.wants_cheap:
                    browse_filters.min_price = parsed.max_price * BUDGET_FLOOR  # X/2 to X
            # Without words there is nothing to be relevant to: most stores first.
            order = sort if sort in ("price", "price_desc", "newest") else "stores"
            cards, total, page = browse_page(connect(), browse_filters, order, page, RESULT_LIMIT)
            note = f"Catalog: {total} product(s) in the chosen filters"
            result = HybridResult("match" if total else "none", [], note, parsed)
            return ResultPage(result, cards, total, False, page, max(1, -(-total // RESULT_LIMIT)))
        result, cards, capped = ranked(q, filters, sort)
        pages = max(1, -(-len(cards) // RESULT_LIMIT))  # ceiling division
        page = min(max(page, 1), pages)
        shown = cards[(page - 1) * RESULT_LIMIT : page * RESULT_LIMIT]
        return ResultPage(result, shown, len(cards), capped, page, pages)

    # ----- The page -----
    @app.get("/", include_in_schema=False)
    @app.get("/browse", include_in_schema=False)
    def index() -> FileResponse:
        """The single page, for both routes: its JavaScript reads the path and shows Home,
        Results (?q=) or Browse (docs/redesign-spec.md, "Screens")."""
        return FileResponse(STATIC_DIR / "index.html")

    # ----- Filter options -----
    @app.get("/api/meta")
    def meta() -> dict[str, Any]:
        """Categories and stores for the filter panel, plus the example chips.

        A category's count is the number of cards browsing it shows by default: product
        groups (one per product, however many stores sell it) with a listing that isn't
        out of stock. So "PC components 2,600" matches "Showing 1-24 of 2,600". Out-of-scope
        products are not counted.
        """
        conn = connect()
        counts = dict(
            conn.execute(
                f"""SELECT p.category, COUNT(DISTINCT {MATCH_KEY_SQL}) FROM products p
                    LEFT JOIN product_groups g ON g.product_id = p.id
                    WHERE p.category != ? AND (p.in_stock IS NULL OR p.in_stock = 1)
                    GROUP BY p.category""",
                (OUT_OF_SCOPE_CATEGORY,),
            ).fetchall()
        )
        categories = [
            {"key": cat, "count": counts[cat]}
            for cat in TAXONOMY
            if cat in counts and cat != OUT_OF_SCOPE_CATEGORY
        ]
        stores = [
            {"domain": row[0], "count": row[1]}
            for row in conn.execute(
                "SELECT store, COUNT(*) FROM products WHERE category != ? "
                "GROUP BY store ORDER BY COUNT(*) DESC",
                (OUT_OF_SCOPE_CATEGORY,),
            )
        ]
        # ai_seconds: the "usually about N s" hint while the AI works (web/timings.py);
        # model: shown on the pick card ("qwen3:8b · running locally").
        return {
            "categories": categories,
            "stores": stores,
            "examples": EXAMPLES,
            "ai_seconds": round(times.median()),
            "model": agent_model_name(),
            "local": AGENT_LOCAL,  # False when hosted: the page says "cloud", not "local"
        }

    # ----- Catalog results -----
    @app.get("/api/search", response_model=None)  # a dict, or a 400 JSONResponse
    async def search(
        request: Request,
        q: str = "",
        category: list[str] = Query(default=[]),  # noqa: B008 - FastAPI's way to read ?category=a&category=b
        store: list[str] = Query(default=[]),  # noqa: B008
        min_price: float | None = None,
        max_price: float | None = None,
        in_stock: bool = True,
        sort: Sort = "relevance",
        page: int = 1,
        record: bool = False,
    ) -> dict[str, Any] | JSONResponse:
        """One page of catalog results, grouped into cards, with the totals the page
        needs for "Showing 25-48 of 2,832" and the page links. The search itself blocks
        (SQLite, one embedding call), so it runs in a worker thread. A query over
        MAX_INPUT_CHARS gets HTTP 400 {"error": "too_long"} (the page shows a message)."""
        if too_long(q):
            return JSONResponse({"error": "too_long", "max": MAX_INPUT_CHARS}, status_code=400)
        filters = filters_from(category, store, min_price, max_price, in_stock)
        found = await run_in_threadpool(search_page, q, filters, sort, page)
        counts = await run_in_threadpool(category_counts, q, filters)
        result = found.result
        # A new search typed (or a chip, or a history entry): saved in the search history
        # (web/history.py), with the filters, so it can be repeated from there.
        history_id = None
        if record and q.strip():
            params = page_params(q, category, store, min_price, max_price, in_stock, sort)
            history_id = history.add(connect(), q.strip(), params, session=request.state.session)
        # Each card's picture: the largest thumbnailed image among its stores' offers.
        images = best_images(
            connect(), [[o.image_url or "" for o in c.offers] for c in found.cards]
        )
        # Which of those photos the higgs-images Worker has (Render's pictures).
        clouded = cloud_images.uploaded(connect(), [i for i in images if i])
        return {
            "query": q,
            "kind": result.kind,
            "good": result.good,
            "message": message_json(result, len(found.cards)),
            "did_you_mean": result.did_you_mean,
            "relaxed": result.relaxed,
            "budget": result.parsed.max_price,
            "cards": [
                card_json(c, img, img in clouded)
                for c, img in zip(found.cards, images, strict=True)
            ],
            "page": found.page,
            "pages": found.pages,
            "page_size": RESULT_LIMIT,
            "total": found.total,
            "top": found.top,  # total counts only the top-ranked matches
            "history_id": history_id,  # its search-history row (the answer is added later)
            "category_counts": counts,  # cards per category for this query (None: browsing)
        }

    # ----- Web results and the AI pick, streamed -----
    @app.get("/api/stream")
    async def stream(
        request: Request,
        q: str = "",
        category: list[str] = Query(default=[]),  # noqa: B008
        store: list[str] = Query(default=[]),  # noqa: B008
        min_price: float | None = None,
        max_price: float | None = None,
        in_stock: bool = True,
        sort: Sort = "relevance",
        ai: bool = True,
        thread: str | None = None,
        history_id: int | None = None,
    ) -> StreamingResponse:
        """Server-sent events for the slow parts (see module docstring). thread: the chat
        conversation a new search starts (the chat panel continues it); history_id: the
        search-history row that gets the agent's answer. Rate-limited like a chat turn."""
        if too_long(q) or (thread is not None and len(thread) > MAX_THREAD_CHARS):
            return sse(refusal("too_long"))
        filters = filters_from(category, store, min_price, max_price, in_stock)
        session = request.state.session
        if history_id is not None and not history.owns(connect(), history_id, session):
            history_id = None  # another browser's row: the answer isn't written there
        events = _events(request, q, filters, sort, ai, thread=agent_thread(session, thread),
                         history_id=history_id)  # fmt: skip
        return sse(limited(request, events))

    # ----- The guards around a stream -----
    def sse(events: AsyncIterator[str]) -> StreamingResponse:
        """A server-sent-events response. X-Accel-Buffering: no stops proxies (if any)
        from holding events back."""
        return StreamingResponse(
            events,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def refusal(code: str) -> AsyncIterator[str]:
        """A stream that only says why it was refused ("too_long" or "busy"), then "done":
        the page shows a friendly message instead of an error."""
        yield _event(code, {"code": code, "max": MAX_INPUT_CHARS})
        yield _event("done", {})

    async def limited(request: Request, events: AsyncIterator[str]) -> AsyncIterator[str]:
        """`events`, if the visitor's rate limits and the global cap on agent runs allow
        it (web/guard.py), else a "busy" event. The slot is given back when the stream
        ends, or within a second of the visitor closing it (a watcher task: the agent
        itself only notices between its steps, which can be 15 s apart)."""
        visitor = client_ip(request)
        if limits.admit(visitor) is not None:
            log.info("busy: turn refused for a visitor (rate limit or agent cap)")
            async for event in refusal("busy"):
                yield event
            return
        released = False

        def release_once() -> None:
            """Give the slot back exactly once (watcher or the stream's end)."""
            nonlocal released
            if not released:
                released = True
                limits.release(visitor)

        async def watch() -> None:
            """Free the slot as soon as the visitor's connection is gone."""
            while not await request.is_disconnected():
                await asyncio.sleep(1)
            release_once()

        watcher = asyncio.create_task(watch())
        try:
            async for event in events:
                yield event
        finally:
            watcher.cancel()
            release_once()

    def agent_thread(session: str, thread: str | None) -> str | None:
        """The agent's memory key for a page's thread: namespaced by the guest session,
        so one browser can't continue another's conversation by guessing its id."""
        return f"{session[:16]}-{thread}" if thread else None

    def toolbox_for(filters: Filters) -> Toolbox:
        """The agent's tools for one question: the page's search (and its filters), the
        web search, and a polite client for live price checks (agent/tools.py)."""
        # Approved stores only, each redirect's host checked (db.approved_host).
        client = PoliteClient(
            max_retries=1, timeout=CHECK_TIMEOUT_S, allowed_hosts=db.approved_host
        )
        return Toolbox(
            search=lambda query, f: ranked(query, f, "relevance")[:2],
            web_search=lambda query: web_search(query, conn=connect(), new_store=queue_store),
            fetch_page=fetch_page or (lambda url: client.fetch(url, use_cache=False)),
            base_filters=filters,
            web_enabled=web_enabled,
            # Unknown Georgian stores the agent's web search finds: discovery candidates.
            new_store=lambda domain: db.add_candidate(connect(), domain, "agent web search"),
        )

    def queue_store(domain: str) -> None:
        """An unknown Georgian store the agent's web search saw (never fetched): queued
        as a discovery candidate."""
        db.add_candidate(connect(), domain, "agent web search")

    def clarify_json(q: str, budget: BudgetPick | None, filters: Filters) -> dict[str, Any] | None:
        """agent/clarify.py's options for the page (products as cards), or None.
        Blocking (one catalog search): runs in a worker thread."""

        def good_matches(query: str) -> list[Product]:
            """The good matches of the page's ranked search, one product per card."""
            result, cards, _capped = ranked(query, filters, "relevance")
            return [c.best for c in cards] if result.good else []

        found = clarify(q, budget, good_matches)
        if found is None:
            return None
        for key in ("keep_terms", "keep_budget"):
            product = found[key]
            found[key] = product_json(product, thumb_of(product)) if product else None
        return found

    async def memory_of(thread: str, session: str) -> Memory:
        """The thread's last request and pick price: from the agent's memory (RAM), else
        from this session's stored conversation (after a restart, or once the memory
        dropped an idle thread, agent/graph.py touch_thread)."""
        memory = await thread_memory(agent_thread(session, thread))
        if memory.request:
            return memory
        turns = history.turns_of(connect(), thread, session=session)
        if not turns:
            return memory
        last = turns[-1]
        pick = (last["result"] or {}).get("pick") or {}
        return Memory(last["query"], pick.get("price"))

    def thumb_of(product: Product) -> dict[str, str] | None:
        """A product's picture for the chat's cards (see picture()), or None."""
        image = best_images(connect(), [[product.image_url or ""]])[0]
        return picture(image, bool(image) and image in cloud_images.uploaded(connect(), [image]))

    def live_check(products: list[Product]) -> list[Live]:
        """Code's live check of the top results (agent/live.py); with the test fetch
        when one was given, so tests read canned pages."""
        if fetch_page is not None:
            return check_live(products, fetcher_factory=lambda _store: fetch_page)
        return check_live(products)

    async def _events(
        request: Request,
        q: str,
        filters: Filters,
        sort: str,
        ai: bool,
        *,
        thread: str | None = None,
        history_id: int | None = None,
        user_text: str | None = None,
        chips: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[str]:
        """The event stream: the agent's steps and answer; or, without the AI, web results
        when the catalog has no good match. Then "done". chips: the request's chips as
        the chat's "request" event sent them (default: worked out from q and user_text)."""
        if not (ai and q.strip()):
            async for event in _web_fallback(q, filters, sort):
                yield event
            yield _event("done", {})
            return

        # The agent (agent/graph.py): each tool call is shown as it starts and ends; its
        # web results become the "From the web" cards; the answer cites products as [n].
        yield _event("ai_start", {"refs": []})
        started = time.monotonic()  # timed for the "usually about N s" hint
        web_searched = False
        # A compact trace of the steps, kept with the stored chat turn, so a reopened
        # conversation shows them as they were: catalog counts, the live check (with the
        # pages read, for the price markers), each tool call, and whether the loop stopped.
        trace: dict[str, Any] = {"catalog": None, "live": None, "tools": [], "fallback": False}
        try:
            agent = run_agent(q, llm=make_llm(), toolbox=toolbox_for(filters), live=live_check,
                              thread=thread, user_text=user_text)  # fmt: skip
            async for step in agent:
                if await request.is_disconnected():
                    return  # a new search replaced this one: closing the stream stops the agent
                web_searched = web_searched or step.get("name") == "search_web"
                options = None
                if step["type"] == "answer":
                    # Nothing fits a computer's budget: the two closest and a question.
                    options = await run_in_threadpool(clarify_json, q, step.get("budget"), filters)
                for name, data in agent_events(step, thumb=thumb_of):
                    trace_step(trace, name, data)
                    if name == "ai_done":  # a full answer: its time counts for the hint
                        times.add(time.monotonic() - started)
                        data["ai_seconds"] = round(times.median())
                        data.update(trace=trace, clarify=options, request=q,
                                    chips=chips if chips is not None else constraints(q, user_text), total=(trace["catalog"] or {}).get("total"))  # fmt: skip
                        if history_id:  # the answer (and the whole turn) go into the history
                            history.set_result(connect(), history_id, data["text"], data)
                    yield _event(name, data)
            if trace["fallback"] == "model_error" and not web_searched:
                # The model never answered, so it couldn't ask for the web: the code rule
                # decides instead (web results only when the catalog has no good match).
                async for event in _web_fallback(q, filters, sort):
                    yield event
        except Exception as e:  # noqa: BLE001 - Ollama down / model missing: say so
            # The details stay in the server's log; the page gets a code and words it
            # chose itself (an exception's text can name hosts, paths or keys' names).
            log.warning("agent failed: %s (%s)", ai_unavailable(e), e)
            yield _event("ai_error", {"code": "ai_unavailable"})
            if not web_searched:  # without the AI, the code rule decides about the web
                async for event in _web_fallback(q, filters, sort):
                    yield event
        yield _event("done", {})

    async def _web_fallback(q: str, filters: Filters, sort: str) -> AsyncIterator[str]:
        """Web results when the catalog has no good match (same rule as `find`); used when
        the AI is off or failed, so the agent isn't there to decide."""
        if not q.strip() or not web_enabled:
            return
        result, _cards, _capped = await run_in_threadpool(ranked, q, filters, sort)
        if result.good:
            return
        yield _event("web_start", {})
        try:
            found = await run_in_threadpool(
                lambda: web_search(result.parsed.search_text, conn=connect())
            )
            budget = filters.max_price or result.parsed.max_price
            if budget is not None:
                found = [p for p in found if p.price_gel is not None and p.price_gel <= budget]
            if not found:
                raise WebSearchUnavailable("no store page with product data")
            cards = [Card(id=f"w-{i}", product=p, offers=[p]) for i, p in enumerate(found)]
            yield _event("web", {"status": "ok", "cards": [card_json(c) for c in cards]})
        except WebSearchUnavailable as e:
            log.info("web fallback unavailable: %s", e)
            yield _event("web", {"status": "unavailable", "code": "web_unavailable"})

    # ----- Chat with the agent (the side panel) -----
    @app.get("/api/chat")
    async def chat(
        request: Request,
        thread: str,
        message: str,
        exact: str | None = Query(default=None, alias="request"),
        category: list[str] = Query(default=[]),  # noqa: B008
        store: list[str] = Query(default=[]),  # noqa: B008
        min_price: float | None = None,
        max_price: float | None = None,
        in_stock: bool = True,
        sort: Sort = "relevance",
    ) -> StreamingResponse:
        """One chat turn as server-sent events. The message refines the thread's last
        request (agent/chat.py: details added, a new budget, "cheaper", or a new topic);
        `request` (optional) is the exact request instead, for a removed chip or an answer
        to the agent's question. The "request" event says what is searched, with its chips
        (new or carried over); then the agent's events as for /api/stream, with the
        thread's memory. Saved in the history, with the whole result.
        Guards: a message (or request) over MAX_INPUT_CHARS, or a thread id over
        MAX_THREAD_CHARS, gets a "too_long" event; over the rate limits, "busy"."""
        if too_long(message, exact) or len(thread) > MAX_THREAD_CHARS:
            return sse(refusal("too_long"))
        filters = filters_from(category, store, min_price, max_price, in_stock)
        session = request.state.session

        async def turn() -> AsyncIterator[str]:
            """The merged request, then the agent's events."""
            memory = await memory_of(thread, session)
            if exact:
                merged = exact.strip()
            else:
                # Hosted, the model reads the follow-up like a person would (agent/chat.py;
                # ~1 s on Gemini); code's rules when it can't, and always on the laptop,
                # where qwen3:8b on the CPU would add ~8 s to every message. Never over
                # the input cap.
                rewritten = (
                    None if AGENT_LOCAL else await rewrite_request(make_llm(), memory, message)
                )
                merged = rewritten if rewritten and not too_long(rewritten) else None
                merged = merged or merge_request(memory, message)
            params = page_params(merged, category, store, min_price, max_price, in_stock, sort)
            row = history.add(connect(), merged, params, kind="chat", thread=thread,
                              message=message, session=session)  # fmt: skip
            chips = constraints(merged, None if exact else message)
            yield _event("request", {"text": merged, "history_id": row, "chips": chips})
            async for event in _events(request, merged, filters, sort, True,
                                       thread=agent_thread(session, thread), history_id=row,
                                       user_text=message, chips=chips):  # fmt: skip
                yield event

        return sse(limited(request, turn()))

    # ----- Conversations (the chat's sidebar) -----
    # Guest mode: every call below sees only the browser's own session's rows
    # (request.state.session, set by GuestSession); another browser's thread or row id
    # finds nothing, and deleting it deletes nothing.
    @app.get("/api/conversations")
    def conversation_list(request: Request) -> dict[str, Any]:
        """This browser's chat conversations, most recently active first (web/history.py)."""
        return {"items": history.conversations(connect(), session=request.state.session)}

    @app.get("/api/conversations/{thread}")
    def conversation(request: Request, thread: str) -> dict[str, Any]:
        """One of this browser's conversations: its turns, oldest first, with results."""
        turns = history.turns_of(connect(), thread, session=request.state.session)
        return {"thread": thread, "turns": turns}

    @app.delete("/api/conversations/{thread}")
    def conversation_delete(request: Request, thread: str) -> dict[str, int]:
        """Delete one of this browser's conversations."""
        return {"deleted": history.delete_thread(connect(), thread, session=request.state.session)}

    # ----- Search history -----
    @app.get("/api/history")
    def history_list(request: Request, limit: int = 50) -> dict[str, Any]:
        """This browser's newest searches and chat turns (web/history.py)."""
        rows = history.recent(connect(), min(max(limit, 1), 200), session=request.state.session)
        return {"items": rows}

    @app.delete("/api/history")
    def history_clear(request: Request) -> dict[str, int]:
        """Delete this browser's whole history."""
        return {"deleted": history.delete(connect(), session=request.state.session)}

    @app.delete("/api/history/{row_id}")
    def history_delete(request: Request, row_id: int) -> dict[str, int]:
        """Delete one of this browser's entries."""
        return {"deleted": history.delete(connect(), row_id, session=request.state.session)}

    # ----- "Know a store we're missing?" -----
    @app.post("/api/suggest-store")
    def suggest_store(body: StoreSuggestion) -> dict[str, Any]:
        """Take a suggested store and check it at once, in the background (web/suggest.py).
        Statuses: checking (the page then asks /api/suggest-store/{domain}), known
        (already in config/stores.yaml), added / failed (checked before: its result),
        invalid, limit (the day's suggestions_per_day are used up: suggestions from
        everyone, counted since midnight UTC, so a script can't fill the queue)."""
        domain = normalize_domain(body.domain)
        if domain is None:
            return {"status": "invalid"}
        if any(s.domain == domain for s in load_stores()):
            return {"status": "known", "domain": domain}
        midnight = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        if db.candidates_since(connect(), "web-form", midnight) >= suggestions_per_day:
            log.info("store suggestion refused: the daily cap is reached")
            return {"status": "limit"}
        conn = connect()
        added = db.add_candidate(conn, domain, "web-form")
        state = suggest_status(conn, domain, suggestions)
        if added or state["status"] in ("checking", "unknown"):  # new, or still waiting
            suggestions.submit(domain)
            return {"status": "checking", "domain": domain}
        return state  # checked before: added (with its products) or failed (why)

    @app.get("/api/suggest-store/{domain}")
    def suggestion(domain: str) -> dict[str, Any]:
        """A suggestion's progress for the page's pop-up: checking, added (with its
        product count) or failed (with the reason)."""
        return suggest_status(connect(), domain.strip().lower(), suggestions)

    return app


class CacheRules:
    """ASGI middleware: Cache-Control headers for browsers and Cloudflare (2026-11-28).
    Fonts never change: kept a year. The page, app.js and app.css change with each
    deploy: "no-cache" (the browser asks every time and gets "not modified" when nothing
    changed), so a new version shows at once, not hours later from Cloudflare's copy. The
    API: "no-store" (answers differ per visitor and per minute). Plain ASGI, like
    GuestSession, so streamed answers pass through untouched."""

    def __init__(self, app) -> None:
        """app: the ASGI app it wraps."""
        self.app = app

    @staticmethod
    def rule(path: str) -> str | None:
        """The Cache-Control value for a path, or None to leave the response as it is."""
        if path.startswith("/static/fonts/"):
            return "public, max-age=31536000, immutable"
        if path.startswith("/api/"):
            return "no-store"
        if path.startswith("/static/") or path in ("/", "/browse"):
            return "no-cache"
        return None

    async def __call__(self, scope, receive, send) -> None:
        """Set the header on the response's first message (status and headers)."""
        value = self.rule(scope.get("path", "")) if scope["type"] == "http" else None
        if value is None:
            await self.app(scope, receive, send)
            return

        async def send_with_rule(message) -> None:
            """Replace any Cache-Control the endpoint set."""
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["cache-control"] = value
            await send(message)

        await self.app(scope, receive, send_with_rule)


def log_to_console() -> None:
    """Send this app's log lines (INFO and up) to the console, when nothing has set up
    logging: started by uvicorn directly (Render), only uvicorn's own loggers print, so
    "agent model failed: ..." never reached Render's log. `higgs web` sets up logging
    itself (cli.py: data/logs/higgs.log and the console), and tests capture logs."""
    if logging.getLogger().handlers:
        return  # already set up (the CLI, pytest)
    handler = logging.StreamHandler()  # stderr: Render's log shows it
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    package = logging.getLogger("higgs_agent")
    if not package.handlers:
        package.addHandler(handler)
        package.setLevel(logging.INFO)


def page_params(
    q: str,
    category: list[str],
    store: list[str],
    min_price: float | None,
    max_price: float | None,
    in_stock: bool,
    sort: str,
) -> str:
    """The page's URL parameters for a search (what the history repeats), without the
    defaults, like the page writes them."""
    pairs: list[tuple[str, Any]] = [("q", q)] + [("category", c) for c in category]
    pairs += [("store", s) for s in store]
    if min_price is not None:
        pairs.append(("min_price", f"{min_price:g}"))
    if max_price is not None:
        pairs.append(("max_price", f"{max_price:g}"))
    if not in_stock:
        pairs.append(("in_stock", "false"))
    if sort != "relevance":
        pairs.append(("sort", sort))
    return urlencode(pairs)


def trace_step(trace: dict[str, Any], name: str, data: dict[str, Any]) -> None:
    """Add one page event to a chat turn's trace (see _events). Changes `trace`."""
    if name == "agent_catalog":
        trace["catalog"] = data
    elif name == "live":
        trace["live"] = {
            "n": len(data["results"]), "changed": data["changed"],
            "read": [r["url"] for r in data["results"] if r["status"] == "ok"],
        }  # fmt: skip
    elif name == "tool_done":
        trace["tools"].append({k: data[k] for k in ("name", "by", "status", "detail")})
    elif name == "fallback":
        trace["fallback"] = data.get("code") or True  # "time_limit" or "model_error"


def product_json(product: Product, thumb: dict[str, str] | None) -> dict[str, Any]:
    """A product as one of the chat's cards: name, store, link, price, picture."""
    return {
        "name": display_name(product.name), "store": product.store, "url": product.url,
        "price": product.price_gel, "in_stock": product.in_stock,
        "category": product.category, "web": product.source == "web", "thumb": thumb,
    }  # fmt: skip


def alternative(
    answer: Answer, found: list[Found], budget: BudgetPick | None
) -> tuple[str, Product] | None:
    """The pick card's second option: ("value", the budget rule's best value) for a budget
    request, else ("cheaper", the cheapest real match in stock that costs less than the
    pick). None when there is nothing worth showing (the page hides the strip)."""
    pick = answer.product
    if pick is None:
        return None
    if budget is not None and budget.value is not None and budget.value.url != pick.url:
        return "value", budget.value
    if pick.price_gel is None:
        return None
    cheaper = [
        f.product for f in found
        if f.good and f.product.url != pick.url and f.product.in_stock is not False
        and f.product.price_gel is not None and f.product.price_gel < pick.price_gel
    ]  # fmt: skip
    return ("cheaper", min(cheaper, key=lambda p: p.price_gel or 0.0)) if cheaper else None


def pick_json(
    answer: Answer,
    found: list[Found],
    budget: BudgetPick | None,
    thumb: Callable[[Product], dict[str, str] | None],
) -> dict[str, Any] | None:
    """The agent's pick as the pick card shows it (docs/redesign-spec.md, "Agent pick
    card"), or None when nothing fits. Facts only: the page words the reason from
    `reason` (a code) in its own language; `text` (ai_done) is the agent's full sentence.

    checked: its store page was read during this question (the "live" badge); over: how
    far over the budget it is when nothing fit; decided_by/detail: what the budget rule
    compared ("performance", "refresh rate" with "144 Hz vs 75 Hz")."""
    product = answer.product
    if product is None:
        return None
    stores = found[answer.index].stores if answer.index is not None else 1
    over = None
    if budget is not None and budget.best is None and budget.over is not None:
        limit = budget.budget.limit_gel
        if limit is not None and product.price_gel is not None:
            over = round(product.price_gel - limit, 2)
    alt = alternative(answer, found, budget)
    return {
        "name": display_name(product.name),
        "brand": product.brand,
        "store": product.store,
        "url": product.url,
        "price": product.price_gel,
        "in_stock": product.in_stock,
        "category": product.category,
        "checked": answer.checked,
        "web": product.source == "web",
        "reason": answer.reason,
        "stores": stores,
        "decided_by": budget.decided_by if budget is not None else None,
        "detail": budget.detail if budget is not None else "",
        "over": over,
        "thumb": thumb(product),
        "alternative": None if alt is None else alternative_json(alt, product, budget, thumb),
    }  # fmt: skip


def alternative_json(
    alt: tuple[str, Product],
    pick: Product,
    budget: BudgetPick | None,
    thumb: Callable[[Product], dict[str, str] | None],
) -> dict[str, Any]:
    """The pick card's second card: its facts, how much cheaper it is (`saving`, GEL),
    and for the budget rule's best value, its share of the pick's performance score
    (`share`, %: "~95% of the speed"); `checked` when its page was read live."""
    kind, product = alt
    card = product_json(product, thumb(product))
    saving = None
    if pick.price_gel is not None and product.price_gel is not None:
        saving = round(pick.price_gel - product.price_gel, 2)
    share = None
    if kind == "value" and budget is not None and budget.best_score and budget.value_score:
        share = round(100 * budget.value_score.score / budget.best_score.score)
    checked = budget is not None and product.url in budget.live_urls
    return {**card, "kind": kind, "saving": saving, "share": share, "checked": checked}


def agent_events(
    step: dict[str, Any], thumb: Callable[[Product], dict[str, str] | None] = lambda _p: None
) -> list[tuple[str, dict[str, Any]]]:
    """One agent event (agent/graph.py) as the page's server-sent events.

    tool_start / tool_done: one step each on the pick card and in the chat. search_web
    also opens the "From the web" section (web_start) and fills it with cards (web).
    answer: ai_done, with `refs` (the card id for each product number the AI used, so
    "[n]" can jump to its card), `link` (the store page of the pick) and `pick` (the pick
    card's facts, pick_json; thumb gives its picture). Model timings are not sent.
    """
    kind = step["type"]
    if kind == "catalog":  # code's catalog search: "Searched catalog: 14 found"
        return [("agent_catalog", {"good": step["good"], "total": step["total"]})]
    if kind == "live":  # code's live check: each offer's price now, "was" when it changed
        rows = [
            {"url": x.product.url, "price": x.check.price, "in_stock": x.check.in_stock,
             "was": x.product.price_gel if x.changed else None,
             "status": "ok" if x.check.read else "failed", "cached": x.cached}
            for x in step["results"]
        ]  # fmt: skip
        changed = sum(x.changed for x in step["results"])
        return [("live", {"results": rows, "changed": changed, "seconds": step["seconds"]})]
    if kind == "fallback":  # the model loop stopped; the fixed pipeline answered
        # A code, not the reason's text (which can carry an exception's message).
        timed_out = "passed" in (step["reason"] or "")  # "the model loop passed 45 s"
        return [("fallback", {"code": "time_limit" if timed_out else "model_error"})]
    if kind == "tool_start":
        data = {k: step[k] for k in ("n", "name", "args", "by")}
        extra = [("web_start", {})] if step["name"] == "search_web" else []
        return [("tool_start", data), *extra]
    if kind == "tool_done":
        data = {k: step[k] for k in ("n", "name", "by", "status", "seconds")}
        data["detail"] = public_detail(step["detail"])  # no error texts for the browser
        events = [("tool_done", data)]
        if step["name"] == "search_web" and step["status"] == "ok":
            cards = [
                Card(id=f.card_id, product=f.product, offers=[f.product]) for f in step["found"]
            ]
            events.append(("web", {"status": "ok", "cards": [card_json(c) for c in cards]}))
        elif step["name"] == "search_web" and step["status"] == "failed":
            events.append(("web", {"status": "unavailable", "code": "web_unavailable"}))
        return events
    if kind == "answer":
        found: list[Found] = step["found"]
        pick = step["answer"].product
        link = {"url": pick.url, "store": pick.store} if pick is not None else None
        card = pick_json(step["answer"], found, step.get("budget"), thumb)
        return [(
            "ai_done",
            {"text": step["answer"].text, "reason": step["answer"].reason,
             "refs": [f.card_id for f in found], "link": link, "pick": card},
        )]  # fmt: skip
    return []  # "model" events: timings for logs and measurements only


# The facts of a tool call the page may see (tool_done's detail): counts, the product's
# number, store, link, price and stock, a refusal's rule. Error and reason texts (an
# exception's message, a host that failed) stay in the server's log.
_PUBLIC_DETAIL = ("n", "store", "url", "price", "in_stock", "count", "shown", "good",
                  "category_dropped", "rule")  # fmt: skip


def public_detail(detail: dict[str, Any]) -> dict[str, Any]:
    """A tool call's detail without its error texts (item 7 of the security review)."""
    return {k: v for k, v in detail.items() if k in _PUBLIC_DETAIL}


def _event(name: str, data: dict[str, Any]) -> str:
    """One server-sent event: 'event: <name>' and one 'data:' line of JSON, then a blank line."""
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def warm_up_model() -> None:
    """Ask Ollama to load the AI model now and keep it for LOCAL_LLM_KEEP_ALIVE.

    A generate request without a prompt only loads the model (Ollama's documented way to
    preload). Loading qwen3:8b takes ~4 s from the page cache, longer from disk. Failures
    are only logged: the page works without the AI. Side effect: one request to Ollama.
    """
    import requests

    try:
        requests.post(
            f"{OLLAMA_URL}/api/generate",
            json={"model": LOCAL_LLM_MODEL, "keep_alive": LOCAL_LLM_KEEP_ALIVE},
            timeout=120,
        )
    except requests.RequestException as e:
        log.info("AI model warm-up skipped: %s", e)


def serve(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> None:
    """Run the server (blocking) and open the page in the default browser.

    127.0.0.1: reachable only from this computer. Side effects: a listening socket; the
    browser is opened one second after start, once the server accepts connections.
    """
    import threading
    import webbrowser

    import uvicorn

    # Warm up before listening: opening Chroma and building the typo vocabulary take a few
    # seconds, which would otherwise land on the first search.
    from higgs_agent.search.hybrid import vectors_or_default, vocabulary_for

    print("Loading the search indexes…")
    if SEMANTIC_SEARCH_ENABLED:  # off (SEMANTIC_SEARCH=0): chromadb is never imported
        vectors_or_default("auto")
    vocabulary_for(db.connect())
    # Load the local AI model in the background, so the first AI pick doesn't wait for it.
    # A hosted model (LLM_PROVIDER set) needs no warm-up, and Ollama isn't there.
    if AGENT_LOCAL:
        threading.Thread(target=warm_up_model, daemon=True).start()

    url = f"http://{host}:{port}/"
    if open_browser:
        threading.Timer(1.0, webbrowser.open, args=[url]).start()
    print(f"ARI running at {url} (Ctrl+C to stop)")
    uvicorn.run(create_app(), host=host, port=port, log_level="warning")
