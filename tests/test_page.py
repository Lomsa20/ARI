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
import uvicorn
from test_agent import ScriptedChat, say
from test_keyword import product

from higgs_agent.catalog import db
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
    """The app on a free port, with GPUs (PC components) and HDMI cables in its catalog.
    Yields the base URL. The AI always answers "nothing fits" at once."""
    conn = db.connect(":memory:")
    items = [
        product(f"MSI GeForce RTX 50{60 + i} Ventus", 1500.0 + i, store="pcshop.ge",
                category="pc_components", subcategory="gpu")
        for i in range(30)
    ] + [
        product(f"HDMI კაბელი 2.0 {m} მ", 10.0 + m, store="chip.ge",
                category="cables_and_adapters", subcategory="hdmi")
        for m in (1, 2, 3)
    ]  # fmt: skip
    db.upsert(conn, items)
    app = create_app(
        connect=lambda: conn,
        web_search=lambda query, conn=None: [],
        make_llm=lambda: ScriptedChat(say('{"product": 0, "reason": "none_fits"}')),
        vectors=None,
        pick_times=PickTimes(path=None),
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
    return [h.text for h in browser.find_elements(By.CSS_SELECTOR, "#cards .card h3")]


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
