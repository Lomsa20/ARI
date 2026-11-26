# ARI

ARI (package `higgs-agent`) is a shopping agent for Georgian online tech stores (Higgs AI agent course). Describe what you need in Georgian or English. It searches a catalog scraped from Georgian stores, tolerates typos and vague requests, compares prices across stores, and falls back to a live web search.

- **Scraper:** one generic pipeline for every store (sitemaps + schema.org JSON-LD). Adding a store means adding its domain to `config/stores.yaml`.
- **Search:** keywords, typo correction, Georgian–English synonyms, substring and meaning-based matches, merged with reciprocal rank fusion. Exact part numbers always come first.
- **Web page:** `./run.sh web`. Catalog results at once; then an AI agent (qwen3 on this computer) decides whether to search the web, checks the live price of its pick, and recommends it. Each step shows as it happens.
- **CLI:** `./run.sh "<request>"` (`higgs find`), and `./run.sh ask "<request>"` (`higgs ask`) for the agent.
- **Next:** multi-turn chat with memory (rest of M3). See `CLAUDE.md`, the spec in `docs/agent_spec.json`, per-store status in `docs/stores.md`, and catalog coverage in `docs/coverage.md`.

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
- `ANTHROPIC_API_KEY`: the scraper's LLM fallback for stores without JSON-LD (`higgs scrape` without `--no-llm`).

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
- **Browse** (`/browse`): plain search and filters, instant, with no AI: every category, "In stock only", sort by price (both ways) or newest, grid or list. "Ask the agent" sends the same search to Results.
- **ქარ / EN:** switches the interface language.
- **"Know a store we're missing?":** queues a domain for automatic vetting (`higgs discover`).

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
higgs coverage                                    # docs/coverage.md: products per category per store
higgs reclassify                                  # re-run the category rules (no fetching)
higgs classify --local                            # qwen3 categorizes what's left in "other" (hours; run overnight)
higgs index                                       # refresh the search indexes (only changed products)
higgs eval                                        # search quality on eval/queries.yaml -> eval/results.md
pytest                                            # offline tests (pytest -m live: real sites)
```

Stores are scraped at 1 request per second each (slower if robots.txt asks). Different stores can run in parallel as separate processes.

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
| Price refresh | every night 02:30 | `deploy/nightly.sh` | fresh re-scrape of every enabled store (parallel, polite), `reclassify`, `classify --local`, `index`, `coverage` |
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

## Known limitations

- **Web search is unreliable:** DuckDuckGo rejects ddgs' requests (HTTP 202), Brave rate-limits (429) and Mojeek blocks (403). ddgs's `auto` mode then relies mostly on Yahoo, which answers only part of the time.
- **Stores without structured data** (itworks.ge, pclion.ge, veli.store) need the LLM fallback, which waits for a working Anthropic key. electroholic.ge is JavaScript-only.
- **Slow local AI:** a laptop CPU takes about a minute per recommendation. While `higgs index` or `higgs classify --local` runs, searches skip the meaning-based list after 3 s instead of waiting.
- **Cross-store grouping is conservative:** it needs the same brand and manufacturer part number, so the same product listed differently in two stores shows up as two cards.
