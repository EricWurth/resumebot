"""The restated words and small helpers of the browser queue's invariants (`_invariants_q.py`). Independent in logic,
shared in nothing but the owner's rulings, which are named where they are used: what an outcome is called is written
again here, on purpose, so a rename in the app is seen by the night and not followed by it."""

from . import Trace
from ._ledger import Take

SLACK = 1e-3
#: The outcomes of an attempt that use a try of the item (CLAUDE.md: a page that could not be read is tried again, three
#: tries in all). A time box that ran out is logged as `unreadable`.
USES_A_TRY = frozenset({"unreadable", "not_found", "failed"})


def held_until(trace: Trace, take: Take) -> float:
    """When the taker no longer held the item: the first settle by the same actor of the same item at or after the take,
    or never (the night ended with the item held)."""
    ends = [s.t for s in trace.settles if s.actor == take.actor and s.item == take.item and s.t >= take.t - SLACK]
    return min(ends, default=float("inf"))


def lost(trace: Trace) -> set[str]:
    """The claims the runner gave back because its start never reached it (`Claim` "released")."""
    return {c.claim for c in trace.claims if c.outcome == "released"}
