"""An interview or an offer that names no whole job title acts only on a role the owner applied to, and a mail's sender
finds the role an earlier mail of its own made (docs/PRD.md 14.5/14.6; the owner, 2026-12-07: a placing firm's mail
moved a scouted role the owner never applied to). Made-up employers, roles and senders only."""

import uuid
from datetime import UTC, date, datetime

import pytest

from app import db
from app.jobsearch import stages
from app.jobsearch.mail import kinds as mail_kinds
from app.jobsearch.mail import match as mail_match
from app.jobsearch.mail import reader as go_mail
from app.jobsearch.models import ORIGIN_EMAIL, MailMessage, Opportunity
from app.mailmine.message import Seen, sender_key
from tests.jobsearch.made_up_sites_b import made_up_boards, made_up_mail  # noqa: F401 (used through pytestmark)
from tests.support import OWNER

pytestmark = pytest.mark.usefixtures("made_up_mail")

GLOBEX = "Globex Corporation"
INTERVIEW, OFFER = mail_kinds.INTERVIEW, mail_kinds.OFFER


def seen(address: str = "recruiter@globex-staffing.test", subject: str = "Next steps", text: str = "") -> Seen:
    return Seen(sender_key=sender_key(address), sender_name="Globex Corporation", subject=subject,
                day=date(2026, 12, 7), text=text, bulk=False, address=address)


def candidate(title: str, status: str, *, opened: bool = False, applied_before: bool = False,
              senders: frozenset[str] = frozenset(), origin: str = "scout",
              domains: frozenset[str] = frozenset({"globex-staffing.test"})) -> mail_match.Candidate:
    role = Opportunity(id=uuid.uuid4(), owner="o", slug=f"globex-{title}", company=GLOBEX, title=title, fit=3,
                       origin=origin, match_key=f"globex|{title}".lower(), status=status,
                       go_opened_at=datetime(2026, 12, 3, tzinfo=UTC) if opened else None)
    return mail_match.Candidate(role, go_mail.employer_names([GLOBEX]), domains, applied_before=applied_before,
                                mail_senders=senders)


@pytest.mark.parametrize("kind", [INTERVIEW, OFFER])
@pytest.mark.parametrize("status", [stages.LANDING_ZONE, stages.FOLLOWUP_NEEDED, stages.FIRST_IMPRESSION,
                                    stages.READY_TO_LAUNCH, stages.GONE_QUIET])
def test_a_mail_naming_no_title_does_not_move_the_only_role_at_the_employer_when_the_owner_never_applied(kind, status):
    only = candidate("Sales Manager", status)
    found = mail_match.match(seen(text="Globex Corporation would like to talk."), [only], kind=kind)
    assert found.role is None and found.candidates == [only.role]


@pytest.mark.parametrize("kind", [INTERVIEW, OFFER])
@pytest.mark.parametrize("make", [
    lambda: candidate("Sales Manager", stages.APPLIED),
    lambda: candidate("Sales Manager", stages.ACTIVE_DISCUSSION),
    lambda: candidate("Sales Manager", stages.GONE_QUIET, applied_before=True),
    lambda: candidate("Sales Manager", stages.SECOND_IMPRESSION, opened=True),
])
def test_a_mail_naming_no_title_finds_the_one_role_the_owner_applied_to(kind, make):
    applied = make()
    other = candidate("Analyst", stages.FOLLOWUP_NEEDED)
    assert mail_match.match(seen(), [applied, other], kind=kind).role is applied.role


@pytest.mark.parametrize("kind", [INTERVIEW, OFFER])
def test_a_mail_naming_no_title_asks_when_two_roles_applied_to_could_be_meant(kind):
    a, b = candidate("Sales Manager", stages.APPLIED), candidate("Analyst", stages.ACTIVE_DISCUSSION)
    found = mail_match.match(seen(), [a, b, candidate("Clerk", stages.LANDING_ZONE)], kind=kind)
    assert found.role is None and found.candidates == [a.role, b.role]


def test_a_mail_that_names_a_whole_title_still_finds_that_role_though_never_applied_to():
    role = candidate("Sales Manager", stages.LANDING_ZONE)
    found = mail_match.match(seen(text="Globex Corporation: the Sales Manager role"), [role], kind=INTERVIEW,
                             title_said="Sales Manager")
    assert found.role is role.role


@pytest.mark.parametrize("kind", [INTERVIEW, OFFER])
def test_a_placing_firms_mail_finds_the_role_an_earlier_mail_of_its_own_made(kind):
    """The firm is not the role's employer (the client is): the sender is what ties the mail to the role."""
    client = candidate("Data Lead", stages.ACTIVE_DISCUSSION, senders=frozenset({"globex-staffing.test"}),
                       origin=ORIGIN_EMAIL, domains=frozenset())
    client.role.company = "Initech"
    client.names = go_mail.employer_names(["Initech"])
    scouted = candidate("Sales Manager", stages.LANDING_ZONE)
    found = mail_match.match(seen(text="The client has an offer ready."), [scouted, client], kind=kind,
                             employer_said="Globex Staffing")
    assert found.role is client.role


def test_a_sender_that_made_two_roles_finds_neither():
    a = candidate("Data Lead", stages.ACTIVE_DISCUSSION, senders=frozenset({"globex-staffing.test"}))
    b = candidate("Data Analyst", stages.APPLIED, senders=frozenset({"globex-staffing.test"}))
    found = mail_match.match(seen(), [a, b], kind=OFFER, employer_said="Globex Staffing")
    assert found.role is None


async def test_candidates_carry_the_senders_of_the_mails_that_made_their_role(js):
    async with db.session_factory()() as session:
        made = Opportunity(owner=OWNER, slug="made", company="Initech", title="Data Lead", origin=ORIGIN_EMAIL,
                           status=stages.ACTIVE_DISCUSSION, match_key="initech|data lead")
        scouted = Opportunity(owner=OWNER, slug="scouted", company="Initech", title="Clerk", origin="scout",
                              status=stages.LANDING_ZONE, match_key="initech|clerk")
        session.add_all([made, scouted])
        await session.flush()
        for role_id, key in ((made.id, "globex-staffing.test"), (scouted.id, "other.test")):
            session.add(MailMessage(owner=OWNER, message_key=str(uuid.uuid4()), sender="x", subject="s",
                                    day=date(2026, 12, 7), state="classed", sender_key=key, kind=INTERVIEW,
                                    role_id=role_id))
        await session.commit()
        got = {c.role.slug: c.mail_senders for c in await mail_match.candidates_of(session, OWNER)}
    assert got == {"made": frozenset({"globex-staffing.test"}), "scouted": frozenset()}


@pytest.mark.parametrize("kind", [INTERVIEW, OFFER])
def test_a_placing_firms_mail_naming_another_title_does_not_find_the_role_it_made(kind):
    client = candidate("Data Lead", stages.ACTIVE_DISCUSSION, senders=frozenset({"globex-staffing.test"}),
                       origin=ORIGIN_EMAIL, domains=frozenset())
    client.role.company = "Initech"
    client.names = go_mail.employer_names(["Initech"])
    found = mail_match.match(
        seen(text="Our client Umbrella wants to interview you for the Warehouse Supervisor role."), [client],
        kind=kind, employer_said="Umbrella", title_said="Warehouse Supervisor")
    assert found.role is None


async def test_candidates_carry_only_the_sender_of_the_mail_that_made_their_role(js):
    async with db.session_factory()() as session:
        made = Opportunity(owner=OWNER, slug="made", company="Initech", title="Data Lead", origin=ORIGIN_EMAIL,
                           status=stages.ACTIVE_DISCUSSION, match_key="initech|data lead")
        session.add(made)
        await session.flush()
        for day, key in ((date(2026, 12, 1), "globex-staffing.test"), (date(2026, 12, 5), "initech.test")):
            session.add(MailMessage(owner=OWNER, message_key=str(uuid.uuid4()), sender="x", subject="s", day=day,
                                    state="classed", sender_key=key, kind=INTERVIEW, role_id=made.id))
        await session.commit()
        got = {c.role.slug: c.mail_senders for c in await mail_match.candidates_of(session, OWNER)}
    assert got == {"made": frozenset({"globex-staffing.test"})}
