"""Command-line interface: `higgs <command>`.

Commands so far (more arrive with later milestones):
  scrape      run the scraping pipeline for all enabled stores, or the ones given with --store
  stores      print the per-store status table (same table as docs/stores.md);
              `stores candidates` lists the discovery queue, `stores approve <domain>` adds one
  discover    find new stores (web search + the web page's box), vet them, add the good ones
  coverage    write docs/coverage.md (products per category per store)
  audit       write docs/audit.md (our products vs. each store's sitemap, GPUs too)
  thumbs      download product images as local WebP thumbnails (resumable; nightly)
  push-images upload the photo thumbnails to the higgs-images Worker (Cloudflare R2)
  rates       fetch the National Bank of Georgia's USD/EUR rates (budgets in $ or €)
  reclassify  re-run the category rules over the stored catalog
  classify    let an LLM (local qwen3:8b by default) categorize what is left in "other"
  index       build/refresh the trigram and vector (Chroma) search indexes
  eval        run eval/queries.yaml through the search and report the hit rate
  web         start the parts finder web page (FastAPI, http://127.0.0.1:8765)
  find        search the catalog for a request, fall back to the web, show a table (demo)
  ask         ask the agent: it searches, maybe the web, checks the price, recommends one
  chat        talk to the agent: each message refines the last request (/new, /quit)
  fixture     save a product page as a regression-test fixture (development helper)

Built with typer: each function below is a command, and its parameters become options.
Pipeline position: the user-facing entry point to every stage.
"""

from __future__ import annotations

import asyncio
import gzip
import logging
import time
from collections import Counter
from pathlib import Path
from typing import Annotated

import typer

from higgs_agent.ai_pick import ai_recommendation, make_agent_llm, make_local_llm
from higgs_agent.catalog import db
from higgs_agent.catalog.coverage import write_coverage
from higgs_agent.config import (
    CLASSIFY_BATCH_SIZE,
    FIND_LIMIT,
    LLM_PAGES_PER_STORE,
    LOCAL_CLASSIFY_BATCH_SIZE,
    LOG_DIR,
    RAW_DIR,
    ROOT,
    WEB_SEARCH_ENABLED,
    make_chat_model,
    select_stores,
)
from higgs_agent.find import find as find_products
from higgs_agent.find import format_table
from higgs_agent.scrapers.http import PoliteClient, host_of
from higgs_agent.scrapers.pipeline import run_stores, status_table
from higgs_agent.scrapers.reclassify import classify_leftovers
from higgs_agent.scrapers.reclassify import reclassify as reclassify_catalog

app = typer.Typer(
    no_args_is_help=True, add_completion=False, help="Georgian tech-store shopping agent"
)
FIXTURES_DIR = ROOT / "tests" / "fixtures"


def _setup_logging(verbose: bool, *, quiet_console: bool = False) -> None:
    """Log to data/logs/higgs.log (every run's details) and to the console.

    quiet_console=True (used by `find`) shows only warnings on screen, so the demo output
    stays a clean table; the log file still gets everything at INFO level.
    """
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    console = logging.StreamHandler()
    if quiet_console and not verbose:
        console.setLevel(logging.WARNING)
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        handlers=[console, logging.FileHandler(LOG_DIR / "higgs.log")],
    )
    # Libraries log every HTTP request at INFO; keep only their warnings. ("primp" is the
    # HTTP client inside ddgs; "ddgs" warns about every search engine that fails.)
    for noisy in ("urllib3", "httpx", "httpcore", "anthropic", "primp", "ddgs"):
        logging.getLogger(noisy).setLevel(logging.ERROR if noisy == "ddgs" else logging.WARNING)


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


# ===== Stores: status table, discovery queue, approval =====
# `higgs stores` alone prints the table; `higgs stores approve <domain>` etc. are subcommands
# (invoke_without_command runs the callback when no subcommand is given).
stores_app = typer.Typer(invoke_without_command=True, no_args_is_help=False)
app.add_typer(stores_app, name="stores", help="Store status table, discovery queue, approvals")


@stores_app.callback()
def stores(ctx: typer.Context) -> None:
    """Print the per-store status table (or run a subcommand: approve, candidates)."""
    if ctx.invoked_subcommand is None:
        typer.echo(status_table(db.connect()))


@stores_app.command("candidates")
def stores_candidates() -> None:
    """List the store discovery queue: domain, status, reason."""
    for c in db.load_candidates(db.connect()):
        typer.echo(f"{c.domain:28} {c.status:8} {c.source[:30]:30} {c.reason or ''}")


@stores_app.command("approve")
def stores_approve(
    domain: Annotated[str, typer.Argument(help="A candidate that passed vetting")],
    scrape: Annotated[
        bool, typer.Option("--scrape/--no-scrape", help="Scrape it now (else: nightly job)")
    ] = True,
) -> None:
    """Add a vetted candidate to config/stores.yaml (approval: manual) and scrape it."""
    _setup_logging(verbose=False)
    from higgs_agent.scrapers.onboarding import approve

    typer.echo(approve(db.connect(), domain.strip().lower().removeprefix("www."), scrape=scrape))


@app.command()
def seed() -> None:
    """Write seed/catalog.db.gz, the catalog Render serves (higgs_agent/seed.py): a VACUUM
    INTO snapshot without the search history and the LLM cache, gzipped (< 90 MB)."""
    from higgs_agent.seed import export_seed

    r = export_seed()
    typer.echo(f"{r.path}: {r.archive_mb:.1f} MB gzipped ({r.snapshot_mb:.1f} MB unpacked), "
               f"{r.products:,} products")  # fmt: skip


# ===== Scout: the agent that grows the catalog (docs/scout-spec.md) =====
scout_app = typer.Typer(no_args_is_help=True)
app.add_typer(scout_app, name="scout", help="Scout: discover, qualify, learn and ingest stores")


@scout_app.command("init")
def scout_init(
    db_path: Annotated[
        str | None, typer.Option("--db", help="Another catalog file (e.g. a copy to try it on)")
    ] = None,
) -> None:
    """Build step 1: Scout's tables, the stores the project knows (config/stores.yaml and
    the discovery queue), and every product linked to its store (origin = seed).
    Idempotent: a second run changes nothing."""
    from higgs_agent.scout.schema import link

    report = link(db.connect(db_path))
    typer.echo(
        f"columns added to products: {', '.join(report.columns_added) or 'none (already there)'}"
    )
    typer.echo(f"stores added: {report.stores_added}")
    typer.echo(
        "stores by status: " + ", ".join(f"{k} {v}" for k, v in report.stores_by_status.items())
    )
    typer.echo(
        f"products linked to a store now: {report.products_linked:,}; still unlinked: {report.unlinked}"
    )
    typer.echo(f"products given first/last-seen times now: {report.seen_filled:,}")
    typer.echo(
        "products by origin: "
        + ", ".join(f"{k} {v:,}" for k, v in report.products_by_origin.items())
    )


@scout_app.command("recipe")
def scout_recipe(
    domain: Annotated[str, typer.Argument(help="A store in Scout's stores table")],
    set_file: Annotated[
        str | None, typer.Option("--set", help="A recipe JSON file to store as the next version")
    ] = None,
) -> None:
    """Show a store's newest recipe, or store a hand-written one (--set file.json)."""
    import json

    from higgs_agent.scout.recipe import Recipe, latest_recipe, save_recipe
    from higgs_agent.scout.schema import ensure_schema

    conn = db.connect()
    ensure_schema(conn)
    row = conn.execute("SELECT id FROM stores WHERE domain = ?", (domain,)).fetchone()
    if row is None:
        raise typer.BadParameter(f"{domain} is not in Scout's stores (run `higgs scout init`)")
    if set_file:
        recipe = Recipe(**json.loads(Path(set_file).read_text(encoding="utf-8")))
        typer.echo(f"{domain}: recipe version {save_recipe(conn, row['id'], recipe)} stored")
    found = latest_recipe(conn, row["id"])
    if found is None:
        typer.echo(f"{domain}: no recipe yet")
        return
    version, recipe = found
    typer.echo(f"{domain} recipe v{version}:")
    typer.echo(json.dumps(recipe.model_dump(exclude_none=True), indent=2, ensure_ascii=False))


def _scout_run(domain: str, step: str, limit: int | None) -> None:
    """Run ingest or refresh for one store and print its report."""
    _setup_logging(verbose=False, quiet_console=True)
    from higgs_agent.scout.runner import run_recipe

    started = time.monotonic()
    r = run_recipe(db.connect(), domain, step=step, limit=limit)
    typer.echo(f"{step} {domain} (recipe v{r.recipe_version}), {time.monotonic() - started:.0f} s:")
    typer.echo(
        f"  product URLs listed: {r.found:,}; pages fetched: {r.fetched} (errors: {r.errors})"
    )
    typer.echo(
        f"  valid products: {r.valid}: added {r.added}, updated {r.updated}, unchanged {r.unchanged}"
    )
    stock = {1: "in stock", 0: "out of stock", None: "stock unknown"}
    for name, (old_price, old_stock), (price, in_stock) in r.changes[:10]:
        typer.echo(
            f"    changed: {name[:60]}: {old_price} GEL, {stock[old_stock]} -> {price} GEL, {stock[in_stock]}"
        )
    typer.echo("  skipped: " + (", ".join(f"{k} {v}" for k, v in r.skipped.items()) or "none"))
    if step == "refresh":
        typer.echo(
            f"  missing from the store's list: {r.missing}; now out of stock: {r.marked_out}"
            + ("  (not applied: a limited run sees only part of the list)" if limit else "")
        )
    typer.echo(
        f"  success rate: {r.success_rate}; store status: {r.status}; model calls: {r.model_calls}"
    )
    if r.notes.startswith(("stopped", "no response")):
        typer.echo(f"  {r.notes}")


@scout_app.command("ingest")
def scout_ingest(
    domain: Annotated[str, typer.Argument(help="An approved store with a recipe")],
    limit: Annotated[
        int | None, typer.Option(help="Read only N product pages (a demo run)")
    ] = None,
) -> None:
    """Build step 2: read an approved store's products with its recipe (code only)."""
    _scout_run(domain, "ingest", limit)


@scout_app.command("refresh")
def scout_refresh(
    domain: Annotated[str, typer.Argument(help="An approved store with a recipe")],
    limit: Annotated[
        int | None, typer.Option(help="Read only N product pages (a demo run)")
    ] = None,
) -> None:
    """Re-read a store with its recipe: prices, stock, last_seen; a full run also marks
    products missing 3 runs in a row out of stock."""
    _scout_run(domain, "refresh", limit)


@scout_app.command("learn")
def scout_learn(
    domain: Annotated[str, typer.Argument(help="An approved or broken store")],
    compare_config: Annotated[
        bool,
        typer.Option(
            "--compare-config",
            help="Compare the learned selectors with config/stores.yaml's, by the values "
            "they read on the same validation pages",
        ),
    ] = False,
) -> None:
    """Build step 3: learn a store's recipe (JSON-LD if the pages have it, else the
    model's CSS selectors), validate it on 5 pages, and store it."""
    import json

    _setup_logging(verbose=False, quiet_console=True)
    from higgs_agent.config import load_stores
    from higgs_agent.scout.learn import COMPARED, compare_rules, learn

    started = time.monotonic()
    r = learn(db.connect(), domain, make_llm=lambda: make_local_llm(num_predict=400, num_ctx=8192))
    typer.echo(f"learn {domain}: {time.monotonic() - started:.0f} s, store status {r.status}")
    typer.echo(f"  product URLs: {r.urls_found:,} via {r.url_method}; pattern: {r.url_pattern}")
    for attempt in r.attempts:
        typer.echo(f"  tried {attempt}")
    typer.echo(f"  fields from: {r.fields_method}; model calls: {r.model_calls}; "
               f"validated: {r.validated}/{len(r.pages) or 5}; search URL: {r.search_url}")  # fmt: skip
    typer.echo(f"  {r.reason}")
    if r.recipe:
        typer.echo(f"recipe v{r.recipe_version}:")
        typer.echo(json.dumps(r.recipe.model_dump(exclude_none=True), indent=2, ensure_ascii=False))
    # The learned selectors against the hand-written ones, by what they read.
    if compare_config and r.recipe and r.recipe.extract.selectors:
        hand = next((s.extract for s in load_stores() if s.domain == domain and s.extract), None)
        if hand is None:
            typer.echo("(no hand-written selectors in config/stores.yaml to compare with)")
            return
        table = compare_rules(r.pages, r.recipe.extract.selectors, hand)
        typer.echo(f"\nlearned vs config/stores.yaml, same {len(r.pages)} pages:")
        typer.echo(f"  {'field':13} {'same values':12} differences (page: learned | hand-written)")

        def shown(value: object) -> str:
            """A value for the table: long ones (image URLs) by their end, which differs."""
            text = str(value)
            return text if len(text) <= 48 else "…" + text[-47:]

        for f in COMPARED:
            same, diffs = table[f]
            typer.echo(f"  {f:13} {same}/{len(r.pages)}")
            for path, learned, written in diffs:
                typer.echo(f"  {'':13} {path[:40]}: {shown(learned)} | {shown(written)}")


@scout_app.command("runs")
def scout_runs(limit: Annotated[int, typer.Option(help="Rows to show")] = 10) -> None:
    """The newest scout_runs rows (the run log)."""
    from higgs_agent.scout.schema import ensure_schema

    conn = db.connect()
    ensure_schema(conn)
    for r in conn.execute(
        "SELECT r.id, r.step, s.domain, r.started_at, r.finished_at, r.found, r.added, r.updated, "
        "r.errors, r.model_calls, r.notes FROM scout_runs r LEFT JOIN stores s ON s.id = r.store_id "
        "ORDER BY r.id DESC LIMIT ?",
        (limit,),
    ):
        typer.echo(
            f"#{r[0]} {r[1]:8} {r[2] or '-':16} {r[3]} found {r[5]} added {r[6]} "
            f"updated {r[7]} errors {r[8]} model calls {r[9]} | {r[10] or ''}"
        )


@app.command(name="discover")
def discover_command(
    search: Annotated[
        bool, typer.Option("--search/--no-search", help="Look for new stores with web search")
    ] = True,
    vet: Annotated[bool, typer.Option("--vet/--no-vet", help="Vet the queued candidates")] = True,
    scrape: Annotated[
        bool, typer.Option("--scrape/--no-scrape", help="Scrape added stores now (else: nightly)")
    ] = True,
    verbose: bool = False,
) -> None:
    """Find, vet and add new stores (config/discovery.yaml); log in docs/stores.md."""
    _setup_logging(verbose)
    from higgs_agent.scrapers.onboarding import (
        discover_candidates,
        load_settings,
        process_queue,
        write_discovery_log,
    )

    settings, conn = load_settings(), db.connect()
    if search:
        run = discover_candidates(conn, settings)
        typer.echo(
            f"web search: {len(run.queued)} new candidate(s) {run.queued}; "
            f"{len(run.failed_queries)} of {len(settings.queries)} queries failed"
        )
    if vet:
        for d in process_queue(conn, settings, scrape=scrape):
            typer.echo(f"{d.domain:28} {d.status:8} {d.reason}")
    else:
        write_discovery_log(conn)
    typer.echo(f"approval mode: {settings.approval}; log: docs/stores.md (Store discovery log)")


@app.command()
def coverage() -> None:
    """Write docs/coverage.md: products per category per store, gaps, probe terms."""
    write_coverage(db.connect())
    typer.echo("docs/coverage.md updated")


@app.command()
def audit(verbose: bool = False) -> None:
    """Compare our catalog with each store's own site (its sitemaps) and write docs/audit.md."""
    _setup_logging(verbose, quiet_console=True)
    from higgs_agent.scrapers.audit import audit_table, write_audit

    typer.echo(audit_table(write_audit(db.connect())))


@app.command()
def thumbs(
    limit: Annotated[
        int | None, typer.Option(help="At most this many images (default: all)")
    ] = None,
    verbose: bool = False,
) -> None:
    """Download pending product images and make 160/320 px WebP thumbnails in data/thumbs/.

    Resumable: images already done are skipped; failed ones are retried (up to 3 runs).
    """
    _setup_logging(verbose, quiet_console=True)
    from higgs_agent.catalog.images import fetch_thumbnails, image_stats

    conn = db.connect()
    started = time.monotonic()

    def progress(done: int, total: int) -> None:
        """A line every 500 images."""
        if done % 500 == 0 or done == total:
            typer.echo(f"  {done}/{total} images ({time.monotonic() - started:.0f} s)")

    counts = fetch_thumbnails(conn, limit=limit, progress=progress)
    stats = image_stats(conn)
    typer.echo(f"this run: {counts}")
    typer.echo(
        f"products with a picture: {stats['products_with_image']}/{stats['products']}; "
        f"images ok {stats.get('ok', 0)}, failed {stats.get('failed', 0)}, "
        f"placeholders {stats.get('placeholder', 0)}; {stats['bytes'] / 1e6:.0f} MB on disk"
    )


@app.command("push-images")
def push_images(
    limit: Annotated[
        int | None, typer.Option(help="At most this many photos (default: all pending)")
    ] = None,
    verbose: bool = False,
) -> None:
    """Upload the local photo thumbnails (160/320 px) to the higgs-images Worker (workers/images/).

    The hosted page then shows them from Cloudflare R2, with no resizing in the cloud
    (free plan limits: workers/images/README.md). Resumable: uploaded
    photos are skipped. Needs IMAGES_BASE_URL and IMAGES_UPLOAD_TOKEN in .env; without
    them it says so and exits normally (the nightly job goes on).
    """
    _setup_logging(verbose, quiet_console=True)
    from higgs_agent.catalog.cloud_images import push

    started = time.monotonic()

    def progress(done: int, total: int) -> None:
        """A line every 500 photos."""
        if done % 500 == 0 or done == total:
            typer.echo(f"  {done}/{total} photos ({time.monotonic() - started:.0f} s)")

    try:
        counts = push(db.connect(), limit=limit, progress=progress)
    except ValueError as e:  # not configured: skipped, not an error
        typer.echo(f"push-images skipped: {e}")
        return
    typer.echo(f"this run: {counts}")


@app.command()
def rates() -> None:
    """Fetch today's official USD and EUR rates (National Bank of Georgia) into data/rates.json.

    On failure the last good rates stay in use (budgets in $ or € still convert).
    """
    from higgs_agent.search.budget import update_rates

    current, fresh = update_rates()
    state = "updated" if fresh else "fetch failed; still using"
    typer.echo(f"{state}: 1 USD = {current.usd} GEL, 1 EUR = {current.eur} GEL ({current.date})")


@app.command()
def reclassify(verbose: bool = False) -> None:
    """Re-run the category rules over the stored catalog (no fetching, no LLM calls)."""
    _setup_logging(verbose)
    result = reclassify_catalog(db.connect())
    typer.echo(f"{result.checked} products checked, {result.changed} changed")
    _print_moves(result.moves)


@app.command()
def regroup() -> None:
    """Recompute which listings are the same product across stores (catalog/grouping.py)."""
    from higgs_agent.catalog.grouping import regroup as regroup_catalog

    result = regroup_catalog(db.connect())
    typer.echo(
        f"groups in 2+ stores: {result.groups_before} with the strict key -> "
        f"{result.groups_after} with shared model codes ({result.products_after} products, "
        f"{result.links} code links)"
    )


@app.command()
def classify(
    local: Annotated[
        bool, typer.Option("--local/--cloud", help="Local qwen3:8b (default) or Claude")
    ] = True,
    limit: Annotated[int | None, typer.Option(help="At most this many products (a trial)")] = None,
    verbose: bool = False,
) -> None:
    """Ask an LLM to categorize the products still in "other" (batched, cached, resumable).

    With the local model this takes hours on a CPU: run it overnight. Ctrl+C is safe;
    the next run continues where this one stopped.
    """
    _setup_logging(verbose)
    if local:
        model, batch_size = make_local_llm(num_predict=2000), LOCAL_CLASSIFY_BATCH_SIZE
    else:
        model, batch_size = make_chat_model(), CLASSIFY_BATCH_SIZE

    def progress(done: int, total: int) -> None:
        """One line per batch, so an overnight run shows how far it got."""
        typer.echo(f"{done}/{total} products classified")

    result = classify_leftovers(
        db.connect(), model, batch_size=batch_size, limit=limit, progress=progress
    )
    typer.echo(f"{result.changed} of {result.checked} products moved out of 'other'")
    _print_moves(result.moves)


def _print_moves(moves: Counter[tuple[str, str]]) -> None:
    """Print 'old -> new: count' lines, biggest move first."""
    for (old, new), count in moves.most_common():
        typer.echo(f"  {old:24} -> {new:24} {count}")


@app.command()
def index(verbose: bool = False) -> None:
    """Build or refresh the search indexes: trigram (names) and vectors (data/chroma).

    The first run embeds every product (~15-20 minutes on a laptop CPU); later runs only
    embed new or changed products. Needs Ollama with nomic-embed-text.
    """
    _setup_logging(verbose)
    conn = db.connect()
    typer.echo(f"trigram index: {db.ensure_trigram_index(conn)} products added")
    from higgs_agent.search.vectors import VectorIndex  # chromadb is slow to import

    def progress(done: int, total: int) -> None:
        """A line every ~10 batches: the first run takes a while."""
        if done == total or done % 640 == 0:
            typer.echo(f"embedded {done}/{total}")

    stats = VectorIndex().refresh(conn, progress=progress)
    typer.echo(
        f"vector index: {stats.embedded} embedded, {stats.removed} removed, "
        f"{stats.unchanged} unchanged"
    )


@app.command(name="eval")
def eval_command(
    semantic: Annotated[
        bool, typer.Option("--semantic/--no-semantic", help="Use the vector index")
    ] = True,
) -> None:
    """Run eval/queries.yaml through the search; print and save eval/results.md."""
    from higgs_agent.evaluate import RESULTS_FILE, report, run_eval

    text = report(run_eval(db.connect(), vectors="auto" if semantic else None))
    RESULTS_FILE.write_text("# Search evaluation\n\n" + text + "\n", encoding="utf-8")
    typer.echo(text)
    typer.echo(f"\nsaved to {RESULTS_FILE.relative_to(ROOT)}")


@app.command(name="eval-budget")
def eval_budget(
    semantic: Annotated[
        bool, typer.Option("--semantic/--no-semantic", help="Use the vector index")
    ] = True,
) -> None:
    """Run eval/budget_queries.yaml through the budget rule; print and save eval/budget_results.md."""
    import yaml

    from higgs_agent.reports import replace_generated
    from higgs_agent.search.budget import answer, parse_budget, pick_for_request

    conn = db.connect()
    rows = [
        "| Query | Intent | Budget (GEL) | Best within budget | Best value | Answer |",
        "|---|---|---:|---|---|---|",
    ]
    for item in yaml.safe_load((ROOT / "eval" / "budget_queries.yaml").read_text(encoding="utf-8")):
        q = item["query"]
        b = parse_budget(q)
        result = pick_for_request(conn, q, vectors="auto" if semantic else None)

        def cell(p) -> str:
            """A product as "name, price, store"."""
            return f"{p.name[:50]}, {p.price_gel:,.0f} ₾, {p.store}" if p else "-"

        best = result.best or result.over if result else None
        lang = "ka" if any("\u10a0" <= ch <= "\u10ff" for ch in q) else "en"
        rows.append(
            f"| {q} | {b.intent} | {b.limit_gel or '-'} | {cell(best)} | "
            f"{cell(result.value) if result else '-'} | {answer(result, lang) if result else '-'} |"
        )
    table = "\n".join(rows)
    path = ROOT / "eval" / "budget_results.md"
    replace_generated(
        path,
        "<!-- budget-eval:start -->",
        "<!-- budget-eval:end -->",
        table,
        "Budget-aware picking evaluation",
    )
    typer.echo(table)


@app.command()
def web(
    port: Annotated[int, typer.Option(help="Port on this computer")] = 8765,
    open_browser: Annotated[
        bool, typer.Option("--open/--no-open", help="Open the page in the browser")
    ] = True,
) -> None:
    """Start the parts finder web page (http://127.0.0.1:8765) and open it in the browser."""
    _setup_logging(verbose=False, quiet_console=True)
    from higgs_agent.web.app import serve  # FastAPI is only imported for this command

    serve(port=port, open_browser=open_browser)


@app.command()
def find(
    request: Annotated[str, typer.Argument(help='What you need, e.g. "RTX 4060 under 1200 GEL"')],
    ai: Annotated[
        bool, typer.Option("--ai", help="Add a short recommendation from the local qwen3:8b")
    ] = False,
    web: Annotated[
        bool, typer.Option("--web/--no-web", help="Fall back to web search")
    ] = WEB_SEARCH_ENABLED,
    limit: Annotated[int, typer.Option(help="Products shown in the table")] = FIND_LIMIT,
    verbose: bool = False,
) -> None:
    """Search the catalog (then the web) and print the products as a table."""
    _setup_logging(verbose, quiet_console=True)
    result = find_products(db.connect(), request, web=web, limit=limit)
    if result.web_status:
        typer.echo(result.web_status)
    typer.echo(result.heading + "\n")
    if result.products:
        typer.echo(format_table(result.products))
    if ai:
        typer.echo("\nAI recommendation (qwen3:8b, based only on the table above):")
        typer.echo(ai_recommendation(request, result.products))


def _echo_agent_event(event: dict) -> None:
    """Print one agent event (agent/graph.py run_agent) as a short line, for ask and chat."""
    from higgs_agent.agent.tools import describe

    kind = event["type"]
    if kind == "catalog":  # code's catalog search
        typer.echo(
            f"  catalog: {event['total']} found, {event['good']} good ({event['seconds']:.1f} s)"
        )
    elif kind == "live":  # code's live check of the top results
        live = event["results"]
        read = sum(x.check.read for x in live)
        changed = [
            f"{x.product.store} {x.product.price_gel:g} -> {x.check.price:g}"
            for x in live
            if x.changed
        ]
        typer.echo(
            f"  live prices: {read}/{len(live)} read, changed: {changed or 'none'} ({event['seconds']:.1f} s)"
        )
    elif kind == "fallback":
        typer.echo(f"  fallback to the simple pick: {event['reason']}")
    elif kind == "model":
        typer.echo(f"  (model {event['seconds']:.1f} s)")
    elif kind == "tool_start":
        args = ", ".join(f"{k}={v!r}" for k, v in event["args"].items() if v is not None)
        by = " [by the app]" if event["by"] == "code" else ""
        typer.echo(f"  {event['n']}. {event['name']}({args}){by}")
    elif kind == "tool_done":
        typer.echo(f"     -> {describe(event)} ({event['seconds']:.1f} s)")
    elif kind == "answer":
        result = event["answer"]
        typer.echo("\n" + result.text)
        if result.product is not None:
            typer.echo(result.product.url)


@app.command()
def ask(
    request: Annotated[str, typer.Argument(help='What you need, e.g. "RTX 5060 under 2000 GEL"')],
    web: Annotated[
        bool, typer.Option("--web/--no-web", help="Let the agent search the web")
    ] = WEB_SEARCH_ENABLED,
    verbose: bool = False,
) -> None:
    """Ask the agent (agent/graph.py): qwen3:8b decides which tools to call; each call is
    printed as it happens, then the recommendation with its link."""
    _setup_logging(verbose, quiet_console=True)
    from higgs_agent.agent.graph import AGENT_MAX_TOKENS, run_agent  # loads LangGraph
    from higgs_agent.agent.tools import default_toolbox

    async def run() -> None:
        """Consume the agent's events and print them."""
        started = time.monotonic()
        llm = make_agent_llm(num_predict=AGENT_MAX_TOKENS)  # Ollama locally, else LLM_PROVIDER
        async for event in run_agent(request, llm=llm, toolbox=default_toolbox(web_enabled=web)):
            _echo_agent_event(event)
        typer.echo(f"\n({time.monotonic() - started:.1f} s)")

    try:
        asyncio.run(run())
    except Exception as e:
        from higgs_agent.ai_pick import ai_unavailable

        typer.echo(ai_unavailable(e))
        raise typer.Exit(1) from e


@app.command()
def chat(
    web: Annotated[
        bool, typer.Option("--web/--no-web", help="Let the agent search the web")
    ] = WEB_SEARCH_ENABLED,
    verbose: bool = False,
) -> None:
    """Talk to the agent. Each message refines the last request ("only MSI", "cheaper?",
    "under 1500"; agent/chat.py), with the conversation's memory (MemorySaver by
    thread_id). /new starts a new conversation, /quit (or Ctrl+D) ends."""
    _setup_logging(verbose, quiet_console=True)
    import uuid

    from higgs_agent.agent.chat import merge_request, thread_memory
    from higgs_agent.agent.graph import AGENT_MAX_TOKENS, run_agent
    from higgs_agent.agent.tools import default_toolbox

    llm = make_agent_llm(num_predict=AGENT_MAX_TOKENS)  # Ollama locally, else LLM_PROVIDER
    toolbox = default_toolbox(web_enabled=web)

    async def turn(thread: str, message: str) -> None:
        """One message: the merged request, then the agent's steps and answer."""
        request = merge_request(await thread_memory(thread), message)
        typer.echo(f"  searching: {request}")
        async for event in run_agent(
            request, llm=llm, toolbox=toolbox, thread=thread, user_text=message
        ):
            _echo_agent_event(event)

    thread = uuid.uuid4().hex
    typer.echo("Ask for a product, then add details. /new = new conversation, /quit = end.")
    loop = asyncio.new_event_loop()  # one loop for the whole chat (the memory lives in-process)
    try:
        while True:
            try:
                message = input("\nyou> ").strip()
            except EOFError:
                break
            if message in ("/quit", "/exit"):
                break
            if message == "/new":
                thread = uuid.uuid4().hex
                typer.echo("  new conversation")
                continue
            if message:
                try:
                    loop.run_until_complete(turn(thread, message))
                except Exception as e:  # noqa: BLE001 - Ollama down: say so, keep chatting
                    from higgs_agent.ai_pick import ai_unavailable

                    typer.echo(ai_unavailable(e))
    finally:
        loop.close()


@app.command()
def fixture(url: str) -> None:
    """Save a product page under tests/fixtures/<domain>/ as an extraction regression test
    (pages read from JSON-LD or with the store's CSS selectors)."""
    domain = host_of(url)
    store = select_stores([domain])[0]
    page = PoliteClient(delay_s=store.delay, cache_dir=RAW_DIR).fetch(url)
    from higgs_agent.scrapers.selectors import extract_product  # JSON-LD, else store selectors

    draft, _source = extract_product(page.text, page.url, store)
    if draft is None:
        raise typer.Exit(f"no product data (JSON-LD or the store's selectors) at {url}; not saved")
    folder = FIXTURES_DIR / store.domain
    folder.mkdir(parents=True, exist_ok=True)
    number = len(list(folder.glob("product*.html.gz"))) + 1
    (folder / f"product{number}.html.gz").write_bytes(gzip.compress(page.text.encode()))
    (folder / f"product{number}.url").write_text(page.url + "\n")
    typer.echo(f"saved {folder.name}/product{number}.html.gz: {draft.name} ({draft.price})")


if __name__ == "__main__":
    app()
