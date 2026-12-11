"""The night.sys line reads as separate facts (2.52.0, `work/resources.py`, `pool/cost_report.py`,
`work/scorecard.py`): each peak has its own window time, the RAM peak says it is the app's own process tree, the
machine's total RAM and the memory used outside the app are logged, and a pid missed by one sample is not counted
again from its lifetime CPU. Fakes only: injected process tables and a fake Windows memory call."""

import ctypes
import logging
import types

import pytest

from app import night_log
from app.jobsearch.pool import cost_report
from app.jobsearch.work import resources, scorecard

GB = 1024 * 1024 * 1024


@pytest.fixture(autouse=True)
def fresh():
    resources.reset()
    night_log.forget_said()
    yield
    resources.reset()


def _tree(tmp_path, pids: dict[int, float]) -> dict:
    (tmp_path / "run").mkdir(exist_ok=True)
    (tmp_path / "run" / "engine.pid").write_text('{"pid": 1, "mark": 1}', encoding="utf-8")
    table = {1: {"ppid": 0, "created": 1.0, "priv": 1024 * 1024, "cpu_s": pids[1], "io": 0, "name": "python"}}
    for pid, cpu in pids.items():
        if pid != 1:
            table[pid] = {"ppid": 1, "created": float(pid), "priv": 1024 * 1024, "cpu_s": cpu, "io": 0, "name": "node"}
    return table


def test_a_pid_missed_by_one_sample_does_not_add_its_lifetime_cpu_again(tmp_path):
    sample = lambda pids: resources.sample_tree(  # noqa: E731
        tmp_path, table=_tree(tmp_path, pids), reader=lambda _p: None, cores=4, span=1000.0)
    sample({1: 10.0, 2: 500.0})
    sample({1: 11.0})  # pid 2 was not read this time
    sample({1: 12.0, 2: 502.0})  # and is back
    assert resources._c[(resources.SYS, "cpu_s:engine")] == pytest.approx(10.0 + 500.0 + 1.0 + 1.0 + 2.0)


def test_a_pid_missed_for_more_than_three_samples_is_forgotten(tmp_path):
    sample = lambda pids: resources.sample_tree(  # noqa: E731
        tmp_path, table=_tree(tmp_path, pids), reader=lambda _p: None, cores=4)
    sample({1: 10.0, 2: 5.0})
    for _ in range(4):
        sample({1: 10.0})
    assert 2 not in resources._state["last_tree"]["engine"]


def test_the_tree_cpu_share_of_the_machine_is_never_over_a_hundred_percent(tmp_path):
    resources.sample_tree(tmp_path, table=_tree(tmp_path, {1: 1.0}), reader=lambda _p: None, cores=2, span=30.0)
    resources.sample_tree(tmp_path, table=_tree(tmp_path, {1: 9000.0}), reader=lambda _p: None, cores=2, span=30.0)
    assert resources._g["tree_cpu_pct"][1] == 100.0  # cores x 100 of one core's percent is 100 of the machine


class _Filetime(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]


def _fake_windows(monkeypatch, total_gb: float, free_gb: float) -> None:
    class Status(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    def fill(ref) -> int:
        s = ref._obj
        s.ullTotalPhys, s.ullAvailPhys = int(total_gb * GB), int(free_gb * GB)
        s.ullTotalPageFile = s.ullAvailPageFile = 100
        return 1

    k32 = types.SimpleNamespace(GlobalMemoryStatusEx=fill, GetSystemTimes=lambda *_a: 0)
    fake = types.SimpleNamespace(MemStatus=Status, k32=k32, wintypes=types.SimpleNamespace(FILETIME=_Filetime))
    monkeypatch.setattr(resources, "_winapi", lambda: fake)


def test_the_machine_reading_gives_total_ram_on_windows(monkeypatch):
    _fake_windows(monkeypatch, 32.0, 10.0)
    box = resources.machine()
    assert box is not None and box["total_mb"] == pytest.approx(32 * 1024)
    assert box["free_mb"] == pytest.approx(10 * 1024)


def test_the_sample_logs_total_ram_and_the_memory_used_outside_the_app(monkeypatch, tmp_path):
    _fake_windows(monkeypatch, 32.0, 10.0)
    # the app's tree holds 2 MB: outside = total - free - tree
    resources.sample_tree(tmp_path, table=_tree(tmp_path, {1: 1.0}), reader=lambda _p: None, cores=4)
    assert resources._g["total_mb"][1] == pytest.approx(32 * 1024)
    assert resources._g["mem_outside_mb"][1] == pytest.approx(32 * 1024 - 10 * 1024 - 1.0)


def _window(**fields: object) -> dict[str, str]:
    return {k: str(v) for k, v in fields.items()}


def test_each_peak_carries_the_time_of_its_own_window():
    into: dict = {}
    resources._fold_sys(into, _window(tree_mb_max=7000, free_mb_min=900, commit_pct_max=70, tree_cpu_pct_max=50,
                                      mem_outside_mb_max=3000, total_mb_max=32768), "2026-12-01T06:00Z")
    resources._fold_sys(into, _window(tree_mb_max=6000, free_mb_min=30, commit_pct_max=95, tree_cpu_pct_max=40,
                                      mem_outside_mb_max=3500, total_mb_max=32768), "2026-12-01T07:15Z")
    resources._fold_sys(into, _window(tree_mb_max=5000, free_mb_min=500, commit_pct_max=60, tree_cpu_pct_max=80,
                                      mem_outside_mb_max=100, total_mb_max=32768), "2026-12-01T08:30Z")
    assert into["tree_mb_at"] == "2026-12-01T06:00Z"
    assert into["free_mb_at"] == "2026-12-01T07:15Z"
    assert into["commit_pct_at"] == "2026-12-01T07:15Z"
    assert into["tree_cpu_pct_at"] == "2026-12-01T08:30Z"
    assert into["mem_outside_mb_at"] == "2026-12-01T07:15Z"


def _system(sys_in: dict) -> dict:
    day = {"in": {}, "out": {}, "sys_in": sys_in, "sys_out": {}, "turn": {}, "restarts": 0, "pids": set(),
           "windows": set()}
    return cost_report.system_report(day, 0, 0.0, 0.0, [])[0]


def test_the_system_report_names_the_ram_peak_and_gives_each_peak_its_time():
    system = _system({"tree_mb_max": 7372.0, "tree_mb_at": "2026-12-01T17:30Z", "free_mb_min": 30.0,
                      "free_mb_at": "2026-12-01T01:15Z", "commit_pct_max": 91.0, "commit_pct_at": "x1",
                      "tree_cpu_pct_max": 60.0, "tree_cpu_pct_at": "x2", "mem_outside_mb_max": 3481.0,
                      "mem_outside_mb_at": "2026-12-01T01:15Z", "total_mb_max": 32768.0})
    assert system["ram_peak_what"] == "the app's own process tree"
    assert system["free_ram_min_at"] == "2026-12-01T01:15Z"
    assert (system["commit_peak_at"], system["cpu_peak_at"]) == ("x1", "x2")
    assert system["outside_ram_peak_mb"] == 3481.0 and system["outside_ram_peak_at"] == "2026-12-01T01:15Z"
    assert system["total_ram_mb"] == 32768.0


def test_a_night_without_the_new_figures_reports_none_for_them():
    system = _system({"tree_mb_max": 100.0})
    assert system["outside_ram_peak_mb"] is None and system["total_ram_mb"] is None
    assert system["free_ram_min_at"] is None


def test_the_night_sys_line_says_the_app_tree_and_the_machine_separately(caplog):
    caplog.set_level(logging.INFO)
    system = _system({"tree_mb_max": 7372.0, "tree_mb_at": "2026-12-01T17:30Z", "free_mb_min": 30.0,
                      "free_mb_at": "2026-12-01T01:15Z", "mem_outside_mb_max": 3481.0,
                      "mem_outside_mb_at": "2026-12-01T01:15Z", "total_mb_max": 32768.0})
    scorecard.night_digest({"night": "2026-12-01", "system": system})
    text = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("night.sys"))
    assert "app_tree_peak=7.2GB_at_17:30" in text
    assert "machine_free_min=0.03GB_at_01:15" in text
    assert "outside_app_peak=3.4GB_at_01:15" in text
