"""The scenario lane A's rules over a night's trace (`_invariants.py` is not edited: `check` finds this module by its
name). A rest of a job system, a pause that ends and is read again, what counts nothing, the day's backup, Pause search
activity and Run now. The rules that need a scenario's own expectations (`_rules_a.NightA`) apply only to a `NightA`;
a night another lane plays is held to the one that is the owner's rule for every night (`rest_system`)."""

from . import Trace, Violation, _invariants, _rules
from ._ledger import OK, REFUSAL
from ._rules import Invariant, by_scope
from ._rules import requests as _requests
from ._rules_a import DAY, block_end, by_owner, lane_a, last_block_end, pauses_of, rest_end, system_of

#: How long after a day's last block ends, or after its last request, the backup may wait (the world looks at the
#: backup every minute for two hours after a block's end).
BACKUP_WITHIN = 7200.0
#: What counts toward nothing and is not a rest: the scope must be read on as before.
NOTHING = ("posting_403", "robots_unreadable", "bot_check_clears")
#: The seconds a run in flight may still take for its current item after the pause begins.
ITEM = 0.0


def _end(trace: Trace) -> float:
    return trace.scenario.days * DAY


def rest_system(trace: Trace) -> list[Violation]:
    """A 429 that answers 429 again after its wait, and a second sign of a soft limit, rest the host and its whole job
    system for a day (24 hours, then the first ticked hour), and never stop it for good: nothing the schedule sends goes
    to any host of the system until then, and the system is read again after it (CLAUDE.md, "One block does not shut
    down a job system", the owner, 2026-11-22; PRD 28.5a). A night too short to see the system read again is not held to
    that half."""
    out: list[Violation] = []
    rows = _requests(trace)
    for r in rows:
        if r.status != "rest":
            continue
        key, ends = system_of(trace, r.scope), rest_end(trace.scenario.grid, r.t)
        for x in rows:
            if x.t > r.t and x.t < ends and system_of(trace, x.scope) == key and not by_owner(x):
                out.append(Violation("rest_system", x.t, f"request to {x.scope} {(ends - x.t) / 3600:.1f} h before "
                                     f"the rest of {key} (begun at t={r.t:.0f}) ends"))
        full_day_after = (ends // DAY + 2) * DAY
        if lane_a(trace) and _end(trace) >= full_day_after and not any(
                x.t >= ends and system_of(trace, x.scope) == key for x in rows):
            out.append(Violation("rest_system", ends, f"{key} was never read again after its rest: a rest is not a "
                                 "stop for good"))
    return out


def resumes(trace: Trace) -> list[Violation]:
    """A scope whose last refusal was a first one (a pause, no stop for good) is read again once the pause ends, in the
    next whole day of the night: a first refusal after a success is a first one again (the count is forgotten), and a
    pause is not a stop (the owner, 2026-11-19, "make it two refusals")."""
    if not lane_a(trace):
        return []
    out: list[Violation] = []
    last: dict[str, _rules.LadderStep] = {}
    for step in _rules.ladder_walk(trace):
        last[step.scope] = step
    for scope, step in last.items():
        paused_until = step.paused_until_after
        if step.stopped_after or paused_until is None:
            continue
        rows = [r for r in _requests(trace) if r.scope == scope]
        if rows[-1].t < paused_until and _end(trace) >= (paused_until // DAY + 2) * DAY:
            out.append(Violation("resumes", paused_until, f"{scope} was not read again after its pause ended "
                                 f"(t={paused_until:.0f}): a first refusal is a pause, not a stop for good"))
    return out


#: What a block must still have left, when a pause ends in it, for the board to be due a turn in that block.
LEFT = 3600.0


def resumes_in_block(trace: Trace) -> list[Violation]:
    """A first refusal pauses a board to the refusal plus 24 hours and then the first ticked hour at or after that
    instant (the owner, 2026-11-28: "Next block after 24 hours have passed"; "the instant, not an hour's start"). When
    the instant falls inside a ticked block with an hour or more left, the board is read in that block, after the pause
    ends, and not a day later. A pause the owner's own Pause search activity overlaps is not held to it."""
    if not lane_a(trace):
        return []
    out: list[Violation] = []
    grid, rows = trace.scenario.grid, _requests(trace)
    for step in _rules.ladder_walk(trace):
        ends = step.paused_until_after
        if step.row.status != REFUSAL or step.stopped_after or ends is None or step.in_pause:
            continue
        over = block_end(grid, ends)
        if over is None or over - ends < LEFT or _end(trace) < over:
            continue
        if any(lo < over and hi > ends for lo, hi in pauses_of(trace)):
            continue
        if not any(r.scope == step.scope and ends <= r.t < over for r in rows):
            out.append(Violation("resumes_in_block", ends, f"{step.scope}'s pause ended at t={ends:.0f}, inside a "
                                 f"block that runs to t={over:.0f}, and it was not read in that block"))
    return out


def counts_nothing(trace: Trace) -> list[Violation]:
    """What counts toward nothing (a bare 403 on one posting's page, a robots.txt that cannot be read, a bot check
    that cleared by itself) leaves the scope read as before, not paused: it is read again on the next day of the night
    (the owner, 2026-11-23, 2026-11-28; PRD 28.5g)."""
    if not lane_a(trace):
        return []
    out: list[Violation] = []
    for scope, rows in by_scope(_requests(trace)).items():
        if any(r.status in (REFUSAL, "rest") for r in rows):
            continue
        for r in rows:
            if r.status not in NOTHING:
                continue
            later = int(r.t // DAY) + 1
            if later < trace.scenario.days and not any(x.status == OK and int(x.t // DAY) == later for x in rows):
                out.append(Violation("counts_nothing", r.t, f"{scope} was not read on day {later + 1}, the day after "
                                     f"it answered {r.status}, which counts toward nothing"))
    return out


def roles_read(trace: Trace) -> list[Violation]:
    """On a job system whose every request went well, every role its boards list is read by the end of the night: a
    block that ends in the middle of a read lets the request in flight finish, starts nothing new and goes on in the
    next block (CLAUDE.md, "a read cut at a block's end goes on in the day's next block")."""
    if not lane_a(trace):
        return []
    bad = {system_of(trace, r.scope) for r in trace.rows if r.via != "db" and r.status != OK}
    seen = {r.posting for r in trace.reads}
    out: list[Violation] = []
    for board in trace.scenario.boards:
        if system_of(trace, board.host) in bad:
            continue
        for number in range(1, len(board.roles) + 1):
            if f"{board.host.split('.')[0]}-{number}" not in seen:
                out.append(Violation("roles_read", trace.end, f"role {number} of {board.host} was never read"))
    return out


def backup_last(trace: Trace) -> list[Violation]:
    """The base rule over a night of several days (it takes this module's name, so `check` runs this one in its place;
    any other night is held to the base): a backup is made when nothing is in flight and no session holds a lease, and
    not before a request of any earlier day finished. (The base asks that no request of the whole night ends after the
    backup, which a second day's requests always do; the one backup a day is `backup_at_end`'s.)"""
    if not lane_a(trace):
        return _invariants.backup_last(trace)
    out: list[Violation] = []
    for b in trace.backups:
        out.extend(Violation("backup_last", b.t, f"backup while {lease.actor_id} still held a lease")
                   for lease in trace.leases if lease.start <= b.t and (lease.end is None or lease.end > b.t))
        out.extend(Violation("backup_last", b.t, f"backup before the request to {r.scope} finished")
                   for r in trace.rows if r.t <= b.t < r.t + r.dur)
    return out


def backup_at_end(trace: Trace) -> list[Violation]:
    """The backup is made once a day, at the end of the day's last ticked block (the next midnight when that block
    runs to it), after the day's last request has finished, and at no other time (the owner, 2026-11-28: "it should
    run at the end of the last block of the day. Even if thats midnight.")."""
    if not lane_a(trace):
        return []
    out: list[Violation] = []
    grid = trace.scenario.grid
    rows = _requests(trace)
    windows: list[tuple[float, float]] = []
    for day in range(trace.scenario.days):
        end = last_block_end(grid, day)
        if end is None:
            continue
        done = max([r.t + r.dur for r in rows if int(r.t // DAY) == day and not by_owner(r)] + [end])
        windows.append((done, done + BACKUP_WITHIN))
        if done + BACKUP_WITHIN > _end(trace):
            continue
        found = [b for b in trace.backups if done <= b.t <= done + BACKUP_WITHIN]
        if len(found) != 1:
            out.append(Violation("backup_at_end", done, f"{len(found)} backups where day {day + 1}'s last block ends "
                                 f"(t={end:.0f}); one is due once everything has stopped"))
    out.extend(Violation("backup_at_end", b.t, "a backup that is at no day's last block end")
               for b in trace.backups if not any(lo <= b.t <= hi for lo, hi in windows))
    return out


def pause_holds(trace: Trace) -> list[Violation]:
    """While search activity is paused nothing the schedule starts begins a request (a run in flight stops after its
    current item); what the owner started himself is not held (CLAUDE.md, "Pause search activity")."""
    return [Violation("pause_holds", r.t,
                      f"{r.via} request to {r.scope} begun in the pause (t={start:.0f} to {end:.0f})")
            for start, end in pauses_of(trace)
            for r in _requests(trace) if start + ITEM < r.t < end and not by_owner(r)]


def owner_runs(trace: Trace) -> list[Violation]:
    """What the owner starts himself (Run now) runs outside the ticked hours: each ask he made in a night leaves
    requests labelled `owner` at or after it (PRD 25.14; CLAUDE.md, "what the owner starts himself runs at any
    time")."""
    asks = tuple(getattr(trace.scenario, "owner_runs", ()))
    rows = [r for r in _requests(trace) if by_owner(r)]
    return [Violation("owner_runs", at, f"the owner asked for a run at t={at:.0f} and no request of his followed")
            for at in asks if not any(r.t >= at for r in rows)]


INVARIANTS: dict[str, Invariant] = {
    "rest_system": rest_system,
    "resumes": resumes,
    "resumes_in_block": resumes_in_block,
    "counts_nothing": counts_nothing,
    "roles_read": roles_read,
    "backup_last": backup_last,
    "backup_at_end": backup_at_end,
    "pause_holds": pause_holds,
    "owner_runs": owner_runs,
}
