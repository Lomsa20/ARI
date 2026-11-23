"""Cross-store matching: which listings in different stores are the same product.

Every product gets a strict `group_key` when it is scraped (catalog/normalize.py: brand +
manufacturer part number, ...). Stores fill those fields differently, so on 2026-11-23
only 636 groups matched across stores. `regroup()` (run by `higgs regroup`, nightly after
`reclassify`) adds a looser rule on top: two listings are the same product when they
share a strong model code AND nothing contradicts it:

  - a strong code mixes letters and digits and has 5+ characters ("RB9412ND", "MK540");
    chipset codes ("B650M", "Z790") and "11-in-1" style codes are not model codes, and a
    code that names more than MAX_PER_STORE products in one store is generic;
  - the two listings are in different stores and the same top-level category;
  - computers are left to the strict key: one laptop code ("15IRX10") covers many
    configurations at very different prices;
  - the brands agree; if one is missing, the other's brand must appear in its name
    (a GP and a Duracell 9 V battery share the code 6LR61);
  - prices are within PRICE_RATIO of each other;
  - sizes stated in both names don't conflict ("50 cm" vs "2 m", "8GB" vs "16GB").

Measured on the catalog: 636 -> 1,000 groups in 2+ stores; 0 clear mistakes in 20
random new links (2 were colour variants of one model). Existing strict groups are never
split. The result goes into the product_groups table; the web page groups by it and
falls back to `group_key` for products scraped after the last regroup.

Pipeline position: scrape -> [catalog] -> search -> agent (price comparison).
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from higgs_agent.catalog import db
from higgs_agent.catalog.categories import OUT_OF_SCOPE_CATEGORY
from higgs_agent.catalog.models import Product
from higgs_agent.catalog.normalize import normalize_part_number, part_numbers_in_text

MAX_PER_STORE = 3  # a code naming more products than this in one store is generic
PRICE_RATIO = 3.0  # same product in two stores: prices within 3x (a wider gap = a variant)

# A strong model code: letters AND digits, 5+ characters, after normalization.
_STRONG = re.compile(r"^(?=.*[A-Z])(?=.*\d)[A-Z0-9]{5,}$")
# Chipset codes (B650M, Z790, X870E, H610M) name a platform, not one product.
_CHIPSET = re.compile(r"^[ABHXZ]\d{3}[A-Z]?$")
# "11-in-1", "3IN1": a feature, not a model.
_N_IN_1 = re.compile(r"^\d+IN\d+$")
# A size in a name: number + unit ("50 cm", "2m", "16GB", "65W", "10000mAh", "12V").
_SIZE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(cm|mm|m|gb|tb|w|mah|v)\b", re.IGNORECASE)

# The key a product is grouped by in SQL: its regrouped id if any, else its strict
# group_key, else its own id (no key = a group of one). Used with
# "products p LEFT JOIN product_groups g ON g.product_id = p.id".
MATCH_KEY_SQL = "COALESCE(g.group_id, CASE WHEN p.group_key = '' THEN p.id ELSE p.group_key END)"


@dataclass
class Listing:
    """The fields matching needs, for one product."""

    id: str
    store: str
    name: str
    brand: str  # lowercase letters and digits only ("TP-Link" -> "tplink")
    category: str
    key: str  # strict group_key (or the id when empty)
    price: float | None
    codes: set[str]  # strong model codes
    condition: str = "new"  # new / used / refurbished / open_box (unstated = new)


@dataclass
class RegroupResult:
    """What a regroup run produced."""

    groups_before: int  # groups in 2+ stores with the strict key alone
    groups_after: int  # ... with the looser rule added
    products_after: int  # products in those groups
    links: int  # code links that joined two groups


def _alnum(text: str) -> str:
    """Lowercase letters and digits only: 'TP-Link' -> 'tplink'."""
    return re.sub(r"[^0-9a-z]", "", text.lower())


def model_codes(name: str, mpns: list[str]) -> set[str]:
    """Strong model codes of a product: its manufacturer codes plus codes in its name."""
    found = set(mpns) | {normalize_part_number(c) for c in part_numbers_in_text(name)}
    return {c for c in found if _STRONG.match(c) and not _CHIPSET.match(c) and not _N_IN_1.match(c)}


# Each unit as (dimension, factor to that dimension's base unit): lengths in mm, storage
# in GB, so "50 cm" and "2 m" are comparable.
_UNITS = {
    "mm": ("length", 1), "cm": ("length", 10), "m": ("length", 1000),
    "gb": ("storage", 1), "tb": ("storage", 1000),
    "w": ("power", 1), "mah": ("charge", 1), "v": ("voltage", 1),
}  # fmt: skip


def _sizes(name: str) -> dict[str, float]:
    """The largest size stated in a name, per dimension: {'length': 2000.0, 'storage': 128.0}.

    The largest, because names often add a smaller one that isn't the product's size: the
    3.5 mm plug of a 2 m cable, the 8 GB RAM of a 128 GB phone.
    """
    sizes: dict[str, float] = {}
    for value, unit in _SIZE.findall(name):
        dimension, factor = _UNITS[unit.lower()]
        amount = float(value.replace(",", ".")) * factor  # "1,5 m" = 1.5 m
        sizes[dimension] = max(sizes.get(dimension, 0.0), amount)
    return sizes


def compatible(a: Listing, b: Listing) -> bool:
    """True if nothing contradicts two listings that share a model code (module docstring)."""
    if a.store == b.store or a.category != b.category or a.category == "computers":
        return False
    if a.condition != b.condition:  # a used card is never the same offer as a new one
        return False
    # Brands: equal, or the known one appears in the other listing's name.
    if a.brand and b.brand and a.brand != b.brand:
        return False
    if a.brand and not b.brand and a.brand not in _alnum(b.name):
        return False
    if b.brand and not a.brand and b.brand not in _alnum(a.name):
        return False
    if a.price and b.price and max(a.price, b.price) > PRICE_RATIO * min(a.price, b.price):
        return False
    size_a, size_b = _sizes(a.name), _sizes(b.name)
    return all(size_a[d] == size_b[d] for d in set(size_a) & set(size_b))


def _load(conn: sqlite3.Connection) -> list[Listing]:
    """Every searchable scraped product as a Listing. Read-only."""
    rows = conn.execute(
        "SELECT id, store, name, brand, category, part_numbers_normalized, group_key, price_gel, "
        "condition FROM products WHERE category != ? AND source != 'web'",
        (OUT_OF_SCOPE_CATEGORY,),
    ).fetchall()
    return [
        Listing(
            id=r[0],
            store=r[1],
            name=r[2],
            brand=_alnum(r[3] or ""),
            category=r[4],
            key=r[6] or r[0],
            price=r[7],
            codes=model_codes(r[2], json.loads(r[5])),
            condition=r[8] or "new",
        )
        for r in rows
    ]


def match_keys(conn: sqlite3.Connection, ids: list[str]) -> dict[str, str]:
    """Product id -> the key it is grouped by (MATCH_KEY_SQL). Read-only."""
    if not ids:
        return {}
    rows = conn.execute(
        f"SELECT p.id, {MATCH_KEY_SQL} FROM products p "
        "LEFT JOIN product_groups g ON g.product_id = p.id "
        f"WHERE p.id IN ({','.join('?' * len(ids))})",
        ids,
    ).fetchall()
    return {r[0]: r[1] for r in rows}


def group_members(conn: sqlite3.Connection, keys: list[str]) -> list[tuple[str, sqlite3.Row]]:
    """(match key, products row) for every searchable product in the given groups.

    Two indexed queries instead of one over MATCH_KEY_SQL (which no index covers):
    regrouped products by group_id, plus products scraped since the last regroup by
    their strict group_key. Read-only.
    """
    if not keys:
        return []
    marks = ",".join("?" * len(keys))
    regrouped = conn.execute(
        f"SELECT g.group_id, p.* FROM product_groups g JOIN products p ON p.id = g.product_id "
        f"WHERE g.group_id IN ({marks}) AND p.category != ?",
        [*keys, OUT_OF_SCOPE_CATEGORY],
    ).fetchall()
    newer = conn.execute(
        f"SELECT p.group_key, p.* FROM products p WHERE p.group_key IN ({marks}) "
        "AND p.category != ? "
        "AND NOT EXISTS (SELECT 1 FROM product_groups g WHERE g.product_id = p.id)",
        [*keys, OUT_OF_SCOPE_CATEGORY],
    ).fetchall()
    return [(row[0], row) for row in [*regrouped, *newer]]


def regroup(conn: sqlite3.Connection) -> RegroupResult:
    """Recompute the cross-store groups and store them in product_groups.

    Union-find: start from the strict groups (never split), then join two groups when a
    shared strong code links compatible listings. Recomputed from scratch every run, so a
    rule change applies to the whole catalog. Side effect: rewrites product_groups.
    """
    listings = _load(conn)
    by_id = {x.id: x for x in listings}

    # ----- Union-find over product ids -----
    parent = {x.id: x.id for x in listings}

    def find(pid: str) -> str:
        """The group representative of a product (with path halving: paths stay short)."""
        while parent[pid] != pid:
            parent[pid] = parent[parent[pid]]
            pid = parent[pid]
        return pid

    def stores_in_groups() -> int:
        """Groups whose members come from 2+ stores."""
        stores: dict[str, set[str]] = defaultdict(set)
        for x in listings:
            stores[find(x.id)].add(x.store)
        return sum(1 for s in stores.values() if len(s) > 1)

    # Step 1: the strict groups (same group_key).
    first_of_key: dict[str, str] = {}
    for x in listings:
        parent[find(x.id)] = find(first_of_key.setdefault(x.key, x.id))
    before = stores_in_groups()

    # Step 2: codes that are generic within some store are not used for linking.
    per_store = Counter((x.store, c) for x in listings for c in x.codes)
    generic = {code for (_, code), n in per_store.items() if n > MAX_PER_STORE}
    by_code: dict[str, list[str]] = defaultdict(list)
    for x in listings:
        for code in x.codes - generic:
            by_code[code].append(x.id)

    # Step 3: join groups through compatible listings that share a code.
    links = 0
    for ids in by_code.values():
        for i, a in enumerate(ids):
            for b in ids[i + 1 :]:
                if find(a) != find(b) and compatible(by_id[a], by_id[b]):
                    parent[find(a)] = find(b)
                    links += 1

    # Step 4: store each product's group id: the smallest strict key in its group, so
    # the id stays the same between runs when the group doesn't change.
    members: dict[str, list[Listing]] = defaultdict(list)
    for x in listings:
        members[find(x.id)].append(x)
    rows = []
    for group in members.values():
        group_id = min(x.key for x in group)
        rows += [(x.id, group_id) for x in group]
    conn.execute("DELETE FROM product_groups")
    conn.executemany("INSERT INTO product_groups (product_id, group_id) VALUES (?, ?)", rows)
    conn.commit()

    multi = [g for g in members.values() if len({x.store for x in g}) > 1]
    return RegroupResult(before, len(multi), sum(len(g) for g in multi), links)


# ===== Result cards: one per product, one row per store =====
# Used by the web page and the agent's search_catalog tool, so both number and count
# the same products.
@dataclass
class Card:
    """One result card: a product and every store that sells it (same group_key)."""

    id: str  # stable id for the page ("g-" + group key or product id)
    product: Product  # the product the search matched (its name and category are shown)
    offers: list[Product] = field(default_factory=list)  # one per store, cheapest first
    signals: list[str] = field(default_factory=list)  # which searches found it

    @property
    def best(self) -> Product:
        """The offer to recommend: cheapest in-stock one with a known price, else the first."""
        priced = [o for o in self.offers if o.price_gel is not None and o.in_stock is not False]
        return min(priced, key=lambda o: o.price_gel) if priced else self.offers[0]


def _offer_key(product: Product) -> tuple:
    """Sort key for a card's rows: in-stock first, then cheapest, unknown prices last."""
    return (product.in_stock is False, product.price_gel is None, product.price_gel or 0.0)


def group_products(conn: sqlite3.Connection, hits: list[tuple[Product, list[str]]]) -> list[Card]:
    """Group search hits into cards, adding the other stores that sell the same product.

    Products share a card when they are the same product across stores: the cross-store
    group from catalog/grouping.py (`higgs regroup`), else the strict group_key. A card has
    at most ONE row per store: two listings of one store in a group are variants (an HDMI
    cable series "HD104" in 1 m and 5 m), so the second gets its own card. The other
    stores' offers come from the catalog even when the search didn't rank them, so every
    card shows the full price comparison. Read-only.
    """
    keys_of = match_keys(conn, [p.id for p, _ in hits])
    cards: dict[str, Card] = {}
    for product, signals in hits:
        key = keys_of.get(product.id, product.id)
        card = cards.get(key)
        if card and any(o.url == product.url for o in card.offers):
            card.signals = sorted(set(card.signals) | set(signals))  # found twice
            continue
        if card and any(o.store == product.store for o in card.offers):
            key = product.id  # the same store again: a variant, so a card of its own
        cards[key] = Card(id=f"g-{key}"[:80], product=product, offers=[product], signals=signals)

    # The other stores' offers, for all cards at once; cheapest first, so a store with
    # several listings in a group contributes its cheapest one.
    members = group_members(conn, list(cards))
    offers = sorted(((k, db.row_to_product(r)) for k, r in members), key=lambda x: _offer_key(x[1]))
    for key, offer in offers:
        card = cards.get(key)
        if card and all(o.store != offer.store for o in card.offers):
            card.offers.append(offer)
    for card in cards.values():
        card.offers.sort(key=_offer_key)
    return list(cards.values())
