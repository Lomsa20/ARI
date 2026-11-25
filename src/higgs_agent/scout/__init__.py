"""Scout: the second agent, which grows the catalog by itself (docs/scout-spec.md).

It finds Georgian tech stores on the web, checks that they are real stores, learns how
to read each one (a "recipe", once per store), and adds their products. Code runs the
pipeline; the model decides at two fixed points only (qualify a store, propose CSS
selectors), never once per product.

Pipeline position: [scout: discover -> qualify -> learn -> ingest -> refresh] -> catalog
-> search -> agent.
"""
