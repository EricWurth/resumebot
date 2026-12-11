"""Honest counts of what Hard pass stopped (docs/PRD.md 30.2, 30.9): one function counts roles and postings once each,
only while open; the night summary's screened-out figures hold only postings with a reason; a held role is shown with
the fact it waits for and is never counted as stopped. Everything is made up."""

import uuid
from datetime import UTC, date, datetime, timedelta

from app import db
from app.jobsearch import judged, stages
from app.jobsearch.gating import stopped
from app.jobsearch.models import JobPosting, Opportunity
from app.jobsearch.owner_actions.reads import NightArgs, night_summary
from app.jobsearch.owner_actions.registry import Ctx
from app.jobsearch.pipeline import page
from app.jobsearch.pool import cost_report
from app.jobsearch.work import hours
from tests.support import EXAMPLE_SYSTEM, OWNER


def _role(slug: str, status: str, line: str | None = None) -> Opportunity:
    return Opportunity(owner=OWNER, slug=slug, company=f"Co {slug}", title=f"Role {slug}", status=status,
                       origin="scout", match_key=f"co {slug}|role {slug}", found=date.today(),
                       screened_out_gate_id=line)


def _posting(ext: str, **kw) -> JobPosting:
    now = datetime.now(UTC)
    fields = {"first_seen": now, "last_seen": now, **kw}
    return JobPosting(owner=OWNER, employer_id=uuid.uuid4(), ats=EXAMPLE_SYSTEM, ext_id=ext, title="A posting",
                      company="Co", **fields)


async def test_roles_and_postings_are_counted_once_each_and_only_while_open(js):
    async with db.session_factory()() as session:
        open_role, closed_role = _role("a", stages.GATED_OUT, "location"), _role("b", stages.GATED_OUT, "location")
        held_role = _role("c", stages.FIRST_IMPRESSION, "location")  # no longer Gated out: counts for nothing
        session.add_all([open_role, closed_role, held_role])
        await session.flush()
        session.add_all([
            _posting("r1", opportunity_id=open_role.id, stop_gate_id="location"),
            _posting("r2", opportunity_id=closed_role.id, closed_at=datetime.now(UTC)),
            _posting("p1", stop_gate_id="location"),
            _posting("p2", stop_gate_id="location", closed_at=datetime.now(UTC)),
            _posting("p3", stop_gate_id="pay-rule", not_checked_at=datetime.now(UTC))])
        await session.commit()
        found = await stopped.counts(session, OWNER)
    assert found == {"roles": {"location": 1}, "postings": {"location": 1}}


async def test_the_night_summary_counts_as_screened_out_only_postings_with_a_reason(js):
    # The night is a calendar day's ticked hours (PRD 25.10): the postings are placed inside the first ticked block.
    day = hours.day_of()
    async with db.session_factory()() as session:
        settings = await cost_report.settings_for(session, OWNER)
        start = hours.first_ticked_of_day(settings, hours.DAY, day) + timedelta(minutes=30)
        seen = {"first_seen": start, "last_seen": start}
        session.add_all([
            _posting("passed", filtered_at=start, **seen),  # passed the gates, no role yet: not screened out
            _posting("gate", filtered_at=start, filtered_by="Pay too low", stop_gate="compensation",
                     judged_by=judged.GATE, **seen),
            _posting("title", filtered_at=start, filtered_by="Title", judged_by=judged.TITLE_CHECK, **seen),
            _posting("old", filtered_at=start, filtered_by="Stopped before gates were kept", judged_by=judged.GATE,
                     **seen)])
        await session.commit()
        answer = await night_summary(Ctx(session, OWNER), NightArgs(night=day))
    assert answer.result["postings"]["screened_out"] == {"compensation": 1, "title check": 1, "unknown": 1}
    assert "seen" not in answer.result["postings"], "no posting is logged as seen (the owner, 2026-11-24)"


async def test_the_night_summary_counts_kept_as_roles_still_open_and_adds_gated_roles_to_screened_out(js):
    # Found 2026-11-24: "kept" counted every posting with a role, including roles a gate stopped afterwards.
    day = hours.day_of()
    async with db.session_factory()() as session:
        settings = await cost_report.settings_for(session, OWNER)
        start = hours.first_ticked_of_day(settings, hours.DAY, day) + timedelta(minutes=30)
        seen = {"first_seen": start, "last_seen": start, "filtered_at": start}
        live = _role("live", stages.FIRST_IMPRESSION)
        out_a, out_b = _role("out-a", stages.GATED_OUT, "location"), _role("out-b", stages.GATED_OUT, "location")
        out_a.screened_out_by = out_b.screened_out_by = "location"
        out_c = _role("out-c", stages.GATED_OUT, "x")  # a stop stored before gates were kept
        session.add_all([live, out_a, out_b, out_c])
        await session.flush()
        session.add_all([
            _posting("live", opportunity_id=live.id, **seen),
            _posting("a", opportunity_id=out_a.id, **seen), _posting("b", opportunity_id=out_b.id, **seen),
            _posting("c", opportunity_id=out_c.id, **seen),
            _posting("gate", filtered_by="Pay too low", stop_gate="compensation", judged_by=judged.GATE, **seen)])
        await session.commit()
        answer = await night_summary(Ctx(session, OWNER), NightArgs(night=day))
    found = answer.result["postings"]
    assert found["kept"] == 1
    assert found["screened_out"] == {"location": 2, "unknown": 1, "compensation": 1}
    assert found["kept"] + sum(found["screened_out"].values()) == found["new"] == 5


async def test_a_held_role_says_what_it_waits_for_and_a_closed_one_says_nothing(js, monkeypatch):
    from app.jobsearch.pipeline import placement

    async def waits(session, owner, role, purpose):
        return placement.Standing(None, None, "waiting for freshness", False, False)

    monkeypatch.setattr(placement, "one", waits)
    async with db.session_factory()() as session:
        live_role, gone = _role("d", stages.FIRST_IMPRESSION), _role("e", stages.GATED_OUT, "location")
        assert await page.held_reason(session, OWNER, live_role) == "waiting for freshness"
        assert await page.held_reason(session, OWNER, gone) is None
