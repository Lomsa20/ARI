r"""The shopping agent: qwen3:8b decides which tools to call, in a LangGraph loop.

The same agent <-> tools loop as course 11. MultiAgent/1_tool_calling_agent.py, changed
for a laptop CPU and for trust:
  - our own tools node instead of the prebuilt ToolNode: it runs the calls one at a time,
    applies the rules in agent/tools.py, and reports each call as it starts and ends, so
    the web page can show them live;
  - at most MAX_TOOL_CALLS tool calls per question (the loop-with-a-cap pattern of course
    10. LangGraph/10_iterative_research.py);
  - the model's check_price call names its pick. When the check settles it (page read, in
    stock, within budget), the question ends without asking the model again: code says
    why from the facts and writes the sentence from a template (ai_pick.py). Only when no
    check settled it does the model answer itself, with JSON {"product", "reason"}.

Graph:
  START -> agent -(tool calls, under the cap)-> tools -(a check settled the pick)-> answer -> END
             ^  \-(no tool calls, or cap reached)--------------------------------> answer
             \--------------------------------------(otherwise)- tools

The answer node adds the price check itself (by="code") when the model skipped it and a
call is left, so the price recommended is a live one whenever the cap allows.

run_agent() yields events as they happen (LangGraph's "custom" stream mode; course
16_research_with_tavily.py streams "updates" the same way):
  {"type": "model"}                        after each model call: seconds and tokens
  {"type": "tool_start"} {"type": "tool_done"}  around each tool call (tools.run_tool)
  {"type": "answer"}                       once, at the end
The web page turns them into server-sent events (web/app.py); `higgs ask` prints them.

Pipeline position: scrape -> catalog -> search -> [agent].
"""

from __future__ import annotations

import logging
import operator
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from functools import cache
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from pydantic import ValidationError

from higgs_agent.agent.tools import (
    MAX_TOOL_CALLS,
    REFUSALS,
    TOOL_SCHEMAS,
    Check,
    Found,
    Outcome,
    Toolbox,
    confirms,
    run_tool,
)
from higgs_agent.ai_pick import (
    TEMPLATES,
    Pick,
    Reason,
    format_pick,
    language_of,
    proven_reason,
    resolve_pick,
    strip_think,
    supported_reasons,
)
from higgs_agent.catalog.models import Product
from higgs_agent.search.keyword import parse_request

log = logging.getLogger(__name__)

AGENT_MAX_TOKENS = 150  # per model call: a tool call with a long link is ~70 tokens
RECURSION_LIMIT = 12  # graph steps; a question needs at most 4 agent + 3 tools + 1 answer

# Kept short: the model reads this (and the tool descriptions) on every call, at ~35-40
# tokens/s on the laptop CPU. Ollama caches the reading between questions, because the
# prompt always starts with exactly these words.
AGENT_PROMPT = (
    "You help people buy tech products in Georgian online stores. Use the tools:\n"
    "1. search_catalog first, with the product words of the request (keep model codes) "
    "and max_price if the user gave a budget.\n"
    "2. search_web only if search_catalog found fewer than 3 good matches.\n"
    "3. Choose the product that fits the request best (the cheapest if the user asks for "
    "cheap) and call check_price with its link.\n"
    f"At most {MAX_TOOL_CALLS} tool calls. If you answer without check_price, reply only "
    'with JSON: {"product": <number>, "reason": "best_match"|"cheapest"|"only_in_stock"|'
    '"most_stores"|"exact_part"|"none_fits"}; product 0 if nothing fits.'
)


# ===== State =====
def _merge(old: dict[int, Check], new: dict[int, Check]) -> dict[int, Check]:
    """Reducer for `checks`: a later page read of the same product replaces the earlier."""
    return {**old, **new}


@dataclass
class Answer:
    """The agent's recommendation."""

    text: str  # the sentence (template), in the request's language
    reason: str  # the reason code the facts support, or "none_fits"
    index: int | None  # 0-based position in `found`; None when nothing fits
    product: Product | None  # the recommended offer, with the live price if it was read
    checked: bool  # True when its store page was read during this question


class AgentState(TypedDict):
    """Everything the agent knows during one question.

    Reducers: add_messages appends the conversation (course 1_tool_calling_agent.py);
    operator.add appends newly listed products; _merge adds page reads. The other fields
    are plain values that each update replaces.
    """

    messages: Annotated[list[AnyMessage], add_messages]
    request: str  # the user's words (reply language, part numbers asked for)
    found: Annotated[list[Found], operator.add]  # every product listed to the model, in order
    checks: Annotated[dict[int, Check], _merge]  # found index -> store page read now
    calls: int  # tool calls so far, refused ones too (capped at MAX_TOOL_CALLS)
    rounds: int  # model calls so far
    good_matches: int | None  # of the last catalog search; None = no search yet
    max_price: float | None  # the budget in force (GEL)
    web_used: bool  # search_web ran (at most once)
    last_checked: int | None  # found index of the last check_price
    settled: int | None  # found index a price check confirmed: the pick
    answer: Answer | None


def initial_state(request: str, max_price: float | None = None) -> AgentState:
    """The state a question starts from: the system prompt and the user's request."""
    return {
        "messages": [SystemMessage(AGENT_PROMPT), HumanMessage(request)],
        "request": request,
        "found": [],
        "checks": {},
        "calls": 0,
        "rounds": 0,
        "good_matches": None,
        "max_price": max_price,
        "web_used": False,
        "last_checked": None,
        "settled": None,
        "answer": None,
    }


def _facts(state: AgentState) -> dict[str, Any]:
    """A working copy of the fields the tools read and change, updated call by call."""
    keys = ("calls", "good_matches", "max_price", "web_used", "last_checked")
    return {"found": list(state["found"]), "checks": dict(state["checks"])} | {
        k: state[k] for k in keys
    }


def _apply(facts: dict[str, Any], outcome: Outcome) -> None:
    """Add one tool call's results to the working copy, so the next call sees them."""
    facts["found"] += outcome.found
    facts["checks"].update(outcome.checks)
    facts.update(outcome.facts)


# ===== Nodes =====
async def agent(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    """Ask the model for its next step: tool calls, or (no calls left) its JSON answer.

    Async, so a new search on the web page can cancel the model mid-answer. Side
    effects: one model call; a "model" event with its time and token counts.
    """
    llm: BaseChatModel = config["configurable"]["llm"]
    model = llm.bind_tools(TOOL_SCHEMAS)  # the tool schemas go into the prompt
    forced = state["calls"] >= MAX_TOOL_CALLS
    if forced:
        # No calls left: only the JSON answer. Ollama's `format` makes the model's output
        # follow the Pick schema. The tools stay bound, so the prompt starts exactly as
        # before and Ollama reuses its cache of it (4.8 s in a probe, 2026-11-23).
        model = model.bind(format=Pick.model_json_schema())
    started = time.monotonic()
    reply = await model.ainvoke(state["messages"])
    seconds = round(time.monotonic() - started, 2)
    usage = getattr(reply, "usage_metadata", None) or {}
    get_stream_writer()({
        "type": "model", "round": state["rounds"] + 1, "seconds": seconds, "forced": forced,
        "input_tokens": usage.get("input_tokens"), "output_tokens": usage.get("output_tokens"),
    })  # fmt: skip
    calls = [c["name"] for c in getattr(reply, "tool_calls", [])]
    log.info("[agent] round=%d calls=%d found=%d next=%s %.1f s", state["rounds"] + 1,
             state["calls"], len(state["found"]), calls or "answer", seconds)  # fmt: skip
    return {"messages": [reply], "rounds": state["rounds"] + 1}


def tools(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    """Run the model's tool calls one at a time, under the rules (agent/tools.py).

    One at a time, unlike the prebuilt ToolNode: "search_web only after a catalog search
    with few matches" needs the catalog result first. Each call answers with a
    ToolMessage (the model expects one per call). A check_price that confirms the product
    settles the pick. Side effects: the tools' own (database, web, page fetch); events.
    """
    toolbox: Toolbox = config["configurable"]["toolbox"]
    report = get_stream_writer()  # sends "custom" events to run_agent's caller
    facts = _facts(state)
    messages: list[ToolMessage] = []
    settled = None
    last = state["messages"][-1]
    assert isinstance(last, AIMessage)  # after_agent only routes here after a model reply
    for call in last.tool_calls:
        if facts["calls"] >= MAX_TOOL_CALLS:  # more calls in one reply than the cap allows
            messages.append(ToolMessage(REFUSALS["limit"], tool_call_id=call["id"]))
            continue
        facts["calls"] += 1
        outcome = run_tool(
            call["name"], call["args"], facts, toolbox, number=facts["calls"], report=report
        )
        _apply(facts, outcome)
        messages.append(ToolMessage(outcome.text, tool_call_id=call["id"]))
        if call["name"] == "check_price" and "n" in outcome.detail:
            facts["last_checked"] = index = outcome.detail["n"] - 1
            if confirms(facts["checks"][index], facts["max_price"]):
                settled = index
    log.info("[tools] calls=%d found=%d settled=%s", facts["calls"], len(facts["found"]), settled)
    # Only the new products and page reads: the reducers add them to the state.
    return {
        "messages": messages,
        "found": facts["found"][len(state["found"]) :],
        "checks": {i: c for i, c in facts["checks"].items() if state["checks"].get(i) is not c},
        "calls": facts["calls"],
        "good_matches": facts["good_matches"],
        "max_price": facts["max_price"],
        "web_used": facts["web_used"],
        "last_checked": facts["last_checked"],
        "settled": settled,
    }


def answer(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    """Write the recommendation: which product, a reason the facts support, a sentence.

    Steps: (1) the pick: the product a price check settled, else the model's JSON answer,
    else a fallback; (2) a "cheapest" claim switches to the real cheapest of the same
    search (ai_pick.resolve_pick); (3) a price check by code if the model made none and a
    call is left; (4) the reason: a claim the live facts support, else the strongest one
    code can prove; (5) the sentence.
    Side effects: at most one page fetch; an "answer" event.
    """
    toolbox: Toolbox = config["configurable"]["toolbox"]
    report = get_stream_writer()
    facts = _facts(state)
    request = state["request"]
    words = TEMPLATES[language_of(request)]

    # Step 1: the pick.
    index, claimed = _choice(state)
    if index is None:
        result = Answer(words["none_fits"], "none_fits", None, None, False)
        report({"type": "answer", "answer": result, "found": facts["found"]})
        return {"answer": result}

    # Step 2: "cheapest" is a fact code knows; only among real matches of one search, so
    # it can't jump to a cheap accessory in relaxed or web results.
    if claimed == "cheapest" and facts["found"][index].good:
        members, shown, counts = _batch(facts, index)
        pick = Pick(product=members.index(index) + 1, reason="cheapest")
        index = members[resolve_pick(pick, request, shown, counts)[0]]

    # Step 3: the live price, if nobody has read the page yet and the cap allows a call.
    if index not in facts["checks"] and facts["calls"] < MAX_TOOL_CALLS:
        facts["calls"] += 1
        url = facts["found"][index].product.url
        outcome = run_tool("check_price", {"url": url}, facts, toolbox,
                           number=facts["calls"], by="code", report=report)  # fmt: skip
        _apply(facts, outcome)

    # Step 4: the reason, judged on the live price and stock. A specific claim the facts
    # support stays; otherwise (no claim, "best_match", or a claim that doesn't hold) code
    # names the strongest reason it can prove (ai_pick.proven_reason).
    members, shown, counts = _batch(facts, index)
    j, good = members.index(index), facts["found"][index].good
    supported = supported_reasons(j, request, shown, counts)
    supported["cheapest"] = supported["cheapest"] and good  # real matches only
    if claimed is not None and supported.get(claimed, False):
        reason: Reason = claimed
    else:
        reason = proven_reason(j, request, shown, counts, cheapest_ok=good)

    # Step 5: the sentence; "[n]" is the product's number in the lists the model saw.
    item, check = facts["found"][index], facts["checks"].get(index)
    read = check is not None and check.read
    extra = ""
    if read and item.product.source != "web":  # web results already say "not verified"
        extra = words["out_now"] if check.in_stock is False else words["checked"]
    text = format_pick(request, reason, index + 1, _live(facts, index), item.stores, extra)
    result = Answer(text, reason, index, _live(facts, index), read)
    report({"type": "answer", "answer": result, "found": facts["found"]})
    log.info("[answer] product=%d reason=%s checked=%s", index + 1, reason, read)
    return {"answer": result, "calls": facts["calls"]}


def _choice(state: AgentState) -> tuple[int | None, Reason | None]:
    """The product to recommend (0-based) and the model's claimed reason, if any.

    A product a price check settled comes first (no claim: code will say why). Then the
    model's JSON answer. If that is unusable (not JSON, a number not listed): the product
    the model last checked, else the first good match. Only relaxed matches and no usable
    answer: nothing is recommended (index None).
    """
    found = state["found"]
    if state["settled"] is not None:
        return state["settled"], None
    last = state["messages"][-1]
    pick = parse_pick(last.content) if isinstance(last, AIMessage) else None
    if pick is not None and pick.reason == "none_fits":
        return None, "none_fits"
    if pick is not None and 1 <= pick.product <= len(found):
        return pick.product - 1, pick.reason
    log.info("agent answer unusable (%r); using a fallback", last.content)
    if state["last_checked"] is not None:
        return state["last_checked"], None
    return next((i for i, f in enumerate(found) if f.good), None), None


_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)  # the first "{" to the last "}"


def parse_pick(content: Any) -> Pick | None:
    """The model's JSON answer as a Pick; None if there is none or it doesn't fit."""
    match = _JSON_OBJECT.search(strip_think(content if isinstance(content, str) else ""))
    if not match:
        return None
    try:
        return Pick.model_validate_json(match.group())
    except ValidationError:
        return None


def _live(facts: dict[str, Any], index: int) -> Product:
    """The listed product with its live price and stock, if its page was read."""
    product = facts["found"][index].product
    check = facts["checks"].get(index)
    if check is None or not check.read:
        return product
    update: dict[str, Any] = {"price_gel": check.price}
    if check.in_stock is not None:  # a page that doesn't say keeps the catalog's stock
        update["in_stock"] = check.in_stock
    return product.model_copy(update=update)


def _batch(facts: dict[str, Any], index: int) -> tuple[list[int], list[Product], list[int]]:
    """The products listed by the same tool call as found[index]: their indexes, the
    products (live prices applied) and their store counts. Reasons compare within one
    list, as the model saw it."""
    batch = facts["found"][index].batch
    members = [i for i, f in enumerate(facts["found"]) if f.batch == batch]
    shown = [_live(facts, i) for i in members]
    counts = [facts["found"][i].stores for i in members]
    return members, shown, counts


# ===== Routing =====
def after_agent(state: AgentState) -> Literal["tools", "answer"]:
    """Tool calls (and calls left) -> run them; otherwise the model has answered -> answer."""
    last = state["messages"][-1]
    if isinstance(last, AIMessage) and last.tool_calls and state["calls"] < MAX_TOOL_CALLS:
        return "tools"
    return "answer"


def after_tools(state: AgentState) -> Literal["agent", "answer"]:
    """A price check settled the pick -> answer at once; else the model reads the results."""
    return "answer" if state["settled"] is not None else "agent"


# ===== Graph =====
@cache
def build_graph():  # returns LangGraph's compiled graph
    """Compile the graph once (see the module docstring for the flow)."""
    graph = StateGraph(AgentState)
    graph.add_node("agent", agent)  # the model chooses the next step
    graph.add_node("tools", tools)  # runs its tool calls under the rules
    graph.add_node("answer", answer)  # code writes the recommendation
    graph.add_edge(START, "agent")  # every question starts with the model
    # agent -> tools while the model calls tools (and calls are left), else -> answer.
    graph.add_conditional_edges("agent", after_agent, {"tools": "tools", "answer": "answer"})
    # tools -> answer when a price check settled the pick, else back to the model.
    graph.add_conditional_edges("tools", after_tools, {"agent": "agent", "answer": "answer"})
    graph.add_edge("answer", END)  # one recommendation per question
    return graph.compile()


async def run_agent(
    request: str, *, llm: BaseChatModel, toolbox: Toolbox
) -> AsyncIterator[dict[str, Any]]:
    """Answer one question, yielding the events of the module docstring as they happen.

    The user's own budget is parsed by code ("under 2000 GEL", "2000 ლარამდე"; never by
    the model) and becomes a filter: the model's max_price can only lower it.
    Side effects: model calls, catalog searches, at most one web search, page fetches.
    """
    budget = parse_request(request).max_price
    if budget is not None and toolbox.base_filters.max_price is None:
        toolbox = replace(toolbox, base_filters=replace(toolbox.base_filters, max_price=budget))
    config: RunnableConfig = {
        "configurable": {"llm": llm, "toolbox": toolbox},  # read by the nodes; tests pass stubs
        "recursion_limit": RECURSION_LIMIT,
    }
    start = initial_state(request, toolbox.base_filters.max_price)
    # stream_mode="custom": only what the nodes send through get_stream_writer().
    async for event in build_graph().astream(start, config, stream_mode="custom"):
        yield event
