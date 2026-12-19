"""A Proven grade quotes the master and names nothing missing (the owner's accuracy plan, 2026-12-12; docs/PRD.md
24.15d). Every P and T item sends `shown` (words from a cited master line, checked by code) and `missing` (what the
ask names that the cited lines do not show; "none" for a P). Code grades a P that names something missing as T, and a
quote that is not in the cited line is sent back, then graded one class down. An analysis kept without the fields keeps
its grades. Every name and sentence is made up."""

import uuid

from app import db
from app.jobsearch.models import Opportunity
from app.jobsearch.research import analysis
from tests.builders import analysis_setup, findings, submit_findings
from tests.support import OWNER

#: The master line `b-risk` says "Led the risk working group across client engagements".
GOOD = {"item": "Led groups", "class": "P", "why": "the working group", "from": ["b-risk"],
        "shown": "Led the risk working group", "missing": "none"}


async def _waiting() -> uuid.UUID:
    ids = await analysis_setup()
    async with db.session_factory()() as session:
        await analysis.start(session, OWNER, await session.get(Opportunity, ids["Fabrikam"]))
        await session.commit()
    return ids["Fabrikam"]


async def _role(role_id: uuid.UUID) -> Opportunity:
    async with db.session_factory()() as session:
        return await session.get(Opportunity, role_id)


async def test_a_proven_item_that_names_something_missing_is_graded_transferable_by_code(js):
    role_id = await _waiting()
    item = {**GOOD, "missing": "an enterprise-wide scope"}
    assert (await submit_findings(findings(role_id, required=[item])))["taken"] is True
    kept = (await _role(role_id)).analysis["required"][0]
    assert kept["class"] == "T"
    assert kept["demoted_from"] == "P"
    assert "enterprise-wide scope" in kept["demoted_why"] and kept["demoted_why"].startswith("graded by code")


async def test_a_proven_item_that_shows_its_words_and_misses_nothing_stays_proven(js):
    role_id = await _waiting()
    item = {**GOOD, "shown": "  led THE risk\nworking group "}  # whitespace and case do not matter
    assert (await submit_findings(findings(role_id, required=[item])))["taken"] is True
    kept = (await _role(role_id)).analysis["required"][0]
    assert kept["class"] == "P" and "demoted_from" not in kept


async def test_a_quote_that_is_not_in_the_cited_line_is_sent_back_to_be_fixed(js):
    role_id = await _waiting()
    reply = await submit_findings(findings(role_id, required=[{**GOOD, "shown": "Ran the whole company"}]))
    assert reply["taken"] is False and "shown" in reply["reason"]
    fixed = await submit_findings(findings(role_id, required=[GOOD]))
    assert fixed["taken"] is True
    assert (await _role(role_id)).analysis["required"][0]["class"] == "P"


async def test_a_quote_that_stays_wrong_after_the_tries_grades_the_item_one_class_down(js):
    role_id = await _waiting()
    bad = {**GOOD, "shown": "Ran the whole company"}
    replies = [await submit_findings(findings(role_id, required=[bad])) for _ in range(analysis.MAX_REFUSALS)]
    assert [r["taken"] for r in replies] == [False] * (analysis.MAX_REFUSALS - 1) + [True]
    kept = (await _role(role_id)).analysis["required"][0]
    assert kept["class"] == "T" and kept["demoted_from"] == "P"
    assert "not in the master line" in kept["demoted_why"]


async def test_a_transferable_item_with_a_wrong_quote_is_graded_unproven_after_the_tries(js):
    role_id = await _waiting()
    bad = {**GOOD, "class": "T", "shown": "Ran the whole company", "missing": "scale"}
    for _ in range(analysis.MAX_REFUSALS):
        await submit_findings(findings(role_id, required=[bad]))
    kept = (await _role(role_id)).analysis["required"][0]
    assert (kept["class"], kept["from"], kept["demoted_from"]) == ("U", [], "T")


async def test_an_item_with_no_shown_or_missing_is_sent_back(js):
    role_id = await _waiting()
    plain = {**GOOD, "shown": None, "missing": None}  # the builders fill a missing key, not an explicit None
    reply = await submit_findings(findings(role_id, required=[plain]))
    assert reply["taken"] is False and "`shown`" in reply["reason"] and "`missing`" in reply["reason"]


async def test_an_analysis_kept_before_the_fields_existed_reads_with_its_grades(js):
    role_id = await _waiting()
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        role.analysis = {"required": [{"item": "Old", "class": "P", "from": ["b-risk"], "why": "x", "by": "analyst"}],
                         "preferred": [], "responsibilities": []}
        await session.commit()
    kept = (await _role(role_id)).analysis["required"][0]
    assert kept["class"] == "P" and "shown" not in kept and "demoted_from" not in kept


async def test_an_item_graded_unproven_after_a_wrong_quote_keeps_no_years_numbers(js):
    role_id = await _waiting()
    bad = {**GOOD, "class": "T", "shown": "Ran the whole company", "missing": "scale",
           "years_asked": 5, "years_have": 3}
    for _ in range(analysis.MAX_REFUSALS):
        await submit_findings(findings(role_id, required=[bad]))
    kept = (await _role(role_id)).analysis["required"][0]
    assert kept["class"] == "U" and kept["from"] == []
    assert "years_asked" not in kept and "years_have" not in kept, "a U cites no line, so no years rest on one"
