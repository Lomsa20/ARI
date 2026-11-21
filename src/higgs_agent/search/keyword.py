"""Keyword search over the catalog: exact part numbers first, then full-text (FTS5) search.

How a request like "RTX 4060 under 1200 GEL" is searched:
  1. parse_request(): split it into a budget (1200), keywords (rtx, 4060) and part
     numbers ("RTX4060", via catalog/normalize.query_part_numbers).
  2. Exact part-number hits: products whose part_numbers_normalized contain one of the
     codes. Embeddings (M2) can't tell 2N2222 from 2N2907, so exact matching decides these.
  3. Full-text hits: products whose name, brand, part numbers or specs contain EVERY
     keyword (FTS5 "AND" query, ranked by BM25). These plus the exact hits are the
     "good matches".
  4. If there are no good matches and the request has at least 3 keywords, products that
     match all keywords but one are returned as "partial matches" (closest results).
     Shorter requests get no partial matches: for "Arduino Uno", a product matching only
     "uno" (a UGREEN Uno charger) would be noise, not a near miss.

Used by `higgs find` (find.py). In milestone M2, search/hybrid.py adds vector search and
fuses it with these results.
Pipeline position: scrape -> catalog -> [search] -> agent.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

from higgs_agent.catalog.db import row_to_product
from higgs_agent.catalog.models import Product
from higgs_agent.catalog.normalize import parse_price, query_part_numbers

# Words that carry no product meaning ("cheap RTX 4060 for gaming" -> rtx, 4060, gaming).
STOPWORDS = {
    "a", "an", "and", "or", "the", "for", "with", "of", "to", "in", "on", "my", "me", "i",
    "need", "want", "looking", "buy", "cheap", "cheapest", "best", "good", "some", "any",
    "price", "prices", "gel", "lari", "please", "under", "below", "max", "up",
    "და", "ან", "მინდა", "მჭირდება", "იაფი", "კარგი", "ფასი", "ფასები", "ლარი", "ლარამდე",
}  # fmt: skip
# Georgian endings removed before prefix matching, so "ლეპტოპი" (a laptop) also finds
# "ლეპტოპის" (of a laptop) and "ლეპტოპები" (laptops). Longest first.
_KA_ENDINGS = sorted(
    ["ებისთვის", "ისთვის", "ებიდან", "ებთან", "ებში", "ებზე", "ებით", "ების", "ებს", "ები",
     "იდან", "ით", "ის", "ში", "ზე", "ად", "ს", "ი", "ა", "ო", "ე"],
    key=len,
    reverse=True,
)  # fmt: skip
_GEORGIAN = re.compile(r"[ა-ჿ]")  # Georgian (Mkhedruli) letters
# A price in a request: "1500", "1500.50", "1 500" or "1,500" (thousands separators only
# before groups of exactly 3 digits). Spaces are allowed ONLY that way, so in
# "RTX 4060 1500 ლარამდე" the number is 1500, not "4060 1500".
_NUMBER = r"(\d{1,3}(?:[ .,]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)"
# Budget phrases. English: "under 150 GEL", "max 150", "up to 150₾", "< 150".
# Georgian: "150 ლარამდე" / "150₾-მდე" ("up to 150"), "მაქსიმუმ 150" ("at most 150").
_BUDGET_PATTERNS = [
    re.compile(
        r"(?:under|below|less than|cheaper than|max(?:imum)?|up to|at most|budget(?: of)?|<=?)"
        # After the number: a currency, or at least no unit letters ("up to 32GB" and
        # "max 65W" are specs, not budgets; [\d.,]* stops "3" in "32GB" from matching).
        rf"\s*:?\s*{_NUMBER}(?:\s*(?:gel|₾|lari|ლარი?)|(?![\d.,]*[a-z%]))",
        re.IGNORECASE,
    ),
    re.compile(rf"{_NUMBER}\s*(?:₾|gel|ლარ[ა-ჰ]*?)?\s*-?მდე", re.IGNORECASE),
    re.compile(rf"მაქსიმუმ\s*{_NUMBER}", re.IGNORECASE),
]


@dataclass
class ParsedRequest:
    """A plain-language request split into what the search needs."""

    text: str  # the original request
    search_text: str  # the request without its budget phrase (what web search should send)
    keywords: list[str]  # lowercase words, stopwords and the budget phrase removed
    part_numbers: list[str]  # normalized codes, e.g. ["ESP32WROOM32"]
    max_price: float | None  # budget in GEL, if the request names one


@dataclass
class SearchResult:
    """What search_catalog() found."""

    good: list[Product] = field(default_factory=list)  # exact part numbers + all-keyword hits
    partial: list[Product] = field(default_factory=list)  # all-but-one-keyword hits
    exact_part_numbers: int = 0  # how many of `good` are exact part-number matches


def parse_request(text: str) -> ParsedRequest:
    """Split a request into keywords, part numbers and a GEL budget.

    "ESP32-WROOM-32 under 30 GEL" -> keywords [esp32, wroom, 32], part numbers
    ["ESP32WROOM32"], max_price 30.0.
    """
    # Step 1: find and remove the budget phrase, so "150" isn't searched as a keyword.
    max_price = None
    rest = text
    for pattern in _BUDGET_PATTERNS:
        if match := pattern.search(rest):
            max_price = parse_price(match.group(1))
            rest = rest[: match.start()] + " " + rest[match.end() :]
            break
    # Step 2: keywords = words (any script) minus stopwords. \w+ splits "ESP32-WROOM-32"
    # into esp32, wroom, 32, the same way the FTS5 tokenizer split the product names.
    # Single letters ("Gaming X") are dropped; single digits ("Raspberry Pi 5") are kept.
    words = [
        w
        for w in re.findall(r"\w+", rest.lower())
        if w not in STOPWORDS and (len(w) > 1 or w.isdigit())
    ]
    return ParsedRequest(
        text=text,
        search_text=" ".join(rest.split()),
        keywords=list(dict.fromkeys(words)),
        part_numbers=query_part_numbers(rest),
        max_price=max_price,
    )


def _fts_term(word: str) -> str:
    """One FTS5 search term: quoted (so words like AND/OR are literal) and prefix-matched.

    "lapto" matches "laptop" and "laptops"; Georgian words lose their ending first.
    """
    if _GEORGIAN.search(word):
        for ending in _KA_ENDINGS:
            if word.endswith(ending) and len(word) - len(ending) >= 3:
                word = word[: -len(ending)]
                break
    word = word.replace('"', "")
    return f'"{word}"*'


def _glued_variants(keywords: list[str], part_numbers: list[str]) -> list[list[str]]:
    """Keyword lists where neighbouring words that form a part number are glued together.

    Stores write codes both ways: "RTX 4060" and "RTX4060" (one word in the index).
    For keywords [msi, rtx, 4060] and the code RTX4060 this returns
    [["msi"*, "rtx4060"*]]: the glued code replaces only the words it was built from,
    so the other keywords ("msi") are still required.
    """
    variants = []
    for code in (c.lower() for c in part_numbers):
        for start in range(len(keywords)):
            joined = ""
            for end in range(start, len(keywords)):
                joined += keywords[end]
                if joined == code and end > start:  # built from 2+ words
                    rest = keywords[:start] + keywords[end + 1 :]
                    variants.append([f'"{code}"*'] + [_fts_term(w) for w in rest])
                if len(joined) >= len(code):
                    break
    return variants


def _filters(max_price: float | None) -> tuple[str, list[float]]:
    """SQL conditions every result must meet: in scope, not out of stock, within the budget.

    Products with an unknown price are left out when there is a budget, because we can't
    promise they fit it. Off-topic products (category out_of_scope) are never shown.
    """
    sql = "p.category != 'out_of_scope' AND (p.in_stock IS NULL OR p.in_stock = 1)"
    args: list[float] = []
    if max_price is not None:
        sql += " AND p.price_gel IS NOT NULL AND p.price_gel <= ?"
        args.append(max_price)
    return sql, args


def search_catalog(
    conn: sqlite3.Connection, request: str | ParsedRequest, *, limit: int = 10
) -> SearchResult:
    """Search the catalog for a request (steps in the module docstring).

    Returns up to `limit` good matches: exact part-number hits first (cheapest first),
    then all-keyword hits ranked by BM25 relevance. If there are no good matches,
    `partial` holds up to `limit` all-but-one-keyword hits instead. Read-only.
    """
    parsed = parse_request(request) if isinstance(request, str) else request
    where, args = _filters(parsed.max_price)
    result = SearchResult()
    seen: set[str] = set()

    # Step 1: exact part numbers. json_each() unpacks the JSON list column into rows.
    if parsed.part_numbers:
        marks = ",".join("?" * len(parsed.part_numbers))
        rows = conn.execute(
            f"""SELECT p.* FROM products p
                WHERE EXISTS (SELECT 1 FROM json_each(p.part_numbers_normalized)
                              WHERE value IN ({marks}))
                  AND {where}
                ORDER BY p.price_gel IS NULL, p.price_gel LIMIT ?""",
            [*parsed.part_numbers, *args, limit],
        ).fetchall()
        for row in rows:
            seen.add(row["id"])
            result.good.append(row_to_product(row))
        result.exact_part_numbers = len(result.good)

    if not parsed.keywords:
        return result

    def fts(match: str, size: int) -> list[sqlite3.Row]:
        """Products matching an FTS5 query, best first. bm25() is negative: lower = better.

        Column weights (name 10, brand 5, part numbers 5, specs 1): a keyword in the name
        counts far more than one buried in the spec table.
        """
        return conn.execute(
            f"""SELECT p.* FROM products_fts
                JOIN products p ON p.rowid = products_fts.rowid
                WHERE products_fts MATCH ? AND {where}
                ORDER BY bm25(products_fts, 10.0, 5.0, 5.0, 1.0) LIMIT ?""",
            [match, *args, size],
        ).fetchall()

    terms = [_fts_term(w) for w in parsed.keywords]
    # Step 2: every keyword must match ("rtx"* AND "4060"*), or the same with a glued
    # code (see _glued_variants): ("rtx"* AND "4060"*) OR ("rtx4060"*).
    groups = [terms, *_glued_variants(parsed.keywords, parsed.part_numbers)]
    for row in fts(" OR ".join("(" + " AND ".join(g) + ")" for g in groups), limit):
        if row["id"] not in seen and len(result.good) < limit:
            seen.add(row["id"])
            result.good.append(row_to_product(row))
    # Step 3: nothing good -> products missing just one keyword, as closest suggestions.
    # FTS5 query for 3 terms a, b, c: (b AND c) OR (a AND c) OR (a AND b).
    if not result.good and len(terms) >= 3:
        all_but_one = [
            "(" + " AND ".join(terms[:i] + terms[i + 1 :]) + ")" for i in range(len(terms))
        ]
        result.partial = [row_to_product(r) for r in fts(" OR ".join(all_but_one), limit)]
    return result
