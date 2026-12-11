"""The `pipeline` measure parts (docs/PRD.md path 50.5; G10), built from fixture funnel doors in the real shapes.
Everything is made up."""

from datetime import date, datetime

from app.jobsearch import figures
from app.jobsearch.figures.lines import pipeline

DAY = date(2026, 12, 2)
T = datetime(2026, 12, 2)


def _funnel(**over):
    door = {"entered": {"first_impression": 8}, "left": 5, "median_days_in_stage": {}, "lost_to_age": 0,
            "stalled": {}, "stalled_after_days": 7, "converted": 1}
    door.update(over)
    return door


async def _build(monkeypatch, door):
    async def fake(names, session, owner, day, start, end):
        assert tuple(names) == ("funnel",)
        return {"funnel": door}

    monkeypatch.setattr(figures, "door_of", fake)
    return await pipeline.build(None, "o", DAY, T, T)


async def test_aged_out_belongs_to_first_impression_alone(monkeypatch):
    got = await _build(monkeypatch, _funnel(lost_to_age=6))
    assert got["notes"] == {"first_impression": {"aged_out": 6, "waited_over_days": None, "days": 7}}


async def test_waited_over_days_comes_from_stalled_for_any_stage(monkeypatch):
    got = await _build(monkeypatch, _funnel(stalled={"ready_to_launch": 9, "second_impression": 2}))
    assert got["notes"] == {"ready_to_launch": {"aged_out": None, "waited_over_days": 9, "days": 7},
                            "second_impression": {"aged_out": None, "waited_over_days": 2, "days": 7}}


async def test_first_impression_carries_both_figures(monkeypatch):
    got = await _build(monkeypatch, _funnel(lost_to_age=3, stalled={"first_impression": 4}, stalled_after_days=5))
    assert got["notes"] == {"first_impression": {"aged_out": 3, "waited_over_days": 4, "days": 5}}


async def test_stalled_statuses_map_to_the_rails_stage_keys(monkeypatch):
    from app.jobsearch import stages

    door = _funnel(stalled={s: 1 for s in stages.OPEN})
    got = await _build(monkeypatch, door)
    assert set(got["notes"]) == set(stages.OPEN)
    assert pipeline.stage_key("gone_quiet") == "ended"


async def test_stages_with_nothing_are_left_out(monkeypatch):
    got = await _build(monkeypatch, _funnel(stalled={"applied": 0, "landing_zone": 1}))
    assert list(got["notes"]) == ["landing_zone"]


async def test_nothing_at_all_is_null(monkeypatch):
    assert (await _build(monkeypatch, _funnel()))["notes"] is None


async def test_a_missing_door_leaves_the_part_null(monkeypatch):
    assert (await _build(monkeypatch, None))["notes"] is None
