"""A session's page read does not wait behind a stuck tab (2026-11-23: about 30 `browser.page_digest` calls got no
answer for 300 seconds). The causes, seen in the transcripts' timings: a session's own open page held its host's one
tab while its own digest of that host waited for it, and a page a session left behind held the host for 15 minutes
while every digest of the site queued behind it. A fake driver and a fake tab: no browser, no network. Every site is
made up."""

import asyncio
import contextlib
from types import SimpleNamespace

import pytest

from app import night_log
from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import session_tools as st
from app.jobsearch.fetch import host_stops

HOST = "careers.example.test"


class Driver:
    """`PageDriver`'s shape for `SharedBrowser`: tabs are plain objects."""

    def __init__(self):
        self.crashed = False

    async def start(self):
        pass

    async def stop(self):
        pass

    def tab(self):
        class Tab:
            async def __aenter__(self):
                return SimpleNamespace(url="about:blank")

            async def __aexit__(self, *exc):
                pass

        return Tab()


@pytest.fixture
def box(monkeypatch):
    shared = cf.SharedBrowser(make=Driver, idle=3600)
    monkeypatch.setattr(st, "shared", lambda: shared)

    async def refresh(session, owner, host, now=None):  # no database here: no host is stopped
        return None

    monkeypatch.setattr(host_stops, "refresh", refresh)
    yield shared
    st._held.clear()


async def _hold(box, sid: str, host: str = HOST, used: float = 0.0) -> st.Held:
    """What `open_page` leaves: the session's tab held, with the host's lock held through it."""
    stack = contextlib.AsyncExitStack()
    driver, tab = await stack.enter_async_context(box.tab(host))
    held = st._held[sid] = st.Held(stack, driver, tab, host, used=used)
    return held


async def _read(box, seconds: float = 0.05) -> str:
    token = cf.host_wait.set(seconds)
    try:
        async with box.tab(HOST):
            return "read"
    except cf.bc.BrowserUnavailable as exc:
        return str(exc)
    finally:
        cf.host_wait.reset(token)


async def test_a_stuck_load_ends_at_its_own_limit_even_when_the_browser_never_answers(monkeypatch):
    monkeypatch.setattr(cf, "LOAD_TIMEOUT_MS", 50)
    monkeypatch.setattr(cf, "LOAD_GRACE_SECONDS", 0.05)

    async def never(*_a, **_k):
        await asyncio.Event().wait()

    driver = object.__new__(cf.PageDriver)
    driver._seen, driver._went, driver._tags = {}, {}, night_log.Bounded(256)

    class Tab:
        goto = staticmethod(never)
        url = "about:blank"

    tab = Tab()
    with pytest.raises(cf.bc.BrowserUnavailable, match="would not load"):
        await asyncio.wait_for(driver.navigate(tab, f"https://{HOST}/x"), 5)


async def test_a_read_does_not_wait_forever_behind_a_tab_held_on_its_host(box):
    await _hold(box, "other-session")
    answer = await asyncio.wait_for(_read(box), 5)
    assert "could not be opened" in answer and "holds this site's tab" in answer


async def test_a_read_that_asks_for_no_limit_still_queues_as_before(box):
    held = await _hold(box, "other-session")
    queued = asyncio.create_task(_read_unbounded(box))
    await asyncio.sleep(0.05)
    assert not queued.done()
    await st.close_session("other-session")
    assert held and await asyncio.wait_for(queued, 30) == "read"


async def _read_unbounded(box) -> str:
    async with box.tab(HOST):
        return "read"


async def test_a_session_digesting_a_site_it_has_open_is_not_made_to_wait_for_itself(box):
    await _hold(box, "me", used=st.clock())
    assert "holds this site's tab" in await _read(box), "the page the session left open holds the host"
    assert await st.free_host("me", HOST) is True
    assert await asyncio.wait_for(_read(box), 5) == "read"


async def test_a_page_another_session_left_unused_lets_go_of_the_host_and_one_in_use_does_not(box, monkeypatch):
    now = 10_000.0
    monkeypatch.setattr(st, "clock", lambda: now)
    await _hold(box, "left-behind", used=now - st.YIELD_SECONDS - 1)
    assert await st.free_host("me", HOST) is False
    assert "left-behind" not in st._held and await asyncio.wait_for(_read(box), 5) == "read"
    await _hold(box, "working", used=now - 5)
    await st.free_host("me", HOST)
    assert "working" in st._held and "holds this site's tab" in await _read(box)


async def test_a_session_opening_a_page_gets_a_refusal_not_a_wait_when_the_host_stays_held(box, monkeypatch):
    monkeypatch.setattr(cf, "HOST_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(st, "_gate", _gate)
    await _hold(box, "working", used=st.clock())
    out = await asyncio.wait_for(st.open_page(None, "owner", f"https://{HOST}/jobs"), 5)
    assert out["ok"] is False and "could not give a tab" in out["reason"]


async def _gate(session, owner):
    return "me"
