"""The rules of the browser queue's night (`_queue.py`: the real queue, the pool's hand-out of sessions, the door
and the code-first worker, with fake sessions on the virtual clock), each a function over the trace only, found by
`check` (`INVARIANTS`). A night that plays no queue leaves the records these read empty, so they find nothing in
it. The pace and the grid are read off the page loads in the ledger by `_invariants.py` (`pace`, `grid`, `ladder`),
the same rules for a session's load, the code's and a plain request. Helpers: `_rules_q.py`."""

from . import Trace, Violation, _rules, _rules_q
from ._rules import Invariant


def idle_session(trace: Trace) -> list[Violation]:
    """No session is started for nothing: a session the pool started for a claim is handed at least one item. (A session
    that asks and is told to stop at once was started while nothing it could take was waiting, which the hand-out is
    there to prevent: `session_kinds.free` says what a session could take now.)"""
    out: list[Violation] = []
    for start in trace.starts:
        if start.claim in _rules_q.lost(trace):
            continue  # its start never reached the runner: no session ran
        if not any(t.actor == start.actor and t.t >= start.t for t in trace.takes):
            out.append(Violation("idle_session", start.t, f"session {start.actor} was started for claim {start.claim} "
                                 "and was handed no item"))
    return out


def one_holder(trace: Trace) -> list[Violation]:
    """No item is held by two takers at once: an item given to a taker is its until the taker hands it back or the app
    takes it back (a lease that ran out, a time box that ended, a pass on); only then may another be given it."""
    out: list[Violation] = []
    holds: dict[str, list[tuple[float, float, str]]] = {}
    for take in trace.takes:
        holds.setdefault(take.item, []).append((take.t, _rules_q.held_until(trace, take), take.actor))
    for item, spans in holds.items():
        spans.sort()
        for (_s1, e1, a1), (s2, _e2, a2) in zip(spans, spans[1:], strict=False):
            if s2 < e1 - _rules_q.SLACK and a1 != a2:
                out.append(Violation("one_holder", s2, f"{item} was given to {a2} while {a1} still held it"))
            elif s2 < e1 - _rules_q.SLACK:
                out.append(Violation("one_holder", s2, f"{item} was given to {a2} again before it was given back"))
    return out


def claims_end(trace: Trace) -> list[Violation]:
    """Every claim the app made for a session is taken by the session or given back: none is left to lapse with nobody
    knowing (`hand_outs.LEASE`: two minutes; the items of a lapsed claim are free again, and the runner it was made for
    was told something and waits for nothing)."""
    return [Violation("claims_end", c.t, f"claim {c.claim} lapsed: no session took it and nobody gave it back")
            for c in trace.claims if c.outcome == "lapsed"]


def tries(trace: Trace) -> list[Violation]:
    """An item's tries rise only on an outcome that uses a try (`unreadable`, `not_found`, `failed`: a page that could
    not be read) and by one: a block, a posting that is gone, a text, a scan that is done, a lease that ran out and a
    pass on to a session use none (the owner, 2026-11-24: nothing is spent where a wall went up or the page was never
    seen)."""
    out: list[Violation] = []
    for rise in trace.rises:
        if rise.outcome not in _rules_q.USES_A_TRY:
            out.append(Violation("tries", rise.t, f"{rise.item} used a try ({rise.before} to {rise.after}) after "
                                 f"{rise.outcome}, which uses none"))
        elif rise.after - rise.before != 1:
            out.append(Violation("tries", rise.t, f"{rise.item} used {rise.after - rise.before} tries at once"))
    return out


def refused_host_waits(trace: Trace) -> list[Violation]:
    """A host that refused once waits out its pause (the ladder's rule, `ladder`) and is read again after it: the items
    that waited for it are not given up on, a first refusal is a pause and no more (the owner, 2026-11-19: "make it two
    refusals"). Judged on a scope whose last refusal was a first one, when the night lasts a whole ticked hour past the
    pause's end."""
    out: list[Violation] = []
    last: dict[str, _rules.LadderStep] = {}
    for step in _rules.ladder_walk(trace):
        last[step.scope] = step
    end = trace.scenario.days * _rules.DAY
    for scope, step in last.items():
        until = step.paused_until_after
        if step.stopped_after or until is None or until + _rules.HOUR >= end:
            continue
        if not any(r.scope == scope and r.t >= until for r in trace.rows if r.via == "page"):
            out.append(Violation("refused_host_waits", until, f"{scope} was never read again after its pause ended"))
    return out


def no_work_outside_hours(trace: Trace) -> list[Violation]:
    """A session or the code takes no item outside the ticked hours of the grid, except what the owner asked for (this
    night asks for none): the hand-out holds work for the grid's hours (CLAUDE.md, "nothing scheduled runs outside its
    ticked hours")."""
    return [Violation("no_work_outside_hours", t.t, f"{t.actor} was given {t.item} outside the ticked hours")
            for t in trace.takes if not _rules.ticked(trace.scenario.grid, t.t)]


INVARIANTS: dict[str, Invariant] = {
    "idle_session": idle_session,
    "one_holder": one_holder,
    "claims_end": claims_end,
    "tries": tries,
    "refused_host_waits": refused_host_waits,
    "no_work_outside_hours": no_work_outside_hours,
}
