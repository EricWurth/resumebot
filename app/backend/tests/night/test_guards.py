"""Three guards for the night simulator, useful whether or not the virtual-clock loop ships. Each parses the app's code
or the root conftest by AST and names what it finds; the lists only shrink.

1. `scan_wall_clock`: every place the app captures or reads a clock a virtual-clock sweep cannot reach.
2. Module state: every module-level mutable in the night code is in `_restart.RESTART` or `_restart.CONSTANTS`.
3. The root conftest: every autouse fixture is classified in `tests/night/conftest.py` as overridden or kept.

The parse is shared (`_trees`, cached) between the first two: about 480 files. The file's 6-second budget (the
docs/testing.md line for a test over 1 second) is that parse, measured in the commit body. Everything is made up."""

import ast
import functools
from pathlib import Path

from tests.night import _restart
from tests.night.conftest import KEEP, OVERRIDE

APP = Path(__file__).resolve().parents[2] / "app"
TESTS = Path(__file__).resolve().parents[1]

CLOCKS = {"monotonic", "monotonic_ns", "time", "time_ns", "perf_counter", "perf_counter_ns", "thread_time",
          "process_time"}


@functools.cache
def _trees() -> dict[str, ast.Module]:
    """Every module of the app, parsed once, by its path under `app/` with forward slashes."""
    return {p.relative_to(APP).as_posix(): ast.parse(p.read_text(encoding="utf8")) for p in sorted(APP.rglob("*.py"))}


# ---- 1. the wall clock -------------------------------------------------------------------------------------------

# "<path under app/>:<kind>" -> why a virtual-clock sweep may leave it. It only shrinks.
WALL_CLOCK_ALLOWED: dict[str, str] = {
    "egress.py:captured": "module `clock`, a name the harness patches on the virtual clock",
    "http_guard.py:captured": "module `clock`, a name the harness patches",
    "jobsearch/browser/camoufox.py:captured": (
        "the page browser's `self.clock`, set per instance, the harness sets its own"),
    "jobsearch/browser/session_tools.py:captured": (
        "module `clock` (patched by name) and the lease field `used`, whose default_factory is patched or whose "
        "objects stay off the ledger (night-harness)"),
    "jobsearch/fetch/engine_search.py:captured": (
        "the one-a-second gap before a search of the owner's own engine; no night test reads it, and the gap is a real "
        "second at most"),
    "jobsearch/fetch/groups.py:captured": "the pacer's `now`, a parameter default each night's pacer is built with",
    "jobsearch/fetch/light_check.py:captured": "module `clock`, a name the harness patches",
    "jobsearch/fetch/polite.py:captured": "module `CLOCK`, a name the harness patches",
    "jobsearch/fetch/refusal_log.py:captured": "module `CLOCK`, a name the harness patches",
    "jobsearch/fetch/traffic.py:captured": "module `CLOCK`, a name the harness patches",
    "jobsearch/postings/board_log.py:captured": (
        "the log's `began` field default_factory: patched, or those objects stay off the ledger (night-harness)"),
    "jobsearch/work/clock.py:captured": "`PERF` and `THREAD` measure the app's own CPU time, never a night's schedule",
    "jobsearch/work/door.py:captured": "the door's `clock` field, given per door; the harness gives its own",
    "jobsearch/work/heartbeat.py:captured": "module `CLOCK`, a name the harness patches",
    "jobsearch/work/resources.py:captured": "module `CLOCK`, a name the harness patches",
    "log_setup.py:call_later": (
        "the Windows listener's accept loop re-arms itself after a socket error (real sockets, a real few seconds); no "
        "night test reaches it"),
    "mailmine/message.py:date.today": "a year bound on a parsed date, a plausibility limit that a night never moves",
    "jobsearch/work/queue/steps.py:captured": "the wall time of a handler's steps for a debug line; it decides nothing",
    "setup_cli.py:captured": "install code, never run in a night (its `_clock` and `_wall` are replaced by its tests)",
}


def _from_time_names(tree: ast.Module) -> set[str]:
    return {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == "time"
            for a in n.names if a.name in CLOCKS}


def _is_clock_ref(node: ast.AST | None, imported: set[str]) -> bool:
    """`time.monotonic` held as a value (not called), or a clock imported by name."""
    if isinstance(node, ast.Attribute):
        return isinstance(node.value, ast.Name) and node.value.id == "time" and node.attr in CLOCKS
    return isinstance(node, ast.Name) and node.id in imported


def _is_running_loop(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and ast.unparse(node.func).endswith("get_running_loop")


def scan_wall_clock(trees: dict[str, ast.Module] | None = None) -> dict[str, list[int]]:
    """`"<path>:<kind>"` -> the lines, for each kind of clock the sweep cannot reach: a captured clock
    (`clock = time.monotonic`, a field's `default_factory=time.monotonic`, a keyword or parameter default),
    `date.today()`, `threading.Timer`, `time.sleep`, and `call_later` on a loop that is not `get_running_loop()`."""
    found: dict[str, list[int]] = {}

    def hit(path: str, kind: str, node: ast.AST) -> None:
        found.setdefault(f"{path}:{kind}", []).append(node.lineno)

    for path, tree in (_trees() if trees is None else trees).items():
        imported = _from_time_names(tree)
        for n in ast.walk(tree):
            if isinstance(n, (ast.Assign, ast.AnnAssign)) and _is_clock_ref(n.value, imported):
                hit(path, "captured", n)
            elif isinstance(n, ast.keyword) and _is_clock_ref(n.value, imported):
                hit(path, "captured", n.value)
            elif isinstance(n, ast.arguments):
                for d in [*n.defaults, *n.kw_defaults]:
                    if _is_clock_ref(d, imported):
                        hit(path, "captured", d)
            elif isinstance(n, ast.Call):
                f = ast.unparse(n.func)
                if f in ("date.today", "datetime.date.today"):
                    hit(path, "date.today", n)
                elif f in ("threading.Timer", "Timer"):
                    hit(path, "threading.Timer", n)
                elif f == "time.sleep":
                    hit(path, "time.sleep", n)
                elif (isinstance(n.func, ast.Attribute) and n.func.attr == "call_later"
                      and not _is_running_loop(n.func.value)):
                    hit(path, "call_later", n)
    return found


def test_the_wall_clock_scan_sees_each_kind_it_is_told_about():
    src = (
        "import time, threading, asyncio\n"            # 1
        "from datetime import date\n"                  # 2
        "from time import monotonic\n"                 # 3
        "clock = time.monotonic\n"                     # 4
        "now = monotonic\n"                            # 5
        "def f(used=time.time, loop=None):\n"          # 6
        "    time.sleep(1)\n"                          # 7
        "    date.today()\n"                           # 8
        "    threading.Timer(1, f)\n"                  # 9
        "    loop.call_later(1, f)\n"                  # 10
        "    asyncio.get_running_loop().call_later(1, f)\n"  # 11, not flagged
        "    return time.monotonic()\n"                # 12, a call, not flagged
        "x = field(default_factory=time.monotonic)\n")  # 13
    got = scan_wall_clock({"made_up/x.py": ast.parse(src)})
    assert got == {"made_up/x.py:captured": [4, 5, 6, 13], "made_up/x.py:time.sleep": [7],
                   "made_up/x.py:date.today": [8], "made_up/x.py:threading.Timer": [9],
                   "made_up/x.py:call_later": [10]}


def test_every_clock_a_virtual_sweep_cannot_reach_is_listed_and_every_listing_still_holds():
    found = scan_wall_clock()
    unlisted = {k: v for k, v in sorted(found.items()) if k not in WALL_CLOCK_ALLOWED}
    assert not unlisted, (
        "a clock the virtual-clock sweep cannot reach (key: lines). Take it from an injectable clock, or list it in "
        f"WALL_CLOCK_ALLOWED with the reason: {unlisted}")
    gone = sorted(set(WALL_CLOCK_ALLOWED) - set(found))
    assert not gone, f"listed and no longer capturing a clock: {gone}; take them out"


# ---- 2. module state ---------------------------------------------------------------------------------------------

STATE_DIRS = ("jobsearch/fetch/", "jobsearch/browser/", "jobsearch/pool/", "jobsearch/work/", "jobsearch/missions/",
              "sites/")
_CONTAINERS = {"dict", "list", "set", "defaultdict", "OrderedDict", "deque", "Counter", "WeakKeyDictionary",
               "WeakValueDictionary", "WeakSet", "Random", "Lock", "Event", "Semaphore", "Queue"}


def _module_name(path: str) -> str:
    return "app." + path.removesuffix(".py").replace("/", ".").removesuffix(".__init__")


def _is_container(v: ast.AST) -> bool:
    if isinstance(v, (ast.Dict, ast.List, ast.Set)):
        return True
    return isinstance(v, ast.Call) and ast.unparse(v.func).split(".")[-1] in _CONTAINERS


def _top_level_assignments(tree: ast.Module):
    for s in tree.body:
        if isinstance(s, ast.Assign) and len(s.targets) == 1 and isinstance(s.targets[0], ast.Name):
            yield s.targets[0].id, s.value
        elif isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name):
            yield s.target.id, s.value


def module_state() -> dict[str, str]:
    """`"<module>:<name>"` -> its path, for each module-level container, random generator or lock in the night code.
    An all-capital name holding a literal table is a constant by convention and is passed over."""
    found: dict[str, str] = {}
    for path, tree in _trees().items():
        if not path.startswith(STATE_DIRS):
            continue
        for name, value in _top_level_assignments(tree):
            if name == "__all__" or value is None or not _is_container(value):
                continue
            if name.lstrip("_").isupper() and isinstance(value, (ast.Dict, ast.List, ast.Set)):
                continue
            found[f"{_module_name(path)}:{name}"] = path
    return found


def test_every_piece_of_module_state_is_classified():
    known = set(_restart.RESTART) | set(_restart.CONSTANTS)
    loose = {k: p for k, p in sorted(module_state().items()) if k not in known}
    assert not loose, (
        "module state the night harness has not been told about: add it to RESTART (the harness clears it when the "
        f"engine restarts) or to CONSTANTS (with the reason it is not state) in tests/night/_restart.py: {loose}")


def test_the_restart_lists_name_only_what_exists_and_do_not_overlap():
    both = sorted(set(_restart.RESTART) & set(_restart.CONSTANTS))
    assert not both, f"in both RESTART and CONSTANTS: {both}"
    top = {_module_name(p): {n for n, _ in _top_level_assignments(t)} for p, t in _trees().items()}
    gone = sorted(k for k in (*_restart.RESTART, *_restart.CONSTANTS)
                  if k.split(":")[1] not in top.get(k.split(":")[0], set()))
    assert not gone, f"named in tests/night/_restart.py and no longer a module-level name: {gone}; take them out"


# ---- 3. the root conftest's autouse fixtures ---------------------------------------------------------------------

def _autouse(conftest: Path) -> set[str]:
    tree = ast.parse(conftest.read_text(encoding="utf8"))
    return {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any("autouse" in ast.unparse(d) for d in n.decorator_list)}


def test_every_root_autouse_fixture_is_classified_as_overridden_or_kept():
    found = _autouse(TESTS / "conftest.py")
    loose = sorted(found - OVERRIDE - KEEP)
    assert not loose, (
        "an autouse fixture in tests/conftest.py the night folder has not classified: add its name to OVERRIDE (the "
        "harness owns that state, and tests/night/conftest.py overrides it) or to KEEP, in tests/night/conftest.py: "
        f"{loose}")
    vanished = sorted((OVERRIDE | KEEP) - found)
    assert not vanished, f"classified in tests/night/conftest.py, no longer an autouse fixture at the root: {vanished}"
    assert not OVERRIDE & KEEP, f"in both OVERRIDE and KEEP: {sorted(OVERRIDE & KEEP)}"


def test_the_night_folder_overrides_exactly_the_names_in_override():
    here = _autouse(TESTS / "night" / "conftest.py")
    assert here == OVERRIDE, (
        f"tests/night/conftest.py overrides {sorted(here - OVERRIDE)} it does not list, and lacks "
        f"{sorted(OVERRIDE - here)}")
