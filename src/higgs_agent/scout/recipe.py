"""Recipes: how plain code reads one store (docs/scout-spec.md "Recipes").

A recipe is a small JSON record, stored in the `recipes` table with a version number (a
new version on every re-learn). It has the spec's shape:

  {"store": "itworks.ge",
   "product_urls": {"method": "sitemap", "sitemaps": "auto", "url_pattern": "/view/..."},
   "extract": {"method": "selectors", "selectors": {"name": "h1", "price": "...", ...}},
   "search_url": null, "currency": "GEL", "validated_on": 5, "success_rate": 1.0}

and maps one to one onto the scraper's existing per-store config (config.StoreConfig:
sitemap, product_url_pattern, start_urls, exclude, `extract:` CSS selectors). So the
code that follows a recipe is the scraper's own (discover, extract_product,
build_product): no store-specific code, and the recipe is the store's quirks as data.

`extract.selectors` uses the scraper's selector format (config.ExtractRules): name, price,
image are the spec's required fields; the spec's "availability" is ExtractRules'
in_stock / out_of_stock pair (a selector present only when in stock / out of stock).
With method "jsonld" the page's schema.org Product is read first, and selectors (if any)
are the fallback, exactly as the scraper does.

Pipeline position: [scout: learn -> recipe -> ingest / refresh] -> catalog.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from higgs_agent.config import ExtractRules, StoreConfig

SCOUT_DELAY_S = 2.0  # the spec: at most one request every 2 seconds per domain


class ProductUrls(BaseModel):
    """Where a store's product pages are listed."""

    method: Literal["sitemap", "crawl"] = Field(
        "sitemap", description="sitemap: read the sitemaps; crawl: follow category pages"
    )
    sitemaps: list[str] | Literal["auto"] = Field(
        "auto", description="Sitemap URLs, or 'auto': robots.txt Sitemap lines, then /sitemap.xml"
    )
    url_pattern: str | None = Field(None, description="Regex a product page's URL matches")
    start_urls: list[str] = Field(
        default_factory=list, description="crawl: the category pages to start from"
    )
    exclude: str | None = Field(None, description="Regex of URLs to skip (out-of-scope sections)")


class Extract(BaseModel):
    """How the fields come out of a product page."""

    method: Literal["jsonld", "selectors"] = Field(
        "jsonld", description="jsonld: the page's schema.org Product; selectors: CSS selectors"
    )
    selectors: ExtractRules | None = Field(
        None, description="CSS selectors (required for 'selectors'; the fallback for 'jsonld')"
    )


class Recipe(BaseModel):
    """One store's recipe (module docstring)."""

    store: str = Field(description="The store's domain, e.g. 'itworks.ge'")
    product_urls: ProductUrls = Field(default_factory=ProductUrls)
    extract: Extract = Field(default_factory=Extract)
    search_url: str | None = Field(
        None, description="The store's search page with {query}, for the chat's live store search"
    )
    currency: str = Field("GEL", description="The currency the store's prices are in")
    lang: str = Field("en", description="Preferred page language when the store has several")
    learned_by: Literal["hand", "jsonld", "model"] = Field(
        "hand", description="Who wrote it: by hand, found in JSON-LD, or the model's selectors"
    )
    validated_on: int = Field(0, description="Sample pages it was validated on")
    success_rate: float | None = Field(None, description="Share of pages it read in its last check")

    def store_config(self) -> StoreConfig:
        """The recipe as the scraper's per-store config, at Scout's polite delay."""
        return StoreConfig(
            domain=self.store,
            sitemap=self.product_urls.sitemaps,
            product_url_pattern=self.product_urls.url_pattern,
            start_urls=self.product_urls.start_urls,
            exclude=self.product_urls.exclude,
            extract=self.extract.selectors,
            delay=SCOUT_DELAY_S,
            lang=self.lang,
        )


def save_recipe(conn: sqlite3.Connection, store_id: int, recipe: Recipe) -> int:
    """Store a recipe as the store's next version; returns the version number.
    Side effect: writes and commits."""
    last = conn.execute(
        "SELECT MAX(version) FROM recipes WHERE store_id = ?", (store_id,)
    ).fetchone()[0]
    version = (last or 0) + 1
    conn.execute(
        "INSERT INTO recipes (store_id, version, recipe, success_rate, learned_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (store_id, version, recipe.model_dump_json(exclude_none=True), recipe.success_rate,
         datetime.now(UTC).isoformat(timespec="seconds")),
    )  # fmt: skip
    conn.commit()
    return version


def latest_recipe(conn: sqlite3.Connection, store_id: int) -> tuple[int, Recipe] | None:
    """The store's newest recipe and its version, or None when it has none yet."""
    row = conn.execute(
        "SELECT version, recipe FROM recipes WHERE store_id = ? ORDER BY version DESC LIMIT 1",
        (store_id,),
    ).fetchone()
    return (row[0], Recipe(**json.loads(row[1]))) if row else None
