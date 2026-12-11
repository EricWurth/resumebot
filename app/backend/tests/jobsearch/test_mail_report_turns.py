"""The mail's steps and the reader's report take short turns (night 2026-12-03: the schedule pass held the write turn
29.5 s and `jobs.mail_report` 32.7 s). What was held: the step's own look at the process, the match step's reads of
every role, and `jobs.mail_report` carrying every message out in the one transaction of the tool call. Now the looks
and the reads are made on a reader, and each message is carried out in a turn of its own. Counted in statements and
in who can write meanwhile, never in seconds. Made-up mail and roles."""

import asyncio

import pytest
from process_engine.models import COMPLETED, WAITING, ProcInstance
from sqlalchemy import select, update

from app import db
from app.jobsearch import process, stages
from app.jobsearch.mail import act as mail_act
from app.jobsearch.mail import haiku as mail_haiku
from app.jobsearch.mail import login as mail_login
from app.jobsearch.mail import match as mail_match
from app.jobsearch.mail import reader as go_mail
from app.jobsearch.mail import sync as mail_sync
from app.jobsearch.models import Employer, MailMessage, Opportunity
from tests.jobsearch.made_up_sites_b import made_up_boards, made_up_mail  # noqa: F401 (used through pytestmark)
from tests.jobsearch.test_mail_sync import (
    PASSWORD,
    TODAY,
    FakeInbox,
    _read,
    _reader_says,
    _roles,
    _rows,
    mail,
)
from tests.support import OWNER

pytestmark = pytest.mark.usefixtures("made_up_mail")


@pytest.fixture
def mailbox(monkeypatch):
    box = FakeInbox([])

    async def found(session, owner):
        return go_mail.Login("imap.example.test", 993, "me@mail.example", PASSWORD)

    monkeypatch.setattr(mail_login, "find", found)
    monkeypatch.setattr(go_mail, "open_inbox", box)
    return box


SENDER = "Globex Careers <no-reply@globexcorp.example>"
MESSAGES = 6


async def _six_waiting(mailbox) -> list:
    """Six roles at one employer and a mail about each, left waiting for the reader."""
    ids = await _roles(*[("Globex Corporation", f"Analyst {i}", stages.READY_TO_LAUNCH) for i in range(MESSAGES)])
    mailbox.messages = [
        mail(i, "Thank you for applying", SENDER, f"We have received your application for Analyst {i}.")
        for i in range(MESSAGES)
    ]
    instance = await _read()
    assert instance is not None and instance.status == WAITING
    return ids


async def _second_writer_gets_through() -> bool:
    """Whether another task's writer is let in now (it waits 0.3 s for the turn; a task of its own, so that the test
    itself is no second writer inside a writer)."""
    return await asyncio.create_task(_other_writer())


async def _other_writer() -> bool:
    async with db.session_factory()() as other:
        try:
            await asyncio.wait_for(
                other.execute(update(Opportunity).where(Opportunity.slug == "no-such").values(slug="no-such")), 0.3
            )
            return True
        except TimeoutError:
            return False
        finally:
            await other.rollback()


async def test_the_reports_messages_are_each_carried_out_in_a_turn_of_their_own(js, mailbox, transactions):
    ids = await _six_waiting(mailbox)
    transactions.clear()
    reply = await _reader_says("confirmation")
    assert reply["finished"] is True
    acting = [t for t in transactions.ended if any("UPDATE js_mail_messages SET state=?, outcome=?" in s for s in t)]
    assert [sum("UPDATE js_mail_messages SET state=?, outcome=?" in s for s in t) for t in acting] == [1] * MESSAGES, (
        "one message is carried out in one turn, not the whole day's in one"
    )
    for role_id in ids:
        async with db.session_factory()() as session:
            role = await session.get(Opportunity, role_id)
            assert role is not None and role.status == stages.APPLIED


async def test_a_refused_answer_leaves_its_message_waiting_and_starts_nothing(js, mailbox):
    await _six_waiting(mailbox)
    async with db.session_factory()() as session:
        waiting = (await session.scalars(select(MailMessage).where(MailMessage.state == "waiting"))).all()
        answers = [
            {"id": str(waiting[0].id), "kind": "confirmation", "why": waiting[0].opening or waiting[0].subject},
            {"id": str(waiting[1].id), "kind": "not-a-kind", "why": "anything at all here"},
            {"id": str(waiting[1].id), "kind": "confirmation", "why": "not from the message at all, no"},
        ]
        reply = await mail_haiku.submit(session, OWNER, {"answers": answers})
        await session.commit()
    assert reply["taken"] == 1 and len(reply["refused"]) == 2
    assert reply["more"] is True and reply["finished"] is False
    states = sorted(r.state for r in await _rows())
    assert states == ["classed"] + ["waiting"] * (MESSAGES - 1)


async def test_the_act_step_leaves_the_turn_free_between_messages(js, mailbox, monkeypatch):
    """The schedule's way (`_run_step`): the reader's step is ended by hand and the steps of code run from it."""
    await _six_waiting(mailbox)
    async with db.session_factory()() as session:
        await session.execute(update(MailMessage).values(state="classed", kind="confirmation", decided_by="model"))
        await session.commit()
    engine = process.stepped_engine()
    async with db.session_factory()() as session:
        instance_id = await mail_haiku._open_instance(session, OWNER)
        assert instance_id is not None
        await engine.complete(session, instance_id, process.MAIL_STEP, {"submitted": True})
        await session.commit()
    through: list[bool] = []
    real = mail_act.act_on

    async def act_on(session, owner, row):
        through.append(await _second_writer_gets_through())
        return await real(session, owner, row)

    monkeypatch.setattr(mail_act, "act_on", act_on)
    while await mail_sync._run_step(engine, instance_id) == "ran":
        pass
    assert len(through) == MESSAGES
    assert all(through[1:]), "from the second message on, nobody holds the turn while a message is carried out"
    assert {r.state for r in await _rows()} == {"acted"}


async def test_the_match_step_reads_the_roles_on_a_reader_and_takes_the_turn_for_its_writes_only(js, monkeypatch):
    await _roles(("Globex Corporation", "Analyst", stages.APPLIED))
    async with db.session_factory()() as session:
        session.add(
            MailMessage(
                owner=OWNER,
                message_key="k1",
                sender="Globex Careers",
                sender_key="no-reply@globexcorp.example",
                subject="Your application",
                day=TODAY,
                state="classed",
                kind="confirmation",
                employer_said="Globex Corporation",
                title_said="Analyst",
                opening="x",
            )
        )
        await session.commit()
    seen: list[tuple[bool, bool]] = []
    real = mail_match.candidates_of

    async def candidates_of(session, owner):
        seen.append((db.is_reader(session), await _second_writer_gets_through()))
        return await real(session, owner)

    monkeypatch.setattr(mail_match, "candidates_of", candidates_of)
    async with db.session_factory()() as session:
        counts = await mail_sync.match_rows(session, OWNER)
        await session.commit()
    assert seen == [(True, True)], "the roles are read on a reader, while another writer may write"
    assert counts.get("matched") == 1
    (row,) = await _rows()
    assert row.role_id is not None


async def test_the_steps_look_at_the_process_on_a_reader(js, mailbox, monkeypatch):
    """The step's first look (`where_is`) takes no turn, so the read's own reads (the login, the handled keys) are not
    made inside one."""
    from app.jobsearch.mail import login as mail_login
    from app.jobsearch.mail import reader as go_mail
    from app.mailmine import imap  # noqa: F401

    through: list[tuple[bool, bool]] = []

    async def find(session, owner):
        through.append((db.is_reader(session), await _second_writer_gets_through()))
        return go_mail.Login("imap.example.test", 993, "me@mail.example", "pw")

    monkeypatch.setattr(mail_login, "find", find)
    await _read()
    assert through == [(True, True)]


async def test_the_process_is_left_where_the_old_way_left_it(js, mailbox):
    await _roles(("Globex Corporation", "Analyst", stages.READY_TO_LAUNCH))
    mailbox.messages = [mail(1, "Thank you for applying", SENDER, "We have received your application for Analyst.")]
    instance = await _read()
    assert instance.status == WAITING
    reply = await _reader_says("confirmation")
    assert reply["finished"] is True
    assert await _read() is None  # the mail is handled: a later poll finds nothing new and makes no process
    async with db.session_factory()() as session:
        assert (await session.get(ProcInstance, instance.id)).status == COMPLETED


async def test_the_reports_match_step_runs_with_no_turn_held_by_the_door(js, mailbox, monkeypatch):
    """`jobs.mail_report` (`mail_haiku.submit`) ends the reader's step with the door's own session; the match step used
    to run inside that call, holding the writer's turn while it read and compared every role (docs/PRD.md 14.5)."""
    await _six_waiting(mailbox)
    through: list[tuple[bool, bool]] = []
    real = mail_match.candidates_of

    async def candidates_of(session, owner):
        through.append((db.is_reader(session), await _second_writer_gets_through()))
        return await real(session, owner)

    monkeypatch.setattr(mail_match, "candidates_of", candidates_of)
    reply = await _reader_says("confirmation")
    assert reply["finished"] is True
    assert through == [(True, True)], "once, on a reader, with the turn free for another writer"


async def test_the_candidates_are_worked_out_once_for_each_employer_and_the_loop_is_given_back(js, monkeypatch):
    await _roles(*[("Globex Corporation", f"Analyst {i}", stages.APPLIED) for i in range(4)])
    async with db.session_factory()() as session:
        employer = (await session.scalars(select(Employer))).first()
        if employer is None:
            employer = Employer(owner=OWNER, key="globex", name="Globex Corporation")
            session.add(employer)
            await session.flush()
        employer.website = "https://www.globexcorp.example"
        await session.execute(update(Opportunity).values(employer_id=employer.id))
        await session.commit()
    calls: list[object] = []
    real = mail_match.own_domains
    monkeypatch.setattr(mail_match, "own_domains", lambda e, s=(): calls.append(e) or real(e, s))
    async with db.session_factory()() as session:
        found = await mail_match.candidates_of(session, OWNER)
    assert len(found) == 4 and len(calls) == 1
    assert {c.domains for c in found} == {frozenset({"globexcorp.example"})}
