# ARI

ARI (package `higgs-agent`) is a shopping agent for Georgian online tech stores (Higgs AI agent course). Describe what you need in Georgian or English. It searches a catalog scraped from Georgian stores, tolerates typos and vague requests, compares prices across stores, and falls back to a live web search.

- **Scraper:** one generic pipeline for every store (sitemaps + schema.org JSON-LD). Adding a store means adding its domain to `config/stores.yaml`.
- **Search:** keywords, typo correction, Georgian–English synonyms, substring and meaning-based matches, merged with reciprocal rank fusion. Exact part numbers always come first.
- **AI chat:** `./run.sh web` provides a three-screen FastAPI app: Home, Chat, and Browse. The agent searches the catalog, checks live prices, may search the web, and explains its pick in Georgian or English.
- **Budgets:** ARI understands GEL, USD, and EUR budgets, including Georgian forms such as “2000 ლარამდე”, and chooses the best or cheapest fitting option.
- **Catalog growth:** Scout discovers, qualifies, learns a store recipe, ingests products, and refreshes existing stores without hand-written scrapers.
- **Photos:** the laptop creates local thumbnails, and `higgs push-images` uploads them to a Cloudflare R2 Worker for the hosted page.
- **CLI:** `./run.sh "<request>"` (`higgs find`), and `./run.sh ask "<request>"` (`higgs ask`) for the agent.
- **Project notes:** see `CLAUDE.md`, the spec in `docs/agent_spec.json`, per-store status in `docs/stores.md`, and catalog coverage in `docs/coverage.md`.

## Setup

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

Local models (optional but recommended), with [Ollama](https://ollama.com) running:

```bash
ollama pull nomic-embed-text   # 274 MB: meaning-based search
ollama pull qwen3:8b           # 5 GB: the AI recommendation (--ai and the web page)
.venv/bin/higgs index          # build the search indexes (first run ~20 min on a laptop CPU)
```

Optional `.env` settings:

- `HIGGS_CONTACT=<your email>`: sent in the scraper's User-Agent so store owners can reach you.
- `ANTHROPIC_API_KEY`: cloud LLM fallback and classification when using Claude.
- `GOOGLE_API_KEY`: hosted Gemini agent configuration on Render.
- `LLM_PROVIDER` / `LLM_MODEL`: switch the configured cloud or local model.
- `SEMANTIC_SEARCH=0`: disable Chroma/embedding search and run with keyword and substring search only.
- `IMAGES_BASE_URL` / `IMAGES_UPLOAD_TOKEN`: serve uploaded product thumbnails through the Cloudflare Worker.

Keep `.env` and `.env.example` private and never commit them.

## Libraries

The Python dependencies are declared in `pyproject.toml` and installed with `pip install -e ".[dev]"`.

- **AI and agents:** LangChain, LangGraph, Ollama, Anthropic, and Google GenAI
- **Web:** FastAPI, Uvicorn, Requests, and ddgs
- **Search:** ChromaDB, RapidFuzz, PyYAML, Pydantic, and SQLite/FTS5
- **Scraping:** lxml, cssselect, Protego, Pillow, and Python-dotenv
- **CLI:** Typer
- **Development:** pytest, Ruff, and Selenium

The Cloudflare image Worker uses Wrangler/Cloudflare Workers, R2, TypeScript, and Node.js. See `workers/images/README.md` for its setup and commands.

## Start the web page

```bash
./run.sh web
```

This starts the server at http://127.0.0.1:8765 (reachable from this computer only) and opens the browser. Stop it with Ctrl+C.

The page has three screens:

- **Home** (`/`): describe what you need, or click an example. Budgets in the request work in both languages: "under 2000 GEL", "2000 ლარამდე".
- **Chat** (`/?q=…`): the agent as a conversation (qwen3 on this computer, about 20-40 s per answer). It searches the catalog, checks the top prices live on the store pages, may search the web when the catalog has fewer than 3 good matches, and picks one: the answer names it, with a card for the pick and one for a cheaper or best-value alternative, and every step it took (click the steps line to unfold it). The sentence is written by the app from the catalog and the store page, not by the model.
  - Follow up in the box at the bottom: "cheaper?", "only MSI", "what about a laptop". What carried over shows as chips you can remove; when nothing fits every constraint, the agent shows the two closest options and asks which matters more.
  - A green dot means the price was read on the store's page just now; a hollow ring and a grey price mean it is the catalog price from the last scrape (or a web result, not verified).
  - The sidebar lists your conversations (Today / Yesterday / Earlier); each reopens as it was. "Open in Browse" and "See all N matches" show every match in Browse.
- **Browse** (`/browse`): plain search and filters, instant, with no AI or streamed agent call: every category, "In stock only", sort by relevance, price, stores, or newest, grid or list. "Ask the agent" sends the same search to Chat.
- **ქარ / EN:** switches the interface language.
- **"Know a store we're missing?":** queues a domain for automatic vetting (`higgs discover`).
- **Product photos:** cards use local 160/320 px thumbnails, or the Cloudflare-hosted copy when that upload is available.

## CLI demo

```bash
./run.sh "RTX 5060 under 2000 GEL"     # catalog matches within a budget
./run.sh "ვიდეო ბარათი 2000 ლარამდე"   # the same in Georgian
./run.sh "arduno uno"                  # typo -> 'Did you mean "arduino uno"?'
./run.sh "BC547 transistor"            # exact part number first
./run.sh "cheap graphics card for gaming" --ai   # plus a short qwen3 recommendation
./run.sh ask "RTX 5060 under 2000 GEL"   # the agent: prints each tool call, then its pick
higgs chat                                # talk to the agent; each message refines the last request
./run.sh "ESP32 devkit" --no-web       # catalog only
```

When nothing matches, the search relaxes step by step and says what it relaxed: the price range ("Nothing under 1000 GEL; the cheapest matches cost from 1,599 GEL"), then the filters, then stock, then fewer words.

## Other commands

```bash
higgs scrape --store dac.ge --limit 40 --no-llm   # try a store on a 40-page sample
higgs scrape --store dac.ge --no-llm              # whole store
higgs stores                                      # per-store status table
higgs stores candidates                           # queued store discoveries
higgs stores approve newshop.ge                   # approve a manually vetted store
higgs coverage                                    # docs/coverage.md: products per category per store
higgs audit                                       # catalog coverage against store sitemaps
higgs reclassify                                  # re-run the category rules (no fetching)
higgs classify --local                            # qwen3 categorizes what's left in "other" (hours; run overnight)
higgs regroup                                     # recompute cross-store product groups
higgs index                                       # refresh the search indexes (only changed products)
higgs eval                                        # search quality on eval/queries.yaml -> eval/results.md
higgs eval-budget                                 # budget decisions -> eval/budget_results.md
higgs rates                                       # refresh GEL conversion rates for $ and € budgets
higgs thumbs                                      # create resumable local product thumbnails
higgs push-images                                 # upload thumbnails to the Cloudflare Worker
higgs seed                                        # make seed/catalog.db.gz for hosted deployments
pytest                                            # offline tests (pytest -m live: real sites)
```

Stores are scraped at 1 request per second each (slower if robots.txt asks). Different stores can run in parallel as separate processes.

## Budget-aware recommendations

Budget parsing works in code, before the model is called:

- Georgian and English limits: “2000 ლარამდე”, “under 2000 GEL”, and “up to 2000” use GEL.
- USD and EUR amounts are converted with the National Bank of Georgia rates stored in `data/rates.json`.
- CPUs and GPUs are ranked by their catalog performance score.
- Monitors, SSDs, and RAM use key specifications.
- When nothing fits, ARI shows the cheapest fitting alternative and how far it is over budget.
- `higgs eval-budget` runs the budget cases in `eval/budget_queries.yaml`.

## Scout: catalog growth

Scout has a schema and recipe runner for onboarding stores in stages:

```bash
higgs scout init                       # create Scout tables and link existing catalog stores
higgs scout recipe itworks.ge --set config/scout/itworks.ge.json
higgs scout learn newstore.ge          # learn selectors from sample product pages
higgs scout ingest newstore.ge --limit 50
higgs scout refresh newstore.ge --limit 50
higgs scout runs                       # recent Scout runs and model usage
```

Recipes store discovery, product URL, extraction, and search settings. The ingest and refresh runners reuse the normal scraper pipeline and don't make an LLM call per product. `higgs scout learn` is capped, validates learned selectors on several pages, and keeps the store in candidate/review/broken state until the recipe passes.

See `docs/scout-spec.md`, `docs/scout-todo.md`, and `config/scout/README.md`.

## Store discovery: the catalog grows on its own

```bash
higgs discover                 # search for new stores, vet the queue, add and scrape the good ones
higgs discover --no-scrape     # add them, but leave the first full scrape to the nightly job
higgs stores candidates        # the queue: domain, status, reason
higgs stores approve newshop.ge   # approval: manual -> add a store that passed vetting
```

1. **Discovery:** new `.ge` domains come from web-search results (the queries in `config/discovery.yaml`, when ddgs works) and from the web page's "Know a store we're missing?" box.
2. **Vetting:** a candidate must pass every check:
   - robots.txt allows us, and there's no bot challenge (never bypassed);
   - at least 40 product URLs;
   - on a 40-page sample: ≥ 80% of pages have product JSON-LD, ≥ 90% of prices are in GEL, ≥ 70% of products are in tech categories, ≤ 20% of fetches fail.

   The thresholds are in `config/discovery.yaml`.
3. **Onboarding:** passing stores are added to `config/stores.yaml` and fully scraped. With `approval: auto` (default) that happens at once; with `approval: manual` it waits for `higgs stores approve <domain>`. Failures are recorded with the reason.

Every decision is logged in `docs/stores.md` under "Store discovery log".

## Scheduled jobs

| Job | When | Script | What it does |
|---|---|---|---|
| Catalog refresh | every night 02:30 | `deploy/nightly.sh` | fresh scrape, thumbnails, Cloudflare photo upload, exchange rates, reclassification, local classification, regrouping, search indexing, and coverage |
| Store discovery | Sundays 01:00 | `deploy/weekly-discover.sh` | `discover`, then `index` |

The two share a lock (`data/jobs.lock`), so they never run at the same time. Both are heavy on the CPU, which is why they run at night.

**systemd (recommended on Ubuntu):** user timers, no root needed.

```bash
./deploy/install-timers.sh            # install and start both timers
systemctl --user list-timers 'higgs-*'
loginctl enable-linger $USER          # optional: also run when you're logged out
./deploy/install-timers.sh --remove   # uninstall
```

`Persistent=true`: a job missed while the laptop was off or asleep runs as soon as the timer is active again: after waking up, or after the next login (at boot, with `enable-linger`). A catch-up of the nightly job then runs while you use the laptop; it has lower CPU priority (`Nice=10`), but Ollama doesn't, so AI answers are slower until it finishes. Logs go to `data/logs/nightly.log` and `data/logs/discover.log`.

**cron (alternative):** run `crontab -e` and add (with your project path):

```cron
30 2 * * *  /path/to/AI_Agent/deploy/nightly.sh         >> /path/to/AI_Agent/data/logs/nightly.log 2>&1
0 1 * * 0   /path/to/AI_Agent/deploy/weekly-discover.sh >> /path/to/AI_Agent/data/logs/discover.log 2>&1
```

Cron doesn't catch up on jobs missed during sleep.

## Hosted setup

The app can run on Render while the local catalog is packaged into `seed/catalog.db.gz`:

```bash
higgs seed
```

Render can deploy the FastAPI app as a web service. The project start command is:

```bash
uvicorn higgs_agent.web.app:create_app --factory --host 0.0.0.0 --port $PORT
```

Set the repository root so the app can find `config/`, `seed/`, and the deployed catalog. On Render, the build should unpack `seed/catalog.db.gz` into `data/catalog.db` before the web service starts. The build copies the seed into `data/catalog.db`. The hosted process disables semantic search with `SEMANTIC_SEARCH=0`, uses Gemini through `LLM_PROVIDER=google_genai`, and serves anonymous-session history only.

Recommended hosted environment variables:

- `LLM_PROVIDER=google_genai`
- `LLM_MODEL=<available Gemini model>`
- `GOOGLE_API_KEY=<key>`
- `SEMANTIC_SEARCH=0`
- `IMAGES_BASE_URL=<higgs-images Worker URL>`
- `HIGGS_ROOT=/opt/render/project/src`

Render restarts can replace the writable disk, so this deployment should use `seed/catalog.db.gz` as the catalog source instead of relying on a locally scraped database. Product photo uploads are served by Cloudflare R2/Workers; configure `IMAGES_UPLOAD_TOKEN` locally when pushing photos and `IMAGES_BASE_URL` on the hosted service.

For production security, the app:

- limits chat turns and concurrent streams;
- scopes conversation history to an anonymous browser session;
- limits user text and thread IDs;
- allows only approved store hosts for live checks and web-search pages;
- verifies Cloudflare visitor IP headers only from Cloudflare address ranges;
- sends generic browser errors instead of provider or store error details.

The Cloudflare Worker in `workers/images/` stores 160 px and 320 px WebP thumbnails in R2. It serves them at `/img/<key>/<width>.webp`; it does not resize originals. Setup and deployment are documented in `workers/images/README.md`.

## Known limitations

- **Web search is unreliable:** DuckDuckGo rejects ddgs' requests (HTTP 202), Brave rate-limits (429) and Mojeek blocks (403). ddgs's `auto` mode then relies mostly on Yahoo, which answers only part of the time.
- **Stores without structured data** may use CSS selectors or the LLM fallback. electroholic.ge is JavaScript-only and veli.store may need to recover from maintenance mode before it can be ingested.
- **Slow local AI:** a laptop CPU takes about 20-60 seconds for a complete agent answer. While `higgs index` or `higgs classify --local` runs, searches skip the meaning-based list after 3 s instead of waiting.
- **Cross-store grouping is conservative:** strong matching rules are used before joining listings, so differently described variants may appear as separate cards.
