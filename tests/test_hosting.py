"""Tests for the hosted setup (Render: LLM_PROVIDER=google_genai, SEMANTIC_SEARCH=0, no
Ollama, no data/thumbs). No network and no model: Gemini is never called, the factory's
arguments are captured instead, and the environment is set per test."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_agent import gpus  # noqa: F401 - the GPU catalog fixture

from higgs_agent import config


def settings_with(env: dict[str, str]) -> dict:
    """config's settings in a fresh Python process with this environment (reloading
    config here would replace its classes for the other tests)."""
    import os

    clean = {k: v for k, v in os.environ.items()
             if k not in ("LLM_PROVIDER", "LLM_MODEL", "SEMANTIC_SEARCH", "HIGGS_DATA_DIR")}  # fmt: skip
    probe = (
        "import json; from higgs_agent import config as c; print(json.dumps({"
        "'provider': c.LLM_PROVIDER, 'model': c.LLM_MODEL, 'agent_local': c.AGENT_LOCAL, "
        "'semantic': c.SEMANTIC_SEARCH_ENABLED, 'data_in_repo': c.DATA_DIR == c.ROOT / 'data'}))"
    )
    out = subprocess.run([sys.executable, "-c", probe], check=True, env={**clean, **env},
                         capture_output=True, text=True, timeout=60)  # fmt: skip
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_the_provider_and_semantic_search_come_from_the_environment(tmp_path):
    """LLM_PROVIDER / LLM_MODEL / SEMANTIC_SEARCH / HIGGS_DATA_DIR come from the
    environment; unset, everything is as before (Claude for the scraper, the agent on
    Ollama, semantic search on, data/ in the repo)."""
    assert settings_with({}) == {
        "provider": "anthropic", "model": "claude-haiku-5-5", "agent_local": True,
        "semantic": True, "data_in_repo": True,
    }  # fmt: skip
    hosted = {"LLM_PROVIDER": "google_genai", "LLM_MODEL": "gemini-2.5-flash",
              "SEMANTIC_SEARCH": "0", "HIGGS_DATA_DIR": str(tmp_path)}  # fmt: skip
    assert settings_with(hosted) == {
        "provider": "google_genai", "model": "gemini-2.5-flash", "agent_local": False,
        "semantic": False, "data_in_repo": False,
    }  # fmt: skip


def test_gemini_gets_no_anthropic_parameters_and_an_output_cap(monkeypatch):
    """make_chat_model for google_genai: temperature 0, the output cap, thinking off for
    Flash, bounded retries and timeout; no Anthropic `effort`. Claude keeps its own."""
    calls = []
    monkeypatch.setattr(
        "langchain.chat_models.init_chat_model", lambda model, **kw: calls.append((model, kw))
    )
    monkeypatch.setattr(config, "LLM_PROVIDER", "google_genai")
    monkeypatch.setattr(config, "LLM_MODEL", "gemini-2.5-flash")
    # A fake key: the developer's real one (loaded from .env) must never reach test output.
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_API_KEY", "other-name")
    config.make_chat_model(max_tokens=150)
    model, kwargs = calls[-1]
    assert model == "gemini-2.5-flash" and kwargs["model_provider"] == "google_genai"
    assert kwargs["max_output_tokens"] == 150 and kwargs["temperature"] == 0
    assert kwargs["thinking_budget"] == 0 and "effort" not in kwargs and "max_tokens" not in kwargs
    assert kwargs["google_api_key"] == "test-key"  # GOOGLE_API_KEY, never GEMINI_API_KEY
    # Provider-specific limits: Gemini gets 1 retry and a 15 s timeout per try.
    assert kwargs["max_retries"] == 1 and kwargs["timeout"] == 15
    monkeypatch.setattr(config, "LLM_PROVIDER", "anthropic")
    monkeypatch.setattr(config, "LLM_MODEL", "claude-haiku-5-5")
    config.make_chat_model()
    assert calls[-1][1]["effort"] == "low" and calls[-1][1]["max_tokens"] == config.LLM_MAX_TOKENS


def test_the_agent_model_follows_the_provider(monkeypatch):
    """Locally the agent uses Ollama (make_local_llm); hosted, make_chat_model with the
    agent's own cap, and the error message names the provider, not Ollama."""
    from higgs_agent import ai_pick

    monkeypatch.setattr(ai_pick, "make_local_llm", lambda num_predict: ("ollama", num_predict))
    monkeypatch.setattr(ai_pick, "make_chat_model", lambda max_tokens: ("cloud", max_tokens))
    monkeypatch.setattr(ai_pick, "AGENT_LOCAL", True)
    assert ai_pick.make_agent_llm(150) == ("ollama", 150)
    assert "Ollama" in ai_pick.ai_unavailable(ConnectionError("refused"))
    monkeypatch.setattr(ai_pick, "AGENT_LOCAL", False)
    assert ai_pick.make_agent_llm(150) == ("cloud", 150)
    message = ai_pick.ai_unavailable(RuntimeError("429 quota"))
    assert "Ollama" not in message and "API key" in message


@pytest.mark.parametrize("local", [True, False])
def test_the_last_turn_binds_ollamas_format_only_locally(monkeypatch, catalog, gpus, local):  # noqa: F811
    """After 3 tool calls the model must answer: locally with Ollama's `format` (the Pick
    schema) bound; hosted without it (Gemini rejects it), with tool_choice="none" so it
    can only answer. The same run as test_agent's forced-answer test."""
    from test_agent import ScriptedChat, answer_json, run, tool_call, toolbox

    from higgs_agent.agent import graph

    monkeypatch.setattr(graph, "AGENT_LOCAL", local)
    chat = ScriptedChat(
        tool_call("search_catalog", query="RTX 5060"),
        tool_call("search_catalog", query="RTX 5060 8GB"),
        tool_call("search_catalog", query="GeForce RTX 5060"),
        answer_json(1),
    )
    choices = []
    original = chat.bind_tools

    def bind_tools(tools, **kwargs):
        """Record the tool_choice each call is bound with."""
        choices.append(kwargs.get("tool_choice"))
        return original(tools)

    chat.bind_tools = bind_tools
    run("RTX 5060", chat, toolbox(catalog))
    last_call = chat.calls[3][1]  # the 4th model call: no tool calls left
    if local:
        assert "format" in last_call and choices[3] is None
    else:
        assert "format" not in last_call and choices[3] == "none"


def test_a_reply_made_of_parts_still_parses():
    """Gemini may send its reply as a list of content parts; the JSON pick is found."""
    from higgs_agent.agent.graph import parse_pick

    parts = [
        {"type": "text", "text": '```json\n{"product": 2, '},
        {"type": "text", "text": '"reason": "cheapest"}\n```'},
    ]
    pick = parse_pick(parts)
    assert pick is not None and (pick.product, pick.reason) == (2, "cheapest")


def test_pictures_fall_back_to_the_stores_image_without_thumbnails(tmp_path, monkeypatch):
    """With a thumbnail on disk: the local thumbnails (as on the laptop). Without (Render):
    the store's own image URL. No image: None, the category icon."""
    from higgs_agent.catalog.images import thumb_url
    from higgs_agent.web import app

    monkeypatch.setattr(app, "THUMBS_DIR", tmp_path)
    url = "https://shop.ge/img/gpu.jpg"
    assert app.picture(url) == {"small": url, "large": url}
    small = tmp_path / thumb_url(url, 160).removeprefix("/thumbs/")
    small.parent.mkdir(parents=True)
    small.write_bytes(b"webp")
    assert app.picture(url) == {"small": thumb_url(url, 160), "large": thumb_url(url, 320)}
    assert app.picture(None) is None and app.picture("/relative.jpg") is None


def test_a_rate_limited_web_search_is_unavailable_not_an_error():
    """DuckDuckGo rate-limits datacenter IPs (ddgs RatelimitException): the web search
    reports itself unavailable, which the agent and the page handle."""
    from ddgs.exceptions import RatelimitException

    from higgs_agent.search.web import WebSearchUnavailable, search_web

    def limited(query, timeout):
        raise RatelimitException("202 Ratelimit")

    with pytest.raises(WebSearchUnavailable, match="search failed"):
        search_web("RTX 5060", search=limited)


def test_hosted_search_imports_neither_chromadb_nor_ollama(tmp_path):
    """SEMANTIC_SEARCH=0 with a hosted provider: building the app the way the start
    command does and running a search imports neither chromadb nor langchain_ollama
    (memory on Render). A separate Python process, so this test's imports don't count."""
    probe = (
        "import json, sys\n"
        "from fastapi.testclient import TestClient\n"
        "from higgs_agent.catalog import db\n"
        "from higgs_agent.web.app import create_app\n"
        "conn = db.connect(':memory:')\n"
        "client = TestClient(create_app(connect=lambda: conn))\n"
        "status = [client.get(u).status_code for u in ('/', '/api/meta', '/api/search?q=RTX%205060')]\n"
        "print(json.dumps({'status': status, 'chromadb': 'chromadb' in sys.modules,\n"
        "                  'ollama': 'langchain_ollama' in sys.modules,\n"
        "                  'local': client.get('/api/meta').json()['local']}))\n"
    )
    env = {
        **__import__("os").environ, "LLM_PROVIDER": "google_genai", "LLM_MODEL": "gemini-2.5-flash",
        "SEMANTIC_SEARCH": "0", "HIGGS_DATA_DIR": str(tmp_path), "OLLAMA_HOST": "http://127.0.0.1:1",
    }  # fmt: skip
    out = subprocess.run(
        [sys.executable, "-c", probe],
        check=True,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert result == {"status": [200, 200, 200], "chromadb": False, "ollama": False, "local": False}


def test_the_seed_is_a_clean_compressed_snapshot(tmp_path):
    """export_seed: the products as they are (WAL included), the search history and the
    LLM cache emptied in the copy only, gzipped; over the size limit nothing is written."""
    import gzip

    from test_keyword import product

    from higgs_agent.catalog import db
    from higgs_agent.seed import export_seed
    from higgs_agent.web import history

    live_path = tmp_path / "catalog.db"
    live = db.connect(live_path)  # WAL mode, like data/catalog.db
    db.upsert(live, [product("MSI RTX 5060", 1599.0), product("HDMI cable", 12.0)])
    history.add(live, "my private search", "q=x")
    db.cache_put(live, "k", "{}")
    out = tmp_path / "seed" / "catalog.db.gz"
    report = export_seed(live_path, out)
    assert report.products == 2 and out.exists() and report.archive_mb < 1
    unpacked = tmp_path / "unpacked.db"
    unpacked.write_bytes(gzip.decompress(out.read_bytes()))
    copy = db.connect(unpacked)
    assert copy.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 2
    assert copy.execute("SELECT COUNT(*) FROM search_history").fetchone()[0] == 0
    assert copy.execute("SELECT COUNT(*) FROM llm_cache").fetchone()[0] == 0
    assert live.execute("SELECT COUNT(*) FROM search_history").fetchone()[0] == 1  # untouched
    with pytest.raises(ValueError, match="over"):
        export_seed(live_path, tmp_path / "too-big.db.gz", max_mb=0.000001)
    assert not (tmp_path / "too-big.db.gz").exists()


def test_when_the_model_fails_code_picks_a_real_match(monkeypatch, catalog, gpus):  # noqa: F811
    """The model loop stops (here: a call that times out) and the fallback's model call
    fails as well (a hosted model answering 503): code picks the best-ranked real match
    instead of saying that nothing fits."""
    from test_agent import ScriptedChat, answer_of, run, toolbox

    from higgs_agent.agent import graph

    async def busy(*args, **kwargs):
        return None  # structured_pick_async's answer when its model call failed

    monkeypatch.setattr(graph, "structured_pick_async", busy)
    chat = ScriptedChat(delay=5)  # slower than the time limit below: the loop stops
    events = run("RTX 5060", chat, toolbox(catalog), time_limit=0.2)
    answer = answer_of(events)
    assert any(e["type"] == "fallback" for e in events)
    assert answer.product is not None and answer.reason != "none_fits"
    assert "RTX 5060" in answer.text


def test_an_installed_copy_finds_the_repo_from_the_current_folder(tmp_path):
    """A plain `pip install .` (Render, 2026-11-26) puts the code in site-packages, where
    "two folders up" isn't the repo: the server then opened an empty catalog ("0 found").
    Started in the repo folder, an installed copy finds config/ and data/ there."""
    site = tmp_path / "lib" / "python3" / "site-packages"
    shutil.copytree(Path(config.__file__).parent, site / "higgs_agent")
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import higgs_agent.config as c; "
        "print(c.ROOT); print(c.STORES_FILE.exists())"
    )
    env = {k: v for k, v in os.environ.items() if k not in ("HIGGS_ROOT", "HIGGS_DATA_DIR")}
    run = subprocess.run([sys.executable, "-c", code, str(site)], cwd=config.ROOT, env=env,
                         check=True, capture_output=True, text=True, timeout=60)  # fmt: skip
    root, found = run.stdout.split()
    assert Path(root) == config.ROOT and found == "True"
