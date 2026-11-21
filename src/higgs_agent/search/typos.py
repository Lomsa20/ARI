"""Typo tolerance: correct request words that no product contains ("arduno" -> "arduino").

The vocabulary is every word (3+ letters) in the searchable products' names, brands and
store sections, plus the synonym terms (config/synonyms.yaml). A request word is left alone when it is known: it is in the vocabulary,
or (after removing a Georgian ending) it starts some vocabulary word, since the keyword
search matches word prefixes anyway. An unknown word is replaced by the most similar
vocabulary word (rapidfuzz's ratio, 0-100), if one reaches TYPO_MIN_SCORE; among equally
similar words, the more common one wins. The corrections also feed the "did you mean
...?" hint.

Pipeline position: scrape -> catalog -> [search] -> agent. Used by search/hybrid.py.
"""

from __future__ import annotations

import bisect
import re
import sqlite3
from collections import Counter

from rapidfuzz import fuzz, process

from higgs_agent.config import TYPO_MIN_SCORE
from higgs_agent.search.keyword import STOPWORDS, stem

RARE_USES = 2  # a word in at most this many products may still be a typo...
COMMON_FACTOR = 10  # ...if a similar word appears in 10 times as many products


class Vocabulary:
    """Words of the catalog with their counts, plus fast prefix lookups."""

    def __init__(self, counts: Counter[str]):
        """counts: word -> number of products containing it."""
        self.counts = counts
        self.words = sorted(counts)  # sorted, so bisect can find prefixes

    @classmethod
    def from_catalog(
        cls, conn: sqlite3.Connection, extra_words: set[str] = frozenset()
    ) -> Vocabulary:
        """Build the vocabulary from searchable products (out_of_scope left out). Read-only.

        extra_words: also correct towards these (the synonym terms). edisonstore.ge names
        its transistors in Georgian only, so without them "transistr" would become
        "transmitter" instead of "transistor".
        """
        counts: Counter[str] = Counter(extra_words)
        rows = conn.execute(
            "SELECT name, COALESCE(brand, ''), "
            "COALESCE(json_extract(specs, '$.store_category'), '') "
            "FROM products WHERE category != 'out_of_scope'"
        )
        for row in rows:
            words = re.findall(r"\w+", " ".join(row).lower())
            # Count each word once per product; skip numbers and very short words.
            counts.update({w for w in words if len(w) >= 3 and not w.isdigit()})
        return cls(counts)

    def prefix_count(self, word: str) -> int:
        """How many products contain a word starting with `word` (or its Georgian stem)."""
        prefix = stem(word)
        i = bisect.bisect_left(self.words, prefix)  # first word >= prefix
        total = 0
        while i < len(self.words) and self.words[i].startswith(prefix):
            total += self.counts[self.words[i]]
            i += 1
        return total

    def knows(self, word: str) -> bool:
        """True if the word, or its Georgian stem, starts some vocabulary word."""
        return self.prefix_count(word) > 0

    def closest(self, word: str, min_count: int = 1) -> str | None:
        """The most similar word used by at least `min_count` products, or None.

        Similarity is rapidfuzz's ratio and must reach TYPO_MIN_SCORE; among equally
        similar words the most common wins.
        """
        candidates = process.extract(
            word, self.words, scorer=fuzz.ratio, limit=10, score_cutoff=TYPO_MIN_SCORE
        )
        candidates = [c for c in candidates if self.counts[c[0]] >= min_count and c[0] != word]
        if not candidates:
            return None
        # Each candidate is (word, score, index): best score, then the most common word.
        best = max(candidates, key=lambda c: (c[1], self.counts[c[0]]))
        return best[0]


def correct_keywords(
    keywords: list[str], vocabulary: Vocabulary, protected: set[str] = frozenset()
) -> dict[str, str]:
    """Corrections for the unknown words among `keywords`: {typo: correction}.

    Left alone: stopwords, `protected` words (synonym terms), words with digits (part
    numbers and codes are matched exactly or by substring, never "corrected"), words
    shorter than 4 letters (too little to compare), and known words, unless the word is
    rare (RARE_USES products) and a similar word is COMMON_FACTOR times more common.
    """
    corrections = {}
    for word in keywords:
        if (
            word in STOPWORDS
            or word in protected
            or any(ch.isdigit() for ch in word)
            or len(word) < 4
        ):
            continue
        uses = vocabulary.prefix_count(word)
        if uses == 0:
            fix = vocabulary.closest(word)
        elif uses <= RARE_USES:
            # Known, but only from a store's own typo ("With Cabel"): correct it if a
            # similar word is far more common ("cable").
            fix = vocabulary.closest(word, min_count=uses * COMMON_FACTOR)
        else:
            continue
        if fix:
            corrections[word] = fix
    return corrections


def apply_corrections(text: str, corrections: dict[str, str]) -> str:
    """The request with corrected words, for "did you mean ...?" ("arduno uno" -> "arduino uno")."""
    for typo, fix in corrections.items():
        # \b...\b: whole words only; re.escape: the word is literal text, not a pattern.
        text = re.sub(rf"\b{re.escape(typo)}\b", fix, text, flags=re.IGNORECASE)
    return text
