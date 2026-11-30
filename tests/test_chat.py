"""Tests for the chat (agent/chat.py, the agent's memory in agent/graph.py) and the search
history (web/history.py, the /api/chat and /api/history endpoints). A scripted model,
an in-memory catalog and canned pages: no Ollama, no network."""

import asyncio
import json
import uuid

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import ToolMessage
from test_agent import ScriptedChat, answer_json, gpus, page, run, tool_call, toolbox  # noqa: F401

from higgs_agent.agent.chat import Memory, merge_request, thread_memory
from higgs_agent.web import history
from higgs_agent.web.app import create_app
from higgs_agent.web.guard import Limits
from higgs_agent.web.timings import PickTimes


# ===== Merging a follow-up into the last request =====
@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("only MSI", "RTX 5060 under 2000 GEL MSI"),  # a detail is added, filler dropped
        ("მხოლოდ MSI", "RTX 5060 under 2000 GEL MSI"),  # "only", in Georgian
        ("under 1500", "RTX 5060 under 1500"),  # a new budget replaces the old one
        ("anything cheaper?", "RTX 5060 under 1648 GEL"),  # below the last pick (1,649)
        ("უფრო იაფი", "RTX 5060 under 1648 GEL"),
        ("and a 27 inch monitor?", "27 inch monitor"),  # another kind of product: a new topic
    ],
)
def test_follow_ups_refine_the_last_request(message, expected):
    """Code merges the message into the thread's last request (no model call)."""
    assert merge_request(Memory("RTX 5060 under 2000 GEL", 1649.0), message) == expected


def test_cheaper_without_a_known_price_keeps_the_budget():
    """ "anything cheaper?" after an answer that failed (no pick, no price): the old
    budget stays instead of being dropped (found in the Render simulation, 2026-11-26)."""
    memory = Memory("arduino uno under 50 lari", None)
    assert merge_request(memory, "anything cheaper?") == "arduino uno under 50 lari"


def test_the_first_message_is_the_request():
    """A new conversation: the message (without filler words) is the request."""
    assert merge_request(Memory(), "show me RTX 5060") == "RTX 5060"


# ===== The agent's memory (MemorySaver, by thread_id) =====
def test_a_second_turn_remembers_the_first_compactly(catalog, gpus):  # noqa: F811
    """Turn 2 sees turn 1 as what was asked and answered, not its results list or tool
    calls; its own product list starts over (no leak from turn 1)."""
    thread = f"t-{uuid.uuid4().hex}"
    box = toolbox(catalog)
    first = ScriptedChat(tool_call("search_catalog", query="RTX 5060"), answer_json(1))
    run("RTX 5060", first, box, thread=thread)
    second = ScriptedChat(answer_json(1))
    events = run("RTX 5060 under 1600 GEL", second, box, thread=thread, user_text="under 1600")
    messages, _ = second.calls[0]
    assert [type(m).__name__ for m in messages] == [
        "SystemMessage",
        "HumanMessage",
        "AIMessage",
        "HumanMessage",
    ]
    assert messages[1].content == "RTX 5060" and messages[2].content.startswith("[1] ")
    assert not any(isinstance(m, ToolMessage) for m in messages)
    assert len(events[-1]["found"]) == 2  # only this turn's (under 1600) products
    memory = asyncio.run(thread_memory(thread))
    assert memory.request == "RTX 5060 under 1600 GEL" and memory.price is not None


def test_a_one_off_question_has_no_memory(catalog, gpus):  # noqa: F811
    """Without a thread, each question starts fresh (its own throwaway thread)."""
    box = toolbox(catalog)
    run("RTX 5060", ScriptedChat(answer_json(1)), box)
    chat = ScriptedChat(answer_json(1))
    run("RTX 5060", chat, box)
    assert len(chat.calls[0][0]) == 2  # system prompt + this question only


# ===== Search history =====
def test_history_records_lists_and_deletes(catalog):
    """Rows come newest first; repeating the newest search updates it instead of adding
    one; answers attach later; one row or all can be deleted."""
    a = history.add(catalog, "RTX 5060", "q=RTX+5060")
    assert history.add(catalog, "RTX 5060", "q=RTX+5060") == a
    b = history.add(
        catalog, "RTX 5060 MSI", "q=RTX+5060+MSI", kind="chat", thread="t1", message="only MSI"
    )
    history.set_answer(catalog, b, "[1] MSI ...")
    rows = history.recent(catalog)
    assert [r["id"] for r in rows] == [b, a] and rows[0]["answer"] == "[1] MSI ..."
    assert history.delete(catalog, a) == 1 and history.delete(catalog) == 1
    assert history.recent(catalog) == []


@pytest.fixture
def app_client(catalog, gpus):  # noqa: F811
    """The web app on the test catalog, with a scripted model and canned pages."""
    pages = {p.url: page(p.name, p.price_gel) for p in gpus.values()}

    def fetch_page(url):
        """A canned page."""
        from higgs_agent.scrapers.http import Page

        return Page(url=url, text=pages[url])

    app = create_app(
        connect=lambda: catalog,
        web_search=lambda q, conn=None, **_: [],
        limits=Limits(turns_per_minute=1000, streams_per_visitor=10, max_agent_runs=10),
        make_llm=lambda: ScriptedChat(answer_json(1)),
        vectors=None,
        pick_times=PickTimes(path=None),
        fetch_page=fetch_page,
    )
    return TestClient(app)


def events(body: str) -> list[tuple[str, dict]]:
    """Parse a server-sent event stream into (name, data) pairs."""
    out = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


def test_search_and_chat_fill_the_history(app_client):
    """A recorded search, its stream with a thread, then a chat message: the chat merges
    it into the last request ("request" event), answers, and both turns are in the
    history with their answers."""
    thread = f"t-{uuid.uuid4().hex}"
    found = app_client.get("/api/search", params={"q": "RTX 5060", "record": "true"}).json()
    row = found["history_id"]
    stream = events(
        app_client.get(
            "/api/stream", params={"q": "RTX 5060", "thread": thread, "history_id": row}
        ).text
    )
    assert dict(stream)["ai_done"]["text"].startswith("[1] ")
    turn = events(
        app_client.get("/api/chat", params={"thread": thread, "message": "under 1600"}).text
    )
    names = [name for name, _ in turn]
    assert names[0] == "request" and "ai_done" in names and names[-1] == "done"
    assert dict(turn)["request"]["text"] == "RTX 5060 under 1600"
    items = app_client.get("/api/history").json()["items"]
    assert [(i["kind"], i["query"]) for i in items] == [
        ("chat", "RTX 5060 under 1600"),
        ("search", "RTX 5060"),
    ]
    assert all(i["answer"] for i in items) and items[0]["message"] == "under 1600"
    assert app_client.delete(f"/api/history/{items[1]['id']}").json() == {"deleted": 1}
    assert app_client.delete("/api/history").json() == {"deleted": 1}


def test_browsing_without_a_query_shows_the_catalog(app_client):
    """No query and no filters: the whole catalog, page by page (not an empty page)."""
    data = app_client.get("/api/search").json()
    assert data["total"] == 4 and len(data["cards"]) == 4 and data["history_id"] is None


def test_cli_chat_keeps_the_conversation(catalog, gpus, monkeypatch):  # noqa: F811
    """`higgs chat`: the second message refines the first ("searching: RTX 5060 under
    1600"); /new would start over, /quit ends. No Ollama, no network."""
    from typer.testing import CliRunner

    from higgs_agent import cli
    from higgs_agent.agent import live, tools
    from higgs_agent.agent.tools import Check

    monkeypatch.setattr(
        cli, "make_agent_llm", lambda **_: ScriptedChat(answer_json(1), answer_json(1))
    )
    monkeypatch.setattr(tools, "default_toolbox", lambda **_: toolbox(catalog))
    monkeypatch.setattr(live, "read_price", lambda fetch, url: Check(None, None, "not in tests"))
    result = CliRunner().invoke(cli.app, ["chat"], input="RTX 5060\nunder 1600\n/quit\n")
    assert result.exit_code == 0, result.output
    assert "searching: RTX 5060\n" in result.output
    assert "searching: RTX 5060 under 1600" in result.output
    assert "[1] " in result.output  # the first answer: the model's pick
    assert "Best within your budget:" in result.output  # the second has a budget: the budget rule


# ===== The chat page (redesign 2): chips, carried-over parts, clarify, conversations =====
def test_a_computer_after_a_part_keeps_the_part_and_the_budget():
    """ "okay what about laptop" after "RTX 5060 under 2000 GEL": laptops with that chip
    within that budget (the mockup's turn 2), not a new topic; a new budget replaces it."""
    memory = Memory("RTX 5060 under 2000 GEL", 1649.0)
    assert merge_request(memory, "okay what about laptop") == "laptop RTX 5060 under 2000 GEL"
    assert merge_request(memory, "laptop under 3000") == "laptop under 3000 RTX 5060"


def test_constraints_are_chips_new_or_carried_over():
    """The request as chips, in order (kind, words, budget), each marked as said in the
    latest message or carried over from earlier turns."""
    from higgs_agent.agent.chat import constraints

    chips = constraints("laptop RTX 5060 under 2000 GEL", "okay what about laptop")
    assert [(c["kind"], c["text"], c["new"]) for c in chips] == [
        ("kind", "laptop", True),
        ("terms", "RTX 5060", False),
        ("budget", "under 2000 GEL", False),
    ]
    assert chips[0]["key"] == "computers/laptop" and chips[2]["amount"] == 2000.0
    assert [c["kind"] for c in constraints("ვიდეო ბარათი 2000 ლარამდე")] == ["terms", "budget"]


def test_clarify_offers_the_two_closest_and_asks():
    """Nothing fits a laptop's budget: the cheapest laptop that keeps the chip (over
    budget), the best laptop within the budget by its graphics chip (RTX 4050 beats a
    laptop without one), and answers the chat can run as they are."""
    from test_keyword import product

    from higgs_agent.agent.clarify import clarify
    from higgs_agent.search.budget import BudgetPick, parse_budget

    laptop = {"category": "computers", "subcategory": "laptop"}
    lenovo = product("Lenovo LOQ 15 RTX 5060 8GB", 3999.0, **laptop)
    asus = product("ASUS TUF A15 Ryzen 7 RTX 4050 6GB", 1899.0, **laptop)
    hp = product("HP 15 Core i3 8GB SSD 256GB", 1299.0, **laptop)
    request = "laptop RTX 5060 under 2000 GEL"
    budget = BudgetPick(parse_budget(request), over=lenovo)
    searched = []
    found = clarify(request, budget, lambda q: searched.append(q) or [hp, asus])
    assert searched == ["laptop under 2000 GEL"]
    assert found["keep_terms"] is lenovo and found["keep_budget"] is asus and found["weaker"]
    assert found["from_price"] == 3999.0 and found["terms"] == "RTX 5060"
    assert [(o["key"], o["request"]) for o in found["options"]] == [
        ("raise_budget", "laptop RTX 5060"),
        ("keep_budget", "laptop under 2000 GEL"),
        ("chip_ok", "laptop RTX 4050 under 2000 GEL"),
    ]
    # A part over budget, or a budget that fits: no question.
    # Equal chips (titles naming none): the dearest within the budget, not the cheapest.
    dell = product("Dell Latitude 3540 Core i7 16GB", 1999.0, **laptop)
    found = clarify(request, budget, lambda q: [hp, dell])
    assert found["keep_budget"] is dell and [o["key"] for o in found["options"]] == [
        "raise_budget",
        "keep_budget",
    ]
    assert clarify("RTX 5060 under 1000 GEL", budget, lambda q: []) is None
    assert clarify(request, BudgetPick(parse_budget(request), best=asus), lambda q: []) is None


def test_conversations_keep_each_turn_and_continue_after_a_restart(app_client, catalog):
    """Each chat turn is stored with its whole result (pick, chips, steps); the sidebar
    lists the conversation; an exact request (a removed chip) is used as it is; and the
    thread continues from the stored turns when the agent's memory is empty (a restart)."""
    thread = f"t-{uuid.uuid4().hex}"
    first = events(
        app_client.get("/api/chat", params={"thread": thread, "message": "RTX 5060"}).text
    )
    assert dict(first)["request"]["chips"] == [{"kind": "terms", "text": "RTX 5060", "new": True}]
    done = dict(first)["ai_done"]
    assert (
        done["trace"]["catalog"]["total"] == done["total"]
        and done["chips"][0]["text"] == "RTX 5060"
    )

    exact = events(
        app_client.get(
            "/api/chat",
            params={"thread": thread, "message": "Without MSI", "request": "RTX 5060 under 1600"},
        ).text
    )
    assert dict(exact)["request"]["text"] == "RTX 5060 under 1600"

    listed = app_client.get("/api/conversations").json()["items"]
    mine = next(c for c in listed if c["thread"] == thread)
    assert [t["message"] for t in mine["turns"]] == ["RTX 5060", "Without MSI"]
    turns = app_client.get(f"/api/conversations/{thread}").json()["turns"]
    assert turns[0]["result"]["pick"]["name"] and turns[1]["query"] == "RTX 5060 under 1600"

    # After a restart the agent's memory (RAM) is empty: a thread known only from its
    # stored turns carries on from its last request and pick ("cheaper" = under 1,649).
    other = f"t-{uuid.uuid4().hex}"
    session = app_client.cookies.get("higgs_session")  # this browser's guest session
    row = history.add(catalog, "RTX 5060 under 2000 GEL", "q=x", kind="chat", thread=other,
                      message="RTX 5060 under 2000 GEL", session=session)  # fmt: skip
    history.set_result(catalog, row, "[1] …", {"pick": {"price": 1649.0}})
    turn = events(
        app_client.get("/api/chat", params={"thread": other, "message": "anything cheaper?"}).text
    )
    assert dict(turn)["request"]["text"] == "RTX 5060 under 1648 GEL"
    assert app_client.delete(f"/api/conversations/{other}").json() == {"deleted": 2}


def test_a_raised_budget_replaces_the_remembered_one(catalog, gpus):  # noqa: F811
    """ "under 400" then "under 1000": the search uses 1000 (and its floor, 500). The
    model remembered 400 from the earlier turn and sent it as search_catalog's max_price;
    the user's budget comes from code only, so that is ignored. "i have 1000" is a new
    budget too (2026-11-27)."""
    from dataclasses import replace

    from higgs_agent.agent.tools import SearchCatalog, search_catalog
    from higgs_agent.search.keyword import Filters

    assert merge_request(Memory("iphone under 400", 350.0), "under 1000") == "iphone under 1000"
    assert "400" not in merge_request(Memory("mouse under 400", 350.0), "i have 1000")
    box = toolbox(catalog)
    seen = []
    real = box.search
    box = replace(box, base_filters=Filters(max_price=1000, min_price=500),
                  search=lambda q, f: seen.append(f) or real(q, f))  # fmt: skip
    facts = {"found": [], "checks": {}, "good_matches": None, "max_price": None, "web_used": False}
    search_catalog(SearchCatalog(query="RTX 5060", max_price=400), facts, box, 1)
    assert (seen[0].max_price, seen[0].min_price) == (1000, 500)


class _Says:
    """A chat model that answers every call with one fixed text (or raises it)."""

    def __init__(self, reply):
        """reply: the text to answer, or an exception to raise."""
        self.reply = reply

    async def ainvoke(self, messages):
        """Like LangChain's ainvoke: an AI message with the text."""
        from langchain_core.messages import AIMessage

        if isinstance(self.reply, Exception):
            raise self.reply
        return AIMessage(self.reply)


def test_the_model_rewrites_follow_ups_like_a_person_would():
    """Follow-ups are rewritten by the model into one standalone request (2026-11-27:
    "vram must be >8" after "RTX 5060 under 2000" became a RAM search). Code checks the
    answer: the budget stays unless the user changed it; a failure, JSON or a long text
    means the code rules decide (merge_request)."""
    import asyncio

    from higgs_agent.agent.chat import rewrite_request

    memory = Memory("RTX 5060 under 2000 GEL", 1799.0)
    ask = lambda llm, msg: asyncio.run(rewrite_request(llm, memory, msg))
    assert ask(_Says("RTX 5060 16GB under 2000 GEL"), "vram must be >8") == (
        "RTX 5060 16GB under 2000 GEL"
    )
    assert ask(_Says("RTX 5060 16GB"), "vram must be >8") == "RTX 5060 16GB under 2000 GEL"
    assert (
        ask(_Says("RTX 5060 under 3000 GEL"), "what about under 3000") == "RTX 5060 under 3000 GEL"
    )
    assert ask(_Says(ConnectionError("503")), "only MSI") is None
    assert ask(_Says('{"product": 1}'), "only MSI") is None
    assert asyncio.run(rewrite_request(_Says("x"), Memory(), "RTX 5060")) is None  # no earlier turn


def test_code_rules_keep_the_product_for_specs_and_exclusions():
    """Without the model: a spec ("v ram must be >8") or "not X" refines the product
    asked for; it never starts a RAM or CPU search."""
    memory = Memory("RTX 5060 under 2000 GEL", 1799.0)
    assert merge_request(memory, "v ram must be >8") == "RTX 5060 under 2000 GEL vram 8"
    assert "cpus" not in merge_request(memory, "i want rtx5060 not cpus")
    assert merge_request(memory, "and a 27 inch monitor?") == "27 inch monitor"  # a new topic


def test_a_new_model_replaces_the_old_one():
    """ "what about rtx5070?" after "RTX 5060 under 3000 GEL": the 5070 within the same
    budget, not both models (2026-11-30); in a laptop request the laptop and budget stay."""
    memory = Memory("RTX 5060 under 3000 GEL", 1799.0)
    assert merge_request(memory, "okay now what about rtx5070?") == "under 3000 GEL rtx5070"
    laptop = Memory("laptop RTX 5060 under 4000", 3500.0)
    assert merge_request(laptop, "RTX 5070 then") == "laptop under 4000 RTX 5070"
    cpu = Memory("i7-14700K under 1500", 1400.0)
    assert merge_request(cpu, "what about ryzen 7 7800x3d") == "under 1500 ryzen 7 7800x3d"
