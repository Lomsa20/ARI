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
  - a different kind of     "+ and a 27 inch monitor?" -> "27 inch monitor": a new topic
    product starts over:

The agent (agent/graph.py) then answers with the thread's memory: it sees the earlier
turns, compacted to what was asked and what it answered.

Pipeline position: catalog -> search -> [agent: chat] -> user interface.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from higgs_agent.agent.graph import build_graph
from higgs_agent.search.budget import parse_budget
from higgs_agent.search.hybrid import request_scope
from higgs_agent.search.keyword import parse_request
from higgs_agent.search.synonyms import concepts_with_synonyms

# "anything cheaper?", "უფრო იაფი" (cheaper): below the last pick's price.
_CHEAPER = re.compile(
    r"\b(?:cheaper|less expensive|lower price)\b|უფრო\s+იაფ[ა-ჰ]*|იაფად|ნაკლებ ფას", re.IGNORECASE
)


# Chat words that carry no product meaning: stripped from a message before it joins the
# request ("only MSI" adds "MSI"; "მხოლოდ" = only, "მაჩვენე" = show me, "კიდევ" = more).
_FILLER = re.compile(
    r"\b(?:only|just|also|and|or|a|an|the|show|me|please|anything|something|any|some|"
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
    scope = _scope(message)
    if scope and scope != _scope(memory.request):
        return message  # a different kind of product: a new topic
    base = memory.request
    cheaper = bool(_CHEAPER.search(message))
    rest = _CHEAPER.sub(" ", message)
    new_budget = parse_budget(rest)
    # The old budget phrase goes when the message brings a new limit (or "cheaper").
    if cheaper or new_budget.amount is not None:
        old = parse_budget(base)
        if old.span:
            base = base[: old.span[0]] + " " + base[old.span[1] :]
    parts = [base, rest]
    if cheaper and memory.price:
        # Just under the last pick (whole lari): the best that is cheaper than it.
        parts.append(f"under {math.ceil(memory.price) - 1} GEL")
    return " ".join(" ".join(parts).split())
