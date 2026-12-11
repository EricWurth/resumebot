"""The measures the owner reads (docs/PRD.md 28.8c, 25.14, 50.5): night.summary and GET /missions carry the page
browser's use by caller, each mission's run numbers, the ticked hours a mission did not run in and why, and what the
night left. Both are reads and take no writer's turn. Made-up rows, an injected clock, no network."""

from datetime import UTC, date, datetime

import pytest

from app import db
from app.jobsearch.missions import core as missions
from app.jobsearch.missions import measures, record
from app.jobsearch.owner_actions import runner
from app.jobsearch.work import day_tally
from tests.split.test_page_reads_take_no_write_lock import turns_recorded
from tests.support import OWNER, pin_clock, save_settings

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)  # a Wednesday, noon
DAY = date(2026, 12, 2)


@pytest.fixture(autouse=True)
def _fresh(js, monkeypatch):
    pin_clock(monkeypatch, NOW, "UTC")
    day_tally.reset()
    record.forget_skips()
    yield
    day_tally.reset()
    record.forget_skips()


async def _closed_run(session, key: str, began: datetime, ended: datetime, counts: dict) -> None:
    entry = await missions.open_run(session, OWNER, key, started_by="schedule", summary="", started={"counts": counts},
                                    at=began)
    entry.outcome, entry.ended_at = "done", ended


async def _seed_day() -> None:
    """research looked at 4 pages (1 found, 1 would not load, 1 let go) and the catch-up at 2; read_mail was held by
    peak hours for 3 hours; the read owed 100 boards and did 40; one mail run and one idle research run."""
    await save_settings(OWNER, run_hours={"read_mail": {"wed": [8, 9, 10, 11]},
                                          "research_employers": {"wed": [8, 9, 10, 11]}})
    for name, n in (("looks", 4), ("found", 1), ("would_not_load", 1), ("let_go", 1), ("tabs", 4)):
        day_tally.add(DAY, f"pb:research:{name}", n)
    day_tally.add(DAY, "pb:research:look_s", 80)
    day_tally.add(DAY, "pb:research:busy_s", 120)
    day_tally.add(DAY, "pb:research:wait_s", 30)
    day_tally.add(DAY, "pb:catch_up:looks", 2)
    day_tally.add(DAY, "pb:catch_up:look_s", 20)
    for hour in (8, 9, 10):
        record.skip("read_mail", "peak_hours", now=float(hour), when=NOW.replace(hour=hour))
    record.skip("read_mail", "outside_ticked_hours", now=99.0, when=NOW.replace(hour=3))
    day_tally.top(DAY, "owed:boards", 100)
    day_tally.add(DAY, "done:boards", 40)
    async with db.session_factory()() as session:
        await missions.ensure(session, OWNER)
        await _closed_run(session, record.READ_MAIL, NOW.replace(hour=11, minute=5), NOW.replace(hour=11, minute=20),
                          {"seconds": 900, "items": 3, "page_loads": None, "usd": None, "idle": False})
        await _closed_run(session, record.RESEARCH, NOW.replace(hour=9, minute=5), NOW.replace(hour=9, minute=35),
                          {"seconds": 1800, "items": 0, "page_loads": 0, "usd": 1.5, "idle": True})
        await session.commit()


async def _summary(reader: bool = False, **args) -> dict:
    async with (db.read_session_factory() if reader else db.session_factory())() as session:
        return (await runner.read(session, OWNER, "night.summary", args))["result"]


async def test_night_summary_carries_the_page_browsers_use_by_caller():
    await _seed_day()
    pb = (await _summary(night="2026-12-02"))["page_browser"]
    assert pb["research"]["looks"] == 4 and pb["research"]["found"] == 1
    assert pb["research"]["would_not_load"] == 1 and pb["research"]["let_go"] == 1
    assert pb["research"]["seconds_per_look"] == 20.0
    assert (pb["research"]["busy_s"], pb["research"]["wait_s"]) == (120, 30)
    assert pb["catch_up"]["seconds_per_look"] == 10.0
    assert "launch" not in pb, "a caller with no figure is not listed"


async def test_night_summary_says_which_missions_were_held_and_why():
    await _seed_day()
    held = (await _summary(night="2026-12-02"))["missions_held"]["read_mail"]
    assert held["ticked_hours"] == 4 and held["held"] == {"peak_hours": 3}
    assert "outside_ticked_hours" not in held["held"]
    assert held["ran_hours"] == 1 and held["did_not_run_hours"] == 3


async def test_night_summary_gives_each_run_its_numbers_and_the_missions_totals():
    await _seed_day()
    got = await _summary(night="2026-12-02")
    assert {r["mission"]: r["counts"]["items"] for r in got["runs"]} == {"read_mail": 3, "research_employers": 0}
    assert all("seconds" in r for r in got["runs"])
    assert got["runs_by_mission"]["research_employers"] == {
        "runs": 1, "seconds": 1800, "items": 0, "page_loads": 0, "usd": 1.5, "idle_runs": 1}
    assert got["runs_by_mission"]["read_mail"]["items"] == 3 and got["runs_by_mission"]["read_mail"]["idle_runs"] == 0


async def test_night_summary_says_what_the_night_left_and_keeps_every_old_key():
    await _seed_day()
    got = await _summary(night="2026-12-02")
    assert got["left"]["boards"] == {"owed": 100, "done": 40, "left": 60}
    for key in ("night", "from", "to", "runs", "postings", "board_feed", "notifications_raised", "scorecard", "tunnel",
                "cost", "window"):
        assert key in got


async def test_a_day_with_no_tally_says_it_is_not_complete_and_invents_no_zero():
    got = await _summary(night="2026-12-01")
    assert got["page_browser"] == {} and got["missions_held"] == {}
    assert got["left"]["complete"] is False and got["left"]["boards"]["owed"] is None


async def test_the_missions_list_carries_today_for_missions_with_figures_and_null_for_the_rest(client):
    await _seed_day()
    listed = {m["key"]: m for m in (await client.get("/api/v1/missions")).json()["missions"]}
    research = listed["research_employers"]["today"]
    assert research["page_browser"] == {"looks": 6, "found": 1, "would_not_load": 1, "let_go": 1,
                                        "seconds_per_look": round(100 / 6, 1), "busy_seconds": 120,
                                        "waiting_seconds": 30}
    assert research["idle_runs"] == 1 and research["ticked_hours"] == 4
    mail = listed["read_mail"]["today"]
    assert mail["held"] == {"peak_hours": 3}
    assert mail["skips"] == [{"at": NOW.replace(hour=10).isoformat(), "why": "Claude peak hours were on"}]
    assert "page_browser" not in mail
    assert listed["read_boards"]["today"]["left"]["boards"] == {"owed": 100, "done": 40, "left": 60}
    assert listed["sweep_stuck"]["today"] is None
    assert listed["read_mail"]["last_run"]["counts"]["items"] == 3


async def test_the_missions_list_and_night_summary_take_no_writers_turn(client):
    await _seed_day()
    with turns_recorded() as turns:
        assert (await client.get("/api/v1/missions")).status_code == 200
        await _summary(reader=True, night="2026-12-02")
    assert not turns.waits and not turns.ends, "a measure's read asked for the writer's turn"


def test_skips_fold_consecutive_hours_into_one_entry_and_keep_at_most_three_newest_first():
    skips = measures.skips_of({
        "peak_hours": [f"2026-12-02T{h:02d}:00:00+00:00" for h in (8, 9, 10)],
        "search_paused": ["2026-12-02T05:00:00+00:00"], "held_wait": ["2026-12-02T01:00:00+00:00"],
        "held_skip": ["2026-12-02T02:00:00+00:00"], "outside_ticked_hours": ["2026-12-02T11:00:00+00:00"]})
    assert len(skips) == 3
    assert skips[0] == {"at": "2026-12-02T10:00:00+00:00", "why": "Claude peak hours were on"}
    assert skips[1]["why"] == "Search activity was paused"
    assert all("outside" not in s["why"] for s in skips)
