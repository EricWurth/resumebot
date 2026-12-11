"""The mission and read-run ledger (lane log-missions): the lines `logs/night.log` gets for a mission's start, end and
skips, for each step of the board read, for its driver, its recovery and a Busy give-up. Fakes only: made-up runs,
a fake engine and action, no network."""

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app import db, night_log
from app.errors import Busy
from app.jobsearch.missions import boards_night, busy, record
from app.jobsearch.missions import core as missions
from app.jobsearch.missions.kinds.read_boards import ReadBoards
from app.jobsearch.models import MissionRun
from app.settings import settings
from tests.support import OWNER, load_profile, pin_clock


@pytest.fixture(autouse=True)
def night(caplog):
    caplog.set_level(logging.INFO, logger=night_log.LOGGER)
    night_log.forget_said()
    record.forget_skips()
    boards_night.forget_driver_missing()
    yield caplog


def _lines(caplog, event: str) -> list[str]:
    return [r.getMessage() for r in caplog.records
            if r.name.startswith(night_log.LOGGER) and r.getMessage().split(" ", 1)[0] == event]


async def _run(session, key: str = missions.READ, **kw) -> MissionRun:
    await load_profile(session, OWNER)
    return await missions.open_run(session, OWNER, key, started_by="schedule", summary="x", started=kw)


async def test_mission_end_fires_exactly_once_per_end_and_only_after_the_commit(js, night):
    async with db.session_factory()() as session:
        entry = await _run(session)
        night.clear()
        record.end(entry, "done", "Read 3 boards.")
        assert _lines(night, "mission.end") == [], "nothing is said before the commit"
        await session.commit()
        lines = _lines(night, "mission.end")
        assert len(lines) == 1 and "outcome=done" in lines[0] and f"run={str(entry.id)[:8]}" in lines[0]
        assert "mission=read_boards" in lines[0]
        await session.commit()
        assert len(_lines(night, "mission.end")) == 1


async def test_mission_end_says_nothing_when_the_end_is_rolled_back(js, night):
    async with db.session_factory()() as session:
        entry = await _run(session)
        await session.commit()
        record.end(entry, "failed", "no")
        await session.rollback()
        await session.commit()
    assert _lines(night, "mission.end") == []


async def test_mission_start_is_said_after_the_commit_with_who_started_it(js, night, monkeypatch):
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a, **k: None)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await missions.ensure(session, OWNER)
        mission = await missions.get(session, OWNER, missions.READ)
        entry = await missions.start(session, OWNER, mission, by="you")
        assert entry is not None
        assert _lines(night, "mission.start") == []
        await session.commit()
    (line,) = _lines(night, "mission.start")
    assert "mission=read_boards" in line and "by=you" in line and "outcome=running" in line


def test_skip_reason_lines_dedupe_to_one_per_change_plus_hourly(night):
    assert record.skip("read_boards", "outside_ticked_hours", now=0.0)
    assert not record.skip("read_boards", "outside_ticked_hours", now=300.0)
    assert not record.skip("read_boards", "outside_ticked_hours", now=3599.0)
    assert record.skip("read_boards", "search_paused", now=3600.0), "a changed reason is said at once"
    assert record.skip("read_boards", "search_paused", now=7200.0), "the same reason is said again after an hour"
    assert record.skip("read_mail", "search_paused", now=7201.0), "each mission has its own memory"
    assert len(_lines(night, "mission.skip")) == 4


async def test_the_schedule_pass_says_why_a_due_looking_mission_waits(js, night, monkeypatch):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await missions.ensure(session, OWNER)
        mission = await missions.get(session, OWNER, missions.READ)

        async def waits(*_a, **_k):
            return True

        monkeypatch.setattr(missions, "waits_for_its_hours", waits)
        await missions._tick(session, OWNER, mission, False, datetime.now(UTC))
        await missions._tick(session, OWNER, mission, False, datetime.now(UTC))
    (line,) = _lines(night, "mission.skip")
    assert "mission=read_boards" in line and "reason=outside_ticked_hours" in line


class _Engine:
    async def complete(self, session, instance_id, step, result=None, **kw):
        return None


class _Action:
    def __init__(self, result):
        self.result = result

    async def fn(self, session, instance, data):
        return self.result


class _Instance:
    id = uuid.uuid4()


async def test_a_read_step_line_carries_only_allow_listed_counts(js, night):
    result = {"employers": 3, "new": 5, "stopped": {"too senior": 4}, "secret_total": 99,
              "title": "Senior Widget Engineer at Initech " * 10}
    ok = await boards_night._do_step(_Engine(), uuid.uuid4(), "read", _Action(result), _Instance(), {})
    assert ok
    (line,) = _lines(night, "read.step")
    assert "step=read" in line and "employers=3" in line and "new=5" in line
    assert "secret_total" not in line and "Widget" not in line and "too senior" not in line
    assert "seconds=" in line


async def test_lines_never_carry_summary_text_or_posting_text(js, night):
    long_summary = "Read 3 boards: " + "Senior Widget Engineer at Initech. " * 40
    async with db.session_factory()() as session:
        entry = await _run(session)
        record.end(entry, "done", long_summary)
        await session.commit()
    said = [r.getMessage() for r in night.records if r.name.startswith(night_log.LOGGER)]
    assert said
    for text in said:
        assert "Widget" not in text and len(text) < 200


async def test_a_driver_that_raised_is_logged_with_its_run(night):
    async def boom():
        raise RuntimeError("the driver broke")

    task = asyncio.ensure_future(boom())
    await asyncio.gather(task, return_exceptions=True)
    run_id = uuid.uuid4()
    boards_night._driver_done(run_id, task)
    (line,) = _lines(night, "read.driver")
    assert f"run={str(run_id)[:8]}" in line and "RuntimeError" in line and "state=raised" in line
    ended = asyncio.ensure_future(asyncio.sleep(0))
    await ended
    boards_night._driver_done(run_id, ended)
    assert len(_lines(night, "read.driver")) == 1, "a driver that ended well says nothing"


def test_driver_missing_is_an_error_once_then_every_fifteen_minutes(night):
    run_id = uuid.uuid4()
    assert boards_night.note_driver_missing(run_id, now=0.0)
    assert not boards_night.note_driver_missing(run_id, now=300.0)
    assert not boards_night.note_driver_missing(run_id, now=899.0)
    assert boards_night.note_driver_missing(run_id, now=901.0)
    said = [r for r in night.records if r.getMessage().startswith("read.driver_missing")]
    assert len(said) == 2 and all(r.levelno == logging.ERROR for r in said)
    assert f"run={str(run_id)[:8]}" in said[0].getMessage()


async def test_recover_says_whether_a_cut_read_resumes_or_is_closed(js, night, monkeypatch):
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a, **k: None)
    monkeypatch.setattr(settings, "run_schedule", True)
    # a fixed moment inside the default ticked hours (1 to 7 AM, the owner's zone is UTC in tests): the real clock made
    # the fresh run's block end before `now` in the evening, so the test failed by the hour it ran
    now = datetime(2026, 12, 8, 3, 0, tzinfo=UTC)
    pin_clock(monkeypatch, now)
    async with db.session_factory()() as session:
        fresh = await _run(session, reading=True)
        fresh.started_at = now - timedelta(hours=1)
        await session.flush()
        await ReadBoards().recover(session, OWNER, now)
        await session.commit()
        fresh.outcome = "done"
        old = await _run(session, reading=True)
        old.started_at = now - timedelta(hours=400)
        await session.flush()
        await ReadBoards().recover(session, OWNER, now)
        await session.commit()
    lines = _lines(night, "read.recover")
    assert any("decision=resume" in line and str(fresh.id)[:8] in line for line in lines)
    assert any("decision=closed" in line and str(old.id)[:8] in line for line in lines)


async def test_a_busy_give_up_names_the_runs_state(night):
    async def always_busy():
        raise Busy()

    async def no_wait(_s):
        return None

    with pytest.raises(Busy):
        await busy.retrying("the read's step 'read'", always_busy, tries=2, wait=0, pause=no_wait,
                            run="abcd1234", state="the process is marked failed")
    (line,) = _lines(night, "busy.giveup")
    assert "run=abcd1234" in line and "state=" in line and "marked failed" in line and "n=2" in line
