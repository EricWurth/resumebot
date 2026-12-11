"""Pins what the mail matcher does today with an agency's interview mail and a role whose title is shorter or longer
than the one the mail names (`mail/match.py`, docs/PRD.md 14.5, 57.4). These are guards, not wishes: owner Q3
(answered yes on 2026-12-01) changes shape (b) in a later lane, which then edits its test here. Pure code, no
database; synthetic employer, title and sender only."""

import uuid
from datetime import date

import pytest

from app.jobsearch import stages
from app.jobsearch.mail import kinds as mail_kinds
from app.jobsearch.mail import match as mail_match
from app.jobsearch.mail import reader as go_mail
from app.jobsearch.models import Opportunity
from app.mailmine.message import Seen, sender_key
from tests.jobsearch.made_up_sites_b import made_up_boards, made_up_mail  # noqa: F401 (used through pytestmark)

pytestmark = pytest.mark.usefixtures("made_up_mail")

AGENCY_SENDER = "recruiter@agency.example"
EMPLOYER = "Acme Example"


def _candidate(title: str) -> mail_match.Candidate:
    role = Opportunity(id=uuid.uuid4(), owner="o", slug=f"acme-{title}", company=EMPLOYER, title=title, fit=3,
                       origin="scout", match_key=f"{EMPLOYER}|{title}".lower(), status=stages.APPLIED)
    return mail_match.Candidate(role, go_mail.employer_names([EMPLOYER]), frozenset())


def _agency_interview(title: str) -> Seen:
    return Seen(sender_key=sender_key(AGENCY_SENDER), sender_name="Recruiter", subject=f"Interview request: {title}",
                day=date(2026, 12, 1), text=f"We would like to interview you for {title} at {EMPLOYER}.", bulk=False,
                address=AGENCY_SENDER)


def test_a_short_title_role_is_sure_when_the_agencys_longer_title_holds_it():
    """Shape (a), owner Q3: the role 'Planner' (made from an earlier mail) and a later agency interview for
    'Senior Planner, Example Dept' at the same employer: the role's whole title is inside the mail's, so the mail acts
    on the short-title role (SURE), whoever sent it."""
    role = _candidate("Planner")
    mail = _agency_interview("Senior Planner, Example Dept")
    assert go_mail.match(mail, role.names, role.role.title, employer_said=EMPLOYER,
                         title_said="Senior Planner, Example Dept") == go_mail.SURE
    found = mail_match.match(mail, [role], mail_kinds.INTERVIEW, employer_said=EMPLOYER,
                             title_said="Senior Planner, Example Dept")
    assert found.role is role.role and not found.unverified


def test_a_longer_title_role_is_the_mails_when_the_agency_names_the_bare_title():
    """Shape (b), owner Q3 (2026-12-01; PRD 14.5): the owner's role 'Example Dept Planner' and an agency interview for
    the bare 'Planner': the role's whole title is not in the mail (UNSURE), but it is the one role in play whose title
    holds every word of the title read, so the interview acts on it, whoever sent it. Before: an unverified
    candidate, noted and nothing moved."""
    role = _candidate("Example Dept Planner")
    mail = _agency_interview("Planner")
    assert go_mail.match(mail, role.names, role.role.title, employer_said=EMPLOYER,
                         title_said="Planner") == go_mail.UNSURE
    found = mail_match.match(mail, [role], mail_kinds.INTERVIEW, employer_said=EMPLOYER, title_said="Planner")
    assert found.role is role.role and not found.unverified


def test_with_both_the_owners_role_and_a_made_short_title_role_in_play_the_sure_one_wins():
    """Open edge, as today: the owner's 'Example Dept Planner' and a role made from an earlier mail, 'Planner', are both
    in play and the agency says 'Planner': the whole-title (SURE) pass acts on 'Planner' first, so the owner's role is
    left as it is."""
    owners, made = _candidate("Example Dept Planner"), _candidate("Planner")
    found = mail_match.match(_agency_interview("Planner"), [owners, made], mail_kinds.INTERVIEW,
                             employer_said=EMPLOYER, title_said="Planner")
    assert found.role is made.role
