"""The agent's three tools and the rules for using them.

The model (qwen3:8b, agent/graph.py) decides which tool to call and with which
arguments; this module runs the call and writes the compact text the model reads back:

  search_catalog(query, max_price, category)  the hybrid catalog search (search/hybrid.py),
                                              grouped across stores like the web page
  search_web(query)                           Georgian store pages found by a web search
                                              (search/web.py); code reads each page's
                                              structured data, the model never sees HTML
  check_price(url)                            fetch one product page now and read its
                                              price and stock (scrapers/jsonld.py)

Rules, enforced here in code. A call that breaks one is not run, and the model reads why;
it still counts toward the cap, so a stubborn model can't loop:
  - search_catalog comes first;
  - search_web only when the last catalog search had fewer than ENOUGH_MATCHES good
    matches, and at most once per question (search engines rate-limit us);
  - check_price only for a link a tool result listed: no made-up URLs, and no fetching
    of pages the search didn't find;
  - at most MAX_TOOL_CALLS calls per question (graph.py stops the loop).

Every listed product gets a number counted across the whole question ("6." is the first
web result after five catalog ones), so the model's answer can name any of them. Lines
are short ("3. name | 1549 GEL | 3 stores | pcshop.ge/..."): on the laptop CPU the model
reads ~35-40 prompt tokens/s, and links lose "https://" and "www." to save tokens.

Pipeline position: scrape -> catalog -> search -> [agent].
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal
from urllib.parse import unquote

import requests
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from higgs_agent.catalog import db
from higgs_agent.catalog.grouping import Card, group_products
from higgs_agent.catalog.models import Product
from higgs_agent.catalog.normalize import display_name, price_in_gel
from higgs_agent.catalog.performance import score_of
from higgs_agent.config import AI_PRODUCTS, WEB_SEARCH_ENABLED, load_stores
from higgs_agent.scrapers.http import (
    BlockedError,
    Page,
    PoliteClient,
    RobotsDisallowed,
    UnreachableError,
)
from higgs_agent.scrapers.selectors import extract_product
from higgs_agent.search.hybrid import HybridResult, VectorSearch, hybrid_search
from higgs_agent.search.keyword import Filters
from higgs_agent.search.web import WebSearchUnavailable, search_web

log = logging.getLogger(__name__)

MAX_TOOL_CALLS = 3  # per question: catalog + web + one price check at most
ENOUGH_MATCHES = 3  # good catalog matches below which the web may be searched
SEARCH_HITS = 24  # hits per catalog search before grouping (the web page uses the same)
CHECK_TIMEOUT_S = 10  # one quick attempt per page: a person is waiting for the answer


# ===== The tools as the model sees them =====
# Each class is one tool: its title is the tool's name, its docstring the description,
# and the Field descriptions explain the arguments. bind_tools() sends them to the model.
# Top-level categories the model may filter by (TAXONOMY minus "other" and
# "out_of_scope"); tests/test_agent.py checks the list against catalog/categories.py.
Category = Literal[
    "pc_components", "computers", "peripherals", "networking", "cables_and_adapters",
    "dev_boards", "electronic_components", "power", "tools", "phones_and_accessories",
    "printers_and_ink", "gaming", "audio_and_video", "cameras_and_security",
]  # fmt: skip


class SearchCatalog(BaseModel):
    """Search the catalog of Georgian tech stores. Always call this first."""

    model_config = ConfigDict(title="search_catalog")  # the tool's name for the model
    query: str = Field(
        description="The product words of the request, keeping model codes; no budget"
    )
    max_price: float | None = Field(None, description="The user's budget in GEL, if they gave one")
    category: Category | None = Field(None, description="Only if the request clearly names one")


class SearchWeb(BaseModel):
    """Search Georgian online stores on the web. Only if the catalog had fewer than 3 good matches."""

    model_config = ConfigDict(title="search_web")
    query: str = Field(description="What to look for, like the catalog query")


class CheckPrice(BaseModel):
    """Read the current price and stock on one product's page. Call it for the product you recommend."""

    model_config = ConfigDict(title="check_price")
    url: str = Field(description="The product's link, copied from a search result")


TOOL_SCHEMAS: list[type[BaseModel]] = [SearchCatalog, SearchWeb, CheckPrice]
ARGS: dict[str, type[BaseModel]] = {
    "search_catalog": SearchCatalog,
    "search_web": SearchWeb,
    "check_price": CheckPrice,
}

# What the model reads when a call is not run (the key is the rule it broke).
REFUSALS = {
    "unknown_tool": "Not run: there is no such tool.",
    "bad_args": "Not run: wrong arguments ({error}).",
    "catalog_first": "Not run: call search_catalog first.",
    "enough_matches": (
        "Not run: the catalog has {good} good matches. Recommend one of them: call "
        "check_price with its link."
    ),
    "web_once": "Not run: search_web was already used for this question.",
    "web_off": "Not run: web search is switched off.",
    "unknown_url": "Not run: that link is not in the results. Copy a link exactly as listed.",
    "limit": f"Not run: the limit of {MAX_TOOL_CALLS} tool calls is reached.",
}


# ===== What the tools know and produce =====
@dataclass
class Found:
    """One product a tool result listed to the model (number = position in the list + 1)."""

    product: Product  # the offer shown: the cheapest in-stock store of its group
    stores: int = 1  # how many stores sell it (cross-store group; 1 for web results)
    card_id: str = ""  # its card on the web page: "g-<group>" (catalog) or "w-<i>" (web)
    batch: int = 0  # which tool call listed it (1-based): "cheapest" compares within one
    good: bool = False  # a good match of a catalog search (not relaxed, not from the web)


@dataclass
class Check:
    """A product page read during this question."""

    price: float | None  # GEL; None if the page had no readable GEL price
    in_stock: bool | None  # None: the page doesn't say
    error: str = ""  # why the page couldn't be read ("" = it was read)

    @property
    def read(self) -> bool:
        """True when the page was read and had a price."""
        return not self.error and self.price is not None


@dataclass
class Outcome:
    """The result of one tool call."""

    text: str  # what the model reads
    status: Literal["ok", "failed", "refused"]
    detail: dict[str, Any] = field(default_factory=dict)  # facts for the page and the CLI
    found: list[Found] = field(default_factory=list)  # products this call listed
    checks: dict[int, Check] = field(default_factory=dict)  # found index -> page read now
    facts: dict[str, Any] = field(default_factory=dict)  # changed facts (good_matches, ...)


@dataclass
class Toolbox:
    """What the tools need from outside. Injected, so tests run without network or Ollama."""

    search: Callable[[str, Filters], tuple[HybridResult, list[Card]]]  # catalog search
    web_search: Callable[[str], list[Product]]  # raises WebSearchUnavailable
    fetch_page: Callable[[str], Page]  # raises on HTTP, robots.txt or bot-protection errors
    base_filters: Filters = field(default_factory=Filters)  # the web page's filter panel
    web_enabled: bool = True
    # A Georgian store the web search found that isn't in config/stores.yaml: queued as a
    # discovery candidate (`higgs discover` vets it). Default: do nothing.
    new_store: Callable[[str], None] = lambda _domain: None


def default_toolbox(
    *,
    connect: Callable[[], Any] = db.connect,
    vectors: VectorSearch | None | Literal["auto"] = "auto",
    web_enabled: bool = WEB_SEARCH_ENABLED,
) -> Toolbox:
    """The real tools: the catalog in data/, ddgs, and a polite HTTP client (`higgs ask`).

    Each search opens its own database connection: LangGraph runs the tools node in a
    worker thread. One PoliteClient for the whole question keeps the per-store rate limit.
    """
    client = PoliteClient(max_retries=1, timeout=CHECK_TIMEOUT_S)

    def search(query: str, filters: Filters) -> tuple[HybridResult, list[Card]]:
        """Hybrid search, grouped into cards like the web page."""
        conn = connect()
        result = hybrid_search(conn, query, filters=filters, limit=SEARCH_HITS, vectors=vectors)
        return result, group_products(conn, [(h.product, h.signals) for h in result.hits])

    return Toolbox(
        search=search,
        web_search=lambda query: search_web(query, conn=connect()),
        fetch_page=lambda url: client.fetch(url, use_cache=False),  # live, never the cache
        web_enabled=web_enabled,
        new_store=lambda domain: db.add_candidate(connect(), domain, "agent web search"),
    )


# ===== Running one call =====
def run_tool(
    name: str,
    args: dict[str, Any],
    facts: Mapping[str, Any],
    toolbox: Toolbox,
    *,
    number: int,
    by: Literal["model", "code"] = "model",
    report: Callable[[dict[str, Any]], None] = lambda _event: None,
) -> Outcome:
    """Check the rules, run the tool, and report its start and end.

    Args:
        name, args: the tool call as the model made it.
        facts: what the question has found so far (found, checks, good_matches,
            max_price, web_used): the graph state's tool fields.
        number: the call's number in this question (1-based); also the batch id of
            the products it lists.
        by: "model", or "code" for the price check code adds when the model didn't make one.
        report: receives {"type": "tool_start"} and {"type": "tool_done"} events.
    Returns the Outcome; any error inside a tool becomes a "failed" outcome the model
    reads (same idea as course 11. MultiAgent/3_tool_error_handling.py).
    Side effects: whatever the tool does (database reads, web search, one page fetch).
    """
    report({"type": "tool_start", "n": number, "name": name, "args": args, "by": by})
    started = time.monotonic()
    outcome = _refuse_or_run(name, args, facts, toolbox, number)
    seconds = round(time.monotonic() - started, 2)
    report({
        "type": "tool_done", "n": number, "name": name, "by": by, "status": outcome.status,
        "seconds": seconds, "detail": outcome.detail, "found": outcome.found,
    })  # fmt: skip
    log.info("[tools] call=%d %s(%s) %s in %.2f s", number, name, args, outcome.status, seconds)
    return outcome


def _refuse_or_run(
    name: str, args: dict[str, Any], facts: Mapping[str, Any], toolbox: Toolbox, number: int
) -> Outcome:
    """The rules first (module docstring), then the tool itself."""
    schema = ARGS.get(name)
    if schema is None:
        return _refused("unknown_tool")
    try:
        parsed = schema.model_validate(args)
    except ValidationError as e:
        return _refused("bad_args", error=e.errors()[0]["msg"])
    if name != "search_catalog" and facts["good_matches"] is None:
        return _refused("catalog_first")
    if isinstance(parsed, SearchWeb):
        if facts["web_used"]:
            return _refused("web_once")
        if facts["good_matches"] >= ENOUGH_MATCHES:
            return _refused("enough_matches", good=facts["good_matches"])
        if not toolbox.web_enabled:
            return _refused("web_off")
    if isinstance(parsed, CheckPrice) and find_url(facts["found"], parsed.url) is None:
        return _refused("unknown_url")
    try:
        if isinstance(parsed, SearchCatalog):
            return search_catalog(parsed, facts, toolbox, number)
        if isinstance(parsed, SearchWeb):
            return web_search(parsed, facts, toolbox, number)
        assert isinstance(parsed, CheckPrice)
        return check_price(parsed, facts, toolbox)
    except Exception as e:  # noqa: BLE001 - the model reads the error instead of a crash
        log.warning("tool %s failed: %s", name, e)
        return Outcome(f"Tool error: {e}", "failed", {"error": str(e)})


def _refused(rule: str, **values: Any) -> Outcome:
    """A call that breaks a rule: not run; the model reads why."""
    return Outcome(REFUSALS[rule].format(**values), "refused", {"rule": rule, **values})


# ===== search_catalog =====
def search_catalog(
    args: SearchCatalog, facts: Mapping[str, Any], toolbox: Toolbox, number: int
) -> Outcome:
    """The hybrid search with the model's query, budget and category.

    The web page's filters stay in force, and the budget is the user's, read by code
    from this turn's request (base_filters): the model's max_price is not used. In a
    chat the model remembered an earlier "under 400" and sent it after the user had
    raised the budget to 1000 (2026-11-27). A
    category the model guessed wrong would hide real matches, so when it leaves fewer
    than ENOUGH_MATCHES good matches the search runs again without it, and the better
    result is kept. Lists the first AI_PRODUCTS cards (one per product, cheapest store).
    """
    filters = replace(toolbox.base_filters)  # args.max_price is ignored (docstring)
    if args.category and not filters.categories:  # the page's own category filter wins
        filters.categories = [args.category]
    result, cards = toolbox.search(args.query, filters)
    category_dropped = False
    model_category = args.category and filters.categories == [args.category]
    if model_category and good_count(result, cards) < ENOUGH_MATCHES:
        wider = toolbox.search(args.query, replace(filters, categories=[]))
        if good_count(*wider) > good_count(result, cards):
            (result, cards), category_dropped = wider, True

    # List the first cards, numbered after the products listed so far.
    good = good_count(result, cards)
    start = len(facts["found"])
    found = [
        Found(c.best, len({o.store for o in c.offers}), c.id, number, result.good)
        for c in cards[:AI_PRODUCTS]
    ]
    lines = [product_line(start + i + 1, f) for i, f in enumerate(found)]
    if good >= ENOUGH_MATCHES:
        head = f"{good} good matches."
    elif good:
        head = f"Only {good} good match{'es' if good > 1 else ''}; you may call search_web."
    elif found:
        head = "No good match; closest products below. You may call search_web."
    else:
        head = "Nothing found. You may call search_web."
    if category_dropped:
        head = f"Few matches in {args.category}; results from all categories. " + head
    detail = {"good": good, "shown": len(found), "category_dropped": category_dropped}
    # The budget in force: the filters', or one the model wrote into the query ("under
    # 2000 GEL"), which hybrid_search parsed. It applies to web results and price checks.
    budget = filters.max_price if filters.max_price is not None else result.parsed.max_price
    facts_changed = {"good_matches": good, "max_price": budget}
    return Outcome("\n".join([head, *lines]), "ok", detail, found, facts=facts_changed)


def good_count(result: HybridResult, cards: list[Card]) -> int:
    """Good matches of a search: products (cards, one per product) of a non-relaxed result."""
    return len(cards) if result.good else 0


# ===== search_web =====
def web_search(args: SearchWeb, facts: Mapping[str, Any], toolbox: Toolbox, number: int) -> Outcome:
    """Georgian store pages from a web search, read by code (search/web.py).

    The budget of the last catalog search applies here too. The pages were just read, so
    their prices count as checked now: check_price on one of them doesn't fetch it again.
    """
    try:
        products = toolbox.web_search(args.query)
    except WebSearchUnavailable as e:
        return Outcome(f"Web search unavailable: {e}.", "failed", {"reason": str(e)},
                       facts={"web_used": True})  # fmt: skip
    budget = facts["max_price"]
    if budget is not None:
        products = [p for p in products if p.price_gel is not None and p.price_gel <= budget]
    if not products:
        reason = "no product within the budget" if budget is not None else "no products"
        return Outcome(f"Web search: {reason}.", "failed", {"reason": reason},
                       facts={"web_used": True})  # fmt: skip

    known = {s.domain for s in load_stores()}
    for store in {p.store for p in products} - known:
        toolbox.new_store(store)  # logged as a discovery candidate, never added directly
    start = len(facts["found"])
    found = [Found(p, 1, f"w-{i}", number) for i, p in enumerate(products)]
    checks = {start + i: Check(p.price_gel, p.in_stock) for i, p in enumerate(products)}
    lines = [product_line(start + i + 1, f) for i, f in enumerate(found)]
    head = f"{len(found)} products from Georgian store pages (web, not verified):"
    return Outcome("\n".join([head, *lines]), "ok", {"count": len(found)}, found, checks,
                   facts={"web_used": True})  # fmt: skip


# ===== check_price =====
def check_price(args: CheckPrice, facts: Mapping[str, Any], toolbox: Toolbox) -> Outcome:
    """The product's price and stock on its store page, read now.

    A page already read during this question (a web result) isn't fetched again.
    Returns status "ok" when a price was read, else "failed" with the catalog price.
    """
    index = find_url(facts["found"], args.url)
    assert index is not None  # _refuse_or_run checked it
    item = facts["found"][index]
    check = facts["checks"].get(index)
    if check is None or not check.read:
        check = read_price(toolbox.fetch_page, item.product.url)
    n, p = index + 1, item.product
    detail = {
        "n": n, "store": p.store, "url": p.url, "price": check.price,
        "in_stock": check.in_stock, "error": check.error,
    }  # fmt: skip
    if not check.read:
        known = f"{p.price_gel:g} GEL" if p.price_gel is not None else "unknown"
        text = f"{n}. Couldn't read the page ({check.error}); the catalog price is {known}."
        return Outcome(text, "failed", detail, checks={index: check})
    stock = {True: "in stock", False: "OUT OF STOCK", None: "stock not stated"}[check.in_stock]
    text = f"{n}. {display_name(p.name)[:60]}: {check.price:g} GEL, {stock} (store page, now)."
    budget = facts["max_price"]
    if budget is not None and check.price is not None and check.price > budget:
        text += f" Over the budget of {budget:g} GEL."
    return Outcome(text, "ok", detail, checks={index: check})


def read_price(fetch_page: Callable[[str], Page], url: str) -> Check:
    """Fetch a product page and read its price and stock from the JSON-LD. Never raises."""
    try:
        page = fetch_page(url)
    except RobotsDisallowed:
        return Check(None, None, "robots.txt forbids it")
    except BlockedError:
        return Check(None, None, "the store blocks automated access")
    except (requests.RequestException, UnreachableError) as e:
        return Check(None, None, f"the page didn't load: {str(e)[:80]}")
    draft, _source = extract_product(page.text, page.url)  # JSON-LD, else the store's selectors
    if draft is None:  # no product data the scraper can read (a store with neither)
        return Check(None, None, "no product data on the page")
    price = price_in_gel(draft.price, draft.currency, url=page.url)  # None if not GEL
    if price is None:
        return Check(None, draft.in_stock, "no price in GEL on the page")
    return Check(price, draft.in_stock)


def confirms(check: Check, max_price: float | None) -> bool:
    """Whether a price check settles the pick, so the question can end without asking
    the model again: the page was read, the product isn't out of stock and fits the
    budget. A page that couldn't be read settles it too (the catalog price stands; the
    product isn't at fault). Out of stock or over budget: the model decides again."""
    if not check.read:
        return True
    within = max_price is None or (check.price is not None and check.price <= max_price)
    return check.in_stock is not False and within


# ===== Compact text for the model =====
_SCHEME = re.compile(r"^https?://(www\.)?")  # removed from links shown to the model


def short_url(url: str) -> str:
    """A link as the model sees it: no scheme or "www.", percent-escapes decoded.

    Decoding matters for Georgian slugs: "%E1%83%90" is one letter but ~6 tokens.
    """
    return _SCHEME.sub("", unquote(url))


def _url_key(url: str) -> str:
    """A link compared loosely: what short_url keeps, lowercased, no trailing slash."""
    return short_url(url.strip().strip("<>\"'")).lower().rstrip("/")


def find_url(found: list[Found], url: str) -> int | None:
    """Index of the listed product with this link (as listed, or the full original)."""
    key = _url_key(url)
    return next((i for i, f in enumerate(found) if _url_key(f.product.url) == key), None)


def product_line(n: int, item: Found) -> str:
    """One numbered product for the model: name | price | stores | stock | link."""
    p = item.product
    parts = [f"{n}. {display_name(p.name)[:60]}"]
    parts.append(f"{p.price_gel:g} GEL" if p.price_gel is not None else "price unknown")
    if item.stores > 1:
        parts.append(f"{item.stores} stores")
    if p.in_stock is False:
        parts.append("out of stock")
    if score := score_of(p):  # GPUs and CPUs: relative performance (RTX 4060 / Ryzen 5 5600 = 100)
        parts.append(f"score {score.score}")
    parts.append(short_url(p.url))
    return " | ".join(parts)


def describe(event: Mapping[str, Any]) -> str:
    """A tool_done event in a few English words, for `higgs ask` and the logs."""
    d = event["detail"]
    if event["status"] == "refused":
        return f"not run ({d['rule']})"
    if event["name"] == "search_catalog":
        good = d.get("good", 0)
        return f"{good} good matches" if good else f"no good match ({d.get('shown', 0)} closest)"
    if event["name"] == "search_web":
        return (
            f"{d['count']} products"
            if event["status"] == "ok"
            else f"unavailable ({d.get('reason')})"
        )
    if "price" in d and event["status"] == "ok":
        stock = {True: "in stock", False: "out of stock", None: "stock not stated"}[d["in_stock"]]
        return f"{d['price']:,.2f} GEL, {stock}"
    return f"failed ({d.get('error') or d.get('reason')})"
