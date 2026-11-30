"""Tests for web/app.py: the parts finder API, with an in-memory catalog, a fake web search,
a scripted agent model and canned store pages (no network, no Ollama)."""

import json

import pytest
import requests
from fastapi.testclient import TestClient
from test_agent import ScriptedChat, page, say, tool_call
from test_keyword import product

from higgs_agent.catalog import db
from higgs_agent.scrapers.http import Page
from higgs_agent.search.web import WebSearchUnavailable
from higgs_agent.web.app import create_app, normalize_domain
from higgs_agent.web.guard import Limits
from higgs_agent.web.timings import PickTimes


class FailingChat:
    """A chat model whose every call fails, like an unreachable Ollama."""

    def bind_tools(self, tools):
        """Like LangChain; the returned runnable fails when called."""
        return self

    async def ainvoke(self, messages):
        """Fail like a refused connection."""
        raise ConnectionError("connection refused")


@pytest.fixture
def shop(catalog):
    """One GPU sold by two stores (same group_key), another GPU, a hidden chandelier."""
    a = product(
        "MSI GeForce RTX 5060 Ventus 2X 8GB",
        1599.0,
        store="pcshop.ge",
        category="pc_components",
        subcategory="gpu",
    )
    b = product(
        "MSI RTX 5060 Ventus 2X 8G",
        1549.0,
        store="comphouse.ge",
        category="pc_components",
        subcategory="gpu",
    )
    a.group_key = b.group_key = "msi|v531"
    c = product(
        "Gigabyte GeForce RTX 5060 Gaming OC 8GB",
        1749.0,
        store="pcshop.ge",
        category="pc_components",
        subcategory="gpu",
    )
    lamp = product("Crystal chandelier", 300.0, store="elshop.ge", category="out_of_scope")
    db.upsert(catalog, [a, b, c, lamp])
    return catalog


def client(shop, llm=None, web=None, pages=None):
    """A test client for an app wired to the test catalog and fakes. llm: the agent's
    model (default: answers "nothing fits"); pages: url -> HTML for its price checks."""

    def fetch_page(url):
        """A canned store page, or a connection error."""
        if url not in (pages or {}):
            raise requests.ConnectionError("connection refused")
        return Page(url=url, text=pages[url])

    app = create_app(
        connect=lambda: shop,
        web_search=web or (lambda query, conn=None, **_: []),
        limits=Limits(turns_per_minute=1000, streams_per_visitor=10, max_agent_runs=10),
        make_llm=lambda: llm or ScriptedChat(say('{"product": 0, "reason": "none_fits"}')),
        vectors=None,
        fetch_page=fetch_page,
        pick_times=PickTimes(path=None),  # in memory: tests never write data/
    )
    return TestClient(app)


def events(body: str) -> list[tuple[str, dict]]:
    """Parse a server-sent event stream into (name, data) pairs."""
    parsed = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        parsed.append((lines["event"], json.loads(lines["data"])))
    return parsed


def test_page_and_static_files_are_served(shop):
    """The single page, its script, style and bundled Georgian font (works offline)."""
    c = client(shop)
    assert "<title>ARI</title>" in c.get("/").text
    for path in ("/static/app.js", "/static/app.css", "/static/fonts/noto-sans-georgian.woff2"):
        assert c.get(path).status_code == 200


def test_meta_counts_hide_out_of_scope(shop):
    """Filter counts never include hidden off-topic products, and count products, not
    store listings: the MSI card sold by two stores counts once (3 listings, 2 products)."""
    meta = client(shop).get("/api/meta").json()
    assert meta["categories"] == [{"key": "pc_components", "count": 2}]
    assert {s["domain"] for s in meta["stores"]} == {"pcshop.ge", "comphouse.ge"}
    assert "RTX 5060 under 2000 GEL" in meta["examples"]


def test_search_groups_stores_and_highlights_the_cheapest(shop):
    """The same GPU from two stores is one card with two rows; comphouse is cheaper."""
    data = client(shop).get("/api/search", params={"q": "RTX 5060 under 2000 GEL"}).json()
    assert data["kind"] == "match" and data["budget"] == 2000
    card = data["cards"][0] if "Ventus" in data["cards"][0]["name"] else data["cards"][1]
    assert [o["store"] for o in card["offers"]] == ["comphouse.ge", "pcshop.ge"]
    assert card["cheapest"] == card["offers"][0]["url"]
    assert len(data["cards"]) == 2


def test_search_filters_and_price_sort(shop):
    """A store filter and sorting by price, as the filter panel sends them."""
    c = client(shop)
    data = c.get(
        "/api/search", params={"q": "RTX 5060", "store": "pcshop.ge", "sort": "price"}
    ).json()
    prices = [card["min_price"] for card in data["cards"]]
    assert prices == sorted(prices)
    over = c.get("/api/search", params={"q": "RTX 5060", "max_price": 1000}).json()
    assert over["kind"] == "over_budget" and over["message"]["params"]["cheapest"] == 1549.0


def test_stream_shows_each_step_and_the_answer(shop):
    """Good catalog matches: code's catalog search and live check arrive first (the live
    one with each offer's price now, "was" when it changed), then the model's tool calls
    as they start and end, then ai_done with the sentence, the card id per product
    number ([n] -> card) and the store link of the pick. With 2 good matches (< 3) the
    model may search the web: it finds nothing, and the web section says so."""
    cheapest = shop.execute("SELECT url FROM products WHERE store = 'comphouse.ge'").fetchone()[0]
    chat = ScriptedChat(
        tool_call("search_web", query="RTX 5060"), say('{"product": 1, "reason": "best_match"}')
    )
    web_calls = []
    c = client(shop, llm=chat, web=lambda q, conn=None, **_: web_calls.append(q) or [],
               pages={cheapest: page("MSI RTX 5060", 1529)})  # fmt: skip
    stream = events(c.get("/api/stream", params={"q": "RTX 5060"}).text)
    names = [name for name, _ in stream]
    assert names == ["ai_start", "agent_catalog", "live", "tool_start", "web_start", "tool_done",
                     "web", "ai_done", "done"]  # fmt: skip
    assert web_calls == ["RTX 5060"]
    data = dict(stream)
    assert data["agent_catalog"] == {"good": 2, "total": 2}
    live = {r["url"]: r for r in data["live"]["results"]}
    assert live[cheapest] == {"url": cheapest, "price": 1529.0, "in_stock": True, "was": 1549.0,
                              "status": "ok", "cached": False}  # fmt: skip
    assert data["live"]["changed"] == 1
    assert data["tool_done"]["status"] == "failed" and data["web"]["status"] == "unavailable"
    done = data["ai_done"]
    assert len(done["refs"]) == 2 and all(r.startswith("g-") for r in done["refs"])
    assert done["link"]["store"] in ("comphouse.ge", "pcshop.ge") and done["text"].startswith(
        "[1] "
    )


def test_stream_agent_web_search_fills_the_web_section(shop):
    """No catalog match: the agent calls search_web; its products become the "From the
    web" cards (w-0, ...) and the answer's [1] points at the web card."""
    found = [product("ESP32 DevKit", 25.0, store="edisonstore.ge", source="web")]
    chat = ScriptedChat(
        tool_call("search_catalog", query="ESP32 devkit"),
        tool_call("search_web", query="ESP32 devkit"),
        say('{"product": 1, "reason": "best_match"}'),
    )
    c = client(shop, llm=chat, web=lambda q, conn=None, **_: found)
    stream = events(c.get("/api/stream", params={"q": "ESP32 devkit"}).text)
    names = [name for name, _ in stream]
    assert names.index("web_start") < names.index("web") < names.index("ai_done")
    web = dict(stream)["web"]
    assert web["status"] == "ok" and web["cards"][0]["id"] == "w-0"
    assert web["cards"][0]["offers"][0]["source"] == "web"
    assert dict(stream)["ai_done"]["refs"] == ["w-0"]


def test_stream_without_the_model_reports_it_and_uses_the_code_rule(shop):
    """Ollama down (or Gemini busy): the person still gets an answer, a code pick marked
    "simple pick" (fallback code model_error; the details only in the server's log), and
    the code's own rule decides about the web (only when the catalog has no good match).
    Never a broken page."""

    def failing(query, conn=None, **_):
        """Fail like ddgs when every search engine refuses."""
        raise WebSearchUnavailable("search failed: No results found.")

    c = client(shop, llm=FailingChat(), web=failing)
    stream = dict(events(c.get("/api/stream", params={"q": "qqqzzz"}).text))
    assert stream["fallback"] == {"code": "model_error"} and "ai_error" not in stream
    assert stream["web"] == {"status": "unavailable", "code": "web_unavailable"}
    stream = dict(events(c.get("/api/stream", params={"q": "RTX 5060"}).text))
    assert stream["ai_done"]["pick"]["name"] and "web" not in stream  # a code pick


def test_stream_with_the_ai_off_uses_the_code_rule(shop):
    """ai=false: no agent; web results only because the catalog has no good match."""
    found = [product("ESP32 DevKit", 25.0, store="edisonstore.ge", source="web")]
    c = client(shop, web=lambda q, conn=None, **_: found)
    stream = events(c.get("/api/stream", params={"q": "ESP32 devkit", "ai": "false"}).text)
    assert [name for name, _ in stream] == ["web_start", "web", "done"]


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("https://www.NewShop.ge/en/catalog?x=1", "newshop.ge"),
        ("shop.example.ge", "shop.example.ge"),
        ("not a domain", None),
        ("javascript:alert(1)", None),
    ],
)
def test_normalize_domain(typed, expected):
    """The suggestion box accepts URLs or bare domains and rejects anything else."""
    assert normalize_domain(typed) == expected


def test_a_suggested_store_is_checked_at_once(shop):
    """New domain -> "checking" at once (web/suggest.py checks it in the background); the
    page then asks for the result: here "failed", with the reason (tests never fetch).
    Suggested again: its result. A store we already scrape -> known; junk -> invalid."""
    import time

    c = client(shop)
    first = c.post("/api/suggest-store", json={"domain": "https://newshop.ge/"}).json()
    assert first == {"status": "checking", "domain": "newshop.ge"}
    for _ in range(50):  # the background check finishes within moments
        state = c.get("/api/suggest-store/newshop.ge").json()
        if state["status"] != "checking":
            break
        time.sleep(0.1)
    assert state == {"status": "failed", "domain": "newshop.ge", "reason": "not checked in tests"}
    assert c.post("/api/suggest-store", json={"domain": "newshop.ge"}).json()["status"] == "failed"
    assert c.post("/api/suggest-store", json={"domain": "pcshop.ge"}).json()["status"] == "known"
    assert c.post("/api/suggest-store", json={"domain": "???"}).json() == {"status": "invalid"}
    assert [x.source for x in db.load_candidates(shop)] == ["web-form"]


def test_one_row_per_store_variants_get_their_own_cards(catalog):
    """Three listings of one store under one key (an HDMI cable series in three lengths)
    plus one from another store: the search hit's card compares stores, one row each;
    the store's other variants become separate cards."""
    items = [
        product("UGREEN HD104 HDMI Cable 1m", 16.0, store="comphouse.ge"),
        product("UGREEN HD104 HDMI Cable 3m", 91.0, store="comphouse.ge"),
        product("UGREEN HD104 HDMI Cable 5m", 189.0, store="comphouse.ge"),
        product("UGREEN HD104 HDMI 1m", 19.0, store="pcshop.ge"),
    ]
    for item in items:
        item.group_key = "ugreen|hd104"
    db.upsert(catalog, items)
    from higgs_agent.web.app import group_products

    cards = group_products(catalog, [(p, ["keywords"]) for p in items[:3]])
    assert len(cards) == 3
    assert [o.store for o in cards[0].offers] == ["comphouse.ge", "pcshop.ge"]
    assert all(len({o.store for o in c.offers}) == len(c.offers) for c in cards)


def test_every_example_chip_is_in_the_eval_set():
    """The chips are promises: `higgs eval` must check each one (type chip, expect_good)."""
    import yaml

    from higgs_agent.evaluate import QUERIES_FILE
    from higgs_agent.web.app import EXAMPLES

    entries = yaml.safe_load(QUERIES_FILE.read_text(encoding="utf-8"))
    chips = {e["query"] for e in entries if e.get("type") == "chip" and e.get("expect_good")}
    assert set(EXAMPLES) <= chips


def test_most_stores_sort_and_clean_titles(catalog):
    """No query + sort=stores: the product sold by the most stores comes first, even when
    cheaper single-store products exist; titles lose trailing store ids."""
    shared = [
        product(
            f"Anker Nano 30W ({i})", 50.0 + i, store=store, category="power", subcategory="charger"
        )
        for i, store in enumerate(["pcshop.ge", "zoommer.ge", "comphouse.ge"])
    ]
    for item in shared:
        item.group_key = "anker|a2337"
    cheap = product(
        "Generic charger (7106)L", 5.0, store="chip.ge", category="power", subcategory="charger"
    )
    db.upsert(catalog, [*shared, cheap])
    data = client(catalog).get("/api/search", params={"category": "power", "sort": "stores"}).json()
    assert data["cards"][0]["stores"] == 3 and len(data["cards"][0]["offers"]) == 3
    assert data["cards"][1]["name"] == "Generic charger"


# ===== "Usually about N s" (brief 1.3) =====
def test_pick_times_median_of_the_last_answers(tmp_path):
    """Before any answer: the measured start value. Then the median of the last `kept`
    answers, kept in a file so a restart doesn't lose them; a broken file starts over."""
    path = tmp_path / "times.json"
    times = PickTimes(path, kept=3, start=35.0)
    assert times.median() == 35.0
    for seconds in (10, 50, 20, 30):
        times.add(seconds)
    assert times.times == [50, 20, 30] and times.median() == 30
    assert PickTimes(path, kept=3).median() == 30  # read back after a "restart"
    path.write_text("not json")
    assert PickTimes(path, start=35.0).median() == 35.0


def test_meta_and_answers_carry_the_usual_ai_time(shop):
    """/api/meta gives the hint the page shows while the AI works; each finished answer
    is timed and sends the new median, so the hint follows real timings."""
    c = client(shop)
    assert c.get("/api/meta").json()["ai_seconds"] == 35
    stream = dict(events(c.get("/api/stream", params={"q": "RTX 5060"}).text))
    assert stream["ai_done"]["ai_seconds"] == 0  # one near-instant (scripted) answer


# ===== Pages (brief part 2) =====
@pytest.fixture
def many(catalog):
    """60 GPUs (several share a price, to test tie-breaking) and 3 HDMI cables."""
    gpus = [
        product(f"MSI GeForce RTX 50{i:02d} Ventus", 1500.0 + (i // 4) * 10, store="pcshop.ge",
                category="pc_components", subcategory="gpu")
        for i in range(60)
    ]  # fmt: skip
    cables = [
        product(f"HDMI cable {m} m", 10.0 + m, category="cables_and_adapters") for m in (1, 2, 3)
    ]
    db.upsert(catalog, gpus + cables)
    return catalog


def walk(c, params) -> list[list[str]]:
    """Every page of a search: the card ids of each page, in order."""
    first = c.get("/api/search", params=params).json()
    pages = [[card["id"] for card in first["cards"]]]
    for n in range(2, first["pages"] + 1):
        pages.append(
            [
                card["id"]
                for card in c.get("/api/search", params={**params, "page": n}).json()["cards"]
            ]
        )
    return pages


@pytest.mark.parametrize("sort", ["price", "stores"])
def test_browsing_walks_every_card_once(many, sort):
    """A category without a query: the real total, 24 per page, and walking all pages
    shows every card exactly once, even where prices tie (the group key breaks ties)."""
    c = client(many)
    params = {"category": "pc_components", "sort": sort}
    first = c.get("/api/search", params=params).json()
    assert (first["total"], first["pages"], first["page_size"], first["top"]) == (60, 3, 24, False)
    pages = walk(c, params)
    assert [len(p) for p in pages] == [24, 24, 12]
    seen = [card for p in pages for card in p]
    assert len(seen) == len(set(seen)) == 60
    assert walk(c, params) == pages  # the same order every time


def test_a_page_past_the_end_shows_the_last_page(many):
    """?page=99 on a 3-page result answers with page 3 (the page fixes its URL)."""
    data = client(many).get("/api/search", params={"category": "pc_components", "page": 99}).json()
    assert data["page"] == 3 and len(data["cards"]) == 12


def test_text_search_pages_slice_one_ranked_list(many):
    """A text search ranks once; its pages are slices of that list (cached), with the
    real total when the ranking didn't hit its cap."""
    c = client(many)
    pages = walk(c, {"q": "RTX", "sort": "price"})
    assert sum(len(p) for p in pages) == 60 and len({i for p in pages for i in p}) == 60


def test_a_capped_ranking_says_top_n(many, monkeypatch):
    """When the ranking stops at its cap, the total is "the top N", not all matches."""
    monkeypatch.setattr("higgs_agent.web.app.SEARCH_TOP", 30)
    data = client(many).get("/api/search", params={"q": "RTX"}).json()
    assert data["top"] is True and data["total"] == 30 and data["pages"] == 2


def test_category_counts_match_the_browse_total(many):
    """The filter panel counts cards the way browsing does (products, in stock), so
    "PC components 60" agrees with "Showing 1–24 of 60"."""
    c = client(many)
    counts = {x["key"]: x["count"] for x in c.get("/api/meta").json()["categories"]}
    total = c.get("/api/search", params={"category": "pc_components"}).json()["total"]
    assert counts["pc_components"] == total == 60


# ===== Redesign (docs/redesign-spec.md): routes, sorts, counts, the pick card =====
def test_browse_route_and_bundled_fonts(shop):
    """/browse serves the same page (its script shows the Browse screen); the redesign's
    fonts are bundled, so the page needs no font CDN."""
    c = client(shop)
    assert c.get("/browse").text == c.get("/").text
    for name in ("inter-latin", "inter-latin-ext", "jetbrains-mono-latin"):
        assert c.get(f"/static/fonts/{name}.woff2").status_code == 200
    assert c.get("/api/meta").json()["model"]  # the pick card names the model


@pytest.mark.parametrize("q", ["", "RTX"])
def test_price_high_to_low_and_newest(many, q):
    """Browse's extra orders, with and without words: dearest first (unknown prices
    last), and newest = most recently added to the catalog (the last stored GPU)."""
    c = client(many)
    params = {"q": q, "category": "pc_components"}
    dear = c.get("/api/search", params={**params, "sort": "price_desc"}).json()["cards"]
    prices = [card["min_price"] for card in dear]
    assert prices == sorted(prices, reverse=True)
    newest = c.get("/api/search", params={**params, "sort": "newest"}).json()["cards"]
    assert newest[0]["name"] == "MSI GeForce RTX 5059 Ventus"  # stored last (i = 59)


def test_category_counts_follow_the_query(many):
    """A text search counts its cards per category without the chosen category, so the
    filter shows what each category would give; browsing without words sends none (the
    page uses the catalog's counts)."""
    c = client(many)
    counts = c.get("/api/search", params={"q": "RTX", "category": "cables_and_adapters"}).json()[
        "category_counts"
    ]
    assert counts == [{"key": "pc_components", "count": 60}]
    assert (
        c.get("/api/search", params={"category": "pc_components"}).json()["category_counts"] is None
    )


def test_the_pick_card_gets_facts_and_a_cheaper_alternative(shop):
    """ai_done's `pick`: the product the agent chose (name, store, price, not checked
    live: the store pages don't answer) and, as the alternative, the cheapest real match
    in stock that costs less, or none when the pick is the cheapest."""
    from higgs_agent.agent.live import clear_cache

    clear_cache()  # live prices are cached for 15 min: another test read 1,529 for one GPU
    c = client(shop, llm=ScriptedChat(say('{"product": 2, "reason": "best_match"}')))
    cards = c.get("/api/search", params={"q": "RTX 5060"}).json()["cards"]  # the agent's order
    stream = dict(events(c.get("/api/stream", params={"q": "RTX 5060"}).text))
    pick = stream["ai_done"]["pick"]
    assert pick["name"] == cards[1]["name"] and pick["price"] == cards[1]["min_price"]
    assert pick["checked"] is False and pick["web"] is False and pick["thumb"] is None
    cheaper = [card for card in cards if card["min_price"] < pick["price"]]
    if cheaper:
        assert pick["alternative"]["kind"] == "cheaper"
        assert pick["alternative"]["price"] == min(card["min_price"] for card in cheaper)
    else:
        assert pick["alternative"] is None


def test_a_budget_alternative_is_the_best_value():
    """For a budget request, the strip shows the budget rule's best value (not merely a
    cheaper match), and nothing when it is the pick itself."""
    from higgs_agent.agent.graph import Answer
    from higgs_agent.agent.tools import Found
    from higgs_agent.search.budget import BudgetPick, parse_budget
    from higgs_agent.web.app import alternative

    fast = product("RTX 5070", 1990.0, category="pc_components", subcategory="gpu")
    value = product("RTX 5060", 1300.0, category="pc_components", subcategory="gpu")
    found = [Found(fast, 1, "g-1", 0, True), Found(value, 1, "g-2", 0, True)]
    answer = Answer("…", "budget_best_within", 0, fast, False)
    budget = BudgetPick(parse_budget("under 2000 GEL"), best=fast, value=value)
    assert alternative(answer, found, budget) == ("value", value)
    assert alternative(answer, found, BudgetPick(parse_budget("under 2000"), best=fast)) == (
        "cheaper",
        value,
    )
