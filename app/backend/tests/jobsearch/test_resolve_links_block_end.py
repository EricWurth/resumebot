"""The Resolve_links step of the boards read starts no careers-page look once its read's block has ended or search
activity was paused (the 2026-12-11 night review: 13 looks began after the read's block ended at 07:00:59; docs/PRD.md
25.10, 25.14). The look is a fake that asks the `go_on` it is given, as the real one does before each employer and
after each natural-pace wait. Made-up hosts, no network."""

import time

import pytest

from app import db
from app.jobsearch import actions
from app.jobsearch.employers import resolve
from app.jobsearch.fetch import polite
from tests.jobsearch.example_world import example_world  # noqa: F401
from tests.support import OWNER

pytestmark = pytest.mark.usefixtures("example_world")


class _Fetch:
    deadline = None

    async def close(self):
        return None


async def _may_look_go_on(monkeypatch, *, by, stop=None) -> bool | None:
    """What the step's `go_on` answers inside a read with the deadline `by` and the stop cell `stop`; None when the
    step gave the look none."""
    seen: dict = {}

    async def pages(session, owner, fetch, limit=None, only=None):
        return {"read": 0, "found": {}, "refused": {}}

    async def whole(session, owner, fetch, limit=20, only=None):
        return {"completed": 0}

    async def look(session, owner, limit=None, only=None, go_on=None):
        seen["answer"] = None if go_on is None else await go_on()
        return {}

    monkeypatch.setattr(resolve, "from_pages", pages)
    monkeypatch.setattr(resolve, "complete_boards", whole)
    monkeypatch.setattr(resolve, "look", look)
    monkeypatch.setattr(polite, "make", lambda: _Fetch())
    tokens = (polite.READ_BY.set(by), polite.READ_STOP.set(stop))
    try:
        async with db.session_factory()() as session:
            await actions.resolve_links(session, None, {"owner": OWNER})
            await session.commit()
    finally:
        polite.READ_STOP.reset(tokens[1])
        polite.READ_BY.reset(tokens[0])
    return seen["answer"]


async def test_no_look_starts_after_the_reads_block_has_ended(js, monkeypatch):
    assert await _may_look_go_on(monkeypatch, by=time.monotonic() - 1) is False


async def test_no_look_starts_when_the_read_was_stopped_by_a_pause(js, monkeypatch):
    assert await _may_look_go_on(monkeypatch, by=time.monotonic() + 3600, stop=[True]) is False


async def test_the_looks_go_on_while_the_reads_block_has_time_left(js, monkeypatch):
    assert await _may_look_go_on(monkeypatch, by=time.monotonic() + 3600) is True


async def test_a_read_with_no_time_limit_looks_as_before(js, monkeypatch):
    assert await _may_look_go_on(monkeypatch, by=None) is True
