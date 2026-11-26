"""The AI pick: the local model chooses a product, code writes the sentence.

Used by `higgs find --ai`; the agent (agent/graph.py, the web page's AI panel and
`higgs ask`) reuses its fact checks and sentence templates.

How one pick works:
  1. The model (qwen3:8b in Ollama, thinking off) sees the request and the first
     AI_PRODUCTS products in compact form, and answers ONLY with structured output:
     {"product": <number in the list>, "reason": <one reason code>}. A few JSON tokens
     instead of two sentences: Georgian answers were 145-235 tokens (28-74 s on the laptop
     CPU), because Georgian script costs more tokens per word.
  2. Code checks every claim it can. "cheapest" is a criterion code can apply itself: the
     pick becomes the lowest-priced in-stock product shown, whichever the model named.
     "only in stock" must be the only one in stock, "most stores" the widest offer, "exact
     part" a matching part number; a claim that doesn't hold becomes "best_match". The
     model chooses, but it can't make the page state something false.
  3. Code writes the sentence from a Georgian or English template, with the name, price
     and store taken from the catalog (never from the model). It starts with "[n]", which
     the web page turns into a link to card n.
  4. If the output doesn't parse or names a product that isn't in the list, the previous
     approach runs instead: a free-text answer of at most 2 sentences (FALLBACK_PROMPT),
     grounded in the same list.

Pipeline position: scrape -> catalog -> search -> [agent / user interface].
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from higgs_agent.catalog.models import Product
from higgs_agent.catalog.normalize import (
    display_name,
    normalize_part_number,
    part_numbers_in_text,
    query_part_numbers,
)
from higgs_agent.config import (
    AGENT_LOCAL,
    AI_MAX_TOKENS,
    AI_PRODUCTS,
    LLM_MODEL,
    LLM_PROVIDER,
    LOCAL_LLM_KEEP_ALIVE,
    LOCAL_LLM_MODEL,
    OLLAMA_URL,
    make_chat_model,
)

log = logging.getLogger(__name__)

_GEORGIAN = re.compile(r"[ა-ჿ]")  # Georgian (Mkhedruli) letters


# ===== The model =====
def make_local_llm(
    num_predict: int = AI_MAX_TOKENS, model: str = LOCAL_LLM_MODEL, num_ctx: int | None = None
) -> BaseChatModel:
    """The local model (qwen3 in Ollama) with thinking switched off (reasoning=False).

    Without that, qwen3 writes a long <think> section first, which is slow on a laptop CPU.
    temperature=0 keeps the answer repeatable. num_predict caps the answer in tokens (a
    runaway answer would keep the user waiting); `higgs classify --local` passes more for
    its JSON lists. keep_alive keeps the model loaded between requests, so a pick after a
    pause doesn't start with a reload. num_ctx: the context window in tokens (None: Ollama's
    default); Scout's selector call sends ~12,000 characters of HTML and needs 8,192.
    """
    from langchain_ollama import ChatOllama  # imported here: only needed for AI features

    return ChatOllama(
        model=model,
        base_url=OLLAMA_URL,
        reasoning=False,
        temperature=0,
        num_predict=num_predict,
        keep_alive=LOCAL_LLM_KEEP_ALIVE,
        **({"num_ctx": num_ctx} if num_ctx else {}),
    )


def make_agent_llm(num_predict: int = AI_MAX_TOKENS) -> BaseChatModel:
    """The model the agent answers with (the web page, `ask`, `chat`, `find --ai`).

    Locally (LLM_PROVIDER not set in the environment, or "ollama"): qwen3:8b in Ollama,
    exactly as before (make_local_llm). Hosted (Render: LLM_PROVIDER=google_genai): the
    configured provider through make_chat_model, with the same output cap; nothing then
    talks to Ollama. Nothing is sent until the model is invoked.
    """
    if AGENT_LOCAL:
        return make_local_llm(num_predict=num_predict)
    return make_chat_model(max_tokens=num_predict)


def agent_model_name() -> str:
    """The agent model's name, as the web page shows it ("qwen3:8b", "gemini-2.5-flash")."""
    return LOCAL_LLM_MODEL if AGENT_LOCAL else LLM_MODEL


def language_of(request: str) -> Literal["ka", "en"]:
    """The reply language: Georgian if the request has Georgian letters, else English.

    Decided in code, not by the model: qwen3 sometimes answered an English request in
    Georgian when the product names were Georgian.
    """
    return "ka" if _GEORGIAN.search(request) else "en"


def product_lines(products: list[Product], store_counts: list[int] | None = None) -> str:
    """The numbered product list the model sees, in compact form.

    "1. <name> | <price> GEL | <store>", plus "| N stores" / "| web" / "| out of stock"
    when they apply. Name without the store's item number, cut to 60 characters. No URLs
    or other columns: the model needs none of them to choose, and each costs prompt time
    (~35-40 prompt tokens/s on the laptop CPU).
    """
    lines = []
    for i, p in enumerate(products[:AI_PRODUCTS], start=1):
        price = f"{p.price_gel:g} GEL" if p.price_gel is not None else "price unknown"
        extra = (
            f" | {store_counts[i - 1]} stores" if store_counts and store_counts[i - 1] > 1 else ""
        )
        extra += " | web" if p.source == "web" else ""
        extra += " | out of stock" if p.in_stock is False else ""
        lines.append(f"{i}. {display_name(p.name)[:60]} | {price} | {p.store}{extra}")
    return "\n".join(lines)


# ===== Structured pick =====
Reason = Literal[
    "best_match", "cheapest", "only_in_stock", "most_stores", "exact_part", "none_fits"
]


class Pick(BaseModel):
    """The model's whole answer: which product, and why (one fixed code)."""

    product: int = Field(description="The number of the chosen product in the list; 0 if none fits")
    reason: Reason = Field(
        description=(
            "best_match: fits the request best; cheapest: the cheapest that fits; "
            "only_in_stock: the only one in stock; most_stores: sold by the most stores; "
            "exact_part: the exact part number asked for; none_fits: nothing fits"
        )
    )


PICK_PROMPT = (
    "Choose the best product for the request from the numbered list. Answer with "
    '"product" (its number; 0 if none fits) and "reason": best_match (fits the request '
    "best), cheapest (the cheapest that fits), only_in_stock (the only one in stock), "
    "most_stores (sold by the most stores), exact_part (the exact part number asked for) "
    "or none_fits. Never choose a number that is not in the list."
)

# Sentence templates. {n} becomes "[n]" (a link on the web page); name, price and store
# come from the catalog. "{web}" adds the unverified-web warning when it applies;
# "checked" and "out_now" end the agent's sentence after a live price check.
TEMPLATES: dict[str, dict[str, str]] = {
    "en": {
        "best_match": "[{n}] {name} is the best match for your request: {price} at {store}.{web}",
        "cheapest": "[{n}] {name} is the cheapest fitting option: {price} at {store}.{web}",
        "only_in_stock": "[{n}] {name} is the only one in stock: {price} at {store}.{web}",
        "most_stores": "[{n}] {name} is sold by the most stores ({stores}); the lowest price is {price} at {store}.{web}",
        "exact_part": "[{n}] {name} is the exact part you asked for: {price} at {store}.{web}",
        "none_fits": "None of these products fits your request well. Try other words or remove a filter.",
        "web": " It comes from a web search and is not verified.",
        "checked": " Price checked on the store's page just now.",
        "out_now": " The store's page now says it is out of stock.",
    },
    "ka": {
        "best_match": "[{n}] {name} ყველაზე კარგად შეესაბამება თქვენს მოთხოვნას: {price}, {store}.{web}",
        "cheapest": "[{n}] {name} ყველაზე იაფი შესაფერისი ვარიანტია: {price}, {store}.{web}",
        "only_in_stock": "[{n}] {name} ერთადერთია, რომელიც მარაგშია: {price}, {store}.{web}",
        "most_stores": "[{n}] {name} ყველაზე მეტ მაღაზიაში იყიდება ({stores}); ყველაზე დაბალი ფასია {price}, {store}.{web}",
        "exact_part": "[{n}] {name} ზუსტად ის ნაწილია, რომელიც მოითხოვეთ: {price}, {store}.{web}",
        "none_fits": "ჩამოთვლილთაგან არცერთი პროდუქტი კარგად არ შეესაბამება მოთხოვნას. სცადეთ სხვა სიტყვები ან მოხსენით ფილტრი.",
        "web": " ეს ინტერნეტ-ძიების შედეგია და გადამოწმებული არ არის.",
        "checked": " ფასი ახლახან შემოწმდა მაღაზიის საიტზე.",
        "out_now": " მაღაზიის საიტის მიხედვით, ახლა მარაგში არ არის.",
    },
}  # fmt: skip


@dataclass
class PickResult:
    """What the AI pick produced."""

    text: str  # the sentence (template) or the free-text answer (fallback)
    index: int | None  # 0-based index of the chosen product; None if none or unknown
    reason: str  # the (checked) reason code; "free_text" for the fallback
    structured: bool  # True: structured output + template; False: free-text fallback


def pick_messages(
    request: str, products: list[Product], store_counts: list[int] | None = None
) -> list[SystemMessage | HumanMessage]:
    """The prompt for the structured pick (no reply language: code writes the sentence)."""
    listing = product_lines(products, store_counts)
    return [SystemMessage(PICK_PROMPT), HumanMessage(f"Request: {request}\n\nProducts:\n{listing}")]


def supported_reasons(
    index: int, request: str, shown: list[Product], store_counts: list[int] | None
) -> dict[str, bool]:
    """Which checkable reason codes the facts support for shown[index] (0-based).

    best_match is the model's judgement and isn't in the result; none_fits never applies
    to a product. Read-only.
    """
    chosen = shown[index]
    counts = store_counts[: len(shown)] if store_counts else []
    mine = counts[index] if counts else 0
    # The chosen product's codes: its part numbers plus codes in its name (edisonstore.ge's
    # "ბიპოლარური NPN ტრანზისტორი BC547" has BC547 only in the name).
    codes = set(chosen.part_numbers_normalized)
    codes |= {normalize_part_number(c) for c in part_numbers_in_text(chosen.name)}
    # Prices of the in-stock (or unknown-stock) products: "cheapest" compares among these.
    priced = [p.price_gel for p in shown if p.price_gel is not None and p.in_stock is not False]
    return {
        "exact_part": bool(set(query_part_numbers(request)) & codes),
        # Every other product known to be out of stock: unknown stock (None) isn't "out",
        # and the agent's live check marks one product in stock while others are unknown.
        "only_in_stock": (
            chosen.in_stock is True
            and len(shown) > 1
            and all(p.in_stock is False for i, p in enumerate(shown) if i != index)
        ),
        "cheapest": (
            chosen.price_gel is not None
            and chosen.in_stock is not False
            and len(priced) >= 2  # "the cheapest" of one product says nothing
            and chosen.price_gel == min(priced)
        ),
        "most_stores": mine >= 2 and mine == max(counts, default=0),
    }


def resolve_pick(
    pick: Pick, request: str, shown: list[Product], store_counts: list[int] | None
) -> tuple[int, Reason]:
    """The product to recommend (0-based index) and a reason the facts support.

    "cheapest" is a fact code knows: the product is switched to the lowest-priced in-stock
    one shown (measured 2026-11-23: the model claimed "cheapest" for pricier products in 3
    of 12 queries; the real cheapest was the pick the free-text answer had made). With no
    in-stock price at all, the model's product stays as best_match. Any other claim the
    facts don't support becomes best_match on the model's product (module docstring, 2).
    """
    if pick.reason == "cheapest":
        priced = [
            (p.price_gel, i)
            for i, p in enumerate(shown)
            if p.price_gel is not None and p.in_stock is not False
        ]
        # min() of (price, index) pairs: the lowest price, the first one on a tie.
        return (min(priced)[1], "cheapest") if priced else (pick.product - 1, "best_match")
    supported = supported_reasons(pick.product - 1, request, shown, store_counts)
    # best_match has no entry in `supported`: it stays as the model said.
    reason = pick.reason if supported.get(pick.reason, True) else "best_match"
    return pick.product - 1, reason


def proven_reason(
    index: int,
    request: str,
    shown: list[Product],
    store_counts: list[int] | None,
    *,
    cheapest_ok: bool = True,
) -> Reason:
    """The strongest reason the facts support for shown[index], when the model gave none.

    Used by the agent (agent/graph.py): its check_price call names the pick, and code says
    why from the facts, in this order: the only one in stock, the cheapest, the most
    stores, else best_match. Never "exact part" on its own: every ESP32 listing contains
    "ESP32", including an ESP32 power board (measured 2026-11-23), so only the model may
    claim it, and code then checks the code matches. cheapest_ok=False when the products
    weren't real matches (a relaxed search, or web results): "the cheapest fitting option"
    would then claim a fit nobody checked.
    """
    supported = supported_reasons(index, request, shown, store_counts)
    supported["cheapest"] = supported["cheapest"] and cheapest_ok
    for reason in ("only_in_stock", "cheapest", "most_stores"):
        if supported[reason]:
            return reason
    return "best_match"


def format_pick(
    request: str, reason: Reason, n: int, chosen: Product, stores: int | str = "", extra: str = ""
) -> str:
    """The sentence for a pick, in the request's language (TEMPLATES).

    n: the product's number in the list the model saw (shown as "[n]"); stores: how many
    stores sell it (for most_stores); extra: text appended at the end (the agent's "price
    checked just now"). Name, price and store come from `chosen`, never from the model.
    """
    words = TEMPLATES[language_of(request)]
    price = f"{chosen.price_gel:,.2f} ₾" if chosen.price_gel is not None else "?"
    text = words[reason].format(
        n=n,
        name=display_name(chosen.name),
        price=price,
        store=chosen.store,
        stores=stores,
        web=words["web"] if chosen.source == "web" else "",
    )
    return text + extra


def pick_sentence(
    pick: Pick,
    request: str,
    products: list[Product],
    store_counts: list[int] | None = None,
) -> PickResult | None:
    """Turn a structured pick into a checked sentence; None if the pick is unusable.

    Unusable: a product number outside the list (other than 0 with none_fits).
    """
    shown = products[:AI_PRODUCTS]
    words = TEMPLATES[language_of(request)]
    if pick.reason == "none_fits" or pick.product == 0:
        if pick.reason != "none_fits":
            return None  # product 0 without "none fits": contradictory, use the fallback
        return PickResult(words["none_fits"], None, "none_fits", True)
    if not 1 <= pick.product <= len(shown):
        return None
    index, reason = resolve_pick(pick, request, shown, store_counts)
    stores = store_counts[index] if store_counts else ""
    return PickResult(
        format_pick(request, reason, index + 1, shown[index], stores), index, reason, True
    )


def structured_pick(
    llm: BaseChatModel,
    request: str,
    products: list[Product],
    store_counts: list[int] | None = None,
) -> PickResult | None:
    """Ask for a structured pick and turn it into a sentence; None means "use the fallback".

    Any failure of the structured call (invalid JSON, schema mismatch, a model that can't
    do structured output) is logged and gives None. Side effect: one LLM call.
    """
    try:
        pick = llm.with_structured_output(Pick, method="json_schema").invoke(
            pick_messages(request, products, store_counts)
        )
    except Exception as e:  # noqa: BLE001 - any failure here just means: try free text
        log.info("structured AI pick failed (%s); using the free-text answer", e)
        return None
    return pick_sentence(pick, request, products, store_counts) if isinstance(pick, Pick) else None


async def structured_pick_async(
    llm: BaseChatModel,
    request: str,
    products: list[Product],
    store_counts: list[int] | None = None,
) -> PickResult | None:
    """The same as structured_pick, for the web server's async event stream."""
    try:
        pick = await llm.with_structured_output(Pick, method="json_schema").ainvoke(
            pick_messages(request, products, store_counts)
        )
    except Exception as e:  # noqa: BLE001 - any failure here just means: try free text
        log.info("structured AI pick failed (%s); using the free-text answer", e)
        return None
    return pick_sentence(pick, request, products, store_counts) if isinstance(pick, Pick) else None


# ===== Free-text fallback (the previous approach) =====
# Kept short on purpose: every sentence here costs prompt time on every request.
FALLBACK_PROMPT = (
    "Recommend the best product for the request in at most 2 sentences, using ONLY the "
    "numbered products. Never mention a product, price or store that is not in the list, "
    "and never invent specifications. Prices are in GEL. A product marked 'web' is from a "
    "live web search and unverified: say so if you recommend it. If none fits, say so."
)
# Extra instruction for the web page, which turns "[2]" into a link to product 2.
CITE_INSTRUCTION = " Refer to products only in square brackets, like [2], best first."


def ai_messages(
    request: str, products: list[Product], *, cite: bool = False
) -> list[SystemMessage | HumanMessage]:
    """The free-text prompt, grounded in the first AI_PRODUCTS products only.

    cite=True asks for "[n]" references (the web page links them to the result cards).
    The reply language comes from language_of().
    """
    language = "Georgian" if language_of(request) == "ka" else "English"
    system = FALLBACK_PROMPT + (CITE_INSTRUCTION if cite else "") + f" Reply in {language}."
    return [
        SystemMessage(system),
        HumanMessage(f"Request: {request}\n\nProducts:\n{product_lines(products)}"),
    ]


def strip_think(text: str) -> str:
    """Remove a <think>...</think> block, in case a model ignores reasoning=False."""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


def ai_unavailable(error: Exception) -> str:
    """The message shown when the agent's model can't answer: locally, Ollama down or the
    model missing; hosted, the provider refused (a missing or wrong key, the free quota
    used up, a timeout). Never includes the key: the error text is cut to 120 characters
    and API errors don't echo keys."""
    reason = f"{type(error).__name__}: {str(error)[:120]}"
    if AGENT_LOCAL:
        return (
            f"AI recommendation unavailable ({reason}). "
            f"Is Ollama running, and is the model pulled (ollama pull {LOCAL_LLM_MODEL})?"
        )
    return (
        f"AI recommendation unavailable ({reason}). The {LLM_PROVIDER} model ({LLM_MODEL}) "
        "didn't answer: check its API key and free quota, or try again in a minute."
    )


# ===== `higgs find --ai` =====
def ai_recommendation(
    request: str, products: list[Product], llm: BaseChatModel | None = None
) -> str:
    """The AI pick for the CLI table: structured pick first, free text as the fallback.

    The products are numbered as in the table. Returns the sentence, the free-text
    answer, or a message saying why the AI is unavailable (Ollama not running, model not
    pulled, or the hosted provider refused). Side effects: one or two model requests.
    """
    if not products:
        return "AI recommendation skipped: there are no products to recommend."
    try:
        llm = llm or make_agent_llm()
        if picked := structured_pick(llm, request, products):
            return picked.text
        answer = llm.invoke(ai_messages(request, products))
    except Exception as e:  # noqa: BLE001 - Ollama down / model missing must not break `find`
        return ai_unavailable(e)
    text = answer.content if isinstance(answer.content, str) else str(answer.content)
    return strip_think(text)
