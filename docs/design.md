# Design plan: parts finder web page (part C)

> **Superseded on 2026-11-25** by the user's redesign, `docs/redesign-spec.md`. This plan
> records the earlier page (dark/light theme, numbered pages, side panel).

Status: **approved 2026-11-22 with five changes, built.** The changes, all applied below:
1. The title appears only in the selected language ("Parts finder" or "ნაწილების მძებნელი").
2. No middle-dot strings and no arrows:
   - "GPU in PC components" (ka: "კომპიუტერის ნაწილები: ვიდეობარათი").
   - The product count and the sort control are separate elements.
   - The store name itself is the link.
   - "From the web (not verified)" is a plain section heading.
3. The AI panel stays above the results, keeps its height while writing (the cards
   don't jump), and can be collapsed (remembered between visits).
4. Every example chip returns real matches. Budget phrases ("under 2000 GEL",
   "2000 ლარამდე") are parsed by code, not an LLM. All chips are in eval/queries.yaml
   (type `chip`, `expect_good: true`), and a test keeps the two lists in sync.
5. A "Know a store we're missing?" box. It queues the domain for store discovery
   (`POST /api/suggest-store` -> the `store_candidates` table).

## Product

A parts finder for Georgian tech stores, for students, hobbyists and PC builders. Its
main job: find a part fast and compare its price across stores. One page, served by
FastAPI (`./run.sh web`), plain HTML/CSS/JS, no build step, works offline.

## Palette roles

Light mode uses the brief's colors unchanged; dark mode keeps the same roles with
values tuned for a dark background. Every text pair was checked against WCAG AA
(4.5:1 for text, 3:1 for focus rings).

| Role | Light | Dark | Used for | Contrast check |
|---|---|---|---|---|
| `--header` | #5DB9EC sky blue | #5DB9EC | the search header: the one bold element | ink on it 7.0 |
| `--on-header` | #13263A ink | #13263A | header text, header focus ring | (white on sky is 2.2: never used) |
| `--accent` | #1565C0 deep blue | #5DB9EC sky | links, primary button, focus ring | 5.8 on white / 7.0 on dark surface |
| `--on-accent` | #FFFFFF | #13263A | button text | 5.8 / 7.0 |
| `--page` | #EEF1F5 silver | #0D1826 | page background | |
| `--surface` | #FFFFFF | #16263A | result cards, filter panel | |
| `--border` | #C0C7D0 silver | #2C3E52 | card borders, dividers | decorative |
| `--ink` | #13263A | #EEF1F5 | main text | 15.4 / 13.5 |
| `--muted` | #5A6878 | #A3B1C2 | store names, "price checked" dates, counts | 5.7 / 7.0 |
| `--highlight` | #FFC72C yellow | #FFC72C | background behind dark text: cheapest store, AI pick | ink on it 9.9 |
| `--alert` | #D32F2F red | #FF8A80 | only discounts, out of stock, errors | 5.0 / 6.7 |

Rules from the brief, kept:
- Yellow is never a text color or a focus ring.
- Red appears only as small signals.
- Sky blue and silver dominate.

Dark mode follows `prefers-color-scheme`. Deep blue fails on dark backgrounds (2.7:1), so
the accent role switches to sky blue.

## Type

- **Noto Sans** (Latin) + **Noto Sans Georgian**: one `font-family` stack. The variable
  `.woff2` files (weights 400–700) are bundled in `static/fonts/`, so nothing loads from
  the internet. Both are open-source (SIL OFL).
- **Monospace only for part numbers** (`ui-monospace, "DejaVu Sans Mono", monospace`, the
  system's own; nothing to bundle).
- Sizes: 14 px for meta text, 16 px body, 20 px product names, 28 px header title.
  Weights: 400 / 600 / 700.

## Wireframe (desktop)

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ SKY BLUE HEADER                                                  [ ქა | EN ] │
│  Parts finder                                                                │
│  ┌──────────────────────────────────────────────────────────┐ ┌────────┐     │
│  │ RTX 4060, Arduino Uno, ვიდეო ბარათი, BC547               │ │ Search │     │
│  └──────────────────────────────────────────────────────────┘ └────────┘     │
│  Try (Arduino Uno) (RTX 5060 under 2000 GEL) (ვიდეო ბარათი 2000 ლარამდე) …    │
└──────────────────────────────────────────────────────────────────────────────┘
  Did you mean arduino uno?
  38 products                                              Sort by [Relevance ▾]
┌ Filters ─────────────┐ ┌ AI pick  qwen3, running on this computer     [Hide] ┐
│ Category             │ │ ▓▓▓▓░░░ Writing… 12 s (usually about a minute)       │
│ ○ All                │ │ "For gaming under 2000 GEL, take [1] …"  (streams)   │
│ ○ PC components  412 │ │ (height reserved while writing)                      │
│ ○ Dev boards      38 │ └──────────────────────────────────────────────────────┘
│ …                    │ ┌──────────────────────────────────────────────────────┐
│ Price, GEL           │ │ MSI GeForce RTX 5060 Ventus 2X 8GB          [AI pick] │
│ [ from ] [ to ]      │ │ GPU in PC components        V531-012R (mono)         │
│ ☑ In stock only      │ │ ▓pcshop.ge           cheapest  in stock    1,599 ₾   │
│ Store                │ │  comphouse.ge                  in stock    1,649 ₾   │
│ ☐ pcshop.ge     4081 │ │ Prices checked 21 Nov                                │
│ ☐ edisonstore.ge     │ └──────────────────────────────────────────────────────┘
│ [Clear filters]      │ From the web (not verified)
└──────────────────────┘ Searching Georgian stores on the web…
┌ Know a store we're   ┐ ┌──────────────────────────────────────────────────────┐
│ missing?             │ │ ESP32 DevKit                                          │
│ [newshop.ge][Suggest]│ │  gamers.ge                     in stock       25 ₾   │
└──────────────────────┘ │ Checked just now on the store's page                 │
                         └──────────────────────────────────────────────────────┘
```

**Mobile (< 720 px):**
- The header shrinks to the title, search box and language switch, and the chips scroll
  sideways.
- Filters move behind a "Filters (2)" button that opens a panel.
- Each store row has two lines: store and price above, "cheapest" and the stock state
  below. Tap targets are at least 44 px.
- The "Know a store we're missing?" box moves below the results.

## Behavior

1. **Catalog results first.** `GET /api/search` returns the grouped results in one
   request, about 0.1 s after the request embedding.
2. **The AI agent next (changed 2026-11-23).** `GET /api/stream` (server-sent events)
   runs the agent (`agent/graph.py`): qwen3 decides which tools to call. The AI panel
   lists each call as it starts and fills in its result and time when it ends ("Searched
   the catalog for “RTX 5060”, up to 2,000 ₾: 13 good matches (0.1 s)"); a price check
   the app adds itself is marked "(added by the app)". The panel shows a progress bar
   with the elapsed time.
   - When the agent searches the web, results are added under "From the web (not
     verified)"; "Web search unavailable" is a quiet note, not an error.
   - The answer is one sentence written by code. It cites the product as `[n]` (a
     button that jumps to its card, with a yellow "AI pick" badge on the card), and the
     store name is a link to the product page.
   - Citations of products not on the page are dropped, never shown.
3. **Without the AI** (Ollama off): "AI pick unavailable", and the web is searched by the
   old rule, only when the catalog has no good match (same as `higgs find`).
4. **Grouping.** One card per `group_key` with one row per store. The cheapest row has
   the yellow highlight, and every row links to the store page.
5. **Price dates.** "prices checked 21 Nov" comes from `scraped_at`; web rows say
   "checked just now".
6. **Filters:**
   - Category (with counts), price min/max in GEL, in stock only, store.
   - Sort by relevance or by price, low to high.
   - Filters re-run the search, and with an empty search box they browse.
7. **Language switch:**
   - ქა/EN switches every UI string and the category names.
   - It's remembered in `localStorage`. The AI answers in the language of the request.
8. **Empty and error states**, each with a next step:
   - Nothing found: suggestions (fewer words, check spelling, remove the price limit)
     plus chips for nearby categories.
   - Relaxed results: a one-line explanation from the search ("Nothing under 1000 GEL;
     cheapest from 1,599").
   - Search failed: "the server isn't answering; is `./run.sh web` still running?".
   - Ollama off: "AI pick unavailable: start Ollama (`ollama serve`)".
9. **Accessibility:**
   - A visible 3 px focus ring (accent; ink on the header).
   - A skip link to the results.
   - Labels on all inputs.
   - `aria-live="polite"` on the result count and the AI panel.
   - Respects `prefers-reduced-motion`: no animated progress bar.

## Checked against the brief

| Brief | Plan |
|---|---|
| FastAPI, one page, no build step, local, `./run.sh web` opens the browser, CLI keeps working | yes; `run.sh` sends `web` to `higgs web`, everything else to `higgs find` |
| Catalog immediately, web appended and labeled, qwen3 streams last via SSE with progress | yes (behavior 1–3) |
| Group across stores, cheapest highlighted | yes (4); grouping relies on `group_key`; 193 products are sold by 2+ stores today |
| Filters: category, price range, in stock, store; sort relevance/price | yes (6) |
| Example chips in Georgian and English; ქა/EN switch | yes (header, 7) |
| Links to store page + when price was scraped | yes (4, 5) |
| Empty and error states suggest what to try next | yes (8) |
| Palette roles, sky blue + dark text on header, yellow only behind dark text, red only small signals | yes (palette table) |
| Georgian-capable fonts bundled offline; mono only for part numbers | yes (type) |
| Responsive, visible focus, dark mode from the same roles, WCAG AA | yes; contrast numbers in the palette table |
| Screenshot and fix | after building: headless Chromium if available, light + dark + mobile |

## Screenshot review (2026-11-22, headless Firefox, light/dark, 1280 px and 390 px)

Found and fixed:
- **Category list:** cut off by an internal scroll box; it now shows all 15 categories.
- **"Try" label:** was centred against two rows of chips; it now aligns with the first row.
- **Chips on phones:** a white default scrollbar under the sideways-scrolling row; it now
  uses the header's colors.
- **Store rows on phones:** took three lines; now store and price share one line, with the
  tags below.
- **Part numbers:** bare store SKUs ("11708", "A2") appeared as part numbers; only codes
  mixing letters and digits are shown now.
- **Same-store variants:** one store's variants under one code (HDMI cable "HD104" in three
  lengths) were grouped as if three stores sold one product. A card now has one row per
  store, and the variants get their own cards.
- **Language memory:** the first, automatic language choice was saved as if the user had
  picked it; now only a click on ქა/EN is remembered.
