# Parts finder — redesign spec

Nov 25, 2026. Design source: "Parts finder redesign" (mockups, 4 pages). This file is the
Markdown copy of "Parts finder — redesign spec" that the frontend follows.

## Overview

Parts finder gets four screens on one shared look: Home, agent Results (desktop and phone),
and a manual Browse page. The app has two modes:

- **Agent mode:** one pick with price, reason and the agent's steps; the user refines it
  in chat.
- **Browse mode:** plain catalog search with filters and no LLM call, so it is instant.

Navigation:

- Home search goes to Results.
- The header link "Browse catalog" goes to Browse.
- Browse's "Ask the agent" goes to Results with the same query.
- The logo goes Home.

Prompt used with Claude Code: "Read docs/redesign-spec.md and restyle the existing frontend
to match it. Keep the current stack and backend API. Don't add a framework or a build step.
Start with the design tokens and shared components, then build the pages in the spec's build
order. Comment every necessary block of code. After each page, run the app, check it at
1440px and 390px wide, and summarize what you changed."

## Screens

Each screen is one route. Results on a phone is the same route below 640px wide. The routes
below are proposals; keep the current ones if they differ.

| Screen | Route | Purpose |
|---|---|---|
| Home | `/` | Empty state: big search, example queries, how it works |
| Results (chat) | `/?q=…` starts a conversation, `/?c=<id>` reopens one | The agent as a conversation (redesign 2, below) |
| Browse | `/browse?q=…` | Manual search with full filters, no agent |

### Home

- **Header:** logo and "Parts finder" on the left. Nav on the right: Browse catalog,
  History, and a language toggle (ქარ / EN).
- **Hero,** centered at 780px max:
  - a mono eyebrow, "GEORGIAN TECH STORES · ONE SEARCH";
  - a 60px two-line H1, "Describe the part. / Get one clear pick.";
  - a one-line subline.
- **Search:** a 64px field and an accent Search button. Under it, a helper line: type in
  English or ქართულად, and "under 1500" is read as a budget.
- **Example chips** (44px pills). Each one runs its query: Arduino Uno, RTX 5060 under 2000
  GEL, ვიდეო ბარათი 2000 ლარამდე, HDMI კაბელი, BC547 transistor, უსადენო მაუსი, 27 inch
  monitor under 600 GEL, ESP32.
- **Three step cards,** 01–03: Describe it your way; The agent does the legwork; One pick,
  with the why.

### Results, desktop

- **Header** with a compact 52px search field showing the current query.
- **"Did you mean …?"** line under the header, when the backend returns a correction.
- **Three columns** in a wrapping row: Filters (basis 232px), Main (basis 560px, takes the
  leftover width), Refine chat (basis 340px).
- **Main,** top to bottom:
  - the agent pick card;
  - the match count with sort;
  - result rows;
  - "Showing 1–24 of N" with Load more.
- **Filters:**
  - category radios with counts (top 5, then "Show 10 more");
  - price from–to in ₾;
  - store checkboxes;
  - "Only prices checked live".
- **Chat:**
  - Refine / History tabs, and New chat;
  - below them, the messages, quick chips, and a textarea with a send button.

### Results, phone (below 640px)

- **Header:** logo button, search field, and a Filters icon button that opens the filters as
  a sheet.
- **Compact pick card.** The agent's steps fold behind a "4 steps · how?" button.
- **Compact rows:** 56px photo, name, store with price marker, and the price on the right.
- **Chat:** a bar fixed to the bottom, with quick chips, a one-line input and send. Earlier
  messages open as a sheet.

### Results as a chat (redesign 2, 2026-11-25)

The second mockup set ("Parts finder redesign (1)") replaces the three-column Results page
with a conversation. Home and Browse are unchanged.

- **Desktop:** a sidebar (248px, `--bg`) and the conversation (white).
  - **Sidebar:** logo, "+ New chat", "Browse catalog", the conversations grouped by
    Today / Yesterday / Earlier (the open one shaded), and at the bottom the model
    ("qwen3 · local") and the language toggle.
  - **Top bar:** the conversation's title ("RTX 5060, then laptops") and "Open in Browse".
- **A turn:**
  - The user's message is a grey pill on the right.
  - The agent's turn starts with an ink avatar and its steps folded into one mono line
    ("✓ Searched catalog · 22 found · 7 prices checked live ›"); a click unfolds them.
  - Then the answer sentence, with the product name in bold.
  - Then two product cards: the pick ("Best within budget", ink border) and its alternative
    ("Best value · 299 ₾ cheaper, ~95% of the speed").
  - Then "See all 22 matches →".
- **A follow-up that carries constraints over** ("okay what about laptop"):
  - A grey box "Searching for [Laptop ×] [RTX 5060 ×] [≤ 2,000 ₾ ×]": the new chip is
    filled ink, carried ones white.
  - A line under the box: "RTX 5060 and the budget carried over from your last message.
    Remove one to drop it."
- **When the constraints can't all be met:**
  - "No exact match · widened the search".
  - The two closest options: "Keeps the RTX 5060 · over budget" and "Fits 2,000 ₾ · weaker
    GPU".
  - The question "Which matters more to you: the RTX 5060 or the 2,000 ₾ budget?", with
    answer chips: "Keep RTX 5060, raise the budget", "Keep 2,000 ₾, any GPU", "RTX 4050 is
    fine".
- **Composer:** a rounded field "Ask a follow-up — “cheaper?”, “only MSI”, “for gaming”"
  with a round accent send button. Under it: "The agent can be wrong. Prices are checked
  live on store pages when possible."
- **Phone:**
  - Top bar: a menu button (the sidebar as a sheet), the title, and a pencil (new chat).
  - Cards are compact, with the price on the right.
  - The question's answer chips sit above the composer ("Ask a follow-up…").

### Browse

- **Header:** the same as the other screens, except that the nav shows "Ask the agent"
  instead of "Browse catalog".
- **Title** "Browse the catalog" with the subline "Plain search and filters — instant, no
  agent in the loop." On the right, a "Not sure which fits? Ask the agent" button opens
  Results with the same query.
- **Filters:** all 16 categories with counts, price, store, and "In stock only".
- **Toolbar:**
  - "N results for "query"";
  - sort: Relevance, price low to high, price high to low, Newest;
  - a grid/list toggle.
- **Grid:** auto-fill columns at least 300px wide. Each product card has a 168px photo area.
- **Footer:** "Showing 6 of N" with a Show more button.

## Components

Build these once and reuse them on every page. Sizes are in px; colors refer to the tokens
in [Visual system](#visual-system).

| Component | Used on | Spec |
|---|---|---|
| Header | All | White surface with a 1px bottom border. Content max 1376px, padding 12 / 32. Wraps on narrow screens. |
| Search field | All | 1.5px ink border, search icon on the left, accent button beside it. Height 64 on Home, 52 on Results and Browse, 46 on phone. |
| Agent pick card | Results | Ink background, radius 22, padding 26. Top row: "Agent's pick" label and the model name in mono. Body: 128 photo, store, 28px name, one-line reason, 36px mono price, live badge. Actions: light "Open at store" button, plus outlined "Why this one?" and a compare button. Then an alternative strip and the steps row. |
| Agent steps | Pick card, chat | Ordered list in 12px mono with arrows between steps. A check icon marks a step with results. A dash marks one that found nothing, like "Web · nothing usable". |
| Result row | Results | 76 photo, category, name as a link, store with price marker, 20px mono price on the right, 44px Open button. Rows share one white box with dividers. |
| Product card | Browse | 168px photo area, body padding 16 / 18, price and Open pinned to the bottom. |
| Price marker | Rows, cards, pick | Live: filled 8px dot in `--live` and "Live price · just now". Not verified: hollow 2px ring in `--unverified`, "catalog price", and a muted price. |
| Category filter | Results, Browse | Radio rows 44px tall with the count right-aligned in 12px mono. The selected row gets `--accent-soft`. |
| Chip | Home, chat | Pill, 44px tall, 1px border, white background. |
| Refine chat | Results | User bubble in accent, radius 16 16 4 16. Agent bubble on `--bg` with a mono steps line above the answer. Quick chips sit above a textarea and a 44px send button. |
| Language toggle | Header | Two-button segmented control with `aria-pressed`. The selected button is white with a light shadow. |

## Visual system

The design uses one light neutral theme with one accent color, plus a monospace font for
numbers. Put these tokens in one shared stylesheet and use them everywhere.

```css
:root {
  --bg: #F2F3F5;
  --surface: #FFFFFF;
  --ink: #111318;
  --text-2: #4B5260;
  --text-3: #5F6673;
  --placeholder: #6B7280;
  --border: #DDE0E5;
  --border-strong: #C9CDD4;
  --divider: #EBEDF0;
  --accent: #1F4FD1;
  --accent-hover: #163A9E;
  --accent-soft: #EEF2FC;
  --live: #15803D;
  --unverified: #B4530A;
  --photo-bg: #ECEEF1;
  --icon-muted: #8A919E;

  --pick-bg: #111318;
  --pick-raised: #1A1E25;
  --pick-photo: #1E222A;
  --pick-line: #2A2F38;
  --pick-border: #3A404C;
  --pick-text: #F2F3F5;
  --pick-text-2: #C9CED8;
  --pick-text-3: #A3AAB8;
  --pick-live: #4ADE80;
  --pick-check: #7EE2A8;

  --font-sans: 'Inter', 'Noto Sans Georgian', system-ui, sans-serif;
  --font-mono: 'JetBrains Mono', ui-monospace, monospace;
}
```

- **Accent options:** the design offers #111318, #0F766E and #B4380C as alternatives to
  blue. Changing `--accent` alone should restyle every accent use.
- **Fonts:** Inter 400–700, JetBrains Mono 400–600, and Noto Sans Georgian 400–700 (the spec
  says to load them from Google Fonts; this app bundles them instead, see DECISIONS.md).
  Georgian characters fall back to Noto Sans Georgian automatically.
- **Type scale:**
  - H1: 60 (Home);
  - page title: 30;
  - pick name: 28;
  - section heading: 22;
  - item name: 17;
  - body: 15–16;
  - meta: 13;
  - agent steps: 12.
- **Mono text:** prices, filter counts, agent steps and the Home eyebrow.
- **Radii:**
  - 10 for small controls;
  - 12–14 for buttons and fields;
  - 16–18 for cards and panels;
  - 22 for the pick card;
  - 999 for chips.
- **Layout:** content max width 1376px. Column rows use flex-wrap, so they stack on phones
  with no sideways scroll.
- **Accessibility:**
  - every touch target is at least 44px;
  - text contrast is at least 4.5:1;
  - live and unverified prices differ in marker shape, not just color;
  - every input has a label, even a visually hidden one;
  - icon-only buttons get `aria-label`;
  - Georgian strings get `lang="ka"`.

## Data

In the design, `[price]`, gray photo boxes and the sixth Browse card are placeholders. Fill
them from these backend fields (mapped to the names the API already uses).

| Field | Shown in | Notes |
|---|---|---|
| name, category, store, url, photo | Rows, cards, pick card | Store links open in a new tab |
| price (₾) | Everywhere | Mono, two decimals |
| price status, checked at | Price marker | Live or catalog; "just now" comes from the check time |
| pick reason | Pick card | One sentence from the agent |
| pick alternative (name, price) | Pick card strip | Hide the strip when there is none |
| steps (label, detail, found or empty) | Pick card, chat | From the agent's trace |
| model name | Pick card | e.g. "qwen3 · running locally" |
| total matches, did-you-mean | Results header | Hide the line when there is no correction |
| category counts | Filters | Per query when available |

## Build order

1. Tokens and fonts in one shared stylesheet.
2. Header, search field, buttons and chips.
3. Result row, product card and price marker.
4. Results page: filters and rows first, then the pick card with steps, then the chat
   column.
5. Phone layout below 640px: filter sheet and bottom refine bar.
6. Home page.
7. Browse page: its route, full filters and the grid/list toggle.

## Done when

- No sideways scroll at 390px wide.
- Every control is reachable with Tab and shows a visible focus ring.
- Unverified prices show the hollow marker and a muted price.
- Georgian text renders in Noto Sans Georgian.
- Browse loads results without calling the LLM.
- Changing `--accent` restyles every accent use.
