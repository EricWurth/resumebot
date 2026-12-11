"""A mail about a role the app does not have creates that role, with the mail as its source (docs/PRD.md path 57; the
owner, 2026-11-25: "Why don't we set emails up as a second ingestion path. Then if a recruiter emails a lead, we can
log it and make the original source an email. Then it follows the same pattern"). The mail pipeline's classed rows are
put in by the test and matched and acted on by the real steps (`match_rows`, `act_rows`); no mailbox, no model, no
network. Made-up employers, people and mail only."""

import uuid
from datetime import date

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.browser import add_link
from app.jobsearch.employers import core as employers
from app.jobsearch.gating import regate
from app.jobsearch.mail import act as mail_act
from app.jobsearch.mail import kinds as mail_kinds
from app.jobsearch.mail import sync as mail_sync
from app.jobsearch.models import ORIGIN_EMAIL, Employer, MailMessage, Opportunity
from app.jobsearch.pipeline import page as role_page
from app.jobsearch.postings import chase, unbuilt
from app.models.work import Notification, TrailEvent
from tests.employer_builders import make_employer, make_role
from tests.jobsearch.made_up_sites_b import (  # noqa: F401 (used through pytestmark)
    example_system_address,
    made_up_boards,
    made_up_mail,
)
from tests.support import OWNER, load_profile

pytestmark = pytest.mark.usefixtures("made_up_mail")

DAY = date(2026, 11, 24)
HOOLI = "Hooli Systems"
FROM_RECRUITER = "Rae Recruiter <rae@staffing.example>"
LINK = example_system_address("hooli", "777")


@pytest.fixture
def interviews(monkeypatch):
    """What `interviews.add_from_mail` was called with (the real one has its own test)."""
    calls = []

    async def add_from_mail(session, owner, role_id, **kw):
        calls.append({"role": role_id, **kw})

    monkeypatch.setattr(mail_act.interviews, "add_from_mail", add_from_mail)
    return calls


async def _mail(kind: str, *, employer: str | None = HOOLI, title: str | None = "Platform Lead",
                sender: str = FROM_RECRUITER, subject: str = "About your application", details: dict | None = None,
                opening: str = "Thank you for your time on the Platform Lead role.") -> uuid.UUID:
    """One classed message, as the reader leaves it for the match and the act."""
    async with db.session_factory()() as session:
        row = MailMessage(
            owner=OWNER, message_key=str(uuid.uuid4()), sender=sender, subject=subject, day=DAY, state="classed",
            sender_key=sender.split("<")[-1].strip(">").split("@")[-1], kind=kind, decided_by="model",
            line="The mail says so.", employer_said=employer, title_said=title, opening=opening, details=details)
        session.add(row)
        await session.commit()
        return row.id


async def _run() -> None:
    async with db.session_factory()() as session:
        await mail_sync.match_rows(session, OWNER)
        await mail_sync.act_rows(session, OWNER)
        await session.commit()


async def _roles() -> list[Opportunity]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(Opportunity).order_by(Opportunity.created_at))).all())


async def _row(row_id: uuid.UUID) -> MailMessage:
    async with db.session_factory()() as session:
        return await session.get(MailMessage, row_id)


async def _trail(role_id: uuid.UUID) -> list[TrailEvent]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(TrailEvent).where(
            TrailEvent.link_kind == "opportunity", TrailEvent.link_id == role_id))).all())


async def test_an_interview_invite_for_a_role_the_app_does_not_have_makes_it_in_active_discussion_with_its_interview(
        js, interviews):
    row_id = await _mail(mail_kinds.INTERVIEW, details={"start": "2026-12-02T15:00:00+00:00", "round": "panel",
                                                         "people": ["Sam Manager"]})
    await _run()
    (role,) = await _roles()
    assert (role.company, role.title, role.status) == (HOOLI, "Platform Lead", stages.ACTIVE_DISCUSSION)
    assert role.origin == ORIGIN_EMAIL and role.board == "Email"
    (call,) = interviews
    assert call["role"] == role.id and call["round_kind"] == "panel" and call["people"] == ["Sam Manager"]
    row = await _row(row_id)
    assert (row.outcome, row.role_id) == (mail_act.CREATED, role.id), "the mail is the role's source reference"
    assert {e.event for e in await _trail(role.id)} >= {mail_act.CREATED_EVENT, mail_act.INTERVIEW_EVENT}


async def test_an_application_confirmation_for_a_role_the_app_does_not_have_makes_it_in_applied(js):
    row_id = await _mail(mail_kinds.CONFIRMATION)
    await _run()
    (role,) = await _roles()
    assert (role.title, role.status, role.origin) == ("Platform Lead", stages.APPLIED, ORIGIN_EMAIL)
    assert (await _row(row_id)).outcome == mail_act.CREATED


async def test_an_offer_for_a_role_the_app_does_not_have_makes_it_in_active_discussion_and_tells_the_owner(js):
    await _mail(mail_kinds.OFFER)
    await _run()
    (role,) = await _roles()
    assert role.status == stages.ACTIVE_DISCUSSION
    async with db.session_factory()() as session:
        notes = (await session.scalars(select(Notification).where(Notification.kind == "mail_offer"))).all()
    assert len(notes) == 1


async def test_recruiter_outreach_with_no_link_makes_the_role_at_the_start_and_leaves_no_outreach_note(js):
    row_id = await _mail(mail_kinds.OUTREACH, opening="I have a Platform Lead role at Hooli Systems for you.")
    await _run()
    (role,) = await _roles()
    assert (role.status, role.origin, role.board) == (stages.LANDING_ZONE, ORIGIN_EMAIL, "Email")
    assert (await _row(row_id)).outcome == mail_act.CREATED
    async with db.session_factory()() as session:
        assert (await session.scalars(select(Notification).where(Notification.kind == "mail_outreach"))).all() == []


async def test_outreach_with_a_posting_link_goes_through_the_add_link_path_and_records_the_email_source(
        js, monkeypatch):
    seen = []

    async def add(session, owner, link):
        seen.append(link)
        employer = await employers.find_or_make(session, owner, HOOLI)
        role = make_role(employer, "Platform Lead", stages.LANDING_ZONE)
        session.add(role)
        await session.flush()
        return {"role": str(role.id), "already": False}

    monkeypatch.setattr(add_link, "add", add)
    row_id = await _mail(mail_kinds.OUTREACH, details={"link": LINK}, opening=f"A Platform Lead role at Hooli: {LINK}")
    await _run()
    assert seen == [LINK]
    (role,) = await _roles()
    assert (await _row(row_id)).outcome == mail_act.ADDED
    assert mail_act.SOURCE_EVENT in {e.event for e in await _trail(role.id)}


@pytest.mark.parametrize("kind", [mail_kinds.REJECTION, mail_kinds.OTHER, mail_kinds.AMBIGUOUS])
async def test_a_rejection_an_alert_a_digest_or_an_unclear_mail_makes_no_role(js, kind):
    await _mail(kind)
    await _run()
    assert await _roles() == []


async def _outreach_notes() -> list[Notification]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(Notification).where(Notification.kind == "mail_outreach"))).all())


async def test_a_mail_that_names_no_employer_makes_no_role_and_outreach_leaves_an_activity_line_and_one_info_note(js):
    """PRD 14.3, 14.5, 57.4: outreach that made no role keeps its Inbox note (old: Activity line only)."""
    interview_id = await _mail(mail_kinds.INTERVIEW, employer=None)
    outreach_id = await _mail(mail_kinds.OUTREACH, employer=None, opening="A client of ours has a Platform Lead role.")
    await _run()
    assert await _roles() == []
    assert (await _row(interview_id)).outcome == mail_act.UNMATCHED
    assert (await _row(outreach_id)).outcome == mail_act.ASKED
    async with db.session_factory()() as session:
        lines = (await session.scalars(select(TrailEvent).where(TrailEvent.event == mail_act.OUTREACH_EVENT))).all()
    assert len(lines) == 1 and "no posting link" in (lines[0].detail or "")
    (note,) = await _outreach_notes()
    assert (note.level, note.key) == ("info", f"mail:{outreach_id}:outreach")
    assert "no posting link" in (note.body or "")


async def test_outreach_run_again_leaves_one_note(js):
    outreach_id = await _mail(mail_kinds.OUTREACH, employer=None, opening="A client of ours has a Platform Lead role.")
    await _run()
    async with db.session_factory()() as session:
        row = await session.get(MailMessage, outreach_id)
        await mail_act.outreach(session, OWNER, row)
        await session.commit()
    assert len(await _outreach_notes()) == 1


async def test_outreach_that_makes_a_role_leaves_no_outreach_note(js):
    await _mail(mail_kinds.OUTREACH, opening="I have a Platform Lead role at Hooli Systems for you.")
    await _run()
    assert len(await _roles()) == 1
    assert await _outreach_notes() == []


async def test_the_report_is_silent_about_an_outreach_note_and_raises_no_decision(js):
    outreach_id = await _mail(mail_kinds.OUTREACH, employer=None, opening="A client of ours has a Platform Lead role.")
    async with db.session_factory()() as session:
        await mail_sync.match_rows(session, OWNER)
        said = await mail_sync.act_rows(session, OWNER)
        await session.commit()
    assert said["asked"] == []
    assert "waiting for your call" not in mail_sync.report_of(said)
    async with db.session_factory()() as session:
        row = await session.get(MailMessage, outreach_id)
        assert await mail_act.open_decision(session, OWNER, row) is None


async def test_a_mail_that_names_no_title_makes_no_role(js):
    await _mail(mail_kinds.CONFIRMATION, title=None)
    await _run()
    assert await _roles() == []


async def test_a_role_the_app_has_is_matched_and_no_second_one_is_made(js):
    async with db.session_factory()() as session:
        employer = await make_employer(session, HOOLI, website="https://www.hooli.example")
        session.add(make_role(employer, "Platform Lead", stages.READY_TO_LAUNCH))
        await session.commit()
    await _mail(mail_kinds.CONFIRMATION, sender="Hooli <jobs@hooli.example>")
    await _run()
    (role,) = await _roles()
    assert role.status == stages.APPLIED and role.origin == "scout"


async def test_a_role_the_app_has_under_another_name_of_its_employer_is_not_made_again(js):
    async with db.session_factory()() as session:
        employer = await make_employer(session, HOOLI, aliases=["Hooli Labs"])
        session.add(make_role(employer, "Platform Lead", stages.REJECTED))  # ended: not in play, still the role
        await session.commit()
    row_id = await _mail(mail_kinds.INTERVIEW, employer="Hooli Labs")
    await _run()
    assert len(await _roles()) == 1
    # its whole title names the ended role (14.5): it is not moved, and (PRD 14.6, mail-r2-3) the owner is told of it
    assert (await _row(row_id)).outcome == mail_act.TOLD
    assert (await _roles())[0].status == stages.REJECTED


async def test_two_mails_about_the_same_new_role_make_one_role(js, interviews):
    first = await _mail(mail_kinds.CONFIRMATION)
    second = await _mail(mail_kinds.INTERVIEW, details={"start": "2026-12-02T15:00:00+00:00"})
    await _run()
    (role,) = await _roles()
    assert role.status == stages.ACTIVE_DISCUSSION
    assert {(await _row(first)).role_id, (await _row(second)).role_id} == {role.id}


async def test_running_the_same_mail_again_makes_no_second_role(js):
    await _mail(mail_kinds.CONFIRMATION)
    await _run()
    await _run()
    assert len(await _roles()) == 1


async def test_a_sender_that_is_a_known_employers_own_address_names_the_employer_when_the_model_did_not(js):
    async with db.session_factory()() as session:
        await make_employer(session, HOOLI, website="https://www.hooli.example")
        await session.commit()
    await _mail(mail_kinds.CONFIRMATION, employer=None, sender="Hooli <jobs@hooli.example>")
    await _run()
    (role,) = await _roles()
    assert (role.company, role.status) == (HOOLI, stages.APPLIED)


async def test_a_pay_and_place_gate_never_closes_an_applied_or_active_discussion_role_made_from_mail(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates={"location": {"remote": {"on": True}},
                                                  "compensation": {"amount": 150_000, "against": "maximum"}})
        await session.commit()
    await _mail(mail_kinds.CONFIRMATION)
    await _mail(mail_kinds.INTERVIEW, employer="Initech Group", title="Data Lead")
    await _run()
    async with db.session_factory()() as session:
        for role in (await session.scalars(select(Opportunity))).all():
            role.location, role.move_type, role.comp = "Berlin", "onsite", "$40,000-$50,000"
        await session.commit()
        await regate.run(session, OWNER, cause="a test set it up", today=DAY)
        await session.commit()
    assert {r.status for r in await _roles()} == {stages.APPLIED, stages.ACTIVE_DISCUSSION}
    assert all(r.screened_out_reason is None for r in await _roles())


async def test_the_posting_lookup_is_queued_for_the_role_as_for_any_find(js):
    await _mail(mail_kinds.OUTREACH, opening="I have a Platform Lead role at Hooli Systems for you.")
    await _mail(mail_kinds.CONFIRMATION, employer="Initech Group", title="Data Lead")
    await _run()
    async with db.session_factory()() as session:
        asked = {r.title for r in await chase.wanted(session, OWNER, Opportunity.sourced_at.is_(None))}
        built = {r.title for r in await unbuilt.roles(session, OWNER, Opportunity.sourced_at.is_(None))}
    # The outreach role waits in Followup needed with the other finds (its stage follows its text); the applied one is
    # built out like any role the owner applied to.
    assert "Data Lead" in built
    roles = {r.title: r for r in await _roles()}
    assert roles["Platform Lead"].sourced_at is None and roles["Data Lead"].sourced_at is None
    assert asked <= {"Platform Lead"}


async def test_the_roles_history_names_email_as_how_it_arrived(js):
    await _mail(mail_kinds.CONFIRMATION)
    await _run()
    (role,) = await _roles()
    async with db.session_factory()() as session:
        events = await role_page.timeline(session, OWNER, role, text_read=False)
    arrived = [e for e in events if e["kind"] == "arrived"]
    assert len(arrived) == 1 and "mail" in arrived[0]["sentence"].lower()
    async with db.session_factory()() as session:
        employer = await session.scalar(select(Employer).where(Employer.owner == OWNER))
        assert employer is not None and employer.name == HOOLI


# --- a mail that places on no role says so once (docs/PRD.md 14.5, 57.4) -------------------------------------------

AGENCY = "Rae Recruiter <recruiter@agency.example>"
INVITE = {"start": "2026-12-02T15:00:00+00:00", "summary": "Interview"}


async def _unplaced_lines() -> list[TrailEvent]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(TrailEvent).where(
            TrailEvent.event == mail_act.UNPLACED_EVENT))).all())


async def test_an_interview_from_an_agency_naming_no_employer_and_no_title_leaves_one_line_with_the_day_and_time(js):
    row_id = await _mail(mail_kinds.INTERVIEW, employer=None, title=None, sender=AGENCY, details=INVITE)
    await _run()
    assert await _roles() == []
    assert (await _row(row_id)).outcome == mail_act.UNMATCHED
    (line,) = await _unplaced_lines()
    assert line.tier == "needs_you" and line.link_id is None
    assert "Rae Recruiter" in line.sentence and "named no employer and no job title" in line.sentence
    assert "Wed 2 Dec" in (line.detail or "") and "PM" in (line.detail or "")


async def test_an_interview_naming_an_employer_and_no_title_leaves_one_line_and_makes_no_role(js):
    await _mail(mail_kinds.INTERVIEW, employer="Acme Example", title=None, sender=AGENCY, details=INVITE)
    await _run()
    assert await _roles() == []
    (line,) = await _unplaced_lines()
    assert "named Acme Example and no job title" in line.sentence


async def test_a_confirmation_naming_a_title_and_no_employer_leaves_a_routine_line(js):
    await _mail(mail_kinds.CONFIRMATION, employer=None, title="Planner", sender=AGENCY)
    await _run()
    (line,) = await _unplaced_lines()
    assert line.tier == "routine" and "named a job title and no employer" in line.sentence


async def test_acting_on_the_same_unplaced_mail_twice_adds_one_line(js):
    row_id = await _mail(mail_kinds.INTERVIEW, employer=None, title=None, sender=AGENCY, details=INVITE)
    async with db.session_factory()() as session:
        row = await session.get(MailMessage, row_id)
        assert await mail_act.make_from(session, OWNER, row) == mail_act.UNMATCHED
        assert await mail_act.make_from(session, OWNER, row) == mail_act.UNMATCHED
        await session.commit()
    assert len(await _unplaced_lines()) == 1


async def test_a_rejection_that_places_nowhere_leaves_no_unplaced_line(js):
    await _mail(mail_kinds.REJECTION, employer=None, title=None, sender=AGENCY)
    await _run()
    assert await _unplaced_lines() == []


async def test_an_interview_for_a_role_the_owner_made_by_hand_leaves_no_no_role_line(js):
    async with db.session_factory()() as session:
        employer = await make_employer(session, "Acme Example")
        session.add(make_role(employer, "Planner", stages.READY_TO_LAUNCH))  # origin is not email
        await session.commit()
    row_id = await _mail(mail_kinds.INTERVIEW, employer="Acme Example", title="Planner", sender=AGENCY, details=INVITE)
    async with db.session_factory()() as session:
        row = await session.get(MailMessage, row_id)
        assert await mail_act.make_from(session, OWNER, row) == mail_act.UNMATCHED
        await session.commit()
    assert await _unplaced_lines() == []


async def _unplaced_notes() -> list[Notification]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(Notification).where(
            Notification.kind == "mail_interview"))).all())


async def test_an_interview_naming_an_employer_and_no_title_raises_one_attention_notice_and_makes_no_role(js):
    row_id = await _mail(mail_kinds.INTERVIEW, employer="Acme Example", title=None,
                         sender="Pat Planner <pat@acme.example>", details=INVITE)
    await _run()
    assert await _roles() == []
    assert (await _row(row_id)).outcome == mail_act.UNMATCHED
    assert len(await _unplaced_lines()) == 1
    (note,) = await _unplaced_notes()
    assert note.level == "attention" and note.key == f"mail:{row_id}:interview_unplaced"
    assert "Acme Example" in note.title and "no job title" in note.title
    assert "Wed 2 Dec" in note.body and "add the role to track it" in note.body


async def test_acting_twice_on_an_interview_with_no_title_leaves_one_notice(js):
    row_id = await _mail(mail_kinds.INTERVIEW, employer="Acme Example", title=None,
                         sender="Pat Planner <pat@acme.example>", details=INVITE)
    async with db.session_factory()() as session:
        row = await session.get(MailMessage, row_id)
        assert await mail_act.make_from(session, OWNER, row) == mail_act.UNMATCHED
        assert await mail_act.make_from(session, OWNER, row) == mail_act.UNMATCHED
        await session.commit()
    assert len(await _unplaced_notes()) == 1


async def test_an_interview_naming_no_employer_raises_no_notice(js):
    await _mail(mail_kinds.INTERVIEW, employer=None, title=None, sender=AGENCY, details=INVITE)
    await _run()
    assert await _unplaced_notes() == []


async def test_a_confirmation_naming_an_employer_and_no_title_raises_no_notice(js):
    await _mail(mail_kinds.CONFIRMATION, employer="Acme Example", title=None,
                sender="Pat Planner <pat@acme.example>")
    await _run()
    assert await _unplaced_notes() == []
    assert len(await _unplaced_lines()) == 1


async def test_the_report_never_says_waiting_for_your_call_for_an_unplaced_interview(js):
    await _mail(mail_kinds.INTERVIEW, employer="Acme Example", title=None,
                sender="Pat Planner <pat@acme.example>", details=INVITE)
    async with db.session_factory()() as session:
        await mail_sync.match_rows(session, OWNER)
        said = await mail_sync.act_rows(session, OWNER)
        await session.commit()
    assert "waiting for your call" not in mail_sync.report_of(said)
