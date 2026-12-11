"""The owner's `role.from_mail` action (docs/PRD.md path 57.8): one pass over mail acted on that matched no role,
making the roles the mail pipeline now makes (`mail/create.py`) from what the mail row kept (kind, employer, title). No
model call, no mailbox. Made-up employers, people and mail only."""

import uuid
from datetime import date

import pytest
from sqlalchemy import func, select, text

from app import db
from app.jobsearch import stages
from app.jobsearch.mail import act as mail_act
from app.jobsearch.mail import kinds as mail_kinds
from app.jobsearch.models import ORIGIN_EMAIL, MailMessage, Opportunity
from app.jobsearch.owner_actions import runner
from app.settings import settings
from tests.employer_builders import make_employer, make_role
from tests.support import OWNER

DAY = date(2026, 11, 23)
HOOLI = "Hooli Systems"
SENDER = "Rae Recruiter <rae@staffing.example>"


@pytest.fixture(autouse=True)
def acts_for_the_tester(monkeypatch):
    monkeypatch.setattr(settings, "owner", OWNER)


async def _old_mail(kind: str, *, outcome: str = mail_act.UNMATCHED, employer: str | None = HOOLI,
                    title: str | None = "Platform Lead", day: date = DAY) -> uuid.UUID:
    """One message as the pipeline left it after it was acted on: no opening, no details."""
    async with db.session_factory()() as session:
        row = MailMessage(
            owner=OWNER, message_key=str(uuid.uuid4()), sender=SENDER, subject="About a role", day=day, state="acted",
            sender_key="staffing.example", kind=kind, decided_by="model", line="The mail says so.", outcome=outcome,
            employer_said=employer, title_said=title)
        session.add(row)
        await session.commit()
        return row.id


async def _roles() -> list[Opportunity]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(Opportunity).order_by(Opportunity.created_at))).all())


async def _row(row_id: uuid.UUID) -> MailMessage:
    async with db.session_factory()() as session:
        row = await session.get(MailMessage, row_id)
        assert row is not None
        return row


async def _snapshot() -> dict[str, list[str]]:
    async with db.session_factory()() as session:
        tables = (await session.execute(text(
            "select name from sqlite_master where type = 'table' and name not like 'sqlite_%' and name != "
            "'js_action_runs' order by 1"))).scalars().all()
        return {t: sorted(repr(tuple(r)) for r in (await session.execute(text(f'select * from "{t}"'))).all())
                for t in tables}


async def test_a_dry_run_lists_the_roles_it_would_make_and_writes_nothing(js):
    await _old_mail(mail_kinds.INTERVIEW)
    await _old_mail(mail_kinds.CONFIRMATION, employer="Initech Group", title="Analyst")
    before = await _snapshot()
    got = await runner.do(OWNER, "role.from_mail", {}, True)
    assert got["ok"] is True and got["dry_run"] is True
    made = sorted((r["employer"], r["title"], r["start"]) for r in got["result"]["would_create"])
    assert made == [("Hooli Systems", "Platform Lead", stages.ACTIVE_DISCUSSION),
                    ("Initech Group", "Analyst", stages.APPLIED)]
    assert await _snapshot() == before
    assert await _roles() == []


async def test_a_real_run_makes_each_role_from_its_mail_with_the_email_as_its_source(js):
    interview = await _old_mail(mail_kinds.INTERVIEW)
    offer = await _old_mail(mail_kinds.OFFER, employer="Initech Group", title="Analyst")
    asked = await _old_mail(mail_kinds.OUTREACH, outcome=mail_act.ASKED, employer="Vandelay Co", title="Buyer")
    got = await runner.do(OWNER, "role.from_mail", {})
    assert got["ok"] is True and len(got["result"]["created"]) == 3
    roles = {r.company: r for r in await _roles()}
    assert {c: (r.title, r.status, r.origin, r.board) for c, r in roles.items()} == {
        HOOLI: ("Platform Lead", stages.ACTIVE_DISCUSSION, ORIGIN_EMAIL, "Email"),
        "Initech Group": ("Analyst", stages.ACTIVE_DISCUSSION, ORIGIN_EMAIL, "Email"),
        "Vandelay Co": ("Buyer", stages.LANDING_ZONE, ORIGIN_EMAIL, "Email")}
    for row_id, company in ((interview, HOOLI), (offer, "Initech Group"), (asked, "Vandelay Co")):
        row = await _row(row_id)
        assert (row.outcome, row.role_id) == (mail_act.CREATED, roles[company].id)


async def test_a_second_run_makes_none(js):
    await _old_mail(mail_kinds.INTERVIEW)
    await runner.do(OWNER, "role.from_mail", {})
    again = await runner.do(OWNER, "role.from_mail", {})
    assert again["result"]["created"] == [] and len(await _roles()) == 1


async def test_a_mail_whose_role_the_owner_made_by_hand_makes_none_and_names_that_role(js):
    async with db.session_factory()() as session:
        employer = await make_employer(session, HOOLI)
        by_hand = make_role(employer, "Platform Lead", stages.APPLIED)
        session.add(by_hand)
        await session.commit()
        hand_id = by_hand.id
    row_id = await _old_mail(mail_kinds.CONFIRMATION)
    got = await runner.do(OWNER, "role.from_mail", {})
    assert got["result"]["created"] == []
    assert [r.id for r in await _roles()] == [hand_id]
    assert (await _row(row_id)).role_id == hand_id


async def test_a_rejection_a_digest_an_unreadable_mail_and_a_mail_naming_no_employer_or_title_make_none(js):
    await _old_mail(mail_kinds.REJECTION)
    await _old_mail(mail_kinds.OTHER)
    await _old_mail(mail_kinds.AMBIGUOUS)
    await _old_mail(mail_kinds.INTERVIEW, employer=None)
    await _old_mail(mail_kinds.INTERVIEW, title=None)
    await _old_mail(mail_kinds.OFFER, outcome=mail_act.MOVED)
    got = await runner.do(OWNER, "role.from_mail", {})
    assert got["result"]["created"] == []
    async with db.session_factory()() as session:
        assert await session.scalar(select(func.count()).select_from(Opportunity)) == 0


async def test_two_old_mails_about_one_new_role_make_one_role(js):
    await _old_mail(mail_kinds.CONFIRMATION, day=date(2026, 11, 20))
    await _old_mail(mail_kinds.INTERVIEW, day=date(2026, 11, 23))
    got = await runner.do(OWNER, "role.from_mail", {})
    assert len(got["result"]["created"]) == 1
    (role,) = await _roles()
    assert role.status == stages.ACTIVE_DISCUSSION
