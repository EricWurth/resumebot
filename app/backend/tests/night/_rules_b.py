"""The restated numbers and small helpers of the night checker's second set of invariants (`_invariants_b.py`): what
trouble of the app's own leaves behind, the page browser's one tab, and the order of the work a session is handed.
Independent in logic, shared in constants, as `_rules.py` is; the ruling each cites is named where it is used."""

from collections.abc import Callable

from ._ledger import REFUSAL, Row


def refused(rows: list[Row], scope: str) -> bool:
    """Whether the ledger holds a refusal (or a rest, the soft limit a 429 answered again is) on `scope`: a stop is only
    ever made by an answer of the site that said no."""
    return any(r.scope == scope and r.status in (REFUSAL, "rest") for r in rows)


def overlapping(rows: list[Row]) -> list[tuple[Row, Row]]:
    """Pairs of rows, in time order, where the second begins before the first has ended."""
    out: list[tuple[Row, Row]] = []
    ordered = sorted(rows, key=lambda r: r.t)
    for prev, cur in zip(ordered, ordered[1:], strict=False):
        if cur.t < prev.t + prev.dur - 1e-9:
            out.append((prev, cur))
    return out


def scan_span(rows: list[Row], key: str, key_of: Callable[[str], str]) -> tuple[float, float] | None:
    """The first and the last instant of the scan's requests on one job system or host: from the first request of its
    reads (a plain or page one, never a learner's or a ping) to the end of the last. None when it made none."""
    found = [r for r in rows if r.via in ("plain", "page") and key_of(r.scope) == key
             and not r.actor_id.startswith("learn") and r.status != "ping"]
    if not found:
        return None
    return min(r.t for r in found), max(r.t + r.dur for r in found)
