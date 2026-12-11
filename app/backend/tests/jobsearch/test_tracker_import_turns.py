"""The tracker import takes the writer's turn to write, in short turns, and never to read (the owner's rule: reading
must not lock everything). The workbooks are made here, in memory; the roles are made up."""

import io

import pytest
from sqlalchemy import func, select

from app import db
from app.jobsearch.imports import bring_in, tracker
from app.jobsearch.models import Opportunity
from tests.support import OWNER, tracker_row, tracker_workbook


def _rows(n: int, first: int = 0) -> list[dict]:
    return [tracker_row(f"Company {i}", f"Programs Lead {i}", status="second_impression")
            for i in range(first, first + n)]


async def _count() -> int:
    async with db.read_session_factory()() as reader:
        return await reader.scalar(select(func.count()).select_from(Opportunity)) or 0


class Turns:
    """The writer's turns asked for while it is watching."""

    def __init__(self) -> None:
        self.asked: list[float] = []

    def __enter__(self) -> "Turns":
        db.turn_watchers.append(self.asked.append)
        return self

    def __exit__(self, *_exc) -> None:
        db.turn_watchers.remove(self.asked.append)


async def _stored(rows: list[dict]) -> None:
    async with db.session_factory()() as session:
        await tracker.import_tracker(session, OWNER, tracker_workbook(rows))
        await session.commit()


async def test_a_dry_run_import_takes_no_writers_turn_and_keeps_nothing(js):
    await _stored(_rows(3))
    async with db.session_factory()() as session:
        with Turns() as turns:
            brought = await bring_in.tracker_file(session, OWNER, tracker_workbook(_rows(5)), dry_run=True)
    assert turns.asked == [], "a dry run reads on a reader and writes nothing"
    assert (brought.counts["rows"], brought.counts["added"], brought.counts["already_there"]) == (5, 2, 3)
    assert brought.would_research == 5, "the three it has and the two it would add"
    assert await _count() == 3


async def test_a_real_import_reads_on_a_reader_and_writes_in_batches_each_its_own_turn(js, monkeypatch):
    monkeypatch.setattr(tracker, "BATCH", 2)
    seen: list[bool] = []
    real = tracker.plan_import

    async def watching(session, *args, **kwargs):
        seen.append(db.is_reader(session))
        return await real(session, *args, **kwargs)

    monkeypatch.setattr(tracker, "plan_import", watching)
    async with db.session_factory()() as session:
        with Turns() as turns:
            counts = await tracker.import_tracker(session, OWNER, tracker_workbook(_rows(5)))
            await session.commit()
    assert seen == [True], "the roles and their history are read on a reader"
    assert len(turns.asked) >= 3, f"five roles in batches of two are three turns, not one: {len(turns.asked)}"
    assert counts["added"] == 5 and await _count() == 5


async def test_a_real_import_settles_the_employers_and_starts_the_catch_up_in_turns_of_their_own(js, monkeypatch):
    from app.jobsearch.employers import core as employers
    from app.jobsearch.missions import catch_up

    during: dict[str, int] = {}
    async with db.session_factory()() as session:
        mark = [0]

        def count(_waited: float) -> None:
            mark[0] += 1

        db.turn_watchers.append(count)
        try:
            for module, name in ((employers, "settle"), (catch_up, "start")):
                real = getattr(module, name)

                async def wrapped(s, *a, _real=real, _name=name, **k):
                    assert not s.in_transaction(), f"{_name} begins in a turn of its own"
                    during[_name] = mark[0]
                    return await _real(s, *a, **k)

                monkeypatch.setattr(module, name, wrapped)
            brought = await bring_in.tracker_file(session, OWNER, tracker_workbook(_rows(3)))
            await session.commit()
        finally:
            db.turn_watchers.remove(count)
    assert set(during) == {"settle", "start"} and brought.counts["added"] == 3


async def test_a_role_the_app_worked_on_while_the_file_was_read_is_left_as_the_app_has_it(js, monkeypatch):
    await _stored([tracker_row("Northwind", "Programs Lead", status="second_impression", fit=2)])
    real = tracker.plan_import

    async def then_researched(session, *args, **kwargs):
        plan = await real(session, *args, **kwargs)
        async with db.session_factory()() as other:  # the analyst gets to the role after the plan is made
            role = (await other.scalars(select(Opportunity))).one()
            role.analysis_state = "done"
            await other.commit()
        return plan

    monkeypatch.setattr(tracker, "plan_import", then_researched)
    changed = tracker_row("Northwind", "Programs Lead", status="second_impression", fit=5)
    async with db.session_factory()() as session:
        counts = await tracker.import_tracker(session, OWNER, tracker_workbook([changed]))
        await session.commit()
    assert (counts["updated"], counts["left_as_in_app"]) == (0, 1)
    async with db.read_session_factory()() as reader:
        assert (await reader.scalars(select(Opportunity))).one().fit != 5


async def test_an_import_that_fails_between_batches_is_finished_by_running_the_same_file_again(js, monkeypatch):
    from app.jobsearch.postings import role_postings

    monkeypatch.setattr(tracker, "BATCH", 2)
    real = role_postings.log_imported
    calls = [0]

    async def fails_second(session, chunk):
        calls[0] += 1
        if calls[0] == 2:
            raise RuntimeError("made-up failure in the second batch")
        return await real(session, chunk)

    monkeypatch.setattr(role_postings, "log_imported", fails_second)
    book = tracker_workbook(_rows(5)).getvalue()
    async with db.session_factory()() as session:
        with pytest.raises(RuntimeError):
            await tracker.import_tracker(session, OWNER, io.BytesIO(book))
    assert await _count() == 2, "the first batch stands, the failed one left nothing"

    monkeypatch.setattr(role_postings, "log_imported", real)
    async with db.session_factory()() as session:
        counts = await tracker.import_tracker(session, OWNER, io.BytesIO(book))
        await session.commit()
    assert (counts["added"], counts["already_there"]) == (3, 2)
    assert await _count() == 5
    async with db.read_session_factory()() as reader:
        keys = (await reader.scalars(select(Opportunity.match_key))).all()
    assert len(set(keys)) == 5
