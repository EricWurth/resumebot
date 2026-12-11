"""The figures hook (docs/PRD.md path 50.5): night.summary returns `measures`, one entry per registered figure module,
door only. A section that returns nothing is absent, one that raises is left out and the others stay, and the
registry holds the twelve measures in the report's order. Made-up sections, an injected clock."""

from datetime import UTC, datetime

from app import db
from app.jobsearch import figures
from app.jobsearch.figures import Figure
from app.jobsearch.owner_actions import runner
from tests.support import OWNER

ORDER = ["by_job", "sessions", "site_learning", "refusals", "funnel", "launch", "backlog", "silent", "storage",
         "rescore", "claude_yield", "owner_waits", "writers"]  # g2, g7, g3, g13, g10, g14, g6, g16, g17, g11, g12, g15


async def _summary() -> dict:
    async with db.session_factory()() as session:
        return (await runner.read(session, OWNER, "night.summary", {"night": "2026-11-10"}))["result"]


def _only(monkeypatch, **sections) -> None:
    monkeypatch.setattr(figures, "SECTIONS", dict(sections))


async def test_a_registered_section_appears_under_measures_with_its_door_part(js, monkeypatch):
    async def dummy(session, owner, day, start, end):
        return Figure(door={"owner": owner, "day": day.isoformat(), "hours": (end - start).total_seconds() / 3600})

    _only(monkeypatch, dummy=dummy)
    got = await _summary()
    assert got["measures"] == {"dummy": {"owner": OWNER, "day": "2026-11-10", "hours": 24.0}}


async def test_a_section_that_returns_none_is_absent_not_a_zero(js, monkeypatch):
    async def quiet(session, owner, day, start, end):
        return None

    async def loud(session, owner, day, start, end):
        return Figure(door={"n": 1})

    _only(monkeypatch, quiet=quiet, loud=loud)
    assert (await _summary())["measures"] == {"loud": {"n": 1}}


async def test_a_section_that_raises_is_left_out_and_the_others_and_the_summary_stay(js, monkeypatch):
    async def broken(session, owner, day, start, end):
        raise RuntimeError("boom")

    async def fine(session, owner, day, start, end):
        return Figure(door={"ok": True})

    _only(monkeypatch, broken=broken, fine=fine)
    got = await _summary()
    assert got["measures"] == {"fine": {"ok": True}}
    assert got["night"] == "2026-11-10" and "runs" in got, "the existing keys are unchanged"


async def test_the_stub_sections_return_nothing_until_their_lanes_fill_them(js):
    got = await _summary()
    assert got["measures"] == {}


def test_the_measures_are_registered_in_the_reports_order():
    assert list(figures.SECTIONS) == ORDER


async def test_the_door_walks_the_sections_in_registry_order(js, monkeypatch):
    seen = []

    def make(name):
        async def section(session, owner, day, start, end):
            seen.append(name)
            return Figure(door={})
        return section

    _only(monkeypatch, b=make("b"), a=make("a"))
    async with db.session_factory()() as session:
        out = await figures.door(session, OWNER, datetime(2026, 11, 10).date(),
                                 datetime(2026, 11, 10, tzinfo=UTC), datetime(2026, 11, 11, tzinfo=UTC))
    assert seen == ["b", "a"] and list(out) == ["b", "a"]
