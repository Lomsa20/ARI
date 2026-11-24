"""Browser tests for the parts finder page (web/static/app.js): headless Firefox against the
real app, served on a free local port with an in-memory catalog and a scripted AI model.

No internet: the server runs on 127.0.0.1 and the AI and web search are fakes. Skipped
when Firefox or geckodriver is missing (the page's JavaScript has no other test harness).
"""

import shutil
import socket
import threading
import time
from pathlib import Path

import pytest
import requests
import uvicorn
from test_agent import ScriptedChat, page, say
from test_keyword import product

from higgs_agent.catalog import db
from higgs_agent.scrapers.http import Page
from higgs_agent.web.app import create_app
from higgs_agent.web.timings import PickTimes

webdriver = pytest.importorskip("selenium.webdriver")
from selenium.webdriver.common.by import By
from selenium.webdriver.firefox.options import Options
from selenium.webdriver.firefox.service import Service
from selenium.webdriver.support.ui import WebDriverWait

# Ubuntu's Firefox is a snap: its real binary and driver live under /snap.
FIREFOX = "/snap/firefox/current/usr/lib/firefox/firefox"
GECKODRIVER = shutil.which("geckodriver") or "/snap/bin/geckodriver"
if not (Path(FIREFOX).exists() and Path(GECKODRIVER).exists()):
    pytest.skip("Firefox/geckodriver not installed", allow_module_level=True)


# ===== Server and browser =====
def free_port() -> int:
    """A TCP port nobody is listening on."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def site():
    """The app on a free port, with 60 GPUs (PC components) and HDMI cables in its catalog.
    Yields the base URL. The AI always answers "nothing fits" at once."""
    conn = db.connect(":memory:")
    items = [
        product(f"MSI GeForce RTX 50{i:02d} Ventus", 1500.0 + i, store="pcshop.ge",
                category="pc_components", subcategory="gpu")
        for i in range(60)  # 3 pages of 24
    ] + [
        product(f"HDMI კაბელი 2.0 {m} მ", 10.0 + m, store="chip.ge",
                category="cables_and_adapters", subcategory="hdmi")
        for m in (1, 2, 3)
    ]  # fmt: skip
    db.upsert(conn, items)
    # Store pages for the live check: the first GPU's price changed (1500 -> 1450); the
    # others don't answer ("couldn't check live"). No network.
    first = items[0].url

    def fetch_page(url):
        """The canned page of the first GPU; every other page fails."""
        if url != first:
            raise requests.ConnectionError("connection refused")
        return Page(url=url, text=page("MSI GeForce RTX 5000 Ventus", 1450))

    app = create_app(
        connect=lambda: conn,
        web_search=lambda query, conn=None: [],
        make_llm=lambda: ScriptedChat(say('{"product": 1, "reason": "best_match"}')),
        vectors=None,
        pick_times=PickTimes(path=None),
        fetch_page=fetch_page,
    )
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):  # wait up to 10 s for the server to listen
        if server.started:
            break
        time.sleep(0.1)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def browser():
    """One headless Firefox for the module (starting one takes a few seconds)."""
    options = Options()
    options.add_argument("-headless")
    options.binary_location = FIREFOX
    driver = webdriver.Firefox(options=options, service=Service(executable_path=GECKODRIVER))
    yield driver
    driver.quit()


def wait_for(browser, condition, timeout: float = 10):
    """Wait until `condition(browser)` is truthy; return its value."""
    return WebDriverWait(browser, timeout).until(condition)


def card_names(browser) -> list[str]:
    """The names on the result cards, in order."""
    # One script call: the cards may be re-rendered between finding and reading them.
    return browser.execute_script(
        "return [...document.querySelectorAll('#cards .card h3')].map((e) => e.innerText)"
    )


# ===== Part 1.1: a new search starts fresh =====
def test_a_typed_search_drops_the_browsing_category(site, browser):
    """The bug: browsing PC components, then searching "HDMI კაბელი" kept
    category=pc_components, so every cable was hidden. A typed search resets the
    category (the URL loses it); sort and language stay."""
    browser.get(f"{site}/?category=pc_components&sort=price")
    wait_for(browser, lambda b: any("RTX" in n for n in card_names(b)))
    box = browser.find_element(By.ID, "q")
    box.clear()
    box.send_keys("HDMI კაბელი")
    browser.find_element(By.CSS_SELECTOR, "#search-form button[type=submit]").click()
    wait_for(browser, lambda b: card_names(b) and all("HDMI" in n for n in card_names(b)))
    assert "category=" not in browser.current_url
    assert "sort=price" in browser.current_url
    checked = browser.find_element(By.CSS_SELECTOR, 'input[name="category"]:checked')
    assert checked.get_attribute("value") == ""


def test_a_category_picked_after_searching_filters_that_search(site, browser):
    """After a search, choosing a category filters it as usual (not reset)."""
    browser.get(f"{site}/?q=HDMI")
    wait_for(browser, lambda b: card_names(b))
    browser.find_element(By.CSS_SELECTOR, 'input[name="category"][value="pc_components"]').click()
    wait_for(browser, lambda b: "category=pc_components" in b.current_url)
    assert "q=HDMI" in browser.current_url


# ===== Part 2: pages =====
def header(browser) -> str:
    """The results header ("Showing 1–24 of 60")."""
    return browser.find_element(By.ID, "result-count").text


def click_page(browser, label: str) -> None:
    """Click the page link with this aria-label ("Page 2", "Last page", ...)."""
    browser.find_element(By.CSS_SELECTOR, f'#pager-full a[aria-label="{label}"]').click()


def test_page_links_and_back_forward(site, browser):
    """Numbered pages with the current one marked; first/previous hidden on page 1 and
    next/last on the last; each page is in the URL, and back/forward return to it."""
    browser.set_window_size(1280, 1000)
    browser.get(f"{site}/?category=pc_components&sort=price")
    wait_for(browser, lambda b: header(b) == "Showing 1–24 of 60")
    nav = browser.find_element(By.ID, "pager")
    assert nav.tag_name == "nav" and nav.get_attribute("aria-label") == "Pages"
    current = browser.find_element(By.CSS_SELECTOR, '#pager-full [aria-current="page"]')
    assert current.text == "1"
    labels = [
        a.get_attribute("aria-label")
        for a in browser.find_elements(By.CSS_SELECTOR, "#pager-full a")
    ]
    assert labels == ["Page 2", "Page 3", "Next page", "Last page"]
    page1 = card_names(browser)

    click_page(browser, "Page 2")
    wait_for(browser, lambda b: header(b) == "Showing 25–48 of 60")
    assert "page=2" in browser.current_url and not set(card_names(browser)) & set(page1)
    click_page(browser, "Last page")
    wait_for(browser, lambda b: header(b) == "Showing 49–60 of 60")
    assert not browser.find_elements(By.CSS_SELECTOR, '#pager-full a[aria-label="Next page"]')

    browser.back()
    wait_for(browser, lambda b: header(b) == "Showing 25–48 of 60")
    browser.back()
    wait_for(browser, lambda b: header(b) == "Showing 1–24 of 60")
    assert card_names(browser) == page1
    browser.forward()
    wait_for(browser, lambda b: header(b) == "Showing 25–48 of 60")


def test_past_the_end_and_resets_to_page_1(site, browser):
    """?page=99 shows the last page (and says so in the URL); changing the sort goes
    back to page 1."""
    browser.get(f"{site}/?category=pc_components&page=99")
    wait_for(browser, lambda b: "page=3" in b.current_url)
    from selenium.webdriver.support.ui import Select

    Select(browser.find_element(By.ID, "sort")).select_by_value("price")
    wait_for(
        browser, lambda b: "page=" not in b.current_url and header(b).startswith("Showing 1–24")
    )


def test_ai_pick_only_on_page_1(site, browser):
    """The AI runs for page 1 of a search; page 2 shows no AI panel."""
    browser.get(f"{site}/?q=RTX")
    wait_for(browser, lambda b: b.find_element(By.ID, "ai-panel").is_displayed())
    browser.get(f"{site}/?q=RTX&page=2")
    wait_for(browser, lambda b: header(b).startswith("Showing 25–48"))
    time.sleep(0.5)  # a stream, if one were opened, would show the panel by now
    assert not browser.find_element(By.ID, "ai-panel").is_displayed()


def test_phone_pages_are_compact_with_big_targets(site, browser):
    """On a narrow screen: "‹ 2 / 3 ›" instead of the numbered row, 44px tap targets."""
    browser.set_window_size(600, 1000)  # headless Firefox's narrowest; the CSS breaks at 720
    browser.get(f"{site}/?category=pc_components&page=2")
    wait_for(browser, lambda b: b.find_element(By.ID, "pager-compact").is_displayed())
    assert not browser.find_element(By.ID, "pager-full").is_displayed()
    assert browser.find_element(By.CSS_SELECTOR, "#pager-compact .page-where").text == "2 / 3"
    for link in browser.find_elements(By.CSS_SELECTOR, "#pager-compact a"):
        assert link.size["height"] >= 44 and link.size["width"] >= 44
    browser.set_window_size(1280, 1000)


# ===== Part 6: the agent's steps and live prices =====
def test_steps_line_and_live_prices(site, browser):
    """Under the search box, one line fills in as the steps end; the offers code checked
    live say so, a changed price shows the old one crossed out, a failed check says so."""
    browser.set_window_size(1280, 1000)
    browser.get(f"{site}/?q=RTX&sort=price")
    line = browser.find_element(By.ID, "agent-steps")
    wait_for(browser, lambda b: line.text.endswith("Picked"))
    assert line.text.startswith("Searched catalog: 60 found → Checked 5 prices live: 1 changed → ")
    changed = browser.find_element(By.CSS_SELECTOR, ".price.changed")
    assert "was 1,500 ₾" in changed.text and "1,450 ₾" in changed.text
    tags = [t.text for t in browser.find_elements(By.CSS_SELECTOR, ".tag.live")]
    assert tags.count("checked live just now") == 1 and tags.count("couldn't check live") == 4


# ===== The landing page, chat and history =====
def test_the_landing_page_shows_the_whole_catalog(site, browser):
    """No search yet: the catalog to browse (most stores first), not an empty page."""
    browser.set_window_size(1280, 1000)
    browser.get(f"{site}/")
    wait_for(browser, lambda b: header(b).startswith("Showing 1–24 of "))
    assert len(card_names(browser)) == 24


def test_chat_refines_the_search_and_history_repeats_it(site, browser):
    """A search starts a conversation: the panel shows it and the agent's answer. A chat
    message refines it ("request": the search box and results follow), and both are in
    the history, where a click repeats them."""
    browser.set_window_size(1280, 1000)
    browser.get(f"{site}/")
    box = browser.find_element(By.ID, "q")
    box.clear()
    box.send_keys("RTX")
    browser.find_element(By.CSS_SELECTOR, "#search-form button[type=submit]").click()
    browser.find_element(By.ID, "side-open").click()
    # Read the texts in one script: the chat re-renders while the answer streams in, so
    # element references would go stale between finding and reading them.
    bubbles = lambda b: b.execute_script(
        "return [...document.querySelectorAll('#chat-log .bubble')].map((e) => e.innerText)"
    )
    # The answer arrives: steps, the sentence (no "[1]"), and the store link.
    wait_for(browser, lambda b: len(bubbles(b)) == 2 and "Open at pcshop.ge" in bubbles(b)[1])
    assert "→ Picked" in bubbles(browser)[1] and "[1]" not in bubbles(browser)[1]
    assert bubbles(browser)[0] == "RTX"

    chat = browser.find_element(By.ID, "chat-input")
    chat.send_keys("under 1520")
    browser.find_element(By.CSS_SELECTOR, "#chat-form button[type=submit]").click()
    wait_for(browser, lambda b: len(bubbles(b)) == 4 and "Working" not in bubbles(b)[3])
    assert browser.find_element(By.ID, "q").get_attribute("value") == "RTX under 1520"
    wait_for(browser, lambda b: header(b) == "Showing 1–21 of 21")  # GPUs at 1,500-1,520

    browser.find_element(By.ID, "tab-history").click()
    queries = lambda b: b.execute_script(
        "return [...document.querySelectorAll('#history-list .history-query')].map((e) => e.innerText)"
    )
    wait_for(browser, lambda b: queries(b)[:2] == ["under 1520", "RTX"])
    browser.find_elements(By.CSS_SELECTOR, "#history-list .history-open")[1].click()
    wait_for(
        browser,
        lambda b: (
            b.find_element(By.ID, "q").get_attribute("value") == "RTX" and "q=RTX" in b.current_url
        ),
    )
    browser.find_element(By.ID, "side-close").click()
    assert not browser.find_element(By.ID, "side").is_displayed()
