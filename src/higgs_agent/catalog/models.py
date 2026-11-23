"""Data shapes of the catalog.

- ProductDraft: product data as the scrapers find it on a page (raw price text, raw
  category path, codes as written). Nothing is normalized yet.
- Product: the normalized record stored in the catalog and used by search and the agent.

Pipeline position: scrape -> [catalog] -> search -> agent. Scrapers produce ProductDraft
objects, catalog/normalize.py turns them into Product objects, catalog/db.py stores them.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

DESCRIPTION_LIMIT = 2000  # characters kept from a product description


def product_id(url: str) -> str:
    """Stable product id: the first 16 hex characters of the SHA-1 of the canonical URL."""
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


@dataclass
class ProductDraft:
    """Product data as found on one page, before normalization.

    Built by scrapers/jsonld.py (from schema.org JSON-LD) or scrapers/llm_extract.py
    (from page text). catalog/normalize.py turns it into a Product.
    """

    name: str
    price: Any = None  # as found: 1999, "1999.00" or "1 299,00 ₾"
    currency: str | None = None  # as found: "GEL", "₾", "USD" or None
    original_price: Any = None  # crossed-out price before a discount, as found
    in_stock: bool | None = None  # None = the page doesn't say
    brand: str | None = None
    # Manufacturer codes (MPN, model) as written on the page. Unlike `sku`, these are the
    # same in every store, so they are used to group one product across stores.
    part_numbers: list[str] = field(default_factory=list)
    sku: str | None = None  # the store's own article code
    specs: dict[str, str] = field(default_factory=dict)
    breadcrumbs: list[str] = field(default_factory=list)  # store category path, top to bottom
    description: str | None = None
    image_url: str | None = None
    condition: str | None = None  # as found: "https://schema.org/UsedCondition", "ახალი", ...


class Product(BaseModel):
    """One product listing in the catalog (one store, one URL)."""

    id: str = Field("", description="Hash of the canonical URL; filled in automatically")
    store: str = Field(description="Store domain, e.g. 'pcshop.ge'")
    url: str = Field(description="Canonical product URL; the catalog's unique key")
    name: str = Field(description="Product name as shown by the store")
    brand: str | None = Field(None, description="Manufacturer, e.g. 'Samsung'")
    category: str = Field(description="Top-level category key from catalog/categories.py")
    subcategory: str | None = Field(None, description="Subcategory key, e.g. 'gpu'")
    price_gel: float | None = Field(None, description="Current price in GEL; None if unknown")
    original_price_gel: float | None = Field(
        None, description="Price before a discount, in GEL; only set when higher than price_gel"
    )
    in_stock: bool | None = Field(None, description="Stock state; None if the store doesn't say")
    part_numbers: list[str] = Field(
        default_factory=list, description="MPN, SKU or model codes as shown on the page"
    )
    part_numbers_normalized: list[str] = Field(
        default_factory=list, description="Same codes, uppercase without spaces or hyphens"
    )
    specs: dict[str, str] = Field(
        default_factory=dict, description="Specifications, e.g. {'socket': 'AM5'}"
    )
    description: str | None = Field(None, description="Product description, at most 2,000 chars")
    image_url: str | None = Field(None, description="Main product image")
    source: Literal["jsonld", "html", "llm", "web"] = Field(
        description=(
            "Where the data came from: JSON-LD, the store's HTML (CSS selectors from "
            "config/stores.yaml), LLM extraction, or web search"
        )
    )
    condition: Literal["new", "used", "refurbished", "open_box"] | None = Field(
        None,
        description=(
            "Item condition when the store states it; None = not stated (sold as new). "
            "Used, refurbished and open-box items are never grouped with new ones"
        ),
    )
    group_key: str = Field(
        "", description="Same value for the same product in different stores (price comparison)"
    )
    scraped_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC), description="When the page was read (UTC)"
    )

    @model_validator(mode="after")
    def _fill_derived_fields(self) -> Product:
        """Fill the id, drop a meaningless original price, and trim the description."""
        if not self.id:
            self.id = product_id(self.url)
        # A "discount" price that isn't higher than the current price is noise from the page.
        if self.original_price_gel is not None and (
            self.price_gel is None or self.original_price_gel <= self.price_gel
        ):
            self.original_price_gel = None
        if self.description and len(self.description) > DESCRIPTION_LIMIT:
            self.description = self.description[:DESCRIPTION_LIMIT]
        return self
