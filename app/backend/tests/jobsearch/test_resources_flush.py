"""The night's resources reach the night log in 15-minute windows and are read back as the day (2.48.0,
`work/resources.py`, `pool/cost_report.py`): counters never reset, a restart's windows add up with the first
process's, the day splits into ticked hours and the rest, the sampler reads without a write turn and never raises.
Fakes only: a night file in a temp folder, injected platform and process tables, no real machine reads."""

import logging
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from app import db, night_log
from app import settings as app_settings
from app.jobsearch import off_turn
from app.jobsearch.fetch import traffic
from app.jobsearch.pool import cost_report
from app.jobsearch.work import clock, functions, resources
from tests.support import OWNER

WIN1 = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)
WIN2 = datetime(2026, 12, 1, 6, 15, tzinfo=UTC)
DAY = (datetime(2026, 12, 1, 5, 0, tzinfo=UTC), datetime(2026, 12, 2, 5, 0, tzinfo=UTC))


@pytest.fixture(autouse=True)
def fresh():
    resources.reset()
    traffic.meter.reset()
    night_log.forget_said()
    yield
    resources.uninstall()
    resources.reset()
    traffic.meter.reset()


@pytest.fixture
def log_file(tmp_path):
    """The night file in a temp folder, written through the same handler the programs use."""
    path = tmp_path / "logs" / night_log.FILE_NAME
    handler = night_log.NightHandler(path)
    logger = logging.getLogger("app.night")
    before = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    yield path
    logger.removeHandler(handler)
    logger.setLevel(before)


def day_of(tmp_path, ticked=lambda _w: True):
    return resources.read_day(tmp_path, *DAY, ticked=ticked)


# --- the windows ------------------------------------------------------------------------------------------------------


def test_counters_are_never_reset_and_a_windows_lines_are_the_change_since_the_last_flush(log_file, tmp_path):
    resources.plain("a.example.test", "feed", 200, 1000, 0, 3000, function=functions.READING_SITES)
    assert resources.flush(began=WIN1, ended=WIN1 + timedelta(minutes=15)) == 1
    resources.plain("a.example.test", "feed", 200, 500, 0, 900, function=functions.READING_SITES)
    resources.flush(began=WIN2, ended=WIN2 + timedelta(minutes=15))
    assert resources._c[(functions.READING_SITES, "down")] == 1500, "the counters only grow"
    day = day_of(tmp_path)
    assert day["in"][functions.READING_SITES]["down"] == 1500 and day["in"][functions.READING_SITES]["reqs"] == 2
    assert day["windows"] == {"2026-12-01T06:00Z", "2026-12-01T06:15Z"}


def test_a_window_with_nothing_to_say_writes_nothing(log_file):
    assert resources.flush(began=WIN1, ended=WIN1 + timedelta(minutes=15)) == 0
    assert not log_file.exists()


def test_window_deltas_from_two_pids_for_one_day_sum_to_the_days_total(log_file, tmp_path, monkeypatch):
    monkeypatch.setattr(os, "getpid", lambda: 111)
    resources.plain("a.example.test", "feed", 200, 1000, 0, 1000, function=functions.READING_SITES)
    resources.flush(began=WIN1, ended=WIN1 + timedelta(minutes=15))
    resources.reset()  # a restart: the new process counts from nothing
    monkeypatch.setattr(os, "getpid", lambda: 222)
    resources.plain("a.example.test", "feed", 200, 2500, 0, 2500, function=functions.READING_SITES)
    resources.flush(began=WIN1, ended=WIN1 + timedelta(minutes=15))
    day = day_of(tmp_path)
    assert day["in"][functions.READING_SITES]["down"] == 3500 and day["pids"] == {"111", "222"}


def test_traffic_new_night_no_longer_zeroes_anything_and_the_nights_figure_is_a_difference():
    start = list(traffic._plain)  # the module's counters survive other tests on the worker: compare to this
    traffic.plain_request("a.example.test", "feed")
    traffic.plain_bytes(1000, "a.example.test")
    traffic.new_night()
    assert traffic.figures()["plain_requests"] == 0, "tonight's figure begins at the night's start"
    traffic.plain_request("a.example.test", "feed")
    traffic.plain_bytes(400, "a.example.test")
    got = traffic.figures()
    assert (got["plain_requests"], got["plain_bytes"]) == (1, 400)
    assert traffic._plain == [start[0] + 2, start[1] + 1400], "the counter itself went on"


async def test_a_stop_flushes_the_open_window_and_the_day_reader_reads_rotated_files_across_pids(log_file, tmp_path):
    resources.plain("a.example.test", "feed", 200, 700, 0, 700, function=functions.READING_SITES)
    await traffic.stop_meter()
    assert "fn.window" in log_file.read_text(encoding="utf-8") and " final=yes" in log_file.read_text(encoding="utf-8")
    # the file was set aside: its lines are in night.log.1, a later window's in night.log
    rotated = log_file.with_name("night.log.1")
    log_file.replace(rotated)
    stamp = "2026-12-01T06:20:00-05:00"
    log_file.write_text(f"{stamp} fn.window function=reading_sites program=engine pid=9 win=2026-12-01T06:15Z "
                        "reqs=2 down=300\n", encoding="utf-8")
    assert resources.log_files(tmp_path) == [rotated, log_file]
    window = resources.window_start(datetime.now(UTC))
    assert window.minute % 15 == 0
    day = resources.read_day(tmp_path, datetime(2000, 1, 1, tzinfo=UTC), datetime(2100, 1, 1, tzinfo=UTC),
                             ticked=lambda _w: True)
    assert day["in"][functions.READING_SITES]["down"] == 1000, "the rotated file and the open one are summed"


def test_only_windows_inside_the_ticked_hours_go_into_the_headline_the_rest_go_outside(log_file, tmp_path):
    resources.plain("a.example.test", "feed", 200, 1000, 0, 1000, function=functions.READING_SITES)
    resources.flush(began=WIN1, ended=WIN1 + timedelta(minutes=15))
    resources.plain("a.example.test", "feed", 200, 400, 0, 400, function=functions.READING_SITES)
    resources.flush(began=WIN2.replace(hour=12), ended=WIN2.replace(hour=12) + timedelta(minutes=15))
    day = day_of(tmp_path, ticked=lambda win: win.hour < 10)
    assert day["in"][functions.READING_SITES]["down"] == 1000
    assert day["out"][functions.READING_SITES]["down"] == 400
    report = cost_report.functions_report(day, {}, {}, "out")
    assert report[functions.READING_SITES]["bandwidth"]["kb_down"] == 0.4


def test_a_window_outside_the_day_is_not_read_and_a_line_that_cannot_be_read_is_skipped(log_file, tmp_path):
    resources.plain("a.example.test", "feed", 200, 1000, 0, 1000, function=functions.READING_SITES)
    resources.flush(began=WIN1 + timedelta(days=2), ended=WIN1 + timedelta(days=2, minutes=15))
    with log_file.open("a", encoding="utf-8") as out:
        out.write("garbage fn.window win=not-a-time\nnot a line\n")
    assert day_of(tmp_path)["in"] == {}


async def test_note_night_forces_a_flush_before_the_report_is_built(js, tmp_path, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(resources, "flush", lambda *a, **k: calls.append("flush") or 0)
    real = cost_report.report_night

    async def report(*args, **kwargs):
        calls.append("report")
        return await real(*args, **kwargs)

    monkeypatch.setattr(cost_report, "report_night", report)
    (tmp_path / "claude").mkdir()
    cost_report._EXAMINED.clear()
    async with db.session_factory()() as session:
        await cost_report.note_night(session, OWNER, tmp_path)
    assert calls[:2] == ["flush", "report"]


# --- the figures the cost row stores ----------------------------------------------------------------------------------


def _blank_day() -> dict:
    return {"in": {}, "out": {}, "sys_in": {}, "sys_out": {}, "turn": {}, "restarts": 0, "pids": set(),
            "windows": set()}


def test_per_job_figures_are_null_not_zero_when_no_posting_was_added_and_the_projection_needs_seven_days():
    day = _blank_day()
    day["in"][functions.READING_SITES] = {**resources._blank(), "down": 5_000_000, "w": 100.0, "w_net": 60.0}
    system, head = cost_report.system_report(day, 0, 0.5, 3.0, [])
    assert head["jobs_added"] == 0
    assert all(head[k] is None for k in ("cents_per_job", "kb_per_job", "machine_s_per_job", "work_s_per_job",
                                         "claude_kb_per_job_est"))
    assert system["proj_gb_month"] is None and system["data_total_gb"] == pytest.approx(0.505)
    system, head = cost_report.system_report(day, 10, 0.5, 3.0, [0.5] * 5)
    assert system["proj_gb_month"] is None, "six rows are fewer than seven days"
    assert head["cents_per_job"] == pytest.approx(30.0) and head["kb_per_job"] == pytest.approx(500.0)
    assert head["work_s_per_job"] == pytest.approx(6.0)
    system, _ = cost_report.system_report(day, 10, 0.5, 3.0, [0.5] * 6)
    assert system["proj_gb_month"] == pytest.approx(30 * (0.5 * 6 + 0.505) / 7, abs=0.1)


def test_a_function_block_has_its_unit_its_per_unit_figures_and_what_its_categories_explain():
    mine = {**resources._blank(), "w": 100.0, "w_net": 70.0, "c": 50.0, "reqs": 10, "down": 2_000_000, "up": 1000,
            "pdown": 3_000_000, "loads": 4, "dead_failed": 200_000, "no_news": 100_000, "t_held": 4.0, "t_stmt": 1.0,
            "t_wait": 2.0, "cats": {"net": 40.0, "pace": 30.0, "lease": 10.0}}
    mine["busy"] = {"file_lock": 2.0}
    claude = {"usd": 0.9, "sessions": 3.0, "up": 4_000_000.0, "down": 1_000_000.0, "webfetch": 2.0, "door_s": 5.0,
              "page_s": 6.0, "session_s": 30.0}
    block = cost_report.function_block(functions.READING_SITES, mine, claude, 9)
    assert block["unit"] == "site read" and block["units"] == 9 and block["cents_per_unit"] == pytest.approx(10.0)
    assert block["bandwidth"]["kb_down"] == 5000.0 and block["bandwidth"]["dead_failed_kb"] == 200.0
    assert block["bandwidth"]["claude_mb_up_est"] == 4.0 and block["bandwidth"]["webfetch_calls"] == 2
    s = block["seconds"]
    assert (s["w"], s["w_net"], s["per_unit"], s["net_per_unit"]) == (100.0, 70.0, 11.11, 7.78)
    assert s["explained_pct"] == 80.0 and s["categories"]["other"] == 20.0
    assert s["claude_model_queue_s"] == 19.0
    t = block["turn"]
    assert (t["held_s"], t["idle_s"], t["stmt_s"], t["wait_s"], t["busy"]) == (4.0, 3.0, 1.0, 2.0, {"file_lock": 2.0})
    assert block["claude_cli"] == {"cpu_s": None, "peak_mb": None}


def test_a_function_with_nothing_to_show_has_no_block():
    assert cost_report.functions_report(_blank_day() | {"in": {functions.MAIL: resources._blank()}}, {}, {}) == {}


async def test_the_cost_row_holds_the_functions_system_and_the_outside_blocks(js, tmp_path, monkeypatch, log_file):
    from tests.jobsearch import test_cost_report as base

    monkeypatch.setattr(base.settings, "timezone", "America/New_York")
    resources.plain("a.example.test", "feed", 200, 4000, 0, 4000, function=functions.READING_SITES)
    resources.flush(began=base.INSIDE, ended=base.INSIDE + timedelta(minutes=15))
    resources.plain("a.example.test", "feed", 200, 900, 0, 900, function=functions.READING_SITES)
    resources.flush(began=base.START + timedelta(hours=10), ended=base.START + timedelta(hours=10, minutes=15))
    await base._world(tmp_path)
    folder = tmp_path / "logs"
    folder.mkdir(exist_ok=True)
    folder.joinpath("night.log").write_text(log_file.read_text(encoding="utf-8"), encoding="utf-8")
    async with db.session_factory()() as session:
        report = await cost_report.report_night(session, OWNER, base.NIGHT, tmp_path, store=False)
    assert report is not None
    got = report["functions"]
    assert got[functions.ANALYSING]["usd"] == pytest.approx(1.5) and got[functions.ANALYSING]["units"] == 3
    assert got[functions.ANALYSING]["cents_per_unit"] == pytest.approx(50.0)
    assert got[functions.PACKETS]["usd"] == pytest.approx(2.0)
    assert got[functions.READING_SITES]["bandwidth"]["kb_down"] == 4.0
    assert report["outside_ticked"][functions.READING_SITES]["bandwidth"]["kb_down"] == 0.9
    assert report["head"]["jobs_added"] == 0 and report["head"]["cents_per_job"] is None
    assert "data_total_gb" in report["system"] and report["system"]["proj_gb_month"] is None


async def test_a_night_with_no_claude_session_stores_no_row_but_its_windows_are_still_in_the_log(js, tmp_path,
                                                                                           log_file):
    resources.plain("a.example.test", "feed", 200, 4000, 0, 4000, function=functions.READING_SITES)
    resources.flush(began=WIN1, ended=WIN1 + timedelta(minutes=15))
    async with db.session_factory()() as session:
        assert await cost_report.report_night(session, OWNER, date(2026, 12, 1), tmp_path) is None
    assert "fn.window" in log_file.read_text(encoding="utf-8")


def test_the_day_digest_writes_one_line_per_function_one_head_and_one_sys(caplog):
    from app.jobsearch.work import scorecard

    caplog.set_level(logging.INFO)
    day = _blank_day()
    day["in"][functions.READING_SITES] = {**resources._blank(), "down": 2000, "w": 10.0, "w_net": 8.0, "t_held": 2.0,
                                          "t_stmt": 0.5}
    system, head = cost_report.system_report(day, 0, 0.0, 1.0, [])
    report = {"night": "2026-12-01", "functions": cost_report.functions_report(
        day, {functions.READING_SITES: {"usd": 1.0, "sessions": 2.0, "up": 0.0, "down": 0.0, "webfetch": 0.0,
                                        "door_s": 0.0, "page_s": 0.0, "session_s": 0.0}}, {functions.READING_SITES: 4}),
              "system": system, "head": head}
    scorecard.night_digest(report)
    said = [r.getMessage() for r in caplog.records if r.name == "app.night.hb"]
    assert [m.split(" ")[0] for m in said] == ["night.fn", "night.head", "night.sys"]
    assert "function=reading_sites" in said[0] and "cents_per_unit=25" in said[0] and "turn_idle_pct=75" in said[0]
    assert "cents_per_job=none" in said[1]


# --- the sampler ------------------------------------------------------------------------------------------------------


def test_a_pid_that_windows_gave_to_a_stranger_after_its_parent_ended_is_not_taken_for_a_child():
    table = {1: {"ppid": 0, "created": 100.0, "priv": 0}, 2: {"ppid": 1, "created": 150.0, "priv": 0},
             3: {"ppid": 1, "created": 50.0, "priv": 0}, 4: {"ppid": 2, "created": 160.0, "priv": 0}}
    assert sorted(resources.descendants(table, 1)) == [1, 2, 4]


def test_the_macos_path_reads_one_ps_and_walks_the_tree_behind_a_faked_platform(monkeypatch):
    monkeypatch.setattr(resources, "PLATFORM", "darwin")
    out = ("    1     0   1000 0:01.50 /sbin/launchd\n   20     1   2048 1-02:03:04.50 /bin/node\n"
           "   30    20   4096 0:00.25 claude\n   99     0    512 0:00.10 stranger\nbad line\n")
    table = resources.processes(run=lambda: out)
    assert set(table) == {1, 20, 30, 99}
    got = resources.read_tree({"engine": 1}, table=table, reader=lambda _pid: None)
    assert got["engine"]["procs"] == 3
    assert got["engine"]["mb"] == pytest.approx((1000 + 2048 + 4096) * 1024 / (1024 * 1024))
    assert got["engine"]["cpu_s"] == pytest.approx(1.5 + 86400 + 2 * 3600 + 3 * 60 + 4.5 + 0.25)


def test_the_page_browser_is_told_from_the_boards_own_browser_by_its_command_line_read_once_per_root():
    table = {1: {"ppid": 0, "created": 1.0, "priv": 0, "name": "python.exe"},
             2: {"ppid": 1, "created": 2.0, "priv": 0, "name": "camoufox.exe"},
             3: {"ppid": 1, "created": 3.0, "priv": 0, "name": "camoufox.exe"}}
    asked: list[int] = []

    def reader(pid: int) -> str:
        asked.append(pid)
        return "camoufox --profile C:\\data\\page-profile" if pid == 2 else "camoufox --profile C:\\data\\other"

    for _ in range(2):
        got = resources.read_tree({"engine": 1}, table=table, reader=reader)
    assert set(got) == {"engine", "page_browser", "own_browser"}
    assert sorted(asked) == [2, 3], "each root's command line is read once"


def test_the_sampler_never_raises_and_a_root_that_cannot_be_opened_warns_once(caplog, monkeypatch, tmp_path):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(resources, "PLATFORM", "darwin")

    def broken() -> str:
        raise OSError("no ps")

    for _ in range(3):
        assert resources.processes(run=broken) == {}
        assert resources.sample_tree(tmp_path / "missing", table={}) == {}
    resources.sample_self()
    resources.sample_pool()
    resources.sample_disk(tmp_path / "missing" / "deeper")
    warned = [r for r in caplog.records if "res.warn" in r.getMessage()]
    kinds = [r.getMessage().split("what=")[1].split(" ")[0] for r in warned]
    assert sorted(kinds) == ["machine", "processes"], "one warning for each thing that failed, then it goes on"


def test_debug_mode_off_saves_no_stall_stack_and_no_per_program_io(tmp_path, monkeypatch):
    monkeypatch.setattr(app_settings.settings, "debug", False)
    resources.note_late(3.0, 900.0)
    assert resources._state["stall"] is None and resources._c[(resources.SYS, "loop_b6")] == 1
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "engine.pid").write_text('{"pid": 1, "mark": 1}', encoding="utf-8")
    table = {1: {"ppid": 0, "created": 1.0, "priv": 1024 * 1024, "cpu_s": 4.0, "io": 5 * 1024 * 1024, "name": "python"}}
    resources.sample_tree(tmp_path, table=table, reader=lambda _p: None, cores=4)
    assert resources._c[(resources.SYS, "cpu_s:engine")] == pytest.approx(4.0)
    assert (resources.SYS, "io_mb:engine") not in resources._c


def test_debug_mode_on_adds_the_per_program_io(tmp_path, monkeypatch):
    monkeypatch.setattr(app_settings.settings, "debug", True)
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "engine.pid").write_text('{"pid": 1, "mark": 1}', encoding="utf-8")
    table = {1: {"ppid": 0, "created": 1.0, "priv": 1024 * 1024, "cpu_s": 4.0, "io": 5 * 1024 * 1024, "name": "python"}}
    resources.sample_tree(tmp_path, table=table, reader=lambda _p: None, cores=4)
    assert resources._c[(resources.SYS, "io_mb:engine")] == pytest.approx(5.0)


def test_the_tree_sample_adds_cpu_and_io_since_the_last_one_and_a_new_pid_adds_all_its_own(tmp_path):
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "engine.pid").write_text('{"pid": 1, "mark": 1}', encoding="utf-8")

    def table(cpu: float, extra: bool) -> dict:
        t = {1: {"ppid": 0, "created": 1.0, "priv": 2 * 1024 * 1024, "cpu_s": cpu, "io": 1024 * 1024, "name": "python"}}
        if extra:
            t[2] = {"ppid": 1, "created": 2.0, "priv": 1024 * 1024, "cpu_s": 3.0, "io": 0, "name": "node"}
        return t

    resources.sample_tree(tmp_path, table=table(10.0, False), reader=lambda _p: None, cores=4)
    resources.sample_tree(tmp_path, table=table(16.0, True), reader=lambda _p: None, cores=4)
    assert resources._c[(resources.SYS, "cpu_s:engine")] == pytest.approx(10.0 + 6.0 + 3.0)
    assert resources._g["mb:engine"][1] == 3.0 and resources._g["procs:engine"][1] == 2


def test_no_psutil_is_imported_anywhere_in_the_app():
    root = Path(__file__).resolve().parents[2] / "app"
    offenders = [str(p) for p in root.rglob("*.py") if "psutil" in p.read_text(encoding="utf-8", errors="replace")]
    assert offenders == []


async def test_the_sampler_and_the_flush_take_no_write_turn_and_write_log_lines_only(js, log_file):
    turns: list[float | None] = []
    db.turn_ends.append(lambda _waited, held: turns.append(held))
    try:
        resources.sample_self()
        resources.sample_pool()
        resources.note_late(0.2, 1.0)
        await resources.run("engine", None, ticks=3, sleep=_instant, now=_counter())
        await resources.pages(None)
        resources.plain("a.example.test", "feed", 200, 10, 0, 10, function=functions.READING_SITES)
        assert resources.flush(final=True) >= 1
    finally:
        db.turn_ends.pop()
    assert turns == [], "no write turn was taken"


async def _instant(_seconds: float) -> None:
    return None


def _counter():
    state = {"t": 0.0}

    def now() -> float:
        state["t"] += 1.0
        return state["t"]

    return now


def test_a_late_wake_fills_the_lateness_histogram_and_a_stall_saves_the_stack_once_a_minute(log_file, monkeypatch):
    monkeypatch.setattr(app_settings.settings, "debug", True)  # the stack is kept in debug mode only (2026-12-04)
    resources.note_late(0.01, 100.0)
    resources.note_late(0.3, 101.0)
    resources.note_late(2.5, 102.0)
    first = resources._state["stall"]
    resources.note_late(3.0, 110.0)  # inside the minute: no second stack
    assert resources._state["stall"] is first and first is not None and first[0] == 2.5
    assert resources._c[(resources.SYS, "loop_n")] == 4 and resources._c[(resources.SYS, "loop_b0")] == 1
    assert resources._c[(resources.SYS, "loop_b3")] == 1 and resources._c[(resources.SYS, "loop_b6")] == 2
    assert resources._max[(resources.SYS, "loop_max_s")] == 3.0
    resources.flush(began=WIN1, ended=WIN1 + timedelta(minutes=15))
    text = log_file.read_text(encoding="utf-8")
    assert "sys.window" in text and "loop_max_s_max=3" in text and "stall_s_max=2.5" in text


# --- the turn's lines -------------------------------------------------------------------------------------------------


def test_the_turn_line_names_the_top_ten_places_and_each_function_has_its_turns_and_busy_counts(log_file, tmp_path):
    for i in range(12):
        resources.note_turn("engine", functions.PARSING, f"app.jobsearch.x.m{i}:run:{i}", 0.01 * i, 1.0 + i, 0.5, 0.0)
    resources.note_turn("engine", functions.PARSING, "app.jobsearch.x.m0:run:0", 0.5, None, 0.0, 0.0)
    resources.busy("turn_timeout", functions.PARSING)
    resources.busy("file_lock", functions.PARSING)
    resources.flush(began=WIN1, ended=WIN1 + timedelta(minutes=15))
    text = log_file.read_text(encoding="utf-8")
    turn = next(line for line in text.splitlines() if " turn.window " in line)
    assert " p10=" in turn and " p11=" not in turn
    assert turn.index(" p1=m11.run:11:") > 0, "the place that held longest is first"
    day = day_of(tmp_path)
    fn = day["in"][functions.PARSING]
    assert fn["t_n"] == 12 and fn["t_held"] == pytest.approx(sum(1.0 + i for i in range(12)))
    assert fn["busy"] == {"turn_timeout": 1.0, "file_lock": 1.0}
    assert fn["t_wait"] == pytest.approx(sum(0.01 * i for i in range(12)) + 0.5)


def test_the_logs_carry_no_query_no_token_no_key_and_no_posting_text(log_file):
    resources.plain("jobs.example.test", "feed", 200, 100, 0, 100, function=functions.READING_SITES)
    resources.page_response(functions.READING_ROLE_PAGES, "cdn.tracker.test", False, "script", 50, 5)
    acc = functions.Accumulator(functions.READING_SITES, "item")
    acc.add(bytes_down=10)
    acc.close("ok")
    resources.flush(began=WIN1, ended=WIN1 + timedelta(minutes=15))
    text = log_file.read_text(encoding="utf-8")
    assert "?" not in text and "token" not in text.lower() and "secret" not in text.lower()
    assert "http" not in text and "jobs.example.test" in text, "hosts are named, nothing more of an address"
    assert len(text.splitlines()) <= 4, "about four lines for a window"
    for line in text.splitlines():
        assert len(line) < 1200


def test_what_the_clock_ledger_records_goes_into_the_functions_window_line(log_file, tmp_path, monkeypatch):
    fake = type("T", (), {"t": 0.0, "__call__": lambda self: self.t})()
    monkeypatch.setattr(clock, "PERF", fake)
    with clock.span(functions.READING_SITES):
        with clock.wait("pace"):
            fake.t = 6.0
        fake.t = 10.0
    resources.flush(began=WIN1, ended=WIN1 + timedelta(minutes=15))
    fn = day_of(tmp_path)["in"][functions.READING_SITES]
    assert fn["w"] == 10.0 and fn["w_net"] == 4.0 and fn["cats"]["pace"] == 6.0 and fn["spans"] == 1


async def test_the_page_program_writes_its_own_window_at_a_quarter_hour_and_at_its_stop(log_file, monkeypatch):
    now = {"t": datetime(2026, 12, 1, 6, 5, tzinfo=UTC)}
    monkeypatch.setattr(resources, "NOW", lambda: now["t"])
    resources._state["program"] = "page"
    resources.sample_self()
    resources._page_window()  # begins the first window: nothing is written
    assert not log_file.exists()
    now["t"] = datetime(2026, 12, 1, 6, 16, tzinfo=UTC)
    resources._page_window()  # the quarter hour passed: the window that ended is written
    first = log_file.read_text(encoding="utf-8")
    assert "sys.window" in first and "program=" in first and " win=2026-12-01T06:00Z" in first
    resources.sample_self()
    await resources.stop()  # the stop writes the open window, final
    assert " final=yes" in log_file.read_text(encoding="utf-8")


def test_watchdog_names_the_frame_that_blocks_the_loop_thread(caplog):
    import logging
    import threading

    resources.reset()
    dog = resources.StallWatchdog(threading.get_ident(), threshold=0.3, interval=0.05)
    dog.start()
    try:
        with caplog.at_level(logging.ERROR):
            dog.due = dog.clock() - 1.0  # the beat is already a second late
            _blocked_here_for_a_moment()
    finally:
        dog.stop()
    assert "_blocked_here_for_a_moment" in (dog.stack or "")
    assert caplog.text.count("event loop stalled") == 1
    assert not dog._runner.is_alive()


def _blocked_here_for_a_moment():
    import time

    time.sleep(0.4)  # longer than the 0.3 s threshold, so the watchdog fires once


def test_note_late_uses_the_watchdogs_capture(monkeypatch):
    monkeypatch.setattr(app_settings.settings, "debug", True)
    resources.reset()
    resources._state["watch_stack"] = "x.py:blocker:1"
    resources.note_late(3.0, 500.0)
    assert resources._state["stall"] == (3.0, "x.py:blocker:1")


# --- the debug lines of the keyed-turn measurement (lane 2F): reader places, page faults, optimize --------------------


async def test_a_slow_reader_is_a_place_and_a_count_in_the_window_and_never_text(js, log_file, monkeypatch):
    from sqlalchemy import text

    monkeypatch.setattr(app_settings.settings, "debug", True)
    monkeypatch.setattr(db, "READ_PLACE_SECONDS", 0.0, raising=False)  # every reader counts: no sleeping in a test
    resources.install("engine")
    async with db.read_session_factory()() as reader:
        await reader.execute(text("SELECT 'posting text that must never be logged'"))
        await reader.commit()
    resources.flush(began=WIN1, ended=WIN1 + timedelta(minutes=15))
    text_ = log_file.read_text(encoding="utf-8")
    line = next(row for row in text_.splitlines() if " read.window " in row)
    assert "test_resources_flush" in line and " r1=" in line
    assert "posting text" not in text_ and "SELECT" not in text_


async def test_a_slow_reader_that_never_commits_is_named_by_the_code_that_began_it(js, log_file, monkeypatch):
    """`off_turn.reading` leaves its reader open at the end of its block: the session closes it in a task of its own,
    with no frame of the app on the stack, so the place is the one its first statement came from."""
    from sqlalchemy import text

    monkeypatch.setattr(app_settings.settings, "debug", True)
    monkeypatch.setattr(db, "READ_PLACE_SECONDS", 0.0)
    resources.install("engine")
    async with db.session_factory()() as session, off_turn.reading(session) as reader:
        await reader.execute(text("SELECT 1"))
    resources.flush(began=WIN1, ended=WIN1 + timedelta(minutes=15))
    line = next(row for row in log_file.read_text(encoding="utf-8").splitlines() if " read.window " in row)
    assert "test_resources_flush.test_a_slow_reader_that_never_commits" in line and " r2=" not in line


async def test_a_slow_reader_begun_by_the_shared_look_is_named_by_the_step_that_looked(js, log_file, monkeypatch):
    monkeypatch.setattr(app_settings.settings, "debug", True)
    monkeypatch.setattr(db, "READ_PLACE_SECONDS", 0.0)
    resources.install("engine")
    async with db.session_factory()() as session:
        assert await off_turn.no_role(session)
    resources.flush(began=WIN1, ended=WIN1 + timedelta(minutes=15))
    line = next(row for row in log_file.read_text(encoding="utf-8").splitlines() if " read.window " in row)
    assert "test_resources_flush.test_a_slow_reader_begun_by_the_shared_look" in line


async def test_a_reader_under_the_limit_is_not_a_place(js, log_file, monkeypatch):
    from sqlalchemy import text

    monkeypatch.setattr(app_settings.settings, "debug", True)
    monkeypatch.setattr(db, "READ_PLACE_SECONDS", 3600.0, raising=False)
    resources.install("engine")
    async with db.read_session_factory()() as reader:
        await reader.execute(text("SELECT 1"))
        await reader.commit()
    resources.flush(began=WIN1, ended=WIN1 + timedelta(minutes=15))
    assert " read.window " not in log_file.read_text(encoding="utf-8")


def test_a_stall_names_the_page_faults_it_took_in_the_log_and_the_window(log_file, monkeypatch, caplog):
    import logging
    import threading

    monkeypatch.setattr(app_settings.settings, "debug", True)
    faults = {"now": 1_000}
    monkeypatch.setattr(resources, "page_faults", lambda: faults["now"], raising=False)
    resources.reset()
    at = {"now": 100.0}
    dog = resources.StallWatchdog(threading.get_ident(), threshold=0.3, clock=lambda: at["now"])
    dog.due = 101.0
    dog.check()  # the loop is on time: the count the stall is measured from
    at["now"], faults["now"] = 102.0, 1_750  # the beat is a second late and 750 faults were taken meanwhile
    with caplog.at_level(logging.ERROR):
        dog.check()
        dog.check()  # one line for the stall
    assert caplog.text.count("page faults +750") == 1
    resources.note_late(3.0, 900.0)
    resources.flush(began=WIN1, ended=WIN1 + timedelta(minutes=15))
    assert "stall_faults=750" in log_file.read_text(encoding="utf-8")


def test_a_connection_says_where_it_was_opened_once_for_each_place(monkeypatch, caplog):
    import sqlite3

    monkeypatch.setattr(app_settings.settings, "debug", True)
    caplog.set_level("INFO")
    on_connect = db._pragmas(1000)

    def open_one() -> None:
        connection = sqlite3.connect(":memory:")
        try:
            on_connect(connection, None)
        finally:
            connection.close()

    open_one()
    open_one()
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("conn.open ")]
    assert len(lines) == 1 and "open_one" in lines[0] and "test_resources_flush" in lines[0]


async def test_the_hours_heartbeat_counts_the_optimize_that_ran_beside_the_one_that_failed(js, log_file, monkeypatch):
    import sqlite3

    monkeypatch.setitem(db.optimize_counts, "ok", 0)
    monkeypatch.setitem(db.optimize_counts, "failed", 0)
    good = sqlite3.connect(":memory:")
    db.optimize(good.cursor(), "PRAGMA optimize")
    db.optimize(good.cursor(), "PRAGMA optimize")
    db.optimize(good.cursor(), "NOT SQL AT ALL")
    good.close()
    await resources.pages(None)
    resources.flush(began=WIN1, ended=WIN1 + timedelta(minutes=15))
    sys_line = next(r for r in log_file.read_text(encoding="utf-8").splitlines() if " sys.window " in r)
    fields = dict(p.split("=", 1) for p in sys_line.split(" ")[2:] if "=" in p)
    # a connection the test's own reads opened may have said its optimize too: the two that ran at least, one failed
    assert int(fields["optimize_ok"]) >= 2 and fields["optimize_failed"] == "1"
