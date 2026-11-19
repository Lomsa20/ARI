# CLAUDE.md

Guidance for Claude Code when working in this repository.

## What this is

A course project (Higgs): an AI shopping agent for Georgian online tech stores. A user describes what they need in plain language ("a cheap 1 TB NVMe for a laptop", "10× BC547 transistors and a breadboard"), and the agent recommends matching products with price, store and link.

Coverage: IT and electronics broadly. That means PC parts, peripherals, dev boards, cables, and discrete components such as transistors, resistors and ICs. Index as many Georgian stores as possible.

Constraints: solo developer, under a month. Prefer simple, working, demo-able code over abstraction. Ship a vertical slice early (1 store → catalog → search → agent → CLI), then add stores.

## Architecture

```
store sites ──► scrapers/<store>.py ──► normalize ──► catalog (SQLite)
                                                        │
                                       embed (Ollama nomic-embed-text)
                                                        ▼
                                              vector index (on disk)
                                                        │
user ──► agent loop (LLM via thin interface) ──► tools: search / filter / compare / get_product
                       │
         ClaudeLLM (claude-haiku-5-5)  |  OllamaLLM (qwen3:8b)
```

1. **Scrapers**: one module per store. Each implements the same interface and yields `Product` records. Store-specific parsing stays inside the store's module.
2. **Catalog**: SQLite, using the normalized schema below. Upsert on `(store, url)`. Keep `scraped_at` so stale or out-of-stock items can be filtered.
3. **Embeddings**: computed locally through Ollama with `nomic-embed-text`. Embed a text built from name, category and key specs, not the raw HTML. Re-embed only new or changed products (hash the embed text).
4. **Agent**: the LLM gets the user request and calls tools (`search_products`, `filter_products`, `compare_products`, `get_product`). It answers only from tool results and never invents products, prices or URLs.
5. **LLM interface**: `agent/llm/base.py` defines one small protocol, roughly `chat(messages, tools) -> (text, tool_calls)`. Each backend is an adapter behind it. The agent loop must not import `anthropic` or `ollama` directly.

### Normalized product schema

| field | type | notes |
|---|---|---|
| `id` | str | stable hash of `store + url` |
| `name` | str | as shown on the site (Georgian or English) |
| `price` | float | GEL. Store the current price; a sale price goes in `old_price` |
| `old_price` | float \| None | |
| `currency` | str | `"GEL"` |
| `store` | str | slug, e.g. `"alta"` |
| `url` | str | absolute product URL |
| `category` | str | mapped to *our* taxonomy (see `catalog/categories.py`), with the raw store category kept in `specs["_raw_category"]` |
| `specs` | dict (JSON) | key/value pairs, keys normalized where cheap (`capacity_gb`, `socket`, `package` …) |
| `in_stock` | bool \| None | None = unknown |
| `scraped_at` | datetime | UTC |

Validate it with a Pydantic model (`catalog/models.py`). Scrapers must emit that model and nothing else.

## Tech stack

- Python 3.11+, Linux. Dependencies in `pyproject.toml`; use a local `.venv`.
- Scraping: `httpx` + `selectolax` (or BeautifulSoup). Use Playwright only for stores that need JavaScript rendering.
- Storage: SQLite (`data/catalog.db`). Vectors: numpy arrays or `sqlite-vec`. The catalog is small, so brute-force cosine similarity is fine.
- Local models: Ollama at `http://localhost:11434` (`ollama pull nomic-embed-text`, `ollama pull qwen3:8b`).
- Cloud LLM: the `anthropic` Python SDK, model **`claude-haiku-5-5`**.
- CLI: `typer`. A UI (Streamlit or Gradio) is optional and only gets added once the CLI works.

## Claude API notes (claude-haiku-5-5)

- Create the client with `anthropic.Anthropic()`, which reads `ANTHROPIC_API_KEY` from the environment. Load `.env` with `python-dotenv` at startup. Never hardcode keys.
- Implement the agent with tool use: a manual `while stop_reason == "tool_use"` loop inside `ClaudeLLM`, so it maps cleanly onto the shared interface. Return **all** `tool_result` blocks for one turn in a single user message. A failed tool returns `is_error: true` instead of being dropped.
- Set `strict: true` on tool definitions, which needs `additionalProperties: false` and `required`. Parse tool inputs as JSON; never string-match them.
- Thinking is adaptive and on by default on Haiku 5.5, and effort defaults to `medium`. Set `output_config={"effort": ...}` explicitly; `low` is usually enough here. Do not send `budget_tokens`, `temperature`, `top_p` or `top_k` (they return 400).
- No assistant prefill (400). Control output format through the system prompt or structured outputs.
- Always check `stop_reason`, including `refusal` and `max_tokens`, before reading `content`.
- Cache the stable system prompt and tool list with `cache_control`. Keep anything volatile, such as dates, out of the system prompt.
- Use `max_tokens` of about 4000 for a recommendation turn.

## Ollama / qwen3:8b notes

- `OllamaLLM` uses Ollama's `/api/chat` with `tools`. qwen3 is weaker at multi-step tool use, so keep tool schemas small and flat, and cap the loop at about 6 iterations.
- qwen3 can emit `<think>…</think>`; strip it before showing output.
- `nomic-embed-text` works best with task prefixes: `search_document: ` for products and `search_query: ` for queries. It is English-centric, so Georgian-only product names will retrieve poorly. Mitigations: embed the specs and category too, and add keyword or BM25 search over names as a hybrid fallback.

## Scraping rules

- Respect `robots.txt` and each site's terms. Identify with a generic User-Agent. Rate-limit (about 1 request/sec per store) and cache raw HTML in `data/raw/` during development so parsers can be iterated without hitting the site again.
- Prefer a store's JSON or API endpoints, or the `application/ld+json` product data, over CSS selectors when they are available.
- Each scraper gets a fixture test: save one listing page and one product page into `tests/fixtures/<store>/` and assert on the parsed output.
- A broken scraper must not break the pipeline. Log the error, skip that store, and keep its old catalog rows.

## Repo layout

```
.
├── CLAUDE.md
├── README.md
├── pyproject.toml
├── .env.example            # ANTHROPIC_API_KEY=, OLLAMA_HOST=, LLM_BACKEND=claude|ollama
├── .gitignore
├── src/higgs_agent/
│   ├── config.py           # loads .env, settings (model names, paths, backend)
│   ├── catalog/
│   │   ├── models.py       # Product (Pydantic)
│   │   ├── categories.py   # our taxonomy + store→taxonomy mapping
│   │   └── db.py           # SQLite schema, upsert, queries/filters
│   ├── scrapers/
│   │   ├── base.py         # BaseScraper: iter_listing_urls(), parse_product(), run()
│   │   ├── http.py         # shared client: rate limit, retries, raw-HTML cache
│   │   └── <store>.py      # one file per store
│   ├── search/
│   │   ├── embeddings.py   # Ollama nomic-embed-text client
│   │   ├── index.py        # build/update vector index, cosine top-k
│   │   └── hybrid.py       # vector + keyword merge, then filters
│   ├── agent/
│   │   ├── llm/
│   │   │   ├── base.py     # LLM protocol + Message/ToolCall types
│   │   │   ├── claude.py   # ClaudeLLM (anthropic SDK, claude-haiku-5-5)
│   │   │   └── ollama.py   # OllamaLLM (qwen3:8b)
│   │   ├── tools.py        # tool schemas + implementations (call catalog/search)
│   │   ├── prompts.py      # system prompt
│   │   └── loop.py         # backend-agnostic agent loop
│   └── cli.py              # `scrape`, `index`, `ask`, `chat`
├── data/                   # gitignored: catalog.db, index, raw/
├── tests/
│   ├── fixtures/<store>/
│   ├── test_scrapers.py
│   ├── test_search.py
│   └── test_agent_tools.py
└── eval/
    └── queries.yaml        # ~20 realistic requests + expected categories/products
```

## Commands

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env              # then fill in ANTHROPIC_API_KEY

higgs scrape --store alta         # or --all
higgs index                       # embed new/changed products
higgs ask "budget 1TB NVMe for a laptop under 150 GEL"
higgs chat --backend ollama       # interactive, local model
pytest
```

## Conventions

- Type hints everywhere. `ruff` for lint and format.
- Every recommendation shown to the user includes price, store and URL taken from the catalog.
- Keep secrets in `.env` only (gitignored). `.env.example` lists the variable names with empty values.
- Don't commit `data/`.

## Suggested timeline (≈4 weeks)

1. **Week 1:** schema, SQLite, HTTP helper, and the first 2 scrapers with fixture tests.
2. **Week 2:** embeddings, the index, hybrid search, and the tools tested without an LLM.
3. **Week 3:** the LLM interface, the Claude and Ollama backends, the agent loop and the CLI. Write the eval queries.
4. **Week 4:** more stores, category mapping cleanup, and an optional UI, demo and write-up.
