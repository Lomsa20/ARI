"""Browser tests for the parts finder page (web/static/app.js): headless Firefox against the
real app, served on a free local port with an in-memory catalog and a scripted AI model.

No internet: the server runs on 127.0.0.1 and the AI and web search are fakes. Skipped
when Firefox or geckodriver is missing (the page's JavaScript has no other test harness).
"""

import re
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
from higgs_agent.web.guard import Limits
from higgs_agent.web.timings import PickTimes

webdriver = pytest.importorskip("selenium.webdriver")
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.firefox.options import Options
from selenium.webdriver.firefox.service import Service
from selenium.webdriver.support.ui import WebDriverWait

# Ubuntu's Firefox is a snap: its real binary and driver live under /snap.
FIREFOX = "/snap/firefox/current/usr/lib/firefox/firefox"
GECKODRIVER = shutil.which("geckodriver") or "/snap/bin/geckodriver"
if not (Path(FIREFOX).exists() and Path(GECKODRIVER).exists()):
    pytest.skip("Firefox/geckodriver not installed", allow_module_level=True)


LLM_CALLS: list[int] = []  # one entry per agent model the app made (Browse must make none)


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
        web_search=lambda query, conn=None, **_: [],
        limits=Limits(turns_per_minute=1000, streams_per_visitor=10, max_agent_runs=10),
        make_llm=lambda: (
            LLM_CALLS.append(1) or ScriptedChat(say('{"product": 1, "reason": "best_match"}'))
        ),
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


def wait_for(browser, condition, timeout: float = 20):
    """Wait until `condition(browser)` is truthy; return its value. 20 s: the first run
    after a code change (cold Firefox, cold Python caches) sometimes needed more than 10."""
    return WebDriverWait(browser, timeout).until(condition)


def names(browser) -> list[str]:
    """The product names in the result rows (or cards), in order."""
    # One script call: the rows may be re-drawn between finding and reading them.
    return browser.execute_script(
        "return [...document.querySelectorAll('#rows .row-name')].map((e) => e.innerText)"
    )


def text(browser, element_id: str) -> str:
    """An element's visible text, read in one script call (no stale references)."""
    return browser.execute_script(f"return document.getElementById('{element_id}').innerText")


def view(browser) -> str:
    """The screen shown: home, chat or browse (body[data-view])."""
    return browser.execute_script("return document.body.dataset.view")


def answered(browser, turns: int = 1) -> bool:
    """The chat has `turns` turns and none is still being answered."""
    return browser.execute_script(
        "const all = document.querySelectorAll('#turns .turn');"
        "return all.length === arguments[0] && !document.querySelector('#turns .turn.running')"
        " && !!all[all.length - 1].querySelector('.answer');",
        turns,
    )


def turn_texts(browser) -> list[dict]:
    """Each chat turn's user message, folded steps line, answer and card labels."""
    return browser.execute_script("""
        return [...document.querySelectorAll('#turns .turn')].map((t) => ({
          user: t.querySelector('.msg-user').innerText,
          summary: t.querySelector('.steps-summary').innerText,
          answer: (t.querySelector('.answer') || {}).innerText || '',
          cards: [...t.querySelectorAll('.pcard-label')].map((e) => e.innerText),
          chips: [...t.querySelectorAll('.cchip')].map((e) => [e.innerText, e.classList.contains('new')]),
        }))""")


def search_in(browser, box_id: str, query: str) -> None:
    """Type a query into a search box and submit its form."""
    box = browser.find_element(By.ID, box_id)
    box.clear()
    box.send_keys(query)
    box.submit()


# ===== Home (docs/redesign-spec.md) =====
def test_home_example_chips_ask_the_agent(site, browser):
    """Home shows the hero and the 8 example chips, no results; a chip starts a chat
    conversation (its own address, ?c=<thread>) and the agent answers with its pick."""
    browser.set_window_size(1280, 1000)
    browser.get(f"{site}/")
    chips = lambda b: b.execute_script(
        "return [...document.querySelectorAll('#home-chips .chip')].map((e) => e.innerText)"
    )
    wait_for(browser, lambda b: len(chips(b)) == 8)
    assert view(browser) == "home" and not names(browser)
    index = chips(browser).index("HDMI კაბელი")
    browser.find_elements(By.CSS_SELECTOR, "#home-chips .chip")[index].click()
    wait_for(browser, lambda b: view(b) == "chat" and "?c=" in b.current_url)
    wait_for(browser, answered)
    turn = turn_texts(browser)[0]
    assert turn["user"] == "HDMI კაბელი" and "HDMI" in turn["answer"]
    assert turn["cards"][0] == "Cheapest fit"  # code proved it: the cheapest cable in stock


# ===== Browse: plain search, filters, Load more, no LLM =====
def test_a_typed_search_drops_the_category(site, browser):
    """The bug from brief part 1.1: browsing PC components, then searching "HDMI კაბელი"
    kept the category, so every cable was hidden. A typed search resets the category;
    the sort stays, and Browse stays Browse."""
    browser.get(f"{site}/browse?category=pc_components&sort=price")
    wait_for(browser, lambda b: names(b) and all("RTX" in n for n in names(b)))
    search_in(browser, "hq", "HDMI კაბელი")
    wait_for(browser, lambda b: names(b) and all("HDMI" in n for n in names(b)))
    assert "/browse?" in browser.current_url and "category=" not in browser.current_url
    assert "sort=price" in browser.current_url
    checked = browser.find_element(By.CSS_SELECTOR, 'input[name="category"]:checked')
    assert checked.get_attribute("value") == ""


def test_a_category_picked_after_searching_filters_that_search(site, browser):
    """After a search, choosing a category (listed with this query's count) filters it."""
    browser.get(f"{site}/browse?q=HDMI")
    wait_for(browser, lambda b: names(b))
    browser.find_element(
        By.CSS_SELECTOR, 'input[name="category"][value="cables_and_adapters"]'
    ).click()
    wait_for(browser, lambda b: "category=cables_and_adapters" in b.current_url)
    assert "q=HDMI" in browser.current_url


def test_load_more_adds_the_next_page(site, browser):
    """Load more (it replaced the numbered pages): 24 more each time, nothing repeated,
    the button gone at the end."""
    browser.get(f"{site}/browse?category=pc_components&sort=price")
    wait_for(browser, lambda b: text(b, "showing") == "Showing 24 of 60")
    first = names(browser)
    browser.find_element(By.ID, "load-more").click()
    wait_for(browser, lambda b: text(b, "showing") == "Showing 48 of 60")
    assert names(browser)[:24] == first
    browser.find_element(By.ID, "load-more").click()
    wait_for(browser, lambda b: text(b, "showing") == "Showing 60 of 60")
    assert len(set(names(browser))) == 60
    assert not browser.find_element(By.ID, "load-more").is_displayed()


def test_browse_never_calls_the_model(site, browser):
    """Browse is plain search: searching, sorting (price high to low) and the grid/list
    toggle make no model."""
    from selenium.webdriver.support.ui import Select

    before = len(LLM_CALLS)
    browser.get(f"{site}/browse?q=RTX")
    wait_for(browser, lambda b: len(names(b)) == 24)
    Select(browser.find_element(By.ID, "sort")).select_by_value("price_desc")
    wait_for(browser, lambda b: names(b)[:1] == ["MSI GeForce RTX 5059 Ventus"])
    browser.find_element(By.CSS_SELECTOR, '.view-toggle [data-layout="list"]').click()
    assert not browser.execute_script(
        "return document.getElementById('rows').classList.contains('grid')"
    )
    browser.find_element(By.CSS_SELECTOR, '.view-toggle [data-layout="grid"]').click()
    time.sleep(0.5)  # a stream, if one were opened, would have made a model by now
    assert len(LLM_CALLS) == before
    assert view(browser) == "browse"  # and no chat turn was started


# ===== The chat (redesign 2): steps, cards, chips, stored conversations =====
def test_chat_steps_cards_and_price_markers(site, browser):
    """An answer: its steps folded into one line (a click unfolds them), its sentence with
    the pick's name in bold, the pick's card (ink border) with a live price marker (its
    page was read: a filled green dot), and "See all N matches" leading to Browse."""
    browser.set_window_size(1280, 1000)
    browser.get(f"{site}/?q=RTX")
    wait_for(browser, answered)
    turn = turn_texts(browser)[0]
    assert turn["summary"].startswith("Searched catalog · 60 found · 5 prices checked live")
    browser.find_element(By.CSS_SELECTOR, ".steps-summary").click()
    read = "return document.querySelector('.steps-detail').innerText"
    # The last step ("Picked") can be drawn a moment after the answer: wait for it.
    wait_for(browser, lambda b: b.execute_script(read).rstrip().endswith("Picked"))
    steps = browser.execute_script(read)
    assert "5 prices checked live · 1 changed" in steps and steps.rstrip().endswith("Picked")
    bold = browser.execute_script("return document.querySelector('.answer strong').innerText")
    best = browser.execute_script("""
        const card = document.querySelector('.pcard.best');
        const dot = getComputedStyle(card.querySelector('.marker'), '::before');
        return [card.querySelector('.pcard-name').innerText, card.querySelector('.marker').className,
                dot.backgroundColor, getComputedStyle(card).borderTopColor];""")
    assert best[0] == bold and best[1] == "marker live" and best[2] == "rgb(21, 128, 61)"
    assert best[3] == "rgb(17, 19, 24)"  # the ink border (1.5px; drawn as 1px on a 1x screen)
    browser.find_element(By.CSS_SELECTOR, ".see-all").click()
    wait_for(browser, lambda b: view(b) == "browse" and "q=RTX" in b.current_url)


def test_follow_ups_chips_and_reopening_a_conversation(site, browser):
    """A follow-up merges into the last request; its chips say what carried over (the
    budget) and what is new; removing a chip asks again without it. The conversation is
    in the sidebar, and reloading its address shows the stored turns without asking the
    agent again."""
    browser.set_window_size(1280, 1000)
    browser.get(f"{site}/")
    search_in(browser, "home-q", "RTX under 1600")
    wait_for(browser, answered)
    composer = browser.find_element(By.ID, "chat-input")
    composer.send_keys("only MSI", Keys.ENTER)
    wait_for(browser, lambda b: answered(b, 2))
    second = turn_texts(browser)[1]
    assert second["chips"] == [["RTX MSI", False], ["≤ 1,600 ₾", False]]
    # Remove the budget chip: a third turn searches the rest as it is.
    browser.find_element(
        By.CSS_SELECTOR, '#turn-1 .cchip button[aria-label="Remove ≤ 1,600 ₾"]'
    ).click()
    wait_for(browser, lambda b: answered(b, 3))
    assert turn_texts(browser)[2]["user"] == "Without ≤ 1,600 ₾"
    titles = browser.execute_script(
        "return [...document.querySelectorAll('#conversations .conv-link')].map((e) => [e.innerText, e.getAttribute('aria-current')])"
    )
    assert ["RTX", "page"] in titles  # the open conversation, marked
    before = len(LLM_CALLS)
    browser.refresh()
    wait_for(browser, lambda b: answered(b, 3))
    assert [t["user"] for t in turn_texts(browser)] == [
        "RTX under 1600",
        "only MSI",
        "Without ≤ 1,600 ₾",
    ]
    assert len(LLM_CALLS) == before  # stored: no agent run on reload
    href = browser.find_element(By.ID, "open-browse").get_attribute("href")
    assert href.endswith("/browse?q=RTX+MSI")


def test_history_drawer_outside_the_chat(site, browser):
    """On Browse, History opens a drawer of conversations (focus on its close button);
    Escape closes it and returns the focus to the History button."""
    browser.set_window_size(1280, 1000)
    browser.get(f"{site}/browse")
    wait_for(browser, lambda b: names(b))
    browser.find_element(By.ID, "nav-history").click()
    wait_for(browser, lambda b: b.find_element(By.ID, "history-drawer").is_displayed())
    assert browser.switch_to.active_element.get_attribute("id") == "drawer-close"
    wait_for(browser, lambda b: b.find_elements(By.CSS_SELECTOR, "#drawer-list .history-open"))
    browser.switch_to.active_element.send_keys(Keys.ESCAPE)
    assert not browser.find_element(By.ID, "history-drawer").is_displayed()
    assert browser.switch_to.active_element.get_attribute("id") == "nav-history"


# ===== The spec's "Done when" =====
def test_phone_layout_filter_sheet_and_conversation_sheet(site, browser):
    """Below 640px: no sideways scroll, 44px targets in the header, Browse's filters open
    as a sheet (Escape closes it), and the chat's sidebar hides behind the menu button.
    (500px is the narrowest window headless Firefox makes; the true 390px check loads the
    page in a 390px frame: scratchpad shots.py.)"""
    browser.set_window_size(500, 900)
    try:
        browser.get(f"{site}/browse?q=HDMI")
        wait_for(browser, lambda b: names(b))
        assert browser.execute_script(
            "const d = document.documentElement; return d.scrollWidth <= d.clientWidth"
        )
        for target in browser.find_elements(By.CSS_SELECTOR, ".site-header button, .site-header a"):
            if target.is_displayed():
                assert target.size["height"] >= 44 and target.size["width"] >= 44, (
                    target.get_attribute("id")
                )
        assert not browser.find_element(By.ID, "filters-col").is_displayed()
        browser.find_element(By.ID, "filters-open").click()
        assert browser.find_element(By.ID, "filters-col").is_displayed()
        assert browser.switch_to.active_element.get_attribute("id") == "filters-close"
        browser.switch_to.active_element.send_keys(Keys.ESCAPE)
        assert not browser.find_element(By.ID, "filters-col").is_displayed()

        browser.get(f"{site}/?q=HDMI")
        wait_for(browser, answered)
        assert not browser.find_element(By.ID, "sidebar").is_displayed()
        browser.find_element(By.ID, "menu-open").click()
        wait_for(browser, lambda b: b.find_element(By.ID, "sidebar").is_displayed())
        assert browser.switch_to.active_element.get_attribute("id") == "menu-close"
        browser.switch_to.active_element.send_keys(Keys.ESCAPE)
        wait_for(browser, lambda b: not b.find_element(By.ID, "sidebar").is_displayed())
    finally:
        browser.set_window_size(1280, 1000)


def test_tab_reaches_controls_with_a_visible_focus_ring(site, browser):
    """Keyboard focus is always visible: each of the first controls Tab reaches on Home
    shows an outline (the search field's ring is on its box)."""
    browser.set_window_size(1280, 1000)
    browser.get(f"{site}/")
    wait_for(browser, lambda b: b.find_elements(By.CSS_SELECTOR, "#home-chips .chip"))
    body = browser.find_element(By.TAG_NAME, "body")
    body.click()
    for _ in range(10):
        ActionChains(browser).send_keys(Keys.TAB).perform()
        ring = browser.execute_script("""
            const el = document.activeElement;
            const box = el.closest('.search-box, .chat-form') || el;
            const s = getComputedStyle(box);
            return [el.id || el.className || el.tagName, s.outlineStyle, parseFloat(s.outlineWidth)];
        """)
        assert ring[1] != "none" and ring[2] >= 2, ring


def test_accent_token_restyles_every_accent_use(site, browser):
    """Changing --accent alone recolours the accent button, links and the chosen filter
    row's tint (its hover and soft tints are mixed from it)."""
    browser.set_window_size(1280, 1000)
    browser.get(f"{site}/browse?q=HDMI")
    wait_for(browser, lambda b: names(b))
    colours = browser.execute_script("""
        document.documentElement.style.setProperty('--accent', 'rgb(15, 118, 110)');
        const s = (sel, prop) => getComputedStyle(document.querySelector(sel))[prop];
        return [s('#header-search .btn-accent', 'backgroundColor'), s('#reset-filters', 'color'),
                s('.option.selected', 'backgroundColor')];
    """)
    browser.execute_script("document.documentElement.style.removeProperty('--accent')")
    assert colours[0] == colours[1] == "rgb(15, 118, 110)"
    assert colours[2] != "rgb(238, 242, 252)"  # the blue tint is gone: mixed from the new accent


def test_georgian_renders_in_noto_sans_georgian(site, browser):
    """Georgian text (here a Georgian query and product names) uses the bundled Noto Sans
    Georgian, and Georgian strings in the English page carry lang="ka"."""
    browser.set_window_size(1280, 1000)
    browser.get(f"{site}/browse?q=HDMI%20კაბელი")
    wait_for(browser, lambda b: names(b))
    # The families the page has loaded, once every font in use has finished loading.
    loaded = browser.execute_async_script("""
        const done = arguments[arguments.length - 1];
        document.fonts.ready.then(() => done([...document.fonts]
          .filter((f) => f.status === 'loaded').map((f) => f.family.replace(/"/g, ''))));
    """)
    assert "Noto Sans Georgian" in loaded
    assert browser.execute_script("return document.querySelector('#rows .row-name').lang") == "ka"


def test_phone_header_menu_home_and_short_steps(site, browser):
    """Below 640px: the header is one row (logo, "ARI", menu button); the menu holds
    Browse, History and the language toggle; Home shows only the heading, the search and
    3 example chips; a chat answer's steps line is just "✓ N steps"."""
    browser.set_window_size(500, 900)
    try:
        browser.get(f"{site}/")
        wait_for(browser, lambda b: b.find_elements(By.CSS_SELECTOR, "#home-chips .chip"))
        middles = browser.execute_script("""
            return ['.logo-mark', '.logo-text', '#nav-toggle'].map((s) => {
              const r = document.querySelector(s).getBoundingClientRect();
              return (r.top + r.bottom) / 2; })""")
        assert max(middles) - min(middles) < 4  # one row: centred on the same line
        assert browser.find_element(By.CSS_SELECTOR, ".logo-text").text == "ARI"
        assert not browser.find_element(By.ID, "nav-browse").is_displayed()
        browser.find_element(By.ID, "nav-toggle").click()
        for target in ("nav-browse", "nav-history"):
            assert browser.find_element(By.ID, target).is_displayed()
        assert browser.find_element(By.CSS_SELECTOR, ".nav .lang-toggle").is_displayed()
        browser.find_element(By.ID, "nav-toggle").click()
        assert not browser.find_element(By.ID, "nav-browse").is_displayed()
        for hidden in (".eyebrow", ".hero-sub", ".helper"):
            assert not browser.find_element(By.CSS_SELECTOR, hidden).is_displayed()
        shown = [c for c in browser.find_elements(By.CSS_SELECTOR, "#home-chips .chip")
                 if c.is_displayed()]  # fmt: skip
        assert len(shown) == 3

        browser.get(f"{site}/?q=RTX")
        wait_for(browser, answered)
        line = browser.find_element(By.CSS_SELECTOR, ".steps-summary").text
        assert re.fullmatch(r"\d+ steps?", line.strip()), line
    finally:
        browser.set_window_size(1280, 1000)


def test_photos_sit_on_a_white_tile_without_effects(site, browser):
    """Every photo tile is white with padding; the photo is contained and never blended,
    filtered or faded (out-of-stock rows grey their text, not the photo)."""
    browser.set_window_size(1280, 1000)
    browser.get(f"{site}/browse?q=HDMI")
    wait_for(browser, lambda b: names(b))
    style = browser.execute_script("""
        const tile = document.querySelector('.thumb'), s = getComputedStyle(tile);
        const probe = document.createElement('img'); tile.append(probe);
        const i = getComputedStyle(probe);
        const out = {bg: s.backgroundColor, pad: s.paddingTop, opacity: s.opacity,
                     fit: i.objectFit, blend: i.mixBlendMode, filter: i.filter, io: i.opacity};
        probe.remove(); return out;""")
    assert style["bg"] == "rgb(255, 255, 255)" and style["pad"] != "0px"
    assert style["fit"] == "contain" and style["blend"] == "normal"
    assert style["filter"] == "none" and style["opacity"] == style["io"] == "1"


def test_reset_clears_the_search_and_shows_the_whole_catalog(site, browser):
    """Reset clears the search words as well as the filters: the whole catalog again."""
    browser.set_window_size(1280, 1000)
    browser.get(f"{site}/browse?q=HDMI")
    wait_for(browser, lambda b: names(b))
    browser.find_element(By.ID, "reset-filters").click()
    wait_for(browser, lambda b: "q=" not in b.current_url and len(names(b)) > 3)
    assert browser.find_element(By.ID, "hq").get_attribute("value") == ""


def test_stores_are_alphabetical_and_a_suggestion_pops_up(site, browser):
    """Browse's store filter is in alphabetical order; suggesting a store shows a pop-up
    (blue: being checked; then red: not added, with the reason, since tests never fetch;
    red at once: not a website address)."""
    browser.set_window_size(1280, 1000)
    browser.get(f"{site}/browse")
    wait_for(browser, lambda b: b.find_elements(By.CSS_SELECTOR, 'input[name="store"]'))
    stores = browser.execute_script(
        "return [...document.querySelectorAll('input[name=\"store\"]')].map((i) => i.value)"
    )
    assert stores == sorted(stores)
    box = browser.find_element(By.ID, "suggest-domain")
    box.send_keys("brand-new-shop.ge")
    browser.find_element(By.CSS_SELECTOR, "#suggest-form button").click()
    wait_for(browser, lambda b: b.find_elements(By.CSS_SELECTOR, ".toast-info"))
    assert "Checking brand-new-shop.ge" in browser.find_element(By.CSS_SELECTOR, ".toast-info").text
    # The result arrives with the page's next status check (every 5 s).
    wait_for(browser, lambda b: "wasn’t added" in b.find_element(By.ID, "toasts").text, timeout=15)
    box.send_keys("???")
    browser.find_element(By.CSS_SELECTOR, "#suggest-form button").click()
    wait_for(browser, lambda b: b.find_elements(By.CSS_SELECTOR, ".toast-error"))
