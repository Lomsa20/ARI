"""Extract a product from a page's schema.org JSON-LD, plus other page helpers.

Most store platforms (WooCommerce, Shopify, custom shops) embed machine-readable product
data in the page for search engines:

    <script type="application/ld+json">
      {"@type": "Product", "name": "...", "offers": {"price": "1999", "priceCurrency": "GEL"}}
    </script>

Reading it is far more reliable than CSS selectors, and it works for every store without
store-specific code. This file also has the page helpers the rest of the scraper needs:
breadcrumbs, spec tables, meta tags, links, and the trimmed page text sent to the LLM
fallback (llm_extract.py) when a page has no usable JSON-LD.

Pipeline position: [scrape] -> catalog -> search -> agent. Called by pipeline.py.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urljoin

import lxml.html

from higgs_agent.catalog.models import ProductDraft
from higgs_agent.catalog.normalize import canonical_url, clean_text, parse_price

# schema.org types that describe a product ("ProductGroup" = a product with variants).
_PRODUCT_TYPES = {"product", "productmodel", "individualproduct", "productgroup"}


# ===== HTML parsing =====
def parse_html(html: str) -> lxml.html.HtmlElement:
    """Parse a page with lxml.

    The page is passed as UTF-8 bytes with an explicit parser encoding: lxml refuses
    Python strings that start with an XML encoding declaration (some XHTML pages do).
    """
    parser = lxml.html.HTMLParser(encoding="utf-8")
    return lxml.html.document_fromstring(html.encode("utf-8", errors="replace"), parser=parser)


def meta_tags(tree: lxml.html.HtmlElement) -> dict[str, str]:
    """<meta> tags as {name: content}, e.g. {'og:title': ..., 'description': ...}."""
    tags: dict[str, str] = {}
    for meta in tree.xpath("//meta[@content]"):
        key = meta.get("property") or meta.get("name") or meta.get("itemprop")
        if key:
            tags.setdefault(key.lower(), meta.get("content"))  # first one wins
    return tags


def links(html: str, base_url: str) -> list[str]:
    """Absolute URLs of all <a href> links on a page (used by the crawl fallback)."""
    tree = parse_html(html)
    hrefs = (h.strip() for h in tree.xpath("//a/@href"))
    return [
        urljoin(base_url, h)
        for h in hrefs
        if h and not h.startswith(("#", "mailto:", "tel:", "javascript:"))
    ]


# ===== JSON-LD =====
def _load_json(raw: str) -> Any:
    """Parse one JSON-LD block, tolerating common store mistakes.

    strict=False accepts raw newlines inside strings (frequent in descriptions); a second
    attempt removes trailing commas ("{...,}"), which browsers accept but JSON doesn't.
    """
    raw = raw.strip().removeprefix("<!--").removesuffix("-->").strip()
    for attempt in (raw, re.sub(r",\s*([}\]])", r"\1", raw)):
        try:
            return json.loads(attempt, strict=False)
        except json.JSONDecodeError:
            continue
    return None


# The start of a schema.org object inside ordinary JavaScript: {"@context":"https://schema.org"
# (slashes may be escaped as \/ by PHP's json_encode).
_EMBEDDED_SCHEMA = re.compile(r'\{\s*"@context"\s*:\s*"https?:(?:\\?/){2}schema\.org')


def _embedded_objects(script_text: str) -> list[Any]:
    """schema.org objects embedded in an inline script, e.g. var result = {..., "jsonld":
    {"@context": "https://schema.org", "@type": "Product", ...}} (dac.ge does this instead
    of a ld+json tag). raw_decode parses one JSON value starting at the match and ignores
    the JavaScript around it."""
    found = []
    decoder = json.JSONDecoder(strict=False)
    for match in _EMBEDDED_SCHEMA.finditer(script_text):
        try:
            found.append(decoder.raw_decode(script_text, match.start())[0])
        except json.JSONDecodeError:
            continue
    return found


def json_ld_objects(tree: lxml.html.HtmlElement) -> list[dict[str, Any]]:
    """All JSON-LD objects on the page, flattened.

    Read from <script type="application/ld+json"> tags and, failing those, from schema.org
    objects embedded in other inline scripts. Stores nest objects in several ways: a
    top-level list, an "@graph" array (WooCommerce with Yoast), or "mainEntity". All of
    them are unpacked into one flat list.
    """
    queue: list[Any] = []
    for script in tree.xpath('//script[contains(@type, "ld+json")]'):
        queue.append(_load_json(script.text or ""))
    if not queue:
        for script in tree.xpath("//script[not(@src) and not(contains(@type, 'ld+json'))]"):
            queue.extend(_embedded_objects(script.text or ""))
    objects: list[dict[str, Any]] = []
    while queue:
        item = queue.pop(0)
        if isinstance(item, list):
            queue[:0] = item  # keep page order
        elif isinstance(item, dict):
            objects.append(item)
            queue.extend(_as_list(item.get("@graph")))
            if isinstance(item.get("mainEntity"), dict | list):
                queue.extend(_as_list(item["mainEntity"]))
    return objects


def _as_list(value: Any) -> list[Any]:
    """JSON-LD fields may hold one value or a list; always return a list (None -> [])."""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _types(obj: dict[str, Any]) -> set[str]:
    """Lowercase schema.org types of an object: 'https://schema.org/Product' -> 'product'."""
    return {
        str(t).rsplit("/", 1)[-1].rsplit(":", 1)[-1].lower() for t in _as_list(obj.get("@type"))
    }


def _availability(value: Any) -> bool | None:
    """schema.org availability -> in stock? 'https://schema.org/InStock' -> True."""
    if not value:
        return None
    word = str(value).rsplit("/", 1)[-1].replace(" ", "").lower()
    if word in {"instock", "limitedavailability", "onlineonly", "instoreonly"}:
        return True
    if word in {"outofstock", "soldout", "discontinued", "preorder", "backorder", "presale"}:
        return False  # pre-order/back-order: can't be bought right now
    return None


def offer_info(offers: Any) -> tuple[Any, str | None, bool | None, Any]:
    """(price, currency, in_stock, original_price) from schema.org "offers".

    Offers come in several shapes, all handled here:
      - one Offer: {"price": "1999", "priceCurrency": "GEL"}
      - a list of Offers (the first one with a price wins)
      - an AggregateOffer: {"lowPrice": ..., "offers": [...]}
      - the price inside "priceSpecification" (WooCommerce, e.g. pcshop.ge), where an
        entry with priceType "StrikethroughPrice"/"ListPrice" is the pre-discount price.
    """
    original = None
    first_stock = None
    for offer in _as_list(offers):
        if not isinstance(offer, dict):
            continue
        if isinstance(offer.get("offers"), dict | list):  # AggregateOffer with nested offers
            nested = offer_info(offer["offers"])
            if nested[0] is not None:
                return nested
        price = offer.get("price") if parse_price(offer.get("price")) else offer.get("lowPrice")
        currency = offer.get("priceCurrency")
        for spec in _as_list(offer.get("priceSpecification")):
            if not isinstance(spec, dict):
                continue
            kind = str(spec.get("priceType", "")).lower()
            if any(k in kind for k in ("strikethrough", "listprice", "srp", "msrp")):
                original = original or spec.get("price")
            elif price is None or not parse_price(price):
                price, currency = spec.get("price"), currency or spec.get("priceCurrency")
        stock = _availability(offer.get("availability"))
        first_stock = stock if first_stock is None else first_stock
        if parse_price(price):
            return price, currency, stock, original
    return None, None, first_stock, original


def _pick_main_product(products: list[dict[str, Any]], page_url: str) -> dict[str, Any] | None:
    """Choose the page's own product when the JSON-LD lists several.

    Some pages also describe related products or variants as Product objects. The page's
    product is the one whose "url"/"@id" is the page URL; failing that, the first with a
    name and a price, then the first with a price (the name can come from the page title),
    then the first with a name.
    """
    page = canonical_url(page_url).rstrip("/")
    for product in products:
        for key in ("url", "@id"):
            value = product.get(key)
            if (
                isinstance(value, str)
                and canonical_url(urljoin(page_url, value)).rstrip("/") == page
            ):
                return product
    named = [p for p in products if clean_text(p.get("name"))]
    priced = [p for p in products if offer_info(p.get("offers"))[0] is not None]
    for candidates in ([p for p in named if p in priced], priced, named):
        if candidates:
            return candidates[0]
    return None


def extract_jsonld(html: str, url: str, title_name: str | None = None) -> ProductDraft | None:
    """A ProductDraft from the page's JSON-LD, or None if there is no usable Product.

    Usable = a Product (or ProductGroup) with a name and a price; without a price the
    pipeline tries the LLM fallback instead. title_name: the store's `title_name` regex
    (config/stores.yaml); when it matches the page's og:title, its first group is the
    product name (for stores whose JSON-LD names are bare codes).
    """
    tree = parse_html(html)
    objects = json_ld_objects(tree)
    product = _pick_main_product([o for o in objects if _types(o) & _PRODUCT_TYPES], url)
    if product is None:
        return None

    price, currency, in_stock, original = offer_info(product.get("offers"))
    if price is None:  # ProductGroup: the price sits on the variants
        for variant in _as_list(product.get("hasVariant")):
            if isinstance(variant, dict):
                price, currency, in_stock, original = offer_info(variant.get("offers"))
                if price is not None:
                    break
    if price is None:
        return None

    # brand is a string or {"@type": "Brand", "name": ...}
    brand = product.get("brand")
    brand = brand.get("name") if isinstance(brand, dict) else (_as_list(brand) or [None])[0]

    # Manufacturer codes (shared across stores) vs. the store's own SKU.
    codes = []
    for key in ("mpn", "model"):
        value = product.get(key)
        value = value.get("name") if isinstance(value, dict) else value  # model can be an object
        if isinstance(value, str | int) and clean_text(value):
            codes.append(clean_text(value))

    specs = {}
    for key in ("gtin13", "gtin12", "gtin8", "gtin", "color"):
        if isinstance(product.get(key), str | int):
            specs[key] = clean_text(product[key])
    for prop in _as_list(product.get("additionalProperty")):  # PropertyValue list
        if isinstance(prop, dict) and prop.get("name") and prop.get("value") not in (None, ""):
            specs[clean_text(prop["name"], 60)] = clean_text(prop["value"], 200)
    specs.update({k: v for k, v in spec_table(tree).items() if k not in specs})

    # Some stores leave the JSON-LD name empty (megatechnica.ge); the price and stock in
    # the JSON-LD are still good, so take the name from the page itself instead.
    name = clean_text(product.get("name")) or _page_title(tree)
    if title_name and (match := re.search(title_name, clean_text(meta_tags(tree).get("og:title")))):
        name = clean_text(match.group(1)) or name
    if not name:
        return None

    return ProductDraft(
        name=name,
        price=price,
        currency=currency,
        original_price=original,
        in_stock=in_stock,
        brand=clean_text(brand) or None,
        part_numbers=codes,
        sku=clean_text(product.get("sku")) or None,
        specs=specs,
        breadcrumbs=breadcrumbs(tree, objects, name),
        description=clean_text(product.get("description")) or None,
        # The JSON-LD image, else the page's og:image (megatechnica.ge sends "image": null).
        image_url=_image_url(product.get("image"), url)
        or _image_url(meta_tags(tree).get("og:image"), url),
        # schema.org puts the condition on the product or on its offer (breezy.ge: offer).
        condition=_condition(product),
    )


def _condition(product: dict[str, Any]) -> str | None:
    """The schema.org itemCondition of the product or its first offer, as found."""
    if product.get("itemCondition"):
        return str(product["itemCondition"])
    for offer in _as_list(product.get("offers")):
        if isinstance(offer, dict) and offer.get("itemCondition"):
            return str(offer["itemCondition"])
    return None


def _page_title(tree: lxml.html.HtmlElement) -> str:
    """Product name from the page when JSON-LD has none: og:title, then <h1>, then <title>.

    og:title often ends with the store name ("Sven AP-B700MV | Megatechnica"), so the
    og:site_name is cut off when present.
    """
    meta = meta_tags(tree)
    title = clean_text(meta.get("og:title"))
    site = clean_text(meta.get("og:site_name"))
    if title and site and site in title and title != site:
        title = title.replace(site, "").strip(" -–—|:•")
    h1 = tree.xpath("//h1")
    return (
        title
        or (clean_text(h1[0].text_content()) if h1 else "")
        or clean_text(tree.findtext(".//title"))
    )


def has_jsonld_product(html: str) -> bool:
    """True if the page has any JSON-LD Product (even one without a price)."""
    return any(_types(o) & _PRODUCT_TYPES for o in json_ld_objects(parse_html(html)))


# A GEL amount in page text: "₾ 45", "1 299,00 ₾", "45 GEL", "45 ლარი", "45 ლ."
_PRICE_TEXT = re.compile(
    r"(?:₾|\bGEL\b|ლარი)\s*(\d[\d\s.,]{0,12})|(\d[\d\s.,]{0,12})\s*(?:₾|\bGEL\b|ლარი|ლ\.)",
    re.IGNORECASE,
)
# Buy buttons in English, Georgian ("add to cart", "buy") and Russian.
_BUY_TEXT = re.compile(
    r"add to (?:cart|basket)|buy now|კალათაში|ყიდვა|შეძენა|შეიძინე|в корзину|купить", re.IGNORECASE
)


def looks_like_product_page(url: str, html: str) -> bool:
    """Cheap test used while discovering URLs: is this a product page?

    True if the page has a JSON-LD Product, or shows a non-zero GEL price next to a buy
    button. Listing pages pass the second test too, which is fine: the extraction steps
    sort them out later. `url` is unused but keeps the signature discover.py expects.
    """
    if has_jsonld_product(html):
        return True
    body = parse_html(html).find("body")
    text = body.text_content() if body is not None else ""
    has_price = any(parse_price(m.group(1) or m.group(2)) for m in _PRICE_TEXT.finditer(text))
    return has_price and bool(_BUY_TEXT.search(text))


def _image_url(value: Any, base_url: str) -> str | None:
    """First image URL; "image" can be a string, a list, or an ImageObject."""
    first = (_as_list(value) or [None])[0]
    if isinstance(first, dict):
        first = first.get("url") or first.get("contentUrl")
    return urljoin(base_url, str(first)) if first else None


# ===== Breadcrumbs and specs =====
def breadcrumbs(tree: lxml.html.HtmlElement, objects: list[dict[str, Any]], name: str) -> list[str]:
    """The store's category path for the product, top level first, e.g. ['PC Hardware', 'CPU'].

    Read from a JSON-LD BreadcrumbList (the longest one if there are several), else from
    HTML elements whose class contains "breadcrumb". "Home" and the product's own name
    are removed from the ends.
    """
    best: list[str] = []
    for obj in objects:
        if "breadcrumblist" not in _types(obj):
            continue
        items = [e for e in _as_list(obj.get("itemListElement")) if isinstance(e, dict)]
        items.sort(key=lambda e: parse_price(e.get("position")) or 0)  # numeric "position"
        names = []
        for entry in items:
            item = entry.get("item")
            label = entry.get("name") or (item.get("name") if isinstance(item, dict) else None)
            if clean_text(label):
                names.append(clean_text(label))
        if len(names) > len(best):
            best = names
    if not best:
        best = [
            t
            for a in tree.xpath('//*[contains(@class, "breadcrumb")]//a')
            if (t := clean_text(a.text_content()))
        ]
    if len(best) > 1:
        best = best[1:]  # first entry is the home page ("Home", "მთავარი", store name)
    if best and name and best[-1].casefold() == name.casefold():
        best = best[:-1]
    return best


def spec_table(tree: lxml.html.HtmlElement) -> dict[str, str]:
    """Specs from 2-column tables (<tr><th>Socket</th><td>AM5</td></tr>) and <dl> lists.

    JSON-LD rarely carries specs, but nearly every store shows a spec table. A table must
    have at least 3 key/value rows to count, so layout tables are ignored. No store-specific
    selectors: this works on the plain HTML structure.
    """
    specs: dict[str, str] = {}
    for table in tree.xpath("//table"):
        pairs = []
        for row in table.xpath(".//tr"):
            cells = row.xpath("./th|./td")
            if len(cells) != 2:
                continue
            # Some stores group specs: the left cell is a section ("General") and the right
            # cell lists "Key: value" lines (pcshop.ge). Then the lines are the specs.
            if nested := _key_value_lines(cells[1]):
                pairs.extend(nested)
                continue
            key, value = clean_text(cells[0].text_content()), clean_text(cells[1].text_content())
            if 1 < len(key) <= 60 and 0 < len(value) <= 200:
                pairs.append((key, value))
        if len(pairs) >= 3:
            specs.update(pairs)
    for dl in tree.xpath("//dl"):
        keys, values = dl.xpath("./dt"), dl.xpath("./dd")
        if len(keys) == len(values) >= 3:
            for k, v in zip(keys, values, strict=True):
                key, value = clean_text(k.text_content()), clean_text(v.text_content())
                if 1 < len(key) <= 60 and 0 < len(value) <= 200:
                    specs[key] = value
    return dict(list(specs.items())[:40])  # cap: some pages have huge comparison tables


def _key_value_lines(cell: lxml.html.HtmlElement) -> list[tuple[str, str]]:
    """'Key: value' lines inside one table cell (lines separated by <br>); [] if fewer than 2.

    <b>Brand: </b>Kingston<br><b>Part Number: </b>KF568C34<br>
      -> [("Brand", "Kingston"), ("Part Number", "KF568C34")]
    """
    lines = [cell.text or ""]
    for child in cell:  # each <br> starts a new line; other tags continue the current one
        if child.tag == "br":
            lines.append(child.tail or "")
        else:
            lines[-1] += child.text_content() + (child.tail or "")
    pairs = []
    for line in lines:
        key, sep, value = clean_text(line).partition(":")
        if sep and 1 < len(key) <= 60 and 0 < len(value.strip()) <= 200:
            pairs.append((key.strip(), value.strip()))
    return pairs if len(pairs) >= 2 else []


# ===== Text for the LLM fallback =====
def page_text(html: str, url: str, limit: int = 6000) -> str:
    """Trimmed page text for the LLM: title, meta tags, breadcrumbs, then the main text.

    Navigation, header, footer, scripts and styles are removed first; they are long and
    contain no product data. Meta tags are included because some stores (e.g. dac.ge) put
    the product name and specs only there. `limit` caps the main text (cost control).
    """
    tree = parse_html(html)
    meta = meta_tags(tree)
    title = clean_text(tree.findtext(".//title"))
    lines = [f"URL: {url}", f"TITLE: {title}"]
    for key in ("og:title", "og:description", "description"):
        if meta.get(key):
            lines.append(f"{key.upper()}: {clean_text(meta[key], 500)}")
    if crumbs := breadcrumbs(tree, json_ld_objects(tree), title):
        lines.append("BREADCRUMBS: " + " > ".join(crumbs))

    for node in tree.xpath(
        "//script|//style|//noscript|//svg|//template|//header|//footer|//nav|//aside|//iframe"
    ):
        node.drop_tree()  # remove the element and everything inside it
    roots = tree.xpath("//main") or tree.xpath('//*[@role="main"]') or tree.xpath("//body")
    text = "\n".join(t.strip() for t in roots[0].itertext() if t.strip()) if roots else ""
    return "\n".join(lines) + "\n\nPAGE TEXT:\n" + text[:limit]
