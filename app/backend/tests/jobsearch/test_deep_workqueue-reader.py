"""Three defects of the browser queue's deep review (lane L9): a raising scorecard must not hold back the minute's
starts, a failing `_finish` must not reset the recovery count, and a session scan's `open_these` follows the title and
place screens and the employer screen on whole texts only. Everything is made up."""

from datetime import UTC, datetime

import pytest

from app import db
from app.jobsearch.browser import reader as br
from app.jobsearch.work import queue
from app.jobsearch.work.queue import handlers, loop
from app.jobsearch.work.queue import topics as queue_topics
from tests.builders import browser_card, browser_world, scan_hand_in
from tests.jobsearch.example_world import example_world  # noqa: F401
from tests.jobsearch.work_queue.test_consumer import FIRST, Spy, dispatcher, post, table
from tests.jobsearch.work_queue.test_ticks import parts, ticks_only  # noqa: F401
from tests.support import OWNER, POSTING_WORDS

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "example_world")
NOW = datetime(2026, 10, 9, 22, 0, tzinfo=UTC)


async def test_a_raising_scorecard_still_lets_the_backup_and_the_other_starts_run(js, parts, monkeypatch):  # noqa: F811
    started: list[str] = []

    async def probe(owner, tally=None):
        return []

    async def boom(owner, now):
        raise RuntimeError("scorecard broke")

    def start(name):
        async def run(owner, now):
            started.append(name)

        return run

    monkeypatch.setattr(handlers, "probe", probe)
    monkeypatch.setattr(handlers.scorecard, "note_if_due", boom)
    for name, module in (("backup", handlers.night_backup), ("pre_night", handlers.pre_night),
                         ("old_bodies", handlers.old_bodies)):
        monkeypatch.setattr(module, "start_if_due", start(name))
    d = ticks_only()
    async with db.session_factory()() as session:
        queue.post(session, OWNER, queue_topics.TICK_MINUTE, cause="test")
        await session.commit()
    assert await d.pass_once() == 1
    assert started == ["backup", "pre_night", "old_bodies"]


async def test_a_failing_finish_keeps_the_failure_count_instead_of_resetting_it(js, monkeypatch):
    spy = Spy()
    d = dispatcher(table((FIRST, spy)))
    d.failing[FIRST] = 1
    recovered: list[int] = []
    monkeypatch.setattr(loop.heartbeat, "handler_recovered", lambda topic, n: recovered.append(n))

    async def broken(session, ids):
        raise RuntimeError("the delete failed")

    monkeypatch.setattr(loop.service, "done", broken)
    await post(FIRST)
    assert await d.pass_once() == 1
    assert d.failing[FIRST] == 2, "the count went on from 1, not from a reset 0"
    assert recovered == [], "no recovery was told for a run whose finish failed"


async def test_title_failing_rows_are_not_in_open_these(js, monkeypatch):
    await browser_world()
    monkeypatch.setattr(br.title_screen, "for_criteria", lambda criteria: br.title_screen.meaningful(["Programs"]))
    cards = [browser_card(1), browser_card(2, title="Pastry Chef")]
    reply = await scan_hand_in(cards, now=NOW)
    assert reply["new"] == 2
    assert len(reply["open_these"]) == 1 and "1002" not in reply["open_these"][0]


async def test_place_failing_rows_are_not_in_open_these(js, monkeypatch):
    await browser_world()

    class Never:
        def fails(self, location, work_mode=None):
            return location == "Nowhere, XX"

    monkeypatch.setattr(br.PlaceScreen, "of", classmethod(lambda cls, profile: Never()))
    reply = await scan_hand_in([browser_card(1), browser_card(2, location="Nowhere, XX")], now=NOW)
    assert len(reply["open_these"]) == 1 and "1002" not in reply["open_these"][0]


async def test_a_batch_of_cut_off_texts_still_gets_the_employer_screen(js, monkeypatch):
    await browser_world()
    asked: list[int] = []

    async def read_employers(session, owner, now=None):
        asked.append(1)
        return None

    monkeypatch.setattr(br.employer_screen, "read_employers", read_employers)
    cut = POSTING_WORDS + "\n\n[... rest of the description omitted ...]"
    await scan_hand_in([browser_card(1, description=cut)], now=NOW)
    assert asked == [1]
