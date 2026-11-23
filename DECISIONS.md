# Decisions

One line per decision made without asking, newest last (brief: next-round-brief.json).

- 2026-11-23 · Part 6: search_catalog is optional for the model (asked; user chose "Optional"): code's search results go to the model directly.
- 2026-11-23 · 1.1: a typed search or chip click resets only the category (and the page, once Part 2 adds it); price, store and in-stock filters stay, since the brief names only category and page.
- 2026-11-23 · 1.1: page behaviour is tested with headless Firefox (tests/test_page.py, selenium as a dev dependency); the tests skip when Firefox or geckodriver is missing.
- 2026-11-23 · 1.2: complete computers are recognized by title signals (all in one PC, AIO PC, მონობლოკი), Georgian computer sections, plural "Desktops" sections, and processor + memory + disk-size titles; "for Ryzen/Intel" titles are excluded as parts.
- 2026-11-23 · 1.2/5.7: the 14 gamers.ge gaming PCs filed as GPUs were caused by "2×16" vs "2x16" in the breadcrumb's name level; × now counts as x when that level is compared with the name.
- 2026-11-23 · 1.2: the 86 moved products are not re-embedded now (a full `higgs index` would also embed ~15k pending products for hours); tonight's nightly job does it.
- 2026-11-23 · 1.3: the timing hint is the median of the last 20 completed AI answers, kept in data/ai_pick_times.json; start value 35 s (agent median, 2026-11-23); errors and cancelled answers are not counted.
