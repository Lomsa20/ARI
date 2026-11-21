"""Command-line interface: `higgs <command>`.

Commands so far (more arrive with later milestones):
  scrape   run the scraping pipeline for all enabled stores, or the ones given with --store
  stores   print the per-store status table (same table as docs/stores.md)
  fixture  save a product page as a regression-test fixture (development helper)

Built with typer: each function below is a command, and its parameters become options.
Pipeline position: the user-facing entry point to every stage.
"""

from __future__ import annotations

import gzip
import logging
from typing import Annotated

import typer

from higgs_agent.catalog import db
from higgs_agent.config import (
    LLM_PAGES_PER_STORE,
    LOG_DIR,
    RAW_DIR,
    ROOT,
    make_chat_model,
    select_stores,
)
from higgs_agent.scrapers.http import PoliteClient, host_of
from higgs_agent.scrapers.jsonld import extract_jsonld
from higgs_agent.scrapers.pipeline import run_stores, status_table

app = typer.Typer(
    no_args_is_help=True, add_completion=False, help="Georgian tech-store shopping agent"
)
FIXTURES_DIR = ROOT / "tests" / "fixtures"


def _setup_logging(verbose: bool) -> None:
    """Log to the console and to data/logs/higgs.log (the file keeps every run's details)."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(), logging.FileHandler(LOG_DIR / "higgs.log")],
    )
    # Libraries log every HTTP request at INFO; keep only their warnings.
    for noisy in ("urllib3", "httpx", "httpcore", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


@app.command()
def scrape(
    store: Annotated[
        list[str] | None, typer.Option("--store", help="Store domain; repeat for several")
    ] = None,
    limit: Annotated[
        int | None, typer.Option(help="Only this many product pages per store (testing)")
    ] = None,
    llm: Annotated[
        bool, typer.Option("--llm/--no-llm", help="Use the LLM fallback and classifier")
    ] = True,
    llm_budget: Annotated[
        int, typer.Option(help="Max LLM extraction calls per store per run")
    ] = LLM_PAGES_PER_STORE,
    fresh: Annotated[bool, typer.Option(help="Ignore cached pages in data/raw")] = False,
    recheck: Annotated[bool, typer.Option(help="Also retry stores recorded as blocked")] = False,
    workers: Annotated[int, typer.Option(help="Stores scraped in parallel")] = 1,
    verbose: bool = False,
) -> None:
    """Run the scraping pipeline and update docs/stores.md."""
    _setup_logging(verbose)
    stores = select_stores(store)
    model = None
    if llm:
        try:
            model = make_chat_model()  # builds the client only; no request is sent yet
        except Exception as e:  # noqa: BLE001 - e.g. missing API key: scrape without LLM
            typer.echo(f"LLM unavailable ({e}); continuing without the LLM fallback")
    results = run_stores(
        stores,
        workers=workers,
        llm=model,
        limit=limit,
        llm_budget=llm_budget,
        use_cache=not fresh,
        recheck=recheck,
    )
    for r in results:
        coverage = "-" if r.jsonld_coverage is None else f"{r.jsonld_coverage:.0%}"
        typer.echo(
            f"{r.domain:18} {r.status:15} products={r.product_count:<6} JSON-LD={coverage:<5} {r.notes}"
        )
    typer.echo("docs/stores.md updated")


@app.command()
def stores() -> None:
    """Print the per-store status table."""
    typer.echo(status_table(db.connect()))


@app.command()
def fixture(url: str) -> None:
    """Save a product page under tests/fixtures/<domain>/ as an extraction regression test."""
    domain = host_of(url)
    store = select_stores([domain])[0]
    page = PoliteClient(delay_s=store.delay, cache_dir=RAW_DIR).fetch(url)
    draft = extract_jsonld(page.text, page.url)
    if draft is None:
        raise typer.Exit(f"no usable JSON-LD product at {url}; not saved")
    folder = FIXTURES_DIR / store.domain
    folder.mkdir(parents=True, exist_ok=True)
    number = len(list(folder.glob("product*.html.gz"))) + 1
    (folder / f"product{number}.html.gz").write_bytes(gzip.compress(page.text.encode()))
    (folder / f"product{number}.url").write_text(page.url + "\n")
    typer.echo(f"saved {folder.name}/product{number}.html.gz: {draft.name} ({draft.price})")


if __name__ == "__main__":
    app()
