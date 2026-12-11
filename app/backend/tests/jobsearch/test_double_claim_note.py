"""The debug-only `claims double` line names real double claims only (2.57.1, 2026-12-06): a browser item returned by a
pace return or a code hold (no try) and claimed again within ten minutes is no double claim, since the earlier claim no
longer holds it. Every id is made up."""

from datetime import UTC, datetime, timedelta

import pytest

from app import db, night_log
from app import settings as app_settings
from app.jobsearch.models import BrowserItem, HandOut
from app.jobsearch.work import hand_outs
from tests.support import OWNER

NOW = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)


@pytest.fixture
def lines(monkeypatch):
    seen: list[tuple] = []
    monkeypatch.setattr(night_log, "emit", lambda *a, **k: seen.append((a, k)))
    monkeypatch.setattr(app_settings.settings, "debug", True)
    return seen


async def _earlier(state: str, taken: bool) -> str:
    item = BrowserItem(owner=OWNER, kind="read", domain="x.example.test", link="https://x.example.test/a",
                       state=state,
                       next_at=NOW, target="x")
    async with db.session_factory()() as session:
        session.add(item)
        await session.flush()
        key = str(item.id)
        session.add(HandOut(owner=OWNER, kind=hand_outs.BROWSER_READER, items=[key], runner="r1",
                            session_id="s1" if taken else None, created_at=NOW - timedelta(minutes=2),
                            lease_until=NOW + timedelta(minutes=1)))
        await session.commit()
    return key


async def _claim_again(key: str) -> None:
    async with db.session_factory()() as session:
        await hand_outs.claim(session, OWNER, hand_outs.BROWSER_READER, [key], "r2", NOW)
        await session.commit()


async def test_an_item_the_earlier_taken_claim_no_longer_holds_is_no_double_claim(js, lines):
    await _claim_again(await _earlier("waiting", taken=True))
    assert lines == []


async def test_an_item_the_earlier_taken_claim_still_holds_is_a_double_claim(js, lines):
    key = await _earlier("leased", taken=True)
    await _claim_again(key)
    assert len(lines) == 1 and lines[0][1]["items"] == key


async def test_an_untaken_live_claim_of_the_item_is_a_double_claim(js, lines):
    key = await _earlier("waiting", taken=False)
    await _claim_again(key)
    assert len(lines) == 1 and lines[0][1]["other_state"] == "live"


