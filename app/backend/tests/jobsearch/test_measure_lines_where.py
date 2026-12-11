"""The `where` measure parts (docs/PRD.md path 50.5; G3, G13), built from fixture doors in the real shapes.
Everything is made up."""

import json
from datetime import date, datetime

from app.jobsearch import figures
from app.jobsearch.figures.lines import where

DAY = date(2026, 12, 2)
T = datetime(2026, 12, 2)


def _learning(**over):
    door = {"projects": {"started": 4, "ended": 5, "succeeded": 3, "given_up": 1}, "rounds": 11,
            "usd_per_project": 0.42, "days_to_readable": 2.0, "relearns": 1, "waiting": 5}
    door.update(over)
    return door


def _refusals(**over):
    door = {"refusals": {"search": {"403": 2}}, "stopped_new": ["alpha.example", "beta.example"],
            "lifted": ["gamma.example"], "waiting_reads": 14, "waiting_by_group": {"g1": 14}, "robots_unread": 6}
    door.update(over)
    return door


async def _build(monkeypatch, doors):
    async def fake(names, session, owner, day, start, end):
        assert tuple(names) == ("site_learning", "refusals")
        return doors

    monkeypatch.setattr(figures, "door_of", fake)
    return await where.build(None, "o", DAY, T, T)


async def test_site_learning_maps_the_door_counts(monkeypatch):
    got = await _build(monkeypatch, {"site_learning": _learning()})
    assert got["site_learning"] == {"started": 4, "learned": 3, "given_up": 1, "waiting": 5, "usd_per_learned": 0.42,
                                    "days_to_readable": 2.0}


async def test_a_missing_dollar_figure_stays_null(monkeypatch):
    got = await _build(monkeypatch, {"site_learning": _learning(usd_per_project=None, days_to_readable=None)})
    assert got["site_learning"]["usd_per_learned"] is None and got["site_learning"]["days_to_readable"] is None


async def test_refusals_count_the_host_lists_and_never_carry_them(monkeypatch):
    got = await _build(monkeypatch, {"refusals": _refusals()})
    assert got["refusals"] == {"newly_stopped": 2, "lifted": 1, "waiting_behind_stop": 14, "robots_unread": 6}
    assert "example" not in json.dumps(got)


async def test_a_day_that_recorded_nothing_gives_both_parts_null(monkeypatch):
    assert await _build(monkeypatch, {}) == {"site_learning": None, "refusals": None}
