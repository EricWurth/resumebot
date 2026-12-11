"""A mail of the kinds that act on the owner's own application (an interview, a confirmation, an offer) that names an
employer with exactly one role in play whose title holds every meaningful word of the title read is about that role,
whoever sent it (`mail/match.py`, docs/PRD.md 14.5; the owner, 2026-12-01: "it literally says in the email what role its
about"). A rejection keeps the stricter rules: a wrong one ends a role. Made-up employer, titles and sender; no mailbox,
no model."""

import uuid
from datetime import date

import pytest

from app import db
from app.jobsearch import stages
from app.jobsearch.mail import kinds as mail_kinds
from app.jobsearch.mail import match as mail_match
from app.jobsearch.mail import reader as go_mail
from app.jobsearch.models import MailMessage, Opportunity
from app.mailmine.message import Seen, sender_key
from tests.jobsearch.made_up_sites_b import made_up_boards, made_up_mail  # noqa: F401 (used through pytestmark)
from tests.jobsearch.test_mail_rematch import _asked_mail, _employer_with, _rematch  # pyright: ignore[reportPrivateUsage]

pytestmark = pytest.mark.usefixtures("made_up_mail")

AGENCY = "recruiter@agency.example"
EMPLOYER = "Acme Example"


def seen(subject: str = "Interview request", text: str = "", address: str = AGENCY) -> Seen:
    return Seen(sender_key=sender_key(address), sender_name="Recruiter", subject=subject, day=date(2026, 12, 1),
                text=text or f"We would like to speak to you about the Planner role at {EMPLOYER}.", bulk=False,
                address=address)


def candidate(title: str, status: str = stages.APPLIED) -> mail_match.Candidate:
    role = Opportunity(id=uuid.uuid4(), owner="o", slug=f"acme-{title}", company=EMPLOYER, title=title, fit=3,
                       origin="scout", match_key=f"{EMPLOYER}|{title}".lower(), status=status)
    return mail_match.Candidate(role, go_mail.employer_names([EMPLOYER]), frozenset(),
                                in_play=status in mail_match.IN_PLAY)


def read(kind: str, roles: list[mail_match.Candidate], *, mail: Seen | None = None, title: str = "Planner"):
    return mail_match.match(mail or seen(), roles, kind, employer_said=EMPLOYER, title_said=title)


@pytest.mark.parametrize("kind", [mail_kinds.INTERVIEW, mail_kinds.CONFIRMATION, mail_kinds.OFFER])
def test_the_one_role_whose_title_holds_every_word_read_is_the_mails_whoever_sent_it(kind):
    role = candidate("Example Dept Planner")
    found = read(kind, [role])
    assert found.role is role.role and not found.unverified


def test_a_rejection_of_the_same_shape_still_only_asks():
    role = candidate("Example Dept Planner")
    found = read(mail_kinds.REJECTION, [role])
    assert found.role is None and found.unverified and found.candidates == [role.role]


def test_two_roles_whose_titles_both_hold_the_words_are_not_guessed_between():
    one, two = candidate("Example Dept Planner"), candidate("Planner Operations Lead")
    found = read(mail_kinds.INTERVIEW, [one, two])
    assert found.role is None and set(found.candidates) == {one.role, two.role}


def test_a_role_lacking_a_meaningful_word_of_the_title_read_is_not_taken():
    role = candidate("Example Dept Analyst")
    found = read(mail_kinds.INTERVIEW, [role], title="Senior Planner")
    assert found.role is None


@pytest.mark.parametrize("status", [stages.GATED_OUT, stages.REJECTED])
def test_a_role_out_of_play_is_not_taken_by_this_rule(status):
    role = candidate("Example Dept Planner", status)
    found = read(mail_kinds.INTERVIEW, [role])
    assert found.role is None


def test_a_job_boards_digest_that_speaks_of_no_application_is_unchanged():
    role = candidate("Example Dept Planner")
    digest = seen("Jobs picked for you", text=f"Planner at {EMPLOYER} and more.", address="alerts@boardone.test")
    found = read(mail_kinds.INTERVIEW, [role], mail=digest)
    assert found.role is None


async def test_the_open_decision_rematch_carries_such_a_mail_out(js):
    employer, (role,) = await _employer_with(("Example Dept Planner", stages.APPLIED))
    row = await _asked_mail([role], sender=AGENCY, title_said="Planner", unverified=True)
    await _rematch()
    async with db.session_factory()() as session:
        done = await session.get(MailMessage, row)
        assert done.role_id == role and (await session.get(Opportunity, role)).status == stages.ACTIVE_DISCUSSION
