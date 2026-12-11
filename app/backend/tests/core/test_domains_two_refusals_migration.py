"""Migration 0175 makes every stop recorded for good a first refusal (the owner, 2026-11-19: "make it two refusals";
docs/PRD.md path 28): paused until the owner's next off hours start, so the domain is read again then and a refusal
after it is the second. A stop that already ends and a stop made under the old "blocked N times in a row" rule are left
as they are. Everything here is made up."""

import importlib.util
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app import db
from app.jobsearch.models import BrowserDomain

OWNER = "tester"
NOW = datetime(2026, 11, 19, 14, 0, tzinfo=UTC)

_path = db.BACKEND_DIR / "migrations" / "versions" / "0175_domains_two_refusals.py"
_spec = importlib.util.spec_from_file_location("migration_0175", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


async def _rows(session) -> dict[str, BrowserDomain]:
    return {r.domain: r for r in (await session.scalars(select(BrowserDomain))).all()}


async def test_a_stop_for_good_becomes_a_first_refusal_paused_to_the_next_off_hours_start(js):
    async with db.session_factory()() as session:
        session.add_all([
            BrowserDomain(owner=OWNER, domain="refused.example.test", stopped_at=NOW, stopped_for="answered 403"),
            BrowserDomain(owner=OWNER, domain="old-rule.example.test", stopped_at=NOW,
                          stopped_for="blocked 5 times in a row; last: a check"),
            BrowserDomain(owner=OWNER, domain="nightly.example.test", stopped_at=NOW, stopped_for="a check",
                          stopped_until=datetime(2026, 11, 20, 1, 0, tzinfo=UTC)),
            BrowserDomain(owner=OWNER, domain="read.example.test", blocks=0),
        ])
        await session.flush()
        changed = await session.run_sync(lambda s: m.pause_the_stops(s.connection(), ZoneInfo("UTC"), NOW))
        session.expire_all()
        rows = await _rows(session)
    assert changed == 2
    refused = rows["refused.example.test"]
    assert (refused.refusals, refused.stopped_until) == (1, datetime(2026, 11, 20, 1, 0, tzinfo=UTC))
    assert refused.stopped_at == NOW and refused.stopped_for == "answered 403", "the stop's own record is kept"
    old = rows["old-rule.example.test"]
    assert (old.refusals, old.stopped_until) == (2, None), "several refusals already: stays for good"
    night = rows["nightly.example.test"]
    assert (night.refusals, night.stopped_until) == (0, datetime(2026, 11, 20, 1, 0, tzinfo=UTC)), "never counted"
    assert (rows["read.example.test"].refusals, rows["read.example.test"].stopped_at) == (0, None)


async def test_the_next_off_hours_start_is_the_owners_own_and_a_second_run_changes_nothing(js):
    async with db.session_factory()() as session:
        session.add(BrowserDomain(owner=OWNER, domain="refused.example.test", stopped_at=NOW, stopped_for="403"))
        await session.flush()
        zone = ZoneInfo("America/New_York")
        assert await session.run_sync(lambda s: m.pause_the_stops(s.connection(), zone, NOW)) == 1
        session.expire_all()
        (row,) = (await _rows(session)).values()
        assert row.stopped_until == datetime(2026, 11, 20, 6, 0, tzinfo=UTC), "1 AM in New York in November"
        assert await session.run_sync(lambda s: m.pause_the_stops(s.connection(), zone, NOW)) == 0


def test_a_window_with_no_start_is_a_day_on():
    now = datetime(2026, 11, 19, 14, 0, tzinfo=UTC)
    assert m.next_off_hours_start({"off_hours_start": "01:00", "off_hours_end": "01:00"}, now, ZoneInfo("UTC")) == (
        datetime(2026, 11, 20, 14, 0, tzinfo=UTC))
    assert m.next_off_hours_start({"off_hours_start": "22:30"}, now, ZoneInfo("UTC")) == (
        datetime(2026, 11, 19, 22, 30, tzinfo=UTC))
