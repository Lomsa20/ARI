"""Chat with the agent: a follow-up message refines the conversation's last request.

The web page's chat panel and `higgs chat` send each message here first. Code (not the
model: a model call costs ~10-20 s on the laptop CPU) turns it into the request the agent
searches for, from the thread's last request:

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

constraints() splits a request into the chips the page shows ("Laptop", "RTX 5060",
"≤ 2,000 ₾"), each marked new or carried over from earlier turns.

The agent (agent/graph.py) then answers with the thread's memory: it sees the earlier
turns, compacted to what was asked and what it answered.

Pipeline position: catalog -> search -> [agent: chat] -> user interface.
"""

from __future__ import annotations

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
    r"instead|now|what|about|how|which|ones?|options?|other|else|is|are|there|i|want|need|with)\b"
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


def merge_request(memory: Memory, message: str) -> str:
    """The request the agent should search for after `message` (module docstring)."""
    message = " ".join(_FILLER.sub(" ", message).split()) or message.strip()
    if not memory.request:
        return message
    scope, old_scope = _scope(message), _scope(memory.request)
    # A computer after a part ("RTX 5060 under 2000" + "what about laptop"): laptops with
    # that part, within that budget; the part and budget carry over (the page shows them
    # as removable chips). Any other new kind of product is a new topic.
    container_after_part = bool(
        scope and old_scope and scope[0].startswith("computers/")
        and old_scope[0].startswith("pc_components/")
    )  # fmt: skip
    if scope and scope != old_scope and not container_after_part:
        return message  # a different kind of product: a new topic
    base = memory.request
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
