"""The owner door's two ad-hoc role actions (docs/spec/backlog/adhoc-role-actions.md, docs/PRD.md 24.10a and 24.10b):
`role.add` puts one role the owner names, with whatever he has for it (his pasted posting text included), into the
pipeline in one small write; `role.vet` vets one role now and answers the verdict. Every name, number and link is made
up; the model calls are faked and nothing touches the network."""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.models import JobPosting, Opportunity, RoleRank
from app.jobsearch.owner_actions import adhoc_roles, runner
from app.jobsearch.owner_actions.registry import BadArguments
from app.jobsearch.postings import cleansed
from app.jobsearch.research import analysis, rank
from app.jobsearch.work import hours as night
from app.settings import settings
from tests.builders import WHOLE
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_owner_actions import _snapshot
from tests.support import OWNER, load_profile

pytestmark = pytest.mark.usefixtures("example_world")

#: A job on an employer's own site: one posting, so the owner's link is the job's source.
OWN_POSTING = "https://jobs.example.test/jobs/7001"
#: A job on a made-up job board.
BOARD_POSTING = "https://www.board.test/jobs/view/3912345678/?trackingId=made-up"
#: The profile's hard-pass list names this employer: a role at it is stopped by that gate.
HARD_PASS = "Globex"


@pytest.fixture(autouse=True)
async def seeded(js, monkeypatch):
    monkeypatch.setattr(settings, "owner", OWNER)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()


async def _add(**fields) -> dict:
    return await runner.do(OWNER, "role.add", {"title": "Director of Programs", "company": "Umbrella Works", **fields})


async def _role(role_id) -> Opportunity:
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, uuid.UUID(str(role_id)), populate_existing=True)
        assert role is not None
        return role


async def _roles() -> list[Opportunity]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(Opportunity).where(Opportunity.owner == OWNER))).all())


# --- role.add -------------------------------------------------------------------------------------------------------


async def test_a_new_role_with_text_keeps_the_text_as_the_owners_paste():
    got = await _add(text=WHOLE, place="Remote, US")
    assert got["ok"] is True and got["result"]["new"] is True
    role = await _role(got["result"]["role"])
    assert role.description == WHOLE and role.description_from == "pasted"
    assert role.origin == "owner" and role.location == "Remote, US"
    async with db.session_factory()() as session:
        postings = (await session.scalars(select(JobPosting).where(JobPosting.opportunity_id == role.id))).all()
        assert len(postings) == 1, "the role is in the log as one posting"
        assert await cleansed.copy_of(session, OWNER, role.id) is not None, "its copy is made, so the rank can read it"


async def test_a_text_that_is_not_a_whole_posting_is_not_kept():
    got = await _add(text="Great job, apply now.", link=OWN_POSTING)
    role = await _role(got["result"]["role"])
    assert role.description is None and role.description_from is None
    assert "text" not in got["result"]["filled"] and got["result"]["has_text"] is False


async def test_a_new_role_with_only_an_employer_link_is_sourced_and_waits_in_landing_zone():
    got = await _add(link=OWN_POSTING)
    role = await _role(got["result"]["role"])
    assert got["result"]["sourced"] is True and role.sourced_at is not None and role.url == OWN_POSTING
    assert role.status == stages.LANDING_ZONE and role.description is None


async def test_a_new_role_with_neither_text_nor_employer_link_lands_in_followup_needed():
    got = await _add(board_link=BOARD_POSTING)
    role = await _role(got["result"]["role"])
    assert role.status == stages.FOLLOWUP_NEEDED and got["result"]["stage"] == "Followup needed"
    assert role.board_url and role.url is None, "a board link is no employer link: nothing is sourced from it"


async def test_a_second_call_with_the_same_link_finds_the_role_and_fills_only_empty_fields():
    first = await _add(link=OWN_POSTING, place="Exampleton, XX")
    again = await runner.do(OWNER, "role.add", {
        "title": "Another title", "company": "Another Firm", "link": f"{OWN_POSTING}?utm_source=x",
        "place": "Elsewhere", "board_link": BOARD_POSTING, "text": WHOLE})
    assert again["result"]["new"] is False and again["result"]["role"] == first["result"]["role"]
    assert sorted(again["result"]["filled"]) == ["board_link", "text"]
    role = await _role(first["result"]["role"])
    assert role.location == "Exampleton, XX" and role.title == "Director of Programs", "nothing set is overwritten"
    assert role.board_url and role.description == WHOLE and len(await _roles()) == 1


async def test_the_same_company_and_title_with_no_link_finds_the_role_too():
    first = await _add(place=None)
    again = await _add(place="Remote, US")
    assert again["result"]["new"] is False and again["result"]["role"] == first["result"]["role"]
    assert again["result"]["filled"] == ["place"] and len(await _roles()) == 1


async def test_a_held_roles_text_is_never_replaced():
    first = await _add(text=WHOLE)
    again = await _add(text=WHOLE.replace("Paragraph", "Section"))
    assert again["result"]["new"] is False and "text" not in again["result"]["filled"]
    assert (await _role(first["result"]["role"])).description == WHOLE


async def test_a_role_in_gated_out_is_brought_back_when_it_is_added_again():
    gone = await _add(company=HARD_PASS)
    assert gone["result"]["stage"] == "Gated out" and gone["result"]["stopped"]["why"]
    async with db.session_factory()() as session:  # the owner has taken the employer off the list since
        await load_profile(session, OWNER, gates={"compensation": {"amount": 95_000, "against": "ask"}})
        await session.commit()
    again = await _add(company=HARD_PASS)
    assert again["result"]["new"] is False and again["result"]["stage"] != "Gated out"


async def test_the_answer_gives_each_gate_with_its_result_and_a_stop_names_its_gate():
    ok = await _add()
    assert ok["result"]["gates"] and {g["result"] for g in ok["result"]["gates"]} <= {"pass", "fail", "unknown"}
    assert ok["result"]["stopped"] is None
    stopped = await _add(company=HARD_PASS, title="Programs Lead")
    assert stopped["result"]["stage"] == "Gated out" and stopped["result"]["stopped"]["gate"]
    assert any(g["result"] == "fail" for g in stopped["result"]["gates"])


async def test_a_dry_run_writes_nothing_and_a_call_without_a_name_is_refused():
    before = await _snapshot(skip=("js_action_runs",))
    dry = await runner.do(OWNER, "role.add", {"title": "Director of Programs", "company": "Umbrella Works",
                                              "text": WHOLE, "link": OWN_POSTING}, dry_run=True)
    assert dry["ok"] is True and dry["said"].startswith("Nothing was changed")
    assert await _snapshot(skip=("js_action_runs",)) == before
    with pytest.raises(BadArguments):
        await runner.do(OWNER, "role.add", {"title": "  ", "company": "Umbrella Works"})


# --- role.vet -------------------------------------------------------------------------------------------------------


@pytest.fixture
def faked(monkeypatch):
    """The model calls, faked: a rank job whose answer is in at once, and research that is done at once."""
    seen = SimpleNamespace(ranked=[], analysed=[])
    monkeypatch.setattr(adhoc_roles, "POLL_S", 0.01)

    async def ask_first(session, owner, role) -> bool:
        seen.ranked.append(role.id)
        copy = await cleansed.copy_of(session, owner, role.id)
        session.add(RoleRank(owner=owner, role_id=role.id, cleansed_id=copy.id, profile_version=1, fit=72,
                             why="Builds programs.\nThe pay clears the floor."))
        await session.flush()
        return True

    async def ask(session, owner, role_id, *, dry_run=False) -> dict:
        seen.analysed.append(role_id)
        role = await session.get(Opportunity, role_id, populate_existing=True)
        role.analysis_state, role.analysed_at = analysis.DONE, datetime.now(UTC)
        role.fit_evidence = "Meets the programs work."
        await session.flush()
        return {"role": str(role_id), "state": analysis.DONE, "already": False, "again": False, "said": "queued"}

    monkeypatch.setattr(rank, "ask_first", ask_first)
    monkeypatch.setattr(analysis, "ask", ask)
    return seen


async def _vet(role_id, **args) -> dict:
    return await runner.do(OWNER, "role.vet", {"role": str(role_id), **args})


async def test_vet_refuses_a_role_with_no_text_and_names_role_add_as_the_fix(faked):
    added = await _add(link=OWN_POSTING)
    got = await _vet(added["result"]["role"])
    assert got["ok"] is False and "role.add" in got["reason"] and "text" in got["reason"]
    assert faked.ranked == [] and faked.analysed == []


async def test_vet_of_a_role_a_gate_stops_answers_gated_out_and_the_gate_and_asks_no_model(faked):
    added = await _add(company=HARD_PASS, text=WHOLE)
    got = await _vet(added["result"]["role"])
    assert got["ok"] is True and got["result"]["stage"] == "Gated out"
    assert got["result"]["stopped"]["gate"] and got["result"]["stopped"]["why"]
    assert got["result"]["rank"] is None and faked.ranked == [] and faked.analysed == []


async def test_vet_first_returns_the_rank_and_asks_no_analysis(faked):
    added = await _add(text=WHOLE)
    got = await _vet(added["result"]["role"])
    assert got["ok"] is True and got["result"]["depth"] == "first"
    assert got["result"]["rank"] == {"fit": 72, "why": ["Builds programs.", "The pay clears the floor."]}
    assert got["result"]["analysis"] is None and got["result"]["gates"]
    assert faked.ranked == [uuid.UUID(added["result"]["role"])] and faked.analysed == []


async def test_vet_second_waits_for_the_analysis_and_answers_it(faked):
    added = await _add(text=WHOLE)
    got = await _vet(added["result"]["role"], depth="second")
    assert got["ok"] is True and got["result"]["rank"]["fit"] == 72
    assert got["result"]["analysis"]["evidence"] == "Meets the programs work."
    assert faked.analysed == [uuid.UUID(added["result"]["role"])]


async def test_vet_is_refused_in_the_peak_window_and_runs_outside_it(faked, monkeypatch):
    added = await _add(text=WHOLE)
    monkeypatch.setattr(night, "blackout", lambda s, now=None: "Claude's peak hours: no Claude work until 2 PM.")
    refused = await _vet(added["result"]["role"])
    assert refused["ok"] is False and "peak" in refused["reason"].lower() and faked.ranked == []
    monkeypatch.setattr(night, "blackout", lambda s, now=None: None)
    assert (await _vet(added["result"]["role"]))["ok"] is True and len(faked.ranked) == 1


async def test_a_dry_run_of_vet_changes_nothing(faked):
    added = await _add(text=WHOLE)
    before = await _snapshot(skip=("js_action_runs",))
    dry = await runner.do(OWNER, "role.vet", {"role": added["result"]["role"], "depth": "second"}, dry_run=True)
    assert dry["ok"] is True and dry["said"].startswith("Nothing was changed")
    assert await _snapshot(skip=("js_action_runs",)) == before and faked.ranked == []


def test_the_pasted_marker_fits_the_description_from_column():
    from app.jobsearch.models import DESCRIPTION_OWNER_PASTE, Opportunity

    assert len(DESCRIPTION_OWNER_PASTE) <= Opportunity.__table__.c.description_from.type.length
