"""Chat with the agent: a follow-up message refines the conversation's last request.

The web page's chat panel and `higgs chat` send each message here first, and it becomes
the request the agent searches for, from the thread's last request.

The model first (rewrite_request, 2026-11-27): people talk naturally ("vram must be >8",
"i want rtx5060 not cpus"), and the code rules below read those as new topics, so the
chat felt mechanical. The model rewrites the follow-up into one standalone request
("RTX 5060 16GB under 2000 GEL"). One short call (~1 s on Gemini); code checks the
answer (one line, not too long, the budget kept unless the user changed it).

Code when the model can't answer (merge_request: Gemini busy, Ollama down, a timeout):

  - details are added:      "RTX 5060 under 2000 GEL" + "only MSI" -> "RTX 5060 under
                            2000 GEL MSI"
  - a new budget replaces   "+ under 1500" -> "RTX 5060 under 1500"
    the old one:
  - "cheaper" means below   "+ anything cheaper?" -> "RTX 5060 under 1648 GEL" (the last
    the last pick:          pick cost 1,649)
  - a computer after a part "+ okay what about laptop" -> "laptop RTX 5060 under 2000
    keeps the part and the    GEL": laptops with that chip, within the budget (the page
    budget:                   shows both as carried over, each removable)
  - a different kind of     "+ and a 27 inch monitor?" -> "27 inch monitor": a new topic
    product starts over:
  - a spec or a "not X"     "+ vram must be >8" -> "RTX 5060 under 2000 GEL vram 8":
    refines, never starts     the same product (a spec names a part, "ram", but it
    over:                     describes the product already asked for)

constraints() splits a request into the chips the page shows ("Laptop", "RTX 5060",
"≤ 2,000 ₾"), each marked new or carried over from earlier turns.

The agent (agent/graph.py) then answers with the thread's memory: it sees the earlier
turns, compacted to what was asked and what it answered.

Pipeline position: catalog -> search -> [agent: chat] -> user interface.
"""

from __future__ import annotations

import asyncio
import math
import re
from dataclasses import dataclass
from typing import Any

from higgs_agent.agent.graph import build_graph
from higgs_agent.search.budget import parse_budget
from higgs_agent.search.hybrid import container_in, request_scope
from higgs_agent.search.keyword import parse_request
from higgs_agent.search.synonyms import concepts_with_synonyms

# "anything cheaper?", "უფრო იაფი" (cheaper): below the last pick's price.
_CHEAPER = re.compile(
    r"\b(?:cheaper|less expensive|lower price)\b|უფრო\s+იაფ[ა-ჰ]*|იაფად|ნაკლებ ფას", re.IGNORECASE
)


# Chat words that carry no product meaning: stripped from a message before it joins the
# request ("only MSI" adds "MSI"; "მხოლოდ" = only, "მაჩვენე" = show me, "კიდევ" = more).
_FILLER = re.compile(
    r"\b(?:only|just|also|and|or|a|an|the|show|me|please|anything|something|any|some|okay|ok|so|"
    r"instead|now|what|about|how|which|ones?|options?|other|else|is|are|there|i|want|need|with|"
    r"actually|really|then|maybe|well|hmm|like)\b"
    r"|(?<![ა-ჰ])(?:მხოლოდ|მაჩვენე|მაჩვენეთ|კიდევ|ასევე|ახლა|და|ან|სხვა|თუ|მინდა|მჭირდება)(?![ა-ჰ])"
    r"|[?!.,]",
    re.IGNORECASE,
)


@dataclass
class Memory:
    """What a thread remembers that merging needs: its last request and pick's price."""

    request: str | None = None
    price: float | None = None


async def thread_memory(thread: str) -> Memory:
    """The thread's last request and the price of its last pick (from the checkpointer);
    an empty Memory for a new thread. Read-only."""
    values = (await build_graph().aget_state({"configurable": {"thread_id": thread}})).values
    answer = values.get("answer")
    price = answer.product.price_gel if answer is not None and answer.product is not None else None
    return Memory(values.get("request"), price)


def _scope(text: str) -> list[str]:
    """The kind of product a text asks for (hybrid.request_scope), [] if it names none."""
    parsed = parse_request(text)
    required = [w for w in parsed.keywords if w not in parsed.context] or parsed.keywords
    return request_scope(required, concepts_with_synonyms(required))[0]


# A message that states a spec or a comparison ("vram must be >8", "at least 16GB",
# "more than 8") or excludes something ("not cpus") refines the current product.
_REFINES = re.compile(
    r"[<>≥≤]|\b(?:at least|more than|less than|must be|minimum|min|not|no|without|bigger|"
    r"faster|better)\b|მინიმუმ|მეტი|არა",
    re.IGNORECASE,
)
# "not cpus", "no laptops": the excluded words are dropped from the request.
_NOT = re.compile(r"\b(?:not|no)\s+\w+", re.IGNORECASE)


# Model names of graphics cards and processors: "RTX 5060", "rtx5070 ti", "RX 7600 XT",
# "i7-14700K", "Ryzen 7 7800X3D". A new one of the same kind replaces the old one in a
# follow-up ("what about rtx5070?" after "RTX 5060": the 5070, not both; 2026-11-30).
_MODELS = {
    "gpu": re.compile(
        r"\b(?:rtx|gtx|rx|arc)\s?-?[a-z]?\d{3,4}(?:\s?(?:ti|super|xtx|xt))?\b", re.IGNORECASE
    ),
    "cpu": re.compile(
        r"\b(?:core\s)?(?:ultra\s)?i[3579]\s?-?\d{4,5}[a-z]*\b|\bryzen\s?[3579]\s?\d{4}[a-z0-9]*\b",
        re.IGNORECASE,
    ),
}


def replace_models(base: str, message: str) -> str:
    """The earlier request without the model names of a kind the message names anew."""
    for pattern in _MODELS.values():
        if pattern.search(message):
            base = pattern.sub(" ", base)
    return " ".join(base.split())


def merge_request(memory: Memory, message: str) -> str:
    """The request the agent should search for after `message` (module docstring)."""
    refines = bool(_REFINES.search(message))
    message = _NOT.sub(" ", message)
    message = re.sub(r"\bv\s+ram\b", "vram", message, flags=re.IGNORECASE)  # "v ram"
    message = re.sub(r"[<>≥≤]|\b(?:must|be|at least|more than|less than|minimum|min)\b", " ",
                     message, flags=re.IGNORECASE)  # fmt: skip
    message = " ".join(_FILLER.sub(" ", message).split()) or message.strip()
    if not memory.request:
        return message
    scope, old_scope = _scope(message), _scope(memory.request)
    swapped = replace_models(memory.request, message) != " ".join(memory.request.split())
    if refines or swapped:
        # A spec of the product already asked for, or another model in its place ("RTX
        # 5070" in "laptop RTX 5060 under 4000"): not a new kind of product.
        scope = []
    # A computer after a part ("RTX 5060 under 2000" + "what about laptop"): laptops with
    # that part, within that budget; the part and budget carry over (the page shows them
    # as removable chips). Any other new kind of product is a new topic.
    container_after_part = bool(
        scope and old_scope and scope[0].startswith("computers/")
        and old_scope[0].startswith("pc_components/")
    )  # fmt: skip
    if scope and scope != old_scope and not container_after_part:
        return message  # a different kind of product: a new topic
    base = replace_models(memory.request, message)  # "rtx5070" replaces "RTX 5060"
    cheaper = bool(_CHEAPER.search(message))
    rest = _CHEAPER.sub(" ", message)
    new_budget = parse_budget(rest)
    # The old budget phrase goes when the message brings a new limit, or "cheaper" with a
    # known pick price (replaced below by "under <price - 1>"). Without a price (the last
    # answer failed) the old budget stays: "cheaper?" must never drop it.
    if (cheaper and memory.price) or new_budget.amount is not None:
        old = parse_budget(base)
        if old.span:
            base = base[: old.span[0]] + " " + base[old.span[1] :]
    parts = [rest, base] if container_after_part else [base, rest]  # "laptop RTX 5060 …"
    if cheaper and memory.price:
        # Just under the last pick (whole lari): the best that is cheaper than it.
        parts.append(f"under {math.ceil(memory.price) - 1} GEL")
    return " ".join(" ".join(parts).split())


def constraints(request: str, message: str | None = None) -> list[dict[str, Any]]:
    """The request as the chips the page shows, in order: the kind of computer (a
    container word: "laptop", "PC"), the other words ("RTX 5060"), and the budget
    ("under 2000 GEL"). Each chip has its `text` in the request (removing a chip removes
    that text) and `new`: it came from the user's latest message (False: carried over
    from earlier turns; every chip is new when there is no message). The budget chip
    also has `amount` (GEL, as stated) and `intent`; the kind chip its `key`
    ("computers/laptop"). Pure function."""
    chips: list[dict[str, Any]] = []
    text = request
    # The budget phrase first (its words aren't product words).
    budget = parse_budget(request)
    budget_chip = None
    if budget.span and budget.amount_gel is not None:
        start, end = budget.span
        budget_chip = {"kind": "budget", "text": request[start:end].strip(),
                       "amount": budget.amount_gel, "intent": budget.intent}  # fmt: skip
        text = text[:start] + " " + text[end:]
    # A container word: what kind of computer.
    found = container_in(text)
    if found is not None:
        match, key = found
        chips.append({"kind": "kind", "text": match.group().strip(), "key": key})
        text = text[: match.start()] + " " + text[match.end() :]
    # Everything else (without chat filler) is one chip: the words the product must match.
    words = " ".join(_FILLER.sub(" ", text).split())
    if words:
        chips.append({"kind": "terms", "text": words})
    if budget_chip:
        chips.append(budget_chip)
    # New or carried over: does the latest message say it?
    said = (message or "").lower()
    for chip in chips:
        if message is None:
            chip["new"] = True
        elif chip["kind"] == "budget":
            chip["new"] = parse_budget(message).amount is not None
        elif chip["kind"] == "kind":
            chip["new"] = container_in(message) is not None
        else:
            chip["new"] = all(w in said for w in chip["text"].lower().split())
    return chips


# ===== The model's rewrite =====
REWRITE_TIMEOUT_S = 5  # one short call (~1 s on Gemini); past it, merge_request answers
REWRITE_PROMPT = """You rewrite a shopper's follow-up message into ONE standalone search \
request for a catalog of Georgian tech stores (PC parts, computers, phones, electronics).
Rules:
- Keep the earlier request's product and budget unless the new message changes them.
- A new budget replaces the old one. Write budgets as "under N GEL".
- A spec ("vram more than 8", "at least 16GB") belongs to the same product: write it as \
the words a product name would use (e.g. "RTX 5060 16GB").
- "not X" / "no X" / "without X": leave X out.
- Switch to a different product only when the user clearly asks for one.
- Reply with the request only: one line, no quotes, no explanation, at most 120 characters."""


async def rewrite_request(llm: Any, memory: Memory, message: str,
                          timeout: float = REWRITE_TIMEOUT_S) -> str | None:  # fmt: skip
    """The follow-up as one standalone request, written by the model; None when there is
    no earlier request, or the model fails, is slow, or answers something unusable (then
    merge_request decides). Code keeps the old budget when the user didn't name a new one
    and the model dropped it. Side effect: one model call."""
    if not memory.request:
        return None
    from langchain_core.messages import HumanMessage, SystemMessage

    from higgs_agent.agent.graph import message_text  # Gemini replies in content parts

    prompt = [
        SystemMessage(REWRITE_PROMPT),
        HumanMessage(f"Earlier request: {memory.request}\nNew message: {message}"),
    ]
    try:
        reply = await asyncio.wait_for(llm.ainvoke(prompt), timeout)
    except Exception:  # noqa: BLE001 - any failure: the code rules answer instead
        return None
    text = re.sub(r"<think>.*?</think>", " ", message_text(reply.content), flags=re.DOTALL)
    text = " ".join(text.strip().strip('"').split())
    if not text or len(text) > 160 or any(c in text for c in "{}[]\n"):  # not a request
        return None
    # The budget stays unless the user named a new one (the model sometimes drops it).
    old, new = parse_budget(memory.request), parse_budget(text)
    if old.amount is not None and new.amount is None and parse_budget(message).amount is None:
        text += " " + memory.request[old.span[0] : old.span[1]].strip()
    return text
