"""A night that plays the browser queue, the pool's sessions and the pace together (`_queue.py`): the app's own queue,
hand-out, leases, hand-backs, door, claims and code-first worker, with fake sessions that call the door on a script and
load their pages in the fake page browser, on the virtual clock. Made-up hosts and roles only; no network, no model, no
browser. The night's rules are `_invariants_q.py` (who holds what, the sessions and their claims, the tries) and the
pace, grid and ladder rules every night keeps, read off the page loads of the sessions and of the code together.

Two days, because a refused host waits a day: the host that refuses its first page is read again in the second night."""

import functools

import pytest

from tests.night import assert_clean, check
from tests.night._fakenet import Answer, Rule
from tests.night._ledger import REFUSAL
from tests.night._queue import QItem, QueueScenario
from tests.night._seeds import SEEDS
from tests.support import made_once_for_the_run

GRID = {d: frozenset(range(1, 7)) for d in range(7)}
#: Two hosts of each of three made-up sites (one registrable domain each, which is what the page pace is kept for),
#: and one host that refuses its first page.
A, A2 = "jobs.alpha.example.com", "hire.alpha.example.com"
B, B2 = "jobs.bravo.example.net", "jobs.echo.example.net"
C, C2 = "jobs.charlie.example.org", "jobs.foxtrot.example.org"
SITES = {A: "alpha", A2: "alpha", B: "bravo", B2: "bravo", C: "charlie", C2: "charlie"}
ITEMS = (
    QItem("a", A, ("text",), code="text"),  # the code reads it
    QItem("b", B, ("blank", "text")),  # the page is blank once: a try, and the next try reads it
    QItem("c", C),
    QItem("d", A2, ("hang", "text")),  # a session goes silent: its lease and then its time box run out
    QItem("e", B2, ("slow", "text"), code="blank"),  # the code finds a blank page; a session works past its time box
    QItem("f", C2),  # the host refuses its first page: a pause, and the item is read again after it
    QItem("g", A, code="text"),
    QItem("h", B),
    QItem("i", C, ("gone",)),
    QItem("j", A2),
    QItem("k", B2, code="text"),
)


def night(seed: int) -> QueueScenario:
    return QueueScenario(
        grid=GRID, seed=seed, days=2, group_of=SITES, items=ITEMS, sessions=3, code=True, lost_starts=(2,),
        rules=(Rule(C2, Answer(403, "blocked", label=REFUSAL), nth=1),))


@functools.cache
def played(seed: int):
    """The night on `seed`, played once for the run (`made_once_for_the_run`), not once for each worker reading it."""
    from tests.night import run

    return made_once_for_the_run(f"queue-{seed}", lambda: run(night(seed)))


@pytest.mark.parametrize("seed", SEEDS)
def test_the_queue_a_night_of_sessions_and_the_code_worker_breaks_no_rule(seed):
    assert_clean(played(seed))


@pytest.mark.parametrize("seed", SEEDS)
def test_the_night_played_what_its_rules_are_about(seed):
    """A clean night proves nothing if it did nothing: sessions were started and handed items, the code worker took and
    passed items, a start was lost and its claim given back, a host refused and was read again, and tries were used."""
    trace = played(seed)
    takers = {t.actor for t in trace.takes}
    assert "code" in takers and len(takers - {"code"}) >= 3, takers
    assert {c.outcome for c in trace.claims} == {"taken", "released"}
    assert any(s.actor == "code" and s.outcome == "no_result" for s in trace.settles), "the code passed an item on"
    assert {s.outcome for s in trace.settles} >= {"text", "gone", "blocked", "unreadable", "no_result"}
    refused = [r for r in trace.rows if r.scope == C2 and r.status == REFUSAL]
    assert len(refused) == 1
    assert any(r.scope == C2 and r.t > refused[0].t + 86400 for r in trace.rows if r.via == "page")
    assert len(trace.rises) >= 2 and all(r.outcome == "unreadable" for r in trace.rises)
    assert not [v for v in check(trace) if v.invariant.startswith(("idle", "one_", "claims", "tries"))]
