"""The title screen (the owner, 2026-11-24): a board's listing row whose title holds none of the words of the owner's
target titles is stopped with its reason, so its page is never opened; generic words never count alone. Made-up titles
only."""

from datetime import UTC, datetime

from sqlalchemy import select

from app import db
from app.jobsearch import ats
from app.jobsearch.employers import core as employers
from app.jobsearch.gating import check as gating
from app.jobsearch.gating import sift, title_screen
from app.jobsearch.models import JobPosting
from app.jobsearch.profile import store as profile_store
from tests.jobsearch.text_layers import enter_texts, holding
from tests.support import EXAMPLE_SYSTEM, OWNER, PROFILE, load_profile

NOW = datetime(2026, 11, 24, 5, 30, tzinfo=UTC)
TARGET = ["IT Project Manager"]


def test_a_title_with_none_of_the_target_words_is_screened_and_one_with_a_word_is_not():
    assert not title_screen.title_screen("Timekeeper - Temporary", TARGET)
    assert not title_screen.title_screen("Payroll Implementation Manager", TARGET)
    assert title_screen.title_screen("IT Project Manager", TARGET)


def test_a_generic_word_never_counts_alone():
    assert not title_screen.title_screen("Senior Manager, Payroll", TARGET)
    assert not title_screen.title_screen("Lead Specialist II", TARGET)
    assert {"it", "project"} <= title_screen.meaningful(TARGET)


def test_one_shared_word_is_enough_so_a_near_miss_passes_for_the_gates_to_catch():
    assert title_screen.title_screen("Data engineer", ["Data analyst"])
    assert not title_screen.title_screen("Sales representative", ["Data analyst"])


def test_a_plural_counts_as_its_singular_and_a_word_is_whole():
    assert title_screen.title_screen("Project Coordinators", ["Project Lead"])
    assert title_screen.title_screen("Data-Analyst", ["Data analysts"])
    assert not title_screen.title_screen("Itinerary Planner", TARGET)  # "it" inside a word is not the word


def test_with_no_titles_or_only_generic_ones_or_no_title_everything_passes():
    assert title_screen.title_screen("Timekeeper - Temporary", [])
    assert title_screen.title_screen("Timekeeper - Temporary", ["Manager", "Director"])  # one generic word: no phrase
    assert title_screen.title_screen("", TARGET) and title_screen.title_screen(None, TARGET)


def test_a_title_holding_only_a_role_name_word_passes_and_so_for_a_search_plan_word():
    from app.jobsearch.profile import schema

    role = schema.TargetRole(id="a", name="Logistics Planner", titles=["Dispatcher"])
    criteria = schema.Criteria(target_roles=[role], search_plan=["warehouse supervisor"])
    words = title_screen.for_criteria(criteria)
    assert title_screen.passes("Logistics Analyst", words), "a word of a role's name"
    assert title_screen.passes("Warehouse Associate", words), "a word of the search plan"
    assert title_screen.passes("Dispatcher II", words), "a word of an example title, as before"
    assert not title_screen.passes("Pastry Chef", words)


def test_a_short_form_counts_when_the_users_words_hold_a_word_it_stands_for():
    assert title_screen.title_screen("ePMO Lead", ["Program Manager"])
    assert title_screen.title_screen("PMP Lead", ["Project Lead"])
    assert title_screen.title_screen("Operations Mgmt Trainee", ["Management Consultant"])
    assert title_screen.title_screen("BA, Payments", ["Business Analyst"])
    assert not title_screen.title_screen("BA, Payments", ["Data Analyst"]), "ba needs business and analyst both"
    assert not title_screen.title_screen("ePMO Lead", ["Data Analyst"]), "no word it stands for is the user's"
    assert title_screen.title_screen("Artificial Intelligence Lead", ["AI Product Owner"])
    assert title_screen.title_screen("AI Lead", ["Artificial Intelligence Owner"])


def test_a_fields_own_vocabulary_is_no_short_form_of_program_or_project():
    for title in ("Agile Coach", "Scrum Master"):
        assert not title_screen.title_screen(title, ["Program Manager"])
        assert not title_screen.title_screen(title, ["Project Manager"])
    assert title_screen.title_screen("Agile Coach", ["Program Manager", "Agile Coach"]), "the owner's own words count"


def test_pm_and_it_are_never_short_forms_and_director_stays_generic():
    assert not title_screen.title_screen("Night Shift 5:00 PM", ["Project Manager"])
    assert not title_screen.title_screen("Itinerary Planner", ["Project Manager"])
    assert not title_screen.title_screen("Director of Operations", ["Project Manager"])
    assert title_screen.title_screen("Director of Operations", ["Operations Lead"]), "an own word still passes"
    assert "director" not in title_screen.meaningful(["Director of Project Management"])
    assert not {"pm", "it"} & title_screen.meaningful(["Program Manager", "Project Management Analyst"])


def _roles(*titles):
    return {**PROFILE["criteria"], "target_roles": [{**PROFILE["criteria"]["target_roles"][0], "titles": list(titles)}]}


def _posting(employer, ext_id, title, system=EXAMPLE_SYSTEM, **more):
    return JobPosting(owner=OWNER, employer_id=employer.id, ats=system, ext_id=ext_id, company=employer.name,
                      title=title, first_seen=NOW, last_seen=NOW, links=[], location="Remote", work_mode="remote",
                      **more)


async def test_a_screened_row_is_stored_stopped_with_its_reason_and_is_owed_no_text(js):
    from app.jobsearch.postings import index as postings

    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria=_roles(*TARGET))
        profile = await profile_store.current(session, OWNER)
        fab = await employers.find_or_make(session, OWNER, "Fabrikam")
        session.add_all([_posting(fab, "1", "Timekeeper - Temporary"), _posting(fab, "2", "IT Project Manager"),
                         _posting(fab, "3", "Payroll Implementation Manager")])
        await session.flush()
        result = await sift.sift(session, OWNER, profile, now=NOW)
        assert [c["posting"].ext_id for c in result["candidates"]] == ["2"]
        assert result["stopped"] == {gating.TITLE_SCREEN_SHORT: 2}
        rows = {p.ext_id: p for p in (await session.scalars(select(JobPosting))).all()}
        assert rows["1"].filtered_by == gating.TITLE_SCREEN_SHORT and rows["1"].stop_gate == "kind"
        assert rows["1"].stop_gate_id == gating.TITLE_SCREEN and rows["2"].filtered_by is None
        wanting = (await session.scalars(select(JobPosting.ext_id).where(*postings.needing_text(OWNER)))).all()
        assert sorted(wanting) == ["2"], "a screened row is owed no detail fetch"


async def test_a_title_with_no_target_word_is_stopped_though_its_text_holds_the_target_phrase(js):
    """R-BRD-02: the screen reads the title alone; held text and a kept listing copy never let a title through."""
    from app.jobsearch.postings import index as postings

    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria=_roles(*TARGET))
        profile = await profile_store.current(session, OWNER)
        fab = await employers.find_or_make(session, OWNER, "Fabrikam")
        session.add(holding(_posting(fab, "1", "Timekeeper - Temporary"),
                            "Leads each IT Project Manager review and the IT project manager group."))
        await enter_texts(session)
        result = await sift.sift(session, OWNER, profile, now=NOW)
        assert result["candidates"] == [] and result["stopped"] == {gating.TITLE_SCREEN_SHORT: 1}
        row = (await session.scalars(select(JobPosting))).one()
        assert row.filtered_by == gating.TITLE_SCREEN_SHORT and row.stop_gate_id == gating.TITLE_SCREEN
        wanting = (await session.scalars(select(JobPosting.ext_id).where(*postings.needing_text(OWNER)))).all()
        assert wanting == [], "a screened row with text held is owed none either"


async def test_a_row_the_owner_added_or_asked_to_read_anyway_is_never_screened(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria=_roles(*TARGET))
        profile = await profile_store.current(session, OWNER)
        fab = await employers.find_or_make(session, OWNER, "Fabrikam")
        session.add_all([_posting(fab, "1", "Timekeeper", system=ats.OWNER),
                         _posting(fab, "2", "Timekeeper", owner_override=True)])
        await session.flush()
        result = await sift.sift(session, OWNER, profile, now=NOW)
        assert result["stopped"] == {}


async def test_a_change_of_titles_lets_a_screened_row_through_on_the_next_regate(js):
    from app.jobsearch.gating import regate

    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria=_roles(*TARGET))
        fab = await employers.find_or_make(session, OWNER, "Fabrikam")
        session.add(_posting(fab, "1", "Timekeeper - Temporary"))
        await session.flush()
        await sift.sift(session, OWNER, await profile_store.current(session, OWNER), now=NOW)
        await load_profile(session, OWNER, criteria=_roles("Timekeeper"))
        await regate.run(session, OWNER, cause="test")
        row = (await session.scalars(select(JobPosting))).one()
        assert row.filtered_by is None


async def test_a_sites_detail_request_is_not_asked_for_a_screened_title(js, monkeypatch):
    from types import SimpleNamespace

    from app.jobsearch.browser.recipes import live as recipe_live
    from app.jobsearch.fetch import polite
    from app.sites import skills

    asked: list[str] = []

    async def read_detail(_fetch, _recipe, ext_id):
        asked.append(ext_id)
        return SimpleNamespace(text=f"text of {ext_id}")

    monkeypatch.setattr(skills, "parse_recipe", lambda _r: skills.RequestRecipe.model_construct(detail=object()))
    monkeypatch.setattr(skills, "read_detail", read_detail)
    listing = SimpleNamespace(postings=[{"ext_id": "a", "title": "Timekeeper - Temporary"},
                                        {"ext_id": "b", "title": "IT Project Manager"},
                                        {"ext_id": "c", "title": "Payroll Implementation Manager"}])
    words = title_screen.meaningful(TARGET)
    async with db.session_factory()() as session:
        row = SimpleNamespace(owner=OWNER, recipe={})
        assert await recipe_live.with_details(session, polite.Fetcher(), row, listing, None, 10, words) == 1
    assert asked == ["b"]
    assert "text" in listing.postings[1] and "text" not in listing.postings[0]


async def test_a_screened_row_is_re_gated_through_when_the_words_change_with_no_hard_pass_save(js):
    from app.jobsearch.gating import regate

    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria=_roles(*TARGET))
        fab = await employers.find_or_make(session, OWNER, "Fabrikam")
        session.add_all([_posting(fab, "1", "Programme Coordination Lead"), _posting(fab, "2", "Pastry Chef")])
        await session.flush()
        await sift.sift(session, OWNER, await profile_store.current(session, OWNER), now=NOW)
        assert await regate.catch_up(session, OWNER) is None, "nothing is owed while the words are as they were"
        criteria = {**_roles(*TARGET), "search_plan": ["Programme coordination"]}
        await load_profile(session, OWNER, criteria=criteria)
        assert await regate.stale(session, OWNER) == 1, "one stopped title passes the new words"
        assert await regate.catch_up(session, OWNER) is not None
        rows = {p.ext_id: p for p in (await session.scalars(select(JobPosting))).all()}
        assert rows["1"].filtered_by is None and rows["2"].filtered_by == gating.TITLE_SCREEN_SHORT
        assert await regate.stale(session, OWNER) == 0


async def test_a_screened_row_is_re_gated_through_when_the_alias_list_would_let_it_through(js, monkeypatch):
    from app.jobsearch.gating import regate

    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria=_roles("Program Manager"))
        fab = await employers.find_or_make(session, OWNER, "Fabrikam")
        session.add(_posting(fab, "1", "ePMO Lead"))
        await session.flush()
        monkeypatch.setattr(title_screen, "ALIASES", ())  # the release before the aliases
        await sift.sift(session, OWNER, await profile_store.current(session, OWNER), now=NOW)
        assert (await session.scalars(select(JobPosting))).one().filtered_by == gating.TITLE_SCREEN_SHORT
        monkeypatch.undo()
        assert await regate.catch_up(session, OWNER) is not None
        assert (await session.scalars(select(JobPosting))).one().filtered_by is None


def test_a_role_the_title_screen_closed_is_judged_by_the_screen_again_and_no_other_role_is():
    from types import SimpleNamespace

    from app.jobsearch import stages

    def role(screened_out_gate_id=None):
        return SimpleNamespace(company="Fabrikam", location=None, move_type=None, comp=None, posted=None, found=None,
                               title="Timekeeper", status=stages.GATED_OUT, screened_out_gate_id=screened_out_gate_id)

    assert gating.role_subject(role(), None).listed is False, "a role is not a listing row"
    assert gating.role_subject(role(screened_out_gate_id=gating.TITLE_SCREEN), None).listed is True
    followup = role(screened_out_gate_id=gating.TITLE_SCREEN)
    followup.status = stages.FOLLOWUP_NEEDED
    assert gating.role_subject(followup, None).listed is False, "only a role the screen closed (Gated out)"


def test_a_target_title_of_only_generic_words_matches_as_a_whole_phrase():
    cos = ["Chief of Staff"]
    assert title_screen.title_screen("Chief of Staff, GTM Americas", cos)
    assert not title_screen.title_screen("Staff Accountant", cos)
    assert not title_screen.title_screen("Chief Engineer", cos)
    assert not title_screen.title_screen("Director of Staffing", cos)


def test_a_phrase_and_another_target_title_both_count():
    both = ["Chief of Staff", "Program Manager"]
    assert title_screen.title_screen("Chief of Staff, GTM Americas", both)
    assert title_screen.title_screen("Program Lead", both)
    assert not title_screen.title_screen("Staff Accountant", both)


def test_a_one_word_generic_target_adds_no_phrase():
    assert title_screen.meaningful(["Manager"]).phrases == ()
    assert title_screen.meaningful(["Chief of Staff"]).phrases == (("chief", "of", "staff"),)


def test_title_screen_agrees_with_passes_on_meaningful_for_phrases():
    for title in ("Chief of Staff, GTM Americas", "Staff Accountant", "Chiefs of Staffs"):
        assert title_screen.title_screen(title, ["Chief of Staff"]) == title_screen.passes(
            title, title_screen.meaningful(["Chief of Staff"]))


def test_for_criteria_carries_the_phrases():
    from app.jobsearch.profile import schema

    role = schema.TargetRole(id="a", name="Chief of Staff", titles=[])
    words = title_screen.for_criteria(schema.Criteria(target_roles=[role], search_plan=[]))
    assert title_screen.passes("Chief of Staff, GTM Americas", words)
