"""Find a store's product-page URLs without store-specific code.

Steps (see discover()):
  1. Sitemaps: "Sitemap:" lines in robots.txt, else common paths (/sitemap.xml, ...).
     Sitemap indexes are followed; when an index has product sitemaps
     (WooCommerce "sitemap-post-type-product.xml", "/sitemap/products/...", Yoast
     "product-sitemap.xml"), only those are read.
  2. Filtering: out-of-scope sections (furniture, kitchen, ...) and filtered listing
     pages ("/vendor=apple/...") are dropped; if the sitemap mixes page types, product
     URLs are recognized by their shape, or by sampling a few pages per URL pattern.
  3. One language per product: many Georgian stores list every product in Georgian,
     English and Russian. We keep one version (English by default: the embedding model
     works best with English).
  4. No sitemap at all: a small breadth-first crawl from the home page ("category-page
     fallback"), keeping pages that look like products.

Pipeline position: [scrape] -> catalog -> search -> agent. Called by pipeline.py.
"""

from __future__ import annotations

import html
import logging
import re
from collections import Counter, defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from higgs_agent.catalog.categories import url_out_of_scope
from higgs_agent.catalog.normalize import canonical_url
from higgs_agent.config import StoreConfig
from higgs_agent.scrapers.http import PoliteClient, RobotsDisallowed, host_of
from higgs_agent.scrapers.jsonld import links

log = logging.getLogger(__name__)

# (url, html) -> does this page look like a product page? Passed in by pipeline.py.
IsProductPage = Callable[[str, str], bool]

DEFAULT_SITEMAPS = ("/sitemap.xml", "/sitemap_index.xml", "/wp-sitemap.xml", "/sitemap/sitemap.xml")
MAX_SITEMAP_FILES = 400  # safety cap: big stores split sitemaps into many files

# Child sitemaps that list categories, tags, brands or blog posts, not products.
# "post-type-product" (WooCommerce) must NOT match, hence the narrow "posts?" rule.
NON_PRODUCT_SITEMAP = re.compile(
    r"product[_-]?(?:cat|categor|tag|brand|attribute)|categor|taxonom|post-type-(?:page|post)\b|"
    r"[/_-]posts?(?:[_.]|-sitemap|$)|"
    r"[/_-](?:pages?|blogs?|news|articles?|authors?|brands?|manufacturers?|tags?|vendors?)"
    r"(?:[_.-]|$)",
    re.IGNORECASE,
)
# URL shapes typical of product pages: /product/<slug>, /shop/<slug>, "...-p38837",
# "?product=4942".
PRODUCT_URL_HINT = re.compile(
    r"/(?:products?|shop|item|goods|p)/[^/?]+|[-_]p\d{2,}(?:\.html?)?/?$|"
    r"[?&](?:product|product_id|productid|pid|item|item_id)=\d+",
    re.IGNORECASE,
)
# Product ids that stay the same across language versions: "-p38837" or "?product=4942".
_PRODUCT_ID = re.compile(
    r"[-_]p(\d{2,})(?:\.html?)?/?$|[?&](?:product|product_id|productid|pid)=(\d+)", re.IGNORECASE
)
# A path segment containing "=" is a filtered listing: /smartphone/vendor=apple/series=...
_FACET = re.compile(r"/[^/?]*=[^/?]*")
_ASSET = re.compile(
    r"\.(?:jpe?g|png|gif|webp|svg|ico|css|js|pdf|zip|rar|mp4|mp3|xml|json)$", re.IGNORECASE
)
_PAGE_PARAMS = {"page", "p", "pg", "paged", "pagenum"}  # pagination params kept while crawling
# Language prefixes seen in Georgian stores: /en/..., /ka/..., /ka-ge/..., /ru/...
_LANGS = {
    "en": "en",
    "en-us": "en",
    "en-gb": "en",
    "eng": "en",
    "ka": "ka",
    "ge": "ka",
    "ka-ge": "ka",
    "geo": "ka",
    "ru": "ru",
    "ru-ru": "ru",
    "rus": "ru",
}


@dataclass
class SitemapEntry:
    """One <url> of a sitemap."""

    url: str
    alternates: dict[str, str] = field(default_factory=dict)  # hreflang -> URL of that language


@dataclass
class Discovery:
    """What discover() found."""

    method: str = "-"  # sitemap | crawl | -
    urls: list[str] = field(default_factory=list)  # product page URLs
    sitemaps_read: int = 0
    robots_blocked: bool = False  # robots.txt disallows every product URL
    notes: list[str] = field(default_factory=list)


# ===== Sitemap parsing =====
# Regular expressions instead of an XML parser: real sitemaps have namespace prefixes,
# CDATA sections and the occasional XML error, and regexes shrug all of that off.
def _block(tag: str) -> re.Pattern[str]:
    """Regex for <tag ...>...</tag>, with or without a namespace prefix (<ns:tag>)."""
    return re.compile(rf"<(?:\w+:)?{tag}\b[^>]*>(.*?)</(?:\w+:)?{tag}>", re.DOTALL | re.IGNORECASE)


_SITEMAP_BLOCK, _URL_BLOCK = _block("sitemap"), _block("url")
_LOC = re.compile(r"<loc>(.*?)</loc>", re.DOTALL | re.IGNORECASE)  # plain <loc>, not <image:loc>
_LINK = re.compile(r"<(?:\w+:)?link\b[^>]*>", re.IGNORECASE)  # <xhtml:link hreflang=... href=...>


def _clean_loc(text: str) -> str:
    """The URL inside a <loc> element: whitespace, CDATA wrapper and &amp; entities removed."""
    text = text.strip()
    if text.startswith("<![CDATA["):
        text = text[9:].removesuffix("]]>")
    return html.unescape(text.strip())  # "&amp;" in URLs -> "&"


def _attr(tag: str, name: str) -> str | None:
    """Value of attribute `name` in an XML start tag, e.g. hreflang="en" -> "en"."""
    match = re.search(rf"""\b{name}\s*=\s*["']([^"']+)""", tag, re.IGNORECASE)
    return match.group(1) if match else None


def parse_sitemap(xml: str) -> tuple[list[str], list[SitemapEntry]]:
    """Parse a sitemap file: (child sitemap URLs, page entries).

    A sitemap index has only children; a regular sitemap ("urlset") has only entries.
    """
    children = [
        _clean_loc(m.group(1)) for b in _SITEMAP_BLOCK.findall(xml) if (m := _LOC.search(b))
    ]
    entries = []
    for block in _URL_BLOCK.findall(xml):
        loc = _LOC.search(block)
        if not loc:
            continue
        alternates = {}
        for tag in _LINK.findall(block):
            lang, href = _attr(tag, "hreflang"), _attr(tag, "href")
            if lang and href:
                alternates[lang.lower()] = html.unescape(href)
        entries.append(SitemapEntry(_clean_loc(loc.group(1)), alternates))
    return children, entries


def pick_language(entry: SitemapEntry, lang: str) -> str:
    """The entry's URL in the preferred language, if the sitemap lists one (hreflang)."""
    for code, href in entry.alternates.items():
        if code == lang or code.startswith(lang + "-"):  # "ka" also matches "ka-ge"
            return href
    return entry.url


# ===== Languages and duplicates =====
def url_lang(url: str) -> str | None:
    """Language of a URL from its first path segment or ?lang= ('/en/x' -> 'en'); None = default."""
    parts = urlsplit(url)
    first = parts.path.strip("/").split("/", 1)[0].lower()
    if first in _LANGS:
        return _LANGS[first]
    return _LANGS.get(dict(parse_qsl(parts.query)).get("lang", "").lower())


def dedupe_key(url: str) -> str:
    """Same product in another language -> same key.

    Uses the product id when the URL has one ("-p38837", "?product=4942"); otherwise the
    path without its language prefix.
    """
    parts = urlsplit(url)
    if m := _PRODUCT_ID.search(parts.path + ("?" + parts.query if parts.query else "")):
        return f"{host_of(url)}#id{m.group(1) or m.group(2)}"
    segments = parts.path.strip("/").split("/")
    if segments and segments[0].lower() in _LANGS:
        segments = segments[1:]
    query = urlencode(sorted((k, v) for k, v in parse_qsl(parts.query) if k.lower() != "lang"))
    return f"{host_of(url)}/{'/'.join(segments)}?{query}"


def prefer_language(urls: list[str], lang: str) -> list[str]:
    """Keep one language version per product.

    If the preferred language covers at least 30% of the URLs, the store is fully
    translated: keep only that language. Otherwise keep the default-language URLs.
    Remaining duplicates are removed with dedupe_key().
    """
    counts = Counter(url_lang(u) for u in urls)
    if urls and counts.get(lang, 0) >= 0.3 * len(urls):
        urls = [u for u in urls if url_lang(u) == lang]
    elif urls:
        # Most common of the "default" languages (no prefix, or Georgian).
        default = max(counts, key=lambda k: (k is None or k == "ka", counts[k]))
        urls = [u for u in urls if url_lang(u) == default]
    seen: set[str] = set()
    kept = []
    for url in urls:
        key = dedupe_key(url)
        if key not in seen:
            seen.add(key)
            kept.append(url)
    return kept


# ===== Filters =====
def make_excluder(store: StoreConfig) -> Callable[[str], bool]:
    """Return a function telling whether a URL should be skipped for this store.

    Skipped: filtered listing pages, out-of-scope sections (catalog/categories.py), and
    the store's own `exclude` regex from config/stores.yaml.
    """
    extra = re.compile(store.exclude, re.IGNORECASE) if store.exclude else None

    def excluded(url: str) -> bool:
        """True if `url` is a filtered listing, an out-of-scope section, or matches `exclude`."""
        if _FACET.search(urlsplit(url).path):
            return True
        return url_out_of_scope(url) or bool(extra and extra.search(url))

    return excluded


def _group_key(url: str) -> tuple[str, int]:
    """URL pattern used for sampling: (first path segment, depth), language prefix ignored.

    '/view/computers/7553' -> ('view', 3); top-level slugs '/some-product' -> ('*', 1).
    """
    segments = [s for s in urlsplit(url).path.strip("/").split("/") if s]
    if segments and segments[0].lower() in _LANGS:
        segments = segments[1:]
    return (segments[0] if len(segments) > 1 else "*", len(segments))


def sample_url_groups(
    urls: list[str],
    fetch_html: Callable[[str], str | None],
    is_product_page: IsProductPage,
    *,
    groups: int = 6,
    per_group: int = 3,
) -> list[str]:
    """Keep URL patterns whose sampled pages are product pages.

    For a sitemap that mixes products with categories and info pages: group URLs by
    pattern, fetch 3 URLs from each of the 6 biggest groups, and keep groups where at
    least half of the sampled pages are products. Costs at most 18 requests.
    """
    by_group: dict[tuple[str, int], list[str]] = defaultdict(list)
    for url in urls:
        by_group[_group_key(url)].append(url)
    kept: list[str] = []
    for _, members in sorted(by_group.items(), key=lambda kv: -len(kv[1]))[:groups]:
        if len(members) < 3:
            continue
        step = max(1, len(members) // per_group)  # spread the sample over the group
        sample = members[::step][:per_group]
        hits = sum(1 for u in sample if (page := fetch_html(u)) and is_product_page(u, page))
        if hits * 2 >= len(sample):
            kept.extend(members)
    return kept


# ===== Discovery =====
def discover(
    client: PoliteClient,
    store: StoreConfig,
    *,
    is_product_page: IsProductPage,
    max_urls: int | None = None,
    crawl_budget: int = 2000,
) -> Discovery:
    """Find the store's product URLs (steps in the module docstring).

    Args:
        client: the store's PoliteClient (rate limit, robots.txt).
        store: the store's config/stores.yaml entry.
        is_product_page: decides whether a fetched page is a product page.
        max_urls: stop reading sitemaps after about this many product URLs (None = all).
        crawl_budget: pages the crawl fallback may fetch.
    Side effects: network requests through `client`.
    """
    result = Discovery()
    excluded = make_excluder(store)

    def fetch_html(url: str, *, cached: bool = True) -> str | None:
        """Page text, or None if it can't be fetched (404, robots.txt, ...)."""
        try:
            return client.fetch(url, use_cache=cached).text
        except (requests.RequestException, RobotsDisallowed):
            return None

    def read_sitemaps(sitemap_urls: list[str]) -> tuple[list[str], bool]:
        """Read sitemaps, following indexes. Returns (urls, all came from product sitemaps)."""
        urls: list[str] = []
        product_only = any("product" in s.lower() for s in sitemap_urls)
        queue, seen = deque(sitemap_urls), set()
        while queue and result.sitemaps_read < MAX_SITEMAP_FILES:
            sitemap = queue.popleft()
            if sitemap in seen:
                continue
            seen.add(sitemap)
            text = fetch_html(sitemap, cached=False)  # always fresh: new products appear here
            if text is None:
                result.notes.append(f"could not read {sitemap}")
                continue
            result.sitemaps_read += 1
            children, entries = parse_sitemap(text)
            children = [c for c in children if not excluded(c)]
            product_children = [
                c for c in children if "product" in c.lower() and not NON_PRODUCT_SITEMAP.search(c)
            ]
            if product_children:
                product_only = True
                queue.extendleft(reversed(product_children))  # read them next, in order
            else:
                queue.extendleft(
                    reversed([c for c in children if not NON_PRODUCT_SITEMAP.search(c)])
                )
            urls.extend(pick_language(e, store.lang) for e in entries)
            # x2: language versions are removed later, so collect a bit more than needed.
            if max_urls and len(urls) >= max_urls * 2:
                result.notes.append(f"sitemap reading stopped at {len(urls)} URLs (limit)")
                break
        return urls, product_only

    # ----- Step 1: sitemaps -----
    if store.sitemap != "auto":
        listed = [store.sitemap] if isinstance(store.sitemap, str) else list(store.sitemap)
    else:
        listed = client.sitemaps_in_robots(store.base_url)
    urls, from_product_sitemaps = read_sitemaps(listed)
    if not urls:
        # robots.txt lists none, or they are broken (404, or the store's HTML app page
        # served for any URL). Try the usual locations.
        for path in DEFAULT_SITEMAPS:
            if store.base_url + path not in listed:
                urls, from_product_sitemaps = read_sitemaps([store.base_url + path])
                if urls:
                    break

    # ----- Step 4 (fallback): crawl from the home page -----
    if urls:
        result.method = "sitemap"
    else:
        result.method = "crawl"
        urls = crawl(client, store, is_product_page, budget=crawl_budget)
        from_product_sitemaps = True  # crawl() only returns pages that look like products

    # ----- Step 2: keep in-scope product URLs -----
    urls = [canonical_url(u) for u in dict.fromkeys(urls)]
    urls = [u for u in urls if host_of(u) == store.domain and not excluded(u)]
    if store.product_url_pattern:
        pattern = re.compile(store.product_url_pattern)
        urls = [u for u in urls if pattern.search(u)]
    elif not from_product_sitemaps:
        hinted = [u for u in urls if PRODUCT_URL_HINT.search(u)]
        # Trust the URL shapes only if they cover a real share (20%) of the sitemap;
        # otherwise a few "/shop/info" pages could pass for the whole catalog.
        if hinted and len(hinted) >= len(urls) // 5:
            urls = hinted
        else:
            urls = sample_url_groups(urls, fetch_html, is_product_page)
            result.notes.append("product URLs found by sampling URL patterns")

    # ----- Step 3: one language per product -----
    urls = prefer_language(urls, store.lang)

    allowed = [u for u in urls if client.allowed(u)]
    result.robots_blocked = bool(urls) and not allowed
    result.urls = allowed[:max_urls] if max_urls else allowed
    return result


def normalize_link(url: str) -> str:
    """Crawl form of a link: no fragment, and only pagination parameters kept."""
    parts = urlsplit(url)
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if k.lower() in _PAGE_PARAMS])
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", query, ""))


def crawl(
    client: PoliteClient, store: StoreConfig, is_product_page: IsProductPage, *, budget: int
) -> list[str]:
    """Breadth-first crawl of the store's own pages; returns the URLs that look like products.

    Starts at the home page plus `start_urls`. Links that look like product URLs go to the
    front of the queue, so even a small budget finds products quickly.
    Side effects: up to `budget` page requests.
    """
    excluded = make_excluder(store)
    start = [store.base_url + "/", *store.start_urls]
    queue, seen = deque(start), set(start)
    products: list[str] = []
    fetched = 0
    while queue and fetched < budget:
        url = queue.popleft()
        try:
            page = client.fetch(url)
        except (requests.RequestException, RobotsDisallowed):
            continue
        fetched += 1
        if is_product_page(page.url, page.text):
            products.append(page.url)
        for link in links(page.text, page.url):
            link = normalize_link(link)
            if link in seen or host_of(link) != store.domain:
                continue
            seen.add(link)
            if not _ASSET.search(urlsplit(link).path) and not excluded(link):
                (queue.appendleft if PRODUCT_URL_HINT.search(link) else queue.append)(link)
    log.info("[%s] crawled %d pages, %d look like products", store.domain, fetched, len(products))
    return products
