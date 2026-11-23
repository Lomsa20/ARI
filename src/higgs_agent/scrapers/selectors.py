"""Product data from a page's HTML with CSS selectors, for stores without JSON-LD.

Some stores (itworks.ge, pclion.ge) publish no schema.org data at all. Instead of code per
store, config/stores.yaml gives such a store an `extract:` block of CSS selectors
(config.ExtractRules); this module applies them and returns the same ProductDraft the
JSON-LD reader does. No LLM: free, fast, and the same every night.

extract_product() is what the pipeline, the agent's check_price and the web search call:
JSON-LD first, then the store's selectors.

Pipeline position: scrape (extract step, after JSON-LD, before the LLM fallback) ->
catalog -> search -> agent.
"""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urljoin

import lxml.html
from lxml.cssselect import CSSSelector

from higgs_agent.catalog.models import ProductDraft
from higgs_agent.catalog.normalize import clean_text
from higgs_agent.config import ExtractRules, StoreConfig, load_stores
from higgs_agent.scrapers.jsonld import extract_jsonld, parse_html, spec_table


def _select(
    tree: lxml.html.HtmlElement, rule: str | None, *, all_matches: bool = False
) -> list[str]:
    """Values of `rule` ("css selector" or "css selector@attribute") in the page.

    The text of each match (or the attribute), cleaned; only the first unless
    all_matches. An empty or missing rule gives [].
    """
    if not rule:
        return []
    selector, _, attribute = rule.partition("@")  # "a.fancybox@href" -> ("a.fancybox", "href")
    found = CSSSelector(selector.strip())(tree)
    values = []
    for element in found if all_matches else found[:1]:
        raw = element.get(attribute) if attribute else element.text_content()
        if raw and (value := clean_text(raw)):
            values.append(value)
    return values


def _first(tree: lxml.html.HtmlElement, rule: str | None) -> str | None:
    """The first value of `rule`, or None."""
    values = _select(tree, rule)
    return values[0] if values else None


def extract_html(html: str, url: str, rules: ExtractRules) -> ProductDraft | None:
    """A ProductDraft from the page's HTML with the store's selectors; None if the page
    has no name or no price there (a category page, a removed product).

    Stock: in stock when the `in_stock` selector matches, else out of stock when
    `out_of_stock` matches, else unknown. Specs come from the page's 2-column tables, as
    for JSON-LD pages. Relative image links become absolute.
    """
    tree = parse_html(html)
    name = _first(tree, rules.name)
    if name and rules.name_strip:
        name = re.sub(rules.name_strip, "", name).strip()  # e.g. itworks.ge's "ვიდეობარათი: "
    price = _first(tree, rules.price)
    if not name or not price:
        return None
    if rules.in_stock and _select(tree, rules.in_stock):
        in_stock: bool | None = True
    elif rules.out_of_stock and _select(tree, rules.out_of_stock):
        in_stock = False
    else:
        in_stock = None
    image = _first(tree, rules.image)
    crumbs = [c for c in _select(tree, rules.breadcrumbs, all_matches=True) if c != name]
    return ProductDraft(
        name=name,
        price=price,
        currency=rules.currency,
        original_price=_first(tree, rules.old_price),
        in_stock=in_stock,
        brand=_first(tree, rules.brand),
        sku=_first(tree, rules.sku),
        specs=spec_table(tree),
        breadcrumbs=crumbs,
        description=_first(tree, rules.description),
        image_url=urljoin(url, image) if image else None,
        condition=_first(tree, rules.condition),
    )


def extract_product(
    html: str, url: str, store: StoreConfig | None = None
) -> tuple[ProductDraft | None, Literal["jsonld", "html"]]:
    """The page's product: JSON-LD first, then the store's selectors (if it has any).

    Returns (draft or None, where it came from). `store`: the page's store config; None
    looks it up by the URL's host in config/stores.yaml.
    """
    if store is None:
        host = re.sub(r"^www\.", "", re.sub(r"^https?://", "", url).split("/")[0].lower())
        store = next((s for s in load_stores() if s.domain == host), None)
    draft = extract_jsonld(html, url, title_name=store.title_name if store else None)
    if draft is not None or store is None or store.extract is None:
        return draft, "jsonld"
    return extract_html(html, url, store.extract), "html"
