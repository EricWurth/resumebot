"""Whose fault, a night played through (docs/PRD.md 28.5 and 29.4; the night layer, docs/qa.md). One scripted night has
a board for each way a site can fail a read (the site refusing, asking for a rest, being down, having nothing there,
answering in a shape the reader does not know) and one that is fine; the app's own engine reads them over the fake net,
and what it says of each (the label on the failed board, the tally and the words of the night's summary, the stops it
left) is set beside what the script made each one. The faults that are not a board's are pinned by the fault
table's own tests (`tests/jobsearch/test_fault_table.py`). The checker's `whose_fault` rule then reads the lot, and
the ladder, pace and grid rules still hold. Made-up hosts only; no network, no browser, no model, no sleeps."""

import functools
from dataclasses import dataclass, replace

from sqlalchemy import select

from app import db
from app.jobsearch.fetch import fault, host_stops
from app.jobsearch.fetch.fault import Status, Whose
from app.jobsearch.models import MissionRun
from tests.night import Board, Rule, Scenario, Trace, _world, assert_clean, check, run
from tests.night._fakenet import BACKOFF, Answer
from tests.night._ledger import REFUSAL, Fault

GRID = {d: frozenset(range(1, 7)) for d in range(7)}
#: The made-up host of each board, and what the script made its trouble.
HOSTS = {name: f"{name}.example.test" for name in ("refused", "limited", "down", "gone", "changed", "fine")}
SCRIPT: dict[str, Whose | None] = {
    "refused": Whose.SITE_REFUSED, "limited": Whose.SITE_LIMITED, "down": Whose.SITE_DOWN, "gone": Whose.SITE_GONE,
    "changed": Whose.SITE_CHANGED, "fine": None}
#: The jobs list each host answers: a 403, a 429 that asks for a wait and answers again, a 503, a 404, and a status the
#: reader has no row for (304).
RULES = (
    Rule(HOSTS["refused"], Answer(403, "no", label=REFUSAL), path="/jobs"),
    # The first 429 is only a back-off; the one after the wait it asked for is the rest (the ledger's labels).
    Rule(HOSTS["limited"], Answer(429, "slow", headers=(("retry-after", "5"),), label=BACKOFF), path="/jobs", nth=1),
    Rule(HOSTS["limited"], Answer(429, "slow", headers=(("retry-after", "5"),), label="rest"), path="/jobs"),
    Rule(HOSTS["down"], Answer(503, "down", label="5xx"), path="/jobs"),
    Rule(HOSTS["gone"], Answer(404, "gone", label="posting_404"), path="/jobs"),
    Rule(HOSTS["changed"], Answer(304, "", label="ok"), path="/jobs"))


def night(seed: int) -> Scenario:
    return Scenario(
        grid=GRID, seed=seed, group_of={host: name for name, host in HOSTS.items()}, rules=RULES,
        boards=tuple(Board(host, f"{name.title()} Works", name) for name, host in HOSTS.items()))


@dataclass(frozen=True)
class Told:
    """What the app said of the night, read from its own records before they were put away."""

    numbers: dict
    summary: str
    stops: frozenset[str]  # the hosts it holds a stop or a rest on at the end


@functools.cache
def played(seed: int) -> tuple[Trace, Told]:
    """The night on `seed`, played once for the worker. The run's numbers and summary and the stops in force are read
    where the harness reads its records, before the database is put away."""
    told: list[Told] = []
    real = _world.World.records

    async def records(self):
        found = await real(self)
        async with db.read_session_factory()() as reader:
            runs = (await reader.scalars(select(MissionRun).where(MissionRun.summary != ""))).all()
            await reader.commit()
        assert len(runs) == 1, "one run read the boards"
        stops = frozenset(h for h in HOSTS.values() if host_stops.stopped_reason(h))
        told.append(Told(runs[0].started, runs[0].summary, stops))
        return found

    _world.World.records = records  # type: ignore[method-assign]
    try:
        trace = run(night(seed))
    finally:
        _world.World.records = real  # type: ignore[method-assign]
    return trace, told[0]


def faults_of(trace: Trace, told: Told) -> tuple[Fault, ...]:
    """The night's faults as the checker reads them: each board that did not read, the time of its last request, whose
    fault the script made it, what the app labelled it (the `whose` on its fault, or the tally's rest for the board
    that was rested) and whether it left a stop."""
    by_employer = {f["employer"]: f.get("whose") for f in told.numbers["faults"]}
    out = []
    for name, truth in SCRIPT.items():
        if truth is None:
            continue
        host = HOSTS[name]
        label = by_employer.get(f"{name.title()} Works")
        if label is None and told.numbers["fault_tally"].get(Whose.SITE_LIMITED.value) and told.numbers["rested"]:
            label = Whose.SITE_LIMITED.value  # a rested board is not a failed one: the tally says whose it was
        last = max(r.t for r in trace.rows if r.scope == host)
        out.append(Fault(last, host, truth.value, host in told.stops, label))
    return tuple(out)


def test_a_night_with_every_whose_labels_each_as_scripted_and_does_what_each_calls_for():
    """One test, so one worker plays the night (a night is seconds of real time)."""
    trace, told = played(1)
    boards = faults_of(trace, told)
    assert {f.fault_of for f in boards} == {w.value for w in SCRIPT.values() if w}, "one event for each site fault"
    assert [(f.scope, f.fault_of, f.label) for f in boards if f.label != f.fault_of] == []
    assert check(replace(trace, faults=boards), only="whose_fault") == []
    # A stop or a rest only where the site said no or asked for a rest (the checker's rule), here exactly those two.
    assert told.stops == {HOSTS["refused"], HOSTS["limited"]}
    # Each failed board's kind is its verdict's kind.
    kinds = {f["employer"]: f["kind"] for f in told.numbers["faults"]}
    for name, status in (("refused", 403), ("down", 503), ("gone", 404), ("changed", 304)):
        assert kinds[f"{name.title()} Works"] == fault.judge(Status(status, listing=True)).fetch_kind.value, name
    # The tally counts each failed read by whose, and only the site's own rest is a rest: one board, the one the site
    # asked to slow down; nothing was left to the clock.
    assert told.numbers["fault_tally"] == {w.value: 1 for w in SCRIPT.values() if w}
    assert (told.numbers["rested"], told.numbers["unread"], told.numbers["failed"]) == (1, 1, 4)
    assert told.summary.count("Rested until the next off hours") == 1 and "1 employer board not read" in told.summary
    assert "The night ended before the read did" not in told.summary
    # The ladder, the pace and the grid hold whatever failed: one refusal then the pause, and a 429 that answered again
    # after its wait is the second, so the rest begins and no third is sent.
    assert_clean(trace)
    assert len([r for r in trace.rows if r.scope == HOSTS["refused"] and r.status == REFUSAL]) == 1
    limited = [r.status for r in trace.rows if r.scope == HOSTS["limited"]]
    assert (limited.count(BACKOFF), limited.count("rest")) == (1, 1)
