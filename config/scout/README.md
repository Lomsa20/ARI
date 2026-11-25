# Hand-written Scout recipes

Recipes (docs/scout-spec.md "Recipes") live in the catalog's `recipes` table; Learn writes
them. A file here is a recipe written by hand, loaded with
`higgs scout recipe <domain> --set config/scout/<domain>.json` (a new version each time).

- `itworks.ge.json` (Scout build step 2): the store has no JSON-LD, so its fields come from
  CSS selectors, copied from its `extract:` block in config/stores.yaml.
  - `url_pattern`: product pages are /view/<type>/<id>; the rest are listings.
  - `name_strip`: "ვიდეობარათი: MSI RTX 5060" becomes "MSI RTX 5060".
  - Availability: `in_stock` is a ✓ in at least one branch, `out_of_stock` its opposite.
  - `image`: the gallery's main picture (its og:image is a site banner).
