"""The parts finder web page: a FastAPI server for one static page (part C).

Endpoints:
  GET  /                    the page (static/index.html); CSS, JS and fonts under /static
  GET  /api/meta            categories and stores with product counts, example queries
  GET  /api/search          catalog results at once, grouped across stores
  GET  /api/stream          server-sent events, in order: web results (only when the
                            catalog has no good match), then the local qwen3
                            recommendation token by token, then "done"
  POST /api/suggest-store   "Know a store we're missing?": queue a domain for vetting

Why two requests: catalog results take ~0.1 s, the web search up to 20 s, and qwen3 on a
laptop CPU about a minute. The page shows the catalog at once and lets the slow parts
stream in afterwards over one EventSource connection (server-sent events: plain HTTP,
one-way, built into every browser, unlike WebSockets).

Everything the page shows comes from the catalog or the store pages; the AI text may only
cite products by their number in the list it was given ("[2]"), and the page drops any
citation that isn't in that list.

Pipeline position: scrape -> catalog -> search -> [user interface]. Started by `higgs web`
(or `./run.sh web`). The CLI keeps working alongside it.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from higgs_agent.ai_pick import (
    ai_messages,
    ai_unavailable,
    make_local_llm,
    strip_think,
    structured_pick_async,
)
from higgs_agent.catalog import db
from higgs_agent.catalog.categories import OUT_OF_SCOPE_CATEGORY, TAXONOMY
from higgs_agent.catalog.grouping import MATCH_KEY_SQL, group_members, match_keys
from higgs_agent.catalog.models import Product
from higgs_agent.catalog.normalize import display_name
from higgs_agent.config import (
    AI_MAX_TOKENS,
    AI_PRODUCTS,
    LOCAL_LLM_KEEP_ALIVE,
    LOCAL_LLM_MODEL,
    OLLAMA_URL,
    WEB_SEARCH_ENABLED,
    load_stores,
)
from higgs_agent.search.hybrid import HybridResult, VectorSearch, hybrid_search
from higgs_agent.search.keyword import Filters, filter_sql
from higgs_agent.search.web import WebSearchUnavailable, search_web

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
RESULT_LIMIT = 24  # products per search (grouped into fewer cards when stores share them)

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

# A manufacturer code worth showing: 5+ characters with at least one letter and one digit.
_MODEL_CODE = re.compile(r"^(?=.*[A-Za-z])(?=.*\d)[\w./-]{5,}$")

# A domain typed into the "Know a store we're missing?" box, after removing "https://",
# "www." and any path: labels of letters, digits and hyphens joined by dots.
_DOMAIN = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$")


# ===== Grouping: one card per product, one row per store =====
@dataclass
class Card:
    """One result card: a product and every store that sells it (same group_key)."""

    id: str  # stable id for the page ("g-" + group key or product id)
    product: Product  # the product the search matched (its name and category are shown)
    offers: list[Product] = field(default_factory=list)  # one per store, cheapest first
    signals: list[str] = field(default_factory=list)  # which searches found it

    @property
    def best(self) -> Product:
        """The offer to recommend: cheapest in-stock one with a known price, else the first."""
        priced = [o for o in self.offers if o.price_gel is not None and o.in_stock is not False]
        return min(priced, key=lambda o: o.price_gel) if priced else self.offers[0]


def _offer_key(product: Product) -> tuple:
    """Sort key for a card's rows: in-stock first, then cheapest, unknown prices last."""
    return (product.in_stock is False, product.price_gel is None, product.price_gel or 0.0)


def group_products(conn: sqlite3.Connection, hits: list[tuple[Product, list[str]]]) -> list[Card]:
    """Group search hits into cards, adding the other stores that sell the same product.

    Products share a card when they are the same product across stores: the cross-store
    group from catalog/grouping.py (`higgs regroup`), else the strict group_key. A card has
    at most ONE row per store: two listings of one store in a group are variants (an HDMI
    cable series "HD104" in 1 m and 5 m), so the second gets its own card. The other
    stores' offers come from the catalog even when the search didn't rank them, so every
    card shows the full price comparison. Read-only.
    """
    keys_of = match_keys(conn, [p.id for p, _ in hits])
    cards: dict[str, Card] = {}
    for product, signals in hits:
        key = keys_of.get(product.id, product.id)
        card = cards.get(key)
        if card and any(o.url == product.url for o in card.offers):
            card.signals = sorted(set(card.signals) | set(signals))  # found twice
            continue
        if card and any(o.store == product.store for o in card.offers):
            key = product.id  # the same store again: a variant, so a card of its own
        cards[key] = Card(id=f"g-{key}"[:80], product=product, offers=[product], signals=signals)

    # The other stores' offers, for all cards at once; cheapest first, so a store with
    # several listings in a group contributes its cheapest one.
    members = group_members(conn, list(cards))
    offers = sorted(((k, db.row_to_product(r)) for k, r in members), key=lambda x: _offer_key(x[1]))
    for key, offer in offers:
        card = cards.get(key)
        if card and all(o.store != offer.store for o in card.offers):
            card.offers.append(offer)
    for card in cards.values():
        card.offers.sort(key=_offer_key)
    return list(cards.values())


def browse_most_stores(
    conn: sqlite3.Connection, filters: Filters, limit: int
) -> list[tuple[Product, list[str]]]:
    """Products within the filters, those sold by the most stores first (no query).

    The store count is per cross-store group (catalog/grouping.py MATCH_KEY_SQL); a
    product in no group counts as one store. Then in stock first, then cheapest. Read-only.
    """
    where, args = filter_sql(filters)
    # keyed: every searchable product with its group key; counts: stores per group.
    rows = conn.execute(
        f"""WITH keyed AS (
                SELECT p.id, p.store, {MATCH_KEY_SQL} AS k FROM products p
                LEFT JOIN product_groups g ON g.product_id = p.id
                WHERE p.category != 'out_of_scope'),
            counts AS (SELECT k, COUNT(DISTINCT store) AS n FROM keyed GROUP BY k)
            SELECT p.* FROM products p
            JOIN keyed ON keyed.id = p.id JOIN counts ON counts.k = keyed.k
            WHERE {where}
            ORDER BY counts.n DESC, p.in_stock IS 0, p.price_gel IS NULL, p.price_gel
            LIMIT ?""",
        [*args, limit],
    ).fetchall()
    return [(db.row_to_product(r), ["filters"]) for r in rows]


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


def card_json(card: Card) -> dict[str, Any]:
    """One result card. `cheapest` is the store row to highlight (None if no prices)."""
    best = card.best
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
    make_llm: Callable[[], Any] = lambda: make_local_llm(num_predict=AI_MAX_TOKENS),
    vectors: VectorSearch | None | Literal["auto"] = "auto",
    web_enabled: bool = WEB_SEARCH_ENABLED,
) -> FastAPI:
    """Build the FastAPI app. The arguments let tests swap in an in-memory catalog, a fake
    web search, a fake LLM and no vector index, so no test touches the network."""
    app = FastAPI(title="Parts finder", docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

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

    def run_search(q: str, filters: Filters, sort: str) -> tuple[HybridResult, list[Card]]:
        """Search and group (blocking: runs in a worker thread)."""
        conn = connect()
        result = hybrid_search(conn, q, filters=filters, limit=RESULT_LIMIT, vectors=vectors)
        hits = [(h.product, h.signals) for h in result.hits]
        if not q.strip() and sort == "stores":
            # Browsing without a query: the products most stores carry, not the cheapest 24.
            hits = browse_most_stores(conn, filters, RESULT_LIMIT * 3)
        cards = group_products(conn, hits)
        if sort == "price":
            cards.sort(key=lambda c: (c.best.price_gel is None, c.best.price_gel or 0.0))
        elif sort == "stores":
            # Most distinct stores first, then in stock, then cheapest.
            cards.sort(
                key=lambda c: (
                    -len({o.store for o in c.offers}),
                    c.best.in_stock is False,
                    c.best.price_gel is None,
                    c.best.price_gel or 0.0,
                )
            )
        return result, cards[:RESULT_LIMIT]

    # ----- The page -----
    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        """The single page; everything else is loaded by its JavaScript."""
        return FileResponse(STATIC_DIR / "index.html")

    # ----- Filter options -----
    @app.get("/api/meta")
    def meta() -> dict[str, Any]:
        """Categories (with subcategory counts) and stores for the filter panel, plus the
        example chips. Out-of-scope products are not counted."""
        conn = connect()
        counts: dict[str, dict[str, int]] = {}
        for row in conn.execute(
            "SELECT category, COALESCE(subcategory, ''), COUNT(*) FROM products "
            "WHERE category != ? GROUP BY 1, 2",
            (OUT_OF_SCOPE_CATEGORY,),
        ):
            counts.setdefault(row[0], {})[row[1]] = row[2]
        categories = [
            {"key": cat, "count": sum(counts[cat].values())}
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
        return {"categories": categories, "stores": stores, "examples": EXAMPLES}

    # ----- Catalog results -----
    @app.get("/api/search")
    async def search(
        q: str = "",
        category: list[str] = Query(default=[]),  # noqa: B008 - FastAPI's way to read ?category=a&category=b
        store: list[str] = Query(default=[]),  # noqa: B008
        min_price: float | None = None,
        max_price: float | None = None,
        in_stock: bool = True,
        sort: Literal["relevance", "price", "stores"] = "relevance",
    ) -> dict[str, Any]:
        """Catalog results for the page, grouped into cards. The search itself blocks
        (SQLite, one embedding call), so it runs in a worker thread."""
        filters = filters_from(category, store, min_price, max_price, in_stock)
        result, cards = await run_in_threadpool(run_search, q, filters, sort)
        return {
            "query": q,
            "kind": result.kind,
            "good": result.good,
            "message": message_json(result, len(cards)),
            "did_you_mean": result.did_you_mean,
            "relaxed": result.relaxed,
            "budget": result.parsed.max_price,
            "cards": [card_json(c) for c in cards],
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
        sort: Literal["relevance", "price", "stores"] = "relevance",
        ai: bool = True,
    ) -> StreamingResponse:
        """Server-sent events for the slow parts (see module docstring)."""
        filters = filters_from(category, store, min_price, max_price, in_stock)
        events = _events(request, q, filters, sort, ai)
        # X-Accel-Buffering: no stops proxies (if any) from holding events back.
        return StreamingResponse(
            events,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def _events(
        request: Request, q: str, filters: Filters, sort: str, ai: bool
    ) -> AsyncIterator[str]:
        """The event stream: web (if needed), then the AI pick, then done."""
        result, cards = await run_in_threadpool(run_search, q, filters, sort)
        # The AI's candidates: (card id, offer to recommend, number of stores selling it).
        for_ai: list[tuple[str, Product, int]] = [
            (c.id, c.best, len({o.store for o in c.offers})) for c in cards[:AI_PRODUCTS]
        ]

        # Step 1: the web, only when the catalog has no good match (same rule as `find`).
        if q.strip() and not result.good and web_enabled:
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
                web_cards = [Card(id=f"w-{i}", product=p, offers=[p]) for i, p in enumerate(found)]
                # First for the AI: the catalog had no good match, so these may answer the
                # request better than its relaxed cards (the AI sees AI_PRODUCTS at most).
                for_ai = [(c.id, c.product, 1) for c in web_cards] + for_ai
                yield _event("web", {"status": "ok", "cards": [card_json(c) for c in web_cards]})
            except WebSearchUnavailable as e:
                yield _event("web", {"status": "unavailable", "reason": str(e)})

        # Step 2: the AI pick (ai_pick.py): a structured pick turned into a sentence by
        # code; if that fails, the free-text answer, streamed token by token.
        if ai and for_ai and q.strip():
            for_ai = for_ai[:AI_PRODUCTS]
            ids = [card_id for card_id, _, _ in for_ai]
            products = [p for _, p, _ in for_ai]
            counts = [n for _, _, n in for_ai]
            yield _event("ai_start", {"refs": ids})
            text = ""
            try:
                llm = make_llm()
                picked = await structured_pick_async(llm, q, products, counts)
                if picked is not None:
                    yield _event("ai_done", {"text": picked.text, "reason": picked.reason})
                    yield _event("done", {})
                    return
                messages = ai_messages(q, products, cite=True)
                # astream: LangChain's async streaming; each chunk is a few characters.
                async for chunk in llm.astream(messages):
                    if await request.is_disconnected():
                        return  # a new search replaced this one: stop the model now
                    piece = chunk.content if isinstance(chunk.content, str) else ""
                    text += piece
                    if piece:
                        yield _event("ai_token", {"text": piece})
                yield _event("ai_done", {"text": strip_think(text)})
            except Exception as e:  # noqa: BLE001 - Ollama down / model missing: say so
                yield _event("ai_error", {"reason": ai_unavailable(e)})
        yield _event("done", {})

    # ----- "Know a store we're missing?" -----
    @app.post("/api/suggest-store")
    def suggest_store(body: StoreSuggestion) -> dict[str, str]:
        """Queue a suggested domain for `higgs discover` to vet. Statuses: queued, known
        (already in config/stores.yaml), already_queued, invalid."""
        domain = normalize_domain(body.domain)
        if domain is None:
            return {"status": "invalid"}
        if any(s.domain == domain for s in load_stores()):
            return {"status": "known", "domain": domain}
        added = db.add_candidate(connect(), domain, "web-form")
        return {"status": "queued" if added else "already_queued", "domain": domain}

    return app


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
    vectors_or_default("auto")
    vocabulary_for(db.connect())
    # Load the AI model in the background, so the first AI pick doesn't wait for it.
    threading.Thread(target=warm_up_model, daemon=True).start()

    url = f"http://{host}:{port}/"
    if open_browser:
        threading.Timer(1.0, webbrowser.open, args=[url]).start()
    print(f"Parts finder running at {url} (Ctrl+C to stop)")
    uvicorn.run(create_app(), host=host, port=port, log_level="warning")
