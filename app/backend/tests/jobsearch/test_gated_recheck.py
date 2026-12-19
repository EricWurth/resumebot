"""A Gated out role is judged again when a posting of it joins it or changes in something the gates read (docs/PRD.md,
"The days since a role was posted": the employer's newest req is the one counted). Nothing used to judge a Gated out
role again for that: the turn's gate step reads Cleansed Data, the catch-up skips stops under the Hard pass in force and
the daily age check reads roles that pass. Every date here is counted from the owner's day; everything is made up."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.employers import core as employers
from app.jobsearch.gating import regate
from app.jobsearch.loops import schedule
from app.jobsearch.models import JobPosting, Opportunity
from app.jobsearch.work.queue import handlers, service, topics
from app.models.work import TrailEvent
from app.sites.models import Site
from app.timeutil import owner_today
from app.trail import service as trail
from tests.jobsearch.test_idle_passes_take_no_turn import _turns
from tests.jobsearch.work_queue.support import make_posting, make_role, posted, saved
from tests.support import EXAMPLE_SYSTEM, OWNER, load_profile

TODAY = owner_today()
DIAL = {"id": "dial-freshness-must", "kind": "job_fact", "fact": "posted_days", "op": "<=", "value": 15}
GATES = {"location": {}, "other": [DIAL]}


def _day(days: int):
    return TODAY - timedelta(days=days)


async def _posting(session, row: Opportunity, ext: str, *, dated: int | None, seen: int, **more) -> JobPosting:
    first = datetime.now(UTC) - timedelta(days=seen)
    employer = await employers.find_or_make(session, row.owner, row.company)
    posting = JobPosting(
        owner=row.owner, employer_id=employer.id, ats=EXAMPLE_SYSTEM, ext_id=f"{row.slug}-{ext}", company=row.company,
        title=row.title, match_key=row.match_key, first_seen=first, last_seen=first, links=[], location="Remote",
        url=f"https://jobs.example.test/{row.slug}/{ext}", opportunity_id=row.id,
        posted=_day(dated) if dated is not None else None, **more)
    session.add(posting)
    return posting


async def _stopped_role(slug: str = "old", **more) -> Opportunity:
    """A role the employer dated 40 days ago, stopped by the freshness pass as the re-gate stops it."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates=GATES)
        row = Opportunity(**{
            "owner": OWNER, "slug": slug, "company": f"Fabrikam {slug}", "title": f"Lead {slug}", "fit": 3,
            "origin": "scout", "status": stages.FIRST_IMPRESSION, "match_key": f"fabrikam {slug}|lead {slug}",
            "found": _day(40), "posted": _day(40), "location": "Remote", "move_type": "remote", **more})
        session.add(row)
        await session.flush()
        await _posting(session, row, "first", dated=40, seen=40)
        await session.flush()
        assert await regate.one_role(session, OWNER, row, cause="A test stopped it")
        assert row.status == stages.GATED_OUT
        await session.commit()
        return row


async def _history(session, role_id) -> list[str]:
    return [e.event for e in (await session.scalars(select(TrailEvent).where(
        TrailEvent.link_kind == "opportunity", TrailEvent.link_id == role_id).order_by(TrailEvent.at))).all()]


async def _recheck(*role_ids) -> handlers.Outcome:
    """The turn's handler, for to-dos that name these roles (what a posting's change posts)."""
    keys = tuple(str(i) for i in role_ids) or (topics.ANY,)
    group = service.Group(owner=OWNER, topic=topics.ROLE_SETTLE, keys=keys, ids=(), causes=frozenset({"test"}),
                          attempts=0, waiting_since=datetime.now(UTC))
    return await handlers.TURN_HANDLER.run(handlers.Run(OWNER, group, datetime.now(UTC), handlers.Tally()))


# --- what posts ------------------------------------------------------------------------------------------------------


async def test_a_posting_that_joins_a_role_asks_for_the_role_to_be_settled(js):
    async with db.session_factory()() as session:
        role = make_role(status=stages.GATED_OUT)
        posting = make_posting()
        await saved(session, role, posting)
        posting.opportunity_id = role.id
        await session.flush()
        assert (topics.ROLE_SETTLE, str(role.id)) in await posted(session)


@pytest.mark.parametrize("column, value", [
    ("posted", _day(3)), ("location", "Elsewhere"), ("work_mode", "remote"), ("comp", "100k"), ("comp_min", 100),
    ("comp_max", 200), ("listed_updated_at", datetime(2026, 1, 1, tzinfo=UTC))])
async def test_a_change_to_what_the_gates_read_of_a_roles_posting_asks_for_the_role_to_be_settled(js, column, value):
    async with db.session_factory()() as session:
        role = make_role(status=stages.GATED_OUT)
        await saved(session, role)
        posting = make_posting(opportunity_id=role.id)
        await saved(session, posting)
        setattr(posting, column, value)
        await session.flush()
        assert (topics.ROLE_SETTLE, str(role.id)) in await posted(session), column


async def test_a_posting_with_no_role_posts_no_role(js):
    async with db.session_factory()() as session:
        posting = make_posting()
        await saved(session, posting)
        posting.location = "Elsewhere"
        await session.flush()
        assert not [p for p in await posted(session) if p[0] == topics.ROLE_SETTLE]


# --- what is judged again -------------------------------------------------------------------------------------------


async def test_a_gated_out_role_whose_employer_put_up_a_newer_listing_returns(js):
    role = await _stopped_role()
    async with db.session_factory()() as session:
        row = await session.get(Opportunity, role.id)
        await _posting(session, row, "second", dated=2, seen=2)
        await session.commit()

    outcome = await _recheck(role.id)
    assert outcome.changed
    async with db.session_factory()() as session:
        row = await session.get(Opportunity, role.id)
        assert row.status != stages.GATED_OUT and row.screened_out_reason is None
        assert (await _history(session, role.id)).count("regate_released") == 1


async def test_a_stop_that_still_holds_writes_no_history_line(js):
    role = await _stopped_role()
    async with db.session_factory()() as session:
        row = await session.get(Opportunity, role.id)
        await _posting(session, row, "second", dated=40, seen=40)
        before = await _history(session, role.id)
        await session.commit()

    outcome = await _recheck(role.id)
    async with db.session_factory()() as session:
        row = await session.get(Opportunity, role.id)
        assert row.status == stages.GATED_OUT
        assert await _history(session, role.id) == before
    assert not outcome.changed


async def test_a_posting_dated_again_on_every_read_does_not_make_the_role_younger(js):
    role = await _stopped_role()
    async with db.session_factory()() as session:
        posting = (await session.scalars(select(JobPosting).where(JobPosting.opportunity_id == role.id))).one()
        posting.posted = _day(1)  # a board that dates it again on a later read: held to the day first seen
        await session.commit()

    await _recheck(role.id)
    async with db.session_factory()() as session:
        assert (await session.get(Opportunity, role.id)).status == stages.GATED_OUT


@pytest.mark.parametrize("stop", [
    {"screened_out_step": "tracker"}, {"screened_out_step": "titles"}, {"screened_out_by": "limit"}])
async def test_a_stop_the_gates_do_not_own_is_left_as_it_is(js, stop):
    role = await _stopped_role()
    async with db.session_factory()() as session:
        row = await session.get(Opportunity, role.id)
        for column, value in stop.items():
            setattr(row, column, value)
        await _posting(session, row, "second", dated=2, seen=2)
        await session.commit()

    # the look alone: the turn's own limit step would lift a made-up limit
    async with db.session_factory()() as session:
        assert await regate.recheck(session, OWNER, [str(role.id)]) == 0
        await session.commit()
    async with db.session_factory()() as session:
        assert (await session.get(Opportunity, role.id)).status == stages.GATED_OUT


async def test_a_role_the_owner_moved_by_hand_stays_gated_out(js):
    role = await _stopped_role()
    async with db.session_factory()() as session:
        row = await session.get(Opportunity, role.id)
        await trail.record(session, OWNER, event="role_moved", sentence="You moved it.", actor="person",
                           link=("opportunity", row.id))
        await _posting(session, row, "second", dated=2, seen=2)
        await session.commit()

    await _recheck(role.id)
    async with db.session_factory()() as session:
        assert (await session.get(Opportunity, role.id)).status == stages.GATED_OUT


# --- what costs nothing ----------------------------------------------------------------------------------------------


async def test_a_look_that_names_no_gated_out_role_takes_no_writers_turn(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates=GATES)
        live = make_role(status=stages.FIRST_IMPRESSION, posted=TODAY, found=TODAY)
        await saved(session, live)
        await session.commit()

    async def look() -> object:
        async with db.session_factory()() as session:
            said = await regate.recheck(session, OWNER, [str(live.id), topics.ANY, "", str(uuid.uuid4())])
            await session.commit()
        return said or None

    assert await _turns(look) == []


async def test_a_sweep_reads_no_role_for_this(js):
    role = await _stopped_role()
    async with db.session_factory()() as session:
        row = await session.get(Opportunity, role.id)
        await _posting(session, row, "second", dated=2, seen=2)
        await session.commit()

    await _recheck()  # `*`: anything may have changed, which is no role to look at
    async with db.session_factory()() as session:
        assert (await session.get(Opportunity, role.id)).status == stages.GATED_OUT


async def test_a_role_whose_postings_are_all_closed_stays_gated_out(js):
    role = await _stopped_role()
    async with db.session_factory()() as session:
        row = await session.get(Opportunity, role.id)
        for posting in (await session.scalars(select(JobPosting).where(JobPosting.opportunity_id == role.id))).all():
            posting.closed_at = datetime.now(UTC)
        newer = await _posting(session, row, "second", dated=2, seen=2)
        newer.closed_at = datetime.now(UTC)
        await session.commit()

    await _recheck(role.id)
    async with db.session_factory()() as session:
        assert (await session.get(Opportunity, role.id)).status == stages.GATED_OUT


async def test_the_same_gate_still_stopping_it_on_other_days_writes_no_line_and_no_new_reason(js):
    role = await _stopped_role()
    async with db.session_factory()() as session:
        before = (await session.get(Opportunity, role.id)).screened_out_reason
        posting = (await session.scalars(select(JobPosting).where(JobPosting.opportunity_id == role.id))).one()
        posting.posted = _day(43)  # three days older than at the stop: the sentence would now count 43
        posting.first_seen = datetime.now(UTC) - timedelta(days=43)
        role_row = await session.get(Opportunity, role.id)
        role_row.posted = _day(43)
        lines = await _history(session, role.id)
        await session.commit()

    outcome = await _recheck(role.id)
    async with db.session_factory()() as session:
        row = await session.get(Opportunity, role.id)
        assert (row.status, row.screened_out_reason) == (stages.GATED_OUT, before)
        assert await _history(session, role.id) == lines
    assert not outcome.changed


async def test_a_stop_by_another_gate_is_restated(js):
    role = await _stopped_role()
    async with db.session_factory()() as session:
        row = await session.get(Opportunity, role.id)
        row.screened_out_gate_id = "some-other-line"
        row.screened_out_reason = "Another line."
        await session.commit()

    await _recheck(role.id)
    async with db.session_factory()() as session:
        row = await session.get(Opportunity, role.id)
        assert (row.status, row.screened_out_gate_id) == (stages.GATED_OUT, "dial-freshness-must")
        assert "regate_restated" in await _history(session, role.id)


async def test_a_job_boards_newer_copy_does_not_return_a_role_when_an_employer_date_exists(js):
    role = await _stopped_role()
    async with db.session_factory()() as session:
        session.add(Site(owner=OWNER, url="https://boards.example.test", kind="job_board", list_name="search",
                         created_at=datetime.now(UTC)))
        row = await session.get(Opportunity, role.id)
        copy = await _posting(session, row, "board", dated=1, seen=1)
        copy.url = "https://boards.example.test/jobs/1"
        copy.ats = "scout"  # read by a search, not from a job system
        await session.commit()

    await _recheck(role.id)
    async with db.session_factory()() as session:
        assert (await session.get(Opportunity, role.id)).status == stages.GATED_OUT


async def _two_stopped_roles():
    first = await _stopped_role("one")
    async with db.session_factory()() as session:
        row = Opportunity(
            owner=OWNER, slug="two", company="Fabrikam two", title="Lead two", fit=3, origin="scout",
            status=stages.FIRST_IMPRESSION, match_key="fabrikam two|lead two", found=_day(40), posted=_day(40),
            location="Remote", move_type="remote")
        session.add(row)
        await session.flush()
        await _posting(session, row, "first", dated=40, seen=40)
        await session.flush()
        assert await regate.one_role(session, OWNER, row, cause="A test stopped it")
        await session.commit()
        second = row
    async with db.session_factory()() as session:
        for role in (first, second):
            await _posting(session, await session.get(Opportunity, role.id), "newer", dated=2, seen=2)
        await session.commit()
    return first, second


async def test_one_role_that_fails_does_not_stop_the_others_and_is_raised_at_the_end(js, monkeypatch, caplog):
    first, second = await _two_stopped_roles()
    real = regate.one_role

    async def flaky(session, owner, role, **more):
        if role.id == first.id:
            raise RuntimeError("one bad role")
        return await real(session, owner, role, **more)

    monkeypatch.setattr(regate, "one_role", flaky)
    async with db.session_factory()() as session:
        with pytest.raises(RuntimeError, match="one bad role"):
            await regate.recheck(session, OWNER, [str(first.id), str(second.id)])
        await session.commit()
    assert str(first.id) in caplog.text
    async with db.session_factory()() as session:
        assert (await session.get(Opportunity, first.id)).status == stages.GATED_OUT
        assert (await session.get(Opportunity, second.id)).status != stages.GATED_OUT


async def test_a_role_that_fails_after_it_was_changed_is_named_and_the_others_go_on(js, monkeypatch, caplog):
    """Its savepoint's rollback expires the changed row, so the log must not read its id from the row."""
    first, second = await _two_stopped_roles()
    real = regate.one_role

    async def flaky(session, owner, role, **more):
        failing = role.id == first.id
        said = await real(session, owner, role, **more)
        if failing:
            raise RuntimeError("one bad role")
        return said

    monkeypatch.setattr(regate, "one_role", flaky)
    async with db.session_factory()() as session:
        with pytest.raises(RuntimeError, match="one bad role"):
            await regate.recheck(session, OWNER, [str(first.id), str(second.id)])
        await session.commit()
    assert str(first.id) in caplog.text
    async with db.session_factory()() as session:
        assert (await session.get(Opportunity, first.id)).status == stages.GATED_OUT
        assert (await session.get(Opportunity, second.id)).status != stages.GATED_OUT


async def test_a_failing_recheck_does_not_hold_back_the_turn_and_is_raised_after_it(js, monkeypatch):
    first, second = await _two_stopped_roles()
    ran: list[str] = []
    real_turn = schedule.queued_turn

    async def broken(*_a, **_k):
        raise RuntimeError("one bad role")

    async def turn(owner):
        ran.append("turn")
        return await real_turn(owner)

    monkeypatch.setattr(regate, "one_role", broken)
    monkeypatch.setattr(schedule, "queued_turn", turn)
    with pytest.raises(RuntimeError, match="one bad role"):
        await _recheck(first.id, second.id)
    assert ran == ["turn"]


async def test_an_edited_listing_that_still_fails_the_same_line_on_a_new_fact_gets_the_new_reason(js):
    pay = {"id": "dial-pay-top-must", "kind": "job_fact", "fact": "pay_top", "op": ">=", "value": 100_000}
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates={"location": {}, "other": [pay]})
        row = Opportunity(
            owner=OWNER, slug="pay", company="Fabrikam pay", title="Lead pay", fit=3, origin="scout",
            status=stages.FIRST_IMPRESSION, match_key="fabrikam pay|lead pay", found=_day(1), posted=_day(1),
            location="Remote", move_type="remote", comp="$40,000-$60,000")
        session.add(row)
        await session.flush()
        await _posting(session, row, "first", dated=1, seen=1)
        await session.flush()
        assert await regate.one_role(session, OWNER, row, cause="A test stopped it")
        assert row.status == stages.GATED_OUT
        role_id, before = row.id, row.screened_out_reason
        await session.commit()

    async with db.session_factory()() as session:
        (await session.get(Opportunity, role_id)).comp = "$20,000-$30,000"  # edited: still under the line
        lines = await _history(session, role_id)
        await session.commit()

    await _recheck(role_id)
    async with db.session_factory()() as session:
        row = await session.get(Opportunity, role_id)
        assert row.status == stages.GATED_OUT
        assert row.screened_out_reason != before
        assert (await _history(session, role_id)).count("regate_restated") == lines.count("regate_restated") + 1
