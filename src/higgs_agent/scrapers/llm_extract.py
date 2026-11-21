"""LLM helpers for the scraper: the extraction fallback and category classification.

1. extract_with_llm(): for product pages without usable JSON-LD, send the trimmed page
   text (jsonld.page_text) to the LLM and get a structured ExtractedProduct back.
2. classify_products(): products that no keyword rule could categorize are sent to the
   LLM in batches and placed into the taxonomy.

Both use LangChain structured output, like the course examples:
    llm.with_structured_output(PydanticModel, method="json_schema")
The `Field(description=...)` texts below are sent to the model as part of the JSON
schema, so they double as instructions. method="json_schema" uses Claude's native
structured output; the default ("function_calling") forces a tool call, which
claude-sonnet-5-5 (our upgrade option) rejects.

Every result is cached in the catalog database (llm_cache), keyed by URL + page content,
so re-running the scraper on unchanged pages costs nothing.

Pipeline position: [scrape] -> catalog -> search -> agent. Called by pipeline.py.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from higgs_agent.catalog.categories import CATEGORY_KEYS, SUBCATEGORY_KEYS, TAXONOMY
from higgs_agent.catalog.db import cache_get, cache_put
from higgs_agent.catalog.models import Product, ProductDraft
from higgs_agent.config import CLASSIFY_BATCH_SIZE
from higgs_agent.scrapers.jsonld import page_text

log = logging.getLogger(__name__)


def _sha1(text: str) -> str:
    """Hex SHA-1 of a text, used to build short, stable cache keys."""
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


# ===== 1. Extraction fallback =====
class SpecPair(BaseModel):
    """One specification line. A list of pairs instead of a dict, because Claude's
    structured output needs every object to have fixed keys."""

    key: str = Field(description="Specification name as written on the page, e.g. 'Socket'")
    value: str = Field(description="Specification value as written on the page, e.g. 'AM5'")


class ExtractedProduct(BaseModel):
    """What the LLM reads from a product page."""

    is_product_page: bool = Field(
        description="True only if the page is about ONE specific product for sale. False for "
        "category or listing pages, search results, articles and the home page."
    )
    name: str = Field(description="Product name exactly as written on the page; '' if none")
    brand: str | None = Field(None, description="Manufacturer, if the page shows it")
    price: float | None = Field(
        None,
        description="Current price as a number (e.g. 1299.0 for '1 299,00 ₾'). null if the page "
        "shows no price. Never guess a price.",
    )
    original_price: float | None = Field(
        None, description="Crossed-out price before a discount; null if there is none"
    )
    currency: str | None = Field(
        None, description="Currency code of the price: 'GEL' for ₾, GEL or ლარი; null if no price"
    )
    in_stock: bool | None = Field(
        None,
        description="true if the page says available/in stock, false if out of stock, "
        "null if it doesn't say",
    )
    category_path: list[str] = Field(
        default_factory=list,
        description="The store's category path (breadcrumbs) if the page shows one, top level "
        "first, e.g. ['Components', 'Transistors']",
    )
    part_numbers: list[str] = Field(
        default_factory=list,
        description="Manufacturer part numbers or model codes exactly as written, e.g. "
        "'2N2222A', 'ESP32-WROOM-32D'. Not the store's own article number.",
    )
    specs: list[SpecPair] = Field(
        default_factory=list, description="Specifications listed on the page, at most 30"
    )


EXTRACT_PROMPT = (
    "You read product pages of Georgian online electronics stores and return the product "
    "data in the requested format. Copy names, codes and specs exactly as written. Use only "
    "what is on the page; if something isn't there, leave it null or empty."
)


def extract_with_llm(
    llm: BaseChatModel, conn: sqlite3.Connection, url: str, html: str
) -> tuple[ProductDraft | None, bool]:
    """Extract a product from a page without usable JSON-LD.

    Returns (draft, called_llm): the draft is None when the LLM says it isn't a product
    page; called_llm is False on a cache hit, so the pipeline only counts real calls
    against its per-store budget.
    Side effects: one LLM call on a cache miss, and a cache write.
    """
    text = page_text(html, url)
    # Cache key = URL + hash of the trimmed text: a changed price changes the text,
    # which forces a new extraction; an unchanged page is never sent twice.
    key = f"extract:{_sha1(url + chr(10) + text)}"
    called_llm = False
    if cached := cache_get(conn, key):
        result = ExtractedProduct.model_validate_json(cached)
    else:
        extractor = llm.with_structured_output(ExtractedProduct, method="json_schema")
        result = extractor.invoke([SystemMessage(EXTRACT_PROMPT), HumanMessage(text)])
        cache_put(conn, key, result.model_dump_json())
        called_llm = True

    if not result.is_product_page or not result.name.strip():
        return None, called_llm
    draft = ProductDraft(
        name=result.name,
        price=result.price,
        currency=result.currency,
        original_price=result.original_price,
        in_stock=result.in_stock,
        brand=result.brand,
        part_numbers=result.part_numbers,
        specs={s.key: s.value for s in result.specs[:30]},
        breadcrumbs=result.category_path,
    )
    return draft, called_llm


# ===== 2. Category classification for leftovers =====
# Literal[...] turns the taxonomy keys into an enum in the JSON schema, so the model can
# only answer with a valid key.
CategoryKey = Literal[tuple(CATEGORY_KEYS)]  # type: ignore[valid-type]
SubcategoryKey = Literal[tuple(SUBCATEGORY_KEYS)]  # type: ignore[valid-type]


class CategoryGuess(BaseModel):
    """The LLM's category for one product of the numbered list."""

    number: int = Field(description="The product's number in the list")
    category: CategoryKey = Field(description="Top-level category; 'other' if none fits")
    subcategory: SubcategoryKey | None = Field(
        None, description="A subcategory of the chosen category, or null if none fits"
    )


class CategoryGuesses(BaseModel):
    """Answer for a whole batch."""

    items: list[CategoryGuess] = Field(description="One entry per product in the list")


def _classify_prompt() -> str:
    """System prompt listing the taxonomy (built from TAXONOMY, so it never goes stale)."""
    lines = [
        f"- {cat}: {', '.join(subs) or '(no subcategories)'}"
        for cat, subs in TAXONOMY.items()
        if cat not in ("other", "out_of_scope")
    ]
    return (
        "Put each product into one category of this taxonomy (category: subcategories):\n"
        + "\n".join(lines)
        + "\n- out_of_scope: clearly not tech, e.g. lighting, wall sockets, furniture, "
        "clothing, home appliances, toys, car parts."
        "\n- other: tech products that fit none of the categories above, or when unsure."
    )


def _classify_key(product: Product) -> str:
    """Cache key of a product's category answer: its name plus the store's breadcrumb."""
    return f"classify:{_sha1(product.name + '|' + product.specs.get('store_category', ''))}"


def cached_categories(
    conn: sqlite3.Connection, products: list[Product]
) -> dict[str, tuple[str, str | None]]:
    """Earlier LLM category answers for these products, from llm_cache.

    Returns {product id: (category, subcategory)} for the products that have one. No LLM
    call, so the pipeline (also with --no-llm) and `higgs reclassify` use it for free.
    Answers whose category no longer exists in TAXONOMY are ignored.
    """
    answers: dict[str, tuple[str, str | None]] = {}
    for product in products:
        if cached := cache_get(conn, _classify_key(product)):
            category, _, subcategory = cached.partition("/")
            if category in TAXONOMY:
                answers[product.id] = (category, subcategory or None)
    return answers


def classify_products(
    llm: BaseChatModel,
    conn: sqlite3.Connection,
    products: list[Product],
    *,
    batch_size: int = CLASSIFY_BATCH_SIZE,
) -> dict[str, tuple[str, str | None]]:
    """Categorize products the keyword rules couldn't place.

    Returns {product id: (category, subcategory)}. Products are sent in batches of
    `batch_size` (one LLM call per batch); results are cached per product name and store
    category, so each distinct product is classified once.
    Side effects: LLM calls and cache writes.
    """
    # Step 1: answers from the cache.
    answers = cached_categories(conn, products)
    pending = [(_classify_key(p), p) for p in products if p.id not in answers]

    # Step 2: the rest in batches, one numbered list per call.
    classifier = llm.with_structured_output(CategoryGuesses, method="json_schema")
    for start in range(0, len(pending), batch_size):
        batch = pending[start : start + batch_size]
        listing = "\n".join(
            f"{i}. {p.name} (store category: {p.specs.get('store_category') or 'unknown'})"
            for i, (_, p) in enumerate(batch, start=1)
        )
        result = classifier.invoke([SystemMessage(_classify_prompt()), HumanMessage(listing)])
        for guess in result.items:
            if not 1 <= guess.number <= len(batch):
                continue  # ignore numbers that aren't in the list
            key, product = batch[guess.number - 1]
            # Keep the subcategory only if it really belongs to the chosen category.
            sub = guess.subcategory if guess.subcategory in TAXONOMY[guess.category] else None
            answers[product.id] = (guess.category, sub)
            cache_put(conn, key, f"{guess.category}/{sub or ''}")
    return answers
