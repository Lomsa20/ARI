# Decisions

One line per decision made without asking, newest last (brief: next-round-brief.json).

- 2026-11-23 · Part 6: search_catalog is optional for the model (asked; user chose "Optional"): code's search results go to the model directly.
- 2026-11-23 · 1.1: a typed search or chip click resets only the category (and the page, once Part 2 adds it); price, store and in-stock filters stay, since the brief names only category and page.
- 2026-11-23 · 1.1: page behaviour is tested with headless Firefox (tests/test_page.py, selenium as a dev dependency); the tests skip when Firefox or geckodriver is missing.
- 2026-11-23 · 1.2: complete computers are recognized by title signals (all in one PC, AIO PC, მონობლოკი), Georgian computer sections, plural "Desktops" sections, and processor + memory + disk-size titles; "for Ryzen/Intel" titles are excluded as parts.
- 2026-11-23 · 1.2/5.7: the 14 gamers.ge gaming PCs filed as GPUs were caused by "2×16" vs "2x16" in the breadcrumb's name level; × now counts as x when that level is compared with the name.
- 2026-11-23 · 1.2: the 86 moved products are not re-embedded now (a full `higgs index` would also embed ~15k pending products for hours); tonight's nightly job does it.
- 2026-11-23 · 1.3: the timing hint is the median of the last 20 completed AI answers, kept in data/ai_pick_times.json; start value 35 s (agent median, 2026-11-23); errors and cancelled answers are not counted.
- 2026-11-23 · 2.1: totals count cards (one per product, however many stores sell it), in stock by default, so PC components shows 1,563 products in 66 pages, not 2,832 listings in 118; the filter panel's category counts now count the same way so both numbers agree.
- 2026-11-23 · 2.1/2.7: browsing (no words in the request) is paged in SQL by product group; a text search ranks the top 240 hits once (about +0.5 s over 24) and caches that list 10 minutes, so its pages are slices of one list; at the cap the header says "Top N matches".
- 2026-11-23 · 2.2: page links use « ‹ › » for first/previous/next/last, each with an aria-label in both languages.
- 2026-11-23 · 2.4: tie-breakers: the group key (browse SQL) and the card id (price and stores sorts of a text search); the ranking order itself is cached, so pages can't reshuffle.
- 2026-11-23 · 3.2: store-specific extractors are CSS selectors in config/stores.yaml (`extract:`), read by one generic module (scrapers/selectors.py), keeping the rule "store quirks in config, not code"; the scraper, check_price and the web search all use JSON-LD first, then these selectors.
- 2026-11-23 · 3.2: itworks.ge (no JSON-LD; products are /view/<type>/<id>) and pclion.ge (OpenCart) got selectors; elshop.ge and breezy.ge need none: their pages without usable JSON-LD have no price at all ("price on request", sold-out items listed at 0.00); veli.store renders products with JavaScript and has no sitemap: skipped.
- 2026-11-23 · 3.2: electroholic.ge loads its products from a tRPC API (/api/trpc) behind a JavaScript app; reading it needs an API adapter, not a page extractor: left for a later round.
- 2026-11-23 · 3.3: alta.ge stays blocked (Cloudflare challenge, HTTP 403); zoommer.ge and ee.ge were already scraped. Candidates from web research vetted with the discovery checks: baon.ge (DNS fails), metromart.ge (no JSON-LD; mostly home appliances, and robots.txt disallows its image paths), mobo.ge (no product URLs), onshop.ge (unreachable), onoff.ge (robots.txt disallows everything): none added.
- 2026-11-23 · 3.4: no classifieds added: mymarket.ge answers with a Cloudflare bot challenge; ss.ge's sitemaps are real estate only. A `condition` field (new / used / refurbished / open_box, from JSON-LD itemCondition or the store's selectors) is stored instead, so breezy.ge's used items and pclion.ge's open-box items are flagged and never grouped with new ones. No seller data is stored.
- 2026-11-23 · 3.x: the new stores were scraped with --no-llm; products the rules can't place stay in "other" until tonight's `classify --local`.
- 2026-11-23 · 3.x: two category fixes found while checking the new stores: Georgian "ქეისის ქულერები" (case coolers) and "კომპიუტერის ქეისი" (PC case) were phone cases; graphics card holders were GPUs.
- 2026-11-23 · 4.1: image source order: JSON-LD image, then og:image (megatechnica.ge sends "image": null), then the store's image selector; itworks.ge's og:image is a site banner, so its selector reads the gallery instead.
- 2026-11-23 · 4.2: thumbnails are keyed by the image URL (one file per image, shared by listings that use it), WebP quality 80, 160 and 320 px; the page uses srcset (320 px on sharp screens) since cards have no expanded view.
- 2026-11-23 · 4.x: Pillow and cssselect installed into the project's .venv (pip, not system packages) and added to pyproject.toml.
- 2026-11-23 · 5.2: the National Bank of Georgia's API (nbg.gov.ge/gw/api/ct/monetarypolicy/currencies) is fetched by `higgs rates` (nightly) into data/rates.json; with no file at all, the rates valid from 2026-11-21 are built in.
- 2026-11-23 · 5.3: the score table is config/performance.yaml, not data/performance.yaml: data/ is gitignored, so the file would never reach the repo. Source: PassMark G3D Mark and CPU Mark, fetched once; baselines RTX 4060 and Ryzen 5 5600 = 100; only chips sold in the catalog are listed.
- 2026-11-23 · 5.4: "best value" compares score per lari among chips with at least 80% of the best one's score; "cheapest" among real chips when the results have any (not a GPU holder); "exact part" is never claimed by code on its own.
- 2026-11-23 · 5/6: for budget requests the budget rule writes the answer (Best within budget / Best value); the model still decides which tools to call, and its pick is used for requests without a budget.
- 2026-11-23 · 6: the 40 s limit covers the model loop (after code's search and live check); a stopped loop answers with the budget rule when there is one (instant), else the structured pick.
- 2026-11-23 · 6: live checks reuse one polite client per store for the server's lifetime (robots.txt read once); 3 s per page, one page at a time per store.
- 2026-11-23 · 6: the one-line steps replace the AI panel's per-call list; the brief's "→" separators are used there (the earlier no-arrows rule was about links).
- 2026-11-24 · 6: the live step got a 5 s overall deadline (pages still loading keep their catalog price; their result still fills the cache); measured: one step took 17 s without it.
- 2026-11-24 · 6: the web guardrail also runs after a price check settled the pick (BC547 skipped the web that way); the model then answers again with the web results.
- 2026-11-24 · 4: products.image_url got an index; the placeholder check took 44 minutes without it, 0.2 s with it.
- 2026-11-24 · 6: no third timing run while the user was using the app (Ollama busy); run 1 (quiet machine) is the reference, run 2 is reported with its caveat.
