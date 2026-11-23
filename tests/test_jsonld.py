"""Tests for scrapers/jsonld.py: schema.org extraction in its many real-world shapes."""

import gzip
from pathlib import Path

import pytest

from higgs_agent.catalog.categories import map_category
from higgs_agent.catalog.normalize import build_product
from higgs_agent.scrapers.jsonld import (
    extract_jsonld,
    looks_like_product_page,
    page_text,
    parse_html,
    spec_table,
)
from higgs_agent.scrapers.selectors import extract_product

FIXTURES = Path(__file__).parent / "fixtures"


def page(*json_ld: str, body: str = "") -> str:
    """An HTML page with the given JSON-LD blocks."""
    scripts = "".join(f'<script type="application/ld+json">{block}</script>' for block in json_ld)
    return f"<html><head><title>T</title>{scripts}</head><body>{body}</body></html>"


def test_woocommerce_price_specification_graph_and_breadcrumbs():
    """pcshop.ge style: @graph, price inside priceSpecification, double-encoded breadcrumb."""
    html = page("""{"@context": "https://schema.org", "@graph": [
      {"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": 1, "item": {"name": "Home"}},
        {"@type": "ListItem", "position": 2, "item": {"name": "HDMI Cables &amp;amp; Adapters"}},
        {"@type": "ListItem", "position": 3, "item": {"name": "Vention HDMI Transmitter"}}]},
      {"@type": "Product", "name": "Vention HDMI Transmitter", "sku": "I36051",
       "offers": [{"@type": "Offer", "availability": "https://schema.org/InStock",
         "priceSpecification": [{"price": "249.00", "priceCurrency": "GEL"}]}]}]}""")
    draft = extract_jsonld(html, "https://pcshop.ge/shop/vention/")
    assert draft is not None
    assert (draft.name, draft.price, draft.currency, draft.in_stock) == (
        "Vention HDMI Transmitter",
        "249.00",
        "GEL",
        True,
    )
    assert draft.sku == "I36051"
    assert draft.breadcrumbs == ["HDMI Cables & Adapters"]  # "Home" and the name removed


def test_aggregate_offer_with_nested_offers():
    """An AggregateOffer wraps the real offers; the first priced one wins."""
    html = page("""{"@type": "Product", "name": "ESP32 DevKit", "brand": {"@type": "Brand", "name": "Espressif"},
      "mpn": "ESP32-DEVKITC-32D",
      "offers": {"@type": "AggregateOffer", "lowPrice": "25", "priceCurrency": "GEL",
                 "offers": [{"@type": "Offer", "price": "27.50", "priceCurrency": "GEL"}]}}""")
    draft = extract_jsonld(html, "https://x.ge/p/1")
    assert draft.price == "27.50"
    assert draft.brand == "Espressif"
    assert draft.part_numbers == ["ESP32-DEVKITC-32D"]


def test_several_products_pick_the_page_product():
    """Related products are also Product objects; the one with this page's URL is ours."""
    html = page(
        """{"@type": "Product", "name": "Related cable", "url": "https://x.ge/p/2",
            "offers": {"price": "5", "priceCurrency": "GEL"}}""",
        """{"@type": "Product", "name": "Main router", "url": "https://x.ge/p/1",
            "offers": {"price": "99", "priceCurrency": "GEL"}}""",
    )
    assert extract_jsonld(html, "https://x.ge/p/1?utm_source=fb").name == "Main router"


def test_sloppy_json_is_still_read():
    """Trailing commas and raw newlines in strings break strict JSON but not browsers."""
    html = page(
        '{"@type": "Product", "name": "Mouse", "description": "line one\nline two",'
        ' "offers": {"price": 30, "priceCurrency": "GEL",},}'
    )
    assert extract_jsonld(html, "https://x.ge/m").price == 30


def test_product_group_price_from_variants():
    """A ProductGroup has no own offer; its variants carry the prices."""
    html = page("""{"@type": "ProductGroup", "name": "USB-C cable",
      "hasVariant": [{"@type": "Product", "offers": {"price": "12", "priceCurrency": "GEL"}}]}""")
    assert extract_jsonld(html, "https://x.ge/c").price == "12"


def test_product_without_price_goes_to_the_llm_fallback():
    """No price in the JSON-LD = not usable: None makes the pipeline try the LLM."""
    html = page('{"@type": "Product", "name": "Push-button 464 B"}')
    assert extract_jsonld(html, "https://dac.ge/en/?product=1") is None


def test_spec_table_needs_three_rows():
    """2-column tables become specs; tiny layout tables are ignored."""
    tree = parse_html(
        "<table><tr><th>Socket</th><td>AM5</td></tr><tr><th>Cores</th><td>8</td></tr>"
        "<tr><th>TDP</th><td>65 W</td></tr></table>"
        "<table><tr><td>Delivery</td><td>2 days</td></tr></table>"
    )
    assert spec_table(tree) == {"Socket": "AM5", "Cores": "8", "TDP": "65 W"}


def test_page_text_keeps_meta_and_drops_navigation():
    """The LLM gets the meta tags (dac.ge keeps names only there) but no menus or scripts."""
    html = (
        '<html><head><meta property="og:title" content="DAC Components – Push-button 464 B">'
        "<script>var tracking = 1;</script></head>"
        "<body><nav>Home Catalogue Login</nav><main><h1>Push-button</h1><p>Model: VT16061C</p></main>"
        "</body></html>"
    )
    text = page_text(html, "https://dac.ge/en/?product=4942")
    assert "OG:TITLE: DAC Components – Push-button 464 B" in text
    assert "Model: VT16061C" in text
    assert "Login" not in text and "tracking" not in text


def test_product_page_detection():
    """Discovery's cheap test: JSON-LD Product, or a GEL price next to a buy button."""
    assert looks_like_product_page("u", page('{"@type": "Product", "name": "X"}'))
    assert looks_like_product_page(
        "u", page(body="<b>0.30 ₾</b><button>კალათაში დამატება</button>")
    )
    assert not looks_like_product_page("u", page(body="<p>About us</p>"))


# ===== Real pages saved from working stores (tests/fixtures/<store>/product*.html.gz) =====
CASES = sorted(FIXTURES.glob("*/product*.html.gz"))


@pytest.mark.parametrize("path", CASES, ids=[f"{p.parent.name}/{p.name}" for p in CASES])
def test_real_store_pages(path: Path):
    """Regression test: every store that worked once must keep yielding a GEL product,
    from its JSON-LD or (itworks.ge, pclion.ge) its CSS selectors in config/stores.yaml."""
    url = path.with_name(path.name.replace(".html.gz", ".url")).read_text().strip()
    draft, source = extract_product(gzip.decompress(path.read_bytes()).decode("utf-8"), url)
    assert draft is not None, f"no product data in {path}"
    product = build_product(
        draft, url=url, store=path.parent.name, source=source, category="other", subcategory=None
    )
    assert product is not None and product.price_gel and product.price_gel > 0
    assert len(product.name) > 3


def test_missing_jsonld_name_falls_back_to_the_page_title():
    """megatechnica.ge leaves the JSON-LD name empty; og:title (minus the store name) fills it."""
    html = page(
        '{"@type": "Product", "name": "", "offers": {"price": "79", "priceCurrency": "GEL"}}'
    )
    html = html.replace(
        "<head>",
        '<head><meta property="og:title" content="Sven AP-B700MV | Megatechnica">'
        '<meta property="og:site_name" content="Megatechnica">',
    )
    draft = extract_jsonld(html, "https://megatechnica.ge/en/product/4972")
    assert (draft.name, draft.price) == ("Sven AP-B700MV", "79")


def test_grouped_spec_cells_are_split_into_their_own_specs():
    """pcshop.ge puts 'Key: value' lines under section rows; each line becomes one spec."""
    tree = parse_html(
        "<table>"
        '<tr><th>General</th><td><b>Brand: </b><a href="/brand/kingston">Kingston</a><br>'
        "<b>Part Number: </b>KF568C34BWEAK2-32<br><b>Barcode: </b>740617342871<br></td></tr>"
        "<tr><th>Main</th><td>Model: FURY Beast White</td></tr>"
        "</table>"
    )
    specs = spec_table(tree)
    assert specs["Brand"] == "Kingston" and specs["Part Number"] == "KF568C34BWEAK2-32"
    assert "General" not in specs


def test_schema_org_object_embedded_in_javascript():
    """dac.ge has no ld+json tag: the Product sits inside `var result = {..., "jsonld":
    {...}}` with PHP-escaped slashes. It must still be found, and title_name must replace
    the bare-code JSON-LD name ("AR001 UNO R3 CH340 CHIP") with the page title's name."""
    path = FIXTURES / "dac.ge" / "product1.html.gz"
    html = gzip.decompress(path.read_bytes()).decode("utf-8")
    assert 'type="application/ld+json"' not in html
    plain = extract_jsonld(html, "https://dac.ge/en/?product=5599")
    assert plain.name == "AR001 UNO R3 CH340 CHIP" and plain.currency == "GEL"
    named = extract_jsonld(
        html, "https://dac.ge/en/?product=5599", title_name="^DAC Components – (.+)$"
    )
    assert named.name == "Development board AR001 UNO R3 CH340"
    assert map_category([], name=named.name) == ("dev_boards", "arduino")


def test_embedded_objects_are_only_a_fallback():
    """A page with a real ld+json tag is read from it; JSON in other scripts is ignored."""
    script = '<script>var x = {"@context":"https:\\/\\/schema.org","@type":"Product","name":"Wrong","offers":{"price":"1","priceCurrency":"GEL"}};</script>'
    html = page(
        '{"@type": "Product", "name": "Right", "offers": {"price": "5", "priceCurrency": "GEL"}}',
        body=script,
    )
    assert extract_jsonld(html, "https://x.ge/p").name == "Right"


def test_og_image_when_the_jsonld_has_none():
    """megatechnica.ge's JSON-LD has "image": null; the page's og:image is the photo."""
    html = page(
        '{"@type": "Product", "name": "Honor X7d", "image": null, "offers": {"price": "499", "priceCurrency": "GEL"}}'
    )
    html = html.replace("<head>", '<head><meta property="og:image" content="/storage/x.jpg">')
    draft = extract_jsonld(html, "https://www.megatechnica.ge/en/product/8143")
    assert draft.image_url == "https://www.megatechnica.ge/storage/x.jpg"
