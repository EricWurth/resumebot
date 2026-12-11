"""The followed board's search goes first in the night's read (2.40.0, diagnosis F4): it is the read's first step after
the stops and scores are kept current, so a slow or stalled read of the boards cannot keep it from running, and the
browser queue's items for that board wait until the step has run or been refused, so the queue's first request of the
night is not the one that draws the night's refusal. Every site here is made up (`.test`)."""

import asyncio
import types
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from process_engine.models import ProcInstance
from sqlalchemy import select

from app import db
from app.jobsearch import process
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import takeable
from app.jobsearch.browser.takeable import Taker
from app.jobsearch.missions import boards_night
from app.jobsearch.models import BrowserItem
from app.jobsearch.work import hours as night
from app.sites import registry
from app.sites.registry import Registry
from app.sites.schema import Runbook
from tests.support import DEFAULT_OWNER as OWNER

BOARD = "firstboard.test"
DAY = datetime(2026, 11, 28, 1, 3, tzinfo=UTC)


@pytest.fixture
def board(monkeypatch):
    docs = [{"schema": 1, "key": "first", "name": "First", "kind": "board", "hosts": [BOARD], "pace_seconds": 30.0,
             "stop": "until_next_off_hours", "follow_to_employer": True}]
    with registry.replaced(Registry([Runbook.model_validate(d) for d in docs], restricted_present=True,
                                    terms=())) as reg:
        reader = types.SimpleNamespace(reader_now=lambda: None, own_browser=lambda: True)
        monkeypatch.setattr(registry, "board_reader", lambda kind: reader)
        monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None: True)
        yield reg


def _item() -> BrowserItem:
    return BrowserItem(
        id=uuid.uuid5(uuid.NAMESPACE_URL, "page"), owner=OWNER, kind=bp.LISTING, target="page",
        link=f"https://www.{BOARD}/j/1", domain=BOARD, state="waiting", tries=0, next_at=DAY, priority=bp.BACKLOG,
        order_at=DAY, code_at=None, code_only=False, created_at=DAY)


async def _offered(at: datetime = DAY) -> list[str]:
    async with db.session_factory()() as session:
        return [row.target for row, _ in await takeable.ask(session, Taker.code(OWNER), at)]


async def _read_begins(created: datetime = DAY) -> uuid.UUID:
    async with db.session_factory()() as session:
        instance = await process.stepped_engine().start(
            session, process.READ_BOARDS, {"owner": OWNER, "details_per_night": 0},
            subject=boards_night._subject(OWNER))
        instance.created_at = created
        await session.commit()
        return instance.id


async def _feed_answers(instance_id: uuid.UUID, answer: dict) -> None:
    async with db.session_factory()() as session:
        instance = await session.get(ProcInstance, instance_id)
        instance.data = {**(instance.data or {}), "board_feed": answer}
        await session.commit()


async def test_the_boards_items_wait_while_the_night_read_has_not_run_the_search_step(js, board, monkeypatch):
    async with db.session_factory()() as session:
        session.add(_item())
        await session.commit()
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    assert await _offered() == ["page"], "no read of the night has begun: the item goes as before"
    instance_id = await _read_begins()
    assert await _offered() == [], "the read began and its search step has not answered: the queue waits for it"
    await _feed_answers(instance_id, {"requests": 0, "stopped": "the board is stopped: a refusal"})
    assert await _offered() == ["page"], "the step answered, a refusal included: the queue goes on"


async def test_the_hold_ends_when_the_read_died_before_its_search_step(js, board, monkeypatch):
    async with db.session_factory()() as session:
        session.add(_item())
        await session.commit()
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    await _read_begins(DAY - takeable.FEED_DUE_WITHIN - timedelta(minutes=1))
    assert await _offered() == ["page"], "a read that never reached the step must not hold the board's items for good"


async def test_the_backlog_count_leaves_out_what_waits_for_the_search_step(js, board, monkeypatch):
    async with db.session_factory()() as session:
        session.add(_item())
        await session.commit()
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    await _read_begins()
    async with db.session_factory()() as session:
        held = await takeable.backlog(session, OWNER, bp.WORKER, DAY)
    assert held.count == 0, "held for the step, not for a worker: the stall line does not count it"


async def test_the_search_step_runs_first_so_a_slow_read_of_the_boards_past_the_nights_end_cannot_keep_it(
        js, monkeypatch):
    """Old order: links, boards, then the search: a read of the boards that overran 07:00 never reached it. New: the
    search step has answered before the links or the boards are touched."""
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 26, 7, 9, tzinfo=UTC)

    steps: list[str] = []
    cut_here = asyncio.Event()
    original = boards_night._do_step

    async def spy(engine, instance_id, step, action, instance, data):
        steps.append(step)
        if step == "Read_boards":
            cut_here.set()
            await asyncio.sleep(3600)  # the slow step: the read is cut here as soon as it is reached
        return await original(engine, instance_id, step, action, instance, data)

    monkeypatch.setattr(boards_night, "datetime", Frozen)
    monkeypatch.setattr(boards_night, "_do_step", spy)
    read = asyncio.create_task(
        boards_night.read_boards(OWNER, details_per_night=0, began=datetime(2026, 11, 26, 1, 4, tzinfo=UTC)))
    await asyncio.wait_for(cut_here.wait(), 30)  # a ceiling only: the cut comes the moment the slow step starts
    read.cancel()
    with pytest.raises(asyncio.CancelledError):
        await read
    assert steps[:3] == ["Keep_current", "Read_board_feed", "Read_boards"], "no wait for the links' looks"
    async with db.session_factory()() as session:
        [instance] = (await session.scalars(select(ProcInstance).where(
            ProcInstance.process_key == process.READ_BOARDS))).all()
    assert "board_feed" in (instance.data or {}), "the search step had answered when the boards were cut"
