# higgs-agent

A shopping agent for Georgian online tech stores (Higgs AI agent course). Describe what you
need in Georgian or English; the agent finds matching products across stores, compares
prices, and recommends the best options with links.

Status: milestone M1 (generic scraper) is done; search (M2) and the LangGraph agent (M3)
come next. Architecture, conventions and the roadmap are in `CLAUDE.md`; the full spec is
`docs/agent_spec.json`; per-store results are in `docs/stores.md`.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

Create `.env` with `ANTHROPIC_API_KEY` (LLM fallback and, later, the agent), optionally
`HIGGS_CONTACT` (contact address sent in the scraper's User-Agent) and, from M4,
`TAVILY_API_KEY`.

## Commands so far

```bash
higgs scrape --store pcshop.ge --limit 40   # sample a store (spread over the whole catalog)
higgs scrape --store pcshop.ge              # full store
higgs scrape                                # every enabled store in config/stores.yaml
higgs stores                                # per-store status table
pytest                                      # offline test suite (pytest -m live: real sites)
```

Adding a store: add its domain to `config/stores.yaml` and run `higgs scrape --store <domain>`.
