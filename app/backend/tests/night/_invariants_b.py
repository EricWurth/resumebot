"""The night's rules of the second set of scenarios (a stop that needs a refusal, a page-only job system, restarts, the
queue and its sessions), each a function over the trace only, found by `check` in `__init__.py` (`INVARIANTS`). The
first set is `_invariants.py`; this file is a lane's own so the two sets are never edited together. Helpers and
restated numbers: `_rules_b.py`."""

from collections import defaultdict

from . import Trace, Violation, _rules, _rules_b
from ._ledger import Row
from ._rules import Invariant


def stop_needs_refusal(trace: Trace) -> list[Violation]:
    """A stop (or a pause, or a rest) on a host follows an answer of the site that said no: a 5xx, a timeout and a ping
    that did not connect are no refusal (the owner, 2026-11-19), so a host that never refused is never left stopped."""
    rows = list(trace.rows)
    return [Violation("stop_needs_refusal", f.t, f"{f.scope} is stopped and the ledger holds no refusal of it")
            for f in trace.faults if f.left_stop and f.scope != "db" and not _rules_b.refused(rows, f.scope)]


def page_lease(trace: Trace) -> list[Violation]:
    """One reader at a time holds the page browser's lease: two page loads (or visits) are never in flight together,
    whatever their hosts (the owner, 2026-11-24: one tab, one page at a time)."""
    pages = [r for r in trace.rows if r.via == "page"]
    return [Violation("page_lease", cur.t, f"{cur.scope} was loaded while {prev.scope} was still held")
            for prev, cur in _rules_b.overlapping(pages)]


def challengers_by_number(trace: Trace) -> list[Violation]:
    """Work waiting for a session goes out in the owner's order: a challenger is handed out before a lower-numbered one
    that waited with it (best number first, docs/PRD.md 24.15b). Judged on each item's first hand-out; an item handed
    again after its session went quiet is back in the line by its own number and is left to the hand-over limit."""
    out: list[Violation] = []
    waiting: dict[str, float] = {}
    first: set[str] = set()
    for e in sorted(trace.queue, key=lambda e: e.t):
        if e.kind != "challenger" or e.number is None:
            continue
        if e.action == "asked":
            waiting[e.item] = e.number
        elif e.action == "handed" and e.item not in first:
            first.add(e.item)
            waiting.pop(e.item, None)
            better = [i for i, n in waiting.items() if n > e.number]
            if better:
                out.append(Violation("challengers_by_number", e.t,
                                     f"challenger {e.item} ({e.number}) handed out while {better[0]} "
                                     f"({waiting[better[0]]}) waited"))
    return out


def learning_yields(trace: Trace) -> list[Violation]:
    """Learning never reads a job system or host while the night's scan is reading it: no request of a learner (an actor
    labelled `learn`) lies between the first and the last request of the scan on the same key (the owner, 2026-12-01:
    "no reason to let learning get in the way of Scanning")."""
    out: list[Violation] = []

    def key_of(scope: str) -> str:
        return trace.scenario.group_of.get(scope, scope)

    rows = list(trace.rows)
    for r in rows:
        if r.actor_id.startswith("learn") and r.status == "ok":
            span = _rules_b.scan_span(rows, key_of(r.scope), key_of)
            if span is not None and span[0] <= r.t < span[1]:
                out.append(Violation("learning_yields", r.t, f"learning read {r.scope} while the scan was reading it"))
    return out


def restart_pace(trace: Trace) -> list[Violation]:
    """What the app held in memory is not what keeps its pace: the first request on a host or job system after an engine
    restart is no sooner than its pace after the last before it, and a page no sooner than a page gap after a page (the
    pace the owner set, 2026-11-24, is not undercut by a restart that lost the memory of it)."""
    out: list[Violation] = []
    rows = sorted((r for r in trace.rows if r.via in ("plain", "page")), key=lambda r: r.t)
    by_key: dict[str, list[Row]] = defaultdict(list)
    for r in rows:
        by_key[trace.scenario.group_of.get(r.scope, r.scope)].append(r)
    for at in sorted(trace.scenario.restarts):
        for key, got in by_key.items():
            before = [r for r in got if r.t < at]
            after = [r for r in got if r.t >= at]
            if not before or not after:
                continue
            last, first = before[-1], after[0]
            gap = first.t - last.t
            need = _rules.plain_floor(trace.scenario.pace, key)
            if last.via == "page" and first.via == "page":
                need = max(need, _rules.page_gap_floor(last.board == first.board))
            if gap < need:
                out.append(Violation(
                    "restart_pace", first.t,
                    f"{key} read {gap:.1f} s after the restart's last request (at least {need:.0f} s)"))
    return out


INVARIANTS: dict[str, Invariant] = {
    "stop_needs_refusal": stop_needs_refusal,
    "page_lease": page_lease,
    "challengers_by_number": challengers_by_number,
    "learning_yields": learning_yields,
    "restart_pace": restart_pace,
}
