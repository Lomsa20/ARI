"""Polite HTTP client used for every request to a store.

What "polite" means here:
  - robots.txt is obeyed, including Google-style wildcards ("Disallow: /*?"), via protego;
  - at most one request per `delay` seconds per store (a larger robots.txt Crawl-delay wins);
  - up to 3 retries with exponential backoff on 429, 5xx and timeouts;
  - an identifying User-Agent (config.user_agent()).

Failures are sorted into what they mean for the store:
  BlockedError      bot protection (Cloudflare "Just a moment...", captchas): the store is
                    marked blocked and skipped from then on. Never retried, never bypassed.
  UnreachableError  TLS, DNS or connection failure: marked unreachable, retried next run.
  RobotsDisallowed  robots.txt forbids this one URL: the page is skipped.
  HostNotAllowed    (only with `allowed_hosts`) the URL, or a redirect, leaves the
                    approved stores: nothing is fetched there. A requests error, so every
                    caller that skips a failed page skips this one too.
  requests errors   anything else (404, a timeout on one page): the page is skipped.

During development, fetched pages are cached gzipped in data/raw/<domain>/ so parsers can
be re-run without downloading again.

Pipeline position: [scrape] -> catalog -> search -> agent. Used by discover.py and pipeline.py.
"""

from __future__ import annotations

import gzip
import hashlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
from protego import Protego

from higgs_agent.config import MAX_RETRIES, REQUEST_DELAY_S, REQUEST_TIMEOUT_S, user_agent

log = logging.getLogger(__name__)


class BlockedError(RuntimeError):
    """The store answered with a bot challenge or captcha."""


class UnreachableError(RuntimeError):
    """The store can't be reached: TLS certificate, DNS or connection failure."""


class RobotsDisallowed(Exception):
    """robots.txt doesn't allow this URL for our User-Agent."""


class HostNotAllowed(requests.RequestException):
    """The URL (or a redirect) points outside the hosts this client may fetch."""


MAX_REDIRECTS = 5  # with allowed_hosts, redirects are followed by hand, each one checked


@dataclass
class Page:
    """A downloaded page."""

    url: str  # final URL, after redirects
    text: str


# Text that appears on bot-challenge pages (checked only on 401/403/429/503 responses).
# Normal Cloudflare-served pages also load "/cdn-cgi/challenge-platform/..." scripts, so
# the generic word "challenge" alone would give false alarms.
_CHALLENGE_MARKERS = (
    "<title>just a moment...</title>",
    "attention required! | cloudflare",
    "cf-browser-verification",
    "cf_chl_opt",
    "ddos-guard",
    "checking your browser",
    "sucuri website firewall",
    "_incapsula_resource",
    "captcha-delivery.com",
    "px-captcha",
)


def host_of(url: str) -> str:
    """Host without 'www.': 'https://www.ee.ge/x' -> 'ee.ge'."""
    return urlsplit(url).netloc.lower().removeprefix("www.")


def is_challenge(status: int, headers: dict[str, str], body: str) -> bool:
    """True if a response is a bot challenge rather than real content."""
    # Cloudflare marks challenge responses with this header.
    if headers.get("cf-mitigated", "").lower() == "challenge":
        return True
    if status in (401, 403, 429, 503):
        head = body[:20000].lower()  # the markers sit near the top of the page
        return any(marker in head for marker in _CHALLENGE_MARKERS)
    return False


def decode_body(resp: requests.Response) -> str:
    """Response body as text, handling gzipped sitemaps and missing charsets.

    requests assumes ISO-8859-1 for text/html without a charset in the header, which turns
    Georgian UTF-8 text into garbage, so without an explicit charset we decode as UTF-8.
    """
    content = resp.content
    if content[:2] == b"\x1f\x8b":  # gzip magic bytes: a .xml.gz sitemap
        content = gzip.decompress(content)
        return content.decode("utf-8", errors="replace")
    if "charset=" in resp.headers.get("content-type", "").lower():
        return resp.text
    return content.decode("utf-8", errors="replace")


class PoliteClient:
    """HTTP client for one scraping run. Create one per store (it remembers rate limits)."""

    def __init__(
        self,
        *,
        delay_s: float = REQUEST_DELAY_S,
        cache_dir: Path | None = None,
        timeout: float = REQUEST_TIMEOUT_S,
        max_retries: int = MAX_RETRIES,
        session: requests.Session | None = None,
        cache_max_age_s: float | None = None,
        allowed_hosts: Callable[[str], bool] | None = None,
    ) -> None:
        """Args:
        delay_s: minimum seconds between requests to the same host.
        cache_dir: where to cache pages (data/raw); None disables the cache.
        cache_max_age_s: a cached page older than this is fetched again (Scout: 6 hours);
            None = cached pages never expire (the scraper's development cache).
        timeout: seconds before a request gives up.
        max_retries: attempts for 429/5xx/timeouts/connection errors.
        session: an existing requests.Session (tests pass a fake one).
        allowed_hosts: when given, only hosts it accepts are fetched (the public site:
            approved stores only), and redirects are followed one at a time, the host
            checked again after each one (requests would follow them anywhere).
        """
        self.delay_s = delay_s
        self.cache_dir = cache_dir
        self.timeout = timeout
        self.max_retries = max_retries
        self.cache_max_age_s = cache_max_age_s
        self.allowed_hosts = allowed_hosts
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": user_agent(), "Accept-Language": "en,ka;q=0.8"})
        self._next_request_at: dict[str, float] = {}  # host -> earliest time for the next request
        self._robots: dict[str, Protego | None] = {}  # host -> parsed robots.txt (None = no rules)

    # ===== robots.txt =====
    def robots(self, url: str) -> Protego | None:
        """Parsed robots.txt of the URL's host, fetched once per host.

        Side effect: one request to /robots.txt the first time a host is seen.
        Returns None when the site has no robots.txt (4xx): everything is allowed.
        """
        host = host_of(url)
        if host not in self._robots:
            parts = urlsplit(url)
            resp = self._get(f"{parts.scheme}://{parts.netloc}/robots.txt")
            if resp.status_code == 200:
                self._robots[host] = Protego.parse(decode_body(resp))
            elif resp.status_code >= 500:
                # RFC 9309: if robots.txt itself errors, assume everything is disallowed.
                self._robots[host] = Protego.parse("User-agent: *\nDisallow: /")
            else:
                self._robots[host] = None
        return self._robots[host]

    def allowed(self, url: str) -> bool:
        """True if robots.txt lets our User-Agent fetch this URL."""
        rules = self.robots(url)
        return rules is None or rules.can_fetch(url, user_agent())

    def sitemaps_in_robots(self, url: str) -> list[str]:
        """Sitemap URLs listed in the host's robots.txt ("Sitemap: ..." lines)."""
        rules = self.robots(url)
        return list(rules.sitemaps) if rules else []

    def _delay_for(self, url: str) -> float:
        """Seconds to wait between requests to this host: our delay or Crawl-delay, whichever is larger."""
        rules = self._robots.get(host_of(url))
        crawl_delay = rules.crawl_delay(user_agent()) if rules else None
        if crawl_delay:
            return max(self.delay_s, min(float(crawl_delay), 30.0))  # cap absurd Crawl-delays
        return self.delay_s

    # ===== Requests =====
    def _wait_turn(self, url: str) -> None:
        """Sleep until this host may receive another request (the per-store rate limit)."""
        host = host_of(url)
        wait = self._next_request_at.get(host, 0.0) - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._next_request_at[host] = time.monotonic() + self._delay_for(url)

    def _request(self, url: str) -> requests.Response:
        """One rate-limited GET with retries. Raises BlockedError / UnreachableError (see module doc)."""
        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            self._wait_turn(url)
            try:
                if self.allowed_hosts is None:
                    resp = self.session.get(url, timeout=self.timeout)
                else:  # redirects are followed by _get, which checks each host
                    resp = self.session.get(url, timeout=self.timeout, allow_redirects=False)
            except requests.exceptions.SSLError as e:
                # A broken TLS certificate won't fix itself between retries.
                raise UnreachableError(f"TLS error: {_short(e)}") from e
            except requests.exceptions.ConnectionError as e:
                if _is_dns_failure(e):  # the domain doesn't resolve: retrying is pointless
                    raise UnreachableError(f"DNS failure: {_short(e)}") from e
                last_error = e  # refused/reset/connect timeout: maybe temporary, retry
            except requests.exceptions.Timeout as e:
                last_error = e  # the server is slow: retry
            else:
                body = decode_body(resp) if resp.status_code in (401, 403, 429, 503) else ""
                if is_challenge(resp.status_code, resp.headers, body):
                    raise BlockedError(f"bot challenge (HTTP {resp.status_code})")
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                    # Honour Retry-After when the server sends one, else back off 2, 4, 8 s.
                    retry_after = resp.headers.get("retry-after", "")
                    time.sleep(min(float(retry_after) if retry_after.isdigit() else 2**attempt, 60))
                    continue
                return resp
            time.sleep(2**attempt)  # exponential backoff before the next attempt
        # Every attempt failed with a connection problem or timeout.
        if isinstance(last_error, requests.exceptions.ConnectionError):
            raise UnreachableError(f"connection failed: {_short(last_error)}") from last_error
        assert last_error is not None
        raise last_error

    def _check_host(self, url: str) -> None:
        """Raise HostNotAllowed when allowed_hosts is set and rejects the URL's host."""
        if self.allowed_hosts is not None and not self.allowed_hosts(urlsplit(url).hostname or ""):
            raise HostNotAllowed(f"not an approved store: {host_of(url)}")

    def _get(self, url: str, *, robots: bool = False) -> requests.Response:
        """_request(), with redirects checked when allowed_hosts is set: each redirect
        target must be an approved host (and, with robots=True, allowed by its
        robots.txt) before it is requested. At most MAX_REDIRECTS hops."""
        self._check_host(url)
        if self.allowed_hosts is None:
            return self._request(url)  # requests follows redirects itself
        for _hop in range(MAX_REDIRECTS + 1):
            resp = self._request(url)
            if not resp.is_redirect:  # a 3xx with a Location header
                resp.url = url  # where the page really came from (Page.url)
                return resp
            url = urljoin(url, resp.headers["location"])  # a relative Location is allowed
            self._check_host(url)  # the new host is checked before anything is sent to it
            if robots and not self.allowed(url):
                raise RobotsDisallowed(url)
        raise requests.TooManyRedirects(f"more than {MAX_REDIRECTS} redirects")

    def fetch(self, url: str, *, use_cache: bool = True) -> Page:
        """Download a page (or read it from the cache).

        Raises RobotsDisallowed if robots.txt forbids the URL, HostNotAllowed for a host
        (or redirect) outside allowed_hosts, requests.HTTPError for a 4xx/5xx answer,
        plus the errors of _request(). Side effect: writes the cache.
        """
        self._check_host(url)  # before the cache and robots.txt: nothing leaves for it
        if use_cache and (cached := self._read_cache(url)):
            return cached
        if not self.allowed(url):
            raise RobotsDisallowed(url)
        resp = self._get(url, robots=True)
        resp.raise_for_status()
        page = Page(url=resp.url, text=decode_body(resp))
        self._write_cache(url, page)
        return page

    # ===== Page cache (development) =====
    def _cache_path(self, url: str) -> Path | None:
        """Cache file for a URL: data/raw/<host>/<sha1 of the URL>.html.gz; None if caching is off."""
        if self.cache_dir is None:
            return None
        name = hashlib.sha1(url.encode("utf-8")).hexdigest() + ".html.gz"
        return self.cache_dir / host_of(url) / name

    def _read_cache(self, url: str) -> Page | None:
        """Cached page, stored as gzip of 'final-url\\nhtml'; None if not cached."""
        path = self._cache_path(url)
        if path is None or not path.exists():
            return None
        # Too old: fetch it again (the file's modification time is when it was cached).
        if (
            self.cache_max_age_s is not None
            and time.time() - path.stat().st_mtime > self.cache_max_age_s
        ):
            return None
        final_url, _, text = gzip.decompress(path.read_bytes()).decode("utf-8").partition("\n")
        return Page(url=final_url, text=text)

    def _write_cache(self, url: str, page: Page) -> None:
        """Store a page in the cache (no-op when caching is off). Side effect: writes a file."""
        # gzip because product pages are 100 KB-1 MB of HTML each; it shrinks them about 10x.
        path = self._cache_path(url)
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(gzip.compress(f"{page.url}\n{page.text}".encode()))


def _is_dns_failure(error: Exception) -> bool:
    """True if a ConnectionError was caused by a domain that doesn't resolve."""
    text = str(error).lower()
    return any(
        hint in text
        for hint in (
            "nameresolutionerror",
            "failed to resolve",
            "name or service not known",
            "nodename nor servname",
            "temporary failure in name resolution",
        )
    )


def _short(error: Exception) -> str:
    """First 150 characters of an error message, for notes in docs/stores.md."""
    return str(error)[:150]
