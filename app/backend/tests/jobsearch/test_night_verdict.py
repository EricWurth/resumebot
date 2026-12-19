"""night.verdict (docs/PRD.md path 50.5; the owner, 2026-12-03, D13): eight checks of whether a night finished without
error, each yes or no with its evidence, and clean when all eight are yes. Made-up rows and files in a temp data folder,
an injected clock; the action writes nothing."""

import os
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select, text

from app import db
from app.jobsearch.models import BrowserAttempt, BrowserItem, CostNight, MissionRun
from app.jobsearch.owner_actions import night_verdict, runner
from app.jobsearch.owner_actions.registry import REGISTRY
from app.jobsearch.pool import cost_report
from app.jobsearch.profile import schema
from app.jobsearch.work import hours
from tests.support import OWNER, pin_clock, save_settings

NEW_YORK = "America/New_York"
DAY = date(2026, 11, 10)
WINDOW = {"run_hours": {m: schema.grid_of(range(1, 7)) for m in schema.NETWORK_MISSIONS}}


def _local(d: int, h: int, m: int = 0) -> datetime:
    return datetime(2026, 11, d, h, m, tzinfo=hours.owner_zone()).astimezone(UTC)


def _stamp(at: datetime) -> str:
    return at.astimezone().isoformat(timespec="seconds")


@pytest.fixture
async def night(js, monkeypatch, tmp_path):
    """A data folder holding a good night for DAY, and the grids ticking 1 to 7 AM."""
    pin_clock(monkeypatch, datetime(2026, 11, 11, 13, 0, tzinfo=UTC), NEW_YORK)
    monkeypatch.setenv("RESUMEBOT_DATA_DIR", str(tmp_path))
    await save_settings(**WINDOW)
    (tmp_path / "logs").mkdir()
    win = _local(10, 3)
    lines = [f"{_stamp(win)} sys.window win={win.isoformat()} pid=1 free_mb_min=4096 loop_max_s_max=0.4",
             f"{_stamp(win)} turn.window win={win.isoformat()} pid=1 p0=work.item:3:1.2:0.1:0.9:1.5"]
    (tmp_path / "logs" / "night.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (tmp_path / "logs" / "engine.log").write_text(
        f"{_stamp(win)} engine 5 INFO app.x: all well\n", encoding="utf-8")
    made = _local(10, 7) + timedelta(minutes=30)
    backups = tmp_path / "backups"
    backups.mkdir()
    file = backups / "resumebot-20261110-123000Z.sqlite3.gz"
    file.write_bytes(b"x")
    os.utime(file, (made.timestamp(), made.timestamp()))
    (tmp_path / "logs" / "nightly-check-2026-11-11.md").write_text("passed\nexit code: 0\n", encoding="utf-8")
    async with db.session_factory()() as session:
        session.add(CostNight(owner=OWNER, night=DAY, total_usd=1.0, sessions=2,
                              data={"kinds": {"scout": {"refused": 0}}, "total": {}}))
        await session.commit()
    return tmp_path


async def _verdict(**args) -> dict:
    async with db.session_factory()() as session:
        return (await runner.read(session, OWNER, "night.verdict", {"night": "2026-11-10", **args}))["result"]


def _failing(got: dict) -> list[int]:
    return [c["n"] for c in got["checks"] if not c["ok"]]


async def _item() -> BrowserItem:
    async with db.session_factory()() as session:
        item = BrowserItem(owner=OWNER, kind="read", target="t1", domain="site.example.test", state="waiting",
                           next_at=_local(10, 3))
        session.add(item)
        await session.commit()
        return item


async def _attempts(item: BrowserItem, n: int, outcome: str, note: str | None = None) -> None:
    async with db.session_factory()() as session:
        for i in range(n):
            session.add(BrowserAttempt(owner=OWNER, item_id=item.id, kind="read", at=_local(10, 3, i),
                                       outcome=outcome, note=note))
        await session.commit()


async def test_a_good_night_is_clean_with_eight_yes_checks_and_its_window(night):
    got = await _verdict()
    assert [c["n"] for c in got["checks"]] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert all(c["ok"] and c["evidence"] for c in got["checks"]), got["checks"]
    assert got["clean"] is True and got["night"] == "2026-11-10"
    assert got["window"]["kind"] == "calendar day" and got["window"]["zone"] == NEW_YORK
    assert [n for n, _ in night_verdict.EXPECTED_NOT_ERRORS] == got["expected_not_errors"]


async def test_the_default_night_is_the_last_finished_one_and_says_the_rule(night):
    got = await _verdict(night=None)
    assert got["night"] == "2026-11-11" or got["night"] == "2026-11-10"
    assert "default_day_rule" in got


async def test_two_nights_give_two_answers(night):
    other = await _verdict(night="2026-11-09")
    first = await _verdict()
    assert other["night"] == "2026-11-09" and first["night"] == "2026-11-10"
    assert other["clean"] is False and first["clean"] is True


async def test_a_restart_in_the_day_fails_check_one(night):
    with (night / "logs" / "night.log").open("a", encoding="utf-8") as out:
        out.write(f"{_stamp(_local(10, 4))} start program=engine pid=2\n")
    got = await _verdict()
    assert _failing(got) == [1] and got["checks"][0]["evidence"]["restarts"] == 1 and got["clean"] is False


async def test_a_failed_run_fails_check_two_but_the_time_rule_does_not(night):
    async with db.session_factory()() as session:
        from app.jobsearch.missions import core as missions

        await missions.ensure(session, OWNER)
        run = await missions.open_run(session, OWNER, missions.READ, started_by="r", summary="", started={},
                                      at=_local(10, 3))
        run.outcome, run.summary = "failed", "The read failed: out of time at the block's end"
        await session.commit()
    assert (await _verdict())["clean"] is True
    async with db.session_factory()() as session:
        run = (await session.execute(select(MissionRun))).scalars().first()
        run.summary = "The read failed: boom"
        await session.commit()
    got = await _verdict()
    assert _failing(got) == [2] and got["checks"][1]["evidence"]["runs_failed"] == ["The read failed: boom"]


async def test_a_refused_session_fails_check_two(night):
    async with db.session_factory()() as session:
        row = await session.scalar(select(CostNight))
        row.data = {"kinds": {"scout": {"refused": 2}}, "total": {}}
        await session.commit()
    assert _failing(await _verdict()) == [2]


async def test_check_two_says_apart_the_answers_refused_and_the_sessions_that_found_nothing(night):
    async with db.session_factory()() as session:
        row = await session.scalar(select(CostNight))
        row.data = {"kinds": {"scout": {"refused": 0, "found_nothing": 3},
                              "titles": {"refused": 0, "found_nothing": 4}}, "total": {}}
        await session.commit()
    got = await _verdict()
    evidence = got["checks"][1]["evidence"]
    assert _failing(got) == [] and "sessions_refused" not in evidence, "sessions that found nothing are no refusal"
    assert evidence["answers_refused"] == 0 and evidence["sessions_found_nothing"] == 7


async def test_an_error_with_a_traceback_fails_check_three_and_a_plain_error_does_not(night):
    log = night / "logs" / "engine.log"
    at = _stamp(_local(10, 4))
    with log.open("a", encoding="utf-8") as out:
        out.write(f"{at} engine 5 ERROR app.x: it was logged\n")
    assert (await _verdict())["clean"] is True
    with log.open("a", encoding="utf-8") as out:
        out.write(f"{at} engine 5 ERROR app.x: boom\nTraceback (most recent call last):\n  File x\nValueError: no\n")
    got = await _verdict()
    assert _failing(got) == [3] and got["checks"][2]["evidence"]["errors_with_traceback"] == 1


async def test_an_error_outside_the_day_is_not_counted(night):
    with (night / "logs" / "engine.log").open("a", encoding="utf-8") as out:
        out.write(f"{_stamp(_local(12, 4))} engine 5 ERROR app.x: boom\nTraceback (most recent call last):\n")
    assert (await _verdict())["clean"] is True


async def test_an_item_unreadable_for_a_defect_fails_check_three(night):
    item = await _item()
    await _attempts(item, 1, "unreadable", "the page showed a pop-up over the text")
    got = await _verdict()
    assert _failing(got) == [3] and got["checks"][2]["evidence"]["unreadable_for_a_defect"] == {"pop-up": 1}


async def test_an_item_unreadable_for_another_reason_is_not_a_defect(night):
    await _attempts(await _item(), 1, "unreadable", "no text on the page")
    assert (await _verdict())["clean"] is True


async def test_an_item_held_four_times_for_one_reason_fails_check_four_and_three_does_not(night):
    item = await _item()
    await _attempts(item, 3, "not_found", "gone from the site")
    assert (await _verdict())["clean"] is True
    await _attempts(item, 1, "not_found", "gone from the site")
    got = await _verdict()
    assert _failing(got) == [4] and got["checks"][3]["evidence"]["over_three"][0]["times"] == 4


async def test_a_slow_write_turn_or_an_engine_gap_fails_check_five(night):
    log = night / "logs" / "night.log"
    win = _local(10, 4)
    with log.open("a", encoding="utf-8") as out:
        out.write(f"{_stamp(win)} turn.window win={win.isoformat()} pid=1 p0=work.item:1:6.5:0:6:6.5\n")
    got = await _verdict()
    assert _failing(got) == [5] and got["checks"][4]["evidence"]["turn_held_max_s"] == 6.5
    log.write_text(log.read_text().replace(":6.5\n", ":1.0\n").replace(":6:6.5", ":6:1.0"), encoding="utf-8")
    with log.open("a", encoding="utf-8") as out:
        out.write(f"{_stamp(win)} sys.window win={win.isoformat()} pid=1 free_mb_min=4096 loop_max_s_max=31\n")
    assert _failing(await _verdict()) == [5]


async def test_a_long_hold_outside_ticked_hours_does_not_fail_check_five_but_a_slow_one_inside_does(night):
    log = night / "logs" / "night.log"
    out_win, in_win = _local(10, 16), _local(10, 4)
    with log.open("a", encoding="utf-8") as out:
        out.write(f"{_stamp(out_win)} turn.window win={out_win.isoformat()} pid=1 p0=work.item:1:120:0:100:120\n")
        out.write(f"{_stamp(out_win)} sys.window win={out_win.isoformat()} pid=1 free_mb_min=4096 loop_max_s_max=90\n")
        out.write(f"{_stamp(in_win)} turn.window win={in_win.isoformat()} pid=1 p0=work.item:1:3:0:3:3\n")
    got = await _verdict()
    assert _failing(got) == [] and got["checks"][4]["evidence"]["turn_held_max_s"] == 3.0
    with log.open("a", encoding="utf-8") as out:
        out.write(f"{_stamp(in_win)} turn.window win={in_win.isoformat()} pid=1 p1=work.item2:1:6:0:6:6\n")
    assert _failing(await _verdict()) == [5]


async def test_no_backup_in_two_hours_fails_check_six(night):
    for f in (night / "backups").iterdir():
        late = _local(10, 7) + timedelta(hours=3)
        os.utime(f, (late.timestamp(), late.timestamp()))
    assert _failing(await _verdict()) == [6]


async def test_a_missing_cost_row_or_nightly_check_fails_check_six(night):
    (night / "logs" / "nightly-check-2026-11-11.md").unlink()
    got = await _verdict()
    assert _failing(got) == [6] and got["checks"][5]["evidence"] == "not recorded"


async def test_a_nightly_check_that_exited_nonzero_fails_check_six(night):
    (night / "logs" / "nightly-check-2026-11-11.md").write_text("failed\nexit code: 1\n", encoding="utf-8")
    assert _failing(await _verdict()) == [6]


async def test_free_memory_under_one_and_a_half_gb_fails_check_seven(night):
    log = night / "logs" / "night.log"
    log.write_text(log.read_text().replace("free_mb_min=4096", "free_mb_min=1000"), encoding="utf-8")
    got = await _verdict()
    assert _failing(got) == [7] and got["checks"][6]["evidence"]["free_min_gb"] == 0.98


async def test_a_missing_source_is_no_and_not_recorded_never_yes_or_an_error(js, monkeypatch, tmp_path):
    pin_clock(monkeypatch, datetime(2026, 11, 11, 13, 0, tzinfo=UTC), NEW_YORK)
    monkeypatch.setenv("RESUMEBOT_DATA_DIR", str(tmp_path))
    await save_settings(**WINDOW)
    got = await _verdict()
    assert got["clean"] is False
    by_n = {c["n"]: c for c in got["checks"]}
    for n in (1, 2, 3, 5, 6, 7):
        assert by_n[n]["ok"] is False and str(by_n[n]["evidence"]).startswith("not recorded"), n
    monkeypatch.delenv("RESUMEBOT_DATA_DIR")
    assert (await _verdict())["clean"] is False


EXPECTED_LINES = {
    "bot checks and their pauses": "a bot check paused for a day the host",
    "a 429 rest": "the host answered 429 and was rested",
    "robots.txt not read for plain reads": "robots.txt was not read for a plain read",
    "boards unread because the time or pace ran out": "3 boards unread, the time ran out",
    "the page browser's hourly restart": "the page browser hourly restart",
    "dispatch.refused": "dispatch.refused for one ask",
    "the scout finding 0 roles": "the scout found 0 roles",
}


async def test_every_expected_not_error_is_listed_and_turns_no_check_red(night):
    assert set(EXPECTED_LINES) == {n for n, _ in night_verdict.EXPECTED_NOT_ERRORS}
    at = _stamp(_local(10, 4))
    with (night / "logs" / "engine.log").open("a", encoding="utf-8") as out:
        for line in EXPECTED_LINES.values():
            out.write(f"{at} engine 5 ERROR app.x: {line}\nTraceback (most recent call last):\n  File x\n")
    item = await _item()
    await _attempts(item, 5, "blocked", "a bot check")
    await _attempts(item, 1, "unreadable", "robots.txt closed the feed")
    got = await _verdict()
    assert got["clean"] is True, got["checks"]


async def test_the_verdict_is_a_registered_read_listed_by_the_door_and_takes_no_write_turn(night):
    assert REGISTRY["night.verdict"].writes is False
    assert "night.verdict" in {a["name"] for a in runner.listing()["actions"]}
    before = {t: (await _count(t)) for t in ("js_browser_attempts", "js_cost_nights", "js_mission_runs")}
    await _verdict()
    assert before == {t: (await _count(t)) for t in before}


async def _count(table: str) -> int:
    async with db.session_factory()() as session:
        return int(await session.scalar(text(f"select count(*) from {table}")) or 0)


# --- the board order (3.0.0; the owner, 2026-12-09: "Yeah, add tools to measure this.") -------------------------------

ORDER_CHECK = "boards unread longest went first"


async def _order_check(days: list[float | None]) -> dict:
    from tests.jobsearch.test_board_reads_record import seed_day

    await seed_day("system-a", DAY, days)
    got = await _verdict()
    named = [c for c in got["checks"] if c["name"] == ORDER_CHECK]
    assert named, "the verdict has no check that the boards unread longest went first"
    return named[0]


async def test_the_verdict_says_yes_when_a_weighted_order_put_the_longest_unread_first(night):
    check = await _order_check([12, 9, 9, 5, 3, 1])
    assert check["ok"] is True and check["evidence"]


async def test_the_verdict_says_no_when_the_order_was_reversed(night):
    check = await _order_check([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14])  # shortest unread read first
    assert check["ok"] is False and check["evidence"]


async def test_the_verdict_does_not_fail_correct_weighted_nights_by_chance(night):
    import random

    from app.jobsearch.owner_actions import board_reads

    rng = random.Random(300)
    failed = 0
    nights = 400
    for _ in range(nights):
        systems = []
        for name in "abc":  # three job systems of 5 to 9 boards, as a night reads them
            days = [float(rng.randint(0, 12)) for _ in range(rng.randint(5, 9))]
            # the real draw: Efraimidis-Spirakis, key u ** (1 / (1 + days)), best key first
            order = sorted(range(len(days)), key=lambda n: -((1.0 - rng.random()) ** (1.0 / (1.0 + days[n]))))
            position = {board: place for place, board in enumerate(order)}
            systems.append((name, days, [position[n] for n in range(len(days))]))
        failed += not board_reads.judge_order(systems)[0]
    assert failed / nights < 0.05


async def test_the_verdict_catches_a_reversed_order_over_several_job_systems(night):
    from app.jobsearch.owner_actions import board_reads

    days = [1.0, 2.0, 3.0, 4.0, 6.0, 9.0]
    systems = [(s, days, list(range(len(days)))) for s in "abc"]  # the shortest unread read first, in each
    assert board_reads.judge_order(systems)[0] is False


async def test_the_verdict_says_plainly_when_there_are_too_few_boards_to_judge(night):
    check = await _order_check([1, 3, 5, 9, 9, 12])  # six boards of one system are too few to call
    assert check["ok"] is True and "too few boards to judge" in str(check["evidence"])


async def test_a_cost_row_holding_only_the_tunnel_is_not_recorded_for_checks_two_and_six(night):
    async with db.session_factory()() as session:
        row = await session.scalar(select(CostNight))
        row.total_usd, row.sessions, row.data = 0.0, 0, {"tunnel": {"rx_bytes": 1, "tx_bytes": 0}}
        await session.commit()
    by_n = {c["n"]: c for c in (await _verdict())["checks"]}
    assert by_n[2]["ok"] is False and str(by_n[2]["evidence"]).startswith("not recorded")
    assert by_n[6]["ok"] is False


async def test_a_finished_day_with_no_session_and_a_tunnel_row_is_recorded_once_the_day_is_final(night, monkeypatch):
    """A day nothing started a session in has a zero-session report, not a missing one (checks 2 and 6)."""
    monkeypatch.setattr(cost_report, "_FINALISED", set())
    (night / "claude").mkdir()
    async with db.session_factory()() as session:
        row = await session.scalar(select(CostNight))
        row.total_usd, row.sessions, row.data = 0.0, 0, {"tunnel": {"rx_bytes": 1, "tx_bytes": 0}}
        await session.commit()
    async with db.session_factory()() as session:
        await cost_report.note_final(session, OWNER, DAY, night, datetime(2026, 11, 11, 13, 0, tzinfo=UTC))
        await session.commit()
    by_n = {c["n"]: c for c in (await _verdict())["checks"]}
    assert by_n[2]["ok"] is True and by_n[2]["evidence"]["sessions"] == 0
    assert by_n[6]["ok"] is True
    async with db.session_factory()() as session:
        row = await session.scalar(select(CostNight))
        assert row.data["tunnel"] == {"rx_bytes": 1, "tx_bytes": 0} and row.data["final"] is True


# --- 3.3.1: what the 12-12 morning check found the verdict could not see ---------------------------------------------


async def test_a_long_hold_in_a_place_outside_the_top_ten_still_fails_check_five(night):
    """The turn.window line lists only ten places, ranked by total held time; a function's own peak (`t_max` of its
    fn.window line) is exact for every place."""
    win = _local(10, 4)
    with (night / "logs" / "night.log").open("a", encoding="utf-8") as out:
        out.write(f"{_stamp(win)} fn.window function=other win={win.isoformat()} pid=1 t_max=6.954 t_wait_max=5.0\n")
    got = await _verdict()
    assert _failing(got) == [5] and got["checks"][4]["evidence"]["turn_held_max_s"] == 6.95


async def test_an_update_backup_is_not_the_nightly_backup_for_check_six(night):
    update = night / "backups" / "resumebot-20261110-125500Z-update.sqlite3.gz"
    update.write_bytes(b"x")
    late = _local(10, 7) + timedelta(minutes=55)
    os.utime(update, (late.timestamp(), late.timestamp()))
    got = await _verdict()
    assert got["clean"] is True
    backup = got["checks"][5]["evidence"]["backup"]
    assert backup["backup_made"] == night_verdict._when(_local(10, 7) + timedelta(minutes=30))
    (night / "backups" / "resumebot-20261110-123000Z.sqlite3.gz").unlink()
    assert _failing(await _verdict()) == [6], "an update backup alone is no nightly backup"


async def test_a_day_not_finished_says_so_with_its_end_for_the_checks_that_are_not_recorded(night):
    got = await _verdict(night="2026-11-12")
    by_n = {c["n"]: c for c in got["checks"]}
    assert by_n[6]["ok"] is False
    assert by_n[6]["evidence"] == "not recorded: day not finished (ends 07:00)"
    assert by_n[1]["evidence"].startswith("not recorded: day not finished")


async def test_an_item_held_over_three_times_by_code_fails_check_four_from_the_log(night):
    """The code worker's holds leave no attempt row: they are `browser.item ... outcome=held` lines."""
    at = _stamp(_local(10, 4))
    item = "11111111-2222-3333-4444-555555555555"
    held = (f'{at} engine 5 INFO app.x: browser.item id={item} kind=read outcome=held group=g '
            f'reason="its domain\'s next page is not due"\n')
    with (night / "logs" / "engine.log").open("a", encoding="utf-8") as out:
        out.write(held * 3)
    assert (await _verdict())["clean"] is True
    with (night / "logs" / "engine.log").open("a", encoding="utf-8") as out:
        out.write(held)
    got = await _verdict()
    assert _failing(got) == [4], got['checks'][3]
    over = got["checks"][3]["evidence"]["over_three"]
    assert over[0]["item"] == item and over[0]["times"] == 4
