"""Each memory sample also keeps the five biggest programs outside the app (2.53.0, D17 option a): `work/resources.py`
`sample_tree`, the `night.sys` line and `read_day`. Logging only. Fakes only: injected process tables and a fake
machine reading."""

import logging

import pytest

from app import night_log
from app import settings as app_settings
from app.jobsearch.pool import cost_report
from app.jobsearch.work import resources, scorecard

MB = 1024 * 1024


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(app_settings.settings, "debug", True)  # the list is kept in debug mode only (2026-12-04)
    resources.reset()
    night_log.forget_said()
    yield
    resources.reset()


def _table(tmp_path, outside: list[tuple[str, int]]) -> dict:
    (tmp_path / "run").mkdir(exist_ok=True)
    (tmp_path / "run" / "engine.pid").write_text('{"pid": 1, "mark": 1}', encoding="utf-8")
    table = {1: {"ppid": 0, "created": 1.0, "priv": 5 * MB, "cpu_s": 1.0, "io": 0, "name": "python"},
             2: {"ppid": 1, "created": 2.0, "priv": 9000 * MB, "cpu_s": 1.0, "io": 0, "name": "node"}}
    for i, (name, mb) in enumerate(outside):
        table[100 + i] = {"ppid": 0, "created": 3.0, "priv": mb * MB, "cpu_s": 0.0, "io": 0, "name": name}
    return table


def _sample(tmp_path, outside, monkeypatch, used_gb=10.0):
    monkeypatch.setattr(resources, "machine", lambda: {"total_mb": 32768.0, "free_mb": 32768.0 - used_gb * 1024,
                                                       "commit_pct": 50.0})
    resources.sample_tree(tmp_path, table=_table(tmp_path, outside), reader=lambda _p: None, cores=4)


def test_the_five_biggest_outside_names_by_summed_mb_in_order_without_the_app_tree(tmp_path, monkeypatch):
    _sample(tmp_path, [("browser.exe", 300), ("browser.exe", 400), ("editor.exe", 600), ("a.exe", 10), ("b.exe", 20),
                       ("c.exe", 30), ("d.exe", 40)], monkeypatch)
    assert resources._sys_fields({}, {})["outside_top5"] == "browser.exe:700|editor.exe:600|d.exe:40|c.exe:30|b.exe:20"


def test_fewer_than_five_outside_gives_fewer(tmp_path, monkeypatch):
    _sample(tmp_path, [("a.exe", 50), ("b.exe", 60)], monkeypatch)
    assert resources._sys_fields({}, {})["outside_top5"] == "b.exe:60|a.exe:50"


def test_the_kept_list_is_the_one_from_the_sample_with_the_largest_outside_figure(tmp_path, monkeypatch):
    _sample(tmp_path, [("big.exe", 800)], monkeypatch, used_gb=20.0)
    _sample(tmp_path, [("small.exe", 100)], monkeypatch, used_gb=12.0)  # the later sample, a smaller outside figure
    assert resources._sys_fields({}, {})["outside_top5"] == "big.exe:800"


def test_names_hold_no_path_space_or_separator(tmp_path, monkeypatch):
    _sample(tmp_path, [("/Applications/Some App.app/Contents/MacOS/Some App", 100), ("a|b:c,d", 50)], monkeypatch)
    assert resources._sys_fields({}, {})["outside_top5"] == "Some_App:100|a_b_c_d:50"


def test_a_darwin_shaped_table_works(tmp_path, monkeypatch):
    text = "1 0 5120 0:01.00 /usr/bin/python\n2 1 9216000 0:01.00 node\n300 0 409600 0:00.10 /usr/libexec/helper\n"
    table = resources._ps_processes(lambda: text)
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "engine.pid").write_text('{"pid": 1, "mark": 1}', encoding="utf-8")
    monkeypatch.setattr(resources, "machine", lambda: {"total_mb": 32768.0, "free_mb": 10000.0, "commit_pct": 1.0})
    resources.sample_tree(tmp_path, table=table, reader=lambda _p: None, cores=4)
    assert resources._sys_fields({}, {})["outside_top5"] == "helper:400"


def test_no_table_leaves_the_field_out(tmp_path, monkeypatch):
    monkeypatch.setattr(resources, "machine", lambda: {"total_mb": 32768.0, "free_mb": 1000.0, "commit_pct": 1.0})
    resources.sample_tree(tmp_path, table={}, reader=lambda _p: None, cores=4)
    assert "outside_top5" not in resources._sys_fields({}, {})


def test_a_window_flush_forgets_the_list(tmp_path, monkeypatch):
    _sample(tmp_path, [("a.exe", 50)], monkeypatch)
    resources.flush()
    assert "outside_top5" not in resources._sys_fields({}, {})


def test_read_day_keeps_the_peak_windows_string_and_never_sums_it():
    into: dict = {}
    resources._fold_sys(into, {"mem_outside_mb_max": "3000", "outside_top5": "a:1|b:2"}, "2026-12-01T06:00Z")
    resources._fold_sys(into, {"mem_outside_mb_max": "3500", "outside_top5": "c:9|d:8"}, "2026-12-01T07:15Z")
    resources._fold_sys(into, {"mem_outside_mb_max": "100", "outside_top5": "e:1"}, "2026-12-01T08:30Z")
    assert into["outside_top5"] == "c:9|d:8"


def test_the_night_sys_line_carries_outside_top5(caplog):
    caplog.set_level(logging.INFO)
    day = {"in": {}, "out": {}, "turn": {}, "restarts": 0, "pids": set(), "windows": set(), "sys_out": {},
           "sys_in": {"mem_outside_mb_max": 3481.0, "mem_outside_mb_at": "2026-12-01T01:15Z",
                      "outside_top5": "browser.exe:700|editor.exe:600"}}
    system = cost_report.system_report(day, 0, 0.0, 0.0, [])[0]
    scorecard.night_digest({"night": "2026-12-01", "system": system})
    text = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("night.sys"))
    assert "outside_top5=browser.exe:700|editor.exe:600" in text


def test_debug_mode_off_keeps_no_outside_list(tmp_path, monkeypatch):
    monkeypatch.setattr(app_settings.settings, "debug", False)
    _sample(tmp_path, [("browser.exe", 700)], monkeypatch)
    assert "outside_top5" not in resources._sys_fields({}, {})
    assert resources._g["mem_outside_mb"][1] > 0, "the outside figure itself is still measured"
