"""A posting listed in many places passes the work location gate when any one of its places is in the owner's list for
its way of working, and the line names that place (the owner, 2026-11-22). Everything here is made up."""

from app import db
from app.jobsearch.gating import check as gating
from app.jobsearch.measures import pay_place
from app.jobsearch.models import Opportunity
from app.jobsearch.postings import cleansed
from tests.jobsearch.test_gate_paths_agree import GATES, NOW, give_copy
from tests.support import FIVE, OWNER, POSTING_WORDS, load_profile

#: The owner works hybrid or in person in Oakfield only.
OWNERS = pay_place.Gates(places_gated=True, hybrid_ok=True, hybrid_places=["oakfield"], onsite_ok=True,
                         onsite_places=["oakfield"])
MANY = ["Riverton", "Dayton", "Lakeside", "Oakfield", "Gotham", "Maplewood"]


def test_the_place_that_matches_is_named_when_one_of_many_passes():
    assert pay_place.matching_place("; ".join(MANY), "hybrid", OWNERS) == "Oakfield"


def test_no_place_is_named_when_none_of_many_matches():
    assert pay_place.matching_place("; ".join(MANY[:3] + MANY[4:]), "hybrid", OWNERS) is None


async def make_role(session, **fields) -> Opportunity:
    role = Opportunity(**{
        "owner": OWNER, "slug": "Fabrikam", "company": "Fabrikam", "title": "Programs Lead", "origin": "scout",
        "fit": 3, "match_key": "Fabrikam|programs lead", "status": "first_impression", "found": NOW.date(),
        "url": "https://jobs.example.test/Fabrikam", "description": POSTING_WORDS, **fields})
    session.add(role)
    await session.flush()
    return role


async def location_of(session, role: Opportunity, copy=None):
    rules = await gating.rules(session, OWNER)
    lines = [x for x in gating.results(gating.role_subject(role, None, copy), rules) if x.kind == "location"]
    assert len(lines) == 1
    return lines[0]


async def test_a_role_listed_in_many_places_passes_on_the_one_that_is_the_owners_and_the_line_names_it(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, scoring=FIVE, gates=GATES)
        role = await make_role(session, location="; ".join(MANY), move_type="hybrid")
        line = await location_of(session, role)
        assert line.result == "pass" and "Oakfield" in line.fact and "Dayton" not in line.fact


async def test_a_role_listed_in_many_places_none_the_owners_fails_naming_a_listed_place(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, scoring=FIVE, gates=GATES)
        role = await make_role(session, location="; ".join(MANY[:3]), move_type="hybrid")
        line = await location_of(session, role)
        assert line.result == "fail" and "Dayton" in line.fact


async def test_a_city_the_role_lists_counts_when_the_chosen_posting_names_only_another(js):
    """The owner, 2026-11-22: "Yes, if the name of a city is listed, it should count." The chosen copy names one other
    city; the role's own listing names many, the owner's town among them (docs/PRD.md 54.6)."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, scoring=FIVE, gates=GATES)
        role = await make_role(session, location="; ".join(MANY), move_type="hybrid")
        await give_copy(session, role, locations=["Riverton"], work_mode="hybrid")
        copy = await cleansed.copy_of(session, OWNER, role.id)
        line = await location_of(session, role, copy)
        assert line.result == "pass" and "Oakfield" in line.fact


async def test_a_role_and_its_chosen_posting_that_list_none_of_the_owners_towns_fail(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, scoring=FIVE, gates=GATES)
        role = await make_role(session, location="; ".join(MANY[:3]), move_type="hybrid")
        await give_copy(session, role, locations=["Gotham"], work_mode="hybrid")
        copy = await cleansed.copy_of(session, OWNER, role.id)
        assert (await location_of(session, role, copy)).result == "fail"
