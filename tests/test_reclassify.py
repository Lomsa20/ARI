"""Tests for scrapers/reclassify.py: re-running the rules on stored products, and the
batched LLM pass over what is left in "other" (stub LLM, no network)."""

from conftest import StubLLM
from test_keyword import product

from higgs_agent.catalog import db
from higgs_agent.config import StoreConfig
from higgs_agent.scrapers.llm_extract import CategoryGuess, CategoryGuesses
from higgs_agent.scrapers.reclassify import classify_leftovers, reclassify


def stored(conn, name, category, *, crumb="", url_tail=None, **extra):
    """Save a product as an older scraper run left it (with an outdated category)."""
    p = product(name, 100.0, category=category, specs={"store_category": crumb}, **extra)
    if url_tail:
        p.url = f"https://chip.ge/{url_tail}"
    db.upsert(conn, [p])
    return p


def category_of(conn, p):
    """(category, subcategory) of a stored product, read back from the database."""
    got = db.get_product(conn, p.url)
    return got.category, got.subcategory


def test_reclassify_fixes_misfiled_products_without_refetching(catalog):
    """The 'Graphics Adapters' GPU leaves cables; chip.ge's URL code is applied; a product
    no rule knows becomes 'other'. Everything happens in the database, no network."""
    gpu = stored(
        catalog, "MSI GeForce RTX 5070", "cables_and_adapters", crumb="PC > Graphics Adapters"
    )
    cable = stored(catalog, "hoco UA20 Presage", "other", url_tail="cab333", store="chip.ge")
    unknown = stored(catalog, "Mystery Box 3000", "peripherals")
    stores = [StoreConfig(domain="chip.ge", url_categories={r"^/cab\d": "cables_and_adapters"})]

    result = reclassify(catalog, stores)

    assert category_of(catalog, gpu) == ("pc_components", "gpu")
    assert category_of(catalog, cable) == ("cables_and_adapters", None)
    assert category_of(catalog, unknown) == ("other", None)
    assert result.changed == 3 and result.moves[("cables_and_adapters", "pc_components")] == 1


def test_reclassify_keeps_earlier_llm_answers(catalog):
    """A product the rules can't place keeps the category an LLM gave it (from llm_cache),
    so re-running the rules never undoes an overnight `classify --local` run."""
    archer = stored(catalog, "TP-Link Archer C6 AC1200", "other")
    llm = StubLLM(
        {
            "CategoryGuesses": CategoryGuesses(
                items=[CategoryGuess(number=1, category="networking", subcategory="router")]
            )
        }
    )
    classify_leftovers(catalog, llm)
    assert category_of(catalog, archer) == ("networking", "router")

    reclassify(catalog, stores=[])
    assert category_of(catalog, archer) == ("networking", "router")


def test_classify_leftovers_works_in_batches_and_resumes_from_the_cache(catalog):
    """Only 'other' products are sent, in batches; a second run makes no LLM calls."""
    for i in range(3):
        stored(catalog, f"Gadget {i}", "other")
    stored(catalog, "Intel Core i5-14400F", "pc_components")  # already classified: not sent

    def answer(messages):
        """Classify every listed product as a peripheral."""
        count = messages[1].content.count("\n") + 1
        return CategoryGuesses(
            items=[CategoryGuess(number=n, category="peripherals") for n in range(1, count + 1)]
        )

    llm = StubLLM({"CategoryGuesses": answer})
    seen = []
    result = classify_leftovers(
        catalog, llm, batch_size=2, progress=lambda d, t: seen.append((d, t))
    )
    assert result.changed == 3 and len(llm.calls) == 2  # batches of 2 + 1
    assert seen == [(2, 3), (3, 3)]

    stored(catalog, "Gadget 9", "other")  # new product: only it needs a call
    classify_leftovers(catalog, llm, batch_size=2)
    assert len(llm.calls) == 3


def test_a_failing_batch_is_skipped_not_fatal(catalog):
    """A small local model sometimes returns broken JSON; the overnight run must go on."""
    stored(catalog, "Gadget A", "other")

    def broken(messages):
        """Fail like a model that produced invalid JSON."""
        raise ValueError("invalid JSON")

    result = classify_leftovers(catalog, StubLLM({"CategoryGuesses": broken}))
    assert result.changed == 0
