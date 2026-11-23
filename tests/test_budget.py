"""Tests for search/budget.py (budget intent, currency, picking, answers) and
catalog/performance.py (chip matching). No network: rates are passed in or faked."""

import pytest
from test_keyword import product

from higgs_agent.catalog.performance import Score, cpu_chip, gpu_chip, score_of
from higgs_agent.search.budget import (
    SEED_RATES,
    Budget,
    Rates,
    answer,
    load_rates,
    parse_budget,
    pick,
    update_rates,
)

RATES = Rates(usd=2.5, eur=3.0, date="2026-11-21")


# ===== Intent and currency (5.1, 5.2) =====
@pytest.mark.parametrize(
    ("request_", "intent", "currency", "limit"),
    [
        ("best GPU under 2000 GEL", "best_within", "GEL", 2000.0),
        ("RTX under 700$", "best_within", "USD", 1750.0),
        ("საუკეთესო ვიდეო ბარათი 1500 ლარამდე", "best_within", "GEL", 1500.0),
        ("processor for 300 euro", "best_within", "EUR", 900.0),
        ("GPU for $500", "best_within", "USD", 1250.0),
        ("monitor around 500", "around", "GEL", 550.0),  # +10%
        ("დაახლოებით 1000 ლარი ლეპტოპი", "around", "GEL", 1100.0),
        ("cheapest GPU", "cheapest", "GEL", None),
        ("იაფი მაუსი", "cheapest", "GEL", None),
        ("RTX 5060", "best_match", "GEL", None),
        ("RAM up to 32 GB", "best_match", "GEL", None),  # a spec, not a budget
        ("SSD for 2 laptops", "best_match", "GEL", None),
        ("მაქსიმუმ 1500 RTX 4060", "best_within", "GEL", 1500.0),
    ],
)
def test_budget_intent_and_currency(request_, intent, currency, limit):
    """ "under/for/-მდე X" = best within X; "around X" = best within X + 10%; only cheap
    words mean cheapest; $ and € convert at the National Bank rate; specs aren't budgets."""
    b = parse_budget(request_, RATES)
    assert (b.intent, b.currency, b.limit_gel) == (intent, currency, limit)


def test_used_is_only_picked_when_asked():
    """ "used" / "მეორადი" in the request allows used items."""
    assert parse_budget("used iPhone under $400", RATES).used_ok
    assert parse_budget("მეორადი ლეპტოპი 800 ლარამდე", RATES).used_ok
    assert not parse_budget("iPhone under $400", RATES).used_ok


def test_rates_keep_the_last_good_ones_when_the_fetch_fails(tmp_path):
    """A failed fetch keeps the cached rates (and their date); no cache: the seed rates."""
    path = tmp_path / "rates.json"
    assert load_rates(path) == SEED_RATES
    rates, fresh = update_rates(path, fetch=lambda: RATES)
    assert fresh and load_rates(path) == RATES

    def failing():
        """Fail like a network error."""
        raise ConnectionError("down")

    rates, fresh = update_rates(path, fetch=failing)
    assert not fresh and rates == RATES and rates.date == "2026-11-21"


# ===== Chips (5.3) =====
@pytest.mark.parametrize(
    ("title", "expected"),
    [
        (
            "ASUS Dual GeForce RTX 5060 Ti 16GB OC",
            ("GeForce RTX 5060 Ti", "GeForce RTX 5060 Ti 16GB"),
        ),
        ("Palit RTX 4060Ti 8GB", ("GeForce RTX 4060 Ti", "GeForce RTX 4060 Ti 8GB")),
        ("ASUS ROG Strix GeForce RTX® 4090 OC 24GB", ("GeForce RTX 4090", "GeForce RTX 4090 24GB")),
        ("Sapphire Nitro+ Radeon RX 9060 XT 16G", ("Radeon RX 9060 XT", "Radeon RX 9060 XT 16GB")),
        ("PowerColor RX 580 8GB", ("Radeon RX 580", "Radeon RX 580 8GB")),
        ("Intel Arc B580 12GB", ("Intel Arc B580", "Intel Arc B580 12GB")),
        ("Zalman Graphics Card Holder", None),
    ],
)
def test_gpu_chips_from_titles(title, expected):
    """GPU chips (with their VRAM variant) are read from store titles."""
    assert gpu_chip(title) == expected


def test_laptop_gpus_are_different_chips():
    """A GPU inside a laptop is the laptop chip, slower than the desktop card."""
    assert gpu_chip("Lenovo LOQ RTX 4060 8GB", laptop=True) == ("GeForce RTX 4060 Laptop GPU", None)


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Intel Core i5-14400F Box", "Intel Core i5-14400F"),
        ("Intel Core i3 12100F", "Intel Core i3-12100F"),
        ("Core Ultra 5 225F", "Intel Core Ultra 5 225F"),
        ("AMD Ryzen 7 9800X3D", "AMD Ryzen 7 9800X3D"),
        ("AMD Ryzen 5 5600 3.5GHz", "AMD Ryzen 5 5600"),
        ("Intel Pentium Gold G6405 Tray", "Intel Pentium Gold G6405"),
        ("Arctic Freezer 36", None),
    ],
)
def test_cpu_chips_from_titles(title, expected):
    """CPU chips are read from store titles; coolers named like processors are not."""
    assert cpu_chip(title) == expected


def test_vram_variants_score_separately():
    """RTX 5060 Ti 8GB and 16GB are different rows; a missing variant falls back to the
    base chip, flagged unsure; RTX 5060 is not a "variant" of RTX 5060 Ti."""
    table = {"gpu": {
        "GeForce RTX 5060 Ti 8GB": {"score": 112}, "GeForce RTX 5060 Ti 16GB": {"score": 116},
        "GeForce RTX 5060": {"score": 106},
    }, "cpu": {}}  # fmt: skip
    gpu = lambda name: product(name, 1.0, category="pc_components", subcategory="gpu")
    assert score_of(gpu("MSI RTX 5060 Ti 16G"), table).score == 116
    assert score_of(gpu("MSI RTX 5060 Ti 8GB"), table).score == 112
    unknown = score_of(gpu("MSI RTX 5060 Ti"), table)  # no VRAM: the slower variant, unsure
    assert (unknown.score, unknown.unsure) == (112, True)
    assert score_of(gpu("MSI RTX 5060 8GB"), table) == Score("gpu", "GeForce RTX 5060", 106, False)


# ===== Picking (5.4-5.6) =====
@pytest.fixture
def scores(monkeypatch):
    """A small score table instead of config/performance.yaml."""
    table = {"gpu": {
        "GeForce RTX 5070": {"score": 147}, "GeForce RTX 5060 Ti 16GB": {"score": 116},
        "Radeon RX 9060 XT 16GB": {"score": 113}, "GeForce RTX 5060": {"score": 106},
        "GeForce RTX 3050 8GB": {"score": 64},
    }, "cpu": {}}  # fmt: skip
    monkeypatch.setattr("higgs_agent.catalog.performance.load_scores", lambda: table)
    return table


def gpu(name, price, **extra):
    """A graphics card listing."""
    return product(name, price, category="pc_components", subcategory="gpu", **extra)


def test_best_within_budget_is_the_fastest_not_the_cheapest(scores):
    """Under 2000: the RTX 5070 at 2,100 is over; the 5060 Ti 16GB is the fastest that
    fits (the RTX 5060 is 9% slower, more than the 5% tie margin); best value is the
    highest score per lari with at least 80% of that score (the 3050 is below it)."""
    cards = [gpu("MSI RTX 5070 12GB", 2100), gpu("ASUS RTX 5060 Ti 16GB", 1650),
             gpu("MSI RTX 5060 8GB", 1100), gpu("MSI RTX 3050 8GB", 700)]  # fmt: skip
    result = pick(cards, parse_budget("best GPU under 2000 GEL", RATES))
    assert result.best.name == "ASUS RTX 5060 Ti 16GB" and result.decided_by == "performance"
    assert result.value.name == "MSI RTX 5060 8GB"
    text = answer(result, "en")
    assert text.startswith("Best within your budget: ASUS RTX 5060 Ti 16GB, 1,650.00 ₾")
    assert "Best value: MSI RTX 5060 8GB, 1,100.00 ₾ at shop.ge: 550.00 ₾ cheaper for 91%" in text


def test_within_5_percent_the_cheaper_wins_and_same_chip_cheaper_brand(scores):
    """116 vs 113 is within 5%: the cheaper RX 9060 XT wins. Two brands of one chip: the
    cheaper listing represents it."""
    cards = [gpu("ASUS RTX 5060 Ti 16GB", 1650), gpu("Sapphire RX 9060 XT 16GB", 1500),
             gpu("Gigabyte RTX 5060 Ti 16GB", 1600)]  # fmt: skip
    result = pick(cards, parse_budget("GPU under 2000", RATES))
    assert result.best.name == "Sapphire RX 9060 XT 16GB"
    assert {p.name for p in result.candidates} == {
        "Sapphire RX 9060 XT 16GB",
        "Gigabyte RTX 5060 Ti 16GB",
    }


def test_never_out_of_stock_or_used_unless_asked(scores):
    """An out-of-stock or used card is never the pick; "used" in the request allows used."""
    cards = [gpu("MSI RTX 5070 12GB", 1500, in_stock=False), gpu("ASUS RTX 5060 Ti 16GB", 1400, condition="used"),
             gpu("MSI RTX 5060 8GB", 1100)]  # fmt: skip
    assert pick(cards, parse_budget("GPU under 2000", RATES)).best.name == "MSI RTX 5060 8GB"
    assert (
        pick(cards, parse_budget("used GPU under 2000", RATES)).best.name == "ASUS RTX 5060 Ti 16GB"
    )


def test_nothing_fits_says_how_far_over(scores):
    """Under 500 nothing fits: the answer says so, with the cheapest option and the gap."""
    result = pick(
        [gpu("MSI RTX 3050 8GB", 700), gpu("MSI RTX 5060 8GB", 1100)],
        parse_budget("GPU under 500", RATES),
    )
    assert result.best is None and result.over.name == "MSI RTX 3050 8GB"
    assert answer(result, "en") == (
        "Nothing in stock fits 500.00 ₾. The cheapest option is MSI RTX 3050 8GB, 700.00 ₾ at shop.ge: 200.00 ₾ over."
    )


def test_around_allows_10_percent_and_says_so(scores):
    """ "around 1500" accepts a 1,600 card (+6.7%) and says it is over the stated amount."""
    result = pick([gpu("ASUS RTX 5060 Ti 16GB", 1600)], parse_budget("GPU around 1500", RATES))
    text = answer(result, "en")
    assert (
        "Allowing up to 10% over 1,500.00 ₾." in text and "It is 7% over your stated amount" in text
    )


def test_cheapest_mode_and_conversion_line(scores):
    """Cheap words: the cheapest real chip; a $ budget shows the conversion first, in Georgian too."""
    cards = [
        gpu("MSI RTX 5060 8GB", 1100),
        gpu("MSI RTX 3050 8GB", 700),
        gpu("Graphics card holder", 20),
    ]
    assert pick(cards, Budget("cheapest")).best.name == "MSI RTX 3050 8GB"
    result = pick(cards, parse_budget("RTX under 700$", RATES))
    assert answer(result, "ka").startswith(
        "700 $ ≈ 1,750.00 ₾ (საქართველოს ეროვნული ბანკის კურსი, 2026-11-21)."
    )


def test_monitors_compare_specs_and_say_which_decided():
    """No score table: resolution, then refresh rate, then panel; the answer names the
    spec that decided."""

    def monitor(name, price):
        """A monitor listing."""
        return product(name, price, category="peripherals", subcategory="monitor")

    cards = [monitor("Xiaomi G27Qi 27 2560x1440 180Hz IPS", 464), monitor("AOC 27G4 27 2560x1440 144Hz IPS", 450),
             monitor("Samsung 27 1920x1080 240Hz VA", 500)]  # fmt: skip
    result = pick(cards, parse_budget("monitor under 600 GEL", RATES))
    assert result.best.name.startswith("Xiaomi") and result.decided_by == "refresh rate"
    assert "Decided by refresh rate: 180 Hz vs 144 Hz." in answer(result, "en")


def test_best_match_requests_are_left_to_the_agent(scores):
    """No budget and no cheap words: the rule says nothing."""
    assert pick([gpu("MSI RTX 5060 8GB", 1100)], parse_budget("RTX 5060", RATES)) is None
