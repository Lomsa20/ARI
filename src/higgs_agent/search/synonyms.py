"""Georgian <-> English synonyms for search (config/synonyms.yaml).

A request is turned into search concepts (see search/keyword.py). Where a span of its
words matches a synonym group ("ვიდეო ბარათი", "graphics card", "GPU"), that span becomes
one concept whose alternatives are ALL the group's terms, plus the group's category: a
product matches it by containing any of the terms or by being filed in the category.
The rest of the request is turned into concepts as usual.

Pipeline position: scrape -> catalog -> [search] -> agent. Used by search/hybrid.py.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from higgs_agent.catalog.categories import check_category_target
from higgs_agent.config import SYNONYMS_FILE
from higgs_agent.search.keyword import Concept, build_concepts, fts_term, stem


@dataclass(frozen=True)
class SynonymGroup:
    """Terms that mean the same thing, each as its lowercase words, plus a category."""

    terms: tuple[tuple[str, ...], ...]  # (("ვიდეო", "ბარათი"), ("gpu",), ("graphics", "card"))
    category: str | None = None


@lru_cache(maxsize=4)
def load_synonyms(path: Path = SYNONYMS_FILE) -> tuple[SynonymGroup, ...]:
    """Read config/synonyms.yaml (cached; the file is small and rarely changes).

    A category that isn't in TAXONOMY raises ValueError, so a typo fails loudly.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    groups = []
    for entry in data.get("groups", []):
        category = entry.get("category")
        if category:
            check_category_target(category)
        terms = tuple(tuple(re.findall(r"\w+", t.lower())) for t in entry["terms"])
        groups.append(SynonymGroup(terms=tuple(t for t in terms if t), category=category))
    return tuple(groups)


def _same_word(query_word: str, term_word: str) -> bool:
    """True if a request word matches a term word, ignoring Georgian endings and plural -s."""
    q, t = stem(query_word), stem(term_word)
    return q == t or q in (t + "s", t + "es")


def _match_at(
    keywords: list[str], i: int, groups: tuple[SynonymGroup, ...]
) -> tuple[SynonymGroup, int] | None:
    """The synonym group whose longest term matches keywords[i:]; (group, length) or None."""
    best: tuple[SynonymGroup, int] | None = None
    for group in groups:
        for term in group.terms:
            n = len(term)
            if n > len(keywords) - i or (best and n <= best[1]):
                continue
            if all(_same_word(keywords[i + j], term[j]) for j in range(n)):
                best = (group, n)
    return best


def _term_fts(word: str) -> str:
    """FTS5 term for a synonym word. Short ones ("gpu", "mic", "ram") must match whole
    words: as prefixes, "mic"* would also find every "micro USB" cable."""
    if len(word) <= 3:
        return '"' + word.replace('"', "") + '"'
    return fts_term(word)


def concepts_with_synonyms(
    keywords: list[str], groups: tuple[SynonymGroup, ...] | None = None
) -> list[Concept]:
    """Search concepts for the keywords, with synonym groups expanded (module docstring).

    ["cheap"... removed earlier] ["graphics", "card", "gaming"] -> [graphics card | gpu |
    video card | ვიდეო ბარათი, or category pc_components/gpu], [gaming].
    """
    groups = load_synonyms() if groups is None else groups
    concepts: list[Concept] = []
    plain: list[str] = []  # words between synonym spans, turned into concepts as usual
    i = 0
    while i < len(keywords):
        hit = _match_at(keywords, i, groups)
        if hit is None:
            plain.append(keywords[i])
            i += 1
            continue
        group, length = hit
        concepts += build_concepts(plain)
        plain = []
        alternatives = [[_term_fts(w) for w in term] for term in group.terms]
        label = " ".join(keywords[i : i + length])
        concepts.append(Concept(alternatives, category=group.category, label=label))
        i += length
    return concepts + build_concepts(plain)


def synonym_words(groups: tuple[SynonymGroup, ...] | None = None) -> set[str]:
    """Every word of every synonym term: typo correction must leave these alone."""
    groups = load_synonyms() if groups is None else groups
    return {word for group in groups for term in group.terms for word in term}
