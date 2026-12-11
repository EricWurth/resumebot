"""A scheduled mail run ends when its block ends, and one a restart cut short is ended at the start (docs/PRD.md 14.10;
found 2026-12-05: a run begun at 17:10 stayed open 15 h across two restarts, held every mail read and the nightly
backup). What the reader had not answered is read again by the next run (`retry_from`). Made-up mail only."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.mail import sync as mail_sync
from app.jobsearch.missions import core as missions
from app.jobsearch.missions.kinds import read_mail
from app.jobsearch.models import MailMessage, Mission, MissionRun
from app.jobsearch.profile.schema import WEEKDAYS
from app.settings import settings
from tests.jobsearch.made_up_sites_b import made_up_boards, made_up_mail  # noqa: F401  (used through pytestmark)
from tests.jobsearch.test_mail_sync import (  # noqa: F401  (mailbox is a fixture)
    GLOBEX,
    TODAY,
    UNCLEAR,
    _reader_says,
    _roles,
    _rows,
    mail,
    mailbox,
)
from tests.support import OWNER, save_settings

pytestmark = pytest.mark.usefixtures("made_up_mail")


@pytest.fixture
def closes(monkeypatch):
    """The background close the run asks for is noted, not started: the test runs it (`mail_sync._close`)."""
    asked: list = []
    monkeypatch.setattr(mail_sync, "start_close_in_background", lambda entry_id, owner: asked.append(entry_id))
    return asked


async def _cut_run(mailbox, age: timedelta = timedelta(hours=1), began: datetime | None = None):  # noqa: F811
    """A scheduled run whose reader holds one unanswered message from two days back (begun `age` ago, or at `began`)."""
    await _roles((GLOBEX, "Product Lead", stages.APPLIED))
    mailbox.messages = [
        mail(40, "Following up", "Pat <pat@globexcorp.example>", UNCLEAR, day=TODAY - timedelta(days=2))
    ]
    async with db.session_factory()() as session:
        await missions.ensure(session, OWNER)
        mission = (await session.scalars(select(Mission).where(Mission.key == missions.READ_MAIL))).one()
        run = MissionRun(
            owner=OWNER,
            mission_id=mission.id,
            started_by="schedule",
            outcome="running",
            started={"mail": True, "read_day": TODAY.isoformat()},
            summary="",
            started_at=began or datetime.now(UTC) - age,
        )
        session.add(run)
        await session.commit()
        run_id = run.id
    instance_id = await mail_sync.drive(OWNER, TODAY - timedelta(days=3), run_id)
    async with db.session_factory()() as session:
        run = await session.get(MissionRun, run_id)
        run.started = {**run.started, "instance": str(instance_id)}
        await session.commit()
    return run_id


async def _next_since(run_id):
    async with db.session_factory()() as session:
        run = await session.get(MissionRun, run_id)
        return await mail_sync.window_start(session, OWNER, run.mission_id, TODAY)


async def test_a_run_whose_block_ended_ends_and_the_next_read_reaches_back_to_the_unread_day(js, mailbox, closes):  # noqa: F811
    run_id = await _cut_run(mailbox)
    async with db.session_factory()() as session:
        run = await session.get(MissionRun, run_id)
        assert await read_mail.KIND.stop(session, run, "finish") is True
        await session.commit()
    assert closes == [run_id]
    await mail_sync._close(run_id, OWNER)  # pyright: ignore[reportPrivateUsage]
    async with db.session_factory()() as session:
        run = await session.get(MissionRun, run_id)
        assert run.outcome == "done" and run.started["retry_from"] == (TODAY - timedelta(days=2)).isoformat()
    assert await _next_since(run_id) <= TODAY - timedelta(days=2)
    assert [r for r in await _rows() if r.state == "waiting"] == []


async def test_a_run_left_running_by_a_restart_is_ended_at_the_start_and_skips_no_mail(js, mailbox, closes):  # noqa: F811
    run_id = await _cut_run(mailbox, age=timedelta(hours=15))
    async with db.session_factory()() as session:
        assert await read_mail.KIND.recover(session, OWNER, datetime.now(UTC)) == 1
        await session.commit()
    assert closes == [run_id]
    await mail_sync._close(run_id, OWNER)  # pyright: ignore[reportPrivateUsage]
    async with db.session_factory()() as session:
        run = await session.get(MissionRun, run_id)
        assert run.outcome == "done"
    assert await _next_since(run_id) <= TODAY - timedelta(days=2)


async def test_a_run_with_an_answer_in_flight_is_not_cut_before_it_lands(js, mailbox, closes):  # noqa: F811
    run_id = await _cut_run(mailbox)
    async with db.session_factory()() as session:
        (row,) = (await session.scalars(select(MailMessage))).all()
        row.claimed_at = datetime.now(UTC) - timedelta(minutes=2)  # a session holds the batch
        await session.commit()
    async with db.session_factory()() as session:
        run = await session.get(MissionRun, run_id)
        assert await read_mail.KIND.stop(session, run, "finish") is True
        await session.commit()
        assert not run.started.get("gave_up") and run.outcome == "running"
    assert closes == []
    await _reader_says("ambiguous")  # the answer lands: the process goes on by itself
    async with db.session_factory()() as session:
        run = await session.get(MissionRun, run_id)
        await missions.refresh(session, run)
        assert run.outcome == "done" and not run.started.get("gave_up")


async def test_an_answer_that_never_lands_is_given_up_after_the_grace(js, mailbox, closes):  # noqa: F811
    run_id = await _cut_run(mailbox)
    async with db.session_factory()() as session:
        (row,) = (await session.scalars(select(MailMessage))).all()
        row.claimed_at = datetime.now(UTC) - timedelta(minutes=2)
        run = await session.get(MissionRun, run_id)
        run.started = {
            **run.started,
            "stop_asked": (datetime.now(UTC) - mail_sync.ANSWER_GRACE - timedelta(minutes=1)).isoformat(),
        }
        await session.commit()
    async with db.session_factory()() as session:
        run = await session.get(MissionRun, run_id)
        await read_mail.KIND.stop(session, run, "finish")
        await session.commit()
        assert run.started["gave_up"] and run.started["retry_from"] == (TODAY - timedelta(days=2)).isoformat()
    assert closes == [run_id]


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    """An instant that is this local time on a day counted from the Saturday at least a week from today (as in
    `test_search_days.py`), so it is always after the moment the fixtures are made."""
    zone = ZoneInfo("America/New_York")
    today = datetime.now(zone).date()
    saturday = today + timedelta(days=7 + (5 - today.weekday()) % 7)
    return datetime.combine(saturday + timedelta(days=day), time(hour, minute), zone).astimezone(UTC)


async def test_the_schedule_pass_ends_a_run_past_its_block_and_the_next_ticked_hour_starts_a_read(
        js, mailbox, closes, monkeypatch):  # noqa: F811
    """Review point of 2.54.3: the path the schedule takes (`core.advance` calls the kind's `stop` when a scheduled
    run's block is over), not the kind's methods alone. Before the fix the run stayed open and no new read started."""
    monkeypatch.setattr(settings, "timezone", "America/New_York")
    started: list = []
    monkeypatch.setattr(mail_sync, "start_in_background", lambda *a, **k: started.append(a))
    run_id = await _cut_run(mailbox, began=_at(0, 2, 10))  # begun in the 2 AM block, waiting at the reader's step
    await save_settings(OWNER, run_hours={"read_mail": {d: [2, 5] for d in WEEKDAYS}})  # blocks at 2 AM and 5 AM
    original_due = missions.due

    async def due_for_mail_only(session, mission, now=None):
        return mission.key == missions.READ_MAIL and await original_due(session, mission, now)

    monkeypatch.setattr(missions, "due", due_for_mail_only)
    async with db.session_factory()() as session:
        mission = (await session.scalars(select(Mission).where(Mission.key == missions.READ_MAIL))).one()
        mission.state = "on"
        await session.commit()
    async with db.session_factory()() as session:  # still inside the block: the run goes on
        await missions.schedule_pass(session, OWNER, now=_at(0, 2, 40))
        await session.commit()
        assert (await session.get(MissionRun, run_id)).outcome == "running" and closes == []
    async with db.session_factory()() as session:  # the block is over: the pass ends the run
        await missions.schedule_pass(session, OWNER, now=_at(0, 3, 5))
        await session.commit()
    assert closes == [run_id]
    await mail_sync._close(run_id, OWNER)  # pyright: ignore[reportPrivateUsage]
    async with db.session_factory()() as session:
        run = await session.get(MissionRun, run_id)
        assert run.outcome != "running" and run.started["retry_from"] == (TODAY - timedelta(days=2)).isoformat()
    assert [r for r in await _rows() if r.state == "waiting"] == []
    assert started == []  # nothing starts in the 3 AM hour: it is not ticked
    async with db.session_factory()() as session:  # the next ticked hour: a new read starts
        await missions.schedule_pass(session, OWNER, now=_at(0, 5, 59))
        await session.commit()
        runs = (await session.scalars(select(MissionRun).join(Mission, Mission.id == MissionRun.mission_id).where(
            Mission.key == missions.READ_MAIL, MissionRun.id != run_id))).all()
    assert [r.outcome for r in runs] == ["running"] and runs[0].started_by == "schedule" and len(started) == 1
    assert datetime.fromisoformat(runs[0].started["since"]).date() <= TODAY - timedelta(days=2)
