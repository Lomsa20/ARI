"""Tests for ai_pick.py: the structured AI pick, its fact checks and templates, and the
free-text fallback. Stub models only: no Ollama."""

import asyncio

import pytest
from langchain_core.messages import AIMessage
from test_keyword import product

from higgs_agent.ai_pick import (
    Pick,
    ai_messages,
    ai_recommendation,
    structured_pick,
    structured_pick_async,
)
from higgs_agent.catalog.normalize import normalize_part_number


class StubChat:
    """A chat model without structured output: every pick falls back to free text."""

    def __init__(self, answer: str):
        """answer: the text the 'model' replies with."""
        self.answer, self.prompts = answer, []

    def invoke(self, messages):
        """Record the messages and reply like a LangChain chat model."""
        self.prompts.append(messages)
        return AIMessage(content=self.answer)


class PickingChat(StubChat):
    """A chat model whose structured output returns a canned Pick (or raises)."""

    def __init__(self, pick, answer: str = "free text"):
        """pick: the Pick to return, or an exception to raise; answer: the free-text reply."""
        super().__init__(answer)
        self.pick, self.structured_prompts = pick, []

    def with_structured_output(self, schema, method=None):
        """Like LangChain: an object whose invoke()/ainvoke() return `schema` objects."""
        assert schema is Pick and method == "json_schema"
        chat = self

        class Runner:
            """The structured runnable."""

            def invoke(self, messages):
                """Record the prompt; return or raise the canned pick."""
                chat.structured_prompts.append(messages)
                if isinstance(chat.pick, Exception):
                    raise chat.pick
                return chat.pick

            async def ainvoke(self, messages):
                """Async version (the web server's event stream)."""
                return self.invoke(messages)

        return Runner()


@pytest.fixture
def gpus():
    """Three in-stock cards and one out of stock, as the AI sees them."""
    return [
        product("MSI GeForce RTX 5060 Ventus (5980)", 1599.0, store="pcshop.ge"),
        product("ASUS Dual GeForce RTX 5060", 1649.0, store="comphouse.ge"),
        product("Gigabyte RTX 5060 Eagle", 1549.0, store="gamers.ge"),
        product("Zotac RTX 5060 Twin Edge", 1499.0, store="zoommer.ge", in_stock=False),
    ]


# ===== Structured pick =====
def test_structured_pick_becomes_a_template_sentence(gpus):
    """The model returns only {product, reason}; code writes the sentence with the
    catalog's name (store id removed), price and store, starting with the [n] link."""
    chat = PickingChat(Pick(product=1, reason="best_match"))
    text = ai_recommendation("RTX 5060", gpus, llm=chat)
    assert text == (
        "[1] MSI GeForce RTX 5060 Ventus is the best match for your request: "
        "1,599.00 ₾ at pcshop.ge."
    )
    assert chat.prompts == []  # no free-text call was needed


def test_georgian_request_gets_the_georgian_template(gpus):
    """The template language follows the request, whatever the model's own language."""
    result = structured_pick(PickingChat(Pick(product=3, reason="cheapest")), "ვიდეო ბარათი", gpus)
    assert result.text.startswith("[3] Gigabyte RTX 5060 Eagle ყველაზე იაფი შესაფერისი ვარიანტია")
    assert result.structured and result.index == 2


@pytest.mark.parametrize(
    ("pick", "counts", "expected"),
    [
        (Pick(product=3, reason="cheapest"), None, "cheapest"),  # 1549 is the lowest in stock
        (Pick(product=1, reason="cheapest"), None, "cheapest"),  # 1599 isn't: switched
        (Pick(product=1, reason="only_in_stock"), None, "best_match"),  # three are in stock
        (Pick(product=2, reason="most_stores"), [1, 3, 2, 1], "most_stores"),
        (Pick(product=1, reason="most_stores"), [1, 3, 2, 1], "best_match"),
        (Pick(product=1, reason="exact_part"), None, "best_match"),  # no part number asked
    ],
)
def test_claims_are_checked_against_the_facts(gpus, pick, counts, expected):
    """A reason the facts don't support becomes best_match: the model chooses, but it
    can't make the page state something false ("the cheapest" when it isn't)."""
    result = structured_pick(PickingChat(pick), "RTX 5060", gpus, counts)
    assert result.reason == expected


def test_only_in_stock_needs_the_others_known_out_of_stock(gpus):
    """ "The only one in stock" holds when every other product is known to be out of stock;
    unknown stock doesn't count as out (the agent's live check marks one product in stock
    while the others are still unknown)."""
    gpus[0].in_stock = True
    pick = PickingChat(Pick(product=1, reason="only_in_stock"))
    assert structured_pick(pick, "RTX 5060", gpus).reason == "best_match"  # 2 and 3 unknown
    gpus[1].in_stock = gpus[2].in_stock = False
    assert structured_pick(pick, "RTX 5060", gpus).reason == "only_in_stock"


def test_cheapest_switches_to_the_real_cheapest(gpus):
    """The model says "cheapest" but names the 1,599 card: code switches to the real lowest
    in-stock price (1,549; the 1,499 card is out of stock), and the sentence names it."""
    result = structured_pick(PickingChat(Pick(product=1, reason="cheapest")), "RTX 5060", gpus)
    assert result.index == 2 and result.reason == "cheapest"
    assert result.text.startswith("[3] Gigabyte RTX 5060 Eagle is the cheapest fitting option")


def test_cheapest_without_known_prices_stays_the_models_pick(gpus):
    """No in-stock product has a price: nothing to compare, so the model's product stays,
    described as the best match rather than the cheapest."""
    for p in gpus:
        p.price_gel = None
    result = structured_pick(PickingChat(Pick(product=2, reason="cheapest")), "RTX 5060", gpus)
    assert (result.index, result.reason) == (1, "best_match")


def test_exact_part_claim_holds_when_the_code_matches():
    """'BC547 transistor': the product with that part number may be called the exact part."""
    item = product("Transistor BC547 B", 0.3, ("BC547",), store="dac.ge")
    item.part_numbers_normalized = [normalize_part_number("BC547")]
    result = structured_pick(
        PickingChat(Pick(product=1, reason="exact_part")), "BC547 transistor", [item]
    )
    assert result.reason == "exact_part" and "exact part you asked for" in result.text


def test_none_fits_and_web_products(gpus):
    """'none_fits' gives the 'try other words' sentence; a web product is flagged unverified."""
    none = structured_pick(PickingChat(Pick(product=0, reason="none_fits")), "RTX 5060", gpus)
    assert none.index is None and none.text.startswith("None of these products fits")
    gpus[0].source = "web"
    web = structured_pick(PickingChat(Pick(product=1, reason="best_match")), "RTX 5060", gpus)
    assert web.text.endswith("It comes from a web search and is not verified.")


@pytest.mark.parametrize(
    "bad",
    [
        Pick(product=9, reason="best_match"),
        Pick(product=0, reason="cheapest"),
        ValueError("bad JSON"),
    ],
    ids=["number-not-in-list", "zero-without-none-fits", "unparseable"],
)
def test_unusable_structured_output_falls_back_to_free_text(gpus, bad):
    """A number outside the list, a contradictory answer or broken JSON: the free-text
    answer runs instead, so the user still gets a recommendation."""
    chat = PickingChat(bad, answer="Take [3], the cheapest.")
    assert ai_recommendation("RTX 5060", gpus, llm=chat) == "Take [3], the cheapest."
    assert len(chat.structured_prompts) == 1 and len(chat.prompts) == 1


def test_async_pick_and_compact_structured_prompt(gpus):
    """The web server's async path gives the same result; the prompt carries store counts
    (so 'most stores' can be chosen) and no reply-language instruction (code writes it)."""
    chat = PickingChat(Pick(product=2, reason="most_stores"))
    result = asyncio.run(structured_pick_async(chat, "RTX 5060", gpus, [1, 3, 2, 1]))
    assert result.reason == "most_stores" and "(3)" in result.text
    system, human = chat.structured_prompts[0]
    assert "2. ASUS Dual GeForce RTX 5060 | 1649 GEL | comphouse.ge | 3 stores" in human.content
    assert "4. Zotac RTX 5060 Twin Edge | 1499 GEL | zoommer.ge | out of stock" in human.content
    assert "Reply in" not in system.content


# ===== Free-text fallback (the previous approach) =====
def test_ai_recommendation_sees_only_the_table_products():
    """Fallback: one call; the prompt lists exactly the shown products; <think> removed."""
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


def test_ai_reply_language_follows_the_request():
    """Fallback prompt: English request -> 'Reply in English'; Georgian letters -> Georgian."""
    shown = [product("MSI GeForce RTX 4060", 1099.0, store="pcshop.ge")]
    for request, language in [("RTX 4060", "English"), ("ვიდეო ბარათი RTX 4060", "Georgian")]:
        chat = StubChat("ok")
        ai_recommendation(request, shown, llm=chat)
        assert chat.prompts[0][0].content.endswith(f"Reply in {language}.")


def test_exact_part_found_in_the_name_counts():
    """edisonstore.ge keeps BC547 only in the name (no part-number field): still exact."""
    item = product("ბიპოლარური NPN ტრანზისტორი BC547 (4814)", 0.3, store="edisonstore.ge")
    result = structured_pick(
        PickingChat(Pick(product=1, reason="exact_part")), "BC547 transistor", [item]
    )
    assert result.reason == "exact_part"
