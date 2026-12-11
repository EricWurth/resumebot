"""The `profile` measure part (docs/PRD.md path 50.5; G11), built from fixture doors in the real shapes.
Everything is made up."""

from datetime import date, datetime

from app.jobsearch import figures
from app.jobsearch.figures.lines import profile

DAY = date(2026, 12, 2)
T = datetime(2026, 12, 2)


def _pass(**over):
    one = {"trigger": "profile edit", "started_at": "2026-12-02T01:00:00", "finished": True, "roles": 3,
           "moved": {"new->screened": 1}, "minutes": 4.0, "backlog_peak": 3}
    one.update(over)
    return one


async def _build(monkeypatch, doors):
    async def fake(names, session, owner, day, start, end):
        assert tuple(names) == ("rescore",)
        return doors

    monkeypatch.setattr(figures, "door_of", fake)
    return await profile.build(None, "o", DAY, T, T)


async def test_a_pass_over_three_roles_with_one_moved(monkeypatch):
    got = await _build(monkeypatch, {"rescore": {"passes": [_pass()]}})
    assert got["rescore"] == {"at": "2026-12-02T01:00:00", "trigger": "profile edit", "roles": 3, "moved": 1,
                              "minutes": 4.0, "finished": True}


async def test_moved_sums_every_from_to_count(monkeypatch):
    got = await _build(monkeypatch, {"rescore": {"passes": [_pass(moved={"a->b": 2, "c->d": 5})]}})
    assert got["rescore"]["moved"] == 7


async def test_an_unfinished_pass_is_not_counted_done(monkeypatch):
    open_pass = _pass(finished=False, roles=None, minutes=None, moved={})
    got = await _build(monkeypatch, {"rescore": {"passes": [open_pass]}})
    assert got["rescore"]["finished"] is False and got["rescore"]["roles"] == 0 and got["rescore"]["minutes"] is None


async def test_the_newest_pass_is_the_one_taken(monkeypatch):
    older = _pass(started_at="2026-12-02T01:00:00", roles=9)
    newer = _pass(started_at="2026-12-02T05:00:00", roles=2, trigger="release")
    got = await _build(monkeypatch, {"rescore": {"passes": [older, newer]}})
    assert got["rescore"]["roles"] == 2 and got["rescore"]["trigger"] == "release"


async def test_no_pass_gives_null(monkeypatch):
    assert await _build(monkeypatch, {}) == {"rescore": None}
    assert await _build(monkeypatch, {"rescore": {"passes": []}}) == {"rescore": None}
