"""Tests for search/vectors.py: the Chroma index, with a fake embedder (no Ollama)."""

import re
import zlib

from test_keyword import product

from higgs_agent.catalog import db
from higgs_agent.search.vectors import VectorIndex, document_text


class WordEmbedder:
    """Deterministic stand-in for nomic-embed-text: each word switches on one of 64 dims.

    Texts sharing words get similar vectors, which is all the index tests need.
    """

    def __init__(self):
        """Count the texts embedded, to check that unchanged products are skipped."""
        self.embedded = 0

    def _vector(self, text):
        """Bag-of-words vector; crc32 maps a word to a dimension the same way every run."""
        vector = [0.0] * 64
        for word in re.findall(r"\w+", text.lower().split(":", 1)[-1]):
            vector[zlib.crc32(word.encode()) % 64] += 1.0
        return vector

    def embed_documents(self, texts):
        """Vectors for product texts."""
        self.embedded += len(texts)
        return [self._vector(t) for t in texts]

    def embed_query(self, text):
        """Vector for a request."""
        return self._vector(text)


def test_document_text_has_prefix_and_category_but_no_price():
    """nomic-embed-text needs the task prefix; prices change too often to embed."""
    text = document_text(
        product("MSI RTX 5060", 1599.0, category="pc_components", subcategory="gpu")
    )
    assert text.startswith("search_document: MSI RTX 5060")
    assert "pc components, gpu" in text and "1599" not in text


def test_refresh_embeds_only_changes_and_search_finds_neighbours(catalog, tmp_path):
    """First run embeds all; a re-run embeds nothing; a new category re-embeds one product;
    an out_of_scope product leaves the index; search returns the nearest product."""
    gpu = product("MSI GeForce RTX 5060 graphics card", 1599.0, category="pc_components")
    arduino = product("Arduino Uno board", 27.0, category="dev_boards")
    db.upsert(catalog, [gpu, arduino])
    embedder = WordEmbedder()
    index = VectorIndex(tmp_path / "chroma", embedder=embedder)

    assert index.refresh(catalog).embedded == 2
    assert index.refresh(catalog).embedded == 0  # nothing changed: nothing re-embedded

    catalog.execute("UPDATE products SET subcategory = 'gpu' WHERE id = ?", (gpu.id,))
    catalog.execute("UPDATE products SET category = 'out_of_scope' WHERE id = ?", (arduino.id,))
    stats = index.refresh(catalog)
    assert (stats.embedded, stats.removed) == (1, 1)

    assert index.search("graphics card", k=5) == [gpu.id]
