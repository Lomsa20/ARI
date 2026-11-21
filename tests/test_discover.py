"""Tests for scrapers/discover.py: sitemaps, language versions, filters, end-to-end discovery."""

from conftest import fake_client, make_response

from higgs_agent.config import StoreConfig
from higgs_agent.scrapers.discover import (
    NON_PRODUCT_SITEMAP,
    dedupe_key,
    discover,
    make_excluder,
    parse_sitemap,
    pick_language,
    prefer_language,
)

INDEX = """<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://shop.ge/sitemap-post-type-page.xml</loc></sitemap>
<sitemap><loc>https://shop.ge/sitemap-post-type-product.xml</loc></sitemap>
<sitemap><loc>https://shop.ge/sitemap-taxonomy-product_cat.xml</loc></sitemap>
</sitemapindex>"""

URLSET = """<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
 xmlns:xhtml="http://www.w3.org/1999/xhtml" xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">
<url><loc>https://shop.ge/ka-ge/shop/ram-ka/</loc>
  <image:image><image:loc>https://shop.ge/ram.jpg</image:loc></image:image>
  <xhtml:link rel="alternate" hreflang="en" href="https://shop.ge/shop/ram/"/>
  <xhtml:link rel="alternate" hreflang="ka-ge" href="https://shop.ge/ka-ge/shop/ram-ka/"/>
</url>
<url><loc>https://shop.ge/shop/ram/</loc>
  <xhtml:link rel="alternate" hreflang="en" href="https://shop.ge/shop/ram/"/>
</url>
<url><loc>https://shop.ge/shop/mouse/?a=1&amp;b=2</loc></url>
</urlset>"""


def test_sitemap_index_and_product_children():
    """WooCommerce indexes list pages, products and categories; only products are followed."""
    children, entries = parse_sitemap(INDEX)
    assert len(children) == 3 and not entries
    products = [c for c in children if "product" in c and not NON_PRODUCT_SITEMAP.search(c)]
    assert products == ["https://shop.ge/sitemap-post-type-product.xml"]


def test_urlset_with_hreflang_and_images():
    """<image:loc> must not be mistaken for the page URL; hreflang gives the English version."""
    _, entries = parse_sitemap(URLSET)
    assert entries[0].url == "https://shop.ge/ka-ge/shop/ram-ka/"
    assert pick_language(entries[0], "en") == "https://shop.ge/shop/ram/"
    assert entries[2].url == "https://shop.ge/shop/mouse/?a=1&b=2"  # &amp; decoded


def test_one_language_per_product():
    """Georgian stores list each product 2-3 times (ka/en/ru); we keep one version."""
    zoommer = ["https://zoommer.ge/it/router-p38837", "https://zoommer.ge/en/it/router-p38837"]
    assert prefer_language(zoommer, "en") == ["https://zoommer.ge/en/it/router-p38837"]
    # ee.ge translates the slug too, so only the product id ("-p2273") links the two.
    ee = ["https://ee.ge/kompiuterebi/acer-p2273", "https://ee.ge/en/computers/acer-p2273"]
    assert prefer_language(ee, "en") == [ee[1]]
    dac = [f"https://dac.ge/{lang}/?product=4942" for lang in ("ka", "en", "ru")]
    assert prefer_language(dac, "en") == ["https://dac.ge/en/?product=4942"]


def test_trailing_model_numbers_are_not_product_ids():
    """'-4060' is a GPU model, not an id: two different cards must not collapse into one."""
    assert dedupe_key("https://x.ge/shop/msi-rtx-4060/") != dedupe_key(
        "https://x.ge/shop/asus-rtx-4060/"
    )


def test_excluder_skips_filtered_listings_and_out_of_scope_sections():
    """'/vendor=apple/' pages are listings; furniture is out of scope; products pass."""
    excluded = make_excluder(StoreConfig(domain="breezy.ge"))
    assert excluded("https://breezy.ge/en/smartphone/vendor=apple/series=iphone-16")
    assert excluded("https://ee.ge/en/furniture/sofa-p12")
    assert not excluded("https://breezy.ge/en/smartphone/apple-iphone-14-pro-max")


def test_discover_end_to_end_with_robots_sitemaps():
    """robots.txt -> sitemap index -> product sitemap -> English product URLs (offline)."""
    client = fake_client(
        {
            "https://shop.ge/robots.txt": make_response(
                "https://shop.ge/robots.txt",
                body="User-agent: *\nDisallow: /cart\nSitemap: https://shop.ge/sitemap.xml",
                headers={"content-type": "text/plain"},
            ),
            "https://shop.ge/sitemap.xml": INDEX,
            "https://shop.ge/sitemap-post-type-product.xml": URLSET,
        }
    )
    found = discover(client, StoreConfig(domain="shop.ge"), is_product_page=lambda u, h: True)
    assert found.method == "sitemap"
    assert found.urls == ["https://shop.ge/shop/ram/", "https://shop.ge/shop/mouse/?a=1&b=2"]
    # The page and category sitemaps were never requested.
    assert "https://shop.ge/sitemap-post-type-page.xml" not in client.session.calls


def test_discover_falls_back_to_default_sitemap_path():
    """pclion.ge lists dead sitemaps in robots.txt; /sitemap.xml still works."""
    client = fake_client(
        {
            "https://x.ge/robots.txt": make_response(
                "https://x.ge/robots.txt",
                body="Sitemap: https://x.ge/broken-sitemap/",
                headers={"content-type": "text/plain"},
            ),
            "https://x.ge/sitemap.xml": "<urlset><url><loc>https://x.ge/product/a</loc></url>"
            "<url><loc>https://x.ge/product/b</loc></url></urlset>",
        }
    )
    found = discover(client, StoreConfig(domain="x.ge"), is_product_page=lambda u, h: True)
    assert found.urls == ["https://x.ge/product/a", "https://x.ge/product/b"]
