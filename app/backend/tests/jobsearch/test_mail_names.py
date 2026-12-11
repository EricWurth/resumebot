"""A name counts only where it stands as the employer (`mail/match.py`, docs/PRD.md 14.5): the sender, the employer the
model read (`employer_said`), or the company slot of the text; not a word inside a product name, a job title or a job
system's own name. A mail that names a whole job title which no candidate shares any of raises no decision.
Pure code, no database: made-up employers, roles and senders."""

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

#: A known job system (it sends mail from its own domain), and a staffing agency (no one's own domain).
JOB_SYSTEM, AGENCY = "tenantonemail.test", "staffing-agency.example"


def seen(address: str, subject: str, *, name: str = "Recruiter", text: str = "") -> Seen:
    return Seen(sender_key=sender_key(address), sender_name=name, subject=subject, day=date(2026, 11, 23), text=text,
                bulk=False, address=address)


def candidate(company: str, title: str, *, aliases: tuple[str, ...] = (),
              status: str = stages.FIRST_IMPRESSION) -> mail_match.Candidate:
    role = Opportunity(id=uuid.uuid4(), owner="o", slug=f"{company}-{title}", company=company, title=title, fit=3,
                       origin="scout", match_key=f"{company}|{title}".lower(), status=status)
    return mail_match.Candidate(role, go_mail.employer_names([company], list(aliases)), frozenset())


def offered(found: mail_match.Match) -> list[uuid.UUID]:
    return [r.id for r in ([found.role] if found.role is not None else found.candidates)]


def test_a_one_word_alias_inside_a_product_name_is_not_the_employer_the_model_read():
    acme = candidate("Acme Computing", "Programs Lead", aliases=("AC",))
    mail = seen(f"jobs@{AGENCY}", "AC Teams Interview for Pat Doe - Programs Lead - Zed")
    found = mail_match.match(mail, [acme], mail_kinds.INTERVIEW, employer_said="Zed", title_said="Programs Lead")
    assert offered(found) == []


def test_the_employer_the_model_read_is_offered_when_a_product_name_holds_another_employers_alias():
    acme = candidate("Acme Computing", "Programs Lead", aliases=("AC",))
    zed = candidate("Zed", "Enablement Lead")
    mail = seen(f"jobs@{AGENCY}", "AC Teams Interview for Pat Doe - Programs Lead - Zed")
    found = mail_match.match(mail, [acme, zed], mail_kinds.INTERVIEW, employer_said="Zed", title_said="Programs Lead")
    assert offered(found) == [zed.role.id]


def test_an_employer_named_by_one_common_word_is_not_offered_for_mail_from_another_employers_recruiters():
    talent = candidate("Talent", "Analyst")
    mail = seen(f"jobs@{AGENCY}", "Your application: Analyst", name="Zed Talent Acquisition",
                text="Talent Acquisition team at Zed. Analyst")
    found = mail_match.match(mail, [talent], mail_kinds.REJECTION, employer_said="Zed", title_said="Analyst")
    assert offered(found) == []


def test_a_job_systems_own_name_is_not_an_employer_that_carries_that_name():
    system, zed = candidate("Tenantone", "Analyst"), candidate("Zed", "Analyst")
    mail = seen(f"no-reply@{JOB_SYSTEM}", "Your application to Zed", name="Tenantone",
                text="Thanks for applying to Zed.")
    found = mail_match.match(mail, [system, zed], mail_kinds.CONFIRMATION, employer_said="Zed", title_said="Analyst")
    assert offered(found) == [zed.role.id]


@pytest.mark.parametrize("said", ["Cinemaco", None])
def test_a_name_inside_the_title_the_model_read_is_not_the_employer_whether_or_not_an_employer_was_read(said):
    vendor = candidate("Vendorco", "Analyst")
    title = "Director, Operations (Vendorco Transformation)"
    mail = seen(f"no-reply@{JOB_SYSTEM}", f"{title} - update on your application", name="Tenantone")
    found = mail_match.match(mail, [vendor], mail_kinds.REJECTION, employer_said=said, title_said=title)
    assert offered(found) == []


@pytest.mark.parametrize("kind", [mail_kinds.REJECTION, mail_kinds.CONFIRMATION])
def test_a_mail_naming_a_whole_title_that_no_candidate_shares_raises_no_decision(kind):
    sales, ops = candidate("Globex", "Sales Manager"), candidate("Globex", "Operations Analyst")
    mail = seen(f"no-reply@{JOB_SYSTEM}", "Globex - update on your application: Chief Pastry Officer", name="Globex")
    found = mail_match.match(mail, [sales, ops], kind, employer_said="Globex", title_said="Chief Pastry Officer")
    assert offered(found) == []


def test_a_mail_naming_a_title_that_a_candidate_shares_part_of_still_asks():
    sales, ops = candidate("Globex", "Sales Manager"), candidate("Globex", "Operations Analyst")
    mail = seen(f"no-reply@{JOB_SYSTEM}", "Globex - update on your application: Regional Sales Director",
                name="Globex")
    found = mail_match.match(mail, [sales, ops], mail_kinds.REJECTION, employer_said="Globex",
                             title_said="Regional Sales Director")
    assert sales.role.id in offered(found)


def test_without_what_the_model_read_a_match_is_as_before():
    acme = candidate("Acme Computing", "Programs Lead", aliases=("AC",))
    mail = seen(f"jobs@{AGENCY}", "AC Teams Interview - Programs Lead")
    assert offered(mail_match.match(mail, [acme], mail_kinds.INTERVIEW)) == [acme.role.id]


async def test_match_rows_hands_the_model_read_employer_and_title_to_the_match(monkeypatch):
    from types import SimpleNamespace

    from app.jobsearch.mail import sync as mail_sync

    row = SimpleNamespace(kind=mail_kinds.INTERVIEW, employer_said="Zed", title_said="Programs Lead", details=None,
                          role_id=None, id=0)
    given: dict = {}

    class Scalars:
        def all(self):
            return [row]

    class Session:
        async def scalars(self, _query):
            return Scalars()

        async def scalar(self, _query):  # the open decision of a mail asked earlier: none
            return None

        async def flush(self):
            return None

        def in_nested_transaction(self):  # the double holds a transaction: the reads stay in it, as in a process step
            return False

        def in_transaction(self):
            return True

    async def no_candidates(_session, _owner):
        return []

    def spy(_seen, _candidates, _kind=None, **said):
        given.update(said)
        return mail_match.Match(None, [], False)

    monkeypatch.setattr(mail_sync.mail_match, "candidates_of", no_candidates)
    monkeypatch.setattr(mail_sync.mail_act, "seen_of", lambda _row: None)
    monkeypatch.setattr(mail_sync.mail_match, "match", spy)
    await mail_sync.match_rows(Session(), "o")  # type: ignore[arg-type]
    assert given == {"employer_said": "Zed", "title_said": "Programs Lead"}
