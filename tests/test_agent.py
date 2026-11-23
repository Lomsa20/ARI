"""Tests for the agent (agent/graph.py, agent/tools.py, agent/live.py): code's catalog
search and live check, the model's tool loop with its rules, cap, web guardrail, time
limit and fallback, and the answers code writes (including the budget rule's).

A scripted chat model replays the model's replies, the catalog is in memory, store pages
are canned and the live check reads them through a fake fetch: no Ollama, no network."""

import asyncio
import json
import typing

import pytest
import requests
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from test_keyword import product

from higgs_agent.agent import tools as agent_tools
from higgs_agent.agent.graph import run_agent
from higgs_agent.agent.live import Live, check_live, clear_cache
from higgs_agent.agent.tools import MAX_TOOL_CALLS, Found, Toolbox, find_url, read_price, short_url
from higgs_agent.ai_pick import Pick
from higgs_agent.catalog import db
from higgs_agent.catalog.categories import TAXONOMY
from higgs_agent.catalog.grouping import group_products
from higgs_agent.scrapers.http import Page
from higgs_agent.search.hybrid import hybrid_search
from higgs_agent.search.web import WebSearchUnavailable


# ===== Fakes =====
class ScriptedChat:
    """Stands in for ChatOllama with tools: each model call returns the next scripted reply.

    Records every call's messages and extra arguments (e.g. Ollama's `format`). Its
    structured output (the fallback's structured pick) returns `pick`.
    """

    def __init__(self, *replies: AIMessage, pick: Pick | None = None, delay: float = 0.0):
        """replies: the model's answers, in order; pick: the fallback's structured pick;
        delay: seconds each call takes (for the time limit)."""
        self.replies, self.calls, self.tools = list(replies), [], None
        self.pick, self.delay = pick or Pick(product=1, reason="best_match"), delay

    def bind_tools(self, tools):
        """Like LangChain: remember the tools, return a runnable."""
        self.tools = tools
        return _Bound(self, {})

    def with_structured_output(self, schema, method=None):
        """The fallback's structured pick: a runnable returning `pick`."""
        chat = self

        class Runner:
            """Returns the canned pick."""

            async def ainvoke(self, messages):
                """The structured pick, at once."""
                return chat.pick

        return Runner()


class _Bound:
    """The runnable bind_tools() returns; bind() adds arguments like LangChain's."""

    def __init__(self, chat, kwargs):
        """chat: the ScriptedChat; kwargs: arguments bound so far."""
        self.chat, self.kwargs = chat, kwargs

    def bind(self, **kwargs):
        """A copy with more bound arguments (the forced-JSON round binds `format`)."""
        return _Bound(self.chat, {**self.kwargs, **kwargs})

    async def ainvoke(self, messages):
        """Record the call and return the next scripted reply (after `delay`)."""
        self.chat.calls.append((list(messages), self.kwargs))
        if self.chat.delay:
            await asyncio.sleep(self.chat.delay)
        return self.chat.replies.pop(0)


def tool_call(name: str, **args) -> AIMessage:
    """A model reply that calls one tool."""
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call-{name}"}])


def say(text: str) -> AIMessage:
    """A model reply without tool calls (its answer)."""
    return AIMessage(content=text)


def answer_json(n: int, reason: str = "best_match") -> AIMessage:
    """The model's structured answer."""
    return say(json.dumps({"product": n, "reason": reason}))


def page(name: str, price: float, stock: str = "InStock") -> str:
    """A product page with schema.org JSON-LD, as a store serves it."""
    data = {
        "@context": "https://schema.org", "@type": "Product", "name": name,
        "offers": {"@type": "Offer", "price": str(price), "priceCurrency": "GEL",
                   "availability": f"https://schema.org/{stock}"},
    }  # fmt: skip
    return (
        f'<html><head><script type="application/ld+json">{json.dumps(data)}</script></head></html>'
    )


@pytest.fixture
def gpus(catalog):
    """Three in-stock RTX 5060 cards in three stores, one out of stock, one ESP32 board."""
    items = [
        product("MSI GeForce RTX 5060 Ventus", 1599.0, store="pcshop.ge", category="pc_components", subcategory="gpu"),
        product("ASUS Dual GeForce RTX 5060", 1649.0, store="comphouse.ge", category="pc_components", subcategory="gpu"),
        product("Gigabyte GeForce RTX 5060 Eagle", 1549.0, store="gamers.ge", category="pc_components", subcategory="gpu"),
        product("Zotac GeForce RTX 5060 Twin", 1499.0, store="zoommer.ge", category="pc_components", subcategory="gpu", in_stock=False),
        product("ESP32 DevKit V1 board", 25.0, store="edisonstore.ge", category="dev_boards"),
    ]  # fmt: skip
    db.upsert(catalog, items)
    clear_cache()  # live results are cached for 15 min: start each test fresh
    return {p.name.split()[0]: p for p in items}


def toolbox(conn, web=None, pages=None, fetched=None, new_stores=None) -> Toolbox:
    """The agent's tools on the test catalog; web: what the web search finds (None = it
    fails); pages: url -> HTML for page reads (others fail to load); fetched: records
    every page fetch; new_stores: records stores the web search found that we don't know."""

    def search(query, filters):
        """The real hybrid search and grouping, without the vector index."""
        result = hybrid_search(conn, query, filters=filters, limit=24, vectors=None)
        return result, group_products(conn, [(h.product, h.signals) for h in result.hits])

    def web_search(query):
        """Canned web results, or the error ddgs gives when every engine refuses."""
        if web is None:
            raise WebSearchUnavailable("search failed: No results found.")
        return web

    def fetch_page(url):
        """A canned page, or a connection error."""
        if fetched is not None:
            fetched.append(url)
        if url not in (pages or {}):
            raise requests.ConnectionError("connection refused")
        return Page(url=url, text=pages[url])

    record = new_stores.append if new_stores is not None else (lambda _d: None)
    return Toolbox(search=search, web_search=web_search, fetch_page=fetch_page, new_store=record)


def run(request: str, chat: ScriptedChat, box: Toolbox, **options) -> list[dict]:
    """Run the agent to the end with a live check through the toolbox's fake pages."""

    def live(products):
        """The live check, reading the canned pages (agent/live.py with a fake fetch)."""
        return check_live(products, fetcher_factory=lambda _store: box.fetch_page)

    async def collect():
        """Gather the async event stream."""
        return [e async for e in run_agent(request, llm=chat, toolbox=box, live=live, **options)]

    return asyncio.run(collect())


def answer_of(events: list[dict]):
    """The Answer from the final event."""
    assert events[-1]["type"] == "answer"
    return events[-1]["answer"]


def first_prompt(chat: ScriptedChat) -> str:
    """What the model was shown first: the request and code's catalog results."""
    messages, _ = chat.calls[0]
    return next(m.content for m in messages if isinstance(m, HumanMessage))


def tool_results(chat: ScriptedChat) -> list[str]:
    """The tool results the model read on its last call."""
    messages, _ = chat.calls[-1]
    return [m.content for m in messages if isinstance(m, ToolMessage)]


# ===== Code's steps, then the model =====
def test_code_searches_and_checks_live_before_the_model(catalog, gpus):
    """Code searches the catalog and reads the top results' pages now; the model sees
    them numbered, with live prices and short links, and answers with no tool call.
    "cheapest" switches to the real cheapest (the live 1,529 Gigabyte)."""
    gigabyte = gpus["Gigabyte"]
    chat = ScriptedChat(answer_json(1, "cheapest"))
    box = toolbox(catalog, pages={gigabyte.url: page("Gigabyte RTX 5060 Eagle", 1529)})
    events = run("RTX 5060", chat, box)
    assert [e["type"] for e in events] == ["catalog", "live", "model", "answer"]
    assert events[0]["good"] == 3 and len(events[1]["results"]) == 3
    changed = [x for x in events[1]["results"] if x.changed]
    assert [x.product.url for x in changed] == [gigabyte.url]  # 1,549 -> 1,529
    prompt = first_prompt(chat)
    assert prompt.startswith("Request: RTX 5060\n\nCatalog: 3 good matches:")
    assert "1529 GEL" in prompt and "https://" not in prompt and "Zotac" not in prompt
    result = answer_of(events)
    assert (
        "Gigabyte GeForce RTX 5060 Eagle is the cheapest fitting option: 1,529.00 ₾" in result.text
    )
    assert result.checked and result.text.endswith("Price checked on the store's page just now.")


def test_live_results_are_cached_for_15_minutes(catalog, gpus):
    """A second search for the same products doesn't fetch their pages again."""
    fetched = []
    box = toolbox(catalog, pages={gpus["MSI"].url: page("MSI", 1599)}, fetched=fetched)
    run("RTX 5060", ScriptedChat(answer_json(1)), box)
    first = len(fetched)
    events = run("RTX 5060", ScriptedChat(answer_json(1)), box)
    assert first == 3 and len(fetched) == first
    assert all(x.cached for x in events[1]["results"])


def test_a_page_that_fails_keeps_the_catalog_price(catalog, gpus):
    """A store page that doesn't answer: the catalog price stays and the answer doesn't
    claim a live check."""
    events = run("RTX 5060", ScriptedChat(answer_json(1)), toolbox(catalog))
    assert all(not x.check.read and "didn't load" in x.check.error for x in events[1]["results"])
    result = answer_of(events)
    assert not result.checked and "checked" not in result.text


# ===== The model's tools and the rules =====
def test_web_search_is_refused_when_the_catalog_has_enough(catalog, gpus):
    """3 good catalog matches: search_web is not run (the model reads why)."""
    chat = ScriptedChat(tool_call("search_web", query="RTX 5060"), answer_json(1))
    events = run("RTX 5060", chat, toolbox(catalog, web=[]))
    web = next(e for e in events if e["type"] == "tool_done")
    assert web["status"] == "refused" and web["detail"]["rule"] == "enough_matches"


def test_guardrail_searches_the_web_when_the_model_skips_it(catalog, gpus):
    """ "ESP32": 1 good match. The model answers without search_web, so code runs it
    (by="code") and the model answers again, now with the web result to choose."""
    web = [product("ESP32-S3 DevKitC", 22.0, store="chip.ge", source="web", in_stock=True)]
    chat = ScriptedChat(answer_json(1), answer_json(2))
    events = run("ESP32", chat, toolbox(catalog, web=web))
    start = next(e for e in events if e["type"] == "tool_start")
    assert (start["name"], start["by"]) == ("search_web", "code")
    assert len(chat.calls) == 2
    assert "The app searched the web for you" in chat.calls[1][0][-1].content
    result = answer_of(events)
    assert result.index == 1 and result.text.endswith(
        "It comes from a web search and is not verified."
    )


def test_the_models_web_search_applies_the_budget_and_logs_new_stores(catalog, gpus):
    """The model calls search_web itself; the request's budget drops the 45 GEL result;
    a Georgian store we don't know is queued as a discovery candidate (never added)."""
    web = [
        product("ESP32-S3 DevKitC", 22.0, store="chip.ge", source="web"),
        product("ESP32 kit", 25.0, store="newshop.ge", source="web"),
        product("ESP32 kit with sensors", 45.0, store="newshop2.ge", source="web"),
    ]
    stores = []
    chat = ScriptedChat(tool_call("search_web", query="ESP32"), answer_json(2))
    events = run("ESP32 under 30 GEL", chat, toolbox(catalog, web=web, new_stores=stores))
    head, *lines = tool_results(chat)[0].splitlines()
    assert head.startswith("2 products from Georgian store pages") and len(lines) == 2
    assert stores == ["newshop.ge"]
    assert answer_of(events).product.store == "chip.ge"


def test_rules_and_the_cap_end_in_a_forced_json_answer(catalog, gpus):
    """A link nobody listed is refused (and not fetched); after 3 calls the model must
    answer in JSON (Ollama `format` bound, tools still bound so the prompt prefix stays
    cached)."""
    fetched = []
    chat = ScriptedChat(
        tool_call("check_price", url="https://evil.example/x"),
        tool_call("search_catalog", query="RTX 5060"),
        tool_call("check_price", url="https://pcshop.ge/not-listed"),
        answer_json(2),
    )
    events = run("RTX 5060", chat, toolbox(catalog, fetched=fetched))
    rules = [e["detail"].get("rule") for e in events if e["type"] == "tool_done"]
    assert rules == ["unknown_url", None, "unknown_url"]
    assert not any("evil" in u or "not-listed" in u for u in fetched)
    assert "format" not in chat.calls[2][1] and "format" in chat.calls[3][1]
    assert answer_of(events).index == 1


def test_more_calls_in_one_reply_than_the_cap_allows(catalog, gpus):
    """A reply with four tool calls: three run, the fourth is answered "limit" unrun."""
    reply = AIMessage(content="", tool_calls=[
        {"name": "search_catalog", "args": {"query": q}, "id": f"c{i}"}
        for i, q in enumerate(["RTX 5060", "RTX", "5060", "GeForce"])
    ])  # fmt: skip
    chat = ScriptedChat(reply, answer_json(1))
    events = run("RTX 5060", chat, toolbox(catalog))
    assert sum(e["type"] == "tool_start" for e in events) == MAX_TOOL_CALLS
    assert tool_results(chat)[-1].startswith("Not run: the limit of 3 tool calls")


def test_a_wrong_category_guess_is_dropped(catalog, gpus):
    """The model searches again filtered by dev_boards: nothing there, so the search runs
    across all categories and says so."""
    chat = ScriptedChat(
        tool_call("search_catalog", query="RTX 5060", category="dev_boards"), answer_json(1)
    )
    events = run("RTX 5060", chat, toolbox(catalog))
    done = next(e for e in events if e["type"] == "tool_done")
    assert done["detail"]["category_dropped"] is True
    assert tool_results(chat)[0].startswith(
        "Few matches in dev_boards; results from all categories."
    )


def test_tool_errors_reach_the_model_not_the_user(catalog, gpus):
    """A tool that crashes (here the database, on the model's own search) becomes text
    the model reads; the question still ends with an answer (course 3_tool_error_handling.py)."""
    box = toolbox(catalog)
    real = box.search

    def flaky(query, filters):
        """The model's search fails; code's first search works."""
        if query == "boom":
            raise RuntimeError("database is locked")
        return real(query, filters)

    box.search = flaky
    chat = ScriptedChat(tool_call("search_catalog", query="boom"), answer_json(1))
    events = run("RTX 5060", chat, box)
    assert tool_results(chat)[0] == "Tool error: database is locked"
    assert answer_of(events).index == 0


# ===== Limits and the fallback =====
def test_a_tool_call_that_does_not_parse_falls_back(catalog, gpus):
    """The model's tool call JSON is broken: the loop stops and the fixed pipeline's
    structured pick answers."""
    broken = AIMessage(content="", invalid_tool_calls=[
        {"name": "search_web", "args": "{bad", "id": "x", "error": "bad JSON", "type": "invalid_tool_call"}
    ])  # fmt: skip
    chat = ScriptedChat(broken, pick=Pick(product=2, reason="best_match"))
    events = run("RTX 5060", chat, toolbox(catalog))
    fallback = next(e for e in events if e["type"] == "fallback")
    assert "didn't parse" in fallback["reason"]
    assert answer_of(events).text.startswith("[2] ")


def test_the_time_limit_falls_back(catalog, gpus):
    """A model loop slower than the limit is stopped; the structured pick answers."""
    chat = ScriptedChat(answer_json(1), delay=1.0, pick=Pick(product=1, reason="best_match"))
    events = run("RTX 5060", chat, toolbox(catalog), time_limit=0.2)
    assert (
        next(e for e in events if e["type"] == "fallback")["reason"]
        == "the model loop passed 0.2 s"
    )
    assert answer_of(events).text.startswith("[1] ")


# ===== Answers =====
def test_a_budget_request_is_answered_by_the_budget_rule(catalog, gpus):
    """ "under 2000 GEL": the budget rule (fastest within budget; same chip: the cheapest
    store) writes the answer from the live prices, whatever the model chose."""
    gigabyte = gpus["Gigabyte"]
    chat = ScriptedChat(answer_json(2))
    box = toolbox(catalog, pages={gigabyte.url: page("Gigabyte", 1529)})
    result = answer_of(run("RTX 5060 under 2000 GEL", chat, box))
    assert result.reason == "budget_best_within" and result.product.url == gigabyte.url
    assert result.text.startswith(
        "Best within your budget: Gigabyte GeForce RTX 5060 Eagle, 1,529.00 ₾ at gamers.ge."
    )
    assert result.text.endswith("Price checked on the store's page just now.")


def test_the_users_budget_holds_even_if_the_model_forgets_it(catalog, gpus):
    """ "under 1600 GEL" is parsed by code: only the 1,549 and 1,599 cards are listed."""
    chat = ScriptedChat(answer_json(1))
    run("RTX 5060 under 1600 GEL", chat, toolbox(catalog))
    lines = first_prompt(chat).splitlines()[3:]
    assert len(lines) == 2


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ("I recommend the MSI card.", "first good match"),
        ('{"product": 0, "reason": "none_fits"}', "none"),
        ('{"product": 9, "reason": "best_match"}', "first good match"),
    ],
)
def test_unusable_or_negative_answers(catalog, gpus, reply, expected):
    """Free text or a number not listed: the first good match. The model saying nothing
    fits: the "try other words" sentence."""
    result = answer_of(run("RTX 5060", ScriptedChat(say(reply)), toolbox(catalog)))
    if expected == "none":
        assert result.index is None and result.text.startswith("None of these products fits")
    else:
        assert result.index == 0


@pytest.mark.parametrize(
    ("claimed", "expected"), [("exact_part", "exact_part"), ("best_match", "best_match")]
)
def test_exact_part_only_when_the_model_claims_it(catalog, claimed, expected):
    """ "BC547 transistor": the model's exact-part claim holds (the code matches). Code never
    claims it on its own: every ESP32 listing contains "ESP32", an ESP32 power board too."""
    item = product("Transistor BC547 B", 0.3, ("BC547",), store="dac.ge")
    db.upsert(catalog, [item])
    clear_cache()
    chat = ScriptedChat(answer_json(1, claimed))
    box = toolbox(catalog, pages={item.url: page("BC547", 0.3)})
    assert answer_of(run("BC547 transistor", chat, box)).reason == expected


def test_georgian_request_gets_georgian_sentences(catalog, gpus):
    """The answer's language follows the request, including the live-check suffix."""
    pages = {p.url: page(p.name, p.price_gel) for p in gpus.values()}
    result = answer_of(
        run("ვიდეო ბარათი RTX 5060", ScriptedChat(answer_json(1)), toolbox(catalog, pages=pages))
    )
    assert result.text.endswith("ფასი ახლახან შემოწმდა მაღაზიის საიტზე.")


# ===== Tool definitions, links, live results =====
def test_tool_schemas_match_the_taxonomy():
    """The model may filter by every searchable top-level category, and only those."""
    allowed = set(typing.get_args(agent_tools.Category))
    assert allowed == set(TAXONOMY) - {"other", "out_of_scope"}
    names = [s.model_config["title"] for s in agent_tools.TOOL_SCHEMAS]
    assert names == ["search_catalog", "search_web", "check_price"]


def test_links_match_loosely_but_only_listed_ones():
    """Short or full, escaped or not, with or without a trailing slash: the same link.
    Georgian slugs are shown decoded (fewer tokens). Anything else is not found."""
    url = "https://www.zoommer.ge/%E1%83%90%E1%83%91/item-1/"
    item = Found(product("x", 1.0).model_copy(update={"url": url}))
    assert short_url(url) == "zoommer.ge/აბ/item-1/"
    for typed in (url, "zoommer.ge/აბ/item-1", "http://zoommer.ge/%E1%83%90%E1%83%91/item-1/"):
        assert find_url([item], typed) == 0
    assert find_url([item], "zoommer.ge/item-2") is None


def test_live_change_needs_a_read_price():
    """A price counts as changed only when the page was read and differs by a tetri+."""
    p = product("MSI RTX 5060", 1599.0)
    assert Live(p, read_price(lambda u: Page(u, page("MSI", 1579)), p.url), 0.1).changed
    assert not Live(p, read_price(lambda u: Page(u, page("MSI", 1599)), p.url), 0.1).changed


def test_the_guardrail_also_follows_a_settled_price_check(catalog, gpus):
    """ "ESP32": 1 good match. The model checks the board's price (which would settle the
    pick), but the web hasn't been searched: code searches it and the model answers
    again with both to choose from (measured 2026-11-24: BC547 skipped the web this way)."""
    board = gpus["ESP32"]
    web = [product("ESP32-S3 DevKitC", 22.0, store="chip.ge", source="web", in_stock=True)]
    chat = ScriptedChat(tool_call("check_price", url=board.url), answer_json(1))
    box = toolbox(catalog, web=web, pages={board.url: page("ESP32 DevKit", 25)})
    events = run("ESP32", chat, box)
    starts = [(e["name"], e["by"]) for e in events if e["type"] == "tool_start"]
    assert starts == [("check_price", "model"), ("search_web", "code")]
    assert len(chat.calls) == 2 and answer_of(events).index == 0


def test_the_live_step_has_a_deadline():
    """A store page slower than the step's deadline keeps its catalog price ("no answer
    within ..."); the step doesn't wait for it."""
    import threading
    import time as clock

    clear_cache()
    slow = product("Slow card", 100.0, store="slow.ge")

    def fetcher(_store):
        """A store that answers after 0.5 s."""

        def fetch(url):
            """Wait, then a page (an Event, not time.sleep: conftest makes sleep a no-op)."""
            threading.Event().wait(0.5)
            return Page(url, page("Slow", 90))

        return fetch

    started = clock.monotonic()
    (live,) = check_live([slow], fetcher_factory=fetcher, deadline=0.1)
    assert clock.monotonic() - started < 0.4
    assert not live.check.read and live.check.error == "no answer within 0.1 s"
