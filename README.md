# higgs-agent

A parts finder for Georgian online tech stores (Higgs AI agent course). Describe what you need in Georgian or English. It searches a catalog scraped from Georgian stores, tolerates typos and vague requests, compares prices across stores, and falls back to a live web search.

- **Scraper:** one generic pipeline for every store (sitemaps + schema.org JSON-LD). Adding a store means adding its domain to `config/stores.yaml`.
- **Search:** keywords, typo correction, Georgian–English synonyms, substring and meaning-based matches, merged with reciprocal rank fusion. Exact part numbers always come first.
- **Web page:** `./run.sh web`. Catalog results at once, web results and a local-AI recommendation streamed in after.
- **CLI:** `./run.sh "<request>"` (`higgs find`).
- **Next:** the LangGraph agent (M3). See `CLAUDE.md`, the spec in `docs/agent_spec.json`, per-store status in `docs/stores.md`, and catalog coverage in `docs/coverage.md`.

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

- **Search:** type a request, or click an example chip. Budgets in the request work in both languages: "under 2000 GEL", "2000 ლარამდე".
- **Results:** one card per product with a row per store; the cheapest store is highlighted. Each store name links to its product page, and each card says when its prices were checked.
- **Filters:** category, price range, in stock only, store; sort by relevance or price.
- **From the web (not verified):** appears only when the catalog has no good match. Prices there come live from store pages.
- **AI pick:** qwen3 on this computer (about a minute). It may cite only the products shown, as [1], [2], …, and the first cited product gets an "AI pick" badge.
- **ქა / EN:** switches the interface language.
- **"Know a store we're missing?":** queues a domain for automatic vetting (`higgs discover`).

## CLI demo

```bash
./run.sh "RTX 5060 under 2000 GEL"     # catalog matches within a budget
./run.sh "ვიდეო ბარათი 2000 ლარამდე"   # the same in Georgian
./run.sh "arduno uno"                  # typo -> 'Did you mean "arduino uno"?'
./run.sh "BC547 transistor"            # exact part number first
./run.sh "cheap graphics card for gaming" --ai   # plus a short qwen3 recommendation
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

## Known limitations

- **Web search is unreliable:** DuckDuckGo rejects ddgs' requests (HTTP 202), Brave rate-limits (429) and Mojeek blocks (403). ddgs's `auto` mode then relies mostly on Yahoo, which answers only part of the time.
- **Stores without structured data** (itworks.ge, pclion.ge, veli.store) need the LLM fallback, which waits for a working Anthropic key. electroholic.ge is JavaScript-only.
- **Slow local AI:** a laptop CPU takes about a minute per recommendation. While `higgs index` or `higgs classify --local` runs, searches skip the meaning-based list after 3 s instead of waiting.
- **Cross-store grouping is conservative:** it needs the same brand and manufacturer part number, so the same product listed differently in two stores shows up as two cards.
