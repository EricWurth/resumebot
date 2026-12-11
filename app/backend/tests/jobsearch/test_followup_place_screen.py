"""The one-time place pass over Followup needed (the owner, 2026-12-02: "we are wasting time on jobs that are clearly
out of country"; docs/PRD.md 39.14): a role there whose place (its own, else the one its link's path names) the owner's
own place rule CLEARLY rules out is closed as Gated out with the gate's own place reason, kept, with a line in its
history. Anything unclear is left as found. Made-up places and a made-up job system; nothing reaches the network."""

import copy
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import ats, stages
from app.jobsearch.gating import followup_places, regate
from app.jobsearch.models import Opportunity
from app.jobsearch.pipeline import placement
from app.models.work import TrailEvent
from app.trail import service as trail
from tests.support import OWNER, PROFILE, load_profile

NOW = datetime(2026, 12, 2, 5, 30, tzinfo=UTC)
#: Remote in the United States only; hybrid and in person only in an invented town.
GATES = {"location": {"remote": {"on": True, "locations": ["United States"]},
                      "hybrid": {"on": True, "locations": ["Oakfield, OH"]},
                      "in_person": {"on": True, "locations": ["Oakfield, OH"]}}}
LINK_ABROAD = "https://jobs.example.test/job/abroad/Lead_R1"
LINK_HOME = "https://jobs.example.test/job/home/Lead_R2"
LINK_NONE = "https://jobs.example.test/job/none/Lead_R3"
#: What the made-up job system's reader says of each link's path.
PLACES = {LINK_ABROAD: "Budapest, Hungary", LINK_HOME: "Pinecrest, TX"}


@pytest.fixture(autouse=True)
def reader(monkeypatch):
    monkeypatch.setattr(ats, "place_of_link", lambda url: PLACES.get(url))


def _role(slug, location=None, url=None, **more):
    return Opportunity(**{"owner": OWNER, "slug": slug, "company": "Fabrikam", "title": "Programs Director", "fit": 3,
                          "origin": "scout", "status": stages.FOLLOWUP_NEEDED, "match_key": f"fabrikam|{slug}",
                          "found": date(2026, 11, 20), "location": location, "url": url, **more})


async def _by_slug(session):
    return {r.slug: r for r in (await session.scalars(select(Opportunity))).all()}


async def _lines(session, role):
    return list((await session.scalars(select(TrailEvent).where(
        TrailEvent.link_kind == "opportunity", TrailEvent.link_id == role.id,
        TrailEvent.event == followup_places.CLOSED_EVENT))).all())


async def _seed(session):
    await load_profile(session, OWNER, gates=copy.deepcopy(GATES), settings=PROFILE["settings"])
    session.add_all([
        _role("abroad", "Toronto, Canada"), _role("by_link", None, LINK_ABROAD),
        _role("placeholder", "Not stated", LINK_ABROAD),
        _role("home_link", None, LINK_HOME), _role("home_town", "Oakfield, OH"), _role("no_place", None, LINK_NONE),
        _role("several", "3 Locations", LINK_ABROAD), _role("remote", "Remote", LINK_ABROAD, move_type="remote"),
        _role("remote_abroad", "Toronto, Canada", move_type="remote"),
        _role("star", "Toronto, Canada", favorited_at=NOW), _role("asked", "Toronto, Canada", ready_asked_at=NOW),
        _role("opened", "Toronto, Canada", go_opened_at=NOW), _role("own", "Toronto, Canada", origin="owner"),
        _role("hand", "Toronto, Canada"),
        _role("second", "Toronto, Canada", status=stages.SECOND_IMPRESSION)])
    await session.flush()
    hand = (await _by_slug(session))["hand"]
    trail.add(session, OWNER, event=placement.MOVED_EVENT, actor="person", who="Owner", sentence="moved",
              link=("opportunity", hand.id))
    await session.commit()


CLOSED = {"abroad", "by_link", "placeholder"}


async def test_roles_whose_place_is_a_clear_mismatch_are_closed_kept_with_the_gates_reason_and_a_history_line(js):
    async with db.session_factory()() as session:
        await _seed(session)
        done = await followup_places.run(session, OWNER)
        await session.commit()
    assert done["closed"] == 3 and done["left_as_found"] == 0
    async with db.session_factory()() as session:
        roles = await _by_slug(session)
        for slug in CLOSED:
            role = roles[slug]
            assert role.status == stages.GATED_OUT, "kept, never deleted"
            assert role.screened_out_gate_id == "location" and role.screened_out_reason
            [line] = await _lines(session, role)
            assert line.sentence.startswith("Gated out:") and "kept" in (line.detail or "")
        assert roles["by_link"].location == "Budapest, Hungary", "the place the link named is written on the role"
        assert "Budapest, Hungary" in roles["by_link"].screened_out_reason
        assert roles["placeholder"].location == "Budapest, Hungary"
        assert roles["abroad"].location == "Toronto, Canada"


async def test_unclear_places_remote_roles_and_the_owners_own_are_left_exactly_as_found(js):
    async with db.session_factory()() as session:
        await _seed(session)
        done = await followup_places.run(session, OWNER)
        await session.commit()
    assert done["skipped"] == {"starred_or_asked_first": 3, "moved_by_hand": 1, "own_origin": 1}
    async with db.session_factory()() as session:
        roles = await _by_slug(session)
        for slug in ("home_link", "home_town", "no_place", "several", "remote", "remote_abroad", "star", "asked",
                     "opened", "own", "hand", "second"):
            assert roles[slug].status != stages.GATED_OUT, slug
            assert roles[slug].screened_out_reason is None and not await _lines(session, roles[slug]), slug
        assert roles["home_link"].location is None and roles["several"].location == "3 Locations"
        assert roles["second"].status == stages.SECOND_IMPRESSION


async def test_a_dry_run_writes_nothing_and_its_counts_match_the_real_run(js):
    async with db.session_factory()() as session:
        await _seed(session)
    async with db.session_factory()() as session:
        dry = await followup_places.run(session, OWNER, dry_run=True)
        await session.rollback()
    async with db.session_factory()() as session:
        roles = await _by_slug(session)
        assert not [r for r in roles.values() if r.status == stages.GATED_OUT]
        assert roles["by_link"].location is None
        assert not (await session.scalars(select(TrailEvent).where(
            TrailEvent.event == followup_places.CLOSED_EVENT))).all()
    assert dry["would_close"] == 3 and dry["followup_needed"] == 14
    assert dry["by_source"] == {"place_from_role": 1, "place_from_link": 2}
    assert dry["by_country"] == {"Canada": 1, "Hungary": 2}
    assert dry["no_place"] == 2 and dry["unclear"] == 4
    assert {s["role"] for s in dry["sample_closed"]} == {str(r.id) for r in roles.values() if r.slug in CLOSED}
    home = next(r.id for r in roles.values() if r.slug == "home_link")
    assert [s["place"] for s in dry["closest_kept"] if s["role"] == str(home)] == ["Pinecrest, TX"]
    async with db.session_factory()() as session:
        real = await followup_places.run(session, OWNER)
        await session.commit()
    assert real["closed"] == dry["would_close"] and real["keeps"] == dry["keeps"]


async def test_the_sample_is_spread_across_a_long_run_and_never_names_the_owners_places(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates=copy.deepcopy(GATES), settings=PROFILE["settings"])
        session.add_all([_role(f"x{i}", f"Town{i}, Canada") for i in range(130)]
                        + [_role(f"k{i}", None, LINK_HOME) for i in range(45)])
        await session.commit()
    async with db.session_factory()() as session:
        got = await followup_places.run(session, OWNER, dry_run=True)
        await session.rollback()
    assert got["would_close"] == 130 and len(got["sample_closed"]) == 60 and len(got["closest_kept"]) == 40
    assert len({s["place"] for s in got["sample_closed"]}) == 60, "spread across the range, not the first 60"
    assert "Oakfield" not in repr(got)


async def test_a_second_run_closes_nothing_more_and_a_regate_releases_a_role_when_the_owners_places_change(js):
    async with db.session_factory()() as session:
        await _seed(session)
        await followup_places.run(session, OWNER)
        await session.commit()
    async with db.session_factory()() as session:
        assert (await followup_places.run(session, OWNER))["closed"] == 0
        await regate.run(session, OWNER, cause="a test asked", today=date(2026, 12, 2))
        await session.commit()
    async with db.session_factory()() as session:
        assert (await _by_slug(session))["by_link"].status == stages.GATED_OUT, "a re-gate keeps it by the same gate"
        wider = copy.deepcopy(GATES)
        wider["location"]["remote"]["locations"] = ["United States", "Hungary"]
        wider["location"]["hybrid"]["locations"] = wider["location"]["in_person"]["locations"] = [
            "Oakfield, OH", "Budapest, Hungary"]
        await load_profile(session, OWNER, gates=wider, settings=PROFILE["settings"])
        await regate.run(session, OWNER, cause="a test asked", today=date(2026, 12, 2))
        await session.commit()
    async with db.session_factory()() as session:
        roles = await _by_slug(session)
        assert roles["by_link"].status != stages.GATED_OUT, "released when the owner's places change"
        assert roles["abroad"].status == stages.GATED_OUT


async def test_with_no_place_gate_nothing_is_closed(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates={}, settings=PROFILE["settings"])
        session.add(_role("a", "Toronto, Canada"))
        await session.commit()
    async with db.session_factory()() as session:
        done = await followup_places.run(session, OWNER)
        assert done["closed"] == 0 and done["keeps"] == 1



