"""Meaning-based search: an embedding of every product in a Chroma vector index.

"cheap graphics card for gaming" contains no word of "MSI GeForce RTX 5060 Ventus", but
their embeddings (nomic-embed-text, run locally by Ollama) are close, so a vector search
finds the card. search/hybrid.py merges these results with the keyword results.

  higgs index   embeds every searchable product into data/chroma. Each product's text is
                hashed; a re-run embeds only new or changed products (a new price does
                not count, a new category does) and removes deleted or out_of_scope ones.
  search()      embeds the request and returns the ids of the nearest products.

nomic-embed-text was trained with task prefixes: documents start with "search_document: "
and queries with "search_query: ". Leaving them out measurably hurts its retrieval.
Exact part numbers are never decided here (embeddings can't tell 2N2222 from 2N2907).

Pipeline position: scrape -> catalog -> [search] -> agent.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from higgs_agent.catalog import db
from higgs_agent.catalog.models import Product
from higgs_agent.config import CHROMA_DIR, EMBED_MODEL, OLLAMA_URL, SEMANTIC_SEARCH_ENABLED

log = logging.getLogger(__name__)

EMBED_BATCH = 64  # products per embedding request (Ollama embeds a list in one call)
COLLECTION = "products"


class Embedder(Protocol):
    """What the index needs from an embedding model (LangChain's Embeddings interface)."""

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


def make_embedder() -> Embedder:
    """nomic-embed-text through the local Ollama server (no API key, no cost)."""
    from langchain_ollama import OllamaEmbeddings  # imported here: only needed for vectors

    return OllamaEmbeddings(model=EMBED_MODEL, base_url=OLLAMA_URL)


def document_text(product: Product) -> str:
    """The text embedded for a product: name, brand, category, store section, key specs.

    Price and stock are left out on purpose: they change often, and a new price must not
    force a re-embedding. 600 characters keep embedding fast on a CPU.
    """
    parts = [product.name]
    if product.brand:
        parts.append(f"Brand: {product.brand}")
    category = product.category.replace("_", " ")
    if product.subcategory:
        category += f", {product.subcategory.replace('_', ' ')}"
    parts.append(f"Category: {category}")
    if section := product.specs.get("store_category"):
        parts.append(f"Store section: {section}")
    specs = [f"{k}: {v}" for k, v in product.specs.items() if k != "store_category"][:6]
    parts += specs
    return ("search_document: " + ". ".join(parts))[:600]


@dataclass
class RefreshStats:
    """What `higgs index` did."""

    embedded: int = 0  # new or changed products embedded
    removed: int = 0  # products no longer searchable, deleted from the index
    unchanged: int = 0  # already up to date


class VectorIndex:
    """The Chroma collection of product embeddings (one vector per product id)."""

    def __init__(self, path: Path = CHROMA_DIR, embedder: Embedder | None = None):
        """Open (or create) the index at `path`. Side effect: creates the directory."""
        import chromadb  # imported here: chromadb is slow to import and only needed here
        from chromadb.config import Settings

        # anonymized_telemetry=False: Chroma would otherwise report usage over the network.
        client = chromadb.PersistentClient(
            path=str(path), settings=Settings(anonymized_telemetry=False)
        )
        # hnsw:space cosine: nearest = smallest angle, the usual measure for text embeddings.
        self.collection = client.get_or_create_collection(
            COLLECTION, metadata={"hnsw:space": "cosine"}
        )
        self.embedder = embedder or make_embedder()

    def refresh(
        self,
        conn: sqlite3.Connection,
        progress: Callable[[int, int], None] | None = None,
    ) -> RefreshStats:
        """Bring the index in line with the catalog (see module docstring).

        progress(done, total) is called after each embedded batch. Side effects:
        embedding calls to Ollama, writes to data/chroma.
        """
        rows = conn.execute(
            "SELECT * FROM products WHERE category != 'out_of_scope' AND source != 'web'"
        ).fetchall()
        wanted: dict[str, tuple[str, str]] = {}  # id -> (text, hash of the text)
        for row in rows:
            text = document_text(db.row_to_product(row))
            wanted[row["id"]] = (text, hashlib.sha1(text.encode()).hexdigest())

        # Step 1: compare with what is stored (each vector keeps its text hash as metadata).
        stored = self.collection.get(include=["metadatas"])
        stored_hash = {
            pid: (meta or {}).get("hash") for pid, meta in zip(stored["ids"], stored["metadatas"])
        }
        stats = RefreshStats()
        gone = [pid for pid in stored_hash if pid not in wanted]
        if gone:
            self.collection.delete(ids=gone)
            stats.removed = len(gone)
        todo = [pid for pid, (_, h) in wanted.items() if stored_hash.get(pid) != h]
        stats.unchanged = len(wanted) - len(todo)

        # Step 2: embed the new and changed products in batches; save after every batch,
        # so an interrupted run keeps its progress.
        for start in range(0, len(todo), EMBED_BATCH):
            ids = todo[start : start + EMBED_BATCH]
            vectors = self.embedder.embed_documents([wanted[pid][0] for pid in ids])
            self.collection.upsert(
                ids=ids, embeddings=vectors, metadatas=[{"hash": wanted[pid][1]} for pid in ids]
            )
            stats.embedded += len(ids)
            if progress:
                progress(stats.embedded, len(todo))
        return stats

    def search(self, query: str, k: int = 50) -> list[str]:
        """Ids of the k products whose embeddings are nearest to the query's, nearest first.

        Side effect: one embedding call to Ollama.
        """
        if self.collection.count() == 0:
            return []
        vector = self.embedder.embed_query("search_query: " + query)
        result = self.collection.query(
            query_embeddings=[vector], n_results=min(k, self.collection.count())
        )
        return result["ids"][0]


def open_index() -> VectorIndex | None:
    """The default index, or None when semantic search is off or not built yet.

    Search then simply runs without the meaning-based list (keyword search still works).
    """
    if not SEMANTIC_SEARCH_ENABLED or not CHROMA_DIR.exists():
        return None
    try:
        return VectorIndex()
    except Exception as e:  # noqa: BLE001 - a broken index must not break search
        log.warning("vector index unavailable: %s", e)
        return None
