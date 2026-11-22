"""Store discovery, vetting and onboarding: the catalog grows on its own, carefully.

  1. Discovery (discover_candidates): web-search results (ddgs, the queries in
     config/discovery.yaml with " site:.ge") give .ge domains; the web page's "Know a
     store we're missing?" box adds more. New domains wait in the store_candidates queue
     with where they came from. Stores we already know and denylisted domains are skipped.
  2. Vetting (vet_store): each candidate must pass EVERY check, using the scraper's own
     code so a store is judged exactly as it would later be scraped:
       - robots.txt allows us, the home page answers without a bot challenge
         (pipeline.check_access; we never bypass protection);
       - at least min_product_urls product URLs (discover.discover);
       - on a sample of product pages: usable JSON-LD on min_jsonld_share of them, GEL
         prices on min_gel_share of the priced ones, tech categories (keyword rules) on
         min_in_scope_share, and at most max_fetch_error_share failed fetches.
  3. Onboarding (onboard): a passing store is appended to config/stores.yaml and fully
     scraped, at once with `approval: auto` (default), or after `higgs stores approve
     <domain>` with `approval: manual`. A failing one is recorded with the reason.
Every decision is logged in docs/stores.md under "Store discovery log".

Pipeline position: [scrape] (before the store's first run) -> catalog -> search -> agent.
Run weekly by deploy/weekly-discover.sh (see README, "Scheduled jobs").
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import requests
import yaml
from pydantic import BaseModel, Field

from higgs_agent.catalog import db
from higgs_agent.catalog.categories import OUT_OF_SCOPE_CATEGORY, map_category
from higgs_agent.config import RAW_DIR, ROOT, STORES_FILE, STORES_REPORT, StoreConfig, load_stores
from higgs_agent.reports import replace_generated
from higgs_agent.scrapers.discover import discover
from higgs_agent.scrapers.http import BlockedError, PoliteClient, RobotsDisallowed, UnreachableError
from higgs_agent.scrapers.jsonld import extract_jsonld, looks_like_product_page
from higgs_agent.scrapers.pipeline import check_access, run_stores

log = logging.getLogger(__name__)

DISCOVERY_FILE = ROOT / "config" / "discovery.yaml"
SEARCH_TIMEOUT_S = 20  # per web-search query; ddgs engines that hang are given up on


# ===== Settings (config/discovery.yaml) =====
class Checks(BaseModel):
    """Vetting thresholds; the comments in config/discovery.yaml explain each one."""

    sample_pages: int = Field(40, description="Product pages fetched for the checks")
    min_product_urls: int = Field(40, description="Fewer product URLs: not a store")
    min_jsonld_share: float = Field(0.8, description="Pages with usable JSON-LD")
    min_gel_share: float = Field(0.9, description="Priced products with a GEL price")
    min_in_scope_share: float = Field(0.7, description="Products in a tech category")
    max_fetch_error_share: float = Field(0.2, description="Pages that failed to load")


class DiscoverySettings(BaseModel):
    """The whole config/discovery.yaml file."""

    approval: Literal["auto", "manual"] = Field("auto", description="Add at once, or wait")
    queries: list[str] = Field(default_factory=list, description="Web-search queries")
    checks: Checks = Field(default_factory=Checks, description="Vetting thresholds")
    denylist: list[str] = Field(default_factory=list, description="Domains never queued")


def load_settings(path: Path = DISCOVERY_FILE) -> DiscoverySettings:
    """Read config/discovery.yaml (pydantic validates it: a typo in `approval` fails)."""
    return DiscoverySettings(**(yaml.safe_load(path.read_text(encoding="utf-8")) or {}))


# ===== 1. Discovery =====
@dataclass
class DiscoveryRun:
    """What one discovery pass found."""

    queued: list[str] = field(default_factory=list)  # new candidates
    failed_queries: list[str] = field(default_factory=list)  # searches that gave nothing


def domain_of(url: str) -> str:
    """'https://www.Shop.ge/x?y' -> 'shop.ge' (lowercase, without 'www.')."""
    return urlsplit(url).netloc.lower().split(":")[0].removeprefix("www.")


def is_denied(domain: str, denylist: list[str]) -> bool:
    """True if the domain or one of its parent domains is on the denylist."""
    return any(domain == d or domain.endswith("." + d) for d in denylist)


def _default_search(query: str, timeout: float) -> list[dict[str, Any]]:
    """The same ddgs search the web fallback uses (imported here: ddgs is optional)."""
    from higgs_agent.search.web import _default_search as ddgs_search

    return ddgs_search(query, timeout)


def discover_candidates(
    conn: sqlite3.Connection,
    settings: DiscoverySettings,
    *,
    search: Callable[[str, float], list[dict[str, Any]]] = _default_search,
    stores: list[StoreConfig] | None = None,
) -> DiscoveryRun:
    """Run every query and queue the new .ge domains in the results.

    stores: the known store list (default config/stores.yaml; tests pass their own).
    Side effects: web searches, inserts into store_candidates.
    """
    known = {s.domain for s in (load_stores() if stores is None else stores)}
    known |= {c.domain for c in db.load_candidates(conn)}
    run = DiscoveryRun()
    for query in settings.queries:
        try:
            results = search(f"{query} site:.ge", SEARCH_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001 - ddgs often fails (see CLAUDE.md); try the next query
            log.warning("discovery search failed for %r: %s", query, e)
            run.failed_queries.append(query)
            continue
        for result in results:
            domain = domain_of(result.get("href", ""))
            if (
                not domain.endswith(".ge")
                or domain in known
                or is_denied(domain, settings.denylist)
            ):
                continue
            db.add_candidate(conn, domain, f"ddgs: {query}")
            known.add(domain)
            run.queued.append(domain)
    return run


# ===== 2. Vetting =====
@dataclass
class Vetting:
    """The outcome of vetting one candidate."""

    passed: bool
    reason: str  # every failed check, or the numbers behind a pass


def vet_store(
    domain: str, settings: DiscoverySettings, client: PoliteClient | None = None
) -> Vetting:
    """Run every check on a candidate store (module docstring, step 2).

    Writes nothing to the catalog: the sample only decides. client: the HTTP client
    (tests pass a fake). Side effects: ~2 + sample_pages requests at the polite rate.
    """
    checks = settings.checks
    store = StoreConfig(domain=domain)
    client = client or PoliteClient(cache_dir=RAW_DIR)

    # ----- Access and product URLs -----
    try:
        check_access(client, store)  # robots.txt for the whole site, bot challenge, 401/403
        found = discover(
            client, store, is_product_page=looks_like_product_page,
            max_urls=checks.sample_pages * 20,  # enough to spread the sample over the store
        )  # fmt: skip
    except BlockedError as e:
        return Vetting(False, f"blocked: {e}")
    except UnreachableError as e:
        return Vetting(False, f"unreachable: {e}")
    except requests.RequestException as e:
        return Vetting(False, f"no response: {str(e)[:150]}")
    if found.robots_blocked:
        return Vetting(False, "robots.txt disallows the product pages")
    if len(found.urls) < checks.min_product_urls:
        return Vetting(
            False, f"only {len(found.urls)} product URLs found (needs {checks.min_product_urls})"
        )

    # ----- The sample, spread over the whole URL list -----
    step = max(1, len(found.urls) // checks.sample_pages)
    sample = found.urls[::step][: checks.sample_pages]
    errors = usable = priced = gel = tech = 0
    for url in sample:
        try:
            page = client.fetch(url)
        except BlockedError:
            return Vetting(False, "bot challenge on product pages")
        except (requests.RequestException, RobotsDisallowed, UnreachableError):
            errors += 1
            continue
        draft = extract_jsonld(page.text, page.url)
        if draft is None:
            continue
        usable += 1
        if draft.price is not None:
            priced += 1
            # Conservative: a missing currency doesn't count as GEL.
            gel += (draft.currency or "").upper() in ("GEL", "₾")
        category = (map_category(draft.breadcrumbs, name=draft.name, url=page.url) or ("other",))[0]
        tech += category not in ("other", OUT_OF_SCOPE_CATEGORY)

    # ----- Thresholds: every failed one is reported, not just the first -----
    n = len(sample)
    numbers = (
        f"{n} pages: JSON-LD {usable}/{n}, GEL {gel}/{priced}, tech {tech}/{usable}, "
        f"errors {errors}/{n}"
    )
    failures = []
    if errors > checks.max_fetch_error_share * n:
        failures.append(f"too many fetch errors ({errors}/{n})")
    if usable < checks.min_jsonld_share * n:
        failures.append(f"too few pages with product JSON-LD ({usable}/{n})")
    if priced and gel < checks.min_gel_share * priced:
        failures.append(f"too few GEL prices ({gel}/{priced})")
    if usable and tech < checks.min_in_scope_share * usable:
        failures.append(f"mostly not tech products ({tech}/{usable} in tech categories)")
    if failures:
        return Vetting(False, "; ".join(failures) + f" [{numbers}]")
    return Vetting(True, f"all checks passed [{numbers}]")


# ===== 3. Onboarding =====
ADDED_MARKER = "  # --- Added by store discovery (`higgs discover`); see docs/stores.md ---"


def add_to_config(domain: str, note: str, path: Path = STORES_FILE) -> StoreConfig:
    """Append a store to config/stores.yaml, keeping every existing line and comment.

    New stores go under ADDED_MARKER at the end of the `stores:` list. The file is read
    back to check it still parses; on any error the old text is restored. Returns the
    new store's config. Side effect: writes the file.
    """
    old = path.read_text(encoding="utf-8")
    text = old.rstrip("\n") + "\n"
    if ADDED_MARKER not in text:
        text += "\n" + ADDED_MARKER + "\n"
    note = re.sub(r"[#\n]", " ", note)[:150]  # a "#" or newline would break the comment
    text += f"  - domain: {domain} # {note}\n"
    path.write_text(text, encoding="utf-8")
    try:
        return next(s for s in load_stores(path) if s.domain == domain)
    except Exception:
        path.write_text(old, encoding="utf-8")  # never leave a broken store list behind
        raise


def onboard(
    conn: sqlite3.Connection,
    domain: str,
    reason: str,
    *,
    scrape: bool = True,
    scraper: Callable[..., Any] = run_stores,
    config_path: Path = STORES_FILE,
) -> None:
    """Add a vetted store to config/stores.yaml and (by default) scrape it fully.

    scrape=False leaves the first full scrape to the nightly job. Side effects: writes
    config/stores.yaml, the queue, and (when scraping) the catalog and docs/stores.md.
    """
    today = datetime.now(UTC).date().isoformat()
    store = add_to_config(domain, f"added by higgs discover {today}", config_path)
    db.update_candidate(conn, domain, "added", reason)
    log.info("[%s] added to %s", domain, config_path.name)
    if scrape:
        scraper([store], llm=None)  # --no-llm: the Anthropic key isn't confirmed yet


@dataclass
class Decision:
    """What happened to one candidate in this run."""

    domain: str
    status: str  # added | passed (waiting for approval) | failed
    reason: str


def process_queue(
    conn: sqlite3.Connection,
    settings: DiscoverySettings,
    *,
    vet: Callable[[str, DiscoverySettings], Vetting] = vet_store,
    scrape: bool = True,
    scraper: Callable[..., Any] = run_stores,
    config_path: Path = STORES_FILE,
    log_path: Path = STORES_REPORT,
) -> list[Decision]:
    """Vet every queued candidate and act on the result (module docstring, steps 2-3).

    Side effects: network requests, config/stores.yaml, the queue, docs/stores.md.
    """
    decisions = []
    for candidate in db.load_candidates(conn, "queued"):
        result = vet(candidate.domain, settings)
        if not result.passed:
            db.update_candidate(conn, candidate.domain, "failed", result.reason)
            decisions.append(Decision(candidate.domain, "failed", result.reason))
        elif settings.approval == "auto":
            onboard(
                conn, candidate.domain, result.reason,
                scrape=scrape, scraper=scraper, config_path=config_path,
            )  # fmt: skip
            decisions.append(Decision(candidate.domain, "added", result.reason))
        else:
            reason = f"{result.reason}; waiting for `higgs stores approve {candidate.domain}`"
            db.update_candidate(conn, candidate.domain, "passed", reason)
            decisions.append(Decision(candidate.domain, "passed", reason))
    write_discovery_log(conn, log_path)
    return decisions


def approve(
    conn: sqlite3.Connection,
    domain: str,
    *,
    scrape: bool = True,
    scraper: Callable[..., Any] = run_stores,
    config_path: Path = STORES_FILE,
    log_path: Path = STORES_REPORT,
) -> str:
    """`higgs stores approve <domain>`: onboard a candidate that passed vetting.

    Only candidates with status "passed" can be approved: a failed one has a recorded
    reason, and adding it anyway is a manual edit of config/stores.yaml. Returns a
    message for the user.
    """
    candidate = next((c for c in db.load_candidates(conn) if c.domain == domain), None)
    if candidate is None:
        return f"{domain} is not in the discovery queue"
    if candidate.status != "passed":
        return f"{domain} can't be approved: its status is {candidate.status} ({candidate.reason})"
    reason = (candidate.reason or "").split("; waiting for")[0] + "; approved by hand"
    onboard(conn, domain, reason, scrape=scrape, scraper=scraper, config_path=config_path)
    write_discovery_log(conn, log_path)
    return f"{domain} added to {config_path.name}" + (" and scraped" if scrape else "")


# ===== The decision log in docs/stores.md =====
LOG_START = "<!-- discovery-log:start (generated by `higgs discover`; do not edit by hand) -->"
LOG_END = "<!-- discovery-log:end -->"


def discovery_log(conn: sqlite3.Connection) -> str:
    """Markdown table of every candidate and what was decided, oldest first."""
    rows = [
        "## Store discovery log",
        "",
        (
            "Every domain `higgs discover` or the web page's suggestion box has queued, and "
            "what vetting decided (thresholds in config/discovery.yaml)."
        ),
        "",
        "| Domain | Found via | Status | Reason | Found (UTC) | Checked (UTC) |",
        "|---|---|---|---|---|---|",
    ]
    for c in db.load_candidates(conn):
        cells = [
            c.domain,
            c.source,
            c.status,
            c.reason or "",
            c.found_at[:16],
            (c.checked_at or "")[:16],
        ]
        rows.append("| " + " | ".join(x.replace("|", "/").replace("\n", " ") for x in cells) + " |")
    return "\n".join(rows)


def write_discovery_log(conn: sqlite3.Connection, path: Path = STORES_REPORT) -> None:
    """Regenerate the log section of docs/stores.md (the rest of the file is kept)."""
    replace_generated(path, LOG_START, LOG_END, discovery_log(conn), "Stores")
