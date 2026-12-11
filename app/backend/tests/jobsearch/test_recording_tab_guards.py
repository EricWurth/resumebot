"""A recording takes the page browser's one tab with the guards a read has (the 2026-12-06 night review, finding 23's
other half, 2.58.2): the connection and memory looks first, the wait outside the work box, the page lease while the
tab is open. Fakes only; every name is made up."""

import asyncio
from datetime import UTC, datetime

import pytest

from app import db
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser.recipes import html_record, page_run
from app.jobsearch.fetch import light_check
from app.sites.models import SiteRecording
from tests.support import OWNER

HOST = "careers.example.test"
ADDRESS = f"https://{HOST}/openings"


async def _asked_for_a_host() -> object:
    async with db.session_factory()() as session:
        rec = SiteRecording(owner=OWNER, site_id=None, host=HOST, reason="first", state="requested",
                            requested_at=datetime(2026, 10, 27, 1, 0, tzinfo=UTC), url=ADDRESS)
        session.add(rec)
        await session.commit()
        return rec.id


async def test_a_recording_held_for_the_connection_never_waits_for_the_tab(js, monkeypatch):
    rec_id = await _asked_for_a_host()
    monkeypatch.setattr(light_check, "paused", lambda: True)
    async with page_run._one_tab:
        with pytest.raises(browser_code.ConnectionDown):
            await asyncio.wait_for(html_record.record_by_code(OWNER, rec_id), 5)


async def test_a_proposal_held_for_the_connection_never_waits_for_the_tab(monkeypatch):
    monkeypatch.setattr(light_check, "paused", lambda: True)
    async with page_run._one_tab:
        with pytest.raises(browser_code.ConnectionDown):
            await asyncio.wait_for(page_run.propose(ADDRESS, None), 5)


async def test_a_proposal_with_no_room_for_a_tab_opens_none(monkeypatch):
    async def no_room():
        raise browser_code.MemoryHeld("no new tab")

    monkeypatch.setattr(light_check, "paused", lambda: False)
    monkeypatch.setattr(browser_code, "_room_for_a_tab", no_room)
    with pytest.raises(browser_code.MemoryHeld):
        await page_run.propose(ADDRESS, None)
    assert not page_run._one_tab.locked()
