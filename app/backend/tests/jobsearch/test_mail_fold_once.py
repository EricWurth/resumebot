"""A message is folded once for all the roles it is matched against, not once for each (`mail/match.py`, `match`).
Made-up employer, titles and sender; no mailbox, no model."""

import uuid
from datetime import date

import pytest

from app import db
from app.jobsearch import stages
from app.jobsearch.mail import match as mail_match
from app.jobsearch.mail import reader as go_mail
from app.jobsearch.models import Opportunity
from app.mailmine.message import Seen, sender_key
from tests.jobsearch.made_up_sites_b import made_up_boards, made_up_mail  # noqa: F401 (used through pytestmark)
from tests.jobsearch.test_mail_rematch import _employer_with  # pyright: ignore[reportPrivateUsage]
from tests.support import OWNER

pytestmark = pytest.mark.usefixtures("made_up_mail")

MARKER = "zzfoldmarker"


def _candidates(count: int) -> list[mail_match.Candidate]:
    out = []
    for n in range(count):
        company = f"Employer{n} Example"
        role = Opportunity(id=uuid.uuid4(), owner="o", slug=f"r{n}", company=company, title=f"Planner Number{n}", fit=3,
                           origin="scout", match_key=f"{company}|{n}".lower(), status=stages.APPLIED)
        out.append(mail_match.Candidate(role, go_mail.employer_names([company]), frozenset()))
    return out


def _folds_of_the_message(monkeypatch, count: int) -> int:
    name = "fold" if hasattr(go_mail, "fold") else "_fold"
    real = getattr(go_mail, name)
    calls = []

    def counting(text):
        if MARKER in (text or ""):
            calls.append(text)
        return real(text)

    monkeypatch.setattr(go_mail, name, counting)
    seen = Seen(sender_key=sender_key("hr@mailer.example"), sender_name="Hr", subject="Interview",
                day=date(2026, 12, 1),
                text=f"{MARKER} about the Planner role at Employer3 Example", bulk=False, address="hr@mailer.example")
    mail_match.match(seen, _candidates(count), "interview", employer_said="Employer3 Example", title_said="Planner")
    return len(calls)


def test_the_message_is_folded_a_constant_number_of_times_whatever_the_roles(monkeypatch):
    few, many = _folds_of_the_message(monkeypatch, 3), _folds_of_the_message(monkeypatch, 40)
    assert many == few and many <= 2


def test_the_folded_form_agrees_with_reader_match_on_the_name_cases(monkeypatch):
    seen = Seen(sender_key=sender_key("hr@mailer.example"), sender_name="Hr", subject="Interview",
                day=date(2026, 12, 1),
                text="About the Planner Number3 role at Employer3 Example, and the Quillon team's Planner work.",
                bulk=False, address="hr@mailer.example")
    names_cases = [go_mail.employer_names(["Employer3 Example"]), go_mail.employer_names(["Other Co"]),
                   go_mail.employer_names(["Other Co"], ["Quillon"]), go_mail.employer_names(["Mailer"])]
    for names in names_cases:
        for title, said_title, said in [("Planner Number3", None, None), ("Planner Number3", "Planner Number3", None),
                                        ("Planner Other", "Planner Number3", "Employer3 Example"),
                                        ("Planner", None, "Other Co"), ("Cook", None, None)]:
            hay = go_mail.fold(f"{seen.subject} {seen.sender_name} {seen.text}")
            said_folded = go_mail.fold(said_title).strip()
            named_in = hay.replace(f" {said_folded} ", " ") if said_folded else hay
            assert go_mail.match(seen, names, title, employer_said=said, title_said=said_title) == go_mail.match_folded(
                hay, named_in, seen.sender_key, names, go_mail.fold(title), employer_said=said)


async def test_the_roles_of_one_company_and_employer_share_one_set_of_names(js):
    _, ids = await _employer_with(("Planner", stages.APPLIED), ("Analyst", stages.APPLIED), ("Cook", stages.APPLIED))
    async with db.session_factory()() as session:
        found = await mail_match.candidates_of(session, OWNER)
    mine = [c for c in found if c.role.id in ids]
    assert len(mine) == 3 and len({id(c.names) for c in mine}) == 1
    assert [c.title_folded for c in mine] == [go_mail.fold(c.role.title) for c in mine]
