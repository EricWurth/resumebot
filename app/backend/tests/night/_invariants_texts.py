"""The night's rule of 2026-12-08, a function over the trace only, found by `check` in `__init__.py` (`INVARIANTS`): the
Kanban rule for a job system's owed texts (docs/PRD.md 28.5k). A lane's own file, as `_invariants_b.py` is."""

from collections import defaultdict

from app.jobsearch.fetch import groups

from . import Trace, Violation
from ._ledger import OK, Row
from ._rules import Invariant
from ._rules import requests as _requests

#: What a board's listing request and an owed posting's page ask for in the made-up job system (`_fakenet.FakeSystem`: a
#: board's list is `/jobs`; the postings the night seeds as owed have their own pages, `/jobs/owed-<n>`).
LISTING, OWED = "/jobs", "/jobs/owed-"


def texts_before_boards(trace: Trace) -> list[Violation]:
    """No new board of a job system begins while one of its owed texts could run now (the owner, 2026-12-08: "yes, A and
    B"; "leads we already have go before new reads", 2026-12-03). Read off the ledger: the first listing request of a
    host is its board beginning; an owed text that is read after it, on the same job system, was ready when the board
    began (nothing had refused or rested the group, or its host, before) and so the board was begun in its place. A
    refusal or a rest of the job system before the board's beginning holds the texts, and the boards go on. The yield
    is bounded (3.0.0, `groups.YIELD_SECONDS`): a board that begins `YIELD_SECONDS` or more after the group's first owed
    text was read is the lease handed back at a posting boundary, not a breach."""
    plain = [r for r in _requests(trace) if r.via == "plain"]
    by_group: dict[str, list[Row]] = defaultdict(list)
    for r in plain:
        by_group[trace.scenario.group_of.get(r.scope, r.scope)].append(r)
    out: list[Violation] = []
    for group, rows in by_group.items():
        rows.sort(key=lambda r: r.t)
        owed = [r for r in rows if (r.board or "").startswith(OWED)]
        if not owed:
            continue
        last_owed = max(r.t for r in owed)
        bound = min(r.t for r in owed) + groups.YIELD_SECONDS
        held_from = min((r.t for r in rows if r.status != OK and r.status != "ping"), default=None)
        begun: set[str] = set()
        for r in rows:
            if r.board != LISTING or r.scope in begun:
                continue
            begun.add(r.scope)
            if r.t < last_owed and r.t < bound and (held_from is None or r.t < held_from):
                out.append(Violation("texts_before_boards", r.t,
                                     f"the board on {r.scope} began while an owed text of {group} was still to be read "
                                     f"(read at {last_owed:.0f} s)"))
    return out


INVARIANTS: dict[str, Invariant] = {"texts_before_boards": texts_before_boards}
