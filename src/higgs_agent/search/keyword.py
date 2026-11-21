"""Keyword search over the catalog: exact part numbers first, then full-text (FTS5) search.

How a request like "RTX 4060 under 1200 GEL" is searched:
  1. parse_request(): split it into a budget (1200), keywords (rtx, 4060) and part
     numbers ("RTX4060", via catalog/normalize.query_part_numbers).
  2. build_concepts(): one "concept" per thing the product must match. A concept has
     alternatives: stores write codes both ways, so the concept for "rtx 4060" is
     ("rtx" AND "4060") OR "rtx4060", and the one for "rtx4060" is the same in reverse.
     search/hybrid.py adds more alternatives (typo corrections, synonyms) and categories.
  3. Exact part-number hits: products whose part_numbers_normalized contain one of the
     codes. Embeddings can't tell 2N2222 from 2N2907, so exact matching decides these.
  4. Full-text hits: products matching EVERY concept (FTS5 query, ranked by BM25). These
     plus the exact hits are the "good matches".
  5. If there are no good matches and the request has at least 3 concepts, products that
     match all concepts but one are returned as "partial matches" (closest results).
     Shorter requests get no partial matches: for "Arduino Uno", a product matching only
     "uno" (a UGREEN Uno charger) would be noise, not a near miss.

search_catalog() runs steps 1-5 on their own; search/hybrid.py builds on the same pieces.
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
    "something", "anything", "thing", "things", "your", "our", "is", "it", "that", "this",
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
    wants_cheap: bool = False  # "cheap" / "cheapest" / "იაფი": rank good matches by price
    # Keywords that describe the use, not the product: words after "for" ("SSD for a
    # laptop", "sensor for arduino") and Georgian words ending in -თვის ("ლეპტოპისთვის",
    # "for a laptop"). They are also in `keywords`; hybrid search uses them to rank, not
    # to require (an SSD's name rarely says "laptop").
    context: list[str] = field(default_factory=list)


@dataclass
class Filters:
    """Conditions every search result must meet (the web page's filter panel sets them)."""

    max_price: float | None = None  # GEL; products with an unknown price are excluded
    min_price: float | None = None  # GEL; likewise
    categories: list[str] = field(default_factory=list)  # top-level keys; empty = all
    stores: list[str] = field(default_factory=list)  # domains; empty = all
    in_stock_only: bool = True  # hide products marked out of stock (unknown stock is shown)


@dataclass
class Concept:
    """One thing a product must match, with interchangeable ways to match it.

    alternatives: each is a list of FTS5 terms that must all match ("rtx"*, "4060"*).
    category: "category" or "category/subcategory" that also counts as a match (from the
              synonym table: a GPU named "GeForce RTX 5060" is a "graphics card").
    label: the words of the request this concept came from (for messages and tests).
    """

    alternatives: list[list[str]]
    category: str | None = None
    label: str = ""

    def fts(self) -> str:
        """The concept as an FTS5 expression: (a AND b) OR (c)."""
        return "(" + " OR ".join("(" + " AND ".join(alt) + ")" for alt in self.alternatives) + ")"


@dataclass
class SearchResult:
    """What search_catalog() found."""

    good: list[Product] = field(default_factory=list)  # exact part numbers + all-concept hits
    partial: list[Product] = field(default_factory=list)  # all-but-one-concept hits
    exact_part_numbers: int = 0  # how many of `good` are exact part-number matches


_CHEAP_WORDS = {"cheap", "cheapest", "budget", "affordable", "იაფი", "იაფიანი", "ყველაზე იაფი"}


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
    all_words = re.findall(r"\w+", rest.lower())
    words = [w for w in all_words if w not in STOPWORDS and (len(w) > 1 or w.isdigit())]
    return ParsedRequest(
        text=text,
        search_text=" ".join(rest.split()),
        keywords=list(dict.fromkeys(words)),
        context=_context_words(all_words),
        part_numbers=query_part_numbers(rest),
        max_price=max_price,
        wants_cheap=bool(_CHEAP_WORDS & set(all_words)),
    )


def _context_words(words: list[str]) -> list[str]:
    """The keywords that describe the use (see ParsedRequest.context), in request order."""
    after_for = words[words.index("for") + 1 :] if "for" in words else []
    georgian_for = [w for w in words if w.endswith("თვის") and len(w) > 6]
    context = [
        w for w in after_for + georgian_for if w not in STOPWORDS and (len(w) > 1 or w.isdigit())
    ]
    return list(dict.fromkeys(context))


def stem(word: str) -> str:
    """A Georgian word without its grammatical ending ("ლეპტოპის" -> "ლეპტოპ").

    Other scripts are returned unchanged. At least 3 letters always remain.
    """
    if _GEORGIAN.search(word):
        for ending in _KA_ENDINGS:
            if word.endswith(ending) and len(word) - len(ending) >= 3:
                return word[: -len(ending)]
    return word


def fts_term(word: str) -> str:
    """One FTS5 search term: quoted (so words like AND/OR are literal) and prefix-matched.

    "lapto" matches "laptop" and "laptops"; Georgian words lose their ending first.
    """
    return '"' + stem(word).replace('"', "") + '"*'


# A short letter code followed by a number, written as one word: "rtx4060", "gtx1650",
# "i5" is too short to split. Groups: letters, then digits plus an optional suffix ("ti").
_GLUED_CODE = re.compile(r"^([a-z]{2,5})(\d{3,5}[a-z]{0,2})$")


def build_concepts(keywords: list[str]) -> list[Concept]:
    """One concept per keyword, with both spellings of letter+number codes.

    [msi, rtx, 4060] -> msi | ("rtx" AND "4060") OR "rtx4060"   (spaced -> also glued)
    [rtx4060]        -> "rtx4060" OR ("rtx" AND "4060")          (glued -> also spaced)
    The glued form replaces only the words it was built from, so "msi" is still required.
    """
    concepts: list[Concept] = []
    i = 0
    while i < len(keywords):
        word = keywords[i]
        nxt = keywords[i + 1] if i + 1 < len(keywords) else ""
        # Spaced code: short letters, then digits ("rtx" "4060", "gtx" "1650ti").
        if word.isalpha() and len(word) <= 5 and _GLUED_CODE.match(word + nxt):
            concepts.append(
                Concept(
                    [[fts_term(word), fts_term(nxt)], [fts_term(word + nxt)]],
                    label=f"{word} {nxt}",
                )
            )
            i += 2
            continue
        # Glued code: also try it spaced.
        if match := _GLUED_CODE.match(word):
            letters, digits = match.groups()
            concepts.append(
                Concept([[fts_term(word)], [fts_term(letters), fts_term(digits)]], label=word)
            )
        else:
            concepts.append(Concept([[fts_term(word)]], label=word))
        i += 1
    return concepts


# ===== SQL building blocks (shared with search/hybrid.py) =====
def filter_sql(filters: Filters) -> tuple[str, list[object]]:
    """SQL conditions (on table alias p) for the filters, plus their arguments.

    Always: off-topic products (category out_of_scope) are never shown. Products with an
    unknown price are left out when a price limit is set, because we can't promise they
    fit it.
    """
    sql = ["p.category != 'out_of_scope'"]
    args: list[object] = []
    if filters.in_stock_only:
        sql.append("(p.in_stock IS NULL OR p.in_stock = 1)")
    if filters.max_price is not None:
        sql.append("p.price_gel IS NOT NULL AND p.price_gel <= ?")
        args.append(filters.max_price)
    if filters.min_price is not None:
        sql.append("p.price_gel IS NOT NULL AND p.price_gel >= ?")
        args.append(filters.min_price)
    if filters.categories:
        sql.append(f"p.category IN ({','.join('?' * len(filters.categories))})")
        args += filters.categories
    if filters.stores:
        sql.append(f"p.store IN ({','.join('?' * len(filters.stores))})")
        args += filters.stores
    return " AND ".join(sql), args


def _category_sql(target: str) -> tuple[str, list[object]]:
    """SQL condition for a "category" or "category/subcategory" target."""
    category, _, subcategory = target.partition("/")
    if subcategory:
        return "p.category = ? AND p.subcategory = ?", [category, subcategory]
    return "p.category = ?", [category]


def fts_rows(
    conn: sqlite3.Connection,
    match: str,
    filters: Filters,
    limit: int,
    extra: tuple[str, list[object]] = ("1", []),
) -> list[sqlite3.Row]:
    """Products matching an FTS5 query, best first. bm25() is negative: lower = better.

    Column weights (name 10, brand 5, part numbers 5, specs 1): a keyword in the name
    counts far more than one buried in the spec table. `extra` adds an SQL condition
    (e.g. a category). Read-only.
    """
    where, args = filter_sql(filters)
    return conn.execute(
        f"""SELECT p.* FROM products_fts
            JOIN products p ON p.rowid = products_fts.rowid
            WHERE products_fts MATCH ? AND {where} AND {extra[0]}
            ORDER BY bm25(products_fts, 10.0, 5.0, 5.0, 1.0) LIMIT ?""",
        [match, *args, *extra[1], limit],
    ).fetchall()


def exact_part_number_matches(
    conn: sqlite3.Connection, codes: list[str], filters: Filters, limit: int
) -> list[Product]:
    """Products whose normalized part numbers include one of `codes`, cheapest first.

    json_each() unpacks the JSON list column into rows. Read-only.
    """
    if not codes:
        return []
    where, args = filter_sql(filters)
    rows = conn.execute(
        f"""SELECT p.* FROM products p
            WHERE EXISTS (SELECT 1 FROM json_each(p.part_numbers_normalized)
                          WHERE value IN ({",".join("?" * len(codes))}))
              AND {where}
            ORDER BY p.price_gel IS NULL, p.price_gel LIMIT ?""",
        [*codes, *args, limit],
    ).fetchall()
    return [row_to_product(r) for r in rows]


def concept_matches(
    conn: sqlite3.Connection, concepts: list[Concept], filters: Filters, limit: int
) -> list[Product]:
    """Products matching every concept: up to `limit` per query, so the list can be longer.

    A concept is matched by one of its FTS alternatives, or, if it has a category, by
    being filed in that category. SQLite can't OR an FTS5 MATCH with an ordinary
    condition, so each category concept gets its own query: "in the category AND matches
    all the other concepts". Read-only.
    """
    if not concepts:
        return []
    found: dict[str, Product] = {}

    def add(rows: list[sqlite3.Row]) -> None:
        """Keep rows in order, skipping products already found."""
        for row in rows:
            found.setdefault(row["id"], row_to_product(row))

    # Query 1: every concept through its words.
    add(fts_rows(conn, " AND ".join(c.fts() for c in concepts), filters, limit))
    # Query 2: per category concept, the category stands in for its words.
    for i, concept in enumerate(concepts):
        if concept.category is None:
            continue
        others = concepts[:i] + concepts[i + 1 :]
        condition = _category_sql(concept.category)
        if others:
            add(fts_rows(conn, " AND ".join(c.fts() for c in others), filters, limit, condition))
        else:
            # Nothing else to rank by: the category's cheapest products first.
            where, args = filter_sql(filters)
            add(
                conn.execute(
                    f"""SELECT p.* FROM products p WHERE {where} AND {condition[0]}
                        ORDER BY p.price_gel IS NULL, p.price_gel LIMIT ?""",
                    [*args, *condition[1], limit],
                ).fetchall()
            )
    # Not cut to `limit`: the category query's products come after the word query's, and
    # cutting here would drop exactly them (real laptops behind laptop stands that say
    # "ნოუთბუქის"). The caller ranks and cuts.
    return list(found.values())


def partial_matches(
    conn: sqlite3.Connection, concepts: list[Concept], filters: Filters, limit: int
) -> list[Product]:
    """Products matching all concepts but one (only for 3+ concepts; see module docstring).

    FTS5 query for concepts a, b, c: (b AND c) OR (a AND c) OR (a AND b). Read-only.
    """
    if len(concepts) < 3:
        return []
    all_but_one = [
        "(" + " AND ".join(c.fts() for c in concepts[:i] + concepts[i + 1 :]) + ")"
        for i in range(len(concepts))
    ]
    return [row_to_product(r) for r in fts_rows(conn, " OR ".join(all_but_one), filters, limit)]


def any_matches(
    conn: sqlite3.Connection, concepts: list[Concept], filters: Filters, limit: int
) -> list[Product]:
    """Products matching at least one concept; BM25 ranks those matching more words higher.

    The loosest keyword search: a last resort before meaning-based matches. Read-only.
    """
    if not concepts:
        return []
    match = " OR ".join(c.fts() for c in concepts)
    return [row_to_product(r) for r in fts_rows(conn, match, filters, limit)]


def search_catalog(
    conn: sqlite3.Connection, request: str | ParsedRequest, *, limit: int = 10
) -> SearchResult:
    """Keyword-only search for a request (steps in the module docstring).

    Returns up to `limit` good matches: exact part-number hits first (cheapest first),
    then all-concept hits ranked by BM25 relevance. If there are no good matches,
    `partial` holds up to `limit` all-but-one-concept hits instead. Read-only.
    """
    parsed = parse_request(request) if isinstance(request, str) else request
    filters = Filters(max_price=parsed.max_price)
    result = SearchResult()
    result.good = exact_part_number_matches(conn, parsed.part_numbers, filters, limit)
    result.exact_part_numbers = len(result.good)
    seen = {p.id for p in result.good}
    concepts = build_concepts(parsed.keywords)
    for product in concept_matches(conn, concepts, filters, limit):
        if product.id not in seen and len(result.good) < limit:
            seen.add(product.id)
            result.good.append(product)
    if not result.good:
        result.partial = partial_matches(conn, concepts, filters, limit)
    return result
