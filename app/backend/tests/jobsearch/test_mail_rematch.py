"""A mail whose decision is still open is matched again when the roles in play change (`mail/sync.py` `rematch_asked`,
docs/PRD.md 14.5): a role added later that the mail names is offered; one that fits alone is carried out for mail from
its employer; none left closes the decision as "None of these" would; an answered decision is never touched.
Made-up employers, roles and mail; no mailbox, no model."""

import uuid
from datetime import date

import pytest
from sqlalchemy import select

from app import db
from app.inbox import service as inbox
from app.jobsearch import stages
from app.jobsearch.mail import act as mail_act
from app.jobsearch.mail import kinds as mail_kinds
from app.jobsearch.mail import sync as mail_sync
from app.jobsearch.models import Employer, MailMessage, Opportunity
from app.mailmine.message import scrub_quote
from app.models.work import TASK_DONE, TASK_OPEN, Task
from tests.employer_builders import make_employer, make_role
from tests.jobsearch.made_up_sites_b import made_up_boards, made_up_mail  # noqa: F401 (used through pytestmark)
from tests.support import OWNER

pytestmark = pytest.mark.usefixtures("made_up_mail")

#: The mail's own sender and the employer's site (the employer's own domain) or a stranger's.
EMPLOYER_MAIL, STRANGER = "jobs@acmecorp.example", "digest@newsletter.example"


async def _employer_with(*specs: tuple[str, str]):
    """Roles at one employer, Acme: (title, status). Returns the employer and the role ids."""
    async with db.session_factory()() as session:
        employer = await make_employer(session, "Acme Corporation", website="https://www.acmecorp.example")
        roles = [make_role(employer, title, status) for title, status in specs]
        session.add_all(roles)
        await session.commit()
        return employer.id, [r.id for r in roles]


async def _add_role(employer_id, title: str, status: str = stages.FIRST_IMPRESSION) -> uuid.UUID:
    async with db.session_factory()() as session:
        employer = await session.get(Employer, employer_id)
        role = make_role(employer, title, status)
        session.add(role)
        await session.commit()
        return role.id


async def _raise_old_decision(session, row: MailMessage, roles: list[Opportunity]) -> None:
    """An Inbox decision as app 2.35.0 and before raised it (the app makes none now: docs/PRD.md 14.5, the owner,
    2026-11-26), so the ones already open are still read, matched again and answered."""
    words = mail_act._decision_words(row, roles)  # pyright: ignore[reportPrivateUsage]
    await inbox.raise_task(
        session, OWNER, key=f"mail:{row.id}", kind=mail_act.TASK_KIND, title=words["title"], detail=words["detail"],
        options=words["options"], link=words["link"],
        facts=[{"label": "From", "value": scrub_quote(row.sender, 80)}])


async def _asked_mail(candidates: list[uuid.UUID], *, kind: str = mail_kinds.INTERVIEW, sender: str = EMPLOYER_MAIL,
                      title_said: str = "Data Engineer", unverified: bool = False) -> uuid.UUID:
    """A mail already acted on whose decision is open for `candidates`, as `act_rows` leaves it."""
    async with db.session_factory()() as session:
        row = MailMessage(
            owner=OWNER, message_key=str(uuid.uuid4()), sender=f"Acme <{sender}>", sender_key=sender.split("@")[1],
            subject="Interview invitation", day=date(2026, 11, 23), state="acted", kind=kind, outcome=mail_act.ASKED,
            line="Invitation.", employer_said="Acme Corporation", title_said=title_said,
            details={"candidates": [str(c) for c in candidates], **({"unverified": True} if unverified else {})})
        session.add(row)
        await session.flush()
        roles = [await session.get(Opportunity, c) for c in candidates]
        await _raise_old_decision(session, row, [r for r in roles if r is not None])
        await session.commit()
        return row.id


async def _rematch() -> int:
    async with db.session_factory()() as session:
        candidates = await mail_sync.mail_match.candidates_of(session, OWNER)
        changed = await mail_sync.rematch_asked(session, OWNER, candidates)
        await session.commit()
        return changed


async def _task(row_id: uuid.UUID) -> Task:
    async with db.session_factory()() as session:
        return (await session.scalars(select(Task).where(Task.key == f"mail:{row_id}"))).one()


async def _row(row_id: uuid.UUID) -> MailMessage:
    async with db.session_factory()() as session:
        return await session.get(MailMessage, row_id)


async def _status(role_id: uuid.UUID) -> str:
    async with db.session_factory()() as session:
        return (await session.get(Opportunity, role_id)).status


async def test_a_role_added_later_that_the_mail_names_is_offered_beside_the_old_candidates(js):
    employer, (analyst, designer) = await _employer_with(("Data Analyst", stages.FIRST_IMPRESSION),
                                                         ("Product Designer", stages.FIRST_IMPRESSION))
    row = await _asked_mail([analyst, designer], kind=mail_kinds.REJECTION, sender=STRANGER, title_said="Data Engineer")
    engineer = await _add_role(employer, "Senior Data Engineer")  # the mail names only part of its title
    assert await _rematch() == 1
    task = await _task(row)
    assert task.state == TASK_OPEN and str(engineer) in {o["id"] for o in task.options}
    assert (await _row(row)).details["candidates"] and str(engineer) in (await _row(row)).details["candidates"]
    assert (await _row(row)).outcome == mail_act.ASKED


async def test_from_anyone_else_the_one_role_now_named_stays_the_owners_decision(js):
    employer, (analyst,) = await _employer_with(("Data Analyst", stages.APPLIED))
    row = await _asked_mail([analyst], kind=mail_kinds.REJECTION, sender=STRANGER, title_said="Data Engineer",
                            unverified=True)
    engineer = await _add_role(employer, "Senior Data Engineer", stages.APPLIED)
    await _rematch()
    task = await _task(row)
    assert task.state == TASK_OPEN and str(engineer) in {o["id"] for o in task.options}
    assert await _status(engineer) == stages.APPLIED and (await _row(row)).role_id is None


async def test_from_the_employer_the_one_role_now_named_is_carried_out_and_the_decision_closes(js):
    employer, (analyst,) = await _employer_with(("Data Analyst", stages.APPLIED))
    row = await _asked_mail([analyst], title_said="Data Engineer")
    engineer = await _add_role(employer, "Data Engineer", stages.APPLIED)
    await _rematch()
    assert await _status(engineer) == stages.ACTIVE_DISCUSSION and await _status(analyst) == stages.APPLIED
    done, task = await _row(row), await _task(row)
    assert (done.role_id, done.outcome, done.details) == (engineer, mail_act.MOVED, None)
    assert task.state == TASK_DONE and task.answer == str(engineer)


async def test_when_no_candidate_is_left_the_decision_closes_as_none_of_these_and_nothing_moves(js):
    _, (analyst, designer) = await _employer_with(("Data Analyst", stages.APPLIED),
                                                  ("Product Designer", stages.APPLIED))
    row = await _asked_mail([analyst, designer], title_said="Data Scientist")  # a title no role has
    async with db.session_factory()() as session:
        (await session.get(Opportunity, analyst)).status = stages.REJECTED  # it left play
        await session.commit()
    await _rematch()
    task, done = await _task(row), await _row(row)
    assert task.state == TASK_DONE and task.answer == mail_act.NONE_OF_THEM
    assert (done.outcome, done.details, done.role_id) == (mail_act.NOTHING, None, None)
    assert await _status(designer) == stages.APPLIED


async def test_a_decision_the_owner_answered_is_never_touched(js):
    employer, (analyst, designer) = await _employer_with(("Data Analyst", stages.FIRST_IMPRESSION),
                                                         ("Product Designer", stages.FIRST_IMPRESSION))
    row = await _asked_mail([analyst, designer], sender=STRANGER, title_said="Data Engineer")
    async with db.session_factory()() as session:
        task = await session.scalar(select(Task).where(Task.key == f"mail:{row}"))
        task.state, task.answer = TASK_DONE, mail_act.NONE_OF_THEM
        mailrow = await session.get(MailMessage, row)
        mailrow.outcome, mailrow.details = mail_act.NOTHING, None
        await session.commit()
    await _add_role(employer, "Data Engineer")
    assert await _rematch() == 0
    done = await _row(row)
    assert done.outcome == mail_act.NOTHING and (await _task(row)).answer == mail_act.NONE_OF_THEM


async def test_the_owner_choosing_a_role_for_an_old_decision_carries_the_mail_out(js):
    _, (applied,) = await _employer_with(("Data Analyst", stages.APPLIED))
    row = await _asked_mail([applied], kind=mail_kinds.REJECTION, sender=STRANGER, title_said="", unverified=True)
    async with db.session_factory()() as session:
        await mail_act.apply_answer(session, OWNER, await session.scalar(
            select(Task).where(Task.key == f"mail:{row}")), str(applied))
        await session.commit()
    role = await _row(row)
    assert role.role_id == applied and role.outcome == mail_act.MOVED and await _status(applied) == stages.REJECTED


async def test_none_of_these_on_an_old_decision_leaves_every_role_as_it_is(js):
    _, (analyst, designer) = await _employer_with(("Data Analyst", stages.READY_TO_LAUNCH),
                                                  ("Product Designer", stages.READY_TO_LAUNCH))
    row = await _asked_mail([analyst, designer], kind=mail_kinds.CONFIRMATION, sender=STRANGER, title_said="")
    async with db.session_factory()() as session:
        await mail_act.apply_answer(session, OWNER, await session.scalar(
            select(Task).where(Task.key == f"mail:{row}")), mail_act.NONE_OF_THEM)
        await session.commit()
    assert await _status(analyst) == await _status(designer) == stages.READY_TO_LAUNCH
    assert (await _row(row)).outcome == mail_act.NOTHING


async def test_a_mail_naming_the_whole_title_of_a_role_out_of_play_closes_the_old_decision_on_that_role(js):
    _, (analyst, designer) = await _employer_with(("Data Analyst", stages.APPLIED),
                                                  ("Product Designer", stages.APPLIED))
    row = await _asked_mail([analyst, designer], title_said="Data Analyst")
    async with db.session_factory()() as session:
        (await session.get(Opportunity, analyst)).status = stages.REJECTED  # it left play
        await session.commit()
    await _rematch()
    task, done = await _task(row), await _row(row)
    assert task.state == TASK_DONE and task.answer == str(analyst)
    assert done.role_id == analyst and await _status(designer) == stages.APPLIED
