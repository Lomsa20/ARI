"""Store suggestions checked at once: a domain from the page is vetted and added by itself.

Before (until 2026-11-30) a suggestion only waited in the queue for the weekly
`higgs discover` job on the laptop, so on the hosted site nothing ever happened to it.
Now one background worker takes suggestions one at a time:

  1. public address: the domain must resolve, and only to public internet addresses
     (never 127.0.0.1, a private network or a cloud metadata address: the server
     fetches what a stranger typed);
  2. vetting: the discovery checks the weekly job uses (scrapers/onboarding.vet_store:
     robots.txt, no bot challenge, >= 40 product pages, JSON-LD, prices in GEL, mostly
     tech categories), fetching only that domain (allowed_hosts);
  3. passed: added to config/stores.yaml and a first FIRST_SCRAPE product pages read, so
     its products show up in search within minutes; the nightly scrape reads the rest.

The page asks /api/suggest-store/{domain} every few seconds and shows the result as a
pop-up ("checking", "added: N products", "not added: <reason>").

Hosted on Render the disk is reset on every deploy, so a store added there lasts until
the next one; on the laptop it is permanent.

Pipeline position: user interface -> [suggest] -> scrape -> catalog.
"""

from __future__ import annotations

import ipaddress
import logging
import queue
import socket
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from higgs_agent.catalog import db
from higgs_agent.config import STORES_FILE
from higgs_agent.scrapers.http import PoliteClient
from higgs_agent.scrapers.onboarding import Vetting, load_settings, onboard, vet_store
from higgs_agent.scrapers.pipeline import run_stores

log = logging.getLogger(__name__)

FIRST_SCRAPE = 200  # product pages read right after adding (~4 min at 1 request/s)


def public_address(domain: str, resolve: Callable[..., list] = socket.getaddrinfo) -> bool:
    """Whether every address the domain resolves to is a public internet address.
    Refuses loopback, private, link-local (cloud metadata) and reserved addresses, and
    domains that don't resolve. Side effect: one DNS lookup."""
    try:
        infos = resolve(domain, 443, proto=socket.IPPROTO_TCP)
    except OSError:  # no such domain
        return False
    addresses = {info[4][0] for info in infos}
    return bool(addresses) and all(ipaddress.ip_address(a).is_global for a in addresses)


def check(domain: str) -> Vetting:
    """Steps 1-2 for one domain: the public-address rule, then the discovery vetting
    with a client that may fetch only this domain. Side effect: ~42 requests."""
    if not public_address(domain):
        return Vetting(False, "the address doesn't lead to a public website")
    client = PoliteClient(
        max_retries=1, allowed_hosts=lambda host: db.host_approved(host, {domain})
    )
    return vet_store(domain, load_settings(), client)


class SuggestionWorker:
    """One background thread that checks queued suggestions one at a time (so a burst of
    suggestions can't make the server fetch from many sites at once)."""

    def __init__(
        self,
        connect: Callable[[], Any] = db.connect,
        *,
        vet: Callable[[str], Vetting] | None = None,
        scraper: Callable[..., Any] | None = None,
        config_path: Path = STORES_FILE,
    ) -> None:
        """connect: opens the catalog; vet and scraper: steps 2 and 3; config_path: the
        store list a passed store is added to (tests pass fakes and a temporary file)."""
        self.connect = connect
        # Looked up when used (not bound here), so tests can replace check / run_stores
        # for every app at once (tests/conftest.py: no network).
        self.vet = vet or (lambda domain: check(domain))
        self.scraper = scraper or (lambda *a, **k: run_stores(*a, **k))
        self.config_path = config_path
        self.jobs: queue.Queue[str] = queue.Queue()
        self.checking: set[str] = set()  # domains in the queue or being checked now
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def submit(self, domain: str) -> None:
        """Queue a domain for checking; starts the worker thread the first time."""
        with self._lock:
            if domain in self.checking:
                return
            self.checking.add(domain)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, daemon=True)
                self._thread.start()
        self.jobs.put(domain)

    def _run(self) -> None:
        """Take domains from the queue until it stays empty for a minute."""
        while True:
            try:
                domain = self.jobs.get(timeout=60)
            except queue.Empty:
                with self._lock:  # nothing waiting: the thread ends (restarted by submit)
                    if self.jobs.empty():
                        self._thread = None
                        return
                continue
            try:
                self.process(domain)
            except Exception:
                log.exception("suggestion %s: check failed", domain)
                db.update_candidate(self.connect(), domain, "failed", "the check didn't finish")
            finally:
                with self._lock:
                    self.checking.discard(domain)

    def process(self, domain: str) -> str:
        """Check one domain and act on the result; returns its new status ("added" or
        "failed"). Side effects: requests to the domain; stores.yaml, the queue and the
        catalog when it passes."""
        result = self.vet(domain)
        conn = self.connect()
        if not result.passed:
            db.update_candidate(conn, domain, "failed", result.reason)
            log.info("suggestion %s not added: %s", domain, result.reason)
            return "failed"
        # Added like the weekly job would (onboard), with a first, limited scrape.
        onboard(conn, domain, result.reason, config_path=self.config_path,
                scraper=lambda stores, **_: self.scraper(stores, llm=None, limit=FIRST_SCRAPE))  # fmt: skip
        db.reset_approved_cache()  # its pages may be fetched (live prices) from now on
        log.info("suggestion %s added", domain)
        return "added"


def plain_reason(reason: str | None) -> str | None:
    """The vetting reason in shoppers' words: the counts in brackets dropped ("[40 pages:
    JSON-LD 0/40, …]") and "JSON-LD" said plainly."""
    if not reason:
        return reason
    reason = reason.split(" [")[0]
    return reason.replace("product JSON-LD", "product data we can read").replace(
        "JSON-LD", "product data"
    )


def status(conn: Any, domain: str, worker: SuggestionWorker) -> dict[str, Any]:
    """A suggestion's state for the page: checking (queued or running), added (with its
    product count), failed (with the reason), or unknown."""
    if domain in worker.checking:
        return {"status": "checking", "domain": domain}
    row = conn.execute(
        "SELECT status, reason FROM store_candidates WHERE domain = ?", (domain,)
    ).fetchone()
    if row is None:
        return {"status": "unknown", "domain": domain}
    if row[0] == "added":
        count = conn.execute("SELECT COUNT(*) FROM products WHERE store = ?", (domain,)).fetchone()
        return {"status": "added", "domain": domain, "products": count[0]}
    if row[0] == "failed":
        return {"status": "failed", "domain": domain, "reason": plain_reason(row[1])}
    return {"status": "checking" if row[0] == "queued" else row[0], "domain": domain}
