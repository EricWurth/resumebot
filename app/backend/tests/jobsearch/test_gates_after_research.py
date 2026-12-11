"""When research is complete, the gates that could not be decided before it are checked again (the owner, 2026-10-13):
the analyst may fill a work location and way of working the role lacks (never over one it has), the role's gates run
again on all of it, and a stop names the step that answered, the research or a reader. Every name, number and sentence
is made up."""

from datetime import date

from app import db
from app.agents import roster
from app.jobsearch import stages
from app.jobsearch.fit import scoring
from app.jobsearch.gating import check as gating
from app.jobsearch.gating import sentence_gates
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import Opportunity
from app.jobsearch.profile import store as profile_store
from app.jobsearch.profile.schema import Profile
from app.jobsearch.research import analysis
from app.jobsearch.states import StopStep
from tests.builders import findings, save_documents, submit_findings
from tests.support import FIVE, OWNER, POSTING_WORDS, answered, load_profile

TODAY = date.today()
TRAVEL = {"id": "travel", "kind": "rule", "section": "responsibilities", "text": "Travel of 20% or more."}
#: Only on site in one town is accepted, so a remote role fails the work location gate.
IN_OAKFIELD = {"in_person": {"on": True, "locations": ["Oakfield"]}}
EVIDENCE = "The posting says travel is up to 40% of the year."


def kept(rule: dict, answer: str = "pass", evidence: str = "A reader's line.") -> dict:
    """An answer to this rule in its words, as a role keeps it."""
    return {"id": rule["id"], "answer": answer, "evidence": evidence, "says": rule["text"]}


async def _world(*roles: tuple[str, str, dict], other: list[dict] | None = None, **gates) -> dict[str, Opportunity]:
    """The made-up profile with only these gates, and these roles `(company, stage, fields)` at 80% each with the
    analyst: the ids by company."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, scoring=FIVE, gates={"other": other if other is not None else [TRAVEL],
                                                                 **gates})
        await save_documents(session)
        await roster.ensure_roster(session, OWNER)
        profile = await profile_store.current(session, OWNER)
        made = {}
        for company, stage, fields in roles:
            breakdown = scoring.compute(answered(), profile)
            role = Opportunity(
                owner=OWNER, slug=company.lower(), company=company, title="Programs Lead", fit=breakdown["total"],
                origin="scout", match_key=match_key(company, "Programs Lead"), status=stage, found=TODAY,
                url=f"https://jobs.example.test/{company.lower()}", fit_breakdown=breakdown,
                **{"description": POSTING_WORDS, **fields})
            session.add(role)
            made[company] = role
        await session.flush()
        for role in made.values():
            # A role off the deck is only ever researched on the owner's ask (`pipeline.stop_waiting`).
            await analysis.start(session, OWNER, role, by_owner=role.status != stages.SECOND_IMPRESSION)
        await session.commit()
        return {company: role.id for company, role in made.items()}


async def _role(role_id) -> Opportunity:
    async with db.session_factory()() as session:
        return await session.get(Opportunity, role_id, populate_existing=True)


# --- the place research finds -------------------------------------------------------------------------------------


async def test_research_fills_an_empty_place_and_way_of_working_and_the_work_location_gate_now_stops_the_role(js):
    ids = await _world(("Fabrikam", stages.SECOND_IMPRESSION, {}), location=IN_OAKFIELD)
    assert (await _role(ids["Fabrikam"])).location is None
    reply = await submit_findings(findings(ids["Fabrikam"], location="  Remote,   US ", work_mode="Remote"))
    assert reply["stage"] == stages.GATED_OUT
    role = await _role(ids["Fabrikam"])
    assert (role.location, role.move_type) == ("Remote, US", "remote"), "tidied, and in the way the role keeps it"
    assert role.screened_out_by == "location" and "Remote, US" in role.screened_out_reason


async def test_a_place_the_role_already_has_is_never_overwritten_and_one_that_says_nothing_is_not_kept(js):
    ids = await _world(
        ("Fabrikam", stages.SECOND_IMPRESSION, {"location": "Oakfield", "move_type": "onsite"}),
        ("Initech", stages.SECOND_IMPRESSION, {"move_type": "unknown"}), ("Hooli", stages.SECOND_IMPRESSION, {}),
        location=IN_OAKFIELD)
    sent = {"location": "Remote, US", "work_mode": "remote"}
    assert (await submit_findings(findings(ids["Fabrikam"], **sent)))["stage"] == stages.READY_TO_LAUNCH
    role = await _role(ids["Fabrikam"])
    assert (role.location, role.move_type) == ("Oakfield", "onsite"), "it passes the gate on its own place"
    await submit_findings(findings(ids["Initech"], work_mode="hybrid"))
    assert (await _role(ids["Initech"])).move_type == "hybrid", "an unknown way of working says nothing: filled"
    await submit_findings(findings(ids["Hooli"], location="Not stated", work_mode="unknown"))
    role = await _role(ids["Hooli"])
    assert (role.location, role.move_type) == (None, None), "a place that is no place, and no way, are left out"


# --- the step a stop names -----------------------------------------------------------------------------------------


def test_a_stop_names_the_research_when_the_analyst_answered_and_the_reader_when_a_reader_did():
    profile = Profile.model_validate({"gates": {"other": [TRAVEL]}})
    rules = gating.Rules.of(profile, today=TODAY)

    def stop(answers):
        subject = gating.Subject(company="Fabrikam", location=None, work_mode=None, comp=None, comp_min=None,
                                 comp_max=None, posted=None, found=TODAY, answers=answers)
        return gating.check(subject, rules)

    research = stop([{**kept(TRAVEL, "fail", EVIDENCE), "by": "analyst"}])
    reader = stop([kept(TRAVEL, "fail", EVIDENCE)])
    assert research is not None and reader is not None
    assert (research.step, reader.step) == (StopStep.RESEARCH, StopStep.READER)
    assert research.role_words == reader.role_words and research.gate_id == reader.gate_id == "travel"
    # A reader's later answer in the same words takes the analyst's place, and then the stop is the reader's.
    later = sentence_gates.record([{**kept(TRAVEL, "pass"), "by": "analyst"}],
                                  [{"id": "travel", "answer": "fail", "evidence": EVIDENCE}], profile)
    assert [("by" in a, a["answer"]) for a in later] == [(False, "fail")]
    assert stop(later).step == StopStep.READER
