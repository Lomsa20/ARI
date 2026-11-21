"""Re-categorize products already in the catalog, without fetching any page.

Two jobs on data/catalog.db:
  reclassify()          apply the current keyword rules (catalog/categories.py) and store
                        URL codes (`url_categories` in config/stores.yaml) to every scraped
                        product. Where no rule matches, an earlier LLM answer from llm_cache
                        is used, else "other". Run it after changing the rules: `higgs
                        reclassify`. It never deletes products and never calls an LLM.
  classify_leftovers()  send the products still in "other" to an LLM in batches, with
                        every answer cached (so an interrupted run resumes where it
                        stopped). Meant for the local qwen3:8b overnight: `higgs classify
                        --local`.

Pipeline position: scrape -> [catalog] (re-runs the pipeline's step 6, normalize) ->
search -> agent.
"""

from __future__ import annotations

import logging
import sqlite3
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from langchain_core.language_models import BaseChatModel

from higgs_agent.catalog import db
from higgs_agent.catalog.categories import map_category
from higgs_agent.catalog.models import Product
from higgs_agent.config import CLASSIFY_BATCH_SIZE, StoreConfig, load_stores
from higgs_agent.scrapers.llm_extract import cached_categories, classify_products

log = logging.getLogger(__name__)

Category = tuple[str, str | None]  # (category, subcategory)


@dataclass
class ReclassifyResult:
    """What a reclassification run changed."""

    checked: int = 0  # products looked at
    changed: int = 0  # products whose category or subcategory changed
    moves: Counter[tuple[str, str]] = field(default_factory=Counter)  # (old, new) -> count
    changed_ids: list[str] = field(default_factory=list)  # for re-indexing just these


def _scraped_products(conn: sqlite3.Connection, where: str = "1") -> list[Product]:
    """Products that came from our scraper (web results are never stored, but be safe)."""
    rows = conn.execute(f"SELECT * FROM products WHERE source != 'web' AND {where}").fetchall()
    return [db.row_to_product(row) for row in rows]


def _breadcrumbs(product: Product) -> list[str]:
    """The store's category path, rebuilt from specs["store_category"] ("A > B > C")."""
    return [level for level in product.specs.get("store_category", "").split(" > ") if level]


def _apply(
    conn: sqlite3.Connection, products: list[Product], new: dict[str, Category]
) -> ReclassifyResult:
    """Write the new categories that differ from the stored ones. Side effect: commits."""
    result = ReclassifyResult(checked=len(products))
    for product in products:
        if product.id not in new:
            continue
        category, subcategory = new[product.id]
        if (category, subcategory) == (product.category, product.subcategory):
            continue
        # category isn't in the FTS index, so the products row is all that needs updating.
        conn.execute(
            "UPDATE products SET category = ?, subcategory = ? WHERE id = ?",
            (category, subcategory, product.id),
        )
        result.changed += 1
        result.moves[(product.category, category)] += 1
        result.changed_ids.append(product.id)
    conn.commit()
    return result


def reclassify(
    conn: sqlite3.Connection, stores: list[StoreConfig] | None = None
) -> ReclassifyResult:
    """Re-run the category rules over every scraped product (see the module docstring).

    stores: the store list for `url_categories` (default: config/stores.yaml; tests pass
    their own). Returns what changed. Side effect: updates the products table.
    """
    url_rules = {s.domain: s.url_categories for s in (load_stores() if stores is None else stores)}
    products = _scraped_products(conn)

    # Step 1: the keyword rules, exactly as the pipeline applies them while scraping.
    new: dict[str, Category] = {}
    leftovers: list[Product] = []
    for product in products:
        hit = map_category(
            _breadcrumbs(product),
            name=product.name,
            url=product.url,
            url_rules=url_rules.get(product.store),
        )
        if hit:
            new[product.id] = hit
        else:
            leftovers.append(product)

    # Step 2: no rule matched: reuse an earlier LLM answer if there is one, else "other".
    cached = cached_categories(conn, leftovers)
    for product in leftovers:
        new[product.id] = cached.get(product.id, ("other", None))

    # Step 3: write only what changed.
    return _apply(conn, products, new)


def classify_leftovers(
    conn: sqlite3.Connection,
    llm: BaseChatModel,
    *,
    batch_size: int = CLASSIFY_BATCH_SIZE,
    limit: int | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> ReclassifyResult:
    """Ask the LLM to categorize the products still in "other".

    Works through them one batch at a time and saves after each batch, so stopping the
    run (Ctrl+C) loses at most one batch; answers are cached, so the next run skips the
    products already done. A batch that fails (e.g. invalid JSON from a small model) is
    logged and skipped.

    Args:
        conn: catalog database.
        llm: chat model, e.g. find.make_local_llm() for qwen3:8b.
        batch_size: products per LLM call.
        limit: classify at most this many products (a quick trial run).
        progress: called as progress(done, total) after each batch (the CLI prints it).
    Returns what changed. Side effects: LLM calls, llm_cache and products writes.
    """
    products = _scraped_products(conn, "category = 'other'")[:limit]
    total = ReclassifyResult(checked=len(products))
    for start in range(0, len(products), batch_size):
        batch = products[start : start + batch_size]
        try:
            answers = classify_products(llm, conn, batch, batch_size=batch_size)
        except Exception as e:  # noqa: BLE001 - one bad batch must not end an overnight run
            log.warning("classification batch %d failed: %s", start // batch_size + 1, e)
            answers = {}
        done = _apply(conn, batch, answers)
        total.changed += done.changed
        total.moves.update(done.moves)
        total.changed_ids += done.changed_ids
        if progress:
            progress(min(start + batch_size, len(products)), len(products))
    return total
