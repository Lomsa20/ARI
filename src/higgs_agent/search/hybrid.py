"""Hybrid search: keywords, typos, synonyms, substrings and meaning, merged into one ranking.

How one request is searched:
  1. parse_request() (search/keyword.py): budget, keywords, part numbers.
  2. Typos (search/typos.py): words no product contains are corrected ("arduno" ->
     "arduino"); the corrected request is offered as "did you mean ...?".
  3. Concepts (search/keyword.py, search/synonyms.py): one per thing the product must
     match, with code spellings ("rtx4060" = "rtx 4060") and synonyms ("ვიდეო ბარათი" =
     "graphics card" = GPU, or filed under pc_components/gpu) as alternatives.
  4. Four ranked lists:
       exact      part-number matches (2N2222A); always ranked first
       keywords   products matching every concept (FTS5, BM25)
       substring  names containing every word as a substring (FTS5 trigram index)
       meaning    nearest embeddings (search/vectors.py, if the index is built)
     Exact + keywords are the "good matches". Words describing the use ("for a laptop",
     "ლეპტოპისთვის") are not required; products matching them rank first. Next come
     products filed in a synonym's category (real CPUs before laptops that mention a CPU),
     then the rest, ordered by reciprocal rank fusion (RRF) of the lists, so a product
     found by several searches rises ("cheap": by price instead).
  5. No good match: relax step by step and say what was relaxed:
       a. the price range ("Nothing under 1500 GEL; the cheapest matches cost from ...")
       b. the category and store filters
       c. the in-stock filter
       d. all concepts but one, then any concept, then substring or meaning alone
          ("closest matches")
     Only a request with nothing related anywhere gets an empty answer.

Reciprocal rank fusion: score(product) = sum over lists of 1 / (RRF_K + rank). It needs
no score calibration between lists (BM25 and cosine distances aren't comparable), and
RRF_K = 60 keeps one first place from outweighing consistent good ranks elsewhere.

Pipeline position: scrape -> catalog -> [search] -> agent. Used by `higgs find`, the web
app (web/app.py) and `higgs eval`.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field, replace
from typing import Literal, Protocol

from higgs_agent.catalog.db import row_to_product
from higgs_agent.catalog.models import Product
from higgs_agent.config import RRF_K, SEMANTIC_TIMEOUT_S
from higgs_agent.search.keyword import (
    Concept,
    Filters,
    ParsedRequest,
    any_matches,
    concept_matches,
    exact_part_number_matches,
    filter_sql,
    parse_request,
    partial_matches,
    stem,
)
from higgs_agent.search.synonyms import concepts_with_synonyms, synonym_words
from higgs_agent.search.typos import Vocabulary, apply_corrections, correct_keywords

log = logging.getLogger(__name__)

# What kind of answer a search produced (the web page words its message from this).
Kind = Literal[
    "exact", "match", "over_budget", "outside_filters", "out_of_stock", "closest", "none"
]
GOOD_KINDS = ("exact", "match")
OVER_BUDGET_POOL = 500  # matches fetched before sorting by price: the cheapest may rank low


class VectorSearch(Protocol):
    """The part of search/vectors.VectorIndex that search needs (tests pass a fake)."""

    def search(self, query: str, k: int = 50) -> list[str]: ...


@dataclass
class Hit:
    """One result: the product and which searches found it."""

    product: Product
    signals: list[str] = field(default_factory=list)  # exact / keywords / substring / meaning / ...


@dataclass
class HybridResult:
    """The answer to one search."""

    kind: Kind
    hits: list[Hit]
    note: str  # one English line for the CLI, e.g. "Catalog: 5 good match(es)"
    parsed: ParsedRequest
    did_you_mean: str | None = None  # the request with typos corrected, if any were
    relaxed: list[str] = field(default_factory=list)  # filters dropped to find these
    exact_count: int = 0  # hits that are exact part-number matches

    @property
    def products(self) -> list[Product]:
        """The hits' products, in ranking order."""
        return [h.product for h in self.hits]

    @property
    def good(self) -> bool:
        """True for real matches (exact or every concept); False for relaxed answers."""
        return self.kind in GOOD_KINDS


# ===== The extra lists: substrings and meaning =====
def substring_matches(
    conn: sqlite3.Connection, keywords: list[str], filters: Filters, limit: int
) -> list[Product]:
    """Products whose name contains every keyword (3+ characters) as a substring.

    Uses the trigram index: "4060" is found inside "RTX4060Ti", which word-based FTS
    can't do. Shorter keywords are skipped (a trigram index can't look them up). Read-only.
    """
    words = [stem(w) for w in keywords if len(w) >= 3]
    if not words:
        return []
    where, args = filter_sql(filters)
    match = " AND ".join('"' + w.replace('"', "") + '"' for w in words)
    rows = conn.execute(
        f"""SELECT p.* FROM products_trigram t JOIN products p ON p.rowid = t.rowid
            WHERE products_trigram MATCH ? AND {where}
            ORDER BY bm25(products_trigram) LIMIT ?""",
        [match, *args, limit],
    ).fetchall()
    return [row_to_product(r) for r in rows]


def meaning_matches(
    conn: sqlite3.Connection,
    vectors: VectorSearch | None,
    text: str,
    filters: Filters,
    limit: int,
) -> list[Product]:
    """Products whose embeddings are nearest to the request's, filtered, nearest first.

    Returns [] when there is no index, Ollama isn't running, or the embedding takes longer
    than SEMANTIC_TIMEOUT_S (Ollama busy with indexing): meaning-based matches are a bonus,
    never a requirement. Side effect: one embedding call.
    """
    if vectors is None or not text.strip():
        return []
    # The call runs in a worker thread so we can stop waiting for it; a late answer is
    # simply dropped when it arrives.
    future = _EMBED_POOL.submit(vectors.search, text, limit * 3)  # extra: filters remove some
    try:
        ids = future.result(timeout=SEMANTIC_TIMEOUT_S)
    except FutureTimeout:
        # INFO, not WARNING: expected while a background job is embedding, and nothing
        # the person searching can act on (it still lands in data/logs/higgs.log).
        log.info("meaning-based search skipped: no embedding within %s s", SEMANTIC_TIMEOUT_S)
        return []
    except Exception as e:  # noqa: BLE001 - e.g. Ollama not running: keyword search goes on
        log.warning("meaning-based search unavailable: %s", e)
        return []
    if not ids:
        return []
    where, args = filter_sql(filters)
    rows = conn.execute(
        f"SELECT p.* FROM products p WHERE p.id IN ({','.join('?' * len(ids))}) AND {where}",
        [*ids, *args],
    ).fetchall()
    by_id = {r["id"]: row_to_product(r) for r in rows}
    return [by_id[i] for i in ids if i in by_id][:limit]


# Threads for embedding calls (see meaning_matches). Two: a slow call that was given up on
# may still be running while the next search starts.
_EMBED_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="embed")


# ===== Ranking =====
def rrf_scores(lists: dict[str, list[Product]], k: int = RRF_K) -> dict[str, float]:
    """Reciprocal rank fusion: product id -> sum of 1 / (k + rank) over the lists."""
    scores: dict[str, float] = defaultdict(float)
    for products in lists.values():
        for rank, product in enumerate(products, start=1):
            scores[product.id] += 1.0 / (k + rank)
    return scores


def _rank(
    candidates: list[Product],
    lists: dict[str, list[Product]],
    *,
    by_price: bool = False,
    tiers: tuple[set[str], ...] = (),
) -> list[Hit]:
    """Order `candidates`, with the signals that found each one.

    Sort key, in order: membership in each of `tiers` (sets of product ids; members
    first), then the price when by_price, else the RRF score across `lists`. Only
    candidates are returned: the other lists help ordering but add no products.
    """
    scores = rrf_scores(lists)
    ids_in = {name: {p.id for p in products} for name, products in lists.items()}
    unique = list({p.id: p for p in candidates}.values())

    def key(p: Product) -> tuple:
        """Sort key: tier memberships (0 = member), then price or -score."""
        tier_flags = tuple(0 if p.id in tier else 1 for tier in tiers)
        if by_price:
            return (*tier_flags, p.price_gel is None, p.price_gel or 0.0)
        return (*tier_flags, -scores[p.id])

    unique.sort(key=key)  # sort is stable: ties keep list order
    return [Hit(p, [n for n, ids in ids_in.items() if p.id in ids]) for p in unique]


def _in_categories(products: list[Product], targets: list[str]) -> set[str]:
    """Ids of the products filed in one of the "category[/subcategory]" targets."""
    found = set()
    for p in products:
        for target in targets:
            category, _, subcategory = target.partition("/")
            if p.category == category and (not subcategory or p.subcategory == subcategory):
                found.add(p.id)
    return found


# ===== Vocabulary cache =====
_VOCABULARIES: dict[tuple, Vocabulary] = {}


def vocabulary_for(conn: sqlite3.Connection) -> Vocabulary:
    """The typo vocabulary for this catalog, rebuilt only when the catalog changes.

    Building it reads every product (~0.2 s); the web app searches many times a minute.
    The cache key is the database file plus its product count and newest scrape time.
    In-memory databases (tests) are never cached.
    """
    path = conn.execute("PRAGMA database_list").fetchone()[2]  # '' for :memory:
    words = synonym_words()
    if not path:
        return Vocabulary.from_catalog(conn, words)
    key = (path, *conn.execute("SELECT COUNT(*), MAX(scraped_at) FROM products").fetchone())
    if key not in _VOCABULARIES:
        _VOCABULARIES.clear()  # keep only the newest
        _VOCABULARIES[key] = Vocabulary.from_catalog(conn, words)
    return _VOCABULARIES[key]


# ===== The search =====
# ===== The kind of product asked for (its scope) =====
# Words that name a whole computer: "PC with RTX 3060" wants PCs, not graphics cards. Not
# when an accessory noun follows ("computer mouse", "pc case", "desktop microphone"), and
# not the Georgian genitive "კომპიუტერის" ("a computer's ..."). Checked on the required
# words only, so "SSD for a laptop" (laptop is a context word) still wants an SSD.
_ACCESSORY = (
    r"(?!\s+(?:mouse|mice|case|cases|speakers?|cables?|chairs?|desks?|parts?|components?|"
    r"monitors?|keyboards?|fans?|power|bags?|glasses|stands?|microphones?|switch(?:es)?|psu))"
)
_CONTAINERS = [
    (re.compile(r"\bmini ?pcs?\b|მინი ?კომპიუტერ", re.IGNORECASE), "computers/mini_pc"),
    (re.compile(r"\b(?:laptops?|notebooks?)\b" + _ACCESSORY + r"|ლეპტოპი?\b|ნოუთბუქი?\b", re.IGNORECASE), "computers/laptop"),
    (
        re.compile(
            r"\b(?:gaming\s+)?(?:pcs?|desktops?|computers?|all.in.one)\b" + _ACCESSORY
            + r"|კომპიუტერი?\b|კომპიუტერს\b|სისტემური ბლოკ|დესკტოპ|მონობლოკ",
            re.IGNORECASE,
        ),
        "computers/desktop",
    ),
]  # fmt: skip


def container_in(text: str) -> tuple[re.Match[str], str] | None:
    """The first container word in a text ("laptop", "PC", "კომპიუტერი") and the computer
    category it asks for, or None. The chat's chips use it (agent/chat.py constraints)."""
    for pattern, target in _CONTAINERS:
        if match := pattern.search(text):
            return match, target
    return None


def request_scope(required: list[str], concepts: list[Concept]) -> tuple[list[str], set[str]]:
    """The kind of product a request asks for: (category targets, words to stop requiring).

    1. A computer ("PC with RTX 3060 under 2000", "RTX 4060 laptop"): that computer
       category; the container words and the part-type words ("gpu", "ვიდეო ბარათი") are
       no longer required, because a PC's title names its chips, not "GPU".
    2. A product type with a synonym category ("ვიდეო ბარათი", "HDMI cable"): that
       category, so a phone whose specs mention "video" and "card" isn't a match.
    3. Only a chip code ("RTX 5060", "Ryzen 5 5600"): the part itself, not the laptops and
       PCs that contain it.
    Else ([], set()): no scope.
    """
    from higgs_agent.catalog.performance import cpu_chip, gpu_chip  # here: catalog imports search

    text = " ".join(required)
    for pattern, target in _CONTAINERS:
        if match := pattern.search(text):
            drop = set(re.findall(r"\w+", match.group().lower()))
            for concept in concepts:  # part words describe what's inside the computer
                if concept.category and concept.category.startswith("pc_components/"):
                    drop |= set(re.findall(r"\w+", concept.label.lower()))
            return [target], drop
    kinds = sorted({c.category for c in concepts if c.category})
    if kinds:
        return kinds, set()
    if gpu_chip(text):
        return ["pc_components/gpu"], set()
    if cpu_chip(text):
        return ["pc_components/cpu"], set()
    return [], set()


BUDGET_FLOOR = 0.5  # a stated budget X searches X/2 to X ("under 2000" = 1000-2000)


def hybrid_search(
    conn: sqlite3.Connection,
    request: str,
    *,
    filters: Filters | None = None,
    limit: int = 20,
    vectors: VectorSearch | None | Literal["auto"] = "auto",
    vocabulary: Vocabulary | None = None,
    _scope: tuple[list[str], set[str]] | None = None,
) -> HybridResult:
    """Search the catalog for a request (steps in the module docstring).

    Args:
        conn: catalog database.
        request: what the user typed, in Georgian or English; a budget in it ("under
            1500 GEL") becomes filters.max_price unless the filters set one.
        filters: price range, categories, stores, in-stock (the web page's filters).
        limit: at most this many hits.
        vectors: the vector index; "auto" opens data/chroma if it exists; None = skip.
        vocabulary: typo vocabulary (default: built from the catalog, cached).
        _scope: internal: the (targets, dropped words) of the scoped first try (below).
    Side effects: one embedding call to Ollama when the vector index is used.
    """
    parsed = parse_request(request)
    filters = replace(filters) if filters else Filters()
    if parsed.max_price is not None and filters.max_price is None:
        filters.max_price = parsed.max_price
        # "under 2000" means a budget of about 1000-2000 (the user's rule, 2026-11-26):
        # without a floor, "iPhone 15 Pro under 2000" picked 5 GEL cases and screen glass.
        # Not for "cheap"/"cheapest", which asks for the lowest price itself.
        if filters.min_price is None and not parsed.wants_cheap:
            filters.min_price = parsed.max_price * BUDGET_FLOOR
    pool = max(limit * 3, 60)  # candidates per list, before fusion

    # ----- Step 2: typos -----
    vocab = vocabulary or vocabulary_for(conn)
    corrections = correct_keywords(parsed.keywords, vocab, synonym_words())
    keywords = [corrections.get(w, w) for w in parsed.keywords]
    did_you_mean = apply_corrections(parsed.text, corrections) if corrections else None
    query_text = apply_corrections(parsed.search_text, corrections)

    # ----- Step 3: concepts -----
    # Context words ("for a laptop") rank but aren't required, unless nothing else is left.
    context = [corrections.get(w, w) for w in parsed.context]
    if _scope is None:
        required = [w for w in keywords if w not in context] or keywords
    else:
        # The scoped try: the scope's own words aren't required ("pc", "gpu"); with only
        # context words left, the scope alone decides (they rank, as always).
        keywords = [w for w in keywords if w not in _scope[1]]
        required = [w for w in keywords if w not in context]
    concepts = concepts_with_synonyms(required)

    # ----- Step 3b: the kind of product asked for -----
    # First try only that kind (only graphics cards for "ვიდეო ბარათი 2000 ლარამდე"; only
    # PCs for "PC with RTX 3060"). If that finds no real match (a product filed wrongly),
    # the usual search below runs, with the kind as a ranking tier. The web page's own
    # category filter, when set, wins.
    if _scope is None and not filters.categories:
        targets, drop = request_scope(required, concepts)
        if targets:
            scoped = hybrid_search(
                conn, request, filters=replace(filters, categories=targets), limit=limit,
                vectors=vectors, vocabulary=vocab, _scope=(targets, drop),
            )  # fmt: skip
            # Real matches, or ones only over budget or out of stock: still the kind asked
            # for (with the relaxation said). Relaxing the kind itself would show other
            # products, so then the usual search runs instead.
            if scoped.good or scoped.kind in ("over_budget", "out_of_stock"):
                return scoped
    context_concepts = concepts_with_synonyms(context) if required != keywords else []
    # A synonym with a category ("graphics card" -> pc_components/gpu) says what kind of
    # product is wanted: products filed there rank above ones that only mention the words.
    wanted_categories = [c.category for c in concepts if c.category]

    def result(
        kind: Kind,
        hits: list[Hit],
        note: str,
        *,
        relaxed: list[str] | None = None,
        exact_count: int = 0,
    ) -> HybridResult:
        """Build the HybridResult (common fields filled in).

        relaxed and exact_count are named with their types (not **kwargs), so a type
        checker can verify every call.
        """
        if did_you_mean:
            note = f'Did you mean "{did_you_mean}"? {note}'
        return HybridResult(
            kind,
            hits[:limit],
            note,
            parsed,
            did_you_mean=did_you_mean,
            relaxed=relaxed or [],
            exact_count=exact_count,
        )

    # A request with no words (only a budget, or empty) from the web page: browse the
    # filters, cheapest first.
    if not concepts and not parsed.part_numbers:
        where, args = filter_sql(filters)
        rows = conn.execute(
            f"SELECT p.* FROM products p WHERE {where} "
            "ORDER BY p.price_gel IS NULL, p.price_gel LIMIT ?",
            [*args, limit],
        ).fetchall()
        hits = [Hit(row_to_product(r), ["filters"]) for r in rows]
        if not hits:
            return result("none", [], "Nothing found in the catalog")
        return result("match", hits, f"Catalog: {len(hits)} product(s) in the chosen filters")

    # ----- Step 4: the four lists, with the user's filters -----
    exact = exact_part_number_matches(conn, parsed.part_numbers, filters, limit)
    keyword = concept_matches(conn, concepts, filters, pool)
    with_context: list[Product] = []
    if context_concepts:
        # Fetched separately: they may rank too low to be in `keyword`'s first `pool`.
        with_context = concept_matches(conn, concepts + context_concepts, filters, pool)
        keyword = _union(with_context, keyword)
    substring = substring_matches(conn, keywords, filters, pool)
    meaning = meaning_matches(conn, vectors_or_default(vectors), query_text, filters, pool)
    lists = {"keywords": keyword, "substring": substring, "meaning": meaning}

    def tiers(products: list[Product]) -> tuple[set[str], ...]:
        """Ranking tiers: matches the context too, then filed in the wanted category."""
        return ({p.id for p in with_context}, _in_categories(products, wanted_categories))

    if exact or keyword:
        exact_ids = {p.id for p in exact}
        rest = [p for p in keyword if p.id not in exact_ids]
        ranked = _rank(rest, lists, by_price=parsed.wants_cheap, tiers=tiers(rest))
        hits = [Hit(p, ["exact"]) for p in exact] + ranked
        found = f"Catalog: {len(hits[:limit])} good match(es)"
        if exact:
            found += f", {len(exact)} exact part-number match(es)"
        return result("exact" if exact else "match", hits, found, exact_count=len(exact))

    # ----- Step 5: relax step by step -----
    relaxed: list[str] = []
    loose = filters
    # 5a: the price range. "Too expensive" is a different answer from "not sold here".
    if filters.max_price is not None or filters.min_price is not None:
        loose = replace(loose, max_price=None, min_price=None)
        relaxed.append("price")
        over = exact_part_number_matches(conn, parsed.part_numbers, loose, limit)
        over += concept_matches(conn, concepts, loose, OVER_BUDGET_POOL)
        if over:
            hits = _rank(over, {}, by_price=True)
            cheapest = hits[0].product.price_gel
            if filters.max_price is not None and cheapest is not None:
                note = (
                    f"Nothing under {filters.max_price:g} GEL; the cheapest catalog matches "
                    f"cost from {cheapest:,.2f} GEL"
                )
            else:
                note = "Nothing in the chosen price range; matches at other prices"
            return result("over_budget", hits, note, relaxed=relaxed)
    # 5b: the category and store filters. Not in a scoped try: there the categories ARE
    # the kind asked for ("RTX 3060" = graphics cards; all of them out of stock is the
    # answer, not the PCs that contain one), so the stock step comes next.
    if (filters.categories or filters.stores) and _scope is None:
        loose = replace(loose, categories=[], stores=[])
        relaxed.append("categories and stores")
        if found := concept_matches(conn, concepts, loose, pool):
            note = "Nothing in the chosen categories or stores; matches from the others"
            hits = _rank(found, lists, tiers=tiers(found))
            return result("outside_filters", hits, note, relaxed=relaxed)
    # 5c: the in-stock filter.
    if filters.in_stock_only:
        loose = replace(loose, in_stock_only=False)
        relaxed.append("in stock")
        if found := concept_matches(conn, concepts, loose, pool):
            note = "Only out-of-stock matches in the catalog"
            hits = _rank(found, lists, tiers=tiers(found))
            return result("out_of_stock", hits, note, relaxed=relaxed)
    # 5d: looser keyword matching, with the user's own filters first, then the loose ones.
    for f in (filters, loose):
        steps = [
            ("all words but one", lambda f=f: partial_matches(conn, concepts, f, pool)),
            ("any word", lambda f=f: any_matches(conn, concepts, f, pool) if len(concepts) > 1 else []),
            # With the user's own filters these two lists were already fetched in step 4.
            ("substring or meaning", lambda f=f: _union(substring, meaning) if f is filters else _union(
                substring_matches(conn, keywords, f, pool),
                meaning_matches(conn, vectors_or_default(vectors), query_text, f, pool),
            )),
        ]  # fmt: skip
        for label, search in steps:
            if found := search():
                note = "No good match; closest catalog products (not every word matched)"
                hits = _rank(found, lists, tiers=tiers(found))
                return result("closest", hits, note, relaxed=[*relaxed, label])
    return result("none", [], "Nothing found in the catalog", relaxed=relaxed)


def _union(*lists: list[Product]) -> list[Product]:
    """Products of several lists, first occurrence kept, in order."""
    return list({p.id: p for products in lists for p in products}.values())


_DEFAULT_INDEX: list[VectorSearch | None] = []  # opened once per process (Chroma is slow to open)


def vectors_or_default(vectors: VectorSearch | None | Literal["auto"]) -> VectorSearch | None:
    """Resolve the `vectors` argument: "auto" opens data/chroma once and reuses it."""
    if vectors != "auto":
        return vectors
    if not _DEFAULT_INDEX:
        from higgs_agent.search.vectors import open_index

        _DEFAULT_INDEX.append(open_index())
    return _DEFAULT_INDEX[0]
