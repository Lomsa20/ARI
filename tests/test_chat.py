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
        web_search=lambda q, conn=None: [],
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
        cli, "make_local_llm", lambda **_: ScriptedChat(answer_json(1), answer_json(1))
    )
    monkeypatch.setattr(tools, "default_toolbox", lambda **_: toolbox(catalog))
    monkeypatch.setattr(live, "read_price", lambda fetch, url: Check(None, None, "not in tests"))
    result = CliRunner().invoke(cli.app, ["chat"], input="RTX 5060\nunder 1600\n/quit\n")
    assert result.exit_code == 0, result.output
    assert "searching: RTX 5060\n" in result.output
    assert "searching: RTX 5060 under 1600" in result.output
    assert "[1] " in result.output  # the first answer: the model's pick
    assert "Best within your budget:" in result.output  # the second has a budget: the budget rule
