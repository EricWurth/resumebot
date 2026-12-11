"""The `cost` measure parts (docs/PRD.md path 50.5; G2, G7, G12), built from fixture doors in the real shapes.
Everything is made up."""

from datetime import date, datetime

from app.jobsearch import figures
from app.jobsearch.figures.lines import cost

DAY = date(2026, 12, 2)
T = datetime(2026, 12, 2)


def _fn(usd, seconds, units=0, unit=None):
    return {"usd": usd, "seconds": seconds, "loads": 9, "bytes_kb": 5.0, "units": units, "unit": unit,
            "per_unit": {"usd": None, "seconds": None}}


async def _build(monkeypatch, doors):
    async def fake(names, session, owner, day, start, end):
        return doors

    monkeypatch.setattr(figures, "door_of", fake)
    return await cost.build(None, "o", DAY, T, T)


async def test_a_code_only_function_has_no_usd_and_a_claude_one_has(monkeypatch):
    got = await _build(monkeypatch, {"by_job": {"functions": {"look": _fn(None, 600), "rank": _fn(3.4, 7800)}}})
    jobs = {j["key"]: j for j in got["jobs"]}
    assert jobs["look"]["usd"] is None and jobs["look"]["minutes"] == 10
    assert jobs["rank"]["usd"] == 3.4 and jobs["rank"]["minutes"] == 130


async def test_more_than_six_functions_keep_the_six_longest(monkeypatch):
    fns = {f"f{i}": _fn(None, 60 * (i + 1)) for i in range(8)}
    got = await _build(monkeypatch, {"by_job": {"functions": fns}})
    assert [j["key"] for j in got["jobs"]] == ["f7", "f6", "f5", "f4", "f3", "f2"]


async def test_a_function_with_no_use_is_left_out(monkeypatch):
    got = await _build(monkeypatch, {"by_job": {"functions": {"idle": _fn(None, 0), "mail": _fn(0.5, 0)}}})
    assert [j["key"] for j in got["jobs"]] == ["mail"]


async def test_empty_figures_give_null_parts(monkeypatch):
    got = await _build(monkeypatch, {})
    assert got == {"jobs": None, "sessions": None, "yield": None}


async def test_sessions_total_top_three_and_the_wait_only_from_five_minutes(monkeypatch):
    door = {"by_kind": {k: {"minutes": m, "sessions": 2, "usd": 1.0} for k, m in
                        (("a", 50), ("b", 125), ("c", 100), ("d", 5))},
            "lanes": {"busy_minutes": 1, "idle_minutes": 1, "all_busy_wait_minutes": 35},
            "checkins_timed_out": 2, "holds": {}}
    got = await _build(monkeypatch, {"sessions": door})
    s = got["sessions"]
    assert s["minutes"] == 280 and [k["kind"] for k in s["by_kind"]] == ["b", "c", "a"]
    assert s["all_busy_wait_minutes"] == 35 and "lanes_busy_pct" not in s and "check_ins_timed_out" not in s
    door["lanes"]["all_busy_wait_minutes"] = 4
    assert (await _build(monkeypatch, {"sessions": door}))["sessions"]["all_busy_wait_minutes"] is None


async def test_yield_keeps_kinds_with_a_unit_and_a_whole_unit(monkeypatch):
    door = {"by_kind": {
        "rank": {"usd": 4.0, "units": 100, "unit": "role", "usd_per_unit": 0.04},
        "mail": {"usd": 1.0, "units": 0, "unit": "message", "usd_per_unit": None},
        "coach": {"usd": 1.0, "units": 3, "unit": None, "usd_per_unit": 0.33}}}
    got = await _build(monkeypatch, {"claude_yield": door})
    assert [y["kind"] for y in got["yield"]] == ["rank"] and got["yield"][0]["label"] == "rank"
