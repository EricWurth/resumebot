"""A page snapshot or text read waits once, inside the call, for a page that renders its text late."""

import json

import pytest

from app.jobsearch.browser import session_tools as st


class _Tab:
    """A fake tab: its text appears `appears` seconds after load on the injected clock."""

    def __init__(self, now, appears):
        self.now, self.appears, self.looks = now, appears, 0

    async def evaluate(self, tab, expression):
        text = "x" * 500 if self.now[0] >= self.appears else ""
        if expression == st._TEXT_LENGTH:
            self.looks += 1
            return len(text)
        return json.dumps({"url": "https://a.example.test/", "title": "t", "text": text, "elements": []})


@pytest.fixture
def rig(monkeypatch):
    now = [0.0]

    async def pause(seconds):
        now[0] += seconds

    async def gate(session, owner):
        return "s"

    monkeypatch.setattr(st, "clock", lambda: now[0])
    monkeypatch.setattr(st, "pause", pause)
    monkeypatch.setattr(st, "_gate", gate)

    def make(appears):
        driver = _Tab(now, appears)
        held = st.Held(None, driver, object(), "a.example.test")

        async def have(sid):
            return held

        monkeypatch.setattr(st, "_have", have)
        return driver

    return make, now


@pytest.mark.parametrize("call", ["snapshot", "read_text"])
async def test_late_text_is_waited_for_once(rig, call):
    make, now = rig
    driver = make(appears=4.0)
    out = await getattr(st, call)(None, "o")
    assert out["ok"] and len(out["text"]) == 500
    assert 4.0 <= now[0] < 6.0 and driver.looks >= 2


async def test_page_that_never_renders_is_answered_after_the_bound(rig):
    make, now = rig
    make(appears=999.0)
    out = await st.read_text(None, "o")
    assert out["ok"] and out["text"] == ""
    assert now[0] <= st.RENDER_WAIT_SECONDS + st.RENDER_POLL_SECONDS


async def test_page_with_text_is_not_waited_for(rig):
    make, now = rig
    driver = make(appears=0.0)
    await st.snapshot(None, "o")
    assert now[0] == 0.0 and driver.looks == 1
