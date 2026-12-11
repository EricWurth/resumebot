"""The session door's defects of the queue's deep review (findings 27, 28, 29 tab half, 47, 48): a result is a result
whatever its title says, the lease-held reply names the result the item's kind takes, a session that holds no item can
close its tab, a snapshot says when it stopped short, and what a session types is tied to the owner's words."""

import json
from types import SimpleNamespace

import pytest

from app import db
from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import session_tools as st
from app.jobsearch.fetch import host_stops
from tests.builders import WORKER

#: The real stop check, kept before the fixture stands a stub in for it.
REAL_REFRESH = host_stops.refresh

HOST = "careers.example.test"
URL = f"https://{HOST}/jobs"
SID = f"{WORKER}-1"


def el(n, tag="a", type="", label="", name="", href="", pw=False, searchbox=False, listbox=False, role=""):
    return {"n": n, "tag": tag, "type": type, "role": role, "label": label, "name": name, "href": href, "value": "",
            "pw": pw, "listbox": listbox, "searchbox": searchbox, "checked": False, "disabled": False,
            "options": None}


class Driver:
    def __init__(self):
        self.elements: list[dict] = []
        self.more = 0
        self.clicked, self.typed = [], []

    def tab(self):
        class Tab:
            async def __aenter__(self_):
                return SimpleNamespace(url=URL)

            async def __aexit__(self_, *exc):
                self.closed = True

        return Tab()

    async def start(self):
        pass

    async def stop(self):
        pass

    async def navigate(self, tab, url, *, bodies=False):
        return cf.Navigated(200, url, [], None, True)

    async def settle(self, tab):
        return None, False

    async def evaluate(self, tab, script):
        if "describe(el, " in script and "const el = document.querySelector" in script:
            n = int(script.split('data-rb-n="')[1].split('"')[0].strip("\\"))
            return json.dumps(next((e for e in self.elements if e["n"] == n), None))
        if "elements: out" in script:
            return json.dumps({"url": URL, "title": "Jobs", "text": "x" * 200, "elements": self.elements,
                               "more": self.more})
        if "location.href" in script:
            return json.dumps({"url": URL, "title": "Jobs"})
        return True

    async def click(self, tab, selector):
        self.clicked.append(selector)
        return True

    async def type_text(self, tab, selector, text, rng=None):
        self.typed.append(text)
        return True


async def _gate(session, owner):
    return SID


@pytest.fixture
def tools(monkeypatch):
    driver = Driver()
    monkeypatch.setattr(st, "shared", lambda: cf.SharedBrowser(make=lambda: driver))
    monkeypatch.setattr(st, "_gate", _gate)

    async def refresh(session, owner, host, now=None):  # no database here: no host is stopped unless a test says
        return None

    monkeypatch.setattr(host_stops, "refresh", refresh)
    yield driver
    st._held.clear()


async def call(fn, *args):
    return await fn(None, "owner", *args)


async def opened():
    assert (await call(st.open_page, URL))["ok"]


@pytest.mark.parametrize("title", ["Account Executive", "Application Support Engineer", "Registered Nurse",
                                   "Account Manager, Privacy Office"])
async def test_a_result_titled_with_a_control_word_is_clickable(tools, title):
    tools.elements = [el(1, label=title, href=f"https://{HOST}/jobs/account-executive-123")]
    await opened()
    assert (await call(st.click, 1))["ok"] is True and tools.clicked


@pytest.mark.parametrize("label,href", [("Apply now", f"https://{HOST}/x"), ("Sign in", f"https://{HOST}/x"),
                                        ("My account", f"https://{HOST}/x"), ("Open role", f"https://{HOST}/jobs/1/apply"),
                                        ("Open role", f"https://{HOST}/login")])
async def test_a_link_that_is_a_control_is_still_refused(tools, label, href):
    tools.elements = [el(1, label=label, href=href)]
    await opened()
    assert (await call(st.click, 1))["ok"] is False and not tools.clicked


@pytest.mark.parametrize("label", ["Postcode", "Search job postings"])
async def test_a_postcode_or_postings_search_box_takes_the_owners_word(tools, label):
    tools.elements = [el(1, "input", "text", label=label, name="q", searchbox=True)]
    await opened()
    assert (await call(st.type_text, 1, "analyst"))["ok"] is True


async def test_an_email_box_is_still_never_typed_in(tools):
    tools.elements = [el(1, "input", "text", label="Email address", name="email", searchbox=True)]
    await opened()
    assert (await call(st.type_text, 1, "analyst"))["ok"] is False


@pytest.mark.parametrize("kind,result", [("source", "not_found"), ("read", "unreadable"), ("listing", "unreadable"),
                                         ("scan", "failed"), ("map", "failed")])
def test_the_lease_held_reply_names_the_result_the_kind_takes(kind, result):
    assert f"as {result} with the note" in st.lease_held_reply(kind)["how_to_fix"]


def test_the_lease_held_reply_for_an_unknown_kind_names_them_all():
    text = st.lease_held_reply()["how_to_fix"]
    assert "not_found" in text and "unreadable" in text and "failed" in text


async def test_a_session_that_holds_no_item_can_still_close_its_tab(tools, monkeypatch):
    await opened()
    monkeypatch.setattr(st.browser_pace, "_asker", lambda: SID)  # no item is held: the real gate would refuse
    assert (await call(st.close))["closed"] is True and not st._held


async def test_a_snapshot_past_the_element_limit_says_how_many_more_there_are(tools):
    tools.elements = [el(1, label="Next page", href=f"{URL}?p=2")]
    tools.more = 7
    await opened()
    out = await call(st.snapshot)
    assert out["more"] == 7 and "scroll" in out["next"]


async def test_a_snapshot_that_lists_all_has_no_more(tools):
    tools.elements = [el(1, label="Next page", href=f"{URL}?p=2")]
    await opened()
    assert "more" not in await call(st.snapshot)


def test_the_snapshot_script_counts_the_elements_it_does_not_list():
    assert "more += 1" in st._SNAPSHOT and "more: more" in st._SNAPSHOT


async def test_only_the_owners_own_words_are_typed_when_they_are_known(tools):
    tools.elements = [el(1, "input", "text", label="Job title", name="q", searchbox=True)]
    await opened()
    st._held[SID].allowed = {"data", "analyst", "exampleton"}
    assert (await call(st.type_text, 1, "plumber"))["ok"] is False and not tools.typed
    assert (await call(st.type_text, 1, "Data Analyst"))["ok"] is True


async def test_a_box_with_no_placeholder_cannot_be_typed_twice(tools):
    box = el(1, "input", "text", label="", name="q", searchbox=True)
    tools.elements = [box]
    await opened()
    assert (await call(st.type_text, 1, "analyst"))["ok"] is True
    box["label"] = "analyst"  # its own value now labels it
    assert (await call(st.type_text, 1, "analyst"))["ok"] is False


async def test_a_suggestion_with_no_text_matches_no_word(tools):
    tools.elements = [el(1, "input", "text", label="Job title", name="q", searchbox=True),
                      el(2, "li", label="", role="option", listbox=True)]
    await opened()
    await call(st.type_text, 1, "analyst")
    out = await call(st.pick, 2)
    assert out["ok"] is False and not tools.clicked


@pytest.mark.parametrize("name", ["emailAddress", "coverLetter", "userPhone"])
async def test_a_camel_case_personal_field_is_never_typed_in(tools, name):
    tools.elements = [el(1, "input", "text", label="", name=name, searchbox=True)]
    await opened()
    assert (await call(st.type_text, 1, "analyst"))["ok"] is False


async def test_a_page_on_another_stopped_host_is_not_loaded_and_an_open_one_is(tools, monkeypatch):
    """Finding 30 (2.58.2, PRD 28.5): a session's page load is checked against the loaded host's stops and rests."""
    seen = []

    async def refresh(session, owner, host, now=None):
        seen.append(host)
        return "refused twice" if "stopped.example.test" in host else None

    navigated = []
    real = tools.navigate

    async def navigate(tab, url, *, bodies=False):
        navigated.append(url)
        return await real(tab, url, bodies=bodies)

    monkeypatch.setattr(host_stops, "refresh", refresh)
    monkeypatch.setattr(tools, "navigate", navigate)
    got = await call(st.open_page, "https://stopped.example.test/jobs")
    assert got["ok"] is False and "refused twice" in json.dumps(got) and not navigated
    assert (await call(st.open_page, URL))["ok"] and navigated == [URL]


async def test_the_stop_check_lets_go_of_the_write_turn_before_the_tab_is_opened(js, tools, monkeypatch):
    """Found live on 2.58.2 (2026-12-07): the stop check before a page load read on the door's writer session and kept
    its transaction, so the file's one write turn was held while the tab opened and the page loaded (21 times in five
    hours, up to 9.7 s, writers behind it told busy). The check reads and lets go before any slow browser work."""
    monkeypatch.setattr(host_stops, "refresh", REAL_REFRESH)
    held_at_tab = []

    def tab():
        class Tab:
            async def __aenter__(self_):
                held_at_tab.append(session.in_transaction())
                return SimpleNamespace(url=URL)

            async def __aexit__(self_, *exc):
                pass

        return Tab()

    monkeypatch.setattr(tools, "tab", tab)
    async with db.session_factory()() as session:
        assert (await st.open_page(session, "owner", URL))["ok"]
    assert held_at_tab == [False]
