"""A posting or role with no place of its own is judged on the place its own link's path names (a job system's reader
says it, `Adapter.link_place`), for the work location gate alone, so a clear mismatch is stopped at intake and never
read. Anything unclear is read as now. The link's place never replaces a stated one, a count of places, or a stated
remote way, and is judged with no way of working. Made-up places and a made-up job system; nothing reaches the
network."""

import copy
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import ats
from app.jobsearch.gating import check as gating
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import JobPosting, Opportunity
from app.jobsearch.pipeline import from_posting as role_from_posting
from app.timeutil import owner_today
from tests.support import EXAMPLE_SYSTEM, OWNER, PROFILE, load_profile

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
#: Remote in the United States only; hybrid and in person only in an invented town.
GATES = {"location": {"remote": {"on": True, "locations": ["United States"]},
                      "hybrid": {"on": True, "locations": ["Oakfield, OH"]},
                      "in_person": {"on": True, "locations": ["Oakfield, OH"]}}}
ABROAD = "https://jobs.example.test/job/abroad/Lead_R1"
HOME_STATE = "https://jobs.example.test/job/home/Lead_R2"
#: What the made-up job system's reader says of each link's path.
PLACES = {ABROAD: "Budapest, Hungary", HOME_STATE: "Pinecrest, TX"}


@pytest.fixture(autouse=True)
def reader(monkeypatch):
    monkeypatch.setattr(ats, "place_of_link", lambda url: PLACES.get(url))


async def _rules(session):
    await load_profile(session, OWNER, gates=copy.deepcopy(GATES), settings=PROFILE["settings"])
    await session.flush()
    return await gating.rules(session, OWNER)


def _posting(url: str | None, location: str | None, mode: str | None = None, **more) -> SimpleNamespace:
    return SimpleNamespace(**{
        "company": "Fabrikam", "title": "Programs Director", "location": location, "work_mode": mode, "comp": None,
        "comp_min": None, "comp_max": None, "posted": None, "first_seen": NOW, "target_role": None, "url": url,
        "apply_url": None, "ats": EXAMPLE_SYSTEM, "owner_override": False, **more})


async def test_a_link_naming_a_place_abroad_stops_a_posting_with_no_place(js):
    async with db.session_factory()() as session:
        rules = await _rules(session)
    posting = _posting(ABROAD, None)
    stop = gating.check(gating.posting_subject(posting, None), rules)
    assert stop is not None and stop.gate.value == "location"
    assert "Budapest, Hungary" in stop.fact and stop.place == "Budapest, Hungary"
    assert gating.posting_stop_values(stop, rules)["location"] == "Budapest, Hungary"


async def test_a_place_the_link_names_that_no_way_rules_out_changes_nothing(js):
    async with db.session_factory()() as session:
        rules = await _rules(session)
    stop = gating.check(gating.posting_subject(_posting(HOME_STATE, None), None), rules)
    assert stop is None, "an unlisted town in the owner's country is decided by a way of working, which is unknown"


async def test_a_stored_place_is_never_replaced_by_the_links(js):
    async with db.session_factory()() as session:
        rules = await _rules(session)
    subject = gating.posting_subject(_posting(ABROAD, "Oakfield, OH"), None)
    assert subject.location == "Oakfield, OH" and not subject.place_from_link
    assert gating.check(subject, rules) is None


@pytest.mark.parametrize("held", ["2 Locations", "Multiple Locations", "26 Locations"])
async def test_a_count_of_places_is_several_places_and_the_link_never_replaces_it(js, held):
    async with db.session_factory()() as session:
        rules = await _rules(session)
    subject = gating.posting_subject(_posting(ABROAD, held), None)
    assert subject.location == held and not subject.place_from_link
    assert gating.check(subject, rules) is None


async def test_a_placeholder_place_takes_the_links(js):
    async with db.session_factory()() as session:
        rules = await _rules(session)
    stop = gating.check(gating.posting_subject(_posting(ABROAD, "Not stated"), None), rules)
    assert stop is not None and stop.place == "Budapest, Hungary"


async def test_a_posting_stating_remote_is_read_as_now(js):
    async with db.session_factory()() as session:
        rules = await _rules(session)
    assert gating.check(gating.posting_subject(_posting(ABROAD, None, "remote"), None), rules) is None


async def test_a_link_no_reader_names_a_place_for_changes_nothing(js):
    async with db.session_factory()() as session:
        rules = await _rules(session)
    subject = gating.posting_subject(_posting("https://jobs.example.test/other/1", None), None)
    assert subject.location is None and gating.check(subject, rules) is None


def _role(url: str | None, location: str | None, mode: str | None) -> Opportunity:
    today = owner_today()
    return Opportunity(owner=OWNER, slug="r", company="Fabrikam", title="Lead", origin="scout", match_key="f|l",
                       status="Landing Zone", found=today, posted=today, location=location, move_type=mode, url=url)


async def test_a_role_with_no_place_takes_its_links_and_is_stopped_with_the_place_written(js):
    async with db.session_factory()() as session:
        rules = await _rules(session)
    stop = gating.check(gating.role_subject(_role(ABROAD, None, None), None), rules)
    assert stop is not None and gating.role_stop_values(stop, rules)["location"] == "Budapest, Hungary"


async def test_an_onsite_tagged_role_with_an_unlisted_home_town_stays_kept(js):
    """The link's place is judged with no way of working, never the stored one: judged on site, the town would fail."""
    async with db.session_factory()() as session:
        rules = await _rules(session)
    assert gating.check(gating.role_subject(_role(HOME_STATE, None, "onsite"), None), rules) is None


async def test_a_report_with_no_place_takes_its_links(js):
    async with db.session_factory()() as session:
        rules = await _rules(session)
    raw = {"company": "Fabrikam", "title": "Lead", "url": ABROAD}
    stop = gating.check(gating.report_subject(raw, None, None), rules)
    assert stop is not None and stop.place == "Budapest, Hungary"


def test_a_link_with_no_reader_has_no_place(monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(ats, "parse", lambda url, employer=None: SimpleNamespace(reader=None))
    assert ats.place_of_link("https://jobs.example.test/job/x/Lead_R1") is None
    monkeypatch.setattr(ats, "parse", lambda url, employer=None: 1 / 0)
    assert ats.place_of_link("https://jobs.example.test/job/x/Lead_R1") is None
    assert ats.place_of_link(None) is None


def test_a_reader_that_names_a_place_gives_it_through_the_link(monkeypatch):
    monkeypatch.undo()
    reader = SimpleNamespace(link_place=lambda url: "Budapest, Hungary")
    monkeypatch.setattr(ats, "parse", lambda url, employer=None: SimpleNamespace(reader=reader))
    assert ats.place_of_link("https://jobs.example.test/job/x/Lead_R1") == "Budapest, Hungary"


async def _waiting(url: str, mode: str | None = None) -> uuid.UUID:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates=copy.deepcopy(GATES), settings=PROFILE["settings"])
        posting = JobPosting(
            owner=OWNER, employer_id=uuid.uuid4(), ats=EXAMPLE_SYSTEM, ext_id=url[-6:], company="Fabrikam",
            title="Programs Director", match_key=match_key("Fabrikam", "Programs Director"), location=None,
            work_mode=mode, url=url, first_seen=NOW - timedelta(days=1), last_seen=NOW, filtered_at=NOW,
            route="roles", links=[])
        session.add(posting)
        await session.commit()
        return posting.id


async def test_a_posting_whose_link_names_a_place_abroad_is_stopped_at_make_roles_and_no_role_is_made(js):
    posting_id = await _waiting(ABROAD)
    async with db.session_factory()() as session:
        assert await role_from_posting.make_roles(session, OWNER) == 0
        await session.commit()
    async with db.session_factory()() as session:
        posting = await session.get(JobPosting, posting_id)
        assert posting.opportunity_id is None and posting.location == "Budapest, Hungary"
        assert posting.stop_gate == "location" and posting.filtered_by
        assert (await session.scalars(select(Opportunity))).all() == []


async def test_a_posting_whose_link_names_a_home_state_town_is_made_as_before(js):
    await _waiting(HOME_STATE)
    async with db.session_factory()() as session:
        assert await role_from_posting.make_roles(session, OWNER) == 1
        await session.commit()
