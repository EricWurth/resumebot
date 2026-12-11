"""What the night left (`missions/night_left.py`, docs/PRD.md 28.8c): the boards and posting texts owed, done and
left, the oldest text owed and the roles that have no text, read from the day's tally and the queues, so the numbers
exist even when the read ended failed. Made-up rows, an injected clock, no network."""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest

from app import db
from app.jobsearch import stages
from app.jobsearch.missions import core as missions
from app.jobsearch.missions import night_left
from app.jobsearch.models import BrowserItem, Opportunity, Todo
from app.jobsearch.postings import read_progress
from app.jobsearch.work import day_tally
from tests.support import OWNER, pin_clock

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
DAY = date(2026, 12, 2)


@pytest.fixture(autouse=True)
def _fresh(js, monkeypatch):
    pin_clock(monkeypatch, NOW, "UTC")
    day_tally.reset()
    yield
    day_tally.reset()


async def _read_run(started_at: datetime = NOW - timedelta(hours=10), outcome: str = "running"):
    async with db.session_factory()() as session:
        entry = await missions.open_run(session, OWNER, missions.READ, started_by="schedule", summary="",
                                        started={"reading": True}, at=started_at)
        entry.outcome = outcome
        await session.commit()
        return entry.id


async def _left() -> dict:
    async with db.session_factory()() as session:
        return await night_left.of(session, OWNER, DAY, now=NOW)


async def test_a_read_that_raises_after_40_of_100_sites_still_reports_what_it_owed(monkeypatch):
    run_id = await _read_run(outcome="failed")
    day_tally._first[DAY] = (NOW - timedelta(hours=11)).isoformat()  # the tally began before the read did
    read_progress.READ_RUN.set(run_id)
    async with db.session_factory()() as session:
        await read_progress.set_part(session, "built_in", 100)
        await read_progress.note_sites(session, [uuid.uuid4() for _ in range(40)])
    got = await _left()
    assert got["boards"] == {"owed": 100, "done": 40, "left": 60}
    assert got["read_runs"] == [{"run": str(run_id)[:8], "outcome": "failed"}]
    assert got["complete"] is True


async def test_two_parts_owe_the_sum_of_their_sites():
    read_progress.READ_RUN.set(await _read_run())
    async with db.session_factory()() as session:
        await read_progress.set_part(session, "built_in", 30)
        await read_progress.set_part(session, "skilled", 20)
    assert (await _left())["boards"]["owed"] == 50


async def test_a_day_whose_texts_step_never_ran_owes_what_the_queue_holds_and_filled_none():
    await _read_run()
    async with db.session_factory()() as session:
        session.add(BrowserItem(id=uuid.uuid4(), owner=OWNER, kind="read", target="a", domain="jobs.example.test",
                                state="waiting", next_at=NOW, created_at=NOW - timedelta(hours=5)))
        session.add(Todo(owner=OWNER, topic="role.details", key="b", posted_at=NOW - timedelta(hours=7)))
        await session.commit()
    texts = (await _left())["texts"]
    assert (texts["owed"], texts["filled"], texts["left"]) == (2, 0, 2)
    assert texts["oldest_owed_hours"] == 7.0


async def test_texts_owed_and_filled_come_from_the_tally_and_left_from_the_queue_now():
    day_tally.top(DAY, "owed:texts", 300)
    day_tally.add(DAY, "done:texts", 120)
    await _read_run()
    texts = (await _left())["texts"]
    assert (texts["owed"], texts["filled"], texts["left"]) == (300, 120, 0)
    assert texts["oldest_owed_hours"] is None


async def test_followup_and_landing_zone_roles_with_no_text_are_counted_as_without_text():
    """Old: Followup needed only (a Landing Zone role waiting for its text was not counted, the starved population was
    half hidden). New: Followup needed and Landing Zone, where a gate-passer with no text waits (PRD 32.6a, 28.8c;
    2.58.5, the owner, 2026-12-08); a role past them is no one waiting for text here."""
    async with db.session_factory()() as session:
        for slug, status, description in (("a", stages.FOLLOWUP_NEEDED, ""),
                                          ("b", stages.FOLLOWUP_NEEDED, "Whole text."),
                                          ("c", stages.LANDING_ZONE, ""),
                                          ("d", stages.LANDING_ZONE, "Whole text."),
                                          ("e", stages.CLEANSED_DATA, "")):
            session.add(Opportunity(owner=OWNER, slug=slug, company=f"Co {slug}", title=f"Lead {slug}", origin="scout",
                                    match_key=f"co {slug}|lead {slug}", status=status, found=DAY,
                                    url=f"https://jobs.example.test/{slug}", description=description))
        await session.commit()
    assert (await _left())["roles_without_text"] == 2


async def test_a_day_with_no_read_says_it_is_not_complete_and_invents_no_zeros():
    got = await _left()
    assert got["complete"] is False
    assert got["boards"] == {"owed": None, "done": None, "left": None}
    assert got["texts"]["owed"] is None and got["texts"]["filled"] is None
    assert got["read_runs"] == []


async def test_a_tally_that_began_after_the_days_first_read_is_not_complete():
    await _read_run(started_at=NOW - timedelta(hours=10))
    day_tally.top(DAY, "owed:boards", 10)
    day_tally._first[DAY] = (NOW - timedelta(hours=2)).isoformat()
    assert (await _left())["complete"] is False
    day_tally._first[DAY] = (NOW - timedelta(hours=11)).isoformat()
    assert (await _left())["complete"] is True


async def test_texts_the_browser_queue_filled_count_as_filled_when_the_texts_step_never_ran():
    day_tally.add(DAY, "done:texts", 7)  # written by `browser/handback.py`, not by the read's texts step
    got = (await _left())["texts"]
    assert (got["owed"], got["filled"]) == (7, 7)


async def test_filled_never_shows_above_owed():
    day_tally.top(DAY, "owed:texts", 5)
    day_tally.add(DAY, "done:texts", 9)
    await _read_run()
    got = (await _left())["texts"]
    assert (got["owed"], got["filled"]) == (9, 9)


PAST = date(2026, 12, 1)


async def _left_on(day: date) -> dict:
    async with db.session_factory()() as session:
        return await night_left.of(session, OWNER, day, now=NOW)


async def _a_queue_now():
    """What the queues hold now: one waiting read, one role with no text (the live numbers a past day must not show)."""
    async with db.session_factory()() as session:
        session.add(BrowserItem(id=uuid.uuid4(), owner=OWNER, kind="read", target="a", domain="jobs.example.test",
                                state="waiting", next_at=NOW, created_at=NOW - timedelta(hours=5)))
        session.add(Opportunity(owner=OWNER, slug="no-text", company="Acme", title="Analyst", fit=3,
                                status=stages.FOLLOWUP_NEEDED, match_key="acme|analyst", origin="scout"))
        await session.commit()


async def test_a_past_day_gives_none_for_what_only_the_queues_now_can_say():
    """Found 2026-12-08 (bug hunt 2, 6, 11, 18): the queue's size now was printed on every past night."""
    await _a_queue_now()
    day_tally.top(PAST, "owed:texts", 300)
    day_tally.add(PAST, "done:texts", 120)
    day_tally._first[PAST] = (NOW - timedelta(days=1, hours=11)).isoformat()
    got = await _left_on(PAST)
    assert (got["texts"]["owed"], got["texts"]["filled"]) == (300, 120), "what the day recorded stays"
    assert got["texts"]["left"] is None and got["texts"]["oldest_owed_hours"] is None
    assert got["roles_without_text"] is None and got["employers"]["wanting_look"] is None
    assert got["live_as_of"] is None


async def test_a_past_day_whose_texts_step_never_ran_does_not_owe_what_the_queue_holds_now():
    await _a_queue_now()
    day_tally.add(PAST, "done:texts", 7)
    texts = (await _left_on(PAST))["texts"]
    assert (texts["owed"], texts["filled"]) == (None, 7)


async def test_today_says_its_live_numbers_are_as_of_now():
    await _a_queue_now()
    got = await _left()
    assert got["live_as_of"] == NOW.isoformat()
    assert got["texts"]["left"] >= 1 and got["roles_without_text"] == 1  # the role's own to-do waits too
