"""Tests for web/app.py: the parts finder API, with an in-memory catalog, a fake web search
and a fake streaming LLM (no network, no Ollama)."""

import json

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessageChunk
from test_keyword import product

from higgs_agent.catalog import db
from higgs_agent.search.web import WebSearchUnavailable
from higgs_agent.web.app import create_app, normalize_domain


class FakeStreamingLLM:
    """Stands in for ChatOllama: astream() yields canned pieces and records the prompt."""

    def __init__(self, pieces, fail=False):
        """pieces: the text chunks to stream; fail: raise like an unreachable Ollama."""
        self.pieces, self.fail, self.prompts = pieces, fail, []

    async def astream(self, messages):
        """Yield the pieces as LangChain message chunks."""
        self.prompts.append(messages)
        if self.fail:
            raise ConnectionError("connection refused")
        for piece in self.pieces:
            yield AIMessageChunk(content=piece)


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


def client(shop, llm=None, web=None):
    """A test client for an app wired to the test catalog and fakes."""
    app = create_app(
        connect=lambda: shop,
        web_search=web or (lambda query, conn=None: []),
        make_llm=lambda: llm or FakeStreamingLLM(["Take [1]", "."]),
        vectors=None,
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
    assert "Parts finder" in c.get("/").text
    for path in ("/static/app.js", "/static/app.css", "/static/fonts/noto-sans-georgian.woff2"):
        assert c.get(path).status_code == 200


def test_meta_counts_hide_out_of_scope(shop):
    """Filter counts never include hidden off-topic products."""
    meta = client(shop).get("/api/meta").json()
    assert meta["categories"] == [{"key": "pc_components", "count": 3}]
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


def test_stream_good_match_skips_the_web_and_streams_the_ai(shop):
    """Catalog has good matches: no web search; AI tokens cite cards by number."""
    llm = FakeStreamingLLM(["Take ", "[1]", "."])
    web_calls = []
    c = client(shop, llm=llm, web=lambda q, conn=None: web_calls.append(q) or [])
    stream = events(c.get("/api/stream", params={"q": "RTX 5060"}).text)
    names = [name for name, _ in stream]
    assert names == ["ai_start", "ai_token", "ai_token", "ai_token", "ai_done", "done"]
    assert web_calls == []
    refs = stream[0][1]["refs"]
    assert len(refs) == 2 and all(r.startswith("g-") for r in refs)
    assert stream[-2][1]["text"] == "Take [1]."
    # The prompt lists exactly the cards' products, numbered, and asks for [n] citations.
    system, human = llm.prompts[0]
    assert (
        "square brackets" in system.content
        and "1. " in human.content
        and "3. " not in human.content
    )


def test_stream_falls_back_to_the_web_and_labels_it(shop):
    """No catalog match: web cards arrive as 'web' and are offered to the AI too."""
    found = [product("ESP32 DevKit", 25.0, store="edisonstore.ge", source="web")]
    c = client(shop, web=lambda q, conn=None: found)
    stream = events(c.get("/api/stream", params={"q": "ESP32 devkit"}).text)
    web = dict(stream)["web"]
    assert web["status"] == "ok" and web["cards"][0]["offers"][0]["source"] == "web"
    assert dict(stream)["ai_start"]["refs"] == ["w-0"]


def test_stream_reports_unavailable_web_and_ai(shop):
    """Failures are events with a reason, never a broken page."""

    def failing(query, conn=None):
        """Fail like ddgs when every search engine refuses."""
        raise WebSearchUnavailable("search failed: No results found.")

    c = client(shop, llm=FakeStreamingLLM([], fail=True), web=failing)
    stream = dict(events(c.get("/api/stream", params={"q": "qqqzzz"}).text))
    assert stream["web"] == {"status": "unavailable", "reason": "search failed: No results found."}
    assert "ai_start" not in stream  # nothing to recommend
    stream = dict(events(c.get("/api/stream", params={"q": "RTX 5060"}).text))
    assert stream["ai_error"]["reason"].startswith("AI recommendation unavailable")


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


def test_suggest_store_queues_new_domains_once(shop):
    """New domain -> queued (for `higgs discover`); again -> already_queued; a store we
    already scrape -> known; junk -> invalid."""
    c = client(shop)
    assert c.post("/api/suggest-store", json={"domain": "https://newshop.ge/"}).json() == {
        "status": "queued",
        "domain": "newshop.ge",
    }
    assert (
        c.post("/api/suggest-store", json={"domain": "newshop.ge"}).json()["status"]
        == "already_queued"
    )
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


def test_stream_structured_pick_sends_one_sentence(shop):
    """A model with structured output: ai_start, then ai_done with the template sentence
    (no token stream, no free-text call); the reason code goes along for the page."""
    from higgs_agent.ai_pick import Pick

    class Structured(FakeStreamingLLM):
        """Streams nothing; its structured output picks product 1 as the best match."""

        def with_structured_output(self, schema, method=None):
            """The structured runnable: ainvoke returns a canned Pick."""

            class Runner:
                """Returns the canned pick."""

                async def ainvoke(self, messages):
                    """Pick product 1."""
                    return Pick(product=1, reason="best_match")

            return Runner()

    stream = events(
        client(shop, llm=Structured([])).get("/api/stream", params={"q": "RTX 5060"}).text
    )
    assert [name for name, _ in stream] == ["ai_start", "ai_done", "done"]
    done = dict(stream)["ai_done"]
    assert done["reason"] == "best_match" and done["text"].startswith("[1] ")
