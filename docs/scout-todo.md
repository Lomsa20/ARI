# Scout: stores for Learn to fix later

Problems found in stores' recipes or selectors that Learn (`higgs scout learn`) should fix
before Refresh reads these stores from recipes (build step 6; until then the nightly
scrape reads them with config/stores.yaml). Newest first.

| Store | Problem | Found | What Learn needs |
|---|---|---|---|
| pclion.ge | Learned availability is inverted: the model took the sold-out text (`.spec-value:contains('ამოყიდულია!')`) as the in-stock sign, so in-stock pages read "unknown" (0/5 agree with the hand-written `#button-cart` / `#button-outstock`). | 2026-11-26, recipe v1 | Validate availability as well: on pages the catalog knows are in stock, the recipe must say in stock (or keep the hand-written stock selectors). |
| pclion.ge | Learned image is the carousel's 500 px copy (`#myCarousel .f-carousel__slide img@src`); the hand-written selector reads the 1,400 px gallery original (`[data-fancybox=gallery]@data-src`). Same photo, 4/5 pages differ by size only. | 2026-11-26, recipe v1 | Prefer the largest image (the trimmed page drops `data-*` attributes, as the spec says, so the model can't see `data-src`). |
| itworks.ge | Stock is unknown on 457 of 1,888 products (~25%): neither `#stock-by-branches-container .in-stock` nor `.out-of-stock` matches their pages. The same in the nightly scrape (config/stores.yaml) and the hand-written recipe (config/scout/itworks.ge.json). | 2026-11-25, step 2 run | Find the stock marker those pages use instead, and validate availability on a sample that includes them. |
