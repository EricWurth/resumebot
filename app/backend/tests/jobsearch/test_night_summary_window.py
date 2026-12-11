"""night.summary is one calendar day of the owner's zone (the owner, 2026-11-28: "Just one calendar day?"; docs/PRD.md
path 50.5): the answer states its window, nothing is cut or widened by the ticked hours, the default day carries its
rule, and the cost row says it counts the ticked hours. Made-up rows, an injected clock."""

from datetime import UTC, datetime, timedelta

from app import db
from app.jobsearch.missions import core as missions
from app.jobsearch.models import CostNight
from app.jobsearch.owner_actions import runner
from app.jobsearch.profile.schema import WEEKDAYS
from app.jobsearch.work import hours
from tests.support import OWNER, pin_clock, save_settings

NEW_YORK = "America/New_York"


async def _runs_started(*moments: datetime) -> None:
    async with db.session_factory()() as session:
        await missions.ensure(session, OWNER)
        for i, at in enumerate(moments):
            await missions.open_run(session, OWNER, missions.READ, started_by=f"r{i}", summary="", started={}, at=at)
        await session.commit()


async def _summary(**args) -> dict:
    async with db.session_factory()() as session:
        return (await runner.read(session, OWNER, "night.summary", args))["result"]


async def test_a_day_holds_the_runs_started_inside_its_local_midnights_and_none_outside(js, monkeypatch):
    pin_clock(monkeypatch, datetime(2026, 11, 20, 12, 0, tzinfo=UTC), NEW_YORK)
    local = hours.owner_zone()
    at = lambda d, h, m: datetime(2026, 11, d, h, m, tzinfo=local).astimezone(UTC)  # noqa: E731
    await _runs_started(at(9, 23, 50), at(10, 0, 5), at(10, 23, 55), at(11, 0, 10))
    got = await _summary(night="2026-11-10")
    assert [r["started_by"] for r in got["runs"]] == ["r1", "r2"]


async def test_the_answer_states_its_window_and_it_is_23_or_25_hours_across_a_clock_change(js, monkeypatch):
    pin_clock(monkeypatch, datetime(2026, 11, 20, 12, 0, tzinfo=UTC), NEW_YORK)
    spring, normal, fall = [await _summary(night=d) for d in ("2026-03-08", "2026-11-10", "2026-11-01")]

    def span(got):
        return datetime.fromisoformat(got["window"]["to"]) - datetime.fromisoformat(got["window"]["from"])

    assert (span(spring), span(normal), span(fall)) == (timedelta(hours=23), timedelta(hours=24), timedelta(hours=25))
    assert normal["window"]["zone"] == NEW_YORK and normal["window"]["kind"] == "calendar day"
    assert (normal["window"]["from"], normal["window"]["to"]) == (normal["from"], normal["to"])
    assert "default_day_rule" not in normal, "the rule is stated only when the day was left out"


async def test_the_default_day_is_yesterday_when_every_hour_is_ticked_and_it_is_mid_day(js, monkeypatch):
    pin_clock(monkeypatch, datetime(2026, 11, 22, 12, 0, tzinfo=UTC))
    await save_settings(OWNER, run_hours={m: {d: list(range(24)) for d in WEEKDAYS} for m in hours.NETWORK_MISSIONS})
    got = await _summary()
    assert got["night"] == "2026-11-21"
    assert "yesterday" in got["default_day_rule"] and "calendar day" in got["default_day_rule"]


async def test_the_default_day_is_today_once_the_last_ticked_block_has_ended(js, monkeypatch):
    pin_clock(monkeypatch, datetime(2026, 11, 22, 12, 0, tzinfo=UTC))  # the default grid ticks 1 to 7 AM
    got = await _summary()
    assert got["night"] == "2026-11-22" and got["default_day_rule"]


async def test_the_cost_row_says_it_counts_the_ticked_hours_and_gives_what_ran_outside_them(js):
    outside = {"scout": {"usd": 1.25}, "analyst": {"usd": 0.5}}
    async with db.session_factory()() as session:
        session.add(CostNight(owner=OWNER, night=datetime(2026, 11, 10).date(), total_usd=3.0, sessions=4,
                              data={"outside_ticked": outside}))
        session.add(CostNight(owner=OWNER, night=datetime(2026, 11, 11).date(), total_usd=1.0, sessions=1, data={}))
        await session.commit()
    cost = (await _summary(night="2026-11-10"))["cost"]
    assert cost["scope"] == "ticked hours" and cost["total_usd"] == 3.0 and cost["outside_ticked_usd"] == 1.75
    assert (await _summary(night="2026-11-11"))["cost"]["outside_ticked_usd"] == 0.0
    assert (await _summary(night="2026-11-12"))["cost"] is None


async def test_a_run_at_0604_utc_is_in_the_local_day_it_began_in_not_the_day_before(js, monkeypatch):
    """Window check (2.52.0): runs said to start 06:04Z and 14:02Z on 12-02 showed under 12-01. In New York 06:04Z is
    01:04 on 12-02, so both belong to 12-02 and neither to 12-01."""
    pin_clock(monkeypatch, datetime(2026, 12, 3, 12, 0, tzinfo=UTC), NEW_YORK)
    await _runs_started(datetime(2026, 12, 2, 6, 4, tzinfo=UTC), datetime(2026, 12, 2, 14, 2, tzinfo=UTC))
    assert [r["started_by"] for r in (await _summary(night="2026-12-02"))["runs"]] == ["r0", "r1"]
    assert (await _summary(night="2026-12-01"))["runs"] == []
