"""Research that holds graded items (required, preferred or duties) is never replaced by findings that carry none, by
whichever way they come in (found 2026-12-13: 2 of 30 re-analysed roles held graded research replaced by nothing; 3.5.1
stopped it for a summary alone, this makes the rule general, docs/PRD.md 39.30). The earlier research stays with its
grades, fit and number, and keeps counting as the role's Second Impression: the role is researched again, not failed,
keeps its place, and its history says why. Findings a posting's lines refuse are refused as before, with their tries.
Findings that grade something replace as before, and a role with no graded research is handled as before. Made up."""

from datetime import UTC, datetime

from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.models import Opportunity
from app.jobsearch.research import analysis, requirement_lines
from app.models.work import TrailEvent
from tests.builders import analysis_setup, findings, made_up_words, pipeline_turn, put_in_line
from tests.support import OWNER, POSTING_WORDS

NOTES = "A note the analyst sent with no item."
#: A posting whose requirements and duties the app cuts into numbered lines.
NUMBERED = POSTING_WORDS.replace("What the job needs", "Requirements").replace("What we offer", """Responsibilities
- Run the weekly programs meeting with every team
- Keep the books of the programs team in order

What we offer""")
NOTHING = {"required": [], "preferred": [], "responsibilities": [], "notes": NOTES}


async def _fresh(role_id) -> Opportunity:
    async with db.session_factory()() as session:
        return await session.get(Opportunity, role_id, populate_existing=True)


async def _submit(role_id, **over) -> dict:
    async with db.session_factory()() as session:
        reply = await analysis.submit(session, OWNER, findings(role_id, **{**NOTHING, **over}))
        await session.commit()
    return reply


async def _kept_lines(role_id) -> list[str]:
    async with db.session_factory()() as session:
        return [e.sentence for e in (await session.scalars(select(TrailEvent).where(
            TrailEvent.link_id == role_id, TrailEvent.event == "research_kept"))).all()]


async def _researched(text: str, **graded):
    ids = await analysis_setup(text)
    role_id = ids["Fabrikam"]
    await put_in_line(role_id)
    assert (await _submit(role_id, **(graded or {"required": findings(role_id)["required"]})))["taken"] is True
    await pipeline_turn()
    await put_in_line(role_id)  # researched again
    return role_id, await _fresh(role_id)


async def test_findings_with_no_graded_item_never_replace_the_graded_research_the_role_holds(js):
    role_id, before = await _researched(POSTING_WORDS)
    assert before.analysis["required"] and before.fit is not None

    reply = await _submit(role_id)

    assert reply["taken"] is False and reply.get("kept_research") is True
    role = await _fresh(role_id)
    assert role.analysis["required"] == before.analysis["required"]
    assert role.fit == before.fit and role.fit_breakdown == before.fit_breakdown
    assert role.analysis.get("notes") == before.analysis.get("notes"), "the earlier research, not the new notes"


async def test_the_role_whose_research_was_kept_is_researched_and_its_history_says_why(js):
    role_id, _ = await _researched(POSTING_WORDS)

    await _submit(role_id)

    role = await _fresh(role_id)
    assert role.analysis_state == analysis.DONE
    assert not {"claims", "session", "runner", "refused", "handed_under", "read_next"} & set(role.analysis)
    lines = await _kept_lines(role_id)
    assert len(lines) == 1 and "kept" in lines[0] and "earlier research" in lines[0]


async def test_the_kept_research_still_counts_and_the_role_holds_its_ready_to_launch_place(js):
    role_id, before = await _researched(POSTING_WORDS)
    await pipeline_turn()

    await _submit(role_id)
    await pipeline_turn()

    role = await _fresh(role_id)
    assert analysis.counts(role) and analysis.graded_read(role)
    assert role.status == stages.READY_TO_LAUNCH and role.fit == before.fit


async def test_research_kept_is_not_out_of_date_for_the_change_it_was_asked_again_for(js):
    role_id, before = await _researched(POSTING_WORDS)
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        role.description_at = datetime.now(UTC)  # its text was saved after it was researched
        role.analysis = {**role.analysis, "handed_under": {**before.analysis_made_under, "instructions": 99}}
        await session.commit()

    await _submit(role_id)

    role = await _fresh(role_id)
    assert role.analysis_state == analysis.DONE and not analysis.is_stale(role)
    assert role.analysis_made_under["instructions"] == 99


async def test_an_older_research_that_never_counted_is_kept_and_the_role_is_not_read_round_and_round(js):
    role_id, before = await _researched(POSTING_WORDS)
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        role.analysis = {k: v for k, v in role.analysis.items() if k != analysis.DECK_READ}
        await session.commit()

    await _submit(role_id)

    role = await _fresh(role_id)
    assert role.analysis["required"] == before.analysis["required"]
    assert role.analysis_state == analysis.FAILED, "done, the deck would mark it to be read again at every turn"


async def test_findings_with_no_item_for_a_posting_with_lines_are_refused_first_and_the_research_kept_last(js):
    def unproven(numbers):
        return [{"item": "", "line": n, "class": "U"} for n in numbers]

    lines, duties = requirement_lines.split(NUMBERED), requirement_lines.duty_bullets(NUMBERED)
    assert lines and duties
    role_id, before = await _researched(NUMBERED, required=unproven(x.n for x in lines),
                                        responsibilities=unproven(range(1, len(duties) + 1)))

    first = await _submit(role_id)
    assert first["taken"] is False and first.get("tries_left") == 2 and "is not answered" in first["reason"]
    assert (await _submit(role_id)).get("tries_left") == 1
    assert (await _fresh(role_id)).analysis_state == analysis.WAITING

    assert (await _submit(role_id)).get("kept_research") is True
    role = await _fresh(role_id)
    assert role.analysis_state == analysis.DONE and "refused" not in role.analysis
    assert role.analysis["required"] == before.analysis["required"]


async def test_a_text_of_one_unbroken_line_is_kept_the_same_way(js):
    role_id, before = await _researched(" ".join(POSTING_WORDS.split()))

    reply = await _submit(role_id)

    assert reply["taken"] is False
    assert (await _fresh(role_id)).analysis["required"] == before.analysis["required"]


async def test_findings_with_a_graded_item_replace_the_research_as_before(js):
    role_id, _ = await _researched(POSTING_WORDS)

    reply = await _submit(role_id, required=[{"item": "A certification", "class": "U"}])

    assert reply["taken"] is True
    role = await _fresh(role_id)
    assert [i["item"] for i in role.analysis["required"]] == ["A certification"]
    assert role.analysis_state == analysis.DONE


async def test_a_role_with_no_graded_research_that_gets_findings_with_none_is_handled_as_before(js):
    ids = await analysis_setup(made_up_words("values", 1259))
    role_id = ids["Fabrikam"]
    await put_in_line(role_id)

    reply = await _submit(role_id)

    assert reply["taken"] is True and reply["sent_back"] is True
    assert await _kept_lines(role_id) == []
