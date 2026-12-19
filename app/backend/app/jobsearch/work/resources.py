"""What a night costs in resources, by function (the owner, 2026-12-01: "be sure to look at more than token costs. Look
at bandwidth. Time. System performance."): one monotonic ledger of counters the rest of the app adds to, a sampler of
the machine and the app's own process tree, and the 15-minute flush of both to the night log (`night.log`).

**The ledger** (`add`, and the named helpers below it): a flat `Counter` keyed `(scope, metric)`, where a scope is a
function (`work/functions.py`) or `sys`. Counters only grow and are never reset: a window's figures are the change
since the last flush, so two programs, or one program before and after a restart, add up to the day's real total. Time
(`work/clock.py`) is read into the same flush. The ledger counts bodies only (a plain read's wire body as it came,
compressed; the page browser's body and header bytes as it counted them); nothing here estimates headers.

**The sampler** (`start`): one task per program. Every second it records how late it woke (the loop's lateness
histogram; on more than two seconds late it saves the loop's stack, at most once a minute). Every 10 s it reads this
process (`os.times`, working set, private bytes). In the engine, every 30 s it reads the process tree: one snapshot of
the machine's processes, the descendants of the page, the engine, the lanes and the tunnel, per root the processes,
private MB, CPU seconds and I/O, and the machine (free RAM, commit against its limit, CPU busy), plus the size of the
database's three files; every 5 minutes the data drive's free space; every hour the database's page and free-page
counts on a reader. On Windows it uses `ctypes` (no third-party process library); on macOS one `ps` every 30 s and
`getrusage`, behind the platform check. Nothing here takes a write turn or raises.

**The flush** (`flush`, called by the meter, `fetch/traffic.py`, every 15 minutes and at a stop): per window keyed by
its UTC start (the local time is a label), one `fn.window` line per function that did anything, one `sys.window` line
and one `turn.window` line (the top ten places of the write turn). Lines carry the program and the process id, and
only counts, names of functions and hosts: no URL, query, token, key or text of a posting. `read_day` reads them back
from `night.log` and its rotations, sums across processes, and splits the day's windows into those in the ticked hours
and the rest (`work/cost_report`)."""

import asyncio
import contextlib
import ctypes
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
import types
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app import db, night_log
from app.jobsearch.work import clock, functions, windows

_log = logging.getLogger("app.night.res")

# --- the ledger ------------------------------------------------------------------------------------------------------

_c: defaultdict[tuple[str, str], float] = defaultdict(float)
#: Per window: the largest single figure (a turn's hold, a wait), begun again at each flush.
_max: dict[tuple[str, str], float] = {}
#: Hosts with a row of their own in a window (the rest are one "others" row); and how many host keys a window may hold.
TOP_HOSTS = 12
HOST_KEYS = 600
#: The 20 buckets of a held or waited time: bucket i holds times under `EDGES[i]` seconds, the last is the overflow.
EDGES = tuple(0.001 * 2 ** i for i in range(19))
SYS = "sys"
#: How many places the turn line names.
TOP_PLACES = 10


def add(scope: str, metric: str, amount: float = 1) -> None:
    _c[(scope, metric)] += amount


def _top(scope: str, metric: str, value: float) -> None:
    key = (scope, metric)
    if value > _max.get(key, 0.0):
        _max[key] = value


def _bucket(seconds: float) -> int:
    for i, edge in enumerate(EDGES):
        if seconds < edge:
            return i
    return len(EDGES)


def status_class(status: int) -> str:
    return f"{status // 100}xx" if 100 <= status < 600 else "none"


_hosts: dict[str, set[str]] = {}
_places: set[str] = set()


def _host_key(scope: str, host: str) -> str:
    """The host's own counter key, or `others` once the function holds `HOST_KEYS` of them."""
    key = host.lower()
    known = _hosts.setdefault(scope, set())
    if key in known or len(known) < HOST_KEYS:
        known.add(key)
        return key
    return "others"


def plain(host: str, kind: str | None, status: int | None, wire: int, up: int, decoded: int, *,
          unchanged: bool = False, failed: bool = False, function: str | None = None) -> None:
    """One plain request ended: its function, kind, status class and host, the body bytes down (as the wire sent them),
    up (the request's body) and decoded, and whether it was a 304 or failed."""
    fn = function or functions.current(kind)
    add(fn, "reqs")
    add(fn, f"k:{(kind or 'page').replace(' ', '_')}")
    if failed or status is None:
        add(fn, "req_failed")
    else:
        add(fn, f"st:{status_class(status)}")
    add(fn, "down", max(int(wire or 0), 0))
    add(fn, "up", max(int(up or 0), 0))
    add(fn, "decoded", max(int(decoded or 0), 0))
    if unchanged:
        add(fn, "n304")
    h = _host_key(fn, host or "unknown")
    add(fn, f"h:{h}:r")
    add(fn, f"h:{h}:b", max(int(wire or 0), 0))
    if (acc := functions.accumulator()) is not None:
        acc.add(bytes_down=wire, reqs=1)


def page_load(function: str | None = None, *, blank: bool = False) -> None:
    """The page browser began to load a page; `about:blank` is counted as a blank, never as a load."""
    fn = function or functions.current()
    if blank:
        add(fn, "blank")
        return
    add(fn, "loads")
    if (acc := functions.accumulator()) is not None:
        acc.add(loads=1)


def page_response(function: str, host: str, first_party: bool, rtype: str | None, down: int, up: int, *,
                  late: bool = False, acc: "functions.Accumulator | None" = None) -> None:
    """One answer a page browser tab received: body and header bytes down, request body and headers up, by resource type
    and by first-party or other-site. `late`: it arrived after the tab's hold ended (it still counts)."""
    add(function, "resp")
    add(function, "pdown", max(int(down or 0), 0))
    add(function, "pup", max(int(up or 0), 0))
    add(function, "fp_down" if first_party else "other_down", max(int(down or 0), 0))
    add(function, f"rt:{(rtype or 'other').replace(' ', '_')}", max(int(down or 0), 0))
    if late:
        add(function, "late")
    if acc is not None:
        acc.add(bytes_down=down)


def page_unsized(function: str) -> None:
    add(function, "unsized")


def page_failed(function: str) -> None:
    add(function, "req_failed")


def imap_bytes(down: int, up: int) -> None:
    add(functions.MAIL, "imap_down", max(int(down or 0), 0))
    add(functions.MAIL, "imap_up", max(int(up or 0), 0))


def dead(function: str, nbytes: int, why: str | None) -> None:
    """Bytes of an item that gave nothing: `failed` (blocked, refused, timed out, unreadable) or `no_news` (the site had
    nothing new: required work, not waste)."""
    if why == "failed":
        add(function, "dead_failed", nbytes)
    elif why == "no_news":
        add(function, "no_news", nbytes)


# --- the write turn --------------------------------------------------------------------------------------------------


def note_turn(program: str, function: str | None, place: str | None, waited: float, held: float | None, stmt: float,
              file_wait: float) -> None:
    """A write turn ended (`db._end_turn`, through `db.turn_ends`): its function when it was taken, the seconds it
    waited for the program's turn and for the file, held (None: it was refused and held nothing), and the statement
    time."""
    fn = function or functions.OTHER
    add(fn, "t_wait", waited)
    _top(fn, "t_wait_max", waited)
    if held is None:
        return
    add(fn, "t_n")
    add(fn, "t_held", held)
    add(fn, "t_stmt", min(stmt, held))
    add(fn, "t_file", file_wait)
    add(fn, f"t_b{_bucket(held)}")
    _top(fn, "t_max", held)
    short = (place or "?").split(" < ")[0]
    where = f"turn:{short}"
    if where in _places or len(_places) < 64:
        _places.add(where)
        add(where, "n")
        add(where, "held", held)
        add(where, "wait", waited)
        add(where, "stmt", min(stmt, held))
        _top(where, "max", held)


def busy(reason: str, function: str | None = None) -> None:
    """The database refused a writer: `turn_timeout`, `pool_timeout`, `interrupt` or `file_lock`."""
    add(function or functions.current(), f"busy:{reason}")


def read_hold(held: float) -> None:
    """A reader's transaction ended after `held` seconds (`db.watchers`)."""
    fn = functions.current()
    add(fn, "rt_n")
    add(fn, "rt_held", held)


#: The places of slow readers a window may name (`read.window`), as the turn line's places are.
_read_places: set[str] = set()


def read_place(place: str, held: float) -> None:
    """A reader's transaction held over `db.READ_PLACE_SECONDS` began at `place` (`module:function:line`): its count,
    the seconds it was held and the longest one, by place. Places and numbers only, never a statement or a row.
    Debug mode only (`install` asks `db` for the places only then)."""
    where = f"read:{place.split(' < ')[0]}"
    if where in _read_places or len(_read_places) < 64:
        _read_places.add(where)
        add(where, "n")
        add(where, "held", held)
        _top(where, "max", held)


def pool_wait(seconds: float, *, timed_out: bool = False) -> None:
    add(SYS, "pool_wait_n")
    add(SYS, "pool_wait_s", seconds)
    if timed_out:
        add(SYS, "pool_timeouts")


_installed: dict[str, Any] = {}


def install(program: str) -> None:
    """Register the write-turn ledger with `db` (once; a test may call it again with another program's name)."""
    from app import db

    def ended(waited: float, held: float | None) -> None:
        try:
            note_turn(_installed.get("program", program), db.ending_function, db.ending_place, waited, held,
                      db.ending_stmt, db.ending_file_wait)
        except Exception:
            return

    def read_ended(held: float, session: Any) -> None:
        try:
            if db.is_reader(session):
                read_hold(held)
                if db.ending_read_place:
                    read_place(db.ending_read_place, held)
        except Exception:
            return

    uninstall()
    _installed.update(program=program, ended=ended, read_ended=read_ended)
    db.turn_ends.append(ended)
    db.watchers.append(read_ended)
    if _debug():  # the places of slow readers: a debug-mode measurement (it walks the stack at each slow one)
        db.read_place_wanted.add("resources")


def uninstall() -> None:
    from app import db

    for name, where in (("ended", db.turn_ends), ("read_ended", db.watchers)):
        found = _installed.pop(name, None)
        if found is not None and found in where:
            where.remove(found)
    _installed.pop("program", None)
    db.read_place_wanted.discard("resources")
    windows.uninstall()


# --- the sampler -----------------------------------------------------------------------------------------------------

#: A test replaces them.
PLATFORM = sys.platform
CLOCK = time.monotonic
SELF_EVERY, TREE_EVERY, DISK_EVERY, PAGES_EVERY = 10, 30, 300, 3600
#: A lateness (seconds) over which the loop's stack is saved, and the least time between two saved stacks.
STALL_SECONDS, STALL_EVERY = 2.0, 60.0
LATE_EDGES = (0.05, 0.1, 0.25, 0.5, 1.0, 2.0)
#: The gauges of the window: name -> [min, max, sum, count].
_g: dict[str, list[float]] = {}
_gat: dict[str, str] = {}
_state: dict[str, Any] = {"cmd": {}, "last_tree": {}, "last_self": None, "last_machine": None, "stall_at": -1e9,
                          "stall": None, "cores": os.cpu_count() or 1, "page_window": None, "program": None,
                          "outside_top": None, "optimize": {}, "stall_faults": None}
#: The names of the process roots, with the pid file each is read from (`<data folder>/run/<file>.pid`).
#: A pid unseen for this many samples in a row is forgotten.
PID_MISSES = 3
ROOTS = (("page", "page.pid"), ("engine", "engine.pid"), ("lanes", "lanes.pid"), ("wireproxy", "wireproxy.pid"))


def gauge(name: str, value: float, at: str | None = None) -> None:
    g = _g.get(name)
    if g is None:
        _g[name] = [value, value, value, 1]
        if at:
            _gat[name] = at
        return
    if value < g[0]:
        g[0] = value
    if value > g[1]:
        g[1] = value
        if at:
            _gat[name] = at
    g[2] += value
    g[3] += 1


def _mb(n: float) -> float:
    return n / (1024 * 1024)


#: The ctypes structures and functions, made on first use on Windows.
_win: Any = None


def _winapi() -> Any:
    global _win
    """The Windows structures and functions, or None off Windows."""
    if PLATFORM != "win32" or not hasattr(ctypes, "windll"):
        return None
    if _win is not None:
        return _win
    from ctypes import wintypes

    class MemEx(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                    ("PrivateUsage", ctypes.c_size_t)]

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    class MemStatus(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    class Io(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount", "ReadTransferCount",
            "WriteTransferCount", "OtherTransferCount")]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    k32.GetProcessIoCounters.argtypes = [wintypes.HANDLE, ctypes.POINTER(Io)]
    k32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(MemStatus)]
    k32.GetSystemTimes.argtypes = [ctypes.POINTER(wintypes.FILETIME)] * 3
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(MemEx), wintypes.DWORD]
    _win = types.SimpleNamespace(k32=k32, psapi=psapi, MemEx=MemEx, Entry=Entry, MemStatus=MemStatus, Io=Io,
                                 wintypes=wintypes)
    return _win


def _ft(ft: Any) -> float:
    """A FILETIME as seconds (100 ns ticks)."""
    return ((ft.dwHighDateTime << 32) | ft.dwLowDateTime) / 1e7


def _win_memory(handle: Any, w: Any) -> tuple[int, int, int] | None:
    mem = w.MemEx()
    mem.cb = ctypes.sizeof(mem)
    if not w.psapi.GetProcessMemoryInfo(handle, ctypes.byref(mem), mem.cb):
        return None
    return int(mem.PrivateUsage), int(mem.WorkingSetSize), int(mem.PeakWorkingSetSize)


def page_faults() -> int | None:
    """This process's page faults so far, or None when they cannot be read. On Windows it is the system's count of every
    fault the process took (`PageFaultCount`; it does not say which were hard), elsewhere the hard ones (`ru_majflt`).
    A stall's line names the change over the stall (`StallWatchdog`): a loop blocked while the count climbs is waiting
    for memory the machine took back, not for code."""
    try:
        w = _winapi()
        if w is not None:
            mem = w.MemEx()
            mem.cb = ctypes.sizeof(mem)
            if not w.psapi.GetProcessMemoryInfo(w.k32.GetCurrentProcess(), ctypes.byref(mem), mem.cb):
                return None
            return int(mem.PageFaultCount)
        import resource

        return int(resource.getrusage(resource.RUSAGE_SELF).ru_majflt)
    except Exception:
        return None


def read_self() -> dict[str, float] | None:
    """This process: CPU seconds so far, private and working-set MB and the working-set peak. None when it cannot be
    read."""
    try:
        t = os.times()
        out: dict[str, float] = {"cpu_s": t.user + t.system}
        w = _winapi()
        if w is not None:
            got = _win_memory(w.k32.GetCurrentProcess(), w)
            if got:
                out.update(priv_mb=_mb(got[0]), ws_mb=_mb(got[1]), peak_mb=_mb(got[2]))
        else:
            import resource

            usage = resource.getrusage(resource.RUSAGE_SELF)
            rss = usage.ru_maxrss / (1 if PLATFORM == "darwin" else 1024)  # bytes on macOS, kilobytes elsewhere
            out.update(priv_mb=_mb(rss * (1 if PLATFORM == "darwin" else 1024)), peak_mb=_mb(rss * 1024))
        return out
    except Exception:
        return None


def _win_processes() -> dict[int, dict[str, Any]]:
    """Every process: parent, CPU seconds, creation time, private bytes and I/O bytes (one snapshot)."""
    w = _winapi()
    if w is None:
        return {}
    out: dict[int, dict[str, Any]] = {}
    snap = w.k32.CreateToolhelp32Snapshot(0x2, 0)
    if not snap or snap == w.wintypes.HANDLE(-1).value:
        return out
    try:
        entry = w.Entry()
        entry.dwSize = ctypes.sizeof(entry)
        more = w.k32.Process32FirstW(snap, ctypes.byref(entry))
        while more:
            pid = int(entry.th32ProcessID)
            out[pid] = {"ppid": int(entry.th32ParentProcessID), "name": entry.szExeFile}
            more = w.k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        w.k32.CloseHandle(snap)
    for pid, info in out.items():
        handle = w.k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        try:
            made, gone, kernel, user = (w.wintypes.FILETIME() for _ in range(4))
            if w.k32.GetProcessTimes(handle, ctypes.byref(made), ctypes.byref(gone), ctypes.byref(kernel),
                                     ctypes.byref(user)):
                info["created"] = _ft(made)
                info["cpu_s"] = _ft(kernel) + _ft(user)
            mem = _win_memory(handle, w)
            if mem:
                info["priv"] = mem[0]
            io = w.Io()
            if w.k32.GetProcessIoCounters(handle, ctypes.byref(io)):
                info["io"] = int(io.ReadTransferCount + io.WriteTransferCount)
        finally:
            w.k32.CloseHandle(handle)
    return out


def _clock_s(text: str) -> float:
    """`ps`' CPU time (`[dd-][hh:]mm:ss.ss`) in seconds."""
    days = 0
    if "-" in text:
        d, text = text.split("-", 1)
        days = int(d)
    parts = [float(p) for p in text.split(":")]
    seconds = 0.0
    for p in parts:
        seconds = seconds * 60 + p
    return days * 86400 + seconds


def _ps_processes(run: Callable[..., str] | None = None) -> dict[int, dict[str, Any]]:
    """The processes by one `ps -axo pid=,ppid=,rss=,time=,comm=` (macOS)."""
    def call() -> str:
        return subprocess.run(["ps", "-axo", "pid=,ppid=,rss=,time=,comm="], capture_output=True, text=True,
                              timeout=5, check=False).stdout

    text = (run or call)()
    out: dict[int, dict[str, Any]] = {}
    for line in text.splitlines():
        bits = line.split(None, 4)
        if len(bits) < 5:
            continue
        try:
            pid, ppid, rss, cpu = int(bits[0]), int(bits[1]), int(bits[2]), _clock_s(bits[3])
        except ValueError:
            continue
        out[pid] = {"ppid": ppid, "priv": rss * 1024, "cpu_s": cpu, "name": bits[4], "created": 0.0}
    return out


def processes(run: Callable[..., str] | None = None) -> dict[int, dict[str, Any]]:
    """Every process by pid (the platform's way); empty where nothing can be read."""
    try:
        if PLATFORM == "win32":
            return _win_processes()
        if PLATFORM == "darwin":
            return _ps_processes(run)
    except Exception:
        _warn_once("processes")
    return {}


def descendants(table: dict[int, dict[str, Any]], root: int) -> list[int]:
    """The root and every process below it. A child counts only when its parent was created before it, so a pid that
    Windows gave to a stranger after the parent ended is never taken for a child."""
    children: dict[int, list[int]] = {}
    for pid, info in table.items():
        children.setdefault(info["ppid"], []).append(pid)
    found, stack = [], [root]
    seen: set[int] = set()
    while stack:
        pid = stack.pop()
        if pid in seen or pid not in table:
            continue
        seen.add(pid)
        found.append(pid)
        parent = table[pid].get("created", 0.0)
        for child in children.get(pid, ()):
            if child == pid:
                continue
            made = table[child].get("created", 0.0)
            if parent and made and parent > made:
                continue  # the parent is younger than the child: not its parent
            stack.append(child)
    return found


def command_line(pid: int) -> str | None:
    """A process's command line (Windows: `NtQueryInformationProcess`, class 60), read once for a new root."""
    w = _winapi()
    if w is None:
        return None
    try:
        handle = w.k32.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            buf = ctypes.create_string_buffer(8192)
            got = w.wintypes.ULONG(0)
            status = ctypes.windll.ntdll.NtQueryInformationProcess(handle, 60, buf, 8192, ctypes.byref(got))
            if status != 0:
                return None
            length = int.from_bytes(buf.raw[0:2], "little")
            address = int.from_bytes(buf.raw[8:16], "little")
            base = ctypes.addressof(buf)
            if length and base <= address < base + 8192:
                start = address - base
                return buf.raw[start:start + length].decode("utf-16-le", "ignore")
        finally:
            w.k32.CloseHandle(handle)
    except Exception:
        return None
    return None


def label_of(pid: int, table: dict[int, dict[str, Any]], root_label: str, reader: Callable[[int], str | None]) -> str:
    """Which bucket a descendant is in: its root's, or the page browser's or the board's own browser's, told by command
    line (read once for each pid)."""
    name = str(table.get(pid, {}).get("name", "")).lower()
    if "camoufox" not in name and "firefox" not in name:
        return root_label
    cache = _state["cmd"]
    if pid not in cache:
        cache[pid] = reader(pid) or ""
        if len(cache) > 512:
            cache.pop(next(iter(cache)))
    return "page_browser" if "page-profile" in cache[pid] else "own_browser"


def read_tree(roots: dict[str, int], *, table: dict[int, dict[str, Any]] | None = None,
              reader: Callable[[int], str | None] | None = None) -> dict[str, dict[str, Any]]:
    """Per bucket (the roots' names, `page_browser`, `own_browser`): processes, private MB, CPU seconds and I/O MB so
    far, over the descendants of each root."""
    table = processes() if table is None else table
    reader = reader or command_line
    out: dict[str, dict[str, Any]] = {}
    claimed: set[int] = set()
    for name, root in roots.items():
        for pid in descendants(table, root):
            if pid in claimed:
                continue
            claimed.add(pid)
            info = table[pid]
            bucket = out.setdefault(label_of(pid, table, name, reader), {"procs": 0, "mb": 0.0, "cpu_s": 0.0,
                                                                      "io_mb": 0.0, "pids": {}})
            bucket["procs"] += 1
            bucket["mb"] += _mb(info.get("priv", 0))
            bucket["cpu_s"] += info.get("cpu_s", 0.0)
            bucket["io_mb"] += _mb(info.get("io", 0))
            bucket["pids"][pid] = (info.get("created", 0.0), info.get("cpu_s", 0.0), info.get("io", 0))
    return out


def _root_pids(folder: Path | None) -> dict[str, int]:
    out: dict[str, int] = {}
    if folder is None:
        return out
    for name, file in ROOTS:
        try:
            import json

            held = json.loads((folder / "run" / file).read_text(encoding="utf-8"))
            out[name] = int(held["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


def machine() -> dict[str, float] | None:
    """The machine: free physical MB, commit charge as a share of its limit, and the CPU's busy and total seconds."""
    w = _winapi()
    try:
        if w is not None:
            status = w.MemStatus()
            status.dwLength = ctypes.sizeof(status)
            if not w.k32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            idle, kernel, user = (w.wintypes.FILETIME() for _ in range(3))
            out = {"free_mb": _mb(status.ullAvailPhys), "total_mb": _mb(status.ullTotalPhys),
                   "commit_pct": 100.0 * (1 - status.ullAvailPageFile / status.ullTotalPageFile)
                   if status.ullTotalPageFile else 0.0}
            if w.k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                total = _ft(kernel) + _ft(user)  # kernel time includes the idle time
                out["cpu_total_s"], out["cpu_busy_s"] = total, total - _ft(idle)
            return out
        if PLATFORM == "darwin":
            total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
            return {"free_mb": 0.0, "commit_pct": 0.0, "total_mb": _mb(total)}
    except Exception:
        _warn_once("machine")
    return None


def _file_mb(path: Path) -> float:
    try:
        return _mb(path.stat().st_size)
    except OSError:
        return 0.0


def database_files(data: Path | None) -> dict[str, float]:
    """The sizes of `resumebot.db`, `-wal` and `-shm` in MB (a stat each)."""
    if data is None:
        return {}
    base = data / "resumebot.db"
    return {"db_mb": _file_mb(base), "wal_mb": _file_mb(base.with_name(base.name + "-wal")),
            "shm_mb": _file_mb(base.with_name(base.name + "-shm"))}


def _warn_once(what: str) -> None:
    if night_log.once_per_hour(f"resources.{what}"):
        _log.warning(night_log.line("res.warn", what=what, pid=str(os.getpid())))


def _debug() -> bool:
    """Debug mode (`settings.debug`, JOBSEARCH_DEBUG): diagnostic detail is recorded only when it is on."""
    from app import settings as app_settings

    return bool(app_settings.settings.debug)


def sample_self() -> None:
    got = read_self()
    if not got:
        return
    last = _state["last_self"]
    _state["last_self"] = got["cpu_s"]
    if last is not None and got["cpu_s"] >= last:
        add(SYS, "self_cpu_s", got["cpu_s"] - last)
    for key, name in (("priv_mb", "self_priv_mb"), ("ws_mb", "self_ws_mb"), ("peak_mb", "self_peak_mb")):
        if key in got:
            gauge(name, got[key])


def sample_tree(folder: Path | None, *, table: dict[int, dict[str, Any]] | None = None,
                reader: Callable[[int], str | None] | None = None, cores: int | None = None, span: float = 30.0,
                at: str | None = None) -> dict[str, dict[str, Any]]:
    """The process tree and the machine, once: the CPU and I/O seconds since the last sample are added to the ledger,
    the sizes to the window's gauges. Returns the buckets read."""
    roots = _root_pids(folder)
    table = processes() if table is None else table  # one scan serves the tree and the outside list
    now = read_tree(roots, table=table, reader=reader)
    last: dict[str, dict] = _state["last_tree"]
    width = cores or _state["cores"]
    ceiling = span * width  # the most CPU seconds a sample's interval can hold
    total_mb = 0.0
    total_cpu = 0.0
    for name, bucket in now.items():
        before = last.get(name, {})
        cpu = io = 0.0
        for pid, (made, cpu_s, io_b) in bucket["pids"].items():
            was = before.get(pid)
            if was is not None and was[0] == made:
                cpu += max(cpu_s - was[1], 0.0)
                io += max(io_b - was[2], 0)
            else:
                cpu += cpu_s
                io += io_b
        cpu = min(cpu, ceiling)
        add(SYS, f"cpu_s:{name}", cpu)
        if _debug():  # the per-program I/O: nothing but the engine log reads it (debug mode only)
            add(SYS, f"io_mb:{name}", _mb(io))
        gauge(f"mb:{name}", bucket["mb"])
        gauge(f"procs:{name}", bucket["procs"])
        total_mb += bucket["mb"]
        total_cpu += cpu
    # A pid missed by one read is remembered for up to `PID_MISSES` samples, so its return is not taken for a new
    # process whose whole lifetime CPU is new.
    kept: dict[str, dict] = {}
    for name in {*now, *last}:
        seen = {pid: (*row, 0) for pid, row in now[name]["pids"].items()} if name in now else {}
        for pid, row in last.get(name, {}).items():
            if pid not in seen and row[3] + 1 < PID_MISSES:
                seen[pid] = (*row[:3], row[3] + 1)
        if seen:
            kept[name] = seen
    last.clear()
    last.update(kept)
    if now:
        gauge("tree_mb", total_mb, at)
        gauge("tree_cpu_pct", min(100.0 * total_cpu / ceiling, 100.0))  # a share of the whole machine: never over 100
    box = machine()
    if box:
        gauge("free_mb", box["free_mb"])
        gauge("commit_pct", box["commit_pct"])
        if box.get("total_mb"):
            gauge("total_mb", box["total_mb"])
            if now:  # what the machine uses that the app's own tree does not
                outside_mb = max(box["total_mb"] - box["free_mb"] - total_mb, 0.0)
                gauge("mem_outside_mb", outside_mb)
                _keep_outside_top(table, roots, outside_mb)
        if "cpu_total_s" in box:
            prev = _state["last_machine"]
            _state["last_machine"] = (box["cpu_total_s"], box["cpu_busy_s"])
            if prev is not None and box["cpu_total_s"] > prev[0]:
                add(SYS, "m_cpu_total_s", box["cpu_total_s"] - prev[0])
                add(SYS, "m_cpu_busy_s", max(box["cpu_busy_s"] - prev[1], 0.0))
                gauge("m_cpu_pct", 100.0 * (box["cpu_busy_s"] - prev[1]) / (box["cpu_total_s"] - prev[0]), at)
    for name, size in database_files(folder).items():
        gauge(name, size)
    return now


def _program_name(raw: object) -> str:
    """A process's name alone: no path, no spaces, none of the line's separators."""
    base = re.split(r"[\\/]", str(raw or ""))[-1]
    return re.sub(r"[^\w.+\-]", "_", base) or "unknown"


def _keep_outside_top(table: dict[int, dict[str, Any]], roots: dict[str, int], outside_mb: float) -> None:
    """The five programs outside the app's tree that hold the most memory (names summed over their processes), kept
    when this sample's outside figure is the window's largest. Logging only; says nothing when it cannot."""
    try:
        if not _debug():  # the list is for the engine log only (debug mode only)
            return
        kept = _state["outside_top"]
        if not table or (kept is not None and outside_mb < kept[0]):
            return
        inside = {pid for root in roots.values() for pid in descendants(table, root)}
        sums: dict[str, float] = {}
        for pid, info in table.items():
            if pid not in inside:
                name = _program_name(info.get("name"))
                sums[name] = sums.get(name, 0.0) + _mb(info.get("priv", 0))
        text = _pack(((k, round(v, 1)) for k, v in sums.items()), 5).replace(",", "|")
        if text != "none":
            _state["outside_top"] = (outside_mb, text)
    except Exception:
        _warn_once("outside_top")


def sample_disk(folder: Path | None) -> None:
    try:
        if folder is not None:
            gauge("disk_free_gb", shutil.disk_usage(folder).free / 1024 ** 3)
    except OSError:
        return


def note_late(seconds: float, at: float) -> None:
    """The ticker woke `seconds` late: the loop's lateness histogram, and the loop thread's stack when it is over
    `STALL_SECONDS` (at most once in `STALL_EVERY`)."""
    seconds = max(seconds, 0.0)
    add(SYS, "loop_n")
    add(SYS, f"loop_b{sum(1 for e in LATE_EDGES if seconds >= e)}")
    _top(SYS, "loop_max_s", seconds)
    if _debug() and seconds >= STALL_SECONDS and at - _state["stall_at"] >= STALL_EVERY:  # the stack: debug mode only
        _state["stall_at"] = at
        # the watchdog's capture (taken while the loop was blocked) names the blocker; this recorder runs after it
        _state["stall"] = (seconds, _state.pop("watch_stack", None) or _loop_stack())
        _state["stall_faults"] = _state.pop("watch_faults", None)


def _loop_stack(thread: int | None = None) -> str:
    """The loop thread's stack as `file:function:line`, innermost first (never the code's text)."""
    try:
        import threading

        frame = sys._current_frames().get(thread or threading.main_thread().ident or 0)
        if frame is None:
            return "none"
        rows = traceback.extract_stack(frame)[::-1][:6]
        return ">".join(f"{Path(r.filename).name}:{r.name}:{r.lineno}" for r in rows)
    except Exception:
        return "none"


class StallWatchdog:
    """A daemon thread that watches the ticker from outside the loop: when the next beat is over `threshold` seconds
    late, it captures the loop thread's stack while the loop is still blocked and logs it once per stall. Only
    `file:function:line` rows, never code text or values."""

    def __init__(self, thread: int, threshold: float = STALL_SECONDS, interval: float = 0.5,
                 clock: Callable[[], float] = time.monotonic) -> None:
        import threading

        self.thread, self.threshold, self.interval, self.clock = thread, threshold, interval, clock
        self.due: float | None = None
        self.reported: float | None = None
        self.stack: str | None = None
        #: The page faults counted at the last look that found the loop on time, and the change over the stall.
        self.faults_before: int | None = None
        self.faults: int | None = None
        self._stop = threading.Event()
        self._runner = threading.Thread(target=self._watch, name="loop-watchdog", daemon=True)

    def start(self) -> None:
        self.beat()
        self.faults_before = page_faults()
        self._runner.start()

    def beat(self) -> None:
        """The ticker woke: the next beat is due in a second."""
        self.due = self.clock() + 1.0

    def stop(self) -> None:
        self._stop.set()
        if self._runner.is_alive():
            self._runner.join(timeout=2.0)

    def _watch(self) -> None:
        while not self._stop.wait(self.interval):
            self.check()

    def check(self) -> None:
        """One look from outside the loop (every `interval`): while the beat is on time the page-fault count is kept;
        once it is `threshold` late, the stack and the page faults taken since the last look at a loop on time are
        logged, once for the stall. Never raises."""
        try:
            due = self.due
            if due is None or self.clock() < due:  # on time: the count a stall is measured from
                self.faults_before = page_faults()
                return
            if due == self.reported or self.clock() - due < self.threshold:
                return
            self.reported = due
            self.stack = _loop_stack(self.thread)
            _state["watch_stack"] = self.stack
            now_faults = page_faults()
            self.faults = (now_faults - self.faults_before
                           if now_faults is not None and self.faults_before is not None else None)
            _state["watch_faults"] = self.faults
            logging.getLogger(__name__).error("event loop stalled over %.1f s; blocked at %s; page faults %s",
                                              self.clock() - due, self.stack,
                                              "unknown" if self.faults is None else f"+{self.faults}")
        except Exception:
            return


_dog: StallWatchdog | None = None


def sample_pool() -> None:
    from app import db

    for engine in (getattr(db, "_engine", None), getattr(db, "_lifeline_engine", None)):
        try:
            if engine is not None:
                gauge("pool_out", engine.sync_engine.pool.checkedout())
        except Exception:
            continue


async def pages(data: Path | None) -> None:
    """The database's page and free-page counts, on a reader (no `dbstat`, no checkpoint)."""
    from sqlalchemy import text

    from app import db

    async with db.read_session_factory()() as reader:
        count = (await reader.execute(text("PRAGMA page_count"))).scalar() or 0
        free = (await reader.execute(text("PRAGMA freelist_count"))).scalar() or 0
        await reader.commit()
    gauge("db_pages", float(count))
    gauge("db_free_pages", float(free))
    for outcome in ("ok", "failed"):  # the `PRAGMA optimize` that ran beside the ones that did not, since the last hour
        was = _state["optimize"].get(outcome, 0)
        now = db.optimize_counts[outcome]
        _state["optimize"][outcome] = now
        add(SYS, f"optimize_{outcome}", max(now - was, 0))


async def run(program: str, folder: Path | None, *, ticks: int | None = None,
              sleep: Callable[[float], Any] | None = None, now: Callable[[], float] | None = None) -> None:
    """The program's one sampler task: a 1 s ticker, and on its beats the readings above. `ticks` and `sleep` let a test
    run a number of beats without waiting."""
    pause = sleep or asyncio.sleep
    clock_now = now or CLOCK
    expected = clock_now() + 1.0
    beat = 0
    while ticks is None or beat < ticks:
        await pause(max(expected - clock_now(), 0.0))
        arrived = clock_now()
        note_late(arrived - expected, arrived)
        expected = arrived + 1.0
        if _dog is not None:
            _dog.beat()
        beat += 1
        db.watchdog()  # a write lock that stays held is freed within minutes (never raises)
        try:
            if beat % SELF_EVERY == 0:
                sample_self()
                sample_pool()
            if program != "page" and beat % TREE_EVERY == 0:
                await asyncio.to_thread(sample_tree, folder, at=datetime.now(UTC).isoformat(timespec="seconds"))
            if program != "page" and beat % DISK_EVERY == 0:
                sample_disk(folder)
            if program != "page" and beat % PAGES_EVERY == 0:
                await pages(folder)
        except Exception:
            _warn_once("sampler")
        if program == "page":  # the page program has no meter: its own beat writes the window's lines
            _page_window()


def _page_window() -> None:
    """The page program's 15-minute flush: when the clock has moved into a new window, the one that ended is written.
    (The engine's flush is the meter's, `fetch/traffic.py`: no second flush there.)"""
    current = window_start(NOW())
    before = _state.get("page_window")
    _state["page_window"] = current
    if before is not None and before != current:
        flush(began=before, ended=current)


_task: asyncio.Task | None = None


def start(program: str, folder: Path | None = None) -> asyncio.Task | None:
    """Begin the program's sampler and its write-turn ledger, and make sure the meter's 15-minute window is running (its
    flush writes this module's lines). Nothing here takes a write turn."""
    global _task
    install(program)
    if folder is None:
        from app import settings

        folder = settings.data_dir()
    _state["program"] = program
    from app import crash_dump
    from app import settings as app_settings

    crash_dump.enable(program, folder, bool(app_settings.settings.debug))
    windows.install()  # the measuring windows of debug mode (`gate.late`, `route.window`, `hub.window`)
    if program != "page":  # the meter's window is the flush's clock (the page program runs its own, `_page_window`)
        try:
            from app.jobsearch.fetch import traffic

            traffic.meter.ensure_started()
        except Exception:
            _warn_once("meter")
    global _dog
    if _dog is None and app_settings.settings.debug:  # the stall logger is a debug tool (settings.debug)
        import threading

        _dog = StallWatchdog(threading.get_ident())
        _dog.start()
    if _task is None or _task.done():
        _task = asyncio.get_running_loop().create_task(run(program, folder), name="resources-sampler")
    return _task


async def stop() -> None:
    """The program is stopping: end the sampler. The engine's last window is written by the meter's stop
    (`flush(final=True)`); the page program has no meter and writes its own here."""
    global _task, _dog
    dog, _dog = _dog, None
    from app import crash_dump

    crash_dump.disable()
    if dog is not None:
        dog.stop()
    task, _task = _task, None
    if task is not None and not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
    if _state.get("program") == "page":
        flush(final=True)
    uninstall()


# --- the flush -------------------------------------------------------------------------------------------------------

_last: dict[tuple[str, str], float] = {}
_last_clock: dict[str, dict] = {}
_last_flush: dict[str, Any] = {"at": None}
#: A test replaces them: the wall clock (UTC).
NOW: Callable[[], datetime] = lambda: datetime.now(UTC)  # noqa: E731


def window_start(moment: datetime) -> datetime:
    """The 15-minute window (UTC) `moment` is in: its start."""
    moment = moment.astimezone(UTC)
    return moment.replace(minute=moment.minute - moment.minute % 15, second=0, microsecond=0)


def n(value: float | int) -> str:
    if isinstance(value, float):
        return str(int(value)) if value == int(value) and abs(value) < 1e15 else f"{value:.3f}".rstrip("0").rstrip(".")
    return str(value)


def say(event: str, fields: dict[str, object], *, warn: bool = False) -> None:
    """One night line from this module. Numbers are written as text. Never raises."""
    try:
        shown = {k: (n(v) if isinstance(v, int | float) and not isinstance(v, bool) else v) for k, v in fields.items()}
        (_log.warning if warn else _log.info)(night_log.line(event, **shown))
    except Exception:
        return


def _percentile(buckets: list[int], share: float) -> float:
    total = sum(buckets)
    if not total:
        return 0.0
    need, seen = share * total, 0
    for i, count in enumerate(buckets):
        seen += count
        if seen >= need:
            return EDGES[i] if i < len(EDGES) else EDGES[-1] * 2
    return EDGES[-1] * 2


def _pack(items: Iterable[tuple[str, float]], limit: int = 8) -> str:
    rows = sorted(items, key=lambda kv: (-kv[1], kv[0]))[:limit]
    return ",".join(f"{k}:{n(round(v, 3) if isinstance(v, float) else v)}" for k, v in rows if v) or "none"


def delta() -> tuple[dict[tuple[str, str], float], dict[tuple[str, str], float], dict[str, dict]]:
    """What the counters, the window's largest figures and the clock gained since the last flush; the baselines move to
    now. (The counters are never reset: this only remembers where the last window ended.)"""
    now = dict(_c)
    gained = {k: v - _last.get(k, 0.0) for k, v in now.items() if v - _last.get(k, 0.0) > 0}
    _last.clear()
    _last.update(now)
    peaks = dict(_max)
    _max.clear()
    snap = clock.snapshot()
    moved: dict[str, dict] = {}
    for function, row in snap.items():
        before = _last_clock.get(function, {"w": 0.0, "c": 0.0, "spans": 0, "cats": {}})
        cats = {k: v - before["cats"].get(k, 0.0) for k, v in row["cats"].items() if v - before["cats"].get(k, 0.0) > 0}
        got = {"w": row["w"] - before["w"], "c": row["c"] - before["c"], "spans": row["spans"] - before["spans"],
               "cats": cats}
        if got["w"] > 0 or got["c"] > 0 or got["spans"] > 0:
            moved[function] = got
    _last_clock.clear()
    _last_clock.update(snap)
    return gained, peaks, moved


def flush(final: bool = False, *, began: datetime | None = None, ended: datetime | None = None) -> int:
    """Write the window's lines (the change since the last flush, keyed by the window's UTC start). Returns how many
    lines were written. Never raises; takes no write turn."""
    try:
        from app import program

        end: datetime = ended or NOW()
        start: datetime = began or _last_flush["at"] or end
        # keyed by the window the middle of the span is in, so a flush a moment before or after a quarter hour lands in
        # the window it mostly covers
        middle = start + (end - start) / 2
        _last_flush["at"] = end
        gained, peaks, moved = delta()
        head = {"program": getattr(program, "PROGRAM", "-"), "pid": os.getpid(), "win": window_start(middle).isoformat(
            timespec="minutes").replace("+00:00", "Z"), "local": start.astimezone().isoformat(timespec="minutes"),
            "final": final}
        written = 0
        scopes = {k[0] for k in gained if not k[0].startswith(("turn:", "read:")) and k[0] != SYS} | set(moved)
        for function in sorted(scopes):
            row = moved.get(function, {"w": 0.0, "c": 0.0, "spans": 0, "cats": {}})
            say("fn.window", {"function": function, **head, **_fn_fields(function, gained, peaks, row)})
            written += 1
        sys_fields = _sys_fields(gained, peaks)
        if sys_fields:
            say("sys.window", {**head, **sys_fields})
            written += 1
        turns = _turn_fields(gained, peaks)
        if turns:
            say("turn.window", {**head, **turns})
            written += 1
        reads = _read_fields(gained, peaks)
        if reads:
            say("read.window", {**head, **reads})
            written += 1
        windows.flush_all()  # debug mode's measuring lines for the same window; each writes only what it saw
        _g.clear()
        _gat.clear()
        _state["outside_top"] = None
        return written
    except Exception:
        return 0


def _fn_fields(function: str, gained: dict, peaks: dict, row: dict) -> dict[str, object]:
    def g(metric: str) -> float:
        return gained.get((function, metric), 0.0)

    out: dict[str, object] = {}
    seconds = clock.split(row["w"], row["cats"])
    out.update(w=round(row["w"], 3), c=round(row["c"], 3), spans=row["spans"],
               w_net=round(clock.w_net(row["w"], row["cats"]), 3), cats=_pack(seconds.items()))
    for key in ("reqs", "down", "up", "decoded", "n304", "loads", "blank", "resp", "pdown", "pup", "fp_down",
                "other_down", "late", "unsized", "req_failed", "dead_failed", "no_news", "imap_down", "imap_up"):
        if g(key):
            out[key] = int(g(key))
    for prefix, name in (("k:", "kinds"), ("st:", "status"), ("rt:", "rtypes")):
        found = [(k[1][len(prefix):], v) for k, v in gained.items() if k[0] == function and k[1].startswith(prefix)]
        if found:
            out[name] = _pack(found)
    hosts = [(k[1][2:-2], v) for k, v in gained.items() if k[0] == function and k[1].startswith("h:")
             and k[1].endswith(":r")]
    for i, (host, count) in enumerate(sorted(hosts, key=lambda kv: (-kv[1], kv[0]))[:TOP_HOSTS], start=1):
        kb = gained.get((function, f"h:{host}:b"), 0.0) / 1000
        out[f"h{i}"] = f"{host}:{int(count)}:{round(kb)}"
    rest = sorted(hosts, key=lambda kv: (-kv[1], kv[0]))[TOP_HOSTS:]
    if rest:
        out["h_others"] = f"{len(rest)}:{int(sum(v for _, v in rest))}"
    if g("t_n") or g("t_wait"):
        out.update(t_n=int(g("t_n")), t_held=round(g("t_held"), 3), t_wait=round(g("t_wait"), 3),
                   t_stmt=round(g("t_stmt"), 3), t_file=round(g("t_file"), 3),
                   t_max=round(peaks.get((function, "t_max"), 0.0), 3),
                   t_wait_max=round(peaks.get((function, "t_wait_max"), 0.0), 3),
                   t_p95=_percentile([int(g(f"t_b{i}")) for i in range(len(EDGES) + 1)], 0.95))
    if g("rt_n"):
        out.update(rt_n=int(g("rt_n")), rt_held=round(g("rt_held"), 3))
    busy = [(k[1][5:], v) for k, v in gained.items() if k[0] == function and k[1].startswith("busy:")]
    if busy:
        out["busy"] = _pack(busy)
    return out


_GAUGES_MAX = ("total_mb", "mem_outside_mb",
               "self_priv_mb", "self_ws_mb", "self_peak_mb", "tree_mb", "commit_pct", "m_cpu_pct", "tree_cpu_pct",
               "db_mb", "wal_mb", "shm_mb", "pool_out", "db_pages", "db_free_pages")
_GAUGES_MIN = ("free_mb", "disk_free_gb")


def _sys_fields(gained: dict, peaks: dict) -> dict[str, object]:
    out: dict[str, object] = {}
    mine = {k[1]: v for k, v in gained.items() if k[0] == SYS}
    for key, value in sorted(mine.items()):
        if key.startswith("loop_b"):
            out[key] = int(value)
        elif key in ("loop_n", "pool_wait_n", "pool_timeouts"):
            out[key] = int(value)
        else:
            out[key.replace(":", "_")] = round(value, 3)
    for name, (low, high, total, count) in sorted(_g.items()):
        if name.startswith(("mb:", "procs:")):
            out[name.replace(":", "_") + "_max"] = round(high, 1)
        elif name in _GAUGES_MAX:
            out[f"{name}_max"] = round(high, 1)
        elif name in _GAUGES_MIN:
            out[f"{name}_min"] = round(low, 1)
        if name == "tree_mb" and name in _gat:
            out["tree_mb_at"] = _gat[name]
        if name in ("m_cpu_pct", "tree_cpu_pct"):
            out[f"{name}_sum"] = round(total, 1)
            out[f"{name}_cnt"] = count
    if (SYS, "loop_max_s") in peaks:
        out["loop_max_s_max"] = round(peaks[(SYS, "loop_max_s")], 3)
    if _state.get("outside_top"):
        out["outside_top5"] = _state["outside_top"][1]
    stall = _state.get("stall")
    if stall:
        out["stall_s_max"], out["stall_at"] = round(stall[0], 2), stall[1]
        if _state.get("stall_faults") is not None:
            out["stall_faults"] = _state["stall_faults"]
        _state["stall"] = None
        _state["stall_faults"] = None
    return out


def _turn_fields(gained: dict, peaks: dict) -> dict[str, object]:
    places = {}
    for (scope, metric), value in gained.items():
        if scope.startswith("turn:") and metric == "held":
            places[scope[5:]] = value
    out: dict[str, object] = {}
    for i, (place, held) in enumerate(sorted(places.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_PLACES], start=1):
        scope = f"turn:{place}"
        out[f"p{i}"] = (f"{_short_place(place)}:{int(gained.get((scope, 'n'), 0))}:{round(held, 2)}:"
                        f"{round(gained.get((scope, 'wait'), 0.0), 2)}:{round(gained.get((scope, 'stmt'), 0.0), 2)}:"
                        f"{round(peaks.get((scope, 'max'), 0.0), 2)}")
    return out


def _read_fields(gained: dict, peaks: dict) -> dict[str, object]:
    """The slow readers' places, longest total first: `place:count:seconds held:longest` (places and numbers only)."""
    places = {scope[5:]: gained.get((scope, "held"), 0.0) for (scope, metric) in gained
              if scope.startswith("read:") and metric == "n"}
    out: dict[str, object] = {}
    for i, (place, held) in enumerate(sorted(places.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_PLACES], start=1):
        scope = f"read:{place}"
        out[f"r{i}"] = (f"{_short_place(place)}:{int(gained.get((scope, 'n'), 0))}:{round(held, 2)}:"
                        f"{round(peaks.get((scope, 'max'), 0.0), 2)}")
    return out


def _short_place(place: str) -> str:
    """`app.jobsearch.x.y:func:line` as `y.func:line`."""
    bits = place.split(":")
    if len(bits) >= 3:
        return f"{bits[0].rsplit('.', 1)[-1]}.{bits[1]}:{bits[2]}"
    return place


# --- reading a day back ----------------------------------------------------------------------------------------------

_TOKEN = re.compile(r'(\w+)=("[^"]*"|\S+)')
_LINE = re.compile(r"^(\S+) (fn\.window|sys\.window|turn\.window|start|stop) ?(.*)$")


def parse(text: str) -> tuple[str, dict[str, str]] | None:
    """One night line as (event, fields), or None for a line that is not one of ours."""
    found = _LINE.match(text.strip())
    if not found:
        return None
    return found.group(2), {k: v.strip('"') for k, v in _TOKEN.findall(found.group(3))}


def log_files(folder: Path) -> list[Path]:
    """`night.log` and its rotations (`night.log.1`, ...), oldest first."""
    base = folder / "logs" / night_log.FILE_NAME
    rotated = sorted((p for p in base.parent.glob(night_log.FILE_NAME + ".*") if p.suffix[1:].isdigit()),
                     key=lambda p: -int(p.suffix[1:]))
    return [*rotated, *([base] if base.exists() else [])]


def _num(text: str | None) -> float:
    try:
        return float(text) if text is not None else 0.0
    except ValueError:
        return 0.0


def _unpack(text: str | None) -> dict[str, float]:
    out: dict[str, float] = {}
    for part in (text or "").split(","):
        if ":" in part:
            k, v = part.rsplit(":", 1)
            out[k] = out.get(k, 0.0) + _num(v)
    return out


_SUMMED_FN = ("w", "c", "spans", "w_net", "reqs", "down", "up", "decoded", "n304", "loads", "blank", "resp", "pdown",
              "pup", "fp_down", "other_down", "late", "unsized", "req_failed", "dead_failed", "no_news", "imap_down",
              "imap_up", "t_n", "t_held", "t_wait", "t_stmt", "t_file", "rt_n", "rt_held")


def _blank() -> dict[str, Any]:
    return {"cats": {}, "kinds": {}, "status": {}, "rtypes": {}, "busy": {}, "hosts": {}, "t_max": 0.0}


def _fold(into: dict[str, Any], fields: dict[str, str]) -> None:
    for key in _SUMMED_FN:
        if key in fields:
            into[key] = into.get(key, 0.0) + _num(fields[key])
    for key, name in (("cats", "cats"), ("kinds", "kinds"), ("status", "status"), ("rtypes", "rtypes"),
                      ("busy", "busy")):
        for k, v in _unpack(fields.get(key)).items():
            into[name][k] = into[name].get(k, 0.0) + v
    into["t_max"] = max(into["t_max"], _num(fields.get("t_max")))
    for key, value in fields.items():
        if re.fullmatch(r"h\d+", key):
            host, reqs, kb = (value.rsplit(":", 2) + ["0", "0"])[:3] if value.count(":") >= 2 else (value, "0", "0")
            row = into["hosts"].setdefault(host, [0.0, 0.0])
            row[0] += _num(reqs)
            row[1] += _num(kb)


def read_day(folder: Path | None, start: datetime, end: datetime, *, ticked: Callable[[datetime], bool],
             files: list[Path] | None = None) -> dict[str, Any]:
    """The windows of [start, end) in `night.log` and its rotations, summed across processes. The windows whose start
    is in a ticked hour (`ticked`) are `in`, the others `out`. `{in: {function: sums}, out: {...}, sys_in: {...},
    sys_out: {...}, turn: {place: [n, held, wait, stmt, max]} over every window,
    turn_in: the same over ticked windows, restarts, pids}`. A line that cannot be read is
    skipped."""
    result: dict[str, Any] = {"in": {}, "out": {}, "sys_in": {}, "sys_out": {}, "turn": {}, "turn_in": {},
                              "restarts": 0,
                              "pids": set(), "windows": set()}
    for path in files if files is not None else (log_files(folder) if folder else []):
        try:
            handle = path.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for text in handle:
                got = parse(text)
                if got is None:
                    continue
                event, fields = got
                if event == "start":
                    when = _stamp(text)
                    if when is not None and start <= when < end:
                        result["restarts"] += 1
                    continue
                if event == "stop":
                    continue
                try:
                    win = datetime.fromisoformat(fields["win"].replace("Z", "+00:00"))
                except (KeyError, ValueError):
                    continue
                if not start <= win < end:
                    continue
                result["pids"].add(fields.get("pid"))
                result["windows"].add(fields["win"])
                where = "in" if ticked(win) else "out"
                if event == "fn.window":
                    _fold(result[where].setdefault(fields.get("function", functions.OTHER), _blank()), fields)
                elif event == "sys.window":
                    _fold_sys(result["sys_" + where], fields, fields["win"])
                    if where == "in" and "db_mb_max" in fields:
                        result.setdefault("db_series", {})[fields["win"]] = _num(fields["db_mb_max"])
                else:
                    _fold_turn(result["turn"], fields)
                    if where == "in":
                        _fold_turn(result["turn_in"], fields)
    return result


def _stamp(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text.split(" ", 1)[0]).astimezone(UTC)
    except ValueError:
        return None


#: The figures whose peak keeps the window it came from (`<name>_at`).
_AT_PEAKS = ("tree_mb", "free_mb", "commit_pct", "tree_cpu_pct", "mem_outside_mb")


def _fold_sys(into: dict[str, Any], fields: dict[str, str], win: str) -> None:
    before = into.get("mem_outside_mb_max")
    if "outside_top5" in fields and (before is None or _num(fields.get("mem_outside_mb_max")) >= before):
        into["outside_top5"] = fields["outside_top5"]  # text, from the window of the day's largest outside figure
    for key, value in fields.items():
        if key in ("program", "pid", "win", "local", "final", "stall_at", "outside_top5") or key.endswith("_at"):
            continue
        number = _num(value)
        if key.endswith("_max"):
            if number >= into.get(key, 0.0):
                into[key] = number
                if key[:-4] in _AT_PEAKS:
                    into[key[:-4] + "_at"] = win
        elif key.endswith("_min"):
            if number <= into.get(key, number):
                into[key[:-4] + "_at"] = win
            into[key] = min(into.get(key, number), number)
        else:
            into[key] = into.get(key, 0.0) + number
    into["_pids"] = into.get("_pids", set()) | {fields.get("pid")}


def _fold_turn(into: dict[str, list[float]], fields: dict[str, str]) -> None:
    for key, value in fields.items():
        if re.fullmatch(r"p\d+", key):
            bits = value.rsplit(":", 5)
            if len(bits) == 6:
                place, count, held, wait, stmt, peak = bits
                row = into.setdefault(place, [0.0, 0.0, 0.0, 0.0, 0.0])
                row[0] += _num(count)
                row[1] += _num(held)
                row[2] += _num(wait)
                row[3] += _num(stmt)
                row[4] = max(row[4], _num(peak))


def reset() -> None:
    """Forget everything (a test's start)."""
    _c.clear()
    _hosts.clear()
    _places.clear()
    _read_places.clear()
    _max.clear()
    _g.clear()
    _gat.clear()
    _last.clear()
    _last_clock.clear()
    _last_flush["at"] = None
    _state.update(cmd={}, last_tree={}, last_self=None, last_machine=None, stall_at=-1e9, stall=None, page_window=None,
                  outside_top=None, optimize={}, stall_faults=None,
                  program=None)
    clock.reset()
