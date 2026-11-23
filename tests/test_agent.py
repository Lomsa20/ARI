"""Tests for the agent (agent/graph.py, agent/tools.py): the tool loop, its rules and cap,
the live price check and the answer code writes. A scripted chat model replays the
model's tool calls, the catalog is in memory and pages are canned: no Ollama, no network."""

import asyncio
import json
import typing

import pytest
import requests
from langchain_core.messages import AIMessage, ToolMessage
from test_keyword import product

from higgs_agent.agent import tools as agent_tools
from higgs_agent.agent.graph import run_agent
from higgs_agent.agent.tools import (
    MAX_TOOL_CALLS,
    Found,
    Toolbox,
    find_url,
    short_url,
)
from higgs_agent.catalog import db
from higgs_agent.catalog.categories import TAXONOMY
from higgs_agent.catalog.grouping import group_products
from higgs_agent.scrapers.http import Page
from higgs_agent.search.hybrid import hybrid_search
from higgs_agent.search.web import WebSearchUnavailable


# ===== Fakes =====
class ScriptedChat:
    """Stands in for ChatOllama with tools: each model call returns the next scripted reply.

    Records every call's messages and extra arguments (e.g. Ollama's `format`), so tests
    can check what the model was shown.
    """

    def __init__(self, *replies: AIMessage):
        """replies: the model's answers, in order (tool_call() / say() below)."""
        self.replies, self.calls, self.tools = list(replies), [], None

    def bind_tools(self, tools):
        """Like LangChain: remember the tools, return a runnable."""
        self.tools = tools
        return _Bound(self, {})


class _Bound:
    """The runnable bind_tools() returns; bind() adds arguments like LangChain's."""

    def __init__(self, chat, kwargs):
        """chat: the ScriptedChat; kwargs: arguments bound so far."""
        self.chat, self.kwargs = chat, kwargs

    def bind(self, **kwargs):
        """A copy with more bound arguments (the forced-JSON round binds `format`)."""
        return _Bound(self.chat, {**self.kwargs, **kwargs})

    async def ainvoke(self, messages):
        """Record the call and return the next scripted reply."""
        self.chat.calls.append((list(messages), self.kwargs))
        return self.chat.replies.pop(0)


def tool_call(name: str, **args) -> AIMessage:
    """A model reply that calls one tool."""
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call-{name}"}])


def say(text: str) -> AIMessage:
    """A model reply without tool calls (its answer)."""
    return AIMessage(content=text)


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
    return {p.name.split()[0]: p for p in items}


def toolbox(conn, web=None, pages=None, fetched=None) -> Toolbox:
    """The agent's tools on the test catalog; web: what the web search finds (None = it
    fails); pages: url -> HTML for check_price (other URLs fail to load); fetched: a list
    that records every page fetch."""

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

    return Toolbox(search=search, web_search=web_search, fetch_page=fetch_page)


def run(request: str, chat: ScriptedChat, box: Toolbox) -> list[dict]:
    """Run the agent to the end; return its events."""

    async def collect():
        """Gather the async event stream."""
        return [event async for event in run_agent(request, llm=chat, toolbox=box)]

    return asyncio.run(collect())


def answer_of(events: list[dict]):
    """The Answer from the final event."""
    assert events[-1]["type"] == "answer"
    return events[-1]["answer"]


def tool_results(chat: ScriptedChat) -> list[str]:
    """The tool results the model read on its last call."""
    messages, _ = chat.calls[-1]
    return [m.content for m in messages if isinstance(m, ToolMessage)]


# ===== The loop =====
def test_a_confirming_price_check_ends_the_question(catalog, gpus):
    """search_catalog, then check_price on the pick: the page confirms it (in stock, within
    budget), so code writes the answer at once, with no third model call. The live price
    (1,529) replaces the catalog's, and the reason comes from the facts: cheapest."""
    gigabyte = gpus["Gigabyte"]
    chat = ScriptedChat(
        tool_call("search_catalog", query="RTX 5060", max_price=2000),
        tool_call("check_price", url=short_url(gigabyte.url)),
    )
    box = toolbox(catalog, pages={gigabyte.url: page("Gigabyte RTX 5060 Eagle", 1529)})
    events = run("RTX 5060 under 2000 GEL", chat, box)

    kinds = [(e["type"], e.get("name"), e.get("status")) for e in events]
    assert kinds == [
        ("model", None, None),
        ("tool_start", "search_catalog", None), ("tool_done", "search_catalog", "ok"),
        ("model", None, None),
        ("tool_start", "check_price", None), ("tool_done", "check_price", "ok"),
        ("answer", None, None),
    ]  # fmt: skip
    assert len(chat.calls) == 2  # no model call after the check
    result = answer_of(events)
    assert result.checked and result.reason == "cheapest"
    assert result.text.startswith("[")
    assert (
        "Gigabyte GeForce RTX 5060 Eagle is the cheapest fitting option: 1,529.00 ₾ at gamers.ge"
        in result.text
    )
    assert result.text.endswith("Price checked on the store's page just now.")


def test_the_model_sees_compact_numbered_lines_with_short_links(catalog, gpus):
    """The model reads "n. name | price | link": no https://, no out-of-stock products
    (hidden by the search), at most AI_PRODUCTS lines, and a header saying how many
    good matches there are."""
    chat = ScriptedChat(
        tool_call("search_catalog", query="RTX 5060"), say('{"product": 0, "reason": "none_fits"}')
    )
    run("RTX 5060", chat, toolbox(catalog))
    (result,) = tool_results(chat)
    lines = result.splitlines()
    assert lines[0] == "3 good matches."
    assert lines[1].startswith("1. ") and " GEL | shop.ge/" in lines[1]
    assert "https://" not in result and "Zotac" not in result


def test_web_search_is_refused_when_the_catalog_has_enough(catalog, gpus):
    """3 good catalog matches: search_web is not run (the model reads why), and the
    refused call still counts toward the cap."""
    msi = gpus["MSI"]
    chat = ScriptedChat(
        tool_call("search_catalog", query="RTX 5060"),
        tool_call("search_web", query="RTX 5060"),
        tool_call("check_price", url=msi.url),  # the full link works as well as the short one
    )
    box = toolbox(catalog, web=[], pages={msi.url: page("MSI RTX 5060", 1599)})
    events = run("RTX 5060", chat, box)
    web = next(e for e in events if e["type"] == "tool_done" and e["name"] == "search_web")
    assert web["status"] == "refused" and web["detail"]["rule"] == "enough_matches"
    assert tool_results(chat)[-1].startswith("Not run: the catalog has 3 good matches")
    assert answer_of(events).product.url == msi.url


def test_few_matches_web_results_within_budget_are_already_checked(catalog, gpus):
    """1 good match ("ESP32"): search_web runs; its results get the next numbers, the
    budget drops the 45 GEL one, and check_price on a web result reads nothing again
    (the web search just read that page). The answer flags it as unverified."""
    web = [
        product("ESP32-S3 DevKitC", 22.0, store="chip.ge", source="web", in_stock=True),
        product("ESP32 kit with sensors", 45.0, store="chip.ge", source="web"),
    ]
    fetched = []
    chat = ScriptedChat(
        tool_call("search_catalog", query="ESP32", max_price=30),
        tool_call("search_web", query="ESP32"),
        tool_call("check_price", url=short_url(web[0].url)),
    )
    events = run("ESP32 under 30 GEL", chat, toolbox(catalog, web=web, fetched=fetched))
    head, *lines = tool_results(chat)[1].splitlines()
    assert head.startswith("1 products from Georgian store pages") and lines[0].startswith(
        "2. ESP32-S3"
    )
    assert fetched == []
    result = answer_of(events)
    assert result.index == 1 and result.text.endswith(
        "It comes from a web search and is not verified."
    )
    found = events[-1]["found"]
    assert [f.card_id for f in found] == [found[0].card_id, "w-0"]


def test_rules_and_the_cap_end_in_a_forced_json_answer(catalog, gpus):
    """check_price before any search and a link nobody listed are refused; after 3 calls
    the model must answer in JSON (Ollama `format` bound, tools still bound so the prompt
    prefix stays cached). No call is left for a price check, so the sentence claims none."""
    chat = ScriptedChat(
        tool_call("check_price", url="https://evil.example/x"),
        tool_call("search_catalog", query="RTX 5060"),
        tool_call("check_price", url="https://pcshop.ge/not-listed"),
        say('{"product": 2, "reason": "best_match"}'),
    )
    fetched = []
    events = run("RTX 5060", chat, toolbox(catalog, fetched=fetched))
    rules = [e["detail"].get("rule") for e in events if e["type"] == "tool_done"]
    assert rules == ["catalog_first", None, "unknown_url"]
    assert fetched == []  # neither link was fetched
    assert "format" not in chat.calls[2][1] and "format" in chat.calls[3][1]
    result = answer_of(events)
    assert result.index == 1 and not result.checked
    assert "checked" not in result.text


def test_more_calls_in_one_reply_than_the_cap_allows(catalog, gpus):
    """A reply with four tool calls: three run, the fourth is answered "limit" unrun."""
    reply = AIMessage(content="", tool_calls=[
        {"name": "search_catalog", "args": {"query": q}, "id": f"c{i}"}
        for i, q in enumerate(["RTX 5060", "RTX", "5060", "GeForce"])
    ])  # fmt: skip
    chat = ScriptedChat(reply, say('{"product": 1, "reason": "best_match"}'))
    events = run("RTX 5060", chat, toolbox(catalog))
    assert sum(e["type"] == "tool_start" for e in events) == MAX_TOOL_CALLS
    assert tool_results(chat)[-1].startswith("Not run: the limit of 3 tool calls")


def test_an_unchecked_pick_gets_a_price_check_by_code(catalog, gpus):
    """The model answers without check_price, claiming "cheapest" for the 1,599 card:
    code switches to the real cheapest in stock (1,549) and checks its page itself."""
    gigabyte = gpus["Gigabyte"]
    chat = ScriptedChat(
        tool_call("search_catalog", query="RTX 5060"),
        say('{"product": 1, "reason": "cheapest"}'),
    )
    box = toolbox(catalog, pages={gigabyte.url: page("Gigabyte", 1549)})
    events = run("RTX 5060", chat, box)
    check = [e for e in events if e["type"] == "tool_start"][-1]
    assert check["name"] == "check_price" and check["by"] == "code"
    result = answer_of(events)
    assert result.product.url == gigabyte.url and result.reason == "cheapest" and result.checked


@pytest.mark.parametrize(
    ("claimed", "expected"), [("exact_part", "exact_part"), ("best_match", "best_match")]
)
def test_exact_part_only_when_the_model_claims_it(catalog, claimed, expected):
    """ "BC547 transistor": the model's exact-part claim holds (the code matches). Code never
    claims it on its own: every ESP32 listing contains "ESP32", an ESP32 power board too."""
    item = product("Transistor BC547 B", 0.3, ("BC547",), store="dac.ge")
    db.upsert(catalog, [item])
    chat = ScriptedChat(
        tool_call("search_catalog", query="BC547 transistor"),
        say(json.dumps({"product": 1, "reason": claimed})),
    )
    box = toolbox(catalog, pages={item.url: page("BC547", 0.3)})
    assert answer_of(run("BC547 transistor", chat, box)).reason == expected


def test_out_of_stock_on_the_page_goes_back_to_the_model(catalog, gpus):
    """The page says out of stock: the check doesn't settle the pick, the model reads
    "OUT OF STOCK" and chooses again; code checks the new pick with the last call."""
    gigabyte, msi = gpus["Gigabyte"], gpus["MSI"]
    chat = ScriptedChat(
        tool_call("search_catalog", query="RTX 5060"),
        tool_call("check_price", url=gigabyte.url),
        say('{"product": 1, "reason": "best_match"}'),
    )
    pages = {gigabyte.url: page("Gigabyte", 1549, "OutOfStock"), msi.url: page("MSI", 1599)}
    events = run("RTX 5060", chat, toolbox(catalog, pages=pages))
    assert "OUT OF STOCK" in tool_results(chat)[-1]
    result = answer_of(events)
    assert result.product.url == msi.url and result.checked
    assert result.text.endswith("Price checked on the store's page just now.")


def test_unreadable_page_keeps_the_catalog_price(catalog, gpus):
    """The store page doesn't load: the pick stands (not the product's fault) with the
    catalog price, and the sentence doesn't claim a live check."""
    msi = gpus["MSI"]
    chat = ScriptedChat(
        tool_call("search_catalog", query="RTX 5060"), tool_call("check_price", url=msi.url)
    )
    events = run("RTX 5060", chat, toolbox(catalog))
    done = [e for e in events if e["type"] == "tool_done"][-1]
    assert done["status"] == "failed" and "didn't load" in done["detail"]["error"]
    result = answer_of(events)
    assert len(chat.calls) == 2 and not result.checked and "1,599.00 ₾" in result.text


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ("I recommend the MSI card.", "first good match"),
        ('{"product": 0, "reason": "none_fits"}', "none"),
        ('{"product": 9, "reason": "best_match"}', "first good match"),
    ],
)
def test_unusable_or_negative_answers(catalog, gpus, reply, expected):
    """Free text or a number not listed: the first good match (checked by code). The
    model saying nothing fits: the "try other words" sentence."""
    chat = ScriptedChat(tool_call("search_catalog", query="RTX 5060"), say(reply))
    result = answer_of(run("RTX 5060", chat, toolbox(catalog)))
    if expected == "none":
        assert result.index is None and result.text.startswith("None of these products fits")
    else:
        assert result.index == 0


def test_the_users_budget_holds_even_if_the_model_forgets_it(catalog, gpus):
    """ "under 1600 GEL" is parsed by code: the model searched without max_price, yet
    only the 1,549 and 1,599 cards are listed, and the header invites a web search."""
    chat = ScriptedChat(
        tool_call("search_catalog", query="RTX 5060"), say('{"product": 1, "reason": "best_match"}')
    )
    run("RTX 5060 under 1600 GEL", chat, toolbox(catalog))
    head, *lines = tool_results(chat)[0].splitlines()
    assert head == "Only 2 good matches; you may call search_web." and len(lines) == 2


def test_a_wrong_category_guess_is_dropped(catalog, gpus):
    """The model filters "RTX 5060" by dev_boards: nothing there, so the search runs again
    across all categories and says so."""
    chat = ScriptedChat(
        tool_call("search_catalog", query="RTX 5060", category="dev_boards"),
        say('{"product": 0, "reason": "none_fits"}'),
    )
    events = run("RTX 5060", chat, toolbox(catalog))
    assert events[2]["detail"]["category_dropped"] is True
    assert tool_results(chat)[0].startswith(
        "Few matches in dev_boards; results from all categories."
    )


def test_tool_errors_reach_the_model_not_the_user(catalog, gpus):
    """A tool that crashes (here the database) becomes text the model reads; the
    question still ends with an answer (course 3_tool_error_handling.py)."""
    box = toolbox(catalog)
    box.search = lambda query, filters: (_ for _ in ()).throw(RuntimeError("database is locked"))
    chat = ScriptedChat(
        tool_call("search_catalog", query="RTX 5060"), say('{"product": 0, "reason": "none_fits"}')
    )
    events = run("RTX 5060", chat, box)
    assert tool_results(chat)[0] == "Tool error: database is locked"
    assert answer_of(events).reason == "none_fits"


def test_georgian_request_gets_georgian_sentences(catalog, gpus):
    """The answer's language follows the request, including the live-check suffix."""
    msi = gpus["MSI"]
    chat = ScriptedChat(
        tool_call("search_catalog", query="RTX 5060"), tool_call("check_price", url=msi.url)
    )
    result = answer_of(
        run("ვიდეო ბარათი RTX 5060", chat, toolbox(catalog, pages={msi.url: page("MSI", 1599)}))
    )
    assert result.text.endswith("ფასი ახლახან შემოწმდა მაღაზიის საიტზე.")


# ===== Tool definitions and links =====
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
