"""The posting's duty bullets are numbered for the analyst, who answers each once (N allowed), and code writes the words
from the number (the owner, accuracy plan go, 2026-12-12; docs/PRD.md 26.12). An incomplete answer is asked for once;
after that the analysis is accepted as it is, the role keeps its number and the count of duties not graded is stored and
shown on the card. Every name, number and sentence is made up."""

import uuid

from app import db
from app.jobsearch.models import Opportunity
from app.jobsearch.pipeline import row as role_row
from app.jobsearch.research import analysis
from tests.builders import analysis_setup, findings, submit_findings
from tests.support import OWNER

POSTING = """Programs Lead

About the job
We need someone to lead the programs team and keep the books in order.

Responsibilities
- Draft the quarterly plan with each team
- Keep the plan's budget current
- Report plan status to the steering group

Requirements
- Five years of programs experience
- A bachelor's degree

What we offer
A fair salary, health cover and four weeks off. Apply on our own site.

About us
""" + "We are a small team that builds programs for the public good. " * 6
REQUIRED = [{"line": 1, "class": "P", "from": ["b-risk"], "why": "the risk working group"}, {"line": 2, "class": "U"}]


def _duty(line, cls="U", **more):
    return {"line": line, "class": cls, **more}


async def _waiting(text: str = POSTING) -> uuid.UUID:
    ids = await analysis_setup(text)
    async with db.session_factory()() as session:
        await analysis.start(session, OWNER, await session.get(Opportunity, ids["Fabrikam"]))
        await session.commit()
    return ids["Fabrikam"]


async def _role(role_id) -> Opportunity:
    async with db.session_factory()() as session:
        return await session.get(Opportunity, role_id, populate_existing=True)


async def test_the_task_numbers_the_duty_bullets_with_their_heading(js):
    role_id = await _waiting()
    async with db.session_factory()() as session:
        task = await analysis.brief_part(session, OWNER, await session.get(Opportunity, role_id), "task")
    assert task["duty_lines"]["duties"] == [
        {"line": 1, "group": "Responsibilities", "text": "Draft the quarterly plan with each team"},
        {"line": 2, "group": "Responsibilities", "text": "Keep the plan's budget current"},
        {"line": 3, "group": "Responsibilities", "text": "Report plan status to the steering group"}]


async def test_a_posting_with_no_duty_bullets_has_no_numbered_duties(js):
    role_id = await _waiting(POSTING.replace("- Draft the quarterly plan with each team\n- Keep the plan's budget "
                                             "current\n- Report plan status to the steering group",
                                             "You will draft the quarterly plan."))
    async with db.session_factory()() as session:
        task = await analysis.brief_part(session, OWNER, await session.get(Opportunity, role_id), "task")
    assert "duty_lines" not in task


async def test_the_task_numbers_duties_written_without_bullets(js):
    role_id = await _waiting(POSTING.replace("- Draft the quarterly plan with each team\n- Keep the plan's budget "
                                             "current\n- Report plan status to the steering group",
                                             "Draft the quarterly plan with each team.\n"
                                             "Keep the plan's budget current.\n"
                                             "Report plan status to the steering group."))
    async with db.session_factory()() as session:
        task = await analysis.brief_part(session, OWNER, await session.get(Opportunity, role_id), "task")
    assert task["duty_lines"]["duties"] == [
        {"line": 1, "group": "Responsibilities", "text": "Draft the quarterly plan with each team."},
        {"line": 2, "group": "Responsibilities", "text": "Keep the plan's budget current."},
        {"line": 3, "group": "Responsibilities", "text": "Report plan status to the steering group."}]


async def test_every_duty_answered_once_is_taken_with_the_postings_words_and_none_ungraded(js):
    role_id = await _waiting()
    sent = [_duty(1), _duty(2, "N", why="a statement about the employer"), _duty(3)]
    reply = await submit_findings(findings(role_id, required=REQUIRED, responsibilities=sent))
    assert reply["taken"] is True, reply
    kept = (await _role(role_id)).analysis
    assert [(k["group"], k["item"]) for k in kept["responsibilities"]] == [
        ("Responsibilities", "Draft the quarterly plan with each team"),
        ("Responsibilities", "Keep the plan's budget current"),
        ("Responsibilities", "Report plan status to the steering group")]
    assert kept["duties_not_graded"] == 0


async def test_an_incomplete_duty_answer_is_asked_again_once_then_taken_with_the_count_stored(js):
    role_id = await _waiting()
    first = await submit_findings(findings(role_id, required=REQUIRED, responsibilities=[_duty(1)]))
    assert first["taken"] is False and "duty 2" in first["reason"] and "duty 3" in first["reason"]
    assert (await _role(role_id)).analysis_state == analysis.WAITING
    second = await submit_findings(findings(role_id, required=REQUIRED, responsibilities=[_duty(1)]))
    assert second["taken"] is True, second
    kept = (await _role(role_id)).analysis
    assert kept["duties_not_graded"] == 2
    assert [k["item"] for k in kept["responsibilities"]] == ["Draft the quarterly plan with each team"]


async def test_a_duty_answered_twice_or_outside_the_numbers_is_still_refused(js):
    role_id = await _waiting()
    twice = await submit_findings(findings(role_id, required=REQUIRED, responsibilities=[_duty(1), _duty(1), _duty(2),
                                                                                         _duty(3)]))
    assert twice["taken"] is False and "duty 1 is answered 2 times" in twice["reason"]
    outside = await submit_findings(findings(role_id, required=REQUIRED, responsibilities=[_duty(9)]))
    assert outside["taken"] is False and "duty 9" in outside["reason"]


async def test_the_card_says_how_many_duties_were_not_graded_and_none_when_all_were(js):
    role_id = await _waiting()
    await submit_findings(findings(role_id, required=REQUIRED, responsibilities=[_duty(1)]))
    await submit_findings(findings(role_id, required=REQUIRED, responsibilities=[_duty(1)]))
    async with db.session_factory()() as session:
        card = await role_row.row(session, OWNER, role_id)
    assert card["duties_not_graded"] == 2


async def test_a_fresh_try_after_the_refusals_were_cleared_asks_for_the_unanswered_duties_once_more(js):
    """Old: DUTY_ASKED outlived the refusal count (a gate's or a fresh try's clearing popped only `refused`), so the
    next try's one ask for the duties left out was skipped and the analysis taken with them ungraded. New: the ask
    belongs to the refusal cycle, so a cleared count asks again (the accuracy plan go, 2026-12-12)."""
    role_id = await _waiting()
    first = await submit_findings(findings(role_id, required=REQUIRED, responsibilities=[_duty(1)]))
    assert first["taken"] is False
    async with db.session_factory()() as session:  # what the catch-up's fresh try of a failed role does
        role = await session.get(Opportunity, role_id)
        role.analysis = {k: v for k, v in role.analysis.items() if k != "refused"}
        await session.commit()
    again = await submit_findings(findings(role_id, required=REQUIRED, responsibilities=[_duty(1)]))
    assert again["taken"] is False and "duty 2" in again["reason"], again


NO_QUALIFICATIONS = POSTING.replace(
    "Requirements\n- Five years of programs experience\n- A bachelor's degree\n\n", "")


async def test_a_posting_with_no_qualifications_takes_its_duties_by_number_as_the_required_items(js):
    """Old: the task numbered the duties (`duty_lines`) but a duty sent as a required stand-in with its `line` was
    refused ("the posting has no required lines"), and one in `responsibilities` was refused too once any stand-in was
    sent. New: the numbers mean the same on both paths, and the app writes the duty's own words (the accuracy plan go,
    2026-12-12)."""
    assert "Requirements" not in NO_QUALIFICATIONS
    role_id = await _waiting(NO_QUALIFICATIONS)
    out_of_range = await submit_findings(findings(role_id, required=[{"line": 9, "class": "U", "from_duties": True}]))
    assert out_of_range["taken"] is False and "duty 9" in out_of_range["reason"]
    stood = [{"line": 1, "class": "U", "from_duties": True}, {"line": 2, "class": "U", "from_duties": True}]
    reply = await submit_findings(findings(role_id, required=stood, responsibilities=[_duty(3)]))
    assert reply["taken"] is True, reply
    kept = (await _role(role_id)).analysis
    assert [r["item"] for r in kept["required"]] == ["Draft the quarterly plan with each team",
                                                     "Keep the plan's budget current"]
    assert all(r["from_duties"] for r in kept["required"])
    assert [r["item"] for r in kept["responsibilities"]] == ["Report plan status to the steering group"]
