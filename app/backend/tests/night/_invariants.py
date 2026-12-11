"""The night's rules, each a function over the trace only: it takes a `Trace` and returns the `Violation`s it finds
(none when the night kept the rule). They read the ledger and the few records of `_ledger`; they run nothing and look at
no clock, file or network. A scenario lane adds its own in a module of its own named `_invariants_<name>.py` with an
`INVARIANTS` dict like this one; `check` finds them, so this file is never edited by two lanes."""

from collections import defaultdict

from app.jobsearch.fetch.fault import Whose
from app.jobsearch.owner_actions import data_rules

from . import Trace, Violation, _rules
from ._ledger import REFUSAL, Row
from ._rules import Invariant
from ._rules import requests as _requests


def _key(trace: Trace, scope: str) -> str:
    """The host or job system a scope's pace is shared with."""
    return trace.scenario.group_of.get(scope, scope)


def grid(trace: Trace) -> list[Violation]:
    """No request outside a ticked hour, except what the owner starts himself (an actor labelled `owner`)."""
    return [Violation("grid", r.t, f"{r.via} request to {r.scope} by {r.actor_id} outside the ticked hours")
            for r in _requests(trace)
            if not r.actor_id.startswith("owner") and not _rules.ticked(trace.scenario.grid, r.t)]


def ladder(trace: Trace) -> list[Violation]:
    """The two-refusal ladder, per scope: the first refusal pauses it to the first ticked hour at or after +24 hours
    (+48 for an added site); a refusal after the pause stops it for good; a success forgets the first. A request inside
    a pause, or any read after a stop, breaks it. What counts nothing (a rest, a bare posting 403 or 404, a 5xx or
    timeout, a self-clearing bot check, an unreadable robots.txt) moves nothing, and nor does a refusal under a stop."""
    out: list[Violation] = []
    for step in _rules.ladder_walk(trace):
        r, scope = step.row, step.scope
        if step.stopped:
            if r.status != REFUSAL:
                out.append(Violation("ladder", r.t, f"request to {scope} after it was stopped for good"))
        elif step.in_pause and step.paused_until is not None:
            added = scope in trace.scenario.added
            out.append(Violation("ladder", r.t, f"request to {scope} {(step.paused_until - r.t) / 3600:.1f} h before "
                                 f"its pause ends (a pause is {48 if added else 24} h, then the next ticked hour)"))
    return out


def page_only(trace: Trace) -> list[Violation]:
    """A job system read only in the page browser gets no plain request at all: no feed, search, description,
    robots.txt or ping (the owner, 2026-11-30)."""
    return [Violation("page_only", r.t, f"plain request ({r.status}) to the page-only host {r.scope}")
            for r in _requests(trace) if r.via == "plain" and r.scope in trace.scenario.page_only]


def pace(trace: Trace) -> list[Violation]:
    """Pace per host or job system, plain and page together. Two page loads on a domain are 45 seconds apart (15 when
    the board changes on a job system's host); at most 7 pages between breaks of 3 minutes; two requests by any paths on
    one key are at least the host's pace apart."""
    out: list[Violation] = []
    by_key: dict[str, list[Row]] = defaultdict(list)
    for r in _requests(trace):
        if r.via in ("plain", "page"):
            by_key[_key(trace, r.scope)].append(r)
    for key, rows in by_key.items():
        floor = _rules.plain_floor(trace.scenario.pace, key)
        for prev, cur in zip(rows, rows[1:], strict=False):
            gap = cur.t - prev.t
            if gap < floor:
                out.append(Violation("pace", cur.t, f"{prev.via} then {cur.via} on {key} {gap:.1f} s apart "
                                     f"(its pace is {floor:.1f} s)"))
        run = 0
        last: Row | None = None
        for cur in (r for r in rows if r.via == "page"):
            if last is not None:
                gap = cur.t - last.t
                same = last.board == cur.board or last.board is None or cur.board is None
                need = _rules.page_gap_floor(same)
                if gap < need:
                    out.append(Violation("pace", cur.t,
                                         f"page loads on {key} {gap:.1f} s apart (at least {need:.0f} s)"))
                run = 0 if _rules.is_break(gap) else run + 1
                if run >= _rules.MOST_PAGES_BETWEEN_BREAKS:
                    out.append(Violation("pace", cur.t, f"{run + 1} pages on {key} with no break"))
                    run = 0
            last = cur
    return out


def order_and_exclusivity(trace: Trace) -> list[Violation]:
    """Two in flight on a calm system break its exclusivity; a challenger handed out while an owner's ask or an added
    job waits breaks the order (the owner, 2026-11-28: challengers go below his asks and added jobs)."""
    out: list[Violation] = []
    by_key: dict[str, list[Row]] = defaultdict(list)
    for r in _requests(trace):
        if _key(trace, r.scope) in trace.scenario.calm:
            by_key[_key(trace, r.scope)].append(r)
    for key, rows in by_key.items():
        for prev, cur in zip(rows, rows[1:], strict=False):
            if cur.t < prev.t + prev.dur:
                out.append(Violation("order", cur.t, f"two requests in flight on the calm system {key}"))
    waiting: set[str] = set()
    for e in sorted(trace.queue, key=lambda e: e.t):
        if e.kind in ("owner", "added"):
            if e.action == "asked":
                waiting.add(e.item)
            else:
                waiting.discard(e.item)
        elif e.kind == "challenger" and e.action == "handed" and waiting:
            out.append(Violation("order", e.t, f"challenger {e.item} handed out while {sorted(waiting)[0]} waits"))
    return out


def hand_over(trace: Trace) -> list[Violation]:
    """No item is handed over more than `MAX_CLAIMS` times (the pool gives it up then)."""
    times: dict[str, int] = defaultdict(int)
    for h in trace.handovers:
        times[h.item] += 1
    found = data_rules.handed_over(dict(times), _rules.MAX_CLAIMS)
    if found.passed:
        return []
    last = max(h.t for h in trace.handovers)
    return [Violation("hand_over", last, found.line or "an item was handed over too often")]


def restart(trace: Trace) -> list[Violation]:
    """No run is left running with no task behind it (a restart that lost its work)."""
    return [Violation("restart", trace.end, f"run {r.run_id} left running with no task")
            for r in trace.runs if r.status == "running" and r.task is None]


def write_turn(trace: Trace) -> list[Violation]:
    """No write turn is held longer than `HOLD_WARN_SECONDS`."""
    return [Violation("write_turn", t.t, f"{t.actor_id} held the write turn {t.held:.1f} s")
            for t in trace.turns if t.held > _rules.HOLD_WARN_SECONDS]


#: A `Fault.fault_of` that is the app's own (`"app"`, `"network"` for its own connection, and the `Whose` values that
#: are not the site's): trouble of these leaves no stop on the host (docs/PRD.md 29.4).
_OURS = frozenset({"app", "network", Whose.OUR_LINE, Whose.OUR_BUSY, Whose.OUR_CODE, Whose.CLAUDE, Whose.OWNER})
#: The only two whose a host's stop or rest can follow from: the site said no, or the site asked for a rest.
_STOPS = frozenset({Whose.SITE_REFUSED, Whose.SITE_LIMITED})


def whose_fault(trace: Trace) -> list[Violation]:
    """Phase 1: trouble that is the app's own (`fault_of` app, or a `Whose` that is ours, the model's or the owner's)
    leaves no stop on the host. Phase 2, for a fault the classifier labelled (`label`, a `Whose` value): the label is
    the scenario's `fault_of`, and a stop or rest follows only from the site saying no or asking for a rest (docs/PRD.md
    28.5 and 29.4: a site that is down, gone or changed, the app's own line, code or queue, Claude and the owner leave
    none)."""
    out = [Violation("whose_fault", f.t, f"the app's own fault on {f.scope} left a stop")
           for f in trace.faults if f.fault_of in _OURS and f.left_stop]
    for f in trace.faults:
        if f.label is None:
            continue
        if f.label != f.fault_of:
            out.append(Violation("whose_fault", f.t, f"{f.scope}: classified {f.label}, the scenario's fault was "
                                 f"{f.fault_of}"))
        if f.left_stop and f.label not in _STOPS and f.fault_of not in _OURS:  # an ours is flagged above
            out.append(Violation("whose_fault", f.t, f"{f.scope}: {f.label} left a stop (only a refusal or a rest "
                                 "may)"))
    return out


def backup_last(trace: Trace) -> list[Violation]:
    """The backup runs once, after every lease has ended and every request has finished (the owner, 2026-11-28: last,
    once everything has stopped)."""
    out: list[Violation] = []
    if len(trace.backups) > 1:
        out.append(Violation("backup_last", trace.backups[1].t, f"{len(trace.backups)} backups in one night"))
    for b in trace.backups:
        for lease in trace.leases:
            if lease.end is None or lease.end > b.t:
                out.append(Violation("backup_last", b.t, f"backup while {lease.actor_id} still held a lease"))
        for r in trace.rows:
            if r.t + r.dur > b.t:
                out.append(Violation("backup_last", b.t, f"backup before the request to {r.scope} finished"))
                break
    return out


def kept_roles(trace: Trace) -> list[Violation]:
    """Every posting read leaves a role or a reason: nothing is dropped silently (CLAUDE.md, "Every role is kept, with
    a reason")."""
    return [Violation("kept_roles", r.t, f"posting {r.posting} read and neither kept nor given a reason")
            for r in trace.reads if not r.kept and not r.reason]


def nothing_alive(trace: Trace) -> list[Violation]:
    """Nothing a night started is left alive at its end."""
    return [Violation("nothing_alive", trace.end, f"{name} still alive at the end") for name in trace.alive]


INVARIANTS: dict[str, Invariant] = {
    "grid": grid,
    "ladder": ladder,
    "page_only": page_only,
    "pace": pace,
    "order": order_and_exclusivity,
    "hand_over": hand_over,
    "restart": restart,
    "write_turn": write_turn,
    "whose_fault": whose_fault,
    "backup_last": backup_last,
    "kept_roles": kept_roles,
    "nothing_alive": nothing_alive,
}
