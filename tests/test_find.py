"""Tests for find.py and the `higgs find` command: catalog first, web fallback, table, --ai."""

import pytest
from langchain_core.messages import AIMessage
from test_keyword import product
from typer.testing import CliRunner

from higgs_agent import cli
from higgs_agent.catalog import db
from higgs_agent.find import WEB_UNAVAILABLE, ai_messages, ai_recommendation, find, format_table
from higgs_agent.search.web import WebSearchUnavailable


@pytest.fixture
def shop(catalog):
    """A catalog with two RTX cards and nothing about ESP32."""
    db.upsert(
        catalog,
        [
            product("MSI GeForce RTX 4060 Ventus 2X 8GB", 1099.0, store="pcshop.ge"),
            product("MSI GeForce RTX 3050 6GB", 849.0, store="pcshop.ge"),
        ],
    )
    return catalog


def web_returning(products):
    """A stand-in for search_web that records its calls."""
    calls = []

    def search(query, conn=None):
        """Record the query and return the canned products."""
        calls.append(query)
        return products

    search.calls = calls
    return search


def web_failing(query, conn=None):
    """A stand-in for search_web when the search engines give nothing."""
    raise WebSearchUnavailable("search failed: No results found.")


def test_catalog_match_never_searches_the_web(shop):
    """Good catalog matches are answered locally: no web request at all."""
    web = web_returning([])
    result = find(shop, "RTX 4060", web_search=web)
    assert [p.name for p in result.products] == ["MSI GeForce RTX 4060 Ventus 2X 8GB"]
    assert web.calls == []


def test_no_catalog_match_falls_back_to_the_web_with_the_budget_applied(shop):
    """The web query leaves out the budget phrase; over-budget web products are dropped."""
    cheap = product("ESP32 DevKit", 25.0, store="edisonstore.ge", source="web")
    pricey = product("ESP32 kit deluxe", 90.0, store="edisonstore.ge", source="web")
    web = web_returning([cheap, pricey])
    result = find(shop, "ESP32 board under 30 GEL", web_search=web)
    assert web.calls == ["ESP32 board"]
    assert [p.name for p in result.products] == ["ESP32 DevKit"]
    assert result.web_status == ""


def test_web_failure_says_unavailable_and_shows_closest_catalog_items(shop):
    """When the web gives nothing, the user is told, and the nearest catalog items remain."""
    result = find(shop, "MSI RTX 4060 Gaming", web_search=web_failing)
    assert result.web_status.startswith(WEB_UNAVAILABLE)
    assert [p.name for p in result.products] == ["MSI GeForce RTX 4060 Ventus 2X 8GB"]
    assert result.heading.startswith("No good match; closest catalog products")


def test_nothing_anywhere_is_said_plainly(shop):
    """No catalog match, no web result, no near miss: an empty table and a clear heading."""
    result = find(shop, "Arduino Uno", web_search=web_failing)
    assert result.products == [] and result.heading == "Nothing found in the catalog"


def test_table_columns_and_unknown_values():
    """Columns in the requested order; an unknown price or stock shows '?', never a guess."""
    rows = [
        product("MSI GeForce RTX 4060", 1099.0, store="pcshop.ge", in_stock=True),
        product("ESP32 DevKit", None, store="edisonstore.ge", source="web"),
    ]
    lines = format_table(rows).splitlines()
    assert lines[0].split() == ["Name", "Price", "(GEL)", "Store", "In", "stock", "URL", "Source"]
    assert "1,099.00" in lines[2] and "catalog" in lines[2] and "yes" in lines[2]
    assert lines[3].split()[2:4] == ["?", "edisonstore.ge"] and lines[3].endswith("web")


class StubChat:
    """A chat model stand-in: returns a canned answer and keeps the prompt it was given."""

    def __init__(self, answer: str):
        """answer: the text the 'model' replies with."""
        self.answer, self.prompts = answer, []

    def invoke(self, messages):
        """Record the messages and reply like a LangChain chat model."""
        self.prompts.append(messages)
        return AIMessage(content=self.answer)


def test_ai_recommendation_sees_only_the_table_products():
    """One call; the prompt lists exactly the shown products; any <think> block is removed."""
    chat = StubChat("<think>hmm</think>Take the MSI RTX 4060 at 1099 GEL.")
    shown = [product("MSI GeForce RTX 4060", 1099.0, store="pcshop.ge")]
    text = ai_recommendation("RTX 4060", shown, llm=chat)
    assert text == "Take the MSI RTX 4060 at 1099 GEL."
    assert len(chat.prompts) == 1
    prompt = chat.prompts[0][1].content
    assert "1. MSI GeForce RTX 4060 | 1099 GEL | pcshop.ge" in prompt and "2." not in prompt


def test_ai_prompt_is_compact():
    """Prompt time on a laptop CPU grows with its size: at most 5 products, no URLs, store
    ids removed; only the markers that matter for the pick ("web", "out of stock")."""
    shown = [product(f"Kingston SSD {i} (4814)L", 100.0 + i, store="pcshop.ge") for i in range(8)]
    shown[1].source, shown[2].in_stock = "web", False
    human = ai_messages("SSD", shown)[1].content
    assert "5. Kingston SSD 4 | 104 GEL | pcshop.ge" in human and "6." not in human
    assert "2. Kingston SSD 1 | 101 GEL | pcshop.ge | web" in human
    assert "3. Kingston SSD 2 | 102 GEL | pcshop.ge | out of stock" in human
    assert "http" not in human and "(4814)" not in human


def test_ai_recommendation_failure_is_a_message_not_a_crash():
    """Ollama not running / model not pulled: `find` still prints its table."""

    class Broken:
        """A chat model whose every call fails."""

        def invoke(self, messages):
            """Fail like an unreachable Ollama server."""
            raise ConnectionError("connection refused")

    assert ai_recommendation("x", [product("a", 1.0)], llm=Broken()).startswith(
        "AI recommendation unavailable"
    )


def test_cli_find_prints_heading_and_table(shop, monkeypatch):
    """`higgs find` end to end on the test catalog, with web search switched off."""
    monkeypatch.setattr(cli.db, "connect", lambda *a, **k: shop)
    out = CliRunner().invoke(cli.app, ["find", "RTX 4060", "--no-web"]).output
    assert "Catalog: 1 good match(es)" in out
    assert "MSI GeForce RTX 4060 Ventus 2X 8GB" in out and "pcshop.ge" in out


def test_over_budget_matches_are_reported_as_too_expensive(shop):
    """'RTX 4060 under 500 GEL': the card exists but costs more; say so instead of 'nothing'."""
    result = find(shop, "RTX 4060 under 500 GEL", web_search=web_failing)
    assert (
        result.heading
        == "Nothing under 500 GEL; the cheapest catalog matches cost from 1,099.00 GEL"
    )
    assert [p.name for p in result.products] == ["MSI GeForce RTX 4060 Ventus 2X 8GB"]


def test_ai_reply_language_follows_the_request():
    """English request -> 'Reply in English'; Georgian letters -> 'Reply in Georgian'."""
    shown = [product("MSI GeForce RTX 4060", 1099.0, store="pcshop.ge")]
    for request, language in [("RTX 4060", "English"), ("ვიდეო ბარათი RTX 4060", "Georgian")]:
        chat = StubChat("ok")
        ai_recommendation(request, shown, llm=chat)
        assert chat.prompts[0][0].content.endswith(f"Reply in {language}.")
