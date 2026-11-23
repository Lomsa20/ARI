"""Normalization: turn raw page values into clean catalog values.

- prices: "1 299,00 ₾" -> 1299.0, and only GEL prices are kept
- part numbers: "ESP32-WROOM-32" -> "ESP32WROOM32" for matching
- URLs: tracking parameters removed, so one product has one URL
- group keys: the same product in different stores gets the same key
- build_product(): ProductDraft (raw) -> Product (normalized)

Pipeline position: scrape -> [catalog] -> search -> agent. Called by scrapers/pipeline.py
for every scraped page; the part-number helpers are also used by search (M2).
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from higgs_agent.catalog.models import Product, ProductDraft

log = logging.getLogger(__name__)

# ===== Text =====
_TAG_RE = re.compile(r"<[^>]+>")  # HTML tags inside descriptions


def clean_text(value: Any, limit: int | None = None) -> str:
    """Plain text from a page value: HTML entities decoded, tags removed, spaces collapsed.

    Entities are decoded up to three times because some stores encode them twice
    ("&amp;amp;" -> "&amp;" -> "&").
    """
    if value is None or isinstance(value, dict | list):
        return ""
    text = str(value)
    for _ in range(3):
        decoded = html.unescape(text)
        if decoded == text:
            break
        text = decoded
    text = re.sub(r"\s+", " ", _TAG_RE.sub(" ", text)).strip()
    return text[:limit] if limit else text


# ===== Prices =====
_GEL_NAMES = {"gel", "₾", "lari", "ლარი", "ლ", "ლ."}


def parse_price(value: Any) -> float | None:
    """Parse a price as stores write it; None if there is no positive number.

    Handles: 1999 (number), "1999.00", "1 299,00 ₾" (space thousands, comma decimals),
    "1,299" and "1.299" (thousands separators), "1.299,00" (European style).
    """
    if value is None or isinstance(value, bool):  # bool is a subclass of int: reject it
        return None
    if isinstance(value, int | float):
        return float(value) if value > 0 else None
    # Keep only digits and separators: "1 299,00 ₾" -> "1299,00".
    s = "".join(ch for ch in str(value) if ch.isdigit() or ch in ".,")
    if not s:
        return None
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", s):
        # Groups of exactly three digits after each separator: thousands separators,
        # e.g. "1,299" or "1.299.000" (no decimal part).
        s = re.sub(r"[.,]", "", s)
    else:
        # Otherwise the last separator is the decimal point: "1299,00" or "1.299,00".
        s = s.replace(",", ".")
        if s.count(".") > 1:
            head, _, tail = s.rpartition(".")
            s = head.replace(".", "") + "." + tail
    try:
        price = float(s.strip("."))
    except ValueError:
        return None
    return price if price > 0 else None


def normalize_currency(value: Any) -> str | None:
    """'GEL' for any way of writing lari (GEL, ₾, ლარი, ...); other codes uppercased; None if empty."""
    text = clean_text(value).lower()
    if not text:
        return None
    if text in _GEL_NAMES:
        return "GEL"
    return {"$": "USD", "€": "EUR"}.get(text, text.upper()[:3])


def price_in_gel(value: Any, currency: Any, *, url: str) -> float | None:
    """The price as a GEL number, or None.

    A missing currency is assumed to be GEL: every store in scope is Georgian. A price in
    another currency is not converted (we don't track exchange rates); it is stored as
    None and logged so it can be checked.
    """
    price = parse_price(value)
    code = normalize_currency(currency)
    if price is not None and code not in (None, "GEL"):
        log.warning("non-GEL price %s %s at %s: stored without a price", price, code, url)
        return None
    return price


# ===== Part numbers =====
# Quantities and units are not part numbers: "1TB", "16GB", "65W", "10x", "100uF", "1080p".
# One number with an optional unit...
_UNIT_ATOM = (
    r"\d+(?:[.,]\d+)?(?:x|pcs|gb|tb|mb|kb|w|kw|v|kv|ma|mah|a|hz|khz|mhz|ghz|mm|cm|m|km|in|"
    r"inch|ms|ns|k|ohm|uf|nf|pf|f|gen|th|st|nd|rd|p)?"
)
# ...or several joined by x / + -, as in "2x16GB" or "16GB/500GB".
_UNIT_RE = re.compile(rf"^{_UNIT_ATOM}(?:[x×/+\-]{_UNIT_ATOM})*$", re.IGNORECASE)
# Interface and memory standards look like part numbers but name a technology, not a
# product, so they are excluded: DDR5, LPDDR4X, GDDR6, USB3, PCIe4, WiFi6, HDMI2, BT5.
# Also excluded: memory latency (CL36) and Wi-Fi speed classes (AC1200, AX3000, BE9300),
# while short model names like "AX55" or "BE22" stay.
_STANDARD_RE = re.compile(
    r"^(?:LP)?G?DDR\d\w*$|^USB\d\w*$|^PCIE\d\w*$|^WIFI\d\w*$|^HDMI\d\w*$|^BT\d\w*$|^M2$|"
    r"^CL\d+$|^A[CX]\d{3,5}$|^BE\d{4,5}$",
    re.IGNORECASE,
)
# Token separators in names and queries. "-", "." and "/" stay inside tokens so that
# "ESP32-WROOM-32" is one token.
_SPLIT_RE = re.compile(r"[\s,;:()\[\]{}|+\"'«»“”„]+")


def normalize_part_number(code: str) -> str:
    """Matching form of a part number: uppercase, spaces and hyphens removed.

    "esp32-wroom-32" -> "ESP32WROOM32", "2N 2222a" -> "2N2222A".
    """
    return re.sub(r"[\s\-]+", "", code).upper()


def looks_like_part_number(token: str) -> bool:
    """True for codes like 2N2222, ESP32-WROOM-32, R7-7735U; False for units and standards.

    A part number mixes letters and digits and has at least 3 characters once
    separators are removed.
    """
    compact = re.sub(r"[^0-9A-Za-z]", "", token)
    return (
        len(compact) >= 3
        and any(ch.isdigit() for ch in compact)
        and any(ch.isalpha() for ch in compact)
        and not _UNIT_RE.match(token)
        and not _STANDARD_RE.match(compact)
    )


def part_numbers_in_text(text: str) -> list[str]:
    """Part-number-like tokens in a product name, as written (duplicates removed)."""
    tokens = [t.strip("-./") for t in _SPLIT_RE.split(text)]
    return list(dict.fromkeys(t for t in tokens if t and looks_like_part_number(t)))


def query_part_numbers(query: str) -> list[str]:
    """Normalized part numbers a user query may contain (used by search in M2).

    Besides single tokens ("2N2222", "ESP32-WROOM-32"), it joins 2-3 neighbouring tokens,
    because people type codes with spaces: "esp32 wroom 32" -> "ESP32WROOM32",
    "RTX 4060" -> "RTX4060". Units ("1TB SSD") never join.
    """
    tokens = [t.strip("-./") for t in _SPLIT_RE.split(query) if t.strip("-./")]
    found = [normalize_part_number(t) for t in tokens if looks_like_part_number(t)]
    for size in (2, 3):
        for i in range(len(tokens) - size + 1):
            parts = tokens[i : i + size]
            # Join only short pieces (codes are short) where at least one piece has a digit,
            # and never across a unit like "1TB".
            if (
                all(len(p) <= 8 for p in parts)
                and any(any(ch.isdigit() for ch in p) for p in parts)
                and not any(_UNIT_RE.match(p) and not p.isdigit() for p in parts)
            ):
                joined = "".join(parts)
                if looks_like_part_number(joined):
                    found.append(normalize_part_number(joined))
    return list(dict.fromkeys(found))


# ===== URLs =====
# Query parameters that only track marketing campaigns; they don't change the page.
_TRACKING_PARAMS = re.compile(
    r"^(?:utm_\w+|fbclid|gclid|gbraid|wbraid|yclid|msclkid|mc_cid|mc_eid|_ga|_gl|ref|"
    r"ref_src|igshid|srsltid)$",
    re.IGNORECASE,
)


# A store's own item number at the end of a title: "Arduino Uno+usb (137)",
# "PS2 mouse interface socket (7106)L" (edisonstore.ge). (?!...) keeps years: "(2024)".
_TRAILING_STORE_ID = re.compile(r"\s*\((?!(?:19|20)\d\d\))\d+\)[A-Za-z]*\s*$")


def display_name(name: str) -> str:
    """The title as shown to people: without a trailing store item number.

    Display-time only: the stored name keeps it (it is part of what the store shows, and
    search and grouping were built on it).
    """
    return _TRAILING_STORE_ID.sub("", name) or name


def canonical_url(url: str) -> str:
    """URL without tracking parameters or fragment, with a lowercase host.

    Two links to the same product ("...?utm_source=fb" and the plain URL) become one
    catalog entry. Other parameters stay: some stores identify products by them
    (dac.ge uses "?product=4942").
    """
    parts = urlsplit(url.strip())
    query = urlencode(
        [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not _TRACKING_PARAMS.match(k)
        ]
    )
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", query, ""))


# ===== Cross-store grouping =====
# Condition words as stores write them (schema.org itemCondition values, English, Georgian),
# checked in this order: "like new" and "გახსნილი ყუთი" (open box) are not new.
_CONDITIONS: list[tuple[str, str]] = [
    (r"refurbish|renewed|აღდგენილ|რეფერბიშ", "refurbished"),
    (r"open.?box|გახსნილი", "open_box"),
    (r"used|damaged|pre.?owned|second.?hand|like new|მეორად", "used"),
    (r"\bnew|ახალი", "new"),
]


def normalize_condition(raw: str | None) -> str | None:
    """A stated condition as new / used / refurbished / open_box; None if not stated.

    "https://schema.org/UsedCondition" -> used, "ახალი" -> new, "გახსნილი ყუთი" -> open_box.
    """
    text = (raw or "").lower()
    for pattern, condition in _CONDITIONS:
        if re.search(pattern, text):
            return condition
    return None


def group_key(brand: str | None, manufacturer_codes: list[str], name: str) -> str:
    """Key shared by listings of the same product in different stores.

    In order of reliability:
      1. brand + the manufacturer part number (MPN or model) from the page;
      2. brand + all part-number-like codes in the name, sorted;
      3. brand + the name, lowercased with punctuation removed.
    Store SKUs are never used: each store numbers its articles differently. When unsure,
    the key errs on the side of NOT grouping, because a wrong group would compare the
    prices of two different products.
    """
    brand_key = re.sub(r"[^0-9a-z]", "", (brand or "").lower())
    if manufacturer_codes:
        return f"{brand_key}|{normalize_part_number(manufacturer_codes[0])}"
    codes = sorted({normalize_part_number(c) for c in part_numbers_in_text(name)})
    if codes:
        return f"{brand_key}|{'+'.join(codes)}"
    return f"{brand_key}|{re.sub(r'[^0-9a-z]', '', name.lower())}"


# ===== Draft -> Product =====
# Spec-table keys that hold the brand or the manufacturer part number (English, Georgian,
# Russian). Stores whose JSON-LD lacks them (pcshop.ge) still show them in the spec table.
_BRAND_KEYS = {"brand", "manufacturer", "ბრენდი", "მწარმოებელი", "производитель", "бренд"}
_MPN_KEYS = {
    "part number",
    "mpn",
    "manufacturer part number",
    "model number",
    "part no",
    "მოდელის კოდი",
    "артикул производителя",
}


def spec_value(specs: dict[str, str], keys: set[str]) -> str | None:
    """First spec whose key (lowercased, without a trailing colon) is in `keys`."""
    for key, value in specs.items():
        if key.lower().rstrip(": ") in keys and value:
            return value
    return None


def spec_pairs(text: str) -> dict[str, str]:
    """Specs from 'Key: value; Key: value' lists, common in component descriptions.

    Only used when there are at least 3 pairs, so ordinary sentences with a colon are
    not mistaken for specs.
    """
    pairs = re.findall(r"([^:;\n]{2,50}):\s*([^;\n]{1,150})", text or "")
    if len(pairs) < 3:
        return {}
    return {k.strip(): v.strip().rstrip(".") for k, v in pairs[:40]}


def build_product(
    draft: ProductDraft,
    *,
    url: str,
    store: str,
    source: str,
    category: str,
    subcategory: str | None,
) -> Product | None:
    """Normalize a ProductDraft into a Product; None if the draft has no usable name.

    `category`/`subcategory` come from catalog/categories.py (decided by the caller, so
    the pipeline knows which products still need LLM classification).
    """
    name = clean_text(draft.name, 300)
    if not name:
        return None

    # Prices in GEL; anything else becomes None (see price_in_gel).
    price = price_in_gel(draft.price, draft.currency, url=url)
    original = price_in_gel(draft.original_price, draft.currency, url=url)

    # Specs: what the page lists, plus "Key: value;" lists from the description if the
    # page gave fewer than 3 specs. The store's category path is kept as a spec too,
    # because it is useful for keyword search.
    description = clean_text(draft.description) or None
    specs = {clean_text(k, 60): clean_text(v, 200) for k, v in draft.specs.items() if v}
    if len(specs) < 3 and description:
        specs.update(spec_pairs(description))
    if draft.breadcrumbs:
        specs["store_category"] = " > ".join(draft.breadcrumbs)

    # Brand and manufacturer codes: from the structured data, else from the spec table.
    brand = clean_text(draft.brand) or spec_value(specs, _BRAND_KEYS)
    manufacturer_codes = [clean_text(c) for c in draft.part_numbers if clean_text(c)]
    if not manufacturer_codes and (mpn := spec_value(specs, _MPN_KEYS)):
        manufacturer_codes = [mpn]

    # Part numbers: manufacturer codes, then the store SKU, then codes found in the name.
    shown = [*manufacturer_codes, clean_text(draft.sku or "")] + part_numbers_in_text(name)
    part_numbers = list(dict.fromkeys(c for c in shown if c))
    # A used, refurbished or open-box item is never the same offer as a new one: its own
    # group key keeps it out of the new product's price comparison.
    condition = normalize_condition(draft.condition)
    key = group_key(brand, manufacturer_codes, name)
    if condition not in (None, "new"):
        key = f"{key}|{condition}"
    return Product(
        store=store,
        url=canonical_url(url),
        name=name,
        brand=brand,
        category=category,
        subcategory=subcategory,
        price_gel=price,
        original_price_gel=original,
        in_stock=draft.in_stock,
        part_numbers=part_numbers,
        part_numbers_normalized=list(dict.fromkeys(normalize_part_number(c) for c in part_numbers)),
        specs=specs,
        description=description,
        image_url=draft.image_url,
        source=source,
        group_key=key,
        condition=condition,
    )
