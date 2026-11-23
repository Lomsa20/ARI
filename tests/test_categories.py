"""Tests for catalog/categories.py: keyword mapping onto the taxonomy and scope rules."""

import pytest

from higgs_agent.catalog.categories import (
    TAXONOMY,
    check_category_target,
    classify,
    keep_product,
    map_category,
    url_out_of_scope,
)


def test_every_rule_points_into_the_taxonomy():
    """A typo in a rule would create a category the agent and the LLM prompts don't know."""
    from higgs_agent.catalog.categories import _RULES

    for _, category, subcategory in _RULES:
        assert category in TAXONOMY
        assert subcategory is None or subcategory in TAXONOMY[category]


def test_deepest_breadcrumb_wins():
    """'PC Hardware > CPU': the specific level decides, not the generic one."""
    assert map_category(["Shop", "PC Hardware", "CPU"], name="Intel Core Ultra 9") == (
        "pc_components",
        "cpu",
    )
    # Brands at the end of a path ("... > ACER") are skipped until a level matches.
    assert map_category(["კომპიუტერები", "ლეპტოპები", "ACER"], name="Acer A315") == (
        "computers",
        "laptop",
    )


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Arduino Uno R3 (ATmega328P)", ("dev_boards", "arduino")),
        ("Transistor 2N2222A NPN TO-92", ("electronic_components", "transistor")),
        ("ESP32-WROOM-32D WiFi+BT module", ("dev_boards", "esp32")),
        ("LED Power Supply 75W 12V IP67", ("power", "power_module")),  # not a PC PSU
        ("Lenovo IdeaPad 3 Ryzen 5 8GB 512GB", ("computers", "laptop")),  # not the CPU
        ("Laptop charger 65W USB-C", ("power", "charger")),  # not a laptop
        ("HDMI to VGA adapter", ("cables_and_adapters", "hdmi")),
        ("TP-Link USB WiFi adapter", ("networking", "network_card")),  # not a cable adapter
        ("Kingston USB flash drive 64GB", ("pc_components", "storage")),  # not a USB cable
        ("Samsung LED monitor 24", ("peripherals", "monitor")),  # LED doesn't make it a diode
        ("Apple iPhone 13 Pro დამცავები", ("phones_and_accessories", "screen_protector")),
        ("Rode USB microphone NT-USB", ("audio_and_video", "microphone")),  # USB, not a cable
        ("XLR microphone cable 3m", ("cables_and_adapters", None)),  # a cable, not a microphone
        ("Samsung Galaxy Watch 7 heart rate monitor", ("phones_and_accessories", "wearable")),
        ("Lenovo Legion laptop backpack 16", ("computers", "laptop_accessory")),
        ("Canon INK GI-441 C Cyan", ("printers_and_ink", "ink_and_toner")),
        ("Doom: The Dark Ages Game for Sony PS5", ("gaming", "game")),
        ("Apple iPhone 17 Pro 256GB 8GB RAM", ("phones_and_accessories", "smartphone")),
        ("Ovose Ultraslim Case Skid Series Realme C63", ("phones_and_accessories", "phone_case")),
        ("Xiaomi Redmi Pad 2 8/256GB Wi-Fi", ("phones_and_accessories", "tablet")),
        ("Vents exhaust fan 100 mm", ("out_of_scope", None)),
        ("Gembird SPG3-B-6C Surge Protector 5x1.8m", ("cables_and_adapters", "power_cable")),
        ("SFP 1.25G BiDi 60km 1310/1550", ("networking", "network_card")),
        ("Rosin (Flux) 030 35G", ("tools", "soldering")),  # dac.ge
        ("ლეპტოპის ქვესადგამი", ("computers", "laptop_accessory")),  # "a laptop's stand"
        ('Lenovo Legion R27qe Gen 2 27" Gaming Monitor', ("peripherals", "monitor")),
        ("Crucial 16GB DDR5 5600 SODIMM", ("pc_components", "ram")),
        ("Lenovo Legion H600 Wireless Headset Black", ("peripherals", "headset")),
        ("Tomtoc Defender A42 Laptop Briefcase 16", ("computers", "laptop_accessory")),
        ("OEM Microsoft Windows 11 Pro 64Bit", ("other", None)),
        ("Transistor BC547 B", ("electronic_components", "transistor")),
        ("Triac BT-136 600V 4A", ("electronic_components", None)),  # dac.ge component types
        ("Fuse FUSE 20MM 5.00A", ("electronic_components", None)),
        ("IR photodiode 585 B FOTO DIOD", ("electronic_components", "diode")),
        ("Drill bit 98880 MET HSS 8.0MM", ("tools", None)),
        ("Switch 422 B DIP 3", ("electronic_components", None)),
        ("PS2 mouse interface socket (7106)L", ("electronic_components", "connector")),
        ("USB შემაერთებელი კაბელი 1m", ("cables_and_adapters", "usb")),  # a connecting cable
        ("Push-button 464 B 250V 16A", ("electronic_components", None)),
    ],
)
def test_name_rules(name, expected):
    """Rule order resolves the classic conflicts (charger vs laptop, flash drive vs USB...)."""
    assert map_category([], name=name) == expected


def test_unmatched_products_are_left_for_the_llm():
    """No rule knows 'Archer C6' is a router: None tells the pipeline to ask the LLM."""
    assert map_category([], name="TP-Link Archer C6 AC1200 Black") is None


@pytest.mark.parametrize(
    ("breadcrumbs", "expected"),
    [
        # pcshop.ge files GPUs under "Graphics Adapters": once these sat in cables.
        (["Shop", "PC Hardware", "Graphics Adapters"], ("pc_components", "gpu")),
        (["PC Hardware", "Power Supplies ATX"], ("pc_components", "psu")),  # plural
        (["Shop", "PC Hardware", "Cases"], ("pc_components", "case")),
        # "Tablet" in a laptop section must not make laptops tablets.
        (["Notebooks", "Ultraslim and Tablet Notebooks"], ("computers", "laptop")),
        (["Shop", "Periphery", "Ink Printers"], ("printers_and_ink", "printer")),
        (["Consumables", "Laser Cartridges"], ("printers_and_ink", "ink_and_toner")),
        (["Power Products", "UPS"], ("power", "ups")),
        # elshop.ge's lighting: off-topic, even though "LED strips" alone would be a diode.
        (["Electrical", "Lighting", "LED strips"], ("out_of_scope", None)),
        (["Electrical", "Switches and sockets", "Wall switches"], ("out_of_scope", None)),
        # edisonstore.ge, the component shop: ICs "for power supplies" are ICs, not PSUs.
        (["მთავარი", "მიკროსქემები", "კვების ბლოკების"], ("electronic_components", "ic")),
        (["მთავარი", "მოდულები და სენსორები", "DC/DC კონვერტორები"], ("power", "power_module")),
        (
            ["მთავარი", "ტრანზისტორები", "ველის", "MOS N-FET"],
            ("electronic_components", "transistor"),
        ),
        (["მთავარი", "ოპტო ელექტრონიკა", "ოპტრონები"], ("electronic_components", None)),
    ],
)
def test_breadcrumb_rules_found_in_the_coverage_check(breadcrumbs, expected):
    """Store sections that the 2026-11-21 coverage check (docs/coverage.md) found misfiled."""
    assert map_category(breadcrumbs, name="X 123") == expected


def test_breadcrumb_level_that_is_the_product_name_is_skipped():
    """comphouse.ge ends breadcrumbs with the name; "Laptops" in a bag's name mustn't win."""
    crumbs = ["ნოუთბუქები / აქსესუარები", "ჩანთები", "DELL Wor Laptops 14-16″"]
    assert map_category(crumbs, name='DELL Wor Laptops 14-16"') == (
        "computers",
        "laptop_accessory",
    )


def test_a_section_named_switch_is_not_a_component():
    """dac.ge's "Switch 422 B DIP 3" is a component, but a store section called just
    "Switch" (network switches on a PC site) must not become one."""
    assert map_category(["Network", "Switch"], name="TP-Link TL-SG108") != (
        "electronic_components",
        None,
    )


def test_georgian_gaming_is_not_toys():
    """სათამაშო means both "toy" and "gaming": gamers.ge's gaming PCs must stay visible
    (and be desktops, not GPUs, although their names list the graphics card)."""
    crumbs = ["კომპიუტერები", "სათამაშო კომპიუტერი"]
    assert map_category(crumbs, name="Intel Core i5-14400F | RTX 5060 Ti 8GB") == (
        "computers",
        "desktop",
    )
    assert map_category(["სათამაშოები"], name="Lego") == ("out_of_scope", None)


def test_catch_all_sections_are_skipped():
    """pcshop.ge's "Notebook Accessories > Other Notebook Options": "Other ..." says nothing,
    so the level above decides (an accessory, not a laptop)."""
    crumbs = ["Notebook Accessories", "Other Notebook Options"]
    assert map_category(crumbs, name="Choetech H055 Aluminium Stand") == (
        "computers",
        "laptop_accessory",
    )


def test_name_refines_a_broad_breadcrumb():
    """'Cables' says cable but not which; the name adds the subcategory if it agrees."""
    assert map_category(["Shop", "Cables"], name="UGREEN HDMI 2.1 cable 2m") == (
        "cables_and_adapters",
        "hdmi",
    )
    # A name pointing elsewhere doesn't override the store's section.
    assert map_category(["Shop", "Cables"], name="Kingston SSD 480GB") == (
        "cables_and_adapters",
        None,
    )


def test_store_url_codes_are_used_when_the_rules_find_nothing():
    """chip.ge: '/cab333' is a cable even though the name ('hoco UA20') says nothing."""
    rules = {r"^/cab\d": "cables_and_adapters", r"^/kch\d": "out_of_scope"}
    assert map_category(
        [], name="hoco UA20 Presage", url="https://chip.ge/cab333", url_rules=rules
    ) == (
        "cables_and_adapters",
        None,
    )
    # A name rule still wins over the URL code.
    assert map_category(
        [], name="Kingston USB flash drive", url="https://chip.ge/cab9", url_rules=rules
    ) == ("pc_components", "storage")


def test_url_category_typos_fail_loudly():
    """config/stores.yaml targets are checked against TAXONOMY at load time."""
    assert check_category_target("power/charger") == "power/charger"
    for bad in ("cabels", "power/gpu"):
        with pytest.raises(ValueError):
            check_category_target(bad)


def test_scope_rules():
    """Specialist stores keep everything (off-topic marked, not dropped); mixed stores keep
    only products in a real category."""
    assert keep_product("out_of_scope", mixed_store=False)  # kept, hidden from search
    assert keep_product("other", mixed_store=False)  # tech stores keep uncategorized items
    assert not keep_product("other", mixed_store=True)
    assert not keep_product("out_of_scope", mixed_store=True)
    assert keep_product("computers", mixed_store=True)
    assert map_category(["სამკაულები", "ბეჭდები"], name="ring") == ("out_of_scope", None)


def test_url_scope_uses_word_boundaries():
    """'sport' must not match 'transport', nor 'iron' match 'environment'."""
    assert url_out_of_scope("https://ee.ge/sitemap/products/furniture-c26.xml")
    assert not url_out_of_scope("https://x.ge/en/transport-case-p1")
    assert not url_out_of_scope("https://x.ge/en/environment-sensor-p2")


# ===== Complete computers are never parts (brief 1.2 and 5.7, 2026-11-23) =====
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        # The bug: an all-in-one written with spaces fell through to the CPU rule ("Athlon").
        (
            "HP 205 G4 22 All in One PC | AMD Athlon Silver 3050U | 4GB RAM | 120GB SSD",
            ("computers", "desktop"),
        ),
        ("Lenovo AIO PC 24 Core i5", ("computers", "desktop")),
        ("Lenovo მონობლოკი 24", ("computers", "desktop")),
        # Described by its parts: the GPU in the title must not make it a GPU.
        (
            "Gladius 5 Ryzen 5 5500 RTX 5050 8GB MSI A520M RAM 16GB SSD 480GB",
            ("computers", "desktop"),
        ),
        (
            "AMD Ryzen 5 2400G | Gigabyte GA-A320M-H | 8GB DDR4 | HDD 500GB",
            ("computers", "desktop"),
        ),
        # Still parts or other things:
        ("ASUS ProArt LC 360 — 360 mm AIO Liquid CPU Cooler", ("pc_components", "cooling")),
        ("BOYA BY-V3 Microphone All in one", ("audio_and_video", "microphone")),
        ("Fifine desktop microphone", ("audio_and_video", "microphone")),
        ("AMD Ryzen 5 5600 Processor", ("pc_components", "cpu")),
        ("MSI GeForce RTX 5060 Ventus 2X 8GB", ("pc_components", "gpu")),
    ],
)
def test_complete_computers_are_not_parts(name, expected):
    """Title signals of a whole computer (all in one, AIO PC, მონობლოკი, or a processor
    + memory + disk size) win over the chip names that would file it as a CPU or GPU;
    AIO coolers and desktop microphones keep their own categories."""
    assert map_category([], name=name) == expected


@pytest.mark.parametrize(
    ("breadcrumbs", "name"),
    [
        (["Computers", "PCShop Desktops"], "Saber 5 Ryzen 5 5500 RTX 5050 8GB"),
        (["კომპიუტერები", "AIO კომპიუტერი"], "HP 205 G4 22"),
        (["კომპიუტერები", "საოფისე კომპიუტერი"], "Celeron G3930 | 8GB DDR4 | 400W"),
        # gamers.ge repeats the name as the last level, with "×" where the name has "x":
        # that level must be skipped, or "RTX 5070" in it files the PC as a GPU.
        (
            [
                "კომპიუტერები",
                "სათამაშო კომპიუტერი",
                "AMD Ryzen 9 9950X | RTX 5070 12GB | 2×16 DDR5",
            ],
            "AMD Ryzen 9 9950X | RTX 5070 12GB | 2x16 DDR5",
        ),
    ],
)
def test_store_sections_of_complete_computers(breadcrumbs, name):
    """pcshop.ge's "PCShop Desktops" and gamers.ge's AIO / office / gaming computer
    sections file their products as computers, whatever chip the name mentions."""
    assert map_category(breadcrumbs, name=name) == ("computers", "desktop")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ქეისის ქულერები - Case Fans", ("pc_components", "cooling")),  # itworks.ge section
        ("კომპიუტერის ქეისი", ("pc_components", "case")),
        ("iPhone 15 ქეისი", ("phones_and_accessories", "phone_case")),
    ],
)
def test_georgian_case_word_is_not_always_a_phone_case(text, expected):
    """ქეის ("case") names phone cases, but also PC cases and case coolers."""
    assert classify(text) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        # pclion.ge writes the processor as "I5-12400F" (no "Core"): still a PC.
        ("I5-10400F RAM 16GB SSD 2TB RTX 3080 10G", ("computers", "desktop")),
        # A processor and a graphics chip in one title: a whole PC.
        ("AMD Ryzen 5 5500 RTX 3060TI 8GB", ("computers", "desktop")),
        # A processor and a laptop screen size: a laptop (TUF is also a GPU line).
        ("ASUS TUF Gaming 15.6 AMD Ryzen 7 7000 Series RTX 4050 16/512GB", ("computers", "laptop")),
        # "a gaming computer's mouse" (genitive) is a mouse, not a computer.
        ("სადენიანი სათამაშო კომპიუტერის მაუსი hoco", ("peripherals", "mouse")),
        ("სათამაშო კომპიუტერი Ryzen 5", ("computers", "desktop")),
        # Parts stay parts.
        ("ASUS TUF Gaming RTX 3070 8GB", ("pc_components", "gpu")),
        ("AMD Ryzen 7 5800X 3.8 GHz", ("pc_components", "cpu")),
    ],
)
def test_whole_computers_by_their_parts(name, expected):
    """Found on 2026-11-24: 344 pclion.ge PCs were filed as GPUs or RAM, so "PC with RTX
    3060" found none and "RTX 3060" showed PCs."""
    assert classify(name) == expected
