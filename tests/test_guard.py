"""Tests for the public site's guards (security review, 2026-11-26): rate limits, guest
sessions, the input cap, approved hosts with checked redirects, bounded agent memory,
generic error codes, the daily cap on store suggestions and the provider time limits.
No network: canned sessions and the test catalog."""

import os
import subprocess
import sys

import pytest
import requests
from conftest import FakeSession, make_response
from fastapi.testclient import TestClient
from test_agent import ScriptedChat, say
from test_web_app import FailingChat, events, shop  # noqa: F401 - shop is a fixture

from higgs_agent.agent import graph
from higgs_agent.catalog import db
from higgs_agent.scrapers.http import HostNotAllowed, PoliteClient
from higgs_agent.web import history
from higgs_agent.web.app import agent_events, create_app
from higgs_agent.web.guard import MAX_INPUT_CHARS, Limits, client_ip
from higgs_agent.web.timings import PickTimes


def app_client(shop, limits=None, llm=None, **extra) -> TestClient:  # noqa: F811
    """The web app on the test catalog with a scripted model; limits as given."""
    app = create_app(
        connect=lambda: shop,
        web_search=lambda query, conn=None, **_: [],
        make_llm=lambda: llm or ScriptedChat(say('{"product": 0, "reason": "none_fits"}')),
        vectors=None,
        fetch_page=lambda url: (_ for _ in ()).throw(requests.ConnectionError("offline")),
        pick_times=PickTimes(path=None),
        limits=limits or Limits(turns_per_minute=1000, streams_per_visitor=10, max_agent_runs=10),
        **extra,
    )
    return TestClient(app)


# ===== 1. Rate limits =====
def test_limits_per_visitor_per_minute_streams_and_global_runs(monkeypatch):
    """5 turns a minute per visitor (the 6th is busy; a minute later it is allowed
    again), one open stream per visitor, at most 2 agent runs for everyone together."""
    clock = [1000.0]
    monkeypatch.setattr("higgs_agent.web.guard.time.monotonic", lambda: clock[0])
    limits = Limits()
    for _ in range(5):
        assert limits.admit("1.1.1.1") is None
        limits.release("1.1.1.1")
    assert limits.admit("1.1.1.1") == "busy"  # the 6th turn in one minute
    clock[0] += 61
    assert limits.admit("1.1.1.1") is None  # the minute has passed
    assert limits.admit("1.1.1.1") == "busy"  # its first stream is still open
    assert limits.admit("2.2.2.2") is None  # a second visitor: 2 runs at once
    assert limits.admit("3.3.3.3") == "busy"  # a third: over MAX_AGENT_RUNS
    limits.release("1.1.1.1")
    assert limits.admit("3.3.3.3") is None


def test_visitor_ip_is_the_proxys_last_forwarded_entry():
    """Behind Render's proxy: the last X-Forwarded-For entry (the one the proxy added;
    earlier ones are client-supplied and could be forged); locally, the socket's peer."""

    class Fake:
        """A request with just headers and a peer."""

        def __init__(self, forwarded, peer="10.0.0.1"):
            self.headers = {"x-forwarded-for": forwarded} if forwarded else {}
            self.client = type("Peer", (), {"host": peer})()

    assert client_ip(Fake("6.6.6.6, 203.0.113.7")) == "203.0.113.7"
    assert client_ip(Fake("203.0.113.7")) == "203.0.113.7"
    assert client_ip(Fake(None)) == "10.0.0.1"


def test_over_the_limit_a_chat_turn_gets_a_friendly_busy_event(shop):  # noqa: F811
    """A visitor over the rate limit gets a "busy" event and "done", not an error; each
    visitor (X-Forwarded-For) has their own limit."""
    c = app_client(shop, limits=Limits(turns_per_minute=1))
    ask = lambda ip: dict(events(c.get(
        "/api/chat", params={"thread": "t1", "message": "RTX 5060"},
        headers={"x-forwarded-for": ip}).text))  # fmt: skip
    assert "busy" not in ask("198.51.100.1")  # the first turn runs
    second = ask("198.51.100.1")
    assert second == {"busy": {"code": "busy", "max": MAX_INPUT_CHARS}, "done": {}}
    assert "busy" not in ask("198.51.100.2")  # another visitor isn't affected


# ===== 2. Guest sessions =====
def test_each_browser_sees_only_its_own_history_and_conversations(shop):  # noqa: F811
    """Guest mode: a browser gets an HttpOnly session cookie; another browser can't list,
    read or delete its conversations or history."""
    alice, bob = app_client(shop), app_client(shop)
    events(alice.get("/api/chat", params={"thread": "t-alice", "message": "RTX 5060"}).text)
    cookie = alice.cookies.get("higgs_session")
    assert cookie and len(cookie) == 32
    alice.get("/api/search", params={"q": "RTX 5060", "record": "true"})
    assert [c["thread"] for c in alice.get("/api/conversations").json()["items"]] == ["t-alice"]
    assert len(alice.get("/api/history").json()["items"]) == 2
    bob.get("/api/meta")  # bob gets a session of his own
    assert bob.cookies.get("higgs_session") != cookie
    assert bob.get("/api/conversations").json()["items"] == []
    assert bob.get("/api/history").json()["items"] == []
    assert bob.get("/api/conversations/t-alice").json()["turns"] == []
    assert bob.delete("/api/conversations/t-alice").json() == {"deleted": 0}
    assert bob.delete("/api/history").json() == {"deleted": 0}
    assert len(history.recent(shop)) == 2  # nothing of alice's was deleted


def test_session_cookie_flags():
    """The cookie is HttpOnly and SameSite=Lax, and Secure behind an https proxy."""
    from fastapi import FastAPI

    from higgs_agent.web.guard import GuestSession

    app = FastAPI()
    app.add_middleware(GuestSession)

    @app.get("/")
    def home() -> dict:
        """An empty page: only the cookie matters here."""
        return {}

    response = TestClient(app).get("/", headers={"x-forwarded-proto": "https"})
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Secure" in cookie


# ===== 3. Input cap =====
def test_inputs_over_200_characters_are_refused_kindly(shop):  # noqa: F811
    """Over MAX_INPUT_CHARS: the search answers 400 with a code the page shows; a chat
    turn (message or exact request) gets a "too_long" event, and no agent runs; a
    thread id over 64 characters too."""
    calls = []
    c = app_client(shop, llm=calls.append)  # the model factory must not be called
    long = "x" * (MAX_INPUT_CHARS + 1)
    response = c.get("/api/search", params={"q": long})
    assert response.status_code == 400 and response.json()["error"] == "too_long"
    for params in ({"thread": "t", "message": long}, {"thread": "t", "message": "a", "request": long},
                   {"thread": "x" * 65, "message": "RTX"}):  # fmt: skip
        assert (
            dict(events(c.get("/api/chat", params=params).text))["too_long"]["code"] == "too_long"
        )
    assert dict(events(c.get("/api/stream", params={"q": long}).text))["too_long"]
    assert calls == [] and history.recent(shop) == []


# ===== 4 and 6. Approved stores only, every redirect checked =====
def test_redirects_are_rechecked_against_the_approved_hosts():
    """With allowed_hosts, a page that redirects to another site is refused before any
    request goes there; a redirect within the approved store is followed; a URL off the
    list is never requested at all."""
    session = FakeSession({
        "https://pcshop.ge/robots.txt": make_response("https://pcshop.ge/robots.txt", 404),
        "https://pcshop.ge/a": make_response("https://pcshop.ge/a", 302, "",
                                             {"location": "https://evil.example/steal"}),
        "https://pcshop.ge/b": make_response("https://pcshop.ge/b", 301, "", {"location": "/c"}),
        "https://pcshop.ge/c": "<html>product</html>",
    })  # fmt: skip
    client = PoliteClient(delay_s=0, session=session,
                          allowed_hosts=lambda h: db.host_approved(h, {"pcshop.ge"}))  # fmt: skip
    with pytest.raises(HostNotAllowed):
        client.fetch("https://pcshop.ge/a", use_cache=False)
    page = client.fetch("https://pcshop.ge/b", use_cache=False)
    assert page.url == "https://pcshop.ge/c" and "product" in page.text
    with pytest.raises(HostNotAllowed):
        client.fetch("http://169.254.169.254/latest/meta-data", use_cache=False)
    assert not any("evil" in u or "169.254" in u for u in session.calls)
    assert isinstance(HostNotAllowed("x"), requests.RequestException)  # callers skip it


def test_approved_domains_are_enabled_stores_and_scout_approvals(catalog):
    """Approved = enabled stores in stores.yaml + Scout's approved stores, minus stores a
    scrape marked blocked; subdomains count, look-alikes don't."""
    catalog.execute("CREATE TABLE stores (domain TEXT, status TEXT)")
    catalog.execute("INSERT INTO stores VALUES ('newshop.ge', 'approved'), ('bad.ge', 'rejected')")
    domains = db.approved_domains(catalog)
    assert {"pcshop.ge", "newshop.ge"} <= domains and "bad.ge" not in domains
    assert db.host_approved("www.pcshop.ge", domains)
    assert not db.host_approved("evilpcshop.ge", domains)
    assert not db.host_approved("pcshop.ge.evil.com", domains)


# ===== 5. Bounded conversation memory =====
def test_agent_memory_keeps_200_threads_and_drops_idle_ones(monkeypatch):
    """touch_thread: past MAX_THREADS the least recently used thread is dropped, and a
    thread idle for an hour is dropped; MemorySaver forgets them (delete_thread)."""
    deleted = []
    monkeypatch.setattr(graph, "_LAST_USED", {})
    monkeypatch.setattr(graph.MEMORY, "delete_thread", deleted.append)
    for i in range(graph.MAX_THREADS):
        graph.touch_thread(f"t{i}", now=float(i))
    assert graph.touch_thread("new", now=500.0) == ["t0"]  # the oldest beyond 200
    assert len(graph._LAST_USED) == graph.MAX_THREADS
    later = 500.0 + graph.THREAD_IDLE_S + 1
    dropped = graph.touch_thread("new", now=later)
    assert len(dropped) == graph.MAX_THREADS - 1 and graph._LAST_USED == {"new": later}
    assert "t0" in deleted and "t199" in deleted


def test_the_page_namespaces_threads_by_session(shop, monkeypatch):  # noqa: F811
    """The agent's memory key is the session plus the page's thread id, so another
    browser using the same thread id doesn't continue someone else's conversation."""
    seen = []
    real = graph.touch_thread
    monkeypatch.setattr(graph, "touch_thread", lambda t, now=None: seen.append(t) or real(t, now))
    alice, bob = app_client(shop), app_client(shop)
    for c in (alice, bob):
        events(c.get("/api/chat", params={"thread": "same", "message": "RTX 5060"}).text)
    assert len(set(seen)) == 2 and all(t.endswith("-same") for t in seen)


# ===== 7. Generic error codes =====
def test_errors_reach_the_browser_as_codes_only(shop):  # noqa: F811
    """The model's failure becomes a code pick with fallback code "model_error" (details
    in the log only); a failed tool's error text and a fallback's reason never reach the
    page."""
    c = app_client(shop, llm=FailingChat())
    body = c.get("/api/chat", params={"thread": "t", "message": "RTX 5060"}).text
    stream = dict(events(body))
    assert stream["fallback"] == {"code": "model_error"} and stream["ai_done"]["pick"]
    assert "refused" not in body  # the ConnectionError's text
    failed = {"type": "tool_done", "n": 1, "name": "check_price", "by": "model",
              "status": "failed", "seconds": 1.0, "found": [],
              "detail": {"n": 1, "store": "pcshop.ge", "error": "HTTPSConnectionPool(host=10.0.0.5)"}}  # fmt: skip
    ((_, data),) = agent_events(failed)
    assert data["detail"] == {"n": 1, "store": "pcshop.ge"}
    ((_, data),) = agent_events({"type": "fallback", "reason": "the model loop passed 45 s"})
    assert data == {"code": "time_limit"}
    ((_, data),) = agent_events({"type": "fallback", "reason": "invalid tool call: <secret>"})
    assert data == {"code": "model_error"}


# ===== 8. Store suggestions per day =====
def test_store_suggestions_have_a_daily_cap(shop):  # noqa: F811
    """After the day's suggestions the form says "limit"; nothing more is queued."""
    c = app_client(shop, suggestions_per_day=2)
    for name in ("one.ge", "two.ge"):
        assert c.post("/api/suggest-store", json={"domain": name}).json()["status"] == "checking"
    assert c.post("/api/suggest-store", json={"domain": "three.ge"}).json() == {"status": "limit"}
    assert len(db.load_candidates(shop)) == 2


# ===== Provider time limits =====
def test_the_agent_loop_limit_depends_on_the_provider():
    """Locally (qwen3:8b on the CPU) the loop gets 60 s; hosted (Gemini) 45 s; Gemini's
    own call limits are checked in test_hosting.py (1 retry, 15 s)."""
    code = "from higgs_agent.agent.graph import LOOP_TIMEOUT_S as s; print(s)"
    run = lambda env: subprocess.run([sys.executable, "-c", code], check=True, capture_output=True,
                                     text=True, env=env, timeout=60).stdout.strip()  # fmt: skip
    base = {k: v for k, v in os.environ.items() if k != "LLM_PROVIDER"}
    assert run(base) == "60"
    assert run({**base, "LLM_PROVIDER": "google_genai"}) == "45"


def test_behind_cloudflare_the_visitor_is_cf_connecting_ip_only_from_cloudflare():
    """Cloudflare in front of Render: the proxy's last X-Forwarded-For entry is a
    Cloudflare server (shared by many visitors), so the visitor is CF-Connecting-IP; but
    only when that server is in Cloudflare's ranges, or anyone calling Render directly
    could make up an address for a fresh rate limit."""

    class Fake:
        """A request with headers and a peer."""

        def __init__(self, headers):
            self.headers = headers
            self.client = type("Peer", (), {"host": "10.0.0.1"})()

    via_cf = {"x-forwarded-for": "203.0.113.7, 172.70.1.2", "cf-connecting-ip": "203.0.113.7"}
    assert client_ip(Fake(via_cf)) == "203.0.113.7"
    forged = {"x-forwarded-for": "198.51.100.9", "cf-connecting-ip": "1.2.3.4"}
    assert client_ip(Fake(forged)) == "198.51.100.9"  # not from Cloudflare: header ignored
    v6 = {"x-forwarded-for": "2606:4700::1", "cf-connecting-ip": "2001:db8::5"}
    assert client_ip(Fake(v6)) == "2001:db8::5"


def test_cache_headers_for_cloudflare(shop):  # noqa: F811
    """Fonts are kept a year; the page and its script are revalidated on every visit
    (a deploy shows at once); API answers are never stored."""
    c = app_client(shop)
    assert c.get("/").headers["cache-control"] == "no-cache"
    assert c.get("/static/app.js").headers["cache-control"] == "no-cache"
    font = c.get("/static/fonts/inter-latin.woff2").headers["cache-control"]
    assert "immutable" in font
    assert c.get("/api/meta").headers["cache-control"] == "no-store"
    stream = c.get("/api/chat", params={"thread": "t", "message": "RTX 5060"})
    assert stream.headers["cache-control"] == "no-store" and "event: done" in stream.text
