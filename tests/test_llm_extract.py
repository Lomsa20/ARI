"""Tests for scrapers/llm_extract.py with a stub LLM (no API calls)."""

from conftest import StubLLM

from higgs_agent.catalog.models import Product
from higgs_agent.scrapers.llm_extract import (
    CategoryGuess,
    CategoryGuesses,
    ExtractedProduct,
    SpecPair,
    classify_products,
    extract_with_llm,
)

PAGE = "<html><head><title>BC547</title></head><body><h1>BC547 transistor</h1><b>0.30 ₾</b></body></html>"
URL = "https://shop.ge/p/bc547"


def extracted(**fields) -> ExtractedProduct:
    """A canned LLM answer for the BC547 page; keyword arguments override fields."""
    values = {
        "is_product_page": True,
        "name": "BC547 NPN transistor",
        "price": 0.3,
        "currency": "GEL",
        "part_numbers": ["BC547"],
        "specs": [SpecPair(key="Package", value="TO-92")],
    }
    values.update(fields)
    return ExtractedProduct(**values)


def test_extraction_returns_a_draft_and_uses_native_structured_output(catalog):
    """The LLM's answer becomes a draft; method='json_schema' keeps a Sonnet switch working."""
    llm = StubLLM({"ExtractedProduct": extracted()})
    draft, called = extract_with_llm(llm, catalog, URL, PAGE)
    assert called is True
    assert (draft.name, draft.price, draft.part_numbers) == ("BC547 NPN transistor", 0.3, ["BC547"])
    assert draft.specs == {"Package": "TO-92"}
    assert llm.kwargs == [{"method": "json_schema"}]


def test_extraction_is_cached_by_url_and_content(catalog):
    """Unchanged pages are never sent twice; a changed page is sent again."""
    llm = StubLLM({"ExtractedProduct": extracted()})
    extract_with_llm(llm, catalog, URL, PAGE)
    _, called = extract_with_llm(llm, catalog, URL, PAGE)
    assert called is False and len(llm.calls) == 1
    extract_with_llm(llm, catalog, URL, PAGE.replace("0.30", "0.35"))
    assert len(llm.calls) == 2


def test_non_product_pages_give_no_draft(catalog):
    """When the LLM says 'not a product page' (e.g. a listing), nothing is stored."""
    llm = StubLLM({"ExtractedProduct": extracted(is_product_page=False, name="")})
    assert extract_with_llm(llm, catalog, URL, PAGE)[0] is None


def _product(name: str, url: str) -> Product:
    """An uncategorized product, as the pipeline hands leftovers to the classifier."""
    return Product(store="shop.ge", url=url, name=name, category="other", source="jsonld")


def test_classification_in_batches_with_validated_subcategories(catalog):
    """Leftovers are classified in one call; a subcategory from the wrong category is dropped."""
    router = _product("TP-Link Archer C6", "https://shop.ge/1")
    pen = _product("Stylus pen 2-in-1", "https://shop.ge/2")
    answer = CategoryGuesses(
        items=[
            CategoryGuess(number=1, category="networking", subcategory="router"),
            CategoryGuess(number=2, category="other", subcategory="gpu"),  # nonsense subcategory
        ]
    )
    llm = StubLLM({"CategoryGuesses": answer})
    result = classify_products(llm, catalog, [router, pen])
    assert result == {router.id: ("networking", "router"), pen.id: ("other", None)}
    # Second run: both answers come from the cache, no LLM call.
    assert classify_products(llm, catalog, [router, pen]) == result
    assert len(llm.calls) == 1
