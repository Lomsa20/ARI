"""Project settings: paths, model names, limits, and the store list.

Every other module reads its settings from here, so switching the LLM (Claude Haiku ->
Claude Sonnet or a local Ollama model) or changing a limit is a one-line edit in this file.

Secrets (ANTHROPIC_API_KEY, TAVILY_API_KEY) and the User-Agent contact address
(HIGGS_CONTACT) live in .env, which python-dotenv loads below. This file never contains
keys or addresses.

Pipeline position: used by every stage (scrape -> catalog -> search -> agent).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

if TYPE_CHECKING:  # only for type hints; avoids importing LangChain when it isn't needed
    from langchain_core.language_models import BaseChatModel

# Copy the variables from .env into os.environ. Variables already set in the shell win.
load_dotenv()

# LangSmith tracing stays off unless turned on in .env, as in the course examples.
os.environ.setdefault("LANGSMITH_TRACING", "false")

# ===== Paths =====


def _find_root() -> Path:
    """The repo root (config/, seed/, data/): HIGGS_ROOT if set; else two folders above
    this file (src/higgs_agent/config.py, an editable install or a checkout); else the
    current folder. The last case is a plain `pip install .` (Render, 2026-11-26): the code
    then lives in site-packages, two folders above it is the Python library folder, and
    the server would have opened an empty catalog there ("0 found" for everything)."""
    if os.getenv("HIGGS_ROOT"):
        return Path(os.environ["HIGGS_ROOT"]).resolve()
    beside = Path(__file__).resolve().parents[2]
    if (beside / "config" / "stores.yaml").exists():
        return beside
    return Path.cwd()  # Render starts the server in the repo folder


ROOT = _find_root()
# HIGGS_DATA_DIR moves the data folder (catalog, caches, thumbnails); unset = data/ in the
# repo. Used to try the hosted setup (Render) on a copy without touching data/.
DATA_DIR = Path(os.getenv("HIGGS_DATA_DIR") or ROOT / "data")  # gitignored
DB_PATH = DATA_DIR / "catalog.db"  # SQLite catalog (catalog/db.py)
RAW_DIR = DATA_DIR / "raw"  # cached pages: data/raw/<domain>/<hash>.html.gz
LOG_DIR = DATA_DIR / "logs"
STORES_FILE = ROOT / "config" / "stores.yaml"
STORES_REPORT = ROOT / "docs" / "stores.md"  # status table written by scrapers/pipeline.py
COVERAGE_REPORT = ROOT / "docs" / "coverage.md"  # written by catalog/coverage.py
SYNONYMS_FILE = ROOT / "config" / "synonyms.yaml"  # Georgian <-> English search synonyms
CHROMA_DIR = DATA_DIR / "chroma"  # vector index (search/vectors.py), built by `higgs index`

# ===== LLM =====
# The cloud model (the scraper's LLM fallback and classification; the agent when hosted).
# From the environment, so the hosted copy switches without a code change: on Render
# LLM_PROVIDER=google_genai, LLM_MODEL=gemini-2.5-flash and GOOGLE_API_KEY (passed to the
# Gemini client by make_chat_model; the same name in .env, .env.example and on Render). Unset, as locally: Claude Haiku, as before. One-line switches:
# ("anthropic", "claude-sonnet-5-5") for a stronger model, ("ollama", "qwen3:8b") local.
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "anthropic")
LLM_MODEL = os.getenv("LLM_MODEL", "claude-haiku-5-5")
# The agent (web page, `ask`, `chat`, `find --ai`) runs on the local Ollama model unless
# LLM_PROVIDER is set in the environment (to anything but "ollama"): then on that
# provider, e.g. Gemini on Render (ai_pick.make_agent_llm).
AGENT_LOCAL = os.getenv("LLM_PROVIDER", "ollama") == "ollama"
# Time limits per provider (security review, 2026-11-26: 7 of 20 logged chat turns ended
# in the "simple pick" because the agent loop passed its 40 s limit):
#   - a hosted model call (Gemini): HOSTED_TIMEOUT_S per try and HOSTED_RETRIES retry, so
#     one call can't take more than ~30 s, even with the free tier's 503s;
#   - the agent's model loop: qwen3:8b on the laptop CPU needs 18-55 s for its 2 model
#     calls, so 60 s; Gemini answers in a few seconds, so 45 s covers one slow retry.
HOSTED_TIMEOUT_S = 15
HOSTED_RETRIES = 1
AGENT_LOOP_S = 60 if AGENT_LOCAL else 45
# Explicit output cap. Without it, langchain-anthropic uses the model's maximum (128K tokens).
LLM_MAX_TOKENS = 4096
# How much Claude thinks before answering (Anthropic's output_config.effort). "low" is enough
# for extraction and classification and keeps cost and latency down.
LLM_EFFORT = "low"

# ===== Scraping =====
REQUEST_DELAY_S = 1.0  # at most 1 request per second per store (politeness rule)
REQUEST_TIMEOUT_S = 15
MAX_RETRIES = 3  # on 429, 5xx and timeouts; bot challenges are never retried
LLM_PAGES_PER_STORE = 200  # cost cap: LLM extractions per store per run
CLASSIFY_BATCH_SIZE = 40  # product names per LLM category-classification call
# Smaller batches for the local qwen3:8b (`higgs classify --local`): an 8B model keeps a
# 20-item numbered list straight more reliably, and one batch takes ~1-2 minutes on a CPU.
LOCAL_CLASSIFY_BATCH_SIZE = 20


# ===== `higgs find` (catalog search + web fallback + optional local AI summary) =====
FIND_LIMIT = 10  # products shown in the results table
# Web search fallback with the ddgs package (no API key). On by default; `--no-web` or
# False here turns it off.
WEB_SEARCH_ENABLED = True
WEB_SEARCH_TIMEOUT_S = 20  # total seconds we wait for the search engines
WEB_SEARCH_PAGES = 3  # Georgian store pages fetched from the top search results
# Local model for `higgs find --ai` (runs in Ollama; `ollama pull qwen3:8b` once).
# ===== Search (search/hybrid.py) =====
EMBED_MODEL = "nomic-embed-text"  # Ollama embedding model; ~20 products/s on a laptop CPU
# SEMANTIC_SEARCH=0 turns the meaning-based list off: keyword and substring search only,
# no Ollama, and chromadb / langchain_ollama are never imported (RAM on Render). Default on.
SEMANTIC_SEARCH_ENABLED = os.getenv("SEMANTIC_SEARCH", "1") == "1"
RRF_K = 60  # reciprocal rank fusion constant (the usual value from the RRF paper)
# Seconds a search waits for the request's embedding. Ollama answers in ~0.03 s when idle,
# but queues the request behind a running `higgs index` or `classify --local`; the search
# then goes on without the meaning-based list instead of stalling.
SEMANTIC_TIMEOUT_S = 3.0
TYPO_MIN_SCORE = 80  # rapidfuzz ratio (0-100) a correction must reach: "arduno"/"arduino" = 92

# ===== Local AI pick (find.py, web/app.py) =====
LOCAL_LLM_MODEL = "qwen3:8b"
OLLAMA_URL = os.getenv("OLLAMA_HOST", "http://localhost:11434")
# Measured on the laptop CPU (2026-11-23): prompt ~35-40 tokens/s, answer ~7 tokens/s,
# so prompt size and answer length decide the wait. 5 products in compact form (~240
# prompt tokens) and a 2-sentence answer: ~18 s instead of ~45 s.
AI_PRODUCTS = 5  # products the AI may recommend from (the first cards / table rows)
# Answer cap. Measured 2-sentence answers (qwen3:8b, 12 queries): English 28-66 tokens,
# Georgian 145-235 (Georgian script costs more tokens per word). 260 never cuts a
# Georgian answer mid-sentence; English answers stop long before it on their own.
AI_MAX_TOKENS = 260
# How long Ollama keeps the model in memory after a request (its default is 5 minutes).
# Reloading qwen3:8b after an idle pause costs ~4 s; 30 minutes covers a testing session.
LOCAL_LLM_KEEP_ALIVE = "30m"

# The "usually about N s" hint on the web page (web/timings.py): the median of the last
# AI_TIMES_KEPT AI answers, kept in AI_TIMES_FILE. Until there are any: AI_TIME_START_S,
# the agent's median on the 12 eval queries (35.4 s, laptop CPU, 2026-11-23).
AI_TIMES_FILE = DATA_DIR / "ai_pick_times.json"
AI_TIMES_KEPT = 20
AI_TIME_START_S = 35.0


def user_agent() -> str:
    """Return the User-Agent header sent to every store.

    It names the project and, if HIGGS_CONTACT is set in .env, a contact address so a
    store owner can reach us. The address is never written in code or config.
    """
    contact = os.getenv("HIGGS_CONTACT", "").strip()
    if contact:
        return f"higgs-agent/0.1 (student project; contact: {contact})"
    return "higgs-agent/0.1 (student project)"


def make_chat_model(max_tokens: int | None = None) -> BaseChatModel:
    """Build the chat model named in this file (LLM_PROVIDER, LLM_MODEL) with LangChain's
    init_chat_model, as in the course examples.

    Per provider:
      - anthropic: no `temperature` (Claude Haiku 5.5 rejects any non-default sampling
        value, HTTP 400); `effort` instead, which controls how much the model thinks;
      - google_genai (Gemini): no Anthropic parameters; temperature 0 (repeatable);
        Flash models' thinking switched off (thinking_budget=0: thinking tokens count
        against the output cap and add seconds; Pro models can't switch it off);
        HOSTED_RETRIES retry and a HOSTED_TIMEOUT_S timeout, so a free-tier rate limit
        can't hang a request;
      - others (ollama): temperature 0.
    max_tokens: the output cap (default LLM_MAX_TOKENS); the agent passes its own small cap.

    Returns a LangChain chat model. Callers use `.with_structured_output(...)` on it.
    Nothing is sent over the network until the model is invoked.
    """
    # Imported here so scraping without the LLM fallback doesn't load LangChain at all.
    from langchain.chat_models import init_chat_model

    cap = max_tokens or LLM_MAX_TOKENS  # an explicit output cap for every provider
    if LLM_PROVIDER == "anthropic":
        return init_chat_model(
            LLM_MODEL,
            model_provider="anthropic",
            max_tokens=cap,
            effort=LLM_EFFORT,
        )
    if LLM_PROVIDER == "google_genai":
        gemini: dict = {
            "temperature": 0, "max_output_tokens": cap,
            "max_retries": HOSTED_RETRIES, "timeout": HOSTED_TIMEOUT_S,
        }  # fmt: skip
        if "flash" in LLM_MODEL:
            gemini["thinking_budget"] = 0
        # The key's one name: GOOGLE_API_KEY (.env locally, Render's environment hosted).
        # Passed explicitly, so the client's other name (GEMINI_API_KEY) is never used.
        if os.getenv("GOOGLE_API_KEY"):
            gemini["google_api_key"] = os.environ["GOOGLE_API_KEY"]
        return init_chat_model(LLM_MODEL, model_provider="google_genai", **gemini)
    # Local models (Ollama) accept temperature, so pin it to 0 for repeatable output.
    return init_chat_model(LLM_MODEL, model_provider=LLM_PROVIDER, temperature=0)


# ===== Store list (config/stores.yaml) =====
class ExtractRules(BaseModel):
    """CSS selectors that read a product from a store's HTML (scrapers/selectors.py).

    For stores without schema.org JSON-LD (itworks.ge, pclion.ge): free, fast and the same
    every night, unlike the LLM fallback. Each value is a CSS selector; the first matching
    element's text counts, or with "selector@attr" its attribute (e.g.
    "#product [data-value]@data-value"). Only `name` and `price` are required.
    """

    name: str = Field(description="Selector of the product name, e.g. 'h1'")
    name_strip: str | None = Field(
        None, description="Regex removed from the name, e.g. a category prefix '^[^:]{1,40}:\\s*'"
    )
    price: str = Field(description="Selector of the current price (text or @attribute)")
    old_price: str | None = Field(None, description="Selector of the crossed-out price")
    currency: str = Field("GEL", description="Currency of the prices (stores here show ₾)")
    in_stock: str | None = Field(None, description="Selector present only when in stock")
    out_of_stock: str | None = Field(
        None, description="Selector present only when out of stock (checked after in_stock)"
    )
    condition: str | None = Field(None, description="Selector of the condition text (new/used)")
    sku: str | None = Field(None, description="Selector of the store's article code")
    brand: str | None = Field(None, description="Selector of the brand")
    image: str | None = Field(None, description="Selector of the main product image (@src/@href)")
    breadcrumbs: str | None = Field(
        None, description="Selector of the breadcrumb links (all count)"
    )
    description: str | None = Field(None, description="Selector of the description text")


class StoreConfig(BaseModel):
    """One entry of config/stores.yaml. Only `domain` is required."""

    domain: str = Field(description="Store domain without 'www.', e.g. 'pcshop.ge'")
    enabled: bool = Field(True, description="False = never scraped")
    sitemap: str | list[str] = Field(
        "auto", description="'auto' = find sitemaps via robots.txt and common paths; else URL(s)"
    )
    notes: str = Field("", description="Free text shown in docs/stores.md")
    status: str | None = Field(
        None, description="Known status of a disabled store, shown in docs/stores.md"
    )
    delay: float = Field(
        REQUEST_DELAY_S, description="Seconds between requests; a larger Crawl-delay wins"
    )
    lang: str = Field("en", description="Preferred language when the store has several")
    mixed: bool = Field(
        False, description="General store or marketplace: keep only tech-category products"
    )
    exclude: str | None = Field(None, description="Regex of out-of-scope URLs for this store")
    product_url_pattern: str | None = Field(
        None, description="Regex: only URLs matching it are product pages"
    )
    start_urls: list[str] = Field(
        default_factory=list, description="Category pages to crawl when there is no sitemap"
    )
    title_name: str | None = Field(
        None,
        description=(
            "Regex on the page's og:title whose first group is the product name, for "
            "stores whose JSON-LD names are bare codes"
        ),
    )
    extract: ExtractRules | None = Field(
        None, description="CSS selectors for stores without JSON-LD (scrapers/selectors.py)"
    )
    url_categories: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "URL path regex -> 'category' or 'category/subcategory', for stores whose URLs "
            "encode the product type; used when breadcrumb and name rules find nothing"
        ),
    )

    @field_validator("domain")
    @classmethod
    def _clean_domain(cls, value: str) -> str:
        """Accept 'https://www.x.ge/' too: store the bare domain 'x.ge'."""
        value = value.strip().lower().removeprefix("https://").removeprefix("http://")
        return value.strip("/").removeprefix("www.")

    @field_validator("url_categories")
    @classmethod
    def _check_url_categories(cls, value: dict[str, str]) -> dict[str, str]:
        """Fail at load time on a category typo; imported here to keep config import-light."""
        from higgs_agent.catalog.categories import check_category_target

        for target in value.values():
            check_category_target(target)
        return value

    @property
    def base_url(self) -> str:
        """Home page URL, e.g. 'https://pcshop.ge'."""
        return f"https://{self.domain}"


def load_stores(path: Path = STORES_FILE) -> list[StoreConfig]:
    """Read config/stores.yaml and return its entries in file order.

    An entry can be a mapping ({domain: ..., enabled: ...}) or just a domain string.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [
        StoreConfig(domain=entry) if isinstance(entry, str) else StoreConfig(**entry)
        for entry in data.get("stores", [])
    ]


def select_stores(domains: list[str] | None, path: Path = STORES_FILE) -> list[StoreConfig]:
    """Pick stores to run.

    With no domains: every enabled store in config/stores.yaml. With domains: those stores,
    even if disabled (an explicit request wins), and unknown domains with default settings
    so a new store can be tried before it is added to the file.
    """
    stores = load_stores(path)
    if not domains:
        return [s for s in stores if s.enabled]
    by_domain = {s.domain: s for s in stores}
    selected = []
    for name in domains:
        wanted = StoreConfig(domain=name)  # normalizes "www.x.ge" -> "x.ge"
        selected.append(by_domain.get(wanted.domain, wanted))
    return selected
