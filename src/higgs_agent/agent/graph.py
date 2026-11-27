r"""The shopping agent: code does the fixed steps, qwen3:8b makes the judgment calls.

One question, in order (brief part 6, 2026-11-23):
  1. code: the catalog search (the same ranked list the page shows);
  2. code: a live check of the top LIVE_COUNT results' store pages (agent/live.py), and
     the budget rule over every match (search/budget.py) when the request has a budget;
  3. the model gets the request and the top results, numbered and compact (price, store,
     stock, performance score), and decides which tools it needs, if any:
     search_catalog (search again), search_web (fewer than 3 good matches only),
     check_price (a result not checked yet). Then it answers with the structured pick
     {"product", "reason"}; code writes the sentence (ai_pick.py templates), or the
     budget answer ("Best within budget" / "Best value") for budget requests.

The loop is course 11. MultiAgent/1_tool_calling_agent.py's agent <-> tools, with:
  - our own tools node: one call at a time, the rules of agent/tools.py, each call
    reported as it starts and ends;
  - at most MAX_TOOL_CALLS tool calls (the cap of course 10_iterative_research.py);
  - a guardrail: fewer than 3 good matches and no search_web from the model -> code
    runs it and the model answers again with the web results (the guard node);
  - a time limit: past LOOP_TIMEOUT_S, or a tool call that doesn't parse, the loop stops
    and the fixed pipeline answers instead (the budget rule, else the structured pick).

Graph:
  START -> agent -(tool calls)-> tools -(a check settled the pick)-> answer -> END
             ^  \-(answered; few matches, no web yet)-> guard -(web found)-> agent
             |   \-(answered)--------------------------------------------> answer
             \------------------------------------------- tools / guard

run_agent() yields events as they happen (LangGraph "custom" stream mode, and code's own
steps before the loop):
  {"type": "catalog"}   {"type": "live"}           code's search and live check
  {"type": "model"}                                after each model call
  {"type": "tool_start"} {"type": "tool_done"}     around each tool call
  {"type": "fallback"}                             the loop stopped (time, bad tool call)
  {"type": "answer"}                               once, at the end (with the budget
                                                   rule's pick, or None)
The web page turns them into server-sent events (web/app.py); `higgs ask` prints them.

Pipeline position: scrape -> catalog -> search -> [agent].
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from functools import cache
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import MemorySaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from pydantic import ValidationError

from higgs_agent.agent.live import LIVE_COUNT, Live, check_live
from higgs_agent.agent.tools import (
    ENOUGH_MATCHES,
    MAX_TOOL_CALLS,
    REFUSALS,
    TOOL_SCHEMAS,
    Check,
    Found,
    Outcome,
    Toolbox,
    confirms,
    good_count,
    product_line,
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
    structured_pick_async,
    supported_reasons,
)
from higgs_agent.catalog.models import Product
from higgs_agent.config import AGENT_LOCAL, AGENT_LOOP_S
from higgs_agent.search import budget as budget_rule
from higgs_agent.search.hybrid import BUDGET_FLOOR
from higgs_agent.search.keyword import parse_request

log = logging.getLogger(__name__)

AGENT_MAX_TOKENS = 150  # per model call: a tool call with a long link is ~70 tokens
RECURSION_LIMIT = 16  # graph steps; a question needs at most 5 agent + 3 tools + guard + answer
# The model loop's time limit, per provider (config.AGENT_LOOP_S: 60 s for qwen3:8b on the
# CPU, 45 s for Gemini); past it, the fixed pipeline answers.
LOOP_TIMEOUT_S = AGENT_LOOP_S

# Kept short: the model reads this (and the tool descriptions) on every call, at ~35-40
# tokens/s on the laptop CPU. Ollama caches the reading between questions, because the
# prompt always starts with exactly these words.
AGENT_PROMPT = (
    "You help people buy tech products in Georgian online stores. You get a request and "
    "the catalog's top results, numbered (prices were just checked on the store pages "
    "where possible; score = performance, RTX 4060 or Ryzen 5 5600 = 100).\n"
    "Use a tool only if it helps: search_catalog to search again (other words, a budget, "
    "a category); search_web only if there are fewer than 3 good matches; check_price for "
    "a result not checked yet.\n"
    f"At most {MAX_TOOL_CALLS} tool calls. Then answer only with JSON: "
    '{"product": <number>, "reason": "best_match"|"cheapest"|"only_in_stock"|'
    '"most_stores"|"exact_part"|"none_fits"}; product 0 if nothing fits. For a budget, '
    "prefer the highest score that fits it."
)


class AgentFallback(Exception):
    """The model loop can't go on (a tool call that doesn't parse): use the fixed pipeline."""


# ===== State =====
@dataclass
class Reset:
    """A new turn's value for a list or dict field: it replaces what the field held.

    `found` and `checks` collect within one question (their reducers add); in a chat the
    checkpointer restores them for the next turn, so a new turn sends Reset(...) instead
    of letting the old products leak into it.
    """

    value: Any


def _add_found(old: list[Found], new: list[Found] | Reset) -> list[Found]:
    """Reducer for `found`: append the newly listed products; Reset starts over."""
    return list(new.value) if isinstance(new, Reset) else old + new


def _merge(old: dict[int, Check], new: dict[int, Check] | Reset) -> dict[int, Check]:
    """Reducer for `checks`: a later page read of the same product replaces the earlier;
    Reset starts over."""
    return dict(new.value) if isinstance(new, Reset) else {**old, **new}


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
    _add_found appends newly listed products; _merge adds page reads (both start over on
    Reset, for a new chat turn). The other fields are plain values that each update
    replaces. With the checkpointer (MEMORY, by thread_id) the state outlives one question:
    the conversation is kept, compacted to what was asked and answered (remember_turn).
    """

    messages: Annotated[list[AnyMessage], add_messages]
    request: str  # the user's words (reply language, part numbers asked for)
    found: Annotated[list[Found], _add_found]  # every product listed this turn, in order
    checks: Annotated[dict[int, Check], _merge]  # found index -> store page read now
    calls: int  # tool calls so far, refused ones too (capped at MAX_TOOL_CALLS)
    rounds: int  # model calls so far
    good_matches: int | None  # of the last catalog search; None = no search yet
    max_price: float | None  # the budget in force (GEL)
    web_used: bool  # search_web ran (at most once)
    last_checked: int | None  # found index of the last check_price
    settled: int | None  # found index a price check confirmed: the pick
    guarded: bool  # the web guardrail ran (once)
    budget: budget_rule.BudgetPick | None  # the budget rule's pick, for budget requests
    answer: Answer | None


def initial_state(
    request: str,
    max_price: float | None = None,
    *,
    found: list[Found] | None = None,
    checks: dict[int, Check] | None = None,
    good: int | None = None,
    budget: budget_rule.BudgetPick | None = None,
) -> AgentState:
    """The state a question starts from: the system prompt, and the request with code's
    catalog results (found, numbered from 1; checks: their live page reads)."""
    found = found or []
    intro = request
    if good is not None:
        lines = [product_line(i + 1, f) for i, f in enumerate(found)]
        head = (
            f"Catalog: {good} good matches" if good else "Catalog: no good match; closest products"
        )
        intro = f"Request: {request}\n\n{head}:\n" + "\n".join(lines or ["(nothing)"])
    return {
        "messages": [SystemMessage(AGENT_PROMPT), HumanMessage(intro)],
        "request": request,
        "found": found,
        "checks": checks or {},
        "calls": 0,
        "rounds": 0,
        "good_matches": good,
        "max_price": max_price,
        "web_used": False,
        "last_checked": None,
        "settled": None,
        "guarded": False,
        "budget": budget,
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
    forced = state["calls"] >= MAX_TOOL_CALLS
    if forced and not AGENT_LOCAL:
        # Hosted model (Gemini), no calls left: the tools stay declared (the history has
        # tool calls, which Gemini expects to match declared tools) but tool_choice="none"
        # forbids new ones, so it can only answer; the prompt asks for the JSON. Ollama's
        # `format` (below) is Ollama's own argument, which other providers reject.
        model = llm.bind_tools(TOOL_SCHEMAS, tool_choice="none")
    else:
        model = llm.bind_tools(TOOL_SCHEMAS)  # the tool schemas go into the prompt
    if forced and AGENT_LOCAL:
        # No calls left: only the JSON answer. Ollama's `format` makes the model's output
        # follow the Pick schema. The tools stay bound, so the prompt starts exactly as
        # before and Ollama reuses its cache of it (4.8 s in a probe, 2026-11-23).
        model = model.bind(format=Pick.model_json_schema())
    started = time.monotonic()
    reply = await model.ainvoke(state["messages"])
    seconds = round(time.monotonic() - started, 2)
    if getattr(reply, "invalid_tool_calls", None):
        # A tool call whose JSON didn't parse: stop and let the fixed pipeline answer.
        raise AgentFallback(f"tool call didn't parse: {reply.invalid_tool_calls[0].get('error')}")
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


def guard(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    """The web guardrail: the model answered without search_web although the catalog has
    fewer than ENOUGH_MATCHES good matches, so code runs it (by="code") and shows the
    results to the model, which answers again. Side effects: one web search; events."""
    toolbox: Toolbox = config["configurable"]["toolbox"]
    facts = _facts(state)
    facts["calls"] += 1
    query = parse_request(state["request"]).search_text or state["request"]
    outcome = run_tool("search_web", {"query": query}, facts, toolbox, number=facts["calls"],
                       by="code", report=get_stream_writer())  # fmt: skip
    _apply(facts, outcome)
    note = HumanMessage(
        f"The app searched the web for you:\n{outcome.text}\nAnswer again with the JSON."
    )
    return {
        "messages": [note],
        "found": facts["found"][len(state["found"]) :],
        "checks": {i: c for i, c in facts["checks"].items() if state["checks"].get(i) is not c},
        "calls": facts["calls"],
        "web_used": True,
        "guarded": True,
        "settled": None,  # with web results to compare, the model's new answer decides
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

    # A budget request: the budget rule decides (fastest within budget, best value), not
    # the model's pick; the model's tool use (web, refined search) still shaped the list.
    if state["budget"] is not None:
        result = budget_answer(state["budget"], request, facts["found"])
        report({"type": "answer", "answer": result, "found": facts["found"],
                "budget": state["budget"]})  # fmt: skip
        return {"answer": result}

    # Step 1: the pick.
    index, claimed = _choice(state)
    if index is None:
        result = Answer(words["none_fits"], "none_fits", None, None, False)
        report({"type": "answer", "answer": result, "found": facts["found"], "budget": None})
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
    report({"type": "answer", "answer": result, "found": facts["found"], "budget": None})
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
    # The model's last reply (after a guardrail web search that found nothing, the last
    # message is the guardrail's note; the model's answer before it still stands).
    last = next((m for m in reversed(state["messages"]) if isinstance(m, AIMessage)), None)
    pick = parse_pick(last.content) if last is not None else None
    if pick is not None and pick.reason == "none_fits":
        return None, "none_fits"
    if pick is not None and 1 <= pick.product <= len(found):
        return pick.product - 1, pick.reason
    log.info("agent answer unusable (%r); using a fallback", last.content if last else None)
    if state["last_checked"] is not None:
        return state["last_checked"], None
    return next((i for i, f in enumerate(found) if f.good), None), None


_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)  # the first "{" to the last "}"


def message_text(content: Any) -> str:
    """A reply's text: Ollama sends a string; Gemini (langchain-google-genai) may send a
    list of content parts ({"type": "text", "text": ...} or plain strings)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part if isinstance(part, str) else str(part.get("text", ""))
            for part in content
            if isinstance(part, str)
            or (isinstance(part, dict) and part.get("type", "text") == "text")
        )
    return ""


def parse_pick(content: Any) -> Pick | None:
    """The model's JSON answer as a Pick; None if there is none or it doesn't fit."""
    match = _JSON_OBJECT.search(strip_think(message_text(content)))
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
def after_agent(state: AgentState, config: RunnableConfig) -> Literal["tools", "guard", "answer"]:
    """Tool calls (and calls left) -> run them. An answer with fewer than ENOUGH_MATCHES
    good matches and no web search yet -> the guardrail. Otherwise -> answer."""
    last = state["messages"][-1]
    if isinstance(last, AIMessage) and last.tool_calls and state["calls"] < MAX_TOOL_CALLS:
        return "tools"
    return "guard" if _needs_guard(state, config) else "answer"


def after_guard(state: AgentState) -> Literal["agent", "answer"]:
    """Web results found -> the model answers again with them; none -> answer."""
    return "agent" if any(f.product.source == "web" for f in state["found"]) else "answer"


def after_tools(state: AgentState, config: RunnableConfig) -> Literal["agent", "guard", "answer"]:
    """A price check settled the pick -> answer at once, unless the web guardrail still
    has to run (fewer than ENOUGH_MATCHES good matches and no web search yet: measured
    2026-11-24, BC547 skipped it this way). Otherwise the model reads the results."""
    if state["settled"] is None:
        return "agent"
    return "guard" if _needs_guard(state, config) else "answer"


def _needs_guard(state: AgentState, config: RunnableConfig) -> bool:
    """Fewer than ENOUGH_MATCHES good matches, the web allowed and not searched, a call left."""
    few = state["good_matches"] is not None and state["good_matches"] < ENOUGH_MATCHES
    web_ok = config["configurable"]["toolbox"].web_enabled
    return (
        few
        and web_ok
        and not state["web_used"]
        and not state["guarded"]
        and state["calls"] < MAX_TOOL_CALLS
    )


# ===== Graph =====
# The conversations: LangGraph saves each thread's state here after every step (course
# 10. LangGraph/13_memory_saver.py). In RAM, so chats end when the server restarts; the
# search history (web/history.py) is what is kept on disk.
MEMORY = MemorySaver()
# Bounds on that memory (security review, 2026-11-26: on the public site anyone can start
# conversations, and MemorySaver never forgets on its own): at most MAX_THREADS kept,
# and one idle for THREAD_IDLE_S is dropped. A dropped chat still continues: the page's
# server falls back to the stored turns (web/app.py memory_of).
MAX_THREADS = 200
THREAD_IDLE_S = 3600  # one hour
MAX_THREAD_CHARS = 64  # a thread id's length (the page's ids are UUIDs, 36 characters)
_LAST_USED: dict[str, float] = {}  # thread id -> when it was last used (time.monotonic)


def touch_thread(thread: str, now: float | None = None) -> list[str]:
    """Mark a thread as used now, then drop threads idle for THREAD_IDLE_S and, past
    MAX_THREADS, the least recently used ones. Returns the dropped thread ids.
    Side effect: MEMORY shrinks. (The web app refuses ids over MAX_THREAD_CHARS.)"""
    now = time.monotonic() if now is None else now
    _LAST_USED[thread] = now
    dropped = [t for t, used in _LAST_USED.items() if now - used > THREAD_IDLE_S]
    by_age = sorted((t for t in _LAST_USED if t not in dropped), key=_LAST_USED.__getitem__)
    dropped += by_age[: max(0, len(by_age) - MAX_THREADS)]  # the oldest beyond the cap
    for old in dropped:
        _LAST_USED.pop(old, None)
        MEMORY.delete_thread(old)  # the checkpoints and writes saved for that thread_id
    return dropped


@cache
def build_graph():  # returns LangGraph's compiled graph
    """Compile the graph once (see the module docstring for the flow)."""
    graph = StateGraph(AgentState)
    graph.add_node("agent", agent)  # the model chooses the next step
    graph.add_node("tools", tools)  # runs its tool calls under the rules
    graph.add_node("answer", answer)  # code writes the recommendation
    graph.add_edge(START, "agent")  # every question starts with the model
    graph.add_node("guard", guard)  # code's web search when the model skipped it
    # agent -> tools while the model calls tools; -> guard when it answered with few
    # matches and no web search; else -> answer.
    graph.add_conditional_edges(
        "agent", after_agent, {"tools": "tools", "guard": "guard", "answer": "answer"}
    )
    # guard -> agent when the web found products (the model answers again), else -> answer.
    graph.add_conditional_edges("guard", after_guard, {"agent": "agent", "answer": "answer"})
    # tools -> answer when a price check settled the pick (-> guard first if the web
    # guardrail is due), else back to the model.
    graph.add_conditional_edges(
        "tools", after_tools, {"agent": "agent", "guard": "guard", "answer": "answer"}
    )
    graph.add_edge("answer", END)  # one recommendation per question
    return graph.compile(checkpointer=MEMORY)  # thread_id in the config = one conversation


def budget_answer(pick: budget_rule.BudgetPick, request: str, found: list[Found]) -> Answer:
    """The budget rule's pick as the agent's Answer (search/budget.py templates), with
    "price checked just now" when its store page was read during this question."""
    lang = language_of(request)
    text = budget_rule.answer(pick, lang)
    product = pick.best or pick.over
    checked = product is not None and product.url in pick.live_urls
    if checked:
        text += TEMPLATES[lang]["checked"]
    index = next((i for i, f in enumerate(found) if product and f.product.url == product.url), None)
    return Answer(text, f"budget_{pick.budget.intent}", index, product, checked)


def _with_live(product: Product, live: dict[str, Live]) -> Product:
    """The product with the price and stock its page showed now (if it was read)."""
    hit = live.get(product.url)
    if hit is None or not hit.check.read:
        return product
    update: dict[str, Any] = {"price_gel": hit.check.price}
    if hit.check.in_stock is not None:
        update["in_stock"] = hit.check.in_stock
    return product.model_copy(update=update)


async def run_agent(
    request: str,
    *,
    llm: BaseChatModel,
    toolbox: Toolbox,
    time_limit: float = LOOP_TIMEOUT_S,
    live: Any = check_live,
    thread: str | None = None,
    user_text: str | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Answer one question, yielding the events of the module docstring as they happen.

    The user's own budget is parsed by code ("under 2000 GEL", "2000 ლარამდე", "$700";
    never by the model) and becomes a filter: the model's max_price can only lower it.
    live: the live-check function (tests pass a fake). thread: the conversation (chat)
    this question belongs to; None = a one-off question. user_text: what the user typed,
    when `request` is the chat's merged request (agent/chat.py). Side effects: catalog
    searches, page fetches, model calls, at most one web search; the thread's memory.
    """
    if thread is not None:
        touch_thread(thread)  # bounded memory (MAX_THREADS, THREAD_IDLE_S)
    limit = parse_request(request).max_price
    if limit is not None and toolbox.base_filters.max_price is None:
        # The budget range X/2 to X (search/hybrid.py BUDGET_FLOOR), here too: the model's
        # own search queries usually leave the budget words out.
        floor = None if parse_request(request).wants_cheap else limit * BUDGET_FLOOR
        if toolbox.base_filters.min_price is not None:
            floor = toolbox.base_filters.min_price  # the page's own "from" price wins
        toolbox = replace(toolbox, base_filters=replace(
            toolbox.base_filters, max_price=limit, min_price=floor))  # fmt: skip

    # ----- Step 1 (code): the catalog search -----
    started = time.monotonic()
    result, cards = await asyncio.to_thread(toolbox.search, request, toolbox.base_filters)
    good = good_count(result, cards)
    found = [
        Found(c.best, len({o.store for o in c.offers}), c.id, 0, result.good)
        for c in cards[:LIVE_COUNT]
    ]
    yield {"type": "catalog", "good": good, "total": len(cards), "shown": len(found),
           "seconds": round(time.monotonic() - started, 2)}  # fmt: skip

    # ----- Step 2 (code): live prices of the top results, and the budget rule -----
    intent = budget_rule.parse_budget(request)
    usable = result.kind in ("exact", "match", "over_budget")  # real matches (or over budget)
    first_pick = budget_rule.pick([c.best for c in cards], intent) if usable else None
    to_check = [f.product for f in found]
    for extra in (first_pick.best, first_pick.value) if first_pick else ():
        if extra is not None and all(extra.url != p.url for p in to_check):
            to_check.append(extra)  # the budget picks get a live price too
    started = time.monotonic()
    lives = await asyncio.to_thread(live, to_check)
    yield {"type": "live", "results": lives, "seconds": round(time.monotonic() - started, 2)}
    by_url = {x.product.url: x for x in lives}
    checks = {
        i: by_url[f.product.url].check for i, f in enumerate(found) if f.product.url in by_url
    }
    # The model sees the prices and stock the pages show now, not the catalog's.
    found = [replace(f, product=_with_live(f.product, by_url)) for f in found]
    pick_now = None
    if first_pick is not None:  # again with the live prices and stock
        pick_now = budget_rule.pick([_with_live(c.best, by_url) for c in cards], intent)
        if pick_now is not None:
            pick_now.live_urls = {u for u, x in by_url.items() if x.check.read}

    # ----- Step 3: the model loop, with a time limit -----
    graph = build_graph()
    config: RunnableConfig = {
        "configurable": {
            "llm": llm, "toolbox": toolbox,  # read by the nodes; tests pass stubs
            # One conversation per thread_id (course 13_memory_saver.py); a one-off
            # question gets a thread of its own.
            "thread_id": thread or f"once-{uuid.uuid4().hex}",
        },
        "recursion_limit": RECURSION_LIMIT,
    }  # fmt: skip
    state = initial_state(request, toolbox.base_filters.max_price, found=found, checks=checks,
                          good=good, budget=pick_now)  # fmt: skip
    intro = state["messages"][-1]
    intro.id = f"intro-{uuid.uuid4().hex}"  # this turn's messages start here (remember_turn)
    earlier = (await graph.aget_state(config)).values.get("messages")
    if earlier:
        # A chat's next turn: the checkpointer has the system prompt and the earlier turns;
        # send only the new message, and start this turn's lists over.
        state["messages"] = [intro]
        state["found"], state["checks"] = Reset(state["found"]), Reset(state["checks"])
    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

    async def pump() -> None:
        """Run the graph and pass its events on (stream_mode="custom": what the nodes
        send through get_stream_writer()). Its own task, so the time limit can stop it."""
        try:
            async for event in graph.astream(state, config, stream_mode="custom"):
                await queue.put(("event", event))
            await queue.put(("done", None))
        except AgentFallback as e:
            await queue.put(("fallback", str(e)))
        except Exception as e:  # noqa: BLE001 - handed to the reader, which re-raises it
            await queue.put(("error", e))

    task = asyncio.create_task(pump())
    deadline = time.monotonic() + time_limit
    stop: str | None = None
    model_failed = False  # the model itself errored (Gemini 503, Ollama down): don't call it again
    answered: Answer | None = None
    try:
        while True:
            try:
                kind, value = await asyncio.wait_for(
                    queue.get(), max(deadline - time.monotonic(), 0.01)
                )
            except TimeoutError:
                stop = f"the model loop passed {time_limit:g} s"
                break
            if kind == "event":
                if value["type"] == "answer":
                    answered = value["answer"]
                yield value
            elif kind == "done":
                break
            elif kind == "fallback":
                stop = value
                break
            else:
                # The model (or a node) raised: Gemini busy (503), a rejected key, Ollama
                # down. The person still gets an answer: the fixed pipeline below picks from
                # the catalog results code already has. The reason goes to the server's log.
                log.warning("agent model failed: %s: %s", type(value).__name__, value)
                stop, model_failed = f"the model failed ({type(value).__name__})", True
                break
    finally:
        task.cancel()  # stops the model if it is still thinking (a new search, the limit)

    if stop is None and answered is not None:
        await remember_turn(graph, config, intro.id, user_text or request, request, answered)
        return

    # ----- Fallback: the fixed pipeline answers -----
    yield {"type": "fallback", "reason": stop}
    log.info("agent fallback: %s", stop)
    if pick_now is not None:
        answer_ = budget_answer(pick_now, request, found)
    else:
        products = [_with_live(f.product, by_url) for f in found]
        picked = (
            await structured_pick_async(llm, request, products, [f.stores for f in found])
            if products and not model_failed  # a model that just failed isn't asked again
            else None
        )
        if picked is not None and picked.index is not None:
            answer_ = Answer(picked.text, picked.reason, picked.index, products[picked.index],
                             products[picked.index].url in by_url)  # fmt: skip
        elif picked is None and found and found[0].good:
            # The model failed too (Gemini busy with a 503, Ollama gone mid-run): code picks
            # the best-ranked real match with the strongest reason it can prove, instead of
            # claiming that nothing fits (seen in the Render simulation, 2026-11-26).
            stores = [f.stores for f in found]
            reason = proven_reason(0, request, products, stores, cheapest_ok=True)
            text = format_pick(request, reason, 1, products[0], found[0].stores)
            answer_ = Answer(text, reason, 0, products[0], products[0].url in by_url)
        else:
            text = picked.text if picked else TEMPLATES[language_of(request)]["none_fits"]
            answer_ = Answer(text, picked.reason if picked else "none_fits", None, None, False)
    await remember_turn(graph, config, intro.id, user_text or request, request, answer_)
    yield {"type": "answer", "answer": answer_, "found": found, "budget": pick_now}


async def remember_turn(
    graph: Any, config: RunnableConfig, intro_id: str, user_text: str, request: str, answer: Answer
) -> None:
    """Keep this turn in the thread's memory as what was asked and what was answered.

    The turn's working messages (the results list, tool calls and their results) are
    removed with RemoveMessage (add_messages deletes them) and replaced by two short
    ones, so the next turn's prompt stays small: the model reads ~35-40 tokens/s on the
    laptop CPU, and Ollama's context is 4,096 tokens. Also after a fallback, whose answer
    came from outside the graph. Side effect: updates the checkpointer's state.
    """
    messages = (await graph.aget_state(config)).values.get("messages", [])
    start = next((i for i, m in enumerate(messages) if m.id == intro_id), len(messages))
    update: list[Any] = [RemoveMessage(id=m.id) for m in messages[start:]]
    if not any(isinstance(m, SystemMessage) for m in messages[:start]):
        update.insert(0, SystemMessage(AGENT_PROMPT))  # stopped before the first step
    update += [HumanMessage(user_text), AIMessage(answer.text)]
    await graph.aupdate_state(
        config, {"messages": update, "request": request, "answer": answer}, as_node="answer"
    )
