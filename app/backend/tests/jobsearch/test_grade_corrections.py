"""The owner corrects the grade of a duty or a preferred item as he does a required one (the accuracy plan, Q8,
2026-12-12), and every correction carries over a re-research that brings the same ask's words back. Everything is
made up."""

from app import db
from app.jobsearch.fit import scoring
from app.jobsearch.models import Opportunity
from app.jobsearch.profile import store as profile_store
from tests.builders import analysis_setup, findings, submit_findings
from tests.support import GRADED_ON, OWNER

PROVEN = {"why": "the risk working group", "from": ["b-risk"]}


def _sent(role_id, **over):
    return findings(
        role_id,
        required=[{"item": "Five years of programs", "class": "P", **PROVEN},
                  {"item": "A certification", "class": "U"}],
        preferred=[{"item": "Knows the sector", "class": "U"},
                   {"item": "Has led a team", "class": "T", **PROVEN}],
        responsibilities=[{"item": "Plan the work", "class": "U"},
                          {"item": "Report to the board", "class": "P", **PROVEN}],
        **over)


async def _researched(client, role_id) -> None:
    async with db.session_factory()() as session:  # the install grades the items: the classes are what it scores
        await profile_store.save(session, OWNER, "scoring", {"asks": [], "grade_requirements": GRADED_ON}, by="test")
        await session.commit()
    await client.post(f"/api/v1/roles/{role_id}/research")
    assert (await submit_findings(_sent(role_id)))["taken"] is True


async def _score(role_id) -> int | None:
    """The role's fit as a percent, as the page shows it."""
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id, populate_existing=True)
        return scoring.percent_of(role, scoring.bounds(await profile_store.current(session, OWNER)))


async def _role(role_id) -> Opportunity:
    async with db.session_factory()() as session:
        return await session.get(Opportunity, role_id, populate_existing=True)


def _fix(client, role_id, section, index, cls, why="I did"):
    return client.post(f"/api/v1/roles/{role_id}/requirements",
                       json={"section": section, "index": index, "class": cls, "why": why})


async def test_correcting_a_duty_changes_its_stored_class_and_the_score(client):
    role_id = (await analysis_setup())["Fabrikam"]
    await _researched(client, role_id)
    before, score = await _role(role_id), await _score(role_id)
    assert (await _fix(client, role_id, "responsibilities", 0, "P")).status_code == 200
    after = await _role(role_id)
    duty = after.analysis["responsibilities"][0]
    assert (duty["class"], duty["by"], duty["owner_why"]) == ("P", "owner", "I did")
    assert after.analysis["required"] == before.analysis["required"], "no required item was touched"
    assert await _score(role_id) != score, "the corrected duty feeds the score"


async def test_correcting_a_preferred_item_changes_its_stored_class_and_the_score(client):
    role_id = (await analysis_setup())["Fabrikam"]
    await _researched(client, role_id)
    before, score = await _role(role_id), await _score(role_id)
    assert (await _fix(client, role_id, "preferred", 0, "P")).status_code == 200
    after = await _role(role_id)
    item = after.analysis["preferred"][0]
    assert (item["class"], item["by"]) == ("P", "owner")
    assert after.analysis["responsibilities"] == before.analysis["responsibilities"]
    assert await _score(role_id) != score, "the corrected preferred item feeds the score"


async def test_an_index_past_the_section_is_refused(client):
    role_id = (await analysis_setup())["Fabrikam"]
    await _researched(client, role_id)
    assert (await _fix(client, role_id, "preferred", 9, "P")).status_code in (404, 422)
    assert (await _fix(client, role_id, "nonsense", 0, "P")).status_code in (404, 422)


async def test_every_correction_carries_over_a_re_research_that_brings_the_same_words_back(client):
    role_id = (await analysis_setup())["Fabrikam"]
    await _researched(client, role_id)
    for section, index, cls in (("required", 1, "P"), ("preferred", 0, "P"), ("responsibilities", 0, "T")):
        assert (await _fix(client, role_id, section, index, cls, f"my {section}")).status_code == 200
    assert (await client.post(f"/api/v1/roles/{role_id}/research")).json()["again"] is True
    # The new research words one item differently and lists the others in another order.
    await submit_findings(findings(
        role_id,
        required=[{"item": "a certification", "class": "U"},
                  {"item": "Five years of programs", "class": "P", **PROVEN}],
        preferred=[{"item": "Has led a team", "class": "T", **PROVEN}, {"item": "Knows  the sector", "class": "U"}],
        responsibilities=[{"item": "Report to the board", "class": "P", **PROVEN},
                          {"item": "Plan the work", "class": "U"},
                          {"item": "A new duty", "class": "U"}]))
    a = (await _role(role_id)).analysis
    assert [(r["item"], r["class"], r.get("by")) for r in a["required"]] == [
        ("a certification", "P", "owner"), ("Five years of programs", "P", "analyst")]
    assert [(r["item"], r["class"], r.get("by")) for r in a["preferred"]] == [
        ("Has led a team", "T", "analyst"), ("Knows  the sector", "P", "owner")]
    assert [(r["item"], r["class"], r.get("by")) for r in a["responsibilities"]] == [
        ("Report to the board", "P", "analyst"), ("Plan the work", "T", "owner"), ("A new duty", "U", "analyst")]
    assert a["responsibilities"][1]["owner_why"] == "my responsibilities"
