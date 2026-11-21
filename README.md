# higgs-agent

A shopping assistant for Georgian online tech stores (Higgs AI agent course). Describe what you need in Georgian or English; it searches a catalog scraped from Georgian stores, falls back to a live web search, and shows matching products with price, store and link.

- **Scraper:** one generic pipeline for every store (sitemaps + schema.org JSON-LD). Adding a store means adding its domain to `config/stores.yaml`.
- **Demo:** `higgs find`, a catalog search with web fallback and an optional local-AI summary.
- **Next:** semantic search (M2) and a LangGraph agent (M3). See `CLAUDE.md`, the spec in `docs/agent_spec.json`, and the per-store status in `docs/stores.md`.

## Setup

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

Optional:

- `.env` with `HIGGS_CONTACT=<your email>`: sent in the scraper's User-Agent so store owners can reach you.
- `.env` with `ANTHROPIC_API_KEY`: used for the scraper's LLM fallback (`higgs scrape` without `--no-llm`).
- `ollama pull qwen3:8b` (about 5 GB): for `--ai` recommendations, run locally on the CPU. [Ollama](https://ollama.com) must be running.

## Demo

```bash
./run.sh "RTX 4060"                     # catalog matches
./run.sh "RTX 4060 under 1500 GEL"      # with a budget (also "1500 ლარამდე")
./run.sh "KF568C34BWEAK2-32"            # exact part number
./run.sh "ESP32 development board"      # not in the catalog -> web search
./run.sh "RTX 4060" --ai                # plus a short recommendation from qwen3:8b
./run.sh "RTX 4060" --no-web            # catalog only
```

`run.sh` activates `.venv` and passes its arguments to `higgs find`. The output is a table:

```
Catalog: 1 good match(es), 1 exact part-number match(es)

Name                                              Price (GEL)  Store      In stock  URL                    Source
------------------------------------------------  -----------  ---------  --------  ---------------------  -------
Kingston FURY Beast White RGB 32GB (2x16GB) DDR…     2,299.00  pcshop.ge  yes       https://pcshop.ge/...  catalog
```

**How it decides:**

1. It searches the catalog. Exact part numbers come first; otherwise a product must contain every keyword.
2. With no good match, it runs a web search (ddgs, restricted to `site:.ge`) and reads the top 3 Georgian store pages with the scraper's JSON-LD extractor. Web results are marked `web`: their price and stock come live from the store page and aren't verified by us.
3. If the web search fails or finds nothing, it prints `web search unavailable (reason)` and shows the closest catalog products, if any.
4. `--ai` asks the local qwen3:8b for 3–5 sentences that may use only the products in the table.

## Other commands

```bash
higgs scrape --store pcshop.ge --limit 40 --no-llm   # sample a store
higgs scrape --store pcshop.ge --no-llm              # whole store
higgs scrape --no-llm                                # every enabled store
higgs stores                                         # per-store status table
pytest                                               # offline tests (pytest -m live: real sites)
```

Stores are scraped at 1 request per second each. Different stores can run in parallel as separate processes, e.g. one `higgs scrape --store <domain> --no-llm &` per store.

## Known limitations

- **Unreliable web search:** DuckDuckGo currently rejects ddgs' requests (HTTP 202), Brave rate-limits (429) and Mojeek blocks (403). ddgs's `auto` mode then relies mostly on Yahoo, which answers only part of the time, so web search often reports "web search unavailable".
- **Products without structured data:** stores without JSON-LD (itworks.ge, pclion.ge, veli.store) need the LLM fallback. dac.ge loads its prices with JavaScript.
- **`--ai` needs the model:** it only works once `qwen3:8b` is pulled.
