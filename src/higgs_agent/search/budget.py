"""Budget-aware picking: the best product the user's money buys, not just the cheapest.

"under X" / "X-მდე" means X is the user's budget: they want the BEST product within it.

  1. Intent (parse_budget): "under / up to / for / max / best ... under X", "X ლარამდე",
     "მაქსიმუმ X" -> best_within; "around / about X", "დაახლოებით X" -> around (best
     within X + 10%, said in the answer); "cheap", "cheapest", "იაფი", "ყველაზე იაფი" ->
     cheapest; no budget and no cheap words -> best_match (the agent's usual pick).
  2. Currency: ₾/GEL/lari/ლარი, $/USD/dollar/დოლარი, €/EUR/euro/ევრო; a number without one
     is GEL. Converted with the National Bank of Georgia's official rate, fetched nightly
     (`higgs rates`) and cached in data/rates.json; if a fetch fails, the last good rate
     (and its date) is used.
  3. Picking (pick): only in-stock-or-unknown, new items (used / refurbished / open box
     only when the request asks for used), with a known price within the limit.
       - GPUs and CPUs: the highest performance score (catalog/performance.py); scores
         within 5% count as equal and the cheaper wins; the same chip from different
         brands: the cheaper one. "Best value": the highest score per lari among those
         with at least 80% of the best one's score.
       - Monitors, SSDs, RAM: key specs in order (monitors: resolution, refresh rate,
         panel; SSDs: capacity, speed; RAM: capacity, speed); the answer says which
         spec decided.
       - Nothing within the budget: say so, with the cheapest option and how far over.
  4. The answer sentences come from Georgian / English templates (TEMPLATES).

Pipeline position: catalog -> [search] -> agent (its answer for budget requests).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import requests

from higgs_agent.catalog.models import Product
from higgs_agent.catalog.normalize import display_name, parse_price
from higgs_agent.catalog.performance import Score, score_of
from higgs_agent.config import DATA_DIR, user_agent

log = logging.getLogger(__name__)

Intent = Literal["best_within", "around", "cheapest", "best_match"]
AROUND_SLACK = 0.10  # "around X" allows up to 10% over X
NEAR_SCORE = 0.95  # scores within 5% of the best count as equal: the cheaper one wins
VALUE_FLOOR = 0.80  # "best value" needs at least 80% of the best one's score

# ===== Exchange rates (National Bank of Georgia) =====
RATES_FILE = DATA_DIR / "rates.json"
NBG_URL = "https://nbg.gov.ge/gw/api/ct/monetarypolicy/currencies/en/json/"


@dataclass(frozen=True)
class Rates:
    """GEL per unit of each currency, and the date the National Bank set them."""

    usd: float
    eur: float
    date: str  # YYYY-MM-DD the rate is valid from


# Used only if no rate was ever fetched: the official rates valid from 2026-11-21.
SEED_RATES = Rates(usd=2.5926, eur=2.8423, date="2026-11-21")


def fetch_rates(timeout: float = 15) -> Rates:
    """Today's official USD and EUR rates from the National Bank of Georgia's API.

    Raises on any network or format problem. Side effect: one HTTPS request.
    """
    response = requests.get(
        NBG_URL, params={"currencies": "USD,EUR"}, timeout=timeout,
        headers={"User-Agent": user_agent()},
    )  # fmt: skip
    response.raise_for_status()
    day = response.json()[0]
    by_code = {c["code"]: c["rate"] / c["quantity"] for c in day["currencies"]}
    return Rates(usd=float(by_code["USD"]), eur=float(by_code["EUR"]), date=day["date"][:10])


def load_rates(path: Path = RATES_FILE) -> Rates:
    """The last fetched rates from data/rates.json, else SEED_RATES. Never raises."""
    try:
        data = json.loads(path.read_text())
        return Rates(usd=data["usd"], eur=data["eur"], date=data["date"])
    except (OSError, ValueError, KeyError, TypeError):
        return SEED_RATES


def update_rates(path: Path = RATES_FILE, fetch=fetch_rates) -> tuple[Rates, bool]:
    """Fetch and cache today's rates; on failure keep the last good ones.

    Returns (rates in use, whether the fetch worked). Side effects: a request; writes
    data/rates.json. Run by the nightly job (`higgs rates`).
    """
    try:
        rates = fetch()
    except Exception as e:  # noqa: BLE001 - any failure: keep the last good rate
        log.warning("exchange rates not updated (%s); using the last good ones", e)
        return load_rates(path), False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**rates.__dict__, "fetched_at": datetime.now(UTC).isoformat()}))
    return rates, True


# ===== Intent and amount =====
_NUMBER = r"(\d{1,3}(?:[ ,]\d{3})+(?:\.\d+)?|\d+(?:[.,]\d+)?)"
_CURRENCY = {
    "GEL": r"₾|gel\b|lari\b|ლარ[ა-ჰ]*",
    "USD": r"\$|usd\b|dollars?\b|დოლარ[ა-ჰ]*",
    "EUR": r"€|eur\b|euros?\b|ევრო[ა-ჰ]*",
}
_ANY_CURRENCY = "|".join(f"(?:{p})" for p in _CURRENCY.values())
_SYMBOL = {"GEL": "₾", "USD": "$", "EUR": "€"}
# Words before the amount, and what they mean.
_CUES = (
    r"under|below|less than|cheaper than|max(?:imum)?|up to|at most|within|budget(?: of)?|"
    r"(?:i )?have|i've got|ბიუჯეტი|"  # "i have 1000" (chat drops "i" as a filler word)
    r"for|around|about|approximately|approx\.?|roughly|~|<=?|მაქსიმუმ|დაახლოებით|დაახ\.?|"
    r"მდე"
)
_AROUND = re.compile(
    r"\b(?:around|about|approximately|approx|roughly)\b|~|დაახლოებით|დაახ", re.IGNORECASE
)
_CHEAP = re.compile(r"\bcheap(?:est)?\b|იაფი|იაფიანი", re.IGNORECASE)
_USED = re.compile(r"\bused\b|second.?hand|\brefurbished\b|მეორად", re.IGNORECASE)

# Units that make a number a spec, not a price ("32GB", "65 W", "144Hz", "27 inch").
_UNITS = r"(?:[kmgt]?b\b|w\b|v\b|[kmg]?hz\b|mm\b|cm\b|m\b|inch|\"|%|mah\b|pin\b|x\b)"

# The amount: "$700", "€300" (symbol first), or "700 $", "2000 GEL", "300 euro",
# "2000 ლარამდე" (currency after), each with an optional cue word in front.
_AMOUNT_PATTERNS = [
    re.compile(rf"(?:(?P<cue>{_CUES})\s*:?\s*)?(?P<sym>[$€₾])\s*{_NUMBER}", re.IGNORECASE),
    re.compile(
        rf"(?:(?P<cue>{_CUES})\s*:?\s*)?{_NUMBER}\s*(?P<cur>{_ANY_CURRENCY})(?:\s*-?მდე)?",
        re.IGNORECASE,
    ),
    # No currency: needs a cue, and no unit after the number ("up to 32GB", "max 65 W"
    # are specs; "მაქსიმუმ 1500 RTX 4060" is a budget). "-მდე" after the number is a cue.
    re.compile(rf"(?P<cue>{_CUES})\s*:?\s*{_NUMBER}(?![\d.,]*\s?{_UNITS})", re.IGNORECASE),
    re.compile(rf"{_NUMBER}\s*-?(?P<cue>მდე)", re.IGNORECASE),
]


@dataclass
class Budget:
    """What the request says about money."""

    intent: Intent
    amount: float | None = None  # as stated, in `currency`
    currency: str = "GEL"
    amount_gel: float | None = None  # the stated amount in GEL
    limit_gel: float | None = None  # what counts as within budget (around: +10%)
    rate_date: str | None = None  # the NBG rate's date, when a conversion was needed
    used_ok: bool = False  # the request asks for used items
    span: tuple[int, int] | None = None  # where the budget phrase is in the text

    @property
    def stated(self) -> str:
        """The amount as the user wrote it, e.g. "2,000 $"."""
        return f"{self.amount:,.0f} {_SYMBOL[self.currency]}" if self.amount is not None else ""


def parse_budget(text: str, rates: Rates | None = None) -> Budget:
    """The request's budget intent, amount and currency (module docstring, steps 1-2).

    "best GPU under 2000 GEL" -> best_within 2000 GEL; "RTX under 700$" -> best_within
    700 USD (in GEL at the NBG rate); "cheapest GPU" -> cheapest, no amount.
    """
    used_ok = bool(_USED.search(text))
    cheap = bool(_CHEAP.search(text))
    for pattern in _AMOUNT_PATTERNS:
        for match in pattern.finditer(text):
            groups = match.groupdict()
            amount = _number_of(match)
            if amount is None or amount <= 0:
                continue
            cue = (groups.get("cue") or "").lower()
            currency = _currency_of(groups.get("sym") or groups.get("cur") or "")
            # "for" without a currency is only a budget for a plausible price ("SSD for 2
            # laptops" is not a 2 GEL budget).
            stated_currency = groups.get("cur") or groups.get("sym")
            if cue == "for" and not stated_currency and amount < 50:
                continue
            rate = rates or load_rates()
            per_gel = {"GEL": 1.0, "USD": rate.usd, "EUR": rate.eur}[currency]
            amount_gel = round(amount * per_gel, 2)
            around = bool(_AROUND.search(cue)) or bool(_AROUND.search(text[: match.start()][-30:]))
            intent: Intent = "cheapest" if cheap else "around" if around else "best_within"
            limit = round(amount_gel * (1 + AROUND_SLACK), 2) if intent == "around" else amount_gel
            return Budget(
                intent, amount, currency, amount_gel, limit,
                rate.date if currency != "GEL" else None, used_ok, match.span(),
            )  # fmt: skip
    return Budget("cheapest" if cheap else "best_match", used_ok=used_ok)


def _number_of(match: re.Match[str]) -> float | None:
    """The amount in a budget match (the one unnamed number group)."""
    numbers = [g for i, g in enumerate(match.groups(), start=1) if g and i not in _named(match)]
    return parse_price(numbers[0]) if numbers else None


def _named(match: re.Match[str]) -> set[int]:
    """Group numbers that are named groups (cue, sym, cur), not the number."""
    return set(match.re.groupindex.values())


def _currency_of(marker: str) -> str:
    """GEL / USD / EUR for a currency marker ("$", "euro", "ლარამდე"); GEL if none."""
    for code, pattern in _CURRENCY.items():
        if marker and re.fullmatch(f"(?:{pattern}).*", marker.lower()):
            return code
    return "GEL"


# ===== Specs for categories without a score table =====
_RESOLUTION_WORDS = [
    (r"\b(?:8k)\b", 7680 * 4320), (r"\b(?:5k)\b", 5120 * 2880),
    (r"\b(?:4k|uhd|2160p)\b", 3840 * 2160), (r"\b(?:wqhd|qhd|2k|1440p)\b", 2560 * 1440),
    (r"\b(?:fhd|full ?hd|1080p)\b", 1920 * 1080), (r"\bhd\b|\b720p\b", 1366 * 768),
]  # fmt: skip
_PANELS = {"oled": 4, "ips": 3, "va": 2, "tn": 1}


def _text(p: Product) -> str:
    """Name and spec values in one lowercase string."""
    return (p.name + " " + " ".join(f"{k} {v}" for k, v in p.specs.items())).lower()


def _monitor_specs(p: Product) -> tuple[tuple[str, float], ...]:
    """(resolution in pixels, refresh rate in Hz, panel rank), each named."""
    text = _text(p)
    pixels = 0.0
    if m := re.search(r"(\d{3,4})\s*[x×*]\s*(\d{3,4})", text):
        pixels = float(int(m.group(1)) * int(m.group(2)))
    else:
        pixels = next((float(v) for pat, v in _RESOLUTION_WORDS if re.search(pat, text)), 0.0)
    hz = max((float(h) for h in re.findall(r"(\d{2,3})\s*hz", text)), default=0.0)
    panel = max((float(r) for w, r in _PANELS.items() if re.search(rf"\b{w}\b", text)), default=0.0)
    return (("resolution", pixels), ("refresh rate", hz), ("panel", panel))


def _ssd_specs(p: Product) -> tuple[tuple[str, float], ...]:
    """(capacity in GB, speed rank), each named. Speed: MB/s, else NVMe generation."""
    text = _text(p)
    gb = 0.0
    if m := re.search(r"(\d+(?:\.\d+)?)\s*tb\b", text):
        gb = float(m.group(1)) * 1000
    elif m := re.search(r"(\d{3,4})\s*gb\b", text):
        gb = float(m.group(1))
    speed = max(
        (float(s.replace(",", "")) for s in re.findall(r"(\d[\d,]{2,5})\s*mb/s", text)), default=0.0
    )
    if not speed:
        speed = (
            7000.0
            if "gen5" in text or "pcie 5" in text
            else 5000.0
            if "gen4" in text or "pcie 4" in text
            else 3000.0
            if "nvme" in text
            else 500.0
            if "sata" in text
            else 0.0
        )
    return (("capacity", gb), ("speed", speed))


def _ram_specs(p: Product) -> tuple[tuple[str, float], ...]:
    """(capacity in GB, speed in MHz), each named. "2x16GB" counts 32."""
    text = _text(p)
    gb = 0.0
    if m := re.search(r"(\d)\s*x\s*(\d{1,3})\s*gb", text):
        gb = float(int(m.group(1)) * int(m.group(2)))
    elif m := re.search(r"(\d{1,3})\s*gb", text):
        gb = float(m.group(1))
    mhz = max((float(s) for s in re.findall(r"(\d{4})\s*(?:mhz|mt/s)", text)), default=0.0)
    return (("capacity", gb), ("speed", mhz))


def spec_key(p: Product) -> tuple[tuple[str, float], ...] | None:
    """The comparable specs of a monitor, SSD or RAM module; None for other products."""
    if p.subcategory == "monitor":
        return _monitor_specs(p)
    if p.subcategory == "storage" and re.search(r"\bssd\b|nvme|m\.2", p.name, re.IGNORECASE):
        return _ssd_specs(p)
    if p.subcategory == "ram":
        return _ram_specs(p)
    return None


# ===== Picking =====
@dataclass
class BudgetPick:
    """What the budget rule chose (module docstring, step 3)."""

    budget: Budget
    best: Product | None = None  # best within budget (cheapest mode: the cheapest)
    best_score: Score | None = None
    value: Product | None = None  # best value, when it isn't the same product
    value_score: Score | None = None
    decided_by: str | None = None  # "performance", "refresh rate", ... or "price"
    detail: str = ""  # e.g. "144 Hz vs 75 Hz"
    over: Product | None = None  # nothing within budget: the cheapest option
    candidates: list[Product] = field(default_factory=list)  # what was compared
    live_urls: set[str] = field(default_factory=set)  # pages read live (the agent fills it)


def eligible(p: Product, budget: Budget) -> bool:
    """In stock (or unknown), new (unless used was asked for), with a known price."""
    if p.in_stock is False or p.price_gel is None:
        return False
    return budget.used_ok or p.condition in (None, "new")


def pick(products: list[Product], budget: Budget) -> BudgetPick | None:
    """Apply the budget rule to the search's products (all good matches, not just the
    first five); None when the rule has nothing to say (best_match intent, or no
    product it can compare), so the agent's usual pick stands."""
    if budget.intent == "best_match":
        return None
    pool = [p for p in products if eligible(p, budget)]
    within = [p for p in pool if budget.limit_gel is None or p.price_gel <= budget.limit_gel]
    if not within:
        # Nothing fits: the cheapest option, and how far over it is.
        cheapest = min(pool, key=lambda p: p.price_gel, default=None)
        return BudgetPick(budget, over=cheapest, candidates=pool) if cheapest else None
    if budget.intent == "cheapest":
        # "cheapest GPU": among real chips when the results have any (not a GPU holder).
        chips = [p for p in within if score_of(p)] or within
        best = min(chips, key=lambda p: (p.price_gel, p.id))
        return BudgetPick(budget, best=best, decided_by="price", candidates=within)

    # GPUs and CPUs: performance scores.
    scored = [(p, s) for p in within if (s := score_of(p))]
    if scored:
        cheapest_per_chip: dict[str, tuple[Product, Score]] = {}
        for p, s in sorted(scored, key=lambda x: (x[0].price_gel, x[0].id)):
            cheapest_per_chip.setdefault(s.chip, (p, s))  # same chip: the cheaper brand
        options = list(cheapest_per_chip.values())
        top = max(s.score for _, s in options)
        # Within 5% of the top score counts as equal: the cheapest of those wins.
        best, best_s = min(((p, s) for p, s in options if s.score >= NEAR_SCORE * top),
                           key=lambda x: (x[0].price_gel, -x[1].score))  # fmt: skip
        value, value_s = max(((p, s) for p, s in options if s.score >= VALUE_FLOOR * best_s.score),
                             key=lambda x: (x[1].score / x[0].price_gel, -x[0].price_gel))  # fmt: skip
        same = value.id == best.id
        return BudgetPick(
            budget, best, best_s, None if same else value, None if same else value_s,
            "performance", f"{best_s.chip}: {best_s.score}", candidates=[p for p, _ in options],
        )  # fmt: skip

    # Monitors, SSDs, RAM: the key specs, in order; equal specs -> the cheaper.
    specced = [(p, k) for p in within if (k := spec_key(p)) and any(v for _, v in k)]
    if specced:
        ranked = sorted(
            specced, key=lambda x: (tuple(-v for _, v in x[1]), x[0].price_gel, x[0].id)
        )
        best, best_k = ranked[0]
        decided, detail = "price", ""
        for other, other_k in ranked[1:]:
            # The first spec where the winner beats the next different product.
            diff = next(
                ((n, a, b) for (n, a), (_, b) in zip(best_k, other_k, strict=True) if a != b), None
            )
            if diff:
                decided, detail = (
                    diff[0],
                    f"{_spec_text(diff[0], diff[1])} vs {_spec_text(diff[0], diff[2])}",
                )
                break
        return BudgetPick(
            budget, best, decided_by=decided, detail=detail, candidates=[p for p, _ in specced]
        )
    return None


def _spec_text(name: str, value: float) -> str:
    """A spec value for the answer: "144 Hz", "2560×1440", "1 TB", "IPS"."""
    if name == "refresh rate":
        return f"{value:.0f} Hz"
    if name == "resolution":
        widths = {7680 * 4320: "7680×4320", 5120 * 2880: "5120×2880", 3840 * 2160: "3840×2160",
                  2560 * 1440: "2560×1440", 1920 * 1080: "1920×1080", 1366 * 768: "1366×768"}  # fmt: skip
        return widths.get(int(value), f"{value / 1e6:.1f} MP")
    if name == "panel":
        return {4: "OLED", 3: "IPS", 2: "VA", 1: "TN"}.get(int(value), "?")
    if name == "capacity":
        return f"{value / 1000:g} TB" if value >= 1000 else f"{value:.0f} GB"
    if name == "speed":
        return f"{value:.0f} MB/s" if value >= 1000 else f"{value:.0f}"
    return f"{value:g}"


# ===== The answer =====
TEMPLATES: dict[str, dict[str, str]] = {
    "en": {
        "converted": "{stated} ≈ {gel} (National Bank of Georgia rate of {date}).",
        "around": " Allowing up to 10% over {gel}.",
        "best": "Best within your budget: {name}, {price} at {store}.",
        "best_perf": " It has the highest performance score within your budget ({chip}; {baseline} = 100).",
        "best_spec": " Decided by {spec}: {detail}.",
        "cheapest": "Cheapest: {name}, {price} at {store}.",
        "value": " Best value: {name}, {price} at {store}: {saving} cheaper for {share}% of the performance.",
        "over": "Nothing in stock fits {limit}. The cheapest option is {name}, {price} at {store}: {diff} over.",
        "over_around": " It is {pct}% over your stated amount, within the 10% allowed.",
    },
    "ka": {
        "converted": "{stated} ≈ {gel} (საქართველოს ეროვნული ბანკის კურსი, {date}).",
        "around": " დასაშვებია {gel}-ზე მაქსიმუმ 10%-ით მეტი.",
        "best": "საუკეთესო თქვენს ბიუჯეტში: {name}, {price}, {store}.",
        "best_perf": " თქვენს ბიუჯეტში მას აქვს ყველაზე მაღალი წარმადობის ქულა ({chip}; {baseline} = 100).",
        "best_spec": " გადამწყვეტი იყო {spec}: {detail}.",
        "cheapest": "ყველაზე იაფი: {name}, {price}, {store}.",
        "value": " საუკეთესო ფასი/ხარისხი: {name}, {price}, {store}: {saving}-ით იაფია და აქვს წარმადობის {share}%.",
        "over": "მარაგში {limit}-მდე ვერაფერი მოიძებნა. ყველაზე იაფი ვარიანტია {name}, {price}, {store}: {diff}-ით მეტი.",
        "over_around": " ეს თქვენს მითითებულ თანხაზე {pct}%-ით მეტია, დასაშვები 10%-ის ფარგლებში.",
    },
}  # fmt: skip
_SPEC_KA = {"resolution": "გარჩევადობა", "refresh rate": "განახლების სიხშირე", "panel": "პანელის ტიპი",
            "capacity": "მოცულობა", "speed": "სიჩქარე"}  # fmt: skip


def money(value: float) -> str:
    """A GEL amount as "1,649.00 ₾"."""
    return f"{value:,.2f} ₾"


def answer(result: BudgetPick, lang: Literal["en", "ka"]) -> str:
    """The budget pick as sentences in the request's language (TEMPLATES)."""
    words = TEMPLATES[lang]
    b = result.budget
    parts = []
    if b.currency != "GEL" and b.amount_gel is not None:
        parts.append(
            words["converted"].format(stated=b.stated, gel=money(b.amount_gel), date=b.rate_date)
        )
    if result.over is not None:
        o = result.over
        parts.append(words["over"].format(limit=money(b.limit_gel or 0), name=display_name(o.name),
                                          price=money(o.price_gel), store=o.store,
                                          diff=money(o.price_gel - (b.limit_gel or 0))))  # fmt: skip
        return " ".join(parts)
    best = result.best
    assert best is not None
    if b.intent == "cheapest":
        parts.append(
            words["cheapest"].format(
                name=display_name(best.name), price=money(best.price_gel), store=best.store
            )
        )
        return " ".join(parts)
    text = words["best"].format(
        name=display_name(best.name), price=money(best.price_gel), store=best.store
    )
    if result.decided_by == "performance" and result.best_score:
        baseline = "GeForce RTX 4060" if result.best_score.kind == "gpu" else "AMD Ryzen 5 5600"
        chip = f"{result.best_score.chip} = {result.best_score.score}"
        text += words["best_perf"].format(chip=chip, baseline=baseline)
    elif result.decided_by and result.decided_by != "price":
        spec = (
            _SPEC_KA.get(result.decided_by, result.decided_by)
            if lang == "ka"
            else result.decided_by
        )
        text += words["best_spec"].format(spec=spec, detail=result.detail)
    if result.value is not None and result.value_score and result.best_score:
        v = result.value
        text += words["value"].format(
            name=display_name(v.name), price=money(v.price_gel), store=v.store,
            saving=money(best.price_gel - v.price_gel),
            share=round(100 * result.value_score.score / result.best_score.score),
        )  # fmt: skip
    if b.intent == "around" and b.amount_gel:
        text += words["around"].format(gel=money(b.amount_gel))
        if best.price_gel > b.amount_gel:
            text += words["over_around"].format(
                pct=round(100 * (best.price_gel / b.amount_gel - 1))
            )
    parts.append(text)
    return " ".join(parts)


# ===== From a request =====
BUDGET_POOL = 240  # products ranked for the rule: every good match, not just the first five


def pick_for_request(conn, request: str, *, filters=None, vectors="auto") -> BudgetPick | None:
    """The budget rule for a request, straight from the catalog (used by the agent and
    `higgs eval-budget`).

    Ranks up to BUDGET_POOL hits like the web page, takes each product's best offer (its
    card's cheapest in-stock store) and applies pick(). Relaxed answers other than "over
    budget" (closest words, other filters) aren't real matches: no budget pick then.
    Read-only (plus one embedding call when the vector index is used).
    """
    from higgs_agent.catalog.grouping import group_products  # here: grouping imports db
    from higgs_agent.search.hybrid import hybrid_search

    budget = parse_budget(request)
    if budget.intent == "best_match":
        return None
    result = hybrid_search(conn, request, filters=filters, limit=BUDGET_POOL, vectors=vectors)
    if result.kind not in ("exact", "match", "over_budget"):
        return None
    cards = group_products(conn, [(h.product, h.signals) for h in result.hits])
    return pick([c.best for c in cards], budget)
