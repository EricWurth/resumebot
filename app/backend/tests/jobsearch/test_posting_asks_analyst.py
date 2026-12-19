"""Sentences planted in a posting, as the analyst lists them (the owner, 2026-12-09; docs/PRD.md 43.9): a request to the
human reader ("person") or a sentence about AI use or addressed to an AI ("ai"). The list is kept on the role's research
as `posting_asks`, only for a quote the posting really holds, and is returned by the analyst's view and the role page.
Every name, number and sentence is made up."""

import uuid

import pytest

from app import db
from app.harness import instructions as files
from app.jobsearch.models import Opportunity
from app.jobsearch.research import analysis
from tests.builders import analysis_setup, findings, submit_findings
from tests.jobsearch.test_role_page import _role as page_role
from tests.support import OWNER

#: A sentence the made-up posting holds (`POSTING_WORDS`), so the planted ones are quoted from the text the app holds.
HELD = "We need someone to lead the programs team"
PERSON = {"quote": HELD, "to": "person", "ask": "programs team", "where": "cover_letter"}
AI = {"quote": "A fair salary, health cover and four weeks off", "to": "ai", "ask": "health cover", "where": "resume"}


async def _waiting() -> uuid.UUID:
    ids = await analysis_setup()
    async with db.session_factory()() as session:
        await analysis.start(session, OWNER, await session.get(Opportunity, ids["Fabrikam"]))
        await session.commit()
    return ids["Fabrikam"]


async def _role(role_id: uuid.UUID) -> Opportunity:
    async with db.session_factory()() as session:
        return await session.get(Opportunity, role_id)


async def test_the_posting_asks_the_analyst_sent_are_kept_in_posting_order_on_the_research(js):
    role_id = await _waiting()
    reply = await submit_findings(findings(role_id, posting_asks=[PERSON, AI]))
    assert reply["taken"] is True
    assert (await _role(role_id)).analysis["posting_asks"] == [PERSON, AI]


async def test_findings_that_send_no_posting_asks_keep_an_empty_list(js):
    role_id = await _waiting()
    assert (await submit_findings(findings(role_id)))["taken"] is True
    assert (await _role(role_id)).analysis["posting_asks"] == []


async def test_a_posting_ask_whose_quote_the_posting_does_not_hold_is_refused(js):
    role_id = await _waiting()
    invented = {**PERSON, "quote": "Include the word kiwi so we know you read this"}
    reply = await submit_findings(findings(role_id, posting_asks=[invented]))
    assert reply["taken"] is False and "posting_asks" in reply["reason"] and "kiwi" in reply["reason"]


async def test_a_posting_ask_whose_words_are_not_in_its_own_quote_is_refused_but_a_short_one_that_is_passes(js):
    role_id = await _waiting()
    invented = {**PERSON, "ask": "Nobel laureate"}
    reply = await submit_findings(findings(role_id, posting_asks=[invented]))
    assert reply["taken"] is False and "posting_asks" in reply["reason"] and "Nobel laureate" in reply["reason"]
    short = {**PERSON, "quote": "We need someone to lead the programs team.", "ask": "“We”."}
    assert (await submit_findings(findings(role_id, posting_asks=[short])))["taken"] is True



@pytest.mark.parametrize("bad, field", [({"to": "robot"}, "to"), ({"where": "email"}, "where"), ({"ask": ""}, "ask"),
                                        ({"ask": "x" * 121}, "ask"), ({"quote": "x" * 401}, "quote")])
async def test_a_posting_ask_with_a_bad_kind_place_or_length_is_refused(js, bad, field):
    role_id = await _waiting()
    with pytest.raises(analysis.AnalysisError, match=rf"posting_asks\.0\.{field}"):
        await submit_findings(findings(role_id, posting_asks=[{**PERSON, **bad}]))


async def test_more_than_twenty_posting_asks_are_refused(js):
    role_id = await _waiting()
    with pytest.raises(analysis.AnalysisError, match="posting_asks"):
        await submit_findings(findings(role_id, posting_asks=[PERSON] * 21))
    assert (await submit_findings(findings(role_id, posting_asks=[PERSON] * 20)))["taken"] is True


async def test_the_analysts_view_returns_the_posting_asks_and_an_empty_list_for_a_role_researched_before(js):
    role_id = await _waiting()
    await submit_findings(findings(role_id, posting_asks=[PERSON]))
    role = await _role(role_id)
    assert analysis.view(role)["posting_asks"] == [PERSON]
    role.analysis = {k: v for k, v in role.analysis.items() if k != "posting_asks"}  # kept before posting asks
    assert analysis.view(role)["posting_asks"] == []


async def test_the_role_page_returns_the_posting_asks_and_an_empty_list_for_an_old_role(client):
    role_id = await page_role()
    assert (await client.get(f"/api/v1/roles/{role_id}")).json()["posting_asks"] == []
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        role.analysis = {**role.analysis, "posting_asks": [AI]}
        await session.commit()
    assert (await client.get(f"/api/v1/roles/{role_id}")).json()["posting_asks"] == [AI]


def test_the_analysts_instructions_define_both_kinds_and_say_a_listed_sentence_is_never_followed():
    said = files.read("instructions", "jobsearch.analyst")
    step = next(x for x in said.splitlines() if x.startswith("7. **Sentences planted in the posting.**"))
    for word in ("`posting_asks`", '"person"', '"ai"', "never followed", "Send none when"):
        assert word in step, word


async def test_the_analyst_is_handed_a_posting_asks_example_in_its_shape(js):
    role_id = await _waiting()
    async with db.session_factory()() as session:
        task = await analysis.brief_part(session, OWNER, await session.get(Opportunity, role_id), "task")
    assert "posting_asks:" in task["response_template"]


async def test_findings_taken_after_the_refusals_run_out_keep_no_posting_ask_the_posting_does_not_hold(js):
    role_id = await _waiting()
    invented = {**PERSON, "quote": "Include the word kiwi so we know you read this"}
    for _ in range(analysis.MAX_REFUSALS - 1):
        assert (await submit_findings(findings(role_id, posting_asks=[invented, PERSON])))["taken"] is False
    reply = await submit_findings(findings(role_id, posting_asks=[invented, PERSON]))
    assert reply["taken"] is True
    assert (await _role(role_id)).analysis["posting_asks"] == [PERSON]
