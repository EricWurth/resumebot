"""The door's page tools (`browser.page_*`): a session's own tab of the shared page browser, the snapshot, click, type,
pick, select, scroll, text, network and close tools, each with its refusals. A fake driver and a scripted page: no
browser, no network. Every site is made up."""

import json
import logging
from types import SimpleNamespace

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeout

from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import session_tools as st
from app.jobsearch.fetch import host_stops
from app.sites import registry
from tests.builders import WORKER

HOST = "careers.example.test"
URL = f"https://{HOST}/jobs"
SID = f"{WORKER}-1"


def el(n, tag="a", type="", label="", name="", href="", pw=False, listbox=False, searchbox=False, options=None,
       role="", disabled=False, value="", form=False, pager=False):
    return {"form": form, "pager": pager,
            "n": n, "tag": tag, "type": type, "role": role, "label": label, "name": name, "href": href, "value": value,
            "pw": pw, "listbox": listbox, "searchbox": searchbox, "checked": False, "disabled": disabled,
            "options": options}


class FakeDriver:
    """`PageDriver`'s shape over a scripted page: `elements` are what a snapshot lists."""

    def __init__(self):
        self.url = URL
        self.elements: list[dict] = []
        self.visited, self.clicked, self.typed, self.chosen, self.scrolls = [], [], [], [], []
        self.check = None
        self.answers = [cf.Answer(200, f"{URL}/api/list", "xhr"), cf.Answer(200, URL, "document"),
                        cf.Answer(200, f"{URL}/api/list", "xhr"), cf.Answer(200, f"{URL}/logo.png", "image")]
        self.led_to = None
        self.refuse_tab = False
        self.closed = False

    async def start(self):
        pass

    async def stop(self):
        pass

    def tab(self):
        driver = self

        class Tab:
            async def __aenter__(self):
                if driver.refuse_tab:
                    raise cf.bc.BrowserUnavailable("no window")
                return SimpleNamespace(url=driver.url)

            async def __aexit__(self, *exc):
                driver.closed = True

        return Tab()

    async def navigate(self, tab, url, *, bodies=False):
        self.visited.append(url)
        self.url = url
        return cf.Navigated(200, url, [], self.check, True)

    async def settle(self, tab):
        if self.led_to:
            self.url = self.led_to
        return self.check, False

    async def evaluate(self, tab, script):
        if "describe(el, " in script and "const el = document.querySelector" in script:
            n = int(script.split('data-rb-n="')[1].split('"')[0].strip("\\"))
            return json.dumps(next((e for e in self.elements if e["n"] == n), None))
        if "elements: out" in script:
            return json.dumps({"url": self.url, "title": "Jobs", "text": "Open roles", "elements": self.elements})
        if "text: (document.body" in script:
            return json.dumps({"url": self.url, "title": "Jobs", "text": "Whole page"})
        if "el.tagName !== 'SELECT'" in script:
            self.chosen.append(script)
            return json.dumps({"set": True})
        if "location.href" in script:
            return json.dumps({"url": self.url, "title": "Jobs"})
        return True

    async def click(self, tab, selector):
        self.clicked.append(selector)
        return True

    async def type_text(self, tab, selector, text, rng=None):
        self.typed.append((selector, text))
        return True

    async def scroll(self, tab, fraction, rng=None):
        self.scrolls.append(fraction)
        return len(self.scrolls) >= 2

    async def responses(self, tab):
        return self.answers


async def _noop(*_a, **_k):
    return None


async def _gate(session, owner):
    return SID


@pytest.fixture
def tools(monkeypatch):
    driver = FakeDriver()
    box = cf.SharedBrowser(make=lambda: driver)
    monkeypatch.setattr(st, "shared", lambda: box)
    monkeypatch.setattr(st, "_gate", _gate)
    monkeypatch.setattr(st.bc, "sleep", _noop)

    async def refresh(session, owner, host, now=None):  # no database here: no host is stopped
        return None

    monkeypatch.setattr(host_stops, "refresh", refresh)
    yield driver
    st._held.clear()


async def call(fn, *args):
    return await fn(None, "owner", *args)


async def opened():
    out = await call(st.open_page, URL)
    assert out["ok"], out
    return out


# --- open, snapshot, text, network, close -------------------------------------------------------------------------


async def test_open_loads_the_address_in_the_sessions_own_tab_and_accepts_the_banner(tools):
    out = await opened()
    assert tools.visited == [URL] and out["url"] == URL and out["consent_accepted"] is True


async def test_open_again_on_the_same_host_reuses_the_tab_and_another_host_takes_a_new_one(tools):
    await opened()
    held = st._held[SID]
    await call(st.open_page, f"{URL}/2")
    assert st._held[SID] is held
    await call(st.open_page, "https://other.example.test/x")
    assert st._held[SID] is not held and st._held[SID].host == "other.example.test"


@pytest.mark.parametrize("address", ["not a url", "ftp://x.example.test/", "http://127.0.0.1/x", "https://localhost/a"])
async def test_open_refuses_an_address_that_is_not_a_public_web_address(tools, address):
    out = await call(st.open_page, address)
    assert out["ok"] is False and out["how_to_fix"] and not tools.visited and not st._held


async def test_open_refuses_a_host_a_runbook_that_did_not_load_names(tools, monkeypatch):
    monkeypatch.setattr(st, "site_refusal", lambda host: "a runbook did not load" if host == HOST else None)
    out = await call(st.open_page, URL)
    assert out["ok"] is False and "runbook" in out["reason"] and not tools.visited


async def test_a_bot_check_that_stays_is_a_refusal_and_the_tab_is_blanked(tools):
    tools.check = cf.STAYS
    out = await call(st.open_page, URL)
    assert out["ok"] is False and out["blocked"] is True
    assert tools.visited[-1] == cf.BLANK


async def test_a_bot_check_that_clears_by_itself_is_waited_out(tools):
    tools.check = cf.CLEARED
    out = await call(st.open_page, URL)
    assert out["ok"] is True and out["check_cleared"] is True


async def test_a_tab_that_cannot_be_had_is_told_plainly(tools):
    tools.refuse_tab = True
    out = await call(st.open_page, URL)
    assert out["ok"] is False and "tab" in out["reason"] and not st._held


async def test_open_takes_no_tab_while_the_page_browser_has_no_memory_to_spare(tools, monkeypatch):
    entered = []
    monkeypatch.setattr(st, "shared", lambda: entered.append("tab") or pytest.fail("a tab was asked for"))

    async def no_room():
        raise st.bc.MemoryHeld("no new tab while the browser holds over 3 GB")

    monkeypatch.setattr(st.bc, "_room_for_a_tab", no_room)
    out = await call(st.open_page, URL)
    assert out["ok"] is False and "no memory to spare for another tab" in out["reason"] and out["how_to_fix"]
    assert not entered and not tools.visited and not st._held


async def test_open_works_as_before_when_there_is_room_for_a_tab(tools, monkeypatch):
    asked = []

    async def room():
        asked.append(1)

    monkeypatch.setattr(st.bc, "_room_for_a_tab", room)
    out = await call(st.open_page, URL)
    assert out["ok"] is True and asked == [1] and tools.visited == [URL]


async def test_a_tool_needs_an_open_page(tools):
    for fn in (st.snapshot, st.read_text, st.network, st.scroll):
        assert (await call(fn))["ok"] is False
    assert (await call(st.click, 1))["ok"] is False


async def test_snapshot_lists_the_text_and_numbered_elements_compactly(tools):
    tools.elements = [el(1, label="Jobs", href="https://careers.example.test/jobs"),
                      el(2, "select", label="Posted", options=[{"value": "7", "text": "7 days"}])]
    await opened()
    out = await call(st.snapshot)
    assert out["text"] == "Open roles" and [e["n"] for e in out["elements"]] == [1, 2]
    assert out["elements"][0] == {"n": 1, "kind": "link", "label": "Jobs", "href": "https://careers.example.test/jobs"}
    assert out["elements"][1]["options"] == ["7 = 7 days"]


async def test_text_returns_the_whole_page_text(tools):
    await opened()
    assert (await call(st.read_text))["text"] == "Whole page"


async def test_network_lists_data_requests_first_without_repeats_or_images(tools):
    await opened()
    out = await call(st.network)
    assert [(a["kind"], a["url"].rsplit("/", 1)[-1]) for a in out["answers"]] == [("xhr", "list"), ("document", "jobs")]


async def test_close_closes_the_tab_and_a_second_close_has_nothing_to_close(tools):
    await opened()
    assert (await call(st.close))["closed"] is True and not st._held and tools.closed
    assert (await call(st.close))["closed"] is False


async def test_a_tab_unused_for_long_is_closed_by_the_sweep(tools, monkeypatch):
    await opened()
    monkeypatch.setattr(st, "clock", lambda: st._held[SID].used + st.IDLE_SECONDS + 1)
    await st._sweep()
    assert not st._held


# --- click --------------------------------------------------------------------------------------------------------


async def test_click_clicks_the_numbered_element_and_answers_the_page_it_ends_on(tools):
    tools.elements = [el(3, label="Next page", href=f"{URL}?p=2")]
    await opened()
    out = await call(st.click, 3)
    assert out["ok"] is True and tools.clicked == ['[data-rb-n="3"]']


@pytest.mark.parametrize("label", ["Sign in", "Log in", "Apply now", "Easy Apply", "My account", "Create account",
                                   "Subscribe to job alerts"])
async def test_click_refuses_what_signs_in_applies_or_asks_for_an_account(tools, label):
    tools.elements = [el(1, "button", label=label)]
    await opened()
    out = await call(st.click, 1)
    assert out["ok"] is False and not tools.clicked


async def test_click_refuses_a_file_field(tools):
    """Nothing is uploaded: a file field is never clicked (a file chooser is an application's door)."""
    tools.elements = [el(1, "input", type="file", label="Choose file")]
    await opened()
    out = await call(st.click, 1)
    assert out["ok"] is False and not tools.clicked


async def test_open_treats_a_host_a_redirect_landed_on_as_stopped_when_its_stop_is_in_force(tools, monkeypatch):
    """Finding 30 of the 2026-12-06 review, other half (2.57.4): the stop is looked up for the host actually loaded."""
    asked = []

    async def refresh(session, owner, host, now=None):
        asked.append(host)
        return "refused" if "other.example.test" in host else None

    async def landing(tab, url, *, bodies=False):
        tools.visited.append(url)
        tools.url = "https://other.example.test/jobs"
        return cf.Navigated(200, tools.url, [], None, True)

    monkeypatch.setattr(st.host_stops, "refresh", refresh)
    monkeypatch.setattr(tools, "navigate", landing)
    out = await call(st.open_page, URL)
    assert out["ok"] is False and "stopped" in out["reason"] and any("other.example.test" in a for a in asked)


async def test_click_allows_the_sites_apply_filters_button(tools):
    tools.elements = [el(1, "button", label="Apply filters")]
    await opened()
    assert (await call(st.click, 1))["ok"] is True


async def test_click_refuses_a_button_of_a_form_with_a_password_field(tools):
    tools.elements = [el(1, "button", type="submit", label="Continue", pw=True)]
    await opened()
    out = await call(st.click, 1)
    assert out["ok"] is False and "password" in out["reason"] and not tools.clicked


async def test_click_refuses_a_link_that_is_not_public_and_one_to_an_unloaded_host(tools, monkeypatch):
    tools.elements = [el(1, label="Local", href="http://127.0.0.1/x"), el(2, label="Mail", href="mailto:a@b.test"),
                      el(3, label="Other", href="https://bad.example.test/x")]
    monkeypatch.setattr(st, "site_refusal", lambda host: "did not load" if host == "bad.example.test" else None)
    await opened()
    for n in (1, 2, 3):
        assert (await call(st.click, n))["ok"] is False
    assert not tools.clicked


def _board_keeps_its_own_browser(monkeypatch, host):
    monkeypatch.setattr(registry.Registry, "own_browser", lambda self, a: host in (a or ""))


async def test_a_typed_address_and_a_clicked_link_on_a_board_kept_for_its_own_browser_are_refused(tools, monkeypatch):
    own = "board.example.test"
    _board_keeps_its_own_browser(monkeypatch, own)
    assert (await call(st.open_page, f"https://{own}/jobs"))["ok"] is False
    tools.elements = [el(1, label="Role", href=f"https://{own}/view/1")]
    await opened()
    assert (await call(st.click, 1))["ok"] is False
    assert not tools.clicked and tools.visited == [URL]


async def test_a_click_that_leads_onto_a_board_kept_for_its_own_browser_blanks_the_tab(tools, monkeypatch):
    own = "board.example.test"
    tools.elements = [el(1, label="Partner", href=f"{URL}/redirect")]
    await opened()
    tools.led_to = f"https://{own}/x"
    _board_keeps_its_own_browser(monkeypatch, own)
    out = await call(st.click, 1)
    assert out["ok"] is False and tools.visited[-1] == cf.BLANK


async def test_click_refuses_a_suggestion_entry_a_disabled_and_a_missing_element(tools):
    tools.elements = [el(1, "li", label="Remote", listbox=True), el(2, "button", label="Go", disabled=True)]
    await opened()
    for n in (1, 2, 9):
        assert (await call(st.click, n))["ok"] is False
    assert not tools.clicked


async def test_a_click_that_leads_to_an_unloaded_site_blanks_the_tab(tools, monkeypatch):
    tools.elements = [el(1, label="Partner", href=f"{URL}/redirect")]
    await opened()
    tools.led_to = "https://partner.example.test/x"
    monkeypatch.setattr(st, "site_refusal", lambda host: "did not load" if host == "partner.example.test" else None)
    out = await call(st.click, 1)
    assert out["ok"] is False and tools.visited[-1] == cf.BLANK


async def test_a_click_that_meets_a_bot_check_that_stays_is_blocked(tools):
    tools.elements = [el(1, label="Next", href=f"{URL}?p=2")]
    await opened()
    tools.check = cf.STAYS
    out = await call(st.click, 1)
    assert out["ok"] is False and out["blocked"] is True


@pytest.mark.parametrize("label", ["Submit", "Continue", "Next", "Proceed", "Save and continue", "Send", "Finish"])
async def test_click_refuses_a_bare_submit_of_a_form_that_is_not_the_job_search_form(tools, label):
    """2.58.1 (the owner, 2026-12-07; PRD 32.3a): a bare Submit, Continue or Next in a form that is not the site's
    own job-search form is never pressed."""
    tools.elements = [el(1, "button", type="submit", label=label, form=True)]
    await opened()
    out = await call(st.click, 1)
    assert out["ok"] is False and not tools.clicked


async def test_click_still_presses_the_search_forms_own_submit_and_a_results_pager(tools):
    tools.elements = [el(1, "button", type="submit", label="Search", form=True, searchbox=True),
                      el(2, "button", type="submit", label="Submit", form=True, searchbox=True),
                      el(3, "button", label="Next", form=True, pager=True),
                      el(4, "button", label="Next"), el(5, label="Next", href=f"{URL}?p=2")]
    await opened()
    for n in range(1, 6):
        assert (await call(st.click, n))["ok"] is True, n
    assert len(tools.clicked) == 5


def test_the_snapshot_script_marks_a_form_and_a_pager():
    assert "form: !!f" in st._SNAPSHOT and "pager:" in st._SNAPSHOT


# --- type ---------------------------------------------------------------------------------------------------------


async def test_type_types_the_owners_words_in_a_search_box_once(tools):
    tools.elements = [el(1, "input", type="text", label="Job title", name="q")]
    await opened()
    out = await call(st.type_text, 1, "  data   analyst ")
    assert out["ok"] is True and tools.typed == [('[data-rb-n="1"]', "data analyst")]
    again = await call(st.type_text, 1, "analyst")
    assert again["ok"] is False and "once" in again["reason"] and len(tools.typed) == 1


@pytest.mark.parametrize("field", [
    el(1, "input", type="password", label="Password"),
    el(1, "input", type="email", label="Email"),
    el(1, "input", type="text", label="Search jobs", pw=True),
    el(1, "input", type="text", label="Your email address", name="email"),
    el(1, "input", type="text", label="Sign in with username", name="user"),
    el(1, "input", type="text", label="Cover letter", name="cover"),
    el(1, "textarea", label="Search notes"),
    el(1, "input", type="text", label="Favourite colour", name="colour"),
    el(1, "input", type="file", label="Search resume"),
])
async def test_type_refuses_every_field_that_is_not_a_search_forms_text_box(tools, field):
    tools.elements = [field]
    await opened()
    out = await call(st.type_text, 1, "analyst")
    assert out["ok"] is False and not tools.typed


@pytest.mark.parametrize("text", ["", "   ", "x" * 81])
async def test_type_refuses_an_empty_or_overlong_text(tools, text):
    tools.elements = [el(1, "input", type="search", label="Search")]
    await opened()
    assert (await call(st.type_text, 1, text))["ok"] is False and not tools.typed


async def test_a_box_inside_a_search_landmark_takes_text_even_when_its_label_is_plain(tools):
    tools.elements = [el(1, "input", type="text", label="Anything", searchbox=True)]
    await opened()
    assert (await call(st.type_text, 1, "analyst"))["ok"] is True


# --- pick ---------------------------------------------------------------------------------------------------------


async def test_pick_picks_the_suggestion_that_matches_the_typed_words(tools):
    tools.elements = [el(1, "input", type="text", label="Where", name="location"),
                      el(2, "li", label="Exampleton", listbox=True), el(3, "li", label="Elsewhere", listbox=True)]
    await opened()
    await call(st.type_text, 1, "Exampleton")
    assert (await call(st.pick, 3))["ok"] is False
    out = await call(st.pick, 2)
    assert out["ok"] is True and tools.clicked == ['[data-rb-n="2"]']


async def test_pick_refuses_before_anything_was_typed_and_for_a_plain_element(tools):
    tools.elements = [el(1, "li", label="Exampleton", listbox=True), el(2, "button", label="Go")]
    await opened()
    assert (await call(st.pick, 1))["ok"] is False
    assert (await call(st.pick, 2))["ok"] is False and not tools.clicked


# --- select -------------------------------------------------------------------------------------------------------


async def test_select_sets_a_filter_list_to_one_of_its_options(tools):
    tools.elements = [el(1, "select", label="Date posted", name="posted", options=[{"value": "7", "text": "7 days"}])]
    await opened()
    out = await call(st.choose, 1, "7")
    assert out["ok"] is True and tools.chosen and '"7"' in tools.chosen[0]


async def test_select_refuses_a_missing_option_a_non_select_and_an_account_list(tools):
    tools.elements = [el(1, "select", label="Date", options=[{"value": "7", "text": "7"}]), el(2, "button", label="Go"),
                      el(3, "select", label="Account type", options=[{"value": "a", "text": "a"}])]
    await opened()
    for n, value in ((1, "99"), (2, "7"), (3, "a")):
        assert (await call(st.choose, n, value))["ok"] is False
    assert not tools.chosen


# --- scroll -------------------------------------------------------------------------------------------------------


async def test_scroll_by_a_fraction_and_by_the_natural_dwell(tools):
    await opened()
    assert (await call(st.scroll, 5.0))["ok"] is True and tools.scrolls == [2.0]
    tools.scrolls.clear()
    out = await call(st.scroll)
    assert out["ok"] is True and out["at_bottom"] is True and len(tools.scrolls) >= 2


# --- a pop-up over the element is a refusal text, never an ERROR traceback ----------------------------------------

def _covered(tools, error):
    async def click(tab, selector):
        raise error

    async def type_text(tab, selector, text, rng=None):
        raise error

    tools.click, tools.type_text = click, type_text


def _calm(out, caplog):
    assert out["ok"] is False and "pop-up" in out["reason"] and "close" in out["how_to_fix"]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR or r.exc_info]


async def test_click_covered_by_a_pop_up_answers_a_refusal_not_an_error(tools, caplog):
    tools.elements = [el(3, label="Next page", href=f"{URL}?p=2")]
    await opened()
    _covered(tools, cf.RowBlocked("TimeoutError: covered"))
    _calm(await call(st.click, 3), caplog)


async def test_pick_covered_by_a_pop_up_answers_a_refusal_not_an_error(tools, caplog):
    tools.elements = [el(1, "input", type="text", label="Where", name="location"),
                      el(2, "li", label="Exampleton", listbox=True)]
    await opened()
    await call(st.type_text, 1, "Exampleton")
    _covered(tools, cf.RowBlocked("TimeoutError: covered"))
    _calm(await call(st.pick, 2), caplog)


async def test_type_covered_by_a_pop_up_answers_a_refusal_not_an_error(tools, caplog):
    tools.elements = [el(1, "input", type="text", label="Job title", name="q")]
    await opened()
    _covered(tools, PlaywrightTimeout("Timeout 5000ms exceeded."))
    _calm(await call(st.type_text, 1, "analyst"), caplog)


async def test_the_words_the_item_hands_are_the_only_ones_typed_across_an_open(tools, monkeypatch):
    """R-BRW-02 (2.58.1, the owner, 2026-12-07): words are judged one by one, case-insensitive, from the owner's own
    search phrases and places read when the page is opened."""
    async def words(session, owner):
        return {"data", "analyst", "exampleton"}

    monkeypatch.setattr(st, "_owner_words", words)
    tools.elements = [el(1, "input", type="text", label="Job title", name="q", searchbox=True),
                      el(2, "input", type="text", label="Where", name="l", searchbox=True)]
    await opened()
    assert (await call(st.type_text, 1, "data plumber"))["ok"] is False
    assert (await call(st.type_text, 1, "plumber"))["ok"] is False and not tools.typed
    assert (await call(st.type_text, 1, "DATA Analyst"))["ok"] is True
    assert (await call(st.type_text, 2, "Exampleton"))["ok"] is True
