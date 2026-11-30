"""Shared test helpers: an offline HTTP session and a stub LLM.

The default test run never touches the network or a paid API (project rule):
  - FakeSession stands in for requests.Session: it answers from a dict of canned
    responses, so the real PoliteClient, discovery and pipeline code run unchanged.
  - StubLLM stands in for a LangChain chat model: with_structured_output() returns
    canned Pydantic objects and records every call.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
import requests
from requests.structures import CaseInsensitiveDict

from higgs_agent.catalog import db
from higgs_agent.scrapers import http


def make_response(url: str, status: int = 200, body: str | bytes = "", headers: dict | None = None):
    """A real requests.Response with canned content (so raise_for_status() etc. behave)."""
    resp = requests.Response()
    resp.status_code = status
    resp._content = body if isinstance(body, bytes) else body.encode("utf-8")
    resp.headers = CaseInsensitiveDict(headers or {"content-type": "text/html; charset=utf-8"})
    resp.url = url
    resp.reason = "OK" if status < 400 else "Error"
    return resp


class FakeSession:
    """requests.Session replacement answering from `routes`.

    A route value can be a body string (HTTP 200), a Response, an Exception to raise, or a
    list of those (one per call, for retry tests). Unknown URLs get a 404. Every requested
    URL is appended to `calls`.
    """

    def __init__(self, routes: dict[str, Any]):
        """routes: URL -> body string, Response, Exception, or a list of those."""
        self.routes = dict(routes)
        self.headers: dict[str, str] = {}
        self.calls: list[str] = []

    def get(self, url: str, timeout: float | None = None, allow_redirects: bool = True):
        """Answer like requests.Session.get, from the routes table. Redirects are canned
        3xx responses; allow_redirects is accepted (PoliteClient with allowed_hosts sends
        False and follows them itself), not acted on."""
        self.calls.append(url)
        answer = self.routes.get(url, make_response(url, 404))
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, str):
            return make_response(url, 200, answer)
        return answer


@pytest.fixture(autouse=True)
def no_vector_index(monkeypatch):
    """Searches in tests never open data/chroma or call Ollama: no meaning-based list
    unless a test passes its own fake index."""
    from higgs_agent.search import hybrid

    monkeypatch.setattr(hybrid, "_DEFAULT_INDEX", [None])


@pytest.fixture(autouse=True)
def no_store_checks(monkeypatch):
    """A suggested store is checked in the background (web/suggest.py) with real DNS
    and page fetches; in tests every check fails at once, without the network."""
    from higgs_agent.scrapers.onboarding import Vetting
    from higgs_agent.web import suggest

    monkeypatch.setattr(suggest, "check", lambda domain: Vetting(False, "not checked in tests"))


@pytest.fixture(autouse=True)
def fresh_live_cache():
    """The live price check's cache (agent/live.py, 15 minutes) is per test: a failed
    check cached by one test must not become another test's answer."""
    from higgs_agent.agent import live

    live._cache.clear()
    yield
    live._cache.clear()


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    """Rate limits and retry backoff sleep for seconds; tests skip the waiting."""
    monkeypatch.setattr(http.time, "sleep", lambda _seconds: None)


@pytest.fixture
def catalog():
    """A fresh in-memory catalog database."""
    conn = db.connect(":memory:")
    yield conn
    conn.close()


def fake_client(routes: dict[str, Any]) -> http.PoliteClient:
    """A PoliteClient (no delay, no cache) whose network is a FakeSession."""
    return http.PoliteClient(delay_s=0, cache_dir=None, session=FakeSession(routes))


class _StructuredStub:
    """What StubLLM.with_structured_output() returns: invoke() gives the next canned answer."""

    def __init__(self, parent: StubLLM, schema: type):
        """Remember the stub (for its answers and call log) and the requested schema."""
        self.parent, self.schema = parent, schema

    def invoke(self, messages: Any) -> Any:
        """Record the call and return the canned answer for this schema."""
        self.parent.calls.append((self.schema.__name__, messages))
        answer = self.parent.answers[self.schema.__name__]
        return answer(messages) if callable(answer) else answer


class StubLLM:
    """Minimal stand-in for a LangChain chat model.

    answers: {schema class name: canned object, or a function(messages) -> object}.
    calls: (schema name, messages) for every invoke; kwargs: with_structured_output options.
    """

    def __init__(self, answers: dict[str, Any | Callable[[Any], Any]]):
        """answers: schema class name -> canned object or function(messages) -> object."""
        self.answers = answers
        self.calls: list[tuple[str, Any]] = []
        self.kwargs: list[dict[str, Any]] = []

    def with_structured_output(self, schema: type, **kwargs: Any) -> _StructuredStub:
        """Like the LangChain method: return an object whose invoke() gives `schema` objects."""
        self.kwargs.append(kwargs)
        return _StructuredStub(self, schema)
