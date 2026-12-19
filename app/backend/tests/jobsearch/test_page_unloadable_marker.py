"""The mark that the app's own digest could not load an item's page ends when that item's session loads the page
itself (`browser.page_open`, `browser.page_snapshot`): a session that read the page and hands back a real `not_found`
gets the normal handling (a counted try), not the site-is-down wait (the owner, 2026-12-08; review of 2.58.6). Fake
driver and fake tab: no browser, no network."""

import json
from types import SimpleNamespace

import pytest

from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import handback as bh
from app.jobsearch.browser import session_tools as st
from tests.builders import WORKER, browser_world, hand_back, in_session, items, next_item
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_work import _role as session_role
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "example_world")

URL = "https://careers.example.test/jobs/1"


class Driver:
    def tab(self):
        class Tab:
            async def __aenter__(self_):
                return SimpleNamespace(url=URL)

            async def __aexit__(self_, *exc):
                return None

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
        if "elements: out" in script:
            return json.dumps({"url": URL, "title": "Jobs", "text": "x" * 200, "elements": [], "more": 0})
        if "location.href" in script:
            return json.dumps({"url": URL, "title": "Jobs"})
        return True


@pytest.fixture
def page(monkeypatch):
    driver = Driver()
    monkeypatch.setattr(st, "shared", lambda: cf.SharedBrowser(make=lambda: driver))

    async def no_room():
        return None

    monkeypatch.setattr(st.bc, "_room_for_a_tab", no_room)
    yield
    st._held.clear()


async def _marked_item() -> str:
    await browser_world(extra_sites=False)
    await session_role(1)
    got = await next_item(WORKER)
    item_id = got["item"]["item_id"]
    bh.note_page_unloaded(item_id)  # the app's own digest could not load the page
    return item_id


async def _handed_back_as_not_found(item_id: str):
    await hand_back(WORKER, item_id, "not_found", note="no posting with this title on the site")
    return (await items(kind="source"))[0]


async def test_a_page_the_session_opened_itself_clears_the_unloadable_mark(js, page):
    item_id = await _marked_item()
    await in_session(WORKER, lambda s: st.open_page(s, OWNER, URL))
    assert item_id not in bh._unloaded
    row = await _handed_back_as_not_found(item_id)
    assert row.tries == 1, "a real not_found after the session read the page is a counted try, not a site that is down"


async def test_a_snapshot_of_the_session_page_clears_the_unloadable_mark(js, page):
    item_id = await _marked_item()
    await in_session(WORKER, lambda s: st.open_page(s, OWNER, URL))
    bh.note_page_unloaded(item_id)  # marked again after the open: the snapshot of the loaded page clears it too
    await in_session(WORKER, lambda s: st.snapshot(s, OWNER))
    assert item_id not in bh._unloaded
    assert (await _handed_back_as_not_found(item_id)).tries == 1


async def test_a_mark_with_no_page_loaded_by_the_session_still_waits_for_a_later_day(js, page):
    item_id = await _marked_item()
    await hand_back(WORKER, item_id, "not_found", note="the page never opened for me")
    row = (await items(kind="source"))[0]
    assert (row.state, row.tries) == ("waiting", 0)


async def test_a_session_page_open_that_cannot_load_marks_the_item_unloaded_and_spends_no_try(js, page, monkeypatch):
    """B6 (2026-12-08 rule): a load that times out in the session's own `page_open` is a site that is down, not a
    not_found the session may hand back for a counted try."""
    await browser_world(extra_sites=False)
    await session_role(1)
    item_id = (await next_item(WORKER))["item"]["item_id"]

    async def never_loads(self, tab, url, *, bodies=False):
        raise st.bc.PageUnloadable("the page did not load in time")

    monkeypatch.setattr(Driver, "navigate", never_loads)
    got = await in_session(WORKER, lambda s: st.open_page(s, OWNER, URL))
    assert got.get("ok") is not True
    await hand_back(WORKER, item_id, "not_found", note="the page never opened for me")
    row = (await items(kind="source"))[0]
    assert (row.state, row.tries) == ("waiting", 0)


class _Clicking(Driver):
    def __init__(self):
        self.clicked = 0

    async def click(self, tab, selector):
        self.clicked += 1
        return True


@pytest.mark.parametrize("tool", ["click", "pick"])
async def test_a_click_or_pick_onto_a_stopped_host_is_refused_before_the_click(js, monkeypatch, tool):
    """B5: a link that leads to another host goes through `host_stops.refresh` like `page_open`; a host in a pause,
    rest or stop is not loaded by a click."""
    await browser_world(extra_sites=False)
    await session_role(1)
    await next_item(WORKER)
    driver = _Clicking()
    monkeypatch.setattr(st, "shared", lambda: cf.SharedBrowser(make=lambda: driver))

    async def no_room():
        return None

    monkeypatch.setattr(st.bc, "_room_for_a_tab", no_room)
    seen: list[str] = []

    async def refresh(session, owner, address, *a, **k):
        seen.append(address)
        return "paused for a day" if "other.example.test" in address else None

    monkeypatch.setattr(st.host_stops, "refresh", refresh)
    link = {"tag": "a", "href": "https://other.example.test/jobs/2", "label": "Head Chef", "n": 1}
    if tool == "pick":
        link.update(listbox=True, label="chef")

    async def lookup(held, n):
        return link

    monkeypatch.setattr(st, "_lookup", lookup)
    try:
        await in_session(WORKER, lambda s: st.open_page(s, OWNER, URL))
        if tool == "pick":
            held = next(iter(st._held.values()))
            held.words.append("chef")
        got = await in_session(WORKER, lambda s: getattr(st, tool)(s, OWNER, 1))
        assert got.get("ok") is not True
        assert driver.clicked == 0, "the click went to a stopped host"
        assert any("other.example.test" in a for a in seen)
    finally:
        st._held.clear()
