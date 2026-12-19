"""A poll of the mailbox that finds nothing, or fails, costs one small run row and the schedule's stamp, and no process
(docs/PRD.md 14.3, 2.54.2): the mailbox is looked at in memory with no transaction held, the process and its rows are
written only when there is new job mail, and a poll that did not read all the mailbox is not a clean one. Made-up
mail, a fake mailbox, no network."""

import logging
from datetime import timedelta
from types import SimpleNamespace

import pytest
from process_engine.models import ProcHistory, ProcInstance
from sqlalchemy import func, select

from app import db
from app.errors import Busy
from app.jobsearch import process, stages
from app.jobsearch.mail import sync as mail_sync
from app.jobsearch.missions import core as missions
from app.jobsearch.missions import start_offset
from app.jobsearch.models import MailMessage, Mission, MissionRun
from app.jobsearch.work import hours as night
from app.mailmine import imap
from tests.jobsearch.made_up_sites_b import made_up_boards, made_up_mail  # noqa: F401 (used through pytestmark)
from tests.jobsearch.test_mail_sync import (  # noqa: F401  (mailbox is a fixture)
    GLOBEX,
    OWNER,
    TODAY,
    FakeInbox,
    _mission,  # pyright: ignore[reportPrivateUsage]
    _roles,  # pyright: ignore[reportPrivateUsage]
    mail,
    mailbox,
)
from tests.jobsearch.test_mail_sync_read_apart import _second_writer_gets_through  # pyright: ignore[reportPrivateUsage]

pytestmark = pytest.mark.usefixtures("made_up_mail")

CONFIRMATION = ("Thank you for applying", "Globex Careers <no-reply@globexcorp.example>",
                "We have received your application.")
UNREACHABLE = "Couldn't reach the inbox's server."
REFUSED = "The inbox didn't accept that login. Check the username and the app password in Settings > Access."


@pytest.fixture(autouse=True)
def _forgotten():
    mail_sync._failing.clear()  # pyright: ignore[reportPrivateUsage]
    mail_sync._partial_streak.clear()  # pyright: ignore[reportPrivateUsage]
    yield


async def _poll(monkeypatch) -> tuple:
    """One scheduled-style poll through the mission: its run row is written when it starts, then the poll runs."""
    monkeypatch.setattr(mail_sync, "start_in_background", lambda *a, **k: None)
    mission, _ = await _mission()
    async with db.session_factory()() as session:
        entry = await missions.start(session, OWNER, await session.get(Mission, mission.id), "manual")
        await session.commit()
        entry_id, since = entry.id, entry.started["since"]
    from datetime import date

    instance = await mail_sync.drive(OWNER, date.fromisoformat(since), entry_id)
    return instance, entry_id, mission.id


async def _count(model) -> int:
    async with db.session_factory()() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def _run(entry_id) -> MissionRun:
    async with db.session_factory()() as session:
        return await session.get(MissionRun, entry_id)


async def test_an_empty_poll_writes_its_run_and_the_stamp_and_no_process_or_step_rows(js, mailbox, monkeypatch):  # noqa: F811
    mailbox.messages = []
    instance, entry_id, mission_id = await _poll(monkeypatch)
    assert instance is None
    run = await _run(entry_id)
    assert run.outcome == "done" and run.summary == "No mail needed anything."
    async with db.session_factory()() as session:
        assert (await session.get(Mission, mission_id)).checked_at is not None
    assert await _count(ProcInstance) == 0 and await _count(ProcHistory) == 0 and await _count(MailMessage) == 0


async def test_a_failed_poll_writes_its_run_as_failed_with_its_sentence_and_no_process(
        js, mailbox, monkeypatch, caplog):  # noqa: F811
    def refused(login):
        raise imap.MailReadError(REFUSED)

    monkeypatch.setattr(mailbox.__class__, "__call__", lambda self, login: refused(login))
    with caplog.at_level(logging.WARNING):
        instance, entry_id, _ = await _poll(monkeypatch)
    assert instance is None
    run = await _run(entry_id)
    assert run.outcome == "failed" and run.summary == f"The mail couldn't be read: {REFUSED}"
    assert await _count(ProcInstance) == 0 and await _count(ProcHistory) == 0
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "mail poll failed: login refused" in said and "imap.example.test" not in said and "Settings" not in said
    assert OWNER in mail_sync._failing  # pyright: ignore[reportPrivateUsage]


async def test_a_busy_database_on_the_first_failures_write_is_swallowed_and_the_next_poll_writes_it(
        js, mailbox, monkeypatch):  # noqa: F811
    def refused(login):
        raise imap.MailReadError(REFUSED)

    monkeypatch.setattr(mailbox.__class__, "__call__", lambda self, login: refused(login))
    real_end = mail_sync.record.end
    seen: list[int] = []

    def busy_once(entry, outcome, summary, *a, **k):
        seen.append(1)
        if len(seen) == 1:
            raise Busy("the turn did not come")
        return real_end(entry, outcome, summary, *a, **k)

    monkeypatch.setattr(mail_sync.record, "end", busy_once)
    _, first, _ = await _poll(monkeypatch)  # does not raise
    assert (await _run(first)).outcome == "running"
    assert OWNER not in mail_sync._failing  # pyright: ignore[reportPrivateUsage]
    async with db.session_factory()() as session:  # the sweep of stuck runs closes the first, so a second may start
        (await session.get(MissionRun, first)).outcome = "failed"
        await session.commit()
    _, second, _ = await _poll(monkeypatch)
    run = await _run(second)
    assert run.outcome == "failed" and REFUSED in run.summary
    assert OWNER in mail_sync._failing  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize("fails", [False, True], ids=["empty", "failed"])
async def test_a_mission_whose_poll_found_nothing_or_failed_is_not_due_again_in_the_same_hour(
        js, mailbox, monkeypatch, fails):  # noqa: F811
    monkeypatch.setattr(start_offset, "draw", lambda: 0)
    if fails:
        def refused(login):
            raise imap.MailReadError(UNREACHABLE)  # a refusal pauses the mission (test_mail_refused_login.py)

        monkeypatch.setattr(mailbox.__class__, "__call__", lambda self, login: refused(login))
    mission, _ = await _mission()
    async with db.session_factory()() as session:
        row = await session.get(Mission, mission.id)
        row.state = "on"
        await session.commit()
    _, entry_id, _ = await _poll(monkeypatch)
    started = (await _run(entry_id)).started_at
    late = night.cell_start(started) + timedelta(minutes=50)
    async with db.session_factory()() as session:
        assert await missions.due(session, await session.get(Mission, mission.id), late) is False
        assert await missions.due(session, await session.get(Mission, mission.id), late + timedelta(hours=1)) is True


async def test_new_job_mail_is_written_with_its_process_together_before_the_first_step(
        js, mailbox, monkeypatch):  # noqa: F811
    await _roles((GLOBEX, "Product Lead", stages.READY_TO_LAUNCH))
    mailbox.messages = [mail(1, *CONFIRMATION)]
    steps: list[tuple[int, int]] = []

    async def first_step(engine, instance_id):
        steps.append((await _count(MailMessage), await _count(ProcInstance)))
        return "ended"

    monkeypatch.setattr(mail_sync, "_run_step", first_step)
    instance, *_ = await _poll(monkeypatch)
    assert instance is not None
    assert steps == [(1, 1)], "the rows and the process are there together, before the first step"
    async with db.session_factory()() as session:
        row = (await session.scalars(select(MailMessage))).one()
        assert row.state == "read" and (await session.get(ProcInstance, instance)).process_key == process.READ_MAIL


async def test_no_turn_is_held_while_the_mailbox_is_read_and_nothing_is_written_yet(js, mailbox, monkeypatch):  # noqa: F811
    mailbox.messages = [mail(2, *CONFIRMATION)]
    seen: list[tuple[bool, int, int]] = []
    real = FakeInbox.read_headers

    def read_headers(self, *a, **k):
        # called in the poll's worker thread: the loop is free, so ask it from here
        import asyncio

        async def look() -> tuple[bool, int, int]:
            return await _second_writer_gets_through(), await _count(MailMessage), await _count(ProcInstance)

        seen.append(asyncio.run_coroutine_threadsafe(look(), loop).result(30))
        return real(self, *a, **k)

    import asyncio

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(FakeInbox, "read_headers", read_headers)
    monkeypatch.setattr(mail_sync, "_run_step", lambda *a: _ended())
    await _poll(monkeypatch)
    assert seen == [(True, 0, 0)]


async def _ended() -> str:
    return "ended"


def _server(search: str, fetch: str, fetched: list[bytes] | None = None):
    class Conn:
        def login(self, user, password):
            return "OK", []

        def list(self):
            return "OK", []

        def select(self, name, readonly=False):
            return "OK", [b"0"]

        def uid(self, command, *args):
            if command == "SEARCH":
                return search, [b"1 2"]
            return fetch, fetched if fetched is not None else []

    return Conn()


def _inbox(monkeypatch, conn):
    monkeypatch.setattr(imap, "_SecureIMAP", lambda *args, **kwargs: conn)
    return imap.Inbox(SimpleNamespace(host="imap.example.test", port=993, username="me", password="secret"))


def test_a_header_fetch_the_server_refuses_makes_the_read_partial_and_is_counted(monkeypatch):
    inbox = _inbox(monkeypatch, _server("OK", "NO"))
    inbox.read_headers(TODAY, lambda raw, ref: None, stems=("interview",))
    assert (inbox.matched, inbox.headers, inbox.skipped, inbox.partial) == (2, 0, 1, True)


def test_a_search_that_matched_and_a_fetch_that_brought_no_header_is_not_a_clean_read(monkeypatch):
    inbox = _inbox(monkeypatch, _server("OK", "OK", []))
    inbox.read_headers(TODAY, lambda raw, ref: None, stems=("interview",))
    assert (inbox.matched, inbox.headers, inbox.skipped, inbox.partial) == (2, 0, 0, True)


def test_a_read_that_matched_nothing_and_skipped_nothing_is_clean(monkeypatch):
    conn = _server("OK", "OK")
    conn.uid = lambda command, *args: ("OK", [b""])  # pyright: ignore[reportAttributeAccessIssue]
    inbox = _inbox(monkeypatch, conn)
    inbox.read_headers(TODAY, lambda raw, ref: None, stems=("interview",))
    assert (inbox.matched, inbox.skipped, inbox.partial) == (0, 0, False)


async def test_an_empty_poll_that_was_not_clean_is_done_with_the_reach_back_and_no_process(js, mailbox, monkeypatch):  # noqa: F811
    mailbox.messages = []
    monkeypatch.setattr(mail_sync.imap.Inbox, "partial", property(lambda self: True), raising=False)
    real = mail_sync.read_new

    def partial_read(*a, **k):
        found = real(*a, **k)
        found.skipped = 1
        return found

    monkeypatch.setattr(mail_sync, "read_new", partial_read)
    instance, entry_id, _ = await _poll(monkeypatch)
    run = await _run(entry_id)
    assert instance is None and run.outcome == "done" and run.summary == mail_sync.PARTIAL_NOTE
    assert run.started["retry_from"] == run.started["since"]
    assert await _count(ProcInstance) == 0


def _refusing(monkeypatch, mailbox, refuse: list[bool] | None = None) -> None:  # noqa: F811
    """The mailbox refuses the login while `refuse[0]` is true (always, when no switch is given)."""
    switch = refuse if refuse is not None else [True]

    def opened(self, login):
        if switch[0]:
            raise imap.MailReadError(REFUSED)
        self.opened += 1
        return self

    monkeypatch.setattr(mailbox.__class__, "__call__", opened)


async def _close(entry_id) -> None:
    """What the sweep of stuck runs does, so that the next poll may start its own run."""
    async with db.session_factory()() as session:
        (await session.get(MissionRun, entry_id)).outcome = "done"
        await session.commit()


async def test_a_second_failure_in_a_row_ends_its_run_as_failed_with_its_sentence(js, mailbox, monkeypatch):  # noqa: F811
    _refusing(monkeypatch, mailbox)
    _, first, _ = await _poll(monkeypatch)
    assert (await _run(first)).outcome == "failed"
    await _close(first)
    _, second, _ = await _poll(monkeypatch)
    run = await _run(second)
    assert run.outcome == "failed" and REFUSED not in (run.summary or "") and run.summary == mail_sync.STILL_FAILING


async def test_a_poll_that_got_through_makes_the_next_failure_a_first_failure_again(js, mailbox, monkeypatch):  # noqa: F811
    refuse = [True]
    _refusing(monkeypatch, mailbox, refuse)
    mailbox.messages = []
    _, first, _ = await _poll(monkeypatch)
    assert OWNER in mail_sync._failing  # pyright: ignore[reportPrivateUsage]
    await _close(first)
    refuse[0] = False
    _, clean, _ = await _poll(monkeypatch)
    assert (await _run(clean)).outcome == "done" and OWNER not in mail_sync._failing  # pyright: ignore[reportPrivateUsage]
    await _close(clean)
    refuse[0] = True
    _, again, _ = await _poll(monkeypatch)
    run = await _run(again)
    assert run.outcome == "failed" and REFUSED in run.summary


async def test_a_process_begun_without_since_or_the_poll_looks_back_the_owners_days(js, mailbox):  # noqa: F811
    from tests.jobsearch.test_mail_sync import _set_days  # pyright: ignore[reportPrivateUsage]

    await _set_days(9)
    mailbox.messages = []
    async with db.session_factory()() as session:
        await mail_sync.action_read(session, None, {"owner": OWNER})
        await session.commit()
    assert mailbox.since == mail_sync.owner_today() - timedelta(days=9)


async def _left_row(state: str = "classed"):
    """A row a read left behind: classed, with no outcome (the read's process stopped before it was acted on)."""
    import uuid
    from datetime import date as _date

    async with db.session_factory()() as session:
        row = MailMessage(owner=OWNER, message_key=str(uuid.uuid4()), sender="Globex", sender_key="globexcorp.example",
                          subject="Newsletter", day=_date(2026, 11, 4), state=state, kind="other", line="A newsletter.",
                          decided_by="rules")
        session.add(row)
        await session.commit()
        return row.id


async def _state_of(row_id) -> tuple:
    async with db.session_factory()() as session:
        row = await session.get(MailMessage, row_id)
        return row.state, row.outcome


async def test_a_classed_row_left_by_a_failed_read_is_acted_on_by_a_poll_that_finds_no_new_mail(
        js, mailbox, monkeypatch):  # noqa: F811
    mailbox.messages = []
    row_id = await _left_row()
    instance, _, _ = await _poll(monkeypatch)
    assert instance is not None
    state, outcome = await _state_of(row_id)
    assert state == "acted" and outcome is not None


async def test_rows_left_by_an_act_step_that_raised_are_acted_on_by_the_next_empty_poll(js, mailbox, monkeypatch):  # noqa: F811
    mailbox.messages = []
    row_id = await _left_row()
    real = mail_sync.act_rows
    calls: list[int] = []

    async def raises_once(session, owner):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("the act step broke")
        return await real(session, owner)

    monkeypatch.setattr(mail_sync, "act_rows", raises_once)
    with pytest.raises(RuntimeError):
        await _poll(monkeypatch)
    assert (await _state_of(row_id))[0] == "classed"
    await _poll(monkeypatch)
    assert (await _state_of(row_id))[0] == "acted"
