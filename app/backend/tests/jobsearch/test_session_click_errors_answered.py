"""A page tool whose click is kept off by a pop-up, or whose tab was closed under it, answers with the door's normal
tool error and raises nothing (found in the engine log, 2026-12-02 to 12-09: RowBlocked and TargetClosedError escaped
the browser door as an uncaught 500)."""

import json
from types import SimpleNamespace

import pytest
from playwright._impl._errors import TargetClosedError

from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import session_tools as st
from app.jobsearch.fetch import host_stops
from tests.builders import WORKER

HOST = "careers.example.test"
URL = f"https://{HOST}/jobs"
SID = f"{WORKER}-1"
ELEMENT = {"n": 1, "tag": "a", "type": "", "role": "", "label": "Software Engineer", "name": "",
           "href": f"https://{HOST}/jobs/1", "value": "", "pw": False, "listbox": False, "searchbox": False,
           "checked": False, "disabled": False, "options": None}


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
        if "describe(el, " in script and "const el = document.querySelector" in script:
            return json.dumps(ELEMENT)
        if "elements: out" in script:
            return json.dumps({"url": URL, "title": "Jobs", "text": "x" * 200, "elements": [ELEMENT], "more": 0})
        return json.dumps({"url": URL, "title": "Jobs", "text": "x" * 200})

    async def click(self, tab, selector):
        return True

    async def type_text(self, tab, selector, text, rng=None):
        return True

    async def scroll(self, tab, fraction, rng):
        return False

    async def responses(self, tab):
        return []


async def _gate(session, owner):
    return SID


@pytest.fixture
def tools(monkeypatch):
    driver = Driver()
    monkeypatch.setattr(st, "shared", lambda: cf.SharedBrowser(make=lambda: driver))
    monkeypatch.setattr(st, "_gate", _gate)

    async def refresh(session, owner, host, now=None):
        return None

    monkeypatch.setattr(host_stops, "refresh", refresh)
    yield driver
    st._held.clear()


async def call(fn, *args):
    return await fn(None, "owner", *args)


async def opened():
    assert (await call(st.open_page, URL))["ok"]

NOT_CLICKABLE = "not clickable: a pop-up kept the click off it"
GONE = "the tab is gone"


def _raising(exc):
    async def fail(*args, **kwargs):
        raise exc

    return fail


@pytest.mark.parametrize("tool", ["click", "pick"])
async def test_a_blocked_click_answers_not_clickable(tools, tool):
    tools.click = _raising(cf.RowBlocked("TimeoutError: Locator.click: Timeout 4000ms exceeded."))
    await opened()
    ELEMENT["listbox"] = tool == "pick"  # only a suggestion is picked, and only a link is clicked
    await call(st.snapshot)
    st._held[SID].words.append("software")  # what a pick matches against
    out = await call(getattr(st, tool), 1)
    assert out["ok"] is False and out["reason"] == NOT_CLICKABLE


@pytest.mark.parametrize("tool", ["click", "pick", "snapshot", "read_text", "network", "scroll", "choose", "type_text"])
async def test_a_closed_tab_answers_the_tab_is_gone(tools, tool):
    await opened()
    ELEMENT["listbox"] = tool in ("pick", "choose")
    await call(st.snapshot)
    st._held[SID].words.append("software")
    closed = _raising(TargetClosedError("Page.evaluate: Target page, context or browser has been closed"))
    tools.click = tools.type_text = tools.evaluate = closed
    tools.scroll = tools.responses = closed
    args = {"click": (1,), "pick": (1,), "choose": (1, "x"), "type_text": (1, "engineer"), "scroll": (0.5,)}
    out = await call(getattr(st, tool), *args.get(tool, ()))
    assert out["ok"] is False and out["reason"] == GONE
