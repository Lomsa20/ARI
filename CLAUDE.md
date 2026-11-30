# CLAUDE.md

Guidance for Claude Code in this repository. The full project spec is `docs/agent_spec.json` (v2.0); this file summarizes it and records the decisions made since. Read both before working.

## What this is

A course project (Higgs AI agent course): a shopping agent for Georgian online tech stores. The user describes what they need in plain language, in Georgian or English. The agent finds matching products across stores, compares prices, and recommends the best options with links.

- **Stores:** every Georgian online tech store that allows automated access. Adding a store means adding its domain to `config/stores.yaml`, not writing code.
- **Products:** PC parts and computers, peripherals, networking, cables, development boards, electronic components, power, tools; since 2026-11-21 also phones and accessories, printers and ink, gaming, audio and video, cameras and security (taxonomy in `catalog/categories.py`). `other` = in scope but unclassified; `out_of_scope` = clearly off-topic (lighting, wall sockets, keychains), kept but hidden from search and coverage stats.
- **Non-goals:** bypassing bot protection, checkout or payments, user accounts, hand-written per-store scrapers, a web UI before the CLI agent works.
- Solo project, under a month. Work milestone by milestone (bottom of this file).

## Rules for every session

- **Comment all code** by the rules in "Code comments" below. This is a course project and the author must be able to explain every line.
- Work milestone by milestone and **run `pytest` after each**. Keep this file and `docs/stores.md` current as you go.
- **Secrets:** never read or edit `.env` or `.env.example`; the user maintains both. Never print keys or put them in logs or error messages.
- The User-Agent contact address comes only from `HIGGS_CONTACT` in `.env`. Never write an address into code or config.
- **Tests never use the network** in the default run: HTTP, web search (ddgs) and LLM calls are faked (`tests/conftest.py`, `tests/test_web_search.py`). Live tests carry `@pytest.mark.live` and run only with `pytest -m live`.
- Never bypass bot protection: such stores are recorded as `blocked`.
- **LLM calls:** don't make live Anthropic calls until the user confirms the key works (as of 2026-11-20 it was rejected with 401). `higgs find --ai`, `higgs ask` and the web page use the local `qwen3:8b` (pulled by the user). `nomic-embed-text` is pulled (2026-11-21).
- **Heavy jobs** (`higgs classify --local`, a full re-index, full re-scrapes) never run while the user might be testing the app: they hog the CPU and Ollama. The user runs `higgs classify --local && higgs index` overnight.
- **Example chips** on the web page (`web/app.py` EXAMPLES) must return real matches: each is in `eval/queries.yaml` as type `chip` with `expect_good: true`, and a test checks the lists match.
- **Commits:** commit after every step that works, on the `find-demo` branch; never commit `data/`, `.env` or `.env.example`.

## Architecture

```
config/stores.yaml -> scrapers/pipeline.py -----------------------------> catalog (SQLite, data/catalog.db)
                       check_access -> discover -> fetch                     products, products_fts (FTS5),
                       -> extract_jsonld -> extract_llm_fallback             llm_cache, store_status
                       -> normalize -> store
                                                                             -> search (M2): FTS5 BM25 + Chroma
user -> agent (M3, LangGraph tool loop, qwen3:8b): agent <-> tools          vectors, fused with RRF
          (search_catalog | search_web | check_price; max 3 calls) -> answer (code)
```

Pipeline order everywhere: **scrape -> catalog -> search -> agent**.

## Scraping pipeline (`src/higgs_agent/scrapers/`)

`pipeline.run_store()` runs these steps for one store:

1. **check_access**: robots.txt and the home page. A bot challenge, robots.txt forbidding the whole site, or HTTP 401/403 makes the store `blocked`. A TLS, DNS or connection failure makes it `unreachable`.
2. **discover** (`discover.py`):
   - Sitemaps come from robots.txt; if those are missing or broken, it tries `/sitemap.xml` and other common paths. Sitemap indexes and `.xml.gz` files are followed, and only product child sitemaps are read when an index has them.
   - Out-of-scope sections and filtered listing URLs (`/vendor=apple/`) are dropped.
   - When a sitemap mixes page types, product URLs are recognized by URL shape (only if that covers at least 20% of the sitemap) or by sampling URL patterns.
   - One language version per product is kept: hreflang `en`, else `/en/`, deduplicated by product id.
   - With no sitemap at all, it falls back to a breadth-first crawl.
3. **fetch** (`http.py`, PoliteClient): see "Politeness" below. Pages are cached gzipped in `data/raw/<domain>/`; `--fresh` ignores the cache. Sitemaps are always fetched fresh.
4. **extract_jsonld** (`jsonld.py`), else the store's CSS selectors (`selectors.py`, `extract:` in stores.yaml; pages counted as structured, `source="html"`). `extract_product()` (JSON-LD, then selectors) is also what check_price, the live check and the web search use:
   - Reads schema.org Product data: `@graph`, offer lists, `AggregateOffer`, `priceSpecification` (pcshop.ge), and `ProductGroup` variants. With several Products on a page, it picks the one matching the page URL.
   - A Product is usable when it has a name and a price. An empty JSON-LD name falls back to `og:title`, `<h1>` or `<title>` (megatechnica.ge).
   - Specs come from 2-column spec tables, including grouped cells with `Key: value<br>` lines (pcshop.ge), and from `<dl>` lists.
5. **extract_llm_fallback** (`llm_extract.py`): only for pages without usable JSON-LD. It sends the trimmed page text (title, meta tags, breadcrumbs, main text up to 6,000 chars) through `with_structured_output(ExtractedProduct, method="json_schema")`. It is capped by `LLM_PAGES_PER_STORE` (200) real calls per store per run and cached by URL + content hash in `llm_cache`. After 3 LLM errors in a row, or any 401/403, the fallback is switched off for the run.
6. **normalize** (`catalog/normalize.py`, `catalog/categories.py`):
   - Prices: `'1 299,00 ₾'` becomes 1299.0. A non-GEL price is stored as null and logged.
   - Part numbers: shown form plus normalized form (uppercase, spaces and hyphens removed). Sizes (`64GB`, `2x16GB`) and standards (`DDR5`, `CL36`, `AX3000`) are excluded.
   - Brand and MPN come from JSON-LD, else from spec rows (Brand / Part Number / მწარმოებელი).
   - URLs lose tracking parameters.
   - Category (`map_category`): complete computers (all in one PC, AIO PC, მონობლოკი, store sections of desktops, or processor + memory + disk size in the title) are matched before CPU/GPU chip names; a breadcrumb level equal to the name is skipped (× counts as x).
   - Category details: an off-topic breadcrumb (furniture, "Electrical > Lighting", ...) makes it `out_of_scope`; else keyword rules on the store breadcrumb (deepest level first), then the name, then the store's `url_categories` codes, then the URL words. No match: an earlier LLM answer from `llm_cache` (also with `--no-llm`), else the LLM in batches of 40 (cached), else `other`.
   - Scope: specialist stores keep everything (off-topic marked `out_of_scope`); `mixed: true` stores drop `other` and `out_of_scope`.
7. **store**: `db.upsert()` by canonical URL, keeping the FTS5 index in sync.

Then the store's status is saved in `store_status`, and `docs/stores.md` is regenerated between its `stores-table` markers. Hand-written notes outside the markers are kept.

**Statuses:**

| Status | Meaning | Next run |
|---|---|---|
| `works` | at least 50% of fetched pages have usable JSON-LD | scraped |
| `needs_fallback` | fewer than 50%, or no product URLs found | scraped |
| `blocked` | bot challenge or robots.txt | skipped unless `--recheck` |
| `unreachable` | TLS, DNS or connection failure, with the reason in notes. A failure mid-run is first waited out (`OUTAGE_WAITS_S`, ~18 min: on 2026-11-21 our own network dropped and six stores failed in one minute); products already scraped are kept | retried |

**Politeness:**

- robots.txt is obeyed, including `*` wildcards (via protego).
- At most 1 request/second per store; a store's `delay` or a larger Crawl-delay wins.
- Requests time out after 15 s.
- Up to 3 retries with exponential backoff on 429, 5xx and timeouts. Bot challenges are never retried.
- The User-Agent is `higgs-agent/0.1 (student project; contact: $HIGGS_CONTACT)`.
- A failing page or store is logged and skipped; it never stops the run. Logs go to `data/logs/higgs.log`.

**Store config** (`config/stores.yaml`): `domain` (required), `enabled`, `sitemap` (`auto` or URLs), `notes`, `status` (known status of disabled stores), `delay`, `lang`, `mixed`, `exclude`, `product_url_pattern`, `start_urls`, `url_categories` (URL path regex -> `category[/subcategory]`, validated against TAXONOMY; chip.ge uses it), `extract` (CSS selectors for stores without JSON-LD: name, price, old_price, in_stock/out_of_stock, condition, sku, brand, image, breadcrumbs; "selector@attr" reads an attribute; itworks.ge and pclion.ge use it, read by `scrapers/selectors.py`). Store quirks go into these keys, never into per-store code.

**Store discovery** (`scrapers/onboarding.py`, `config/discovery.yaml`; built 2026-11-22):
- **Discovery:** `higgs discover` queues new `.ge` domains from ddgs results (queries + " site:.ge") and from the web page's suggestion box, skipping known stores and the denylist.
- **Vetting:** each candidate must pass every conservative check, using the scraper's own code (`check_access`, `discover`, `extract_jsonld`, `map_category`) on a 40-page sample:
  - robots.txt and no bot challenge;
  - ≥ 40 product URLs;
  - JSON-LD ≥ 80%, GEL ≥ 90% (a missing currency doesn't count), tech categories ≥ 70%, fetch errors ≤ 20%.
- **Onboarding:**
  - `approval: auto` (default): appended to `stores.yaml` under a marker, the file re-parsed (rolled back on error), and fully scraped (`--no-scrape`: left to the nightly job).
  - `approval: manual`: status `passed` until `higgs stores approve <domain>`.
  - Failures keep their reason.
- **Log:** every decision is in `docs/stores.md` between `discovery-log` markers.
- **Queue:** the `store_candidates` table (queued / passed / failed / added).
- **Scheduling:** `deploy/nightly.sh` (02:30: fresh scrape, reclassify, classify --local, regroup, index, coverage) and `deploy/weekly-discover.sh` (Sun 01:00). They share `data/jobs.lock`. They're installed as systemd user timers by `deploy/install-timers.sh` (the user decides; don't install them), or via cron (README). Both timers have `Persistent=true` (tested in `tests/test_deploy.py`): a run missed while the laptop was off or asleep starts as soon as the timer is active again (after waking, or after the next login; at boot with `loginctl enable-linger`). So a catch-up nightly job can run while the user is on the laptop: `Nice=10`, but Ollama isn't niced.

**Re-categorizing without re-scraping** (`scrapers/reclassify.py`):
- `higgs reclassify`: re-runs the rules over every stored product (breadcrumb rebuilt from `specs["store_category"]`), keeps cached LLM answers, never deletes. Run it after any rule change.
- `higgs classify --local`: qwen3:8b (thinking off) on what is left in `other`, batches of 20, saved after each batch and cached, so Ctrl+C is safe. Hours on the CPU: run it overnight, never while the user is testing the app, then re-index the changed products.
- `higgs coverage`: writes `docs/coverage.md` (category x store counts, none/few flags, probe terms); the "before" snapshot and findings above its markers are hand-written.

**Cross-store matching** (`catalog/grouping.py`, `higgs regroup`; nightly after classification; built 2026-11-23):
- The strict `group_key` matched only 636 groups across stores, because stores fill the MPN and brand fields differently.
- `regroup()` keeps those groups and joins listings from different stores that share a strong model code (letters + digits, 5+ chars; not chipset or "N-in-1" codes; not a code naming 4+ products in one store) when nothing contradicts it:
  - same top-level category, and not `computers` (one laptop code covers many configurations);
  - brands agree, or the known brand appears in the other listing's name;
  - prices are within 3×;
  - the largest stated size per dimension matches (lengths in mm, storage in GB).
- Result: 998 groups (2,530 products). No clear mistakes in two samples of 20 random new links, apart from colour variants of one model.
- Stored in the `product_groups` table, recomputed from scratch each run. The web page groups by it, falling back to `group_key` for products scraped since (`MATCH_KEY_SQL`, `match_keys`, `group_members`).

## Catalog (`src/higgs_agent/catalog/`)

`Product` (`models.py`) follows the spec schema:

| Field | Type |
|---|---|
| `id` | hash of the canonical URL |
| `store`, `url` (unique key), `name` | str |
| `brand`, `subcategory` | str or None |
| `category` | top-level taxonomy key |
| `price_gel`, `original_price_gel` | float or None |
| `in_stock` | bool or None |
| `part_numbers`, `part_numbers_normalized` | list[str] |
| `specs` | dict[str, str]; includes `store_category`, the store's breadcrumb |
| `description` | ≤ 2,000 chars |
| `image_url` | str or None |
| `source` | `jsonld` / `html` (store selectors) / `llm` / `web` |
| `condition` | `new` / `used` / `refurbished` / `open_box` or None (not stated = new); from JSON-LD `itemCondition` or the store's selector. Non-new items get their own `group_key` suffix and never group with new ones (also in `grouping.compatible`). DB column added by `db._migrate` |
| `scraped_at` | datetime |

**Addition to the spec:** `group_key` groups the same product across stores for price comparison. It is brand + the manufacturer part number. Without an MPN, it uses brand + the sorted part-number codes in the name; without those, brand + the normalized name. Store SKUs are never used. When unsure, the key leans toward not grouping.

`ProductDraft` holds the raw values a scraper found, before normalization.

`db.py` tables:

- `products`: JSON columns for lists and dicts.
- `products_fts`: FTS5 over name, brand, part_numbers_normalized and specs; `unicode61`, so Georgian works; rowid = products rowid.
- `products_trigram`: FTS5 trigram index over names (substring search).
- `llm_cache`
- `store_status`
- `store_candidates`: the store discovery queue.
- `product_groups`: product id -> cross-store group id (`higgs regroup`).
- `images`: one row per image URL (status ok/failed/placeholder, sha1, size, tries) for the thumbnails (`catalog/images.py`).

**Images** (`catalog/images.py`, `higgs thumbs`, nightly after the scrape): 160/320 px WebP thumbnails in `data/thumbs/<2 hex>/<16 hex>-<size>.webp`, keyed by the image URL; polite (one worker per host); resumable; failures retried up to 3 runs; an image URL or file hash on more than 20 products is a placeholder (no image). A card shows the largest image among its stores (`best_images`); the page serves `/thumbs` locally.

**Cloud photos** (`catalog/cloud_images.py`, `higgs push-images`, `workers/images/`; built 2026-11-30, not yet deployed): the higgs-images Worker (TypeScript, `cf` CLI, `cloudflare.config.ts`) stores originals in R2 (`o/<image_key>`) and serves `/img/<key>/<160|320|640>.<webp|avif>`, resized by the Cloudflare Images binding (scale-down, quality 80) and saved back to R2 (`t/<key>/...`), so each copy is transformed once; only those widths/formats exist (Images bills unique transformations). Uploads: `PUT /o/<key>` with `Authorization: Bearer UPLOAD_TOKEN` (constant-time check), ≤ 8 MB and 12,000 px, JPEG/PNG/GIF/WebP/AVIF checked by `IMAGES.info()` (no SVG). `higgs push-images` (nightly after `thumbs`; "skipped" without `IMAGES_BASE_URL`/`IMAGES_UPLOAD_TOKEN` in .env) re-downloads each "ok" photo politely, else uploads the local 320 px thumbnail; `images.cloud_at`/`cloud_error` (a "refused" 4xx is not retried). `web/app.picture()`: local thumbnail, else the Worker's copy when uploaded and `IMAGES_BASE_URL` is set (Render), else the store's URL. Tests: `npm test` in workers/images (Miniflare: local R2, offline Images), `tests/test_cloud_images.py`. Deploy steps: `workers/images/README.md`.

**Performance scores** (`catalog/performance.py`, `config/performance.yaml`): PassMark G3D/CPU Mark for chips sold in the catalog, RTX 4060 = 100 and Ryzen 5 5600 = 100; titles matched to chips (VRAM variants separate when PassMark has them, else the base chip flagged unsure; laptop chips separate). `score_of(product)` for pc_components gpu/cpu only.

## Search (`src/higgs_agent/search/`; built 2026-11-21/22)

`hybrid.hybrid_search()` is used by `higgs find`, the web page and `higgs eval`. Steps:

1. **Parse** (`keyword.parse_request`):
   - Budget: English "under/max/up to N GEL", Georgian "N ლარამდე" / "მაქსიმუმ N"; "up to 32GB" is not a budget. Code, never an LLM.
   - Keywords (stopwords and single letters dropped), part numbers, and "cheap" (sort by price).
   - **Context words:** words after "for" and Georgian words ending in -თვის ("SSD for a laptop") rank but aren't required.
2. **Typos** (`typos.py`):
   - Vocabulary: catalog names, brands and breadcrumbs, plus the synonym terms.
   - An unknown word, or one only 1–2 products contain when a 10× more common similar word exists ("Cabel"), is corrected with rapidfuzz ratio ≥ 80. This also gives "did you mean".
3. **Concepts** (`keyword.build_concepts`, `synonyms.py`):
   - One per thing the product must match, with alternatives: "rtx4060" ↔ "rtx 4060".
   - Synonym groups from `config/synonyms.yaml` (Georgian ↔ English, each optionally tied to a category: "ვიდეო ბარათი" = GPU = pc_components/gpu).
   - A category concept also matches products filed in that category.
4. **Lists:**
   - exact part numbers (always first);
   - `concept_matches` (FTS5 BM25, column weights name 10 / brand 5 / part numbers 5 / specs 1);
   - the trigram substring index (`products_trigram`);
   - meaning: Chroma at `data/chroma` with `nomic-embed-text`, using the `search_document:` / `search_query:` prefixes. It gets a 3 s budget (`SEMANTIC_TIMEOUT_S`): Ollama queues behind indexing.
5. **Rank good matches:**
   - Tiers first: matches the context, then filed in the wanted synonym category.
   - Then RRF (k = 60) over the lists, or price for "cheap".
6. **No good match: relax and say so** (`kind`): over_budget (price range dropped), outside_filters, out_of_stock, closest (all-but-one, any word, substring or meaning), none.

Out-of-stock products are hidden by default, unknown prices are hidden when a price limit is set, and `out_of_scope` products are never shown.

`higgs index`: trigram backfill plus Chroma refresh, re-embedding only products whose text (name, brand, category, breadcrumb, specs; not the price) changed. `higgs eval` runs `eval/queries.yaml` (misspelled, code, vague, georgian, budget, exact, chip) and writes `eval/results.md`.

**Scope** (`hybrid.request_scope`, 2026-11-24, the user's rule): a request for a kind of product shows only that kind. A container word ("PC", "laptop", "კომპიუტერი"; not "computer mouse", not the genitive "კომპიუტერის", not a context word like "SSD for a laptop") -> that computer category, and the part words ("gpu") stop being required: "PC with RTX 3060 under 2000" = PCs naming the chip. Else a synonym category ("ვიდეო ბარათი" -> pc_components/gpu), else a chip code alone ("RTX 5060" -> the graphics card, not laptops with one). The scoped try is a filter (`Filters.categories` takes "category/subcategory"); it keeps only real matches or "over budget"/"out of stock" (never relaxes the category: "RTX 3060" = the out-of-stock cards, not PCs); otherwise the usual search runs. The page's own category filter wins.

**Budgets** (`search/budget.py`, brief part 5): `parse_budget` reads the intent (best_within for "under/for/max/-მდე", around = +10% for "around/დაახლოებით", cheapest only for cheap/cheapest/იაფი/ყველაზე იაფი, else best_match) and the currency (₾/$/€ words and symbols; no currency = GEL) converted at the National Bank of Georgia rate (`higgs rates` nightly, `data/rates.json`, built-in rates of 2026-11-21 as the last resort); `keyword.parse_request` uses it for `max_price`. `pick` applies the rule to every match: eligible = not out of stock, new unless "used"/"მეორადი", price known and within the limit; GPUs/CPUs by score (within 5% -> cheaper; same chip -> cheapest store), best value = score per lari among >= 80% of the best score; monitors/SSDs/RAM by key specs (says which decided); nothing fits -> the cheapest option and how far over. `answer` writes it in Georgian or English. `higgs eval-budget` runs `eval/budget_queries.yaml` -> `eval/budget_results.md`.

## `higgs find` (`find.py`) and the web page (`web/app.py`, `web/static/`)

**`find`:**
- Runs `hybrid_search`. With no good match, it tries the web fallback, then shows the relaxed answer.
- Prints a table: name, price, store, in stock, URL, source. `--ai` adds the AI pick (`ai_pick.py`, below) for the table's products. The agent (`higgs ask`, the web page) reuses ai_pick's fact checks and templates.

**Web fallback** (`search/web.py`):
- ddgs `backend="auto"` with `" site:.ge"` appended.
- Keeps `.ge` and configured domains, skips blocked stores, one page per store, and reads the top 3 pages with `extract_jsonld`, marking them `source="web"`.
- The budget is applied afterwards. There's a 20 s hard timeout, and any failure becomes `WebSearchUnavailable`.

**ddgs diagnosis (2026-11-21, ddgs 9.16.1):**
- DuckDuckGo answers ddgs with HTTP 202 (anti-bot), Brave with 429 and Mojeek with 403. Not fixable on our side.
- Yahoo, and sometimes Startpage, work, so `auto` succeeds only part of the time.

**Web page: ARI** (the name users see since 2026-11-26; `./run.sh web` = `higgs web`; FastAPI on 127.0.0.1:8765; plain HTML/CSS/JS, no build step; design: `docs/redesign-spec.md` since 2026-11-25, the user's redesign; `docs/design.md` is the earlier plan):
- **Three screens, one page** (`index.html`; `app.js` reads the address and sets `body[data-view]`; `app.css` shows that screen's parts; `pushState`, so back/forward and reloads work):
  - **Home** `/`: hero, 64px search, the 8 example chips, three step cards. Nothing is loaded. A search or chip starts a chat.
  - **Chat** `/?q=` starts a conversation (the address becomes `/?c=<thread>`), `/?c=<thread>` reopens a stored one (no agent run). Redesign 2 (2026-11-25, `docs/redesign-spec.md` "Results as a chat"): sidebar (New chat, Browse catalog, conversations by Today/Yesterday/Earlier, model, language), top bar (title "RTX 5060, then laptops", Open in Browse), turns, composer. Each message is one `GET /api/chat` (SSE). A turn shows: the user's pill; the steps folded into one mono line (click: the full list); the answer sentence with the pick's name bold; two cards (the pick with an ink border and its label, the alternative "Best value · 299 ₾ cheaper, ~95% of the speed"); "See all N matches →" (Browse with the request). Follow-ups with carried constraints show "Searching for" chips (new one ink-filled; × removes one and asks again with `request=` the rest). No filters in the chat (they live in Browse). Phones: the sidebar is a sheet (menu button), pencil = new chat, compact cards, the question's answers above the composer.
  - **Browse** `/browse?q=` (same `index.html`, served by the `/browse` route): plain search, all categories, "In stock only", grid/list toggle (remembered); **never opens a stream** (no LLM call; tested by counting models in `tests/test_page.py`). An old link `/?category=x` without `q` becomes Browse. "Ask the agent" starts a chat with its words.
- **Look** (spec "Visual system"): tokens on `:root` in `app.css` (light theme only); `--accent-hover`/`--accent-soft` are `color-mix`ed from `--accent`, so changing `--accent` alone restyles every accent use (tested); Inter + JetBrains Mono + Noto Sans Georgian bundled in `static/fonts/` (OFL; JetBrains Mono has no ₾, so prices fall back to Inter); Georgian labels are not uppercased (Mtavruli reads poorly). Phones (< 640px; 2026-11-26): the header is one row (logo, "ARI", on Browse the search and filters, a menu button holding Browse, History and the language toggle); Home hides the eyebrow, description and helper text and shows 3 example chips; the chat's steps line is "✓ N steps"; filters as a full-screen sheet, compact cards, 56px rows.
- **Price marker:** filled green dot = the store page was read live just now (with "was X ₾" if it changed); hollow orange ring + muted price = not verified (catalog price, with its date as a tooltip; "Couldn't verify live"; web results). Out of stock greys the row.
- `GET /api/search`: grouped cards (same `group_key`; a store's variants get their own cards). A row shows the cheapest store; "+N more stores" lists every store's offer (the "cheapest" badge only with 2+ stores). `category_counts`: cards per category for a text search, ignoring the category filter (None when browsing: the page uses `/api/meta`'s).
  - **Load more** (replaced numbered pages 2026-11-25): 24 cards per request, `?page=N` on the API only (the address bar doesn't keep it). Response: `page`, `pages`, `page_size`, `total`, `top`. Without words (browse) it pages in SQL by product group (`browse_page`, group key as tie-breaker); with words it ranks `SEARCH_TOP` (240) hits once and caches the list 10 min (`ranked`), so pages slice one list; `top` = the cap was reached ("Top N matches"). Sorts: `relevance`, `price`, `price_desc`, `stores`, `newest` (the product group's highest rowid: rows are updated in place, so rowid order = when a product first entered the catalog; `added_order` for text searches). Category counts in `/api/meta` count cards (in stock) so they match the totals.
- `GET /api/stream` (server-sent events), since 2026-11-23 driven by the agent (below):
  - `ai_start`; code's `agent_catalog {good, total}` and `live {results: [{url, price, in_stock, was, status, cached}], changed, seconds}` (the page marks those offers "checked live just now", "was X ₾", or "couldn't check live"); per tool call `tool_start {n, name, args, by}` and `tool_done {n, name, by, status, seconds, detail}`; `web_start`/`web` (cards `w-<i>`) when the agent calls search_web; `ai_done {text, reason, refs, link, pick}` or `ai_error`; `done`. `pick` (`pick_json`, None when nothing fits) holds the pick card's facts: name, brand, store, url, price, in_stock, category, `checked` (page read live), `web`, `reason` code, `stores`, the budget rule's `decided_by`/`detail`, `over` (how far over budget), `thumb`, and `alternative {kind, name, url, store, price}`: the budget rule's best value ("value") or the cheapest good match in stock below the pick ("cheaper"). The agent's `answer` event carries the budget pick for this. The page words the one-line reason itself from the code (both languages); "Why this one?" shows the agent's own sentence.
  - Without the AI (`ai=false`) or when the agent fails (Ollama down): the code rule instead, `web_start`/`web` only when the catalog has no good match.
  - A disconnect (a new search) closes the stream, which cancels the agent's model call.
- `GET /api/meta`: filter options and the example chips.
- `POST /api/suggest-store` (2026-11-30): queues the domain and checks it at once in the background (`web/suggest.py`, one worker thread, one domain at a time): the domain must resolve only to public addresses (no loopback/private/metadata), then `onboarding.vet_store` with a client limited to that domain (~2.5 min at the polite pace); passed -> `onboard` into stores.yaml plus a first scrape of `FIRST_SCRAPE` (200) pages, no LLM. Answers `checking`; the page polls `GET /api/suggest-store/{domain}` every 5 s (up to 10 min) and shows a toast: blue checking, green added (with the product count), red not added (`plain_reason`). On Render an added store lasts until the next deploy (ephemeral disk). Tests replace `suggest.check` (conftest `no_store_checks`).
- Browse's store filter is alphabetical. Budgets: "under X" searches X/2 to X (`hybrid.BUDGET_FLOOR`, also in the agent's base filters); the agent ignores the model's own `max_price` (it remembered old budgets), so a raised budget in a follow-up wins.
- The AI may cite only "[n]" from its list; the page drops other citations and renders all text with `textContent`.
- **Chat server side** (2026-11-25): `agent/chat.py` `merge_request` now carries a part and its budget into a computer request ("RTX 5060 under 2000 GEL" + "okay what about laptop" -> "laptop RTX 5060 under 2000 GEL"); `constraints(request, message)` splits a request into chips (kind = a container word with its `key`, terms, budget with `amount`/`intent`), each `new` or carried over; `hybrid.container_in` finds the container word. `agent/clarify.py`: when a computer request with words and a budget has nothing within budget (budget rule `best` None, `over` set), the two closest (`keep_terms` = the cheapest that keeps the words; `keep_budget` = same kind within budget, in stock and new, best graphics chip by `gpu_score` (laptop scores for laptops), else the dearest) and answer options (`raise_budget`, `keep_budget`, `chip_ok` with the chip of option 2), code only. `/api/chat`: `request=` runs an exact request (a removed chip, an answer); the `request` event carries `chips`; memory falls back to the stored turns after a restart (`memory_of`). `ai_done` adds `trace` (catalog, live `{n, changed, read}`, tools, fallback), `clarify`, `request`, `chips`, `total`; the whole payload is stored per turn (`history.set_result`, column `result`). `GET /api/conversations` (threads with each turn's message and chips; the page builds titles), `GET`/`DELETE /api/conversations/{thread}`. The alternative carries `saving`, `share` (value score / best score), `checked`, `thumb`.
- (The earlier three-column Results page — pick card, refine column, quick chips, "Only prices checked live" — was replaced by the chat; see DECISIONS.md 2026-11-25.)
- History: `web/history.py`, table `search_history` in catalog.db (last 500 rows kept): chat turns (with `thread` and `result`), and searches saved by `/api/search?record=true` (kept for the API; the page no longer records searches). The chat sidebar and the History drawer (Home, Browse) list conversations; `DELETE /api/history` clears everything, `DELETE /api/conversations/{thread}` one conversation; `/api/history` and `/api/stream` stay for the API and `higgs` tools.
- The agent's steps ("Catalog · 14 found → 5 prices checked live · 1 changed → Web · 3 found → Picked") unfold under each chat answer's steps line; `fallback {reason}` makes the last one "Picked (simple pick …)".
- Rows and cards show a thumbnail on a white tile with padding (`object-fit: contain`; no blend mode, filter or opacity on photos, in any theme; lazy, width/height set, empty alt: the name is the link beside it; srcset 160/320), or the category's line icon.
- A typed search or an example chip starts fresh: the category resets to All (brief 1.1).
- Tested in a real browser (`tests/test_page.py`, headless Firefox, skipped without it): screens, Load more, no LLM on Browse, the chat (steps, cards, markers, chips, stored conversations reopened without an agent run), the history drawer, phone sheets, focus rings, `--accent`, Georgian font. Headless Firefox won't go below 500px wide, so true 390px checks load the page in a 390px iframe (scratchpad `shots.py`).
- While the AI works the page says "usually about N s": the median of the last 20 answers (`web/timings.py`, `data/ai_pick_times.json`, start 35 s), sent in `/api/meta` (`ai_seconds`) and with each `ai_done`.
- `serve()` warms up Chroma and the vocabulary before listening, and loads the AI model in the background (`warm_up_model`).
- **AI pick speed** (measured 2026-11-23 on the laptop CPU, qwen3:8b):
  - Prompt processing runs at ~35-40 tokens/s and output at ~5-7 tokens/s, so prompt size and answer length decide the wait.
  - The products the model sees (`ai_pick.product_lines`): the first `AI_PRODUCTS` (5), each as `name | price | store` (+ `N stores` / `web` / `out of stock`).
  - **Structured pick** (`ai_pick.py`, 2026-11-23):
    - The model returns only `{"product": n, "reason": code}` (best_match, cheapest, only_in_stock, most_stores, exact_part, none_fits).
    - Code checks the claims it can: "cheapest" switches to the real lowest in-stock price; only one in stock, most stores and a matching part number (from the part numbers or the name) must hold, else best_match.
    - Code writes the sentence from a Georgian or English template (`TEMPLATES`), with the name, price and store from the catalog and a leading `[n]`.
    - Unparseable output or a number outside the list falls back to the free-text answer (`ai_messages`, at most 2 sentences, `AI_MAX_TOKENS` 260: Georgian free-text answers reach 235 tokens).
  - `keep_alive` is 30 min (`LOCAL_LLM_KEEP_ALIVE`).
  - Measured on 12 queries (2026-11-23), uncached prompts:
    - structured + template: median 15.8 s in either language (12.6 s reading the prompt, 3.2 s for 14 JSON tokens);
    - free text: English 22-23 s, Georgian 57-59 s (206-token answers, often ungrammatical Georgian from qwen3:8b).
    - Measure with fresh prompts: Ollama caches a prompt it has already read, so a repeated benchmark shows ~0.2 s prompt times.
  - "cheapest" is applied by code: the model often claimed "cheapest" for a pricier product, so the pick switches to the lowest-priced in-stock product shown (`resolve_pick`). On the 12 measured queries this made 3 worse picks equal the free-text picks; agreement with free text went from 8/12 to 10/12.
- **qwen3:4b, as pulled (2026-11-23), is a thinking-only build:** `think: false` and `/no_think` are ignored. It wrote 2,824 tokens (599 s) for one pick against 66 tokens (21 s) for 8b. Don't use it; the non-thinking candidate would be `qwen3:4b-instruct` (the user pulls models).

## Agent (M3, `src/higgs_agent/agent/`; tool loop built 2026-11-23)

The user asked for a real agent with tools (2026-11-23): qwen3:8b decides when to search the web. This replaced the earlier plan of fixed nodes (parse_request -> search_catalog -> evaluate -> router -> recommend).

**Follow-ups, hosted** (2026-11-27): `chat.rewrite_request` asks the model (Gemini, 5 s limit) to rewrite a follow-up into one standalone request ("vram must be >8" -> "RTX 5060 16GB under 2000 GEL"); code keeps the old budget unless the user named one, and rejects JSON or long replies. On failure, and always locally (qwen3:8b would add ~8 s), `merge_request` decides; it now treats specs, comparisons and "not X" as refinements, never a new topic. Gemini models on the free key (2026-11-27): 3.8-flash and 3.7-flash overloaded (503/504), 3.5-flash answers in ~1 s (also 504s at times); set `LLM_MODEL=gemini-3.5-flash` on Render.

**Chat and memory** (2026-11-24): the graph is compiled with `MEMORY = MemorySaver()` and `thread_id` (course `13_memory_saver.py`); `run_agent(..., thread=, user_text=)`. A new turn sends only its new message; `found`/`checks` start over through `Reset(...)` (their reducers append otherwise); after each turn `remember_turn` replaces the turn's working messages (results list, tool calls) with two short ones ("what the user typed" / "the answer"), via `RemoveMessage` + `aupdate_state(as_node="answer")`, also after a fallback, so prompts stay small. `agent/chat.py`: `merge_request` turns a follow-up into the request by code (filler words dropped; details added; a new budget replaces the old; "cheaper"/"უფრო იაფი" = under the last pick's price; another kind of product = a new topic); `thread_memory` reads the thread's last request and pick. One-off questions (`ask`, a filter change) get a throwaway thread. Memory is in RAM (lost on restart).

**Order of one question (brief part 6, 2026-11-23):** code does the fixed steps, the model the judgment:
1. code: the catalog search (`toolbox.search`, the page's cached ranked list);
2. code: the live check of the top `LIVE_COUNT` (5) results plus the budget picks (`agent/live.py`: parallel across stores, one page at a time per store, 3 s timeout, 15 min cache, one polite client per store for the server's lifetime) and the budget rule (`search/budget.py`) over every match, with the live prices;
3. the model gets the request and those results (numbered, live prices, `score N` for GPUs/CPUs, short links) and calls tools only if needed (search_catalog is optional: the user chose that), then answers JSON `{"product", "reason"}`.
- **Guardrail** (`guard` node): the model answered with < 3 good matches and no search_web -> code runs it (`by="code"`) and the model answers again.
- **Limits:** `LOOP_TIMEOUT_S` (40 s) on the loop (run in its own task, events through a queue, so the limit can cancel it) and `invalid_tool_calls` -> `fallback` event; the answer then comes from the budget rule (instant) or `structured_pick_async`.
- **Budget requests:** the answer is the budget rule's ("Best within your budget … Best value …"), not the model's pick.

**Graph** (`graph.py`; course `11. MultiAgent/1_tool_calling_agent.py`, cap as in `10_iterative_research.py`):

```
START -> agent -(tool calls)-> tools -(a check settled the pick)-> answer -> END
           ^  \-(answered; few matches, no web yet)-> guard -(web found)-> agent
           |   \-(answered)--------------------------------------------> answer
           \------------------------------------------- tools / guard
```

- **State** (`AgentState`): `messages` (`add_messages`), `found` (`operator.add`: every product listed to the model, numbered across the question), `checks` (`_merge`: found index -> page read now), plus plain fields `calls`, `rounds`, `good_matches`, `max_price`, `web_used`, `last_checked`, `settled`, `guarded`, `budget`, `answer`. No checkpointer yet (one question per run).
- **agent** (async, `ainvoke`): `llm.bind_tools(TOOL_SCHEMAS)`. With no calls left it also binds Ollama's `format` (the Pick JSON schema): the tools stay bound so the prompt prefix, and Ollama's cache of it, is unchanged (4.8 s in a probe).
- **tools**: our own node, not the prebuilt ToolNode: calls run one at a time under the rules, each answered by a ToolMessage. A check_price that confirms the product (page read, not out of stock, within budget; or the page couldn't be read) **settles** the pick, and the question ends without another model call.
- **answer**: code writes the sentence. Pick: the settled product, else the model's JSON `{"product", "reason"}`, else the product it last checked, else the first good match, else "none fits". A "cheapest" claim switches to the real cheapest of the same search (good matches only). If the pick's page wasn't read and a call is left, code checks it (`by="code"`). Reason: a model claim the live facts support, else `ai_pick.proven_reason` (only in stock > cheapest > most stores > best match; never "exact part" on its own: every ESP32 listing contains "ESP32", an ESP32 power board too). Sentence: `ai_pick.format_pick` + "Price checked on the store's page just now." / "…now says it is out of stock." (not for web results, which already say "not verified").
- `run_agent()` yields code's `catalog` and `live` events, then LangGraph "custom" stream events (`get_stream_writer`): `model`, `tool_start`, `tool_done`, then `fallback` (if the loop stopped) and `answer`. The model and tools come from `config["configurable"]` (`llm`, `toolbox`), so tests pass stubs (`tests/test_agent.py`: `ScriptedChat` replays tool calls).
- The user's budget is parsed by code from the request and becomes a filter; the model's `max_price` can only lower it.

**Tools** (`tools.py`; schemas are Pydantic models titled with the tool name):

- `search_catalog(query, max_price, category)`: the page's hybrid search + `group_products` (one product per card, cheapest store), the first `AI_PRODUCTS` (5) listed. `category` is a top-level taxonomy key (`Category` literal, tested against TAXONOMY); a guess that leaves < 3 good matches is dropped if all categories give more. The page's filters stay in force.
- `search_web(query)`: `search/web.search_web()` (ddgs, `.ge` and configured stores, JSON-LD or store selectors read by code). The budget applies; results count as read now. Unknown Georgian stores it finds are queued as discovery candidates (`toolbox.new_store` -> `store_candidates`), never added.
- `check_price(url)`: fetch the page live (`PoliteClient(max_retries=1, timeout=10)`, robots.txt obeyed) and read price and stock from the JSON-LD. Only for a link a result listed: links are matched loosely (scheme, `www.`, percent-escapes, trailing slash).
- **Rules** (refused calls are explained to the model and still count): search_web only with < 3 good matches (`ENOUGH_MATCHES`) and once; check_price only on listed links; at most `MAX_TOOL_CALLS` (3). A tool that crashes returns its error as text (course `3_tool_error_handling.py`).
- **What the model reads:** "n. name | 1549 GEL | 3 stores | out of stock | score 106 | pcshop.ge/…" (links without `https://` and `www.`, Georgian slugs decoded: fewer tokens), with a header ("3 good matches." / "Only 1 good match; you may call search_web.").

**Measured** (2026-11-23, laptop CPU, the same 12 queries as the structured-pick comparison, after one warm-up question so the system prompt is cached as in a running app):

- Median **35.4 s** (28.6-55.0) per question, against 15.8 s for the structured pick alone; the warm-up question took 29.5 s.
- Nearly all of it is the model: round 1 (search_catalog arguments) 4-9 s; round 2 (read 5 result lines with links, write check_price with a link: 23-89 output tokens) 17-47 s. Tools: catalog search 0.1-0.3 s, live page check 1-2.5 s (7 s once), web search 3.8 s.
- 11/12 questions took 2 model calls (search, then a check that settled the pick). BC547 (1 good match): the model searched the web (ddgs failed), answered, and code checked the price. All 12 picks were price-checked live; one price had changed (Dell WM126: 31 -> 36 GEL).
- Picks against the structured pick: 5/12 the same; the monitor (464 GEL) and the cheap GPU (RTX 3050, 1,064 GEL) equal the "real cheapest" picks; worse: "ESP32" (an ESP32 power board instead of a dev board), "temperature sensor for arduino" (a Venz room sensor instead of a DS18B20), "laptop for programming" (i3 at 1,699 GEL instead of i7 at 1,999). Scripts: scratchpad `agent/measure_agent.py`.
- Not built (would need the user's OK, it changes the requested signature): check_price by product number instead of link, ~20 output tokens instead of 23-89.

**Measured, code-first agent** (brief part 6, 2026-11-24, 12 queries + 5 budget queries, after a warm-up):
- Run 1 (quiet machine, before the live deadline): total median **22.4 s** (7.0-56.9); live check median 3.6 s (slowest 17.2 s: robots.txt + a store's pace; per page median 1.0 s); model loop median 18.1 s; tool calls per question 0-3 (mostly 1: check_price on a result already checked, or a second catalog search); 2/17 hit the 40 s limit (the model searched the catalog again twice); no web search was needed (BC547 skipped it: fixed).
- Run 2 (after the fixes, but the machine was busy: a 44-minute SQL query and the user's own searches on Ollama): live check median 3.1 s, slowest 5.0 s (the new deadline); BC547 now gets the guardrail web search (ddgs found nothing; loop 14.3 s); 8/17 hit the 40 s limit because single model calls took 20-33 s. Measure again on a quiet machine before judging the limit.
- No tool call failed to parse in either run.

## Scout (`src/higgs_agent/scout/`; spec `docs/scout-spec.md`, started 2026-11-25)

A second agent that grows the catalog: discover -> qualify -> learn (a recipe per store, the model at most once) -> ingest -> refresh, all control flow in code. Built step by step; **the user OKs each step before the next** (the spec's rule).

**Reuse plan** (told to the user before writing code):
- **Scraper:** `PoliteClient` for every request (robots.txt, per-host delay, retries, bot-challenge detection); Scout adds a 2 s delay and a 6 h cache age. `discover()` for product URLs, `extract_jsonld`/`extract_product` for fields.
- **Recipe:** a `StoreConfig` (sitemap, product_url_pattern, start_urls, `extract:` CSS selectors) stored as JSON in `recipes` instead of stores.yaml. So Ingest = `pipeline.run_store()` with that config and the LLM fallback off (no model call per product).
- **Discovery:** `onboarding.discover_candidates`' ddgs search and denylist; `vet_store`'s checks inform Qualify (which is lighter: homepage + one category page + a model score).
- **Categorizer:** `map_category` and `normalize`, inside `run_store`.
- **Model:** `ai_pick.make_local_llm` (qwen3:8b, thinking off, temperature 0) with `with_structured_output(..., method="json_schema")`, which sets Ollama's `format`; `num_ctx` 8192 is to be added.
- **The chat's unknown stores:** the chat's web search already queues them (`toolbox.new_store`); they become Scout candidates.

**Step 1, schema** (`scout/schema.py`, `higgs scout init [--db PATH]`):
- New tables: `stores` (status candidate/review/approved/rejected/broken, qualify_score/reason, found_via), `recipes` (versioned JSON), `scout_runs` (step, counts, `model_calls`).
- New `products` columns: `store_id`, `origin` (seed/scout/agent; **the spec's `source`**: `products.source` already means how a product was read, jsonld/html/llm/web), `first_seen`, `last_seen`, `price_checked_at`, `missing_runs` (3 -> in_stock false). Added by ALTER TABLE, instant. Run only by Scout commands, not `db.connect()`: the scrape and the page don't need them, and `db.upsert` leaves them at their defaults (the next `link()` fills store_id).
- `link()` seeds `stores`, idempotently: stores.yaml entries (enabled with products = approved; enabled with none read = broken, with the last scrape's notes; disabled = rejected with status/notes), the `store_candidates` queue (queued -> candidate, passed -> review, failed -> rejected), and stores only seen in products. Every product gets its store_id; seen times start at scraped_at.
- Applied to data/catalog.db on 2026-11-25 after the user's OK: 28 stores (15 approved, 2 broken: veli.store, eleqtroni.ge; 11 rejected), 43,026 products linked as seed.

**Step 2, recipe runner** (`scout/recipe.py`, `scout/runner.py`):
- **Recipe:** the spec's JSON (`product_urls` {method, sitemaps "auto"|list, url_pattern, start_urls, exclude}, `extract` {method jsonld|selectors, selectors = `ExtractRules`}, `search_url`, `currency`, `learned_by`, `validated_on`, `success_rate`) mapped one to one onto `StoreConfig` (`store_config()`, delay 2 s). Stored versioned (`save_recipe`, `latest_recipe`). Hand-written ones live in `config/scout/` (`itworks.ge.json`); load one with `higgs scout recipe <domain> --set file`.
- **`run_recipe(conn, domain, step=ingest|refresh, limit=)`:** for approved stores only. It runs `check_access`, `discover`, then for each page `extract_product`, `map_category`, `build_product`.
  - Validation (the spec's): a name, a price in (0, 100,000), GEL, a URL on the store's domain, an absolute image URL. Failures are skipped and counted by reason.
  - `db.upsert`, then Scout's columns: origin "scout" only for products it added (seed stays seed), store_id, last_seen, price_checked_at, missing_runs 0. Counts added / updated (price or stock changed, listed in `changes`) / unchanged.
  - Success = valid / fetched; below 0.8 the store becomes broken, with the reason.
  - A full refresh that worked: products missing from the store's list get missing_runs + 1, at 3 in_stock = 0. A limited run never applies this.
  - One `scout_runs` row per run, model_calls 0.
  - `PoliteClient(cache_max_age_s=6 h)` (new option): pages read within 6 hours aren't fetched again.
- **Real store (2026-11-25), itworks.ge, `higgs scout ingest itworks.ge --limit 50`:** 104 s at 2 s/request, 50/50 valid, 2 updated, 48 unchanged, 0 added (all already seed products), 0 model calls. A refresh 2 minutes later: 5 s from the cache, 50 unchanged. Found 1,000 URLs because a limited run reads at most 20x the limit. Its stock selectors leave in_stock empty on ~25% of pages (457/1,888 in the catalog too): a recipe weakness, for Learn to improve.

**Step 3, Learn** (`scout/learn.py`, `higgs scout learn <domain> [--compare-config]`; for approved or broken stores):
- Steps: `check_access`, `discover()`; `url_pattern()` (the URLs' shared shape: a segment shared by half the URLs stays literal, digits become `\d+`, others `[^/]+`; up to 3 shapes covering 95%, else none).
- **The sample:** URLs the catalog already holds as this store's products come first; else pages with exactly one `<h1>` that look like product pages. pclion.ge's one-segment sitemap mixes in brand pages, which failed every selector.
- **JSON-LD** on the learning page and 4/5 validation pages (name, GEL price, absolute image) -> `jsonld`, no model call.
- **Else the model** (`make_local_llm(num_ctx=8192)`, `with_structured_output(ProposedSelectors, json_schema)`):
  - It sees the page `trim_html`ed (no script/style/svg/comments, only class/id/href/src, 12,000 characters around the `<h1>`), with an untrusted-content system prompt.
  - Code checks each selector is valid CSS (`selector_errors`; qwen3 once wrote XPath) and adds a forgotten `@src`/`@href` to the image (`complete_image_rule`; qwen3 forgot it twice on pclion.ge).
  - Validation needs name, price and image on 4 of 5; one retry with the errors; otherwise the store is broken.
- `has_product_text` stops a JavaScript-built store before any model call, with the reason.
- **Search URL:** found by code from the home page's GET search form (hidden inputs kept).
- **Recipe:** versioned; the store becomes approved (or broken with the reason); a `scout_runs` row with `model_calls`.
- **`--compare-config`:** `compare_rules` compares the learned selectors with stores.yaml's by the values they read on the same validation pages (name, price, image, availability).
- **Real runs (2026-11-26):**
  - pcshop.ge: 35 s, JSON-LD, 0 model calls, pattern `/shop/<slug>` covers 100% of 4,111 URLs, search `?post_type=product&lang=en&s=`.
  - pclion.ge: 1 model call, 5/5 valid. Against the hand-written selectors: name 5/5, price 5/5, image 1/5 (the same photo at 500 px instead of 1,400 px), availability 0/5 (the model took the sold-out text as in stock).
  - veli.store: broken. Its product pages serve a maintenance page (fresh request, 2026-11-26 12:23) while the home page works. No usable sitemap; the 150-page crawl took category listings for products; the model, shown a category page, answered with text, which code rejected as invalid CSS (2 calls, 11 min). Recorded, not forced (the user's instruction).
  - Learn's crawl is capped at 150 pages (`LEARN_CRAWL_BUDGET`; the scraper's 2,000 would take over an hour at 2 s), and skipped when the home page is an empty JavaScript shell (`javascript_shell`).
  - **To fix later:** `docs/scout-todo.md` (pclion availability and image, itworks.ge's 457/1,888 unknown stock, veli.store after its maintenance; Learn should recognize maintenance pages and keep listing pages from the model).

## LLM usage (`config.py`)

- Built with `init_chat_model(LLM_MODEL, model_provider=LLM_PROVIDER, ...)`. The defaults are `"anthropic"`, `"claude-haiku-5-5"`. The one-line switches are `"claude-sonnet-5-5"`, or `"ollama"` + `"qwen3:8b"`.
- **No `temperature`:** Claude Haiku 5.5 rejects any non-default sampling value with HTTP 400. Use `effort` instead (`LLM_EFFORT = "low"`); for Ollama, `temperature=0` is fine.
- `max_tokens` is set explicitly (4096). Otherwise langchain-anthropic uses the model's 128K maximum.
- **Always** `with_structured_output(Model, method="json_schema")`, Claude's native structured output. The default `function_calling` mode forces a tool call, which `claude-sonnet-5-5` rejects.
- Structured-output models have no dict fields: every object needs fixed keys, so use lists of key/value pairs. Optional fields are fine.
- `Field(description=...)` texts are sent to the model and act as instructions.
- Never end a message list with an AI message: prefill is rejected (400).

## Hosting on Render (prepared 2026-11-26; not yet deployed)

- **Environment switches** (unset = local behavior, unchanged):
  - `LLM_PROVIDER` / `LLM_MODEL`: hosted, `google_genai` / `gemini-2.5-flash` with `GOOGLE_API_KEY`; the agent then uses that model (`ai_pick.make_agent_llm`, `config.AGENT_LOCAL`).
  - `SEMANTIC_SEARCH=0`: keyword and substring search only; chromadb and langchain_ollama are never imported.
  - `HIGGS_DATA_DIR`: moves data/ (for a local simulation).
  - `OLLAMA_HOST` (already read).
- **Start:** `uvicorn higgs_agent.web.app:create_app --factory --host 0.0.0.0 --port $PORT`.
- **The page:** `/api/meta` has `local`; when it's false the page says "· cloud" and gives a cloud-specific "unavailable" message.
- **Pictures:** `web/app.picture()`: the local thumbnail, else the store's image URL (good images only), else the icon.
- **Key:** `GOOGLE_API_KEY` is the one name (code, `.env`, Render); `make_chat_model` passes it explicitly, so the client's other name, `GEMINI_API_KEY`, is never used.
- **Seed** (the user's option a): `seed/catalog.db.gz`, written by `higgs seed` (`seed.py`).
  - Contents: a VACUUM INTO snapshot, WAL included, read-only on data/; search_history and llm_cache emptied in the copy; VACUUM, quick_check, gzip -9; refused over 90 MB.
  - Size (2026-11-26): 37.2 MB, 156.8 MB unpacked, 43,114 products.
  - Render's build unpacks it with `gunzip -c` in about 1 s.
- **Models (2026-11-26):** `gemini-2.5-flash` and `gemini-2.5-flash-lite` answer 404, "no longer available to new users"; Google points to `gemini-3.8-flash`. All 3.x Flash models answered 503 "high demand" that afternoon.
- **Simulation (2026-11-26):** the build steps take ~5 s.
  - Worked: the page, manual search (44 cards for "arduino uno", 1.7-2 s), pictures from the store URLs, and clean AI errors or fallback within 16-50 s, with no Ollama contact.
  - Peak RSS 155 MB, with no chromadb, onnxruntime or hnswlib loaded.
  - **Not yet verified:** Gemini's real answers (the 503s above). The user's `.env` had the key as GEMINI_API_KEY, to be renamed.
- **Tests:** `tests/test_hosting.py`.

**Public-site guards** (security review fixes, 2026-11-26; `web/guard.py`, tests in `tests/test_guard.py`):
- **Rate limits:** per visitor 5 agent turns a minute and 1 open stream; at most 2 agent runs at once overall. Over a limit, `/api/chat` and `/api/stream` send a `busy` event, and the page says "busy, try again in a moment". The visitor is the last `X-Forwarded-For` entry (Render's proxy adds it), else the socket's peer. A watcher frees a slot within 1 s of the browser closing the stream. Tests pass looser `Limits` to `create_app`.
- **Guest mode:** the `GuestSession` ASGI middleware gives each browser an anonymous `higgs_session` cookie (128 random bits; HttpOnly, SameSite=Lax, Secure behind https). `search_history.session` scopes the history, conversations and deletes (`session=None` = all rows, for the CLI). The agent's memory key is `<session[:16]>-<thread>`.
- **Input cap:** over 200 characters (q, message, request) → `/api/search` answers 400 `{"error": "too_long"}`, and the streams send a `too_long` event. Thread ids are capped at 64 characters. The page inputs have `maxlength="200"`.
- **Approved stores only:** `db.approved_domains` = enabled stores.yaml entries + Scout `stores` approved − blocked. `PoliteClient(allowed_hosts=...)` follows redirects by hand (`MAX_REDIRECTS` 5), checking each hop's host (and its robots.txt) before requesting it; `HostNotAllowed` is a `requests.RequestException`. It is used by the live check, check_price and web search (`db.approved_host`, re-read every 10 min). Web search fetches only approved stores' pages; other `.ge` hosts are only queued as candidates (`new_store`).
- **Agent memory:** `graph.touch_thread` keeps at most 200 threads and drops threads idle for 1 h (`MEMORY.delete_thread`). A dropped chat continues from its stored turns.
- **Errors:** the browser gets codes only: `ai_error {code: ai_unavailable}`, `web {status: unavailable, code: web_unavailable}`, `fallback {code: time_limit|model_error}`, and tool details without error texts (`public_detail`). The details go to the server log.
- **Store suggestions:** at most 20 a day (all visitors, since midnight UTC), else status `limit`.
- **Cloudflare in front of Render** (2026-11-28, the user's choice): `client_ip` uses `CF-Connecting-IP` only when the request's last hop is in `guard.CLOUDFLARE_RANGES` (Cloudflare's published ranges, fetched 2026-11-28), so a forged header sent straight to onrender.com is ignored. `CacheRules` (ASGI): fonts a year (`immutable`), the page/app.js/app.css `no-cache` (a deploy shows at once), `/api/` `no-store`.
- **Time limits per provider** (`config`): Gemini 1 retry and 15 s per call (`HOSTED_RETRIES`, `HOSTED_TIMEOUT_S`). The agent loop gets 60 s locally (qwen3:8b on the CPU) and 45 s hosted (`AGENT_LOOP_S`).

**Photos on Cloudflare** (`workers/images`, `catalog/cloud_images.py`, 2026-11-30): `higgs push-images` uploads the laptop's two thumbnails per photo (160/320 px WebP) to `PUT /t/<key>/<w>.webp`; the Worker stores them in R2 and serves `GET /img/<key>/<w>.webp` as stored. No originals, so Cloudflare Images never resizes (its free plan: 5,000 unique resizes/month; the catalog has 38,296 photos). Free limits: R2 10 GB (thumbnails ~430 MB; `CLOUD_BUDGET_BYTES` stops at 5 GB), 1M writes/month (~77k the first time), Workers 100k requests/day. Deploy needs `cf auth login` by the user (not logged in on 2026-11-30); see `workers/images/README.md`. The page uses a cloud photo only when `images.cloud_at` is set, so run `higgs seed` after a push so Render's catalog knows.

## Dependencies

langchain, langchain-anthropic, langchain-ollama, requests, lxml, pyyaml, pydantic, python-dotenv, ddgs (web search, no API key; replaces Tavily), rapidfuzz (typos), chromadb (vectors; used directly, without langchain-chroma), fastapi + uvicorn (web page), langgraph (the agent, since 2026-11-23), langchain-google-genai (the hosted agent on Render, 2026-11-26); dev: pytest, ruff. Beyond the spec's list:

- **protego** (robots.txt): Python's `urllib.robotparser` ignores Google-style wildcards, so it would allow URLs that pcshop.ge forbids with `Disallow: /*?`.
- **typer** (CLI): readable commands and `--help` with little code; it was already in use and works.

## CLI (`higgs <command>`)

| Command | Status |
|---|---|
| `scrape [--store DOMAIN]... [--limit N] [--llm/--no-llm] [--llm-budget N] [--fresh] [--recheck] [--workers N]` | done (M1) |
| `stores`: print the per-store status table | done (M1) |
| `find "<request>" [--ai] [--web/--no-web] [--limit N]`: catalog search + web fallback + table (demo; also `./run.sh`) | done |
| `fixture <product-url>`: save a page as a test fixture (development helper) | done (M1) |
| `discover [--search/--no-search] [--vet/--no-vet] [--scrape/--no-scrape]`: find, vet, add stores | done |
| `stores candidates` / `stores approve <domain> [--no-scrape]`: the discovery queue | done |
| `coverage`: write docs/coverage.md | done |
| `audit`: our products vs. each store's sitemap (and GPUs) -> docs/audit.md | done (2026-11-23) |
| `thumbs [--limit N]`: product image thumbnails (resumable; nightly) | done (2026-11-23) |
| `push-images [--limit N]`: upload thumbnailed photos to the higgs-images Worker (resumable; nightly) | done (2026-11-30) |
| `rates`: National Bank of Georgia USD/EUR rates (nightly) | done (2026-11-23) |
| `eval-budget`: the budget rule on eval/budget_queries.yaml | done (2026-11-23) |
| `reclassify`: re-run the category rules over the stored catalog | done |
| `classify [--local/--cloud] [--limit N]`: LLM categories for what is left in `other` | done |
| `index`: trigram backfill + Chroma refresh (only changed products) | done |
| `regroup`: recompute cross-store groups (catalog/grouping.py) | done |
| `web [--port N] [--open/--no-open]`: the parts finder web page (also `./run.sh web`) | done |
| `ask "<request>"`: the agent; prints each tool call as it happens, then the pick and its link (also `./run.sh ask`) | done (2026-11-23) |
| `chat`: multi-turn chat with memory; each message refines the last request; `/new` starts a new thread, `/quit` ends | done (2026-11-24) |
| `eval [--semantic/--no-semantic]`: run `eval/queries.yaml`, write `eval/results.md` | done (search); agent metrics at M5 |
| `scout init [--db PATH]`: Scout step 1 (tables, stores seeded, products linked) | done 2026-11-25 (applied) |
| `scout recipe <domain> [--set FILE]` / `scout ingest <domain> [--limit N]` / `scout refresh <domain> [--limit N]` / `scout runs`: step 2 | done 2026-11-25 (user's OK) |
| `scout learn <domain> [--compare-config]`: step 3 | built 2026-11-26; waiting for the user's OK |

## Code comments (rules from the spec; follow in every file)

- Module docstring at the top of every file: what the file does and where it fits in the pipeline (scrape -> catalog -> search -> agent), like the docstrings at the top of the course examples.
- Docstring on every class and function: what it does, its arguments, its return value, and any side effects (network calls, database writes).
- A block comment before each logical step inside a function, saying what the step does and why.
- Inline comments on non-obvious lines: regular expressions, LangGraph mechanics (reducers, conditional edges, checkpointer, thread_id), magic numbers (rate limits, RRF k = 60, max_iterations), edge cases (comma decimals in prices, missing JSON-LD fields), and workarounds.
- When code follows a course pattern, name the course file, e.g. `# Same loop-with-a-cap pattern as course 10_iterative_research.py`.
- Comment each `add_node`, `add_edge` and `add_conditional_edges` call with the flow it creates.
- Use `Field(description=...)` on every Pydantic field. With `with_structured_output` these descriptions are sent to the LLM, so they double as instructions to the model.
- Give each test a docstring describing the scenario and why it matters.
- Comment the YAML config files (`config/stores.yaml`, `eval/queries.yaml`) too: what each key controls.
- Long files use section banners like the course examples, e.g. `# ===== Nodes =====`.
- Avoid: comments that restate the code, commented-out dead code, and stale comments. When code changes, update or delete its comments in the same edit.

## Repo layout

```
config/stores.yaml           store domains + options (commented)
docs/agent_spec.json         the project spec (v2.0)
docs/stores.md               per-store status (generated table) + research notes
docs/coverage.md             products per category per store (generated) + findings
src/higgs_agent/
  config.py                  settings, model factory, User-Agent, store list
  catalog/  models.py  categories.py  normalize.py  db.py
  scrapers/ http.py  discover.py  jsonld.py  llm_extract.py  pipeline.py  reclassify.py
            onboarding.py (store discovery: queue -> vetting -> stores.yaml)
  catalog/coverage.py        docs/coverage.md report
  catalog/grouping.py        cross-store matching (`higgs regroup` -> product_groups); result cards (Card, group_products)
  reports.py                 writes generated tables between markers in docs/*.md
  search/   keyword.py  typos.py  synonyms.py  vectors.py  hybrid.py  web.py
  find.py                    `higgs find`: hybrid search -> web fallback -> table -> optional --ai
  ai_pick.py                 the AI pick: structured {product, reason} -> checked template sentence
  evaluate.py                `higgs eval`
  web/      app.py  static/ (index.html  app.css  app.js  fonts/)
  agent/    graph.py (LangGraph tool loop, run_agent)  tools.py (the 3 tools, rules, Toolbox)  live.py (live check)
            clarify.py (the two closest options and a question when a computer's budget can't be met)
  catalog/images.py          product thumbnails (`higgs thumbs`)
  catalog/cloud_images.py    photos -> the higgs-images Worker (`higgs push-images`); cloud picture URLs
  catalog/performance.py     GPU/CPU scores from config/performance.yaml
  search/budget.py           budget intent, currency, budget-aware picking
  scrapers/selectors.py      CSS-selector extraction for stores without JSON-LD
  scrapers/audit.py          store coverage audit (`higgs audit` -> docs/audit.md)
  web/timings.py             "usually about N s" (median of the last 20 AI answers)
  web/history.py             search history (table search_history)
  agent/chat.py              chat follow-ups merged into the last request; thread memory
  scout/    schema.py (Scout's tables; seed stores; products linked)  recipe.py (recipes)
            runner.py (ingest / refresh by recipe, code only)  learn.py (Learn: a store's recipe)
config/scout/                hand-written Scout recipes (itworks.ge.json)
  cli.py
run.sh                       ./run.sh web (web page) or ./run.sh "<request>" [--ai] (CLI)
config/synonyms.yaml         Georgian <-> English search synonyms (commented)
config/discovery.yaml        store discovery: approval mode, queries, vetting thresholds, denylist
workers/images/              higgs-images Worker: R2 + Cloudflare Images photo service (TypeScript, cf CLI)
deploy/                      nightly.sh, weekly-discover.sh, systemd/ timers, install-timers.sh
docs/redesign-spec.md        the current web page design (user's redesign, 2026-11-25)
docs/scout-spec.md           Scout, the catalog-growing agent (user's spec, 2026-11-25)
docs/scout-todo.md           store problems for Learn to fix later
docs/design.md               the earlier web page design plan + screenshot review
tests/      conftest.py (FakeSession, StubLLM), one test file per module, test_live.py,
            fixtures/<store>/product1.html.gz + .url (real pages)
eval/queries.yaml            search eval queries (+ results.md written by `higgs eval`)
data/                        gitignored: catalog.db, raw/, chroma/, logs/
```

## Milestones

| Milestone | Done when | Status |
|---|---|---|
| M1 Generic scraper on pcshop.ge | `scrape --store pcshop.ge` fills the catalog, tests pass, `docs/stores.md` lists pcshop.ge | done, except the live LLM-fallback test, which waits for the API key |
| M2 Search | `index` builds both indexes, exact part numbers rank first, fusion tests pass | done (hybrid search, eval) |
| M3 LangGraph agent | `ask` returns grounded picks (fixture and real catalog); `chat` handles "anything cheaper?" | done: `ask`, `chat` (CLI and the page's chat panel, MemorySaver memory, "cheaper" below the last pick) |
| M4 Coverage | ee.ge, zoommer.ge and a component shop reported; web_search works | in progress: audit (docs/audit.md), itworks.ge and pclion.ge added (selectors), live checks; electroholic.ge (tRPC API) and veli.store (JS) open |
| M5 Evaluation and demo | `eval` meets targets (0 hallucinated URLs, 0 budget violations, top-3 hit rate ≥ 0.8); README | |
