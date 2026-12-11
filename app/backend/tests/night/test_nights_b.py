"""Nights played through the harness (`run`), second set: S4 the app's own trouble, S5 a job system read only in the
page browser, S6 engine restarts, S7 the queue and its sessions (the analyst's line over lanes that are prompt, late,
silent, crashed or answer twice, and learning that yields to the scan). Each is the kind of night the owner found by
hand and the unit tests could not see (the 2026-12-01 diagnoses); every rule is read off the ledger by `check`
(`_invariants.py` and `_invariants_b.py`). Made-up hosts and roles only (`*.example.*`); no network, no browser, no
model; every night is on the virtual clock, and a night is played once for the worker for each seed."""

import dataclasses
import functools

import pytest

from tests.night import Board, Scenario, Trace, assert_clean, check, run
from tests.night._fakelane import Lane
from tests.night._fakenet import Answer, Rule
from tests.night._seeds import SEEDS
from tests.night._world import PAGE_PATH, PING, QueueItem, Trouble

NIGHT = frozenset(range(1, 7))
GRID = {d: NIGHT for d in range(7)}
DAY = 86400.0
SYSTEM = "jobs"
#: Four hosts on four different platforms (a light check's own-connection count is of different platforms), then three
#: more.
A, B, C, D = "a.example.test", "b.example.com", "c.example.org", "d.example.net"
E, F, G = "e.example.test", "f.example.test", "g.example.test"
ROLES = ("Director of Programs", "Director of Data")


@dataclasses.dataclass(frozen=True)
class NightB(Scenario):
    """A `Scenario` with what the second set plays: scripted trouble, the analyst's line, the sessions that work it, and
    a host the learner reads."""

    troubles: tuple[Trouble, ...] = ()
    roles: tuple[QueueItem, ...] = ()
    lanes: tuple[Lane, ...] = ()
    learn: str = ""


def boards(*hosts: str) -> tuple[Board, ...]:
    return tuple(Board(h, f"Employer {n}", SYSTEM, ROLES) for n, h in enumerate(hosts))


def line_of(owner: int, added: int, challengers: int) -> tuple[QueueItem, ...]:
    return (tuple(QueueItem(f"o{i}", "owner") for i in range(owner))
            + tuple(QueueItem(f"a{i}", "added") for i in range(added))
            + tuple(QueueItem(f"c{i}", "challenger", 95 - 2 * i) for i in range(challengers)))


def settled(trace: Trace) -> dict[str, list]:
    """The roles of the analyst's line by what became of each: done, or given up on with a reason, or neither."""
    out: dict[str, list] = {"done": [], "given_up": [], "lost": []}
    for r in trace.reads:
        if r.posting[0] in "oac" and r.posting[1:].isdigit():
            out["done" if r.kept else "given_up" if r.reason else "lost"].append(r.posting)
    return out


# --- S4: the app's own trouble --------------------------------------------------------------------------------------


def own_trouble(seed: int) -> NightB:
    """S4. The first read of A gets no answer and the light check cannot connect (our own line); B answers 503 (a site
    down); C's reader runs out of its turn (`TurnLate`); the database is busy when the read begins, for longer than a
    step is tried again; D is read as always. Nothing here is the site's refusal."""
    return NightB(
        grid=GRID, group_of=dict.fromkeys((A, B, C, D), SYSTEM), calm=frozenset({SYSTEM}), seed=seed,
        boards=boards(A, B, C, D),
        rules=(Rule(A, Answer(fail="down", label="timeout", latency=5.0), path="/jobs", nth=(1,)),
               Rule(A, Answer(fail="down"), path=PING),
               Rule(B, Answer(status=503, label="5xx", body="unavailable"), path="/jobs", nth=(1,))),
        troubles=(Trouble(A, "line", (0.0, DAY), "network"), Trouble(B, "5xx", (0.0, DAY), "site"),
                  Trouble(C, "turn_late", (0.0, DAY), "app", times=1), Trouble("db", "busy", (3500.0, 4500.0), "app")))


@functools.cache
def played_own_trouble(seed: int) -> Trace:
    return run(own_trouble(seed))


def check_s4_trouble_of_the_apps_own_leaves_no_stop_rest_or_refusal_and_breaks_no_rule(trace: Trace) -> None:
    by_scope = {f.scope: f for f in trace.faults}
    assert {s: f.fault_of for s, f in by_scope.items()} == {A: "network", B: "site", C: "app", "db": "app"}, \
        "every scripted trouble bit, and the scenario says whose fault each was"
    assert not any(f.left_stop for f in trace.faults), "no stop, pause, rest or refusal count came of any of it"
    assert not [r for r in trace.rows if r.status == "refusal"], "no refusal was ever made"
    assert_clean(trace)


def check_s4_a_failed_read_is_pinged_once_and_a_site_that_answered_is_not(trace: Trace) -> None:
    rows = trace.rows
    pings = [r for r in rows if r.status == "ping"]
    assert {r.scope for r in pings} == {A}, "the host that gave no answer was pinged, and no other"
    assert len(pings) == 1 and pings[0].via == "plain" and pings[0].actor_id == f"ping:{A}"
    assert [r.status for r in rows if r.scope == B and r.board == "/jobs"][0] == "5xx"


def check_s4_a_run_that_found_the_database_busy_is_read_again_and_not_left_running_with_no_task(trace: Trace) -> None:
    runs = trace.runs
    assert runs[-1].status == "done", "the read went on after the busy turns"
    assert [r.status for r in runs[:-1]] == ["failed"] * (len(runs) - 1) and len(runs) >= 2, \
        "a step that finds the turn busy is tried again, and a read it ends is begun again"
    assert not [r for r in runs if r.status == "running"]


def check_s4_the_boards_that_were_not_in_trouble_are_read_whatever_the_others_met(trace: Trace) -> None:
    assert {r.scope for r in trace.rows if r.board == "/jobs" and r.status == "ok"} >= {D}
    assert {r.posting for r in trace.reads if r.kept} >= {"d-1", "d-2"}


# --- S5: a job system read only in the page browser -----------------------------------------------------------------


def page_only(seed: int) -> NightB:
    """S5. Seven boards of a job system that is read only in the page browser; the page of C's board refuses its first
    visit. Nothing plain may reach any of them: no robots.txt, ping, feed or description."""
    hosts = (A, B, C, D, E, F, G)
    return NightB(
        grid=GRID, group_of=dict.fromkeys(hosts, SYSTEM), calm=frozenset({SYSTEM}), seed=seed,
        page_only=frozenset(hosts),
        boards=boards(*hosts),
        rules=(Rule(C, Answer(status=403, body="forbidden", label="refusal"), path=PAGE_PATH, nth=(1,)),))


@functools.cache
def played_page_only(seed: int) -> Trace:
    return run(page_only(seed))


def check_s5_a_page_only_job_system_gets_no_plain_request_of_any_kind_and_breaks_no_rule(trace: Trace) -> None:
    hosts = trace.scenario.page_only
    assert not [r for r in trace.rows if r.via == "plain" and r.scope in hosts], \
        "no robots.txt, ping, feed, search or description went to a board of the system"
    assert {r.scope for r in trace.rows if r.via == "page"} == hosts, "every board was visited in the page browser"
    assert [r.status for r in trace.rows if r.via == "page" and r.scope == C] == ["refusal"]
    assert_clean(trace)


def check_s5_the_boards_are_visited_a_persons_gap_apart_and_a_refused_board_is_left_alone(trace: Trace) -> None:
    visits = sorted((r for r in trace.rows if r.via == "page"), key=lambda r: r.t)
    for first, second in zip(visits, visits[1:], strict=False):
        assert second.t >= first.t + first.dur + 60.0, "a visit ends, then a person's gap of 60 to 120 seconds"
    assert len(visits) == 7 and sum(r.scope == C for r in visits) == 1
    assert {r.posting for r in trace.reads if r.kept} >= {f"{h.split('.')[0]}-1" for h in (A, B, D, E, F, G)}
    assert "c-1" not in {r.posting for r in trace.reads}, "nothing was stored from the board that refused"


# --- S6: engine restarts --------------------------------------------------------------------------------------------

#: 03:35 and 04:35, the two restarts of the night of 2026-12-01, and one a quarter minute into the first hand-outs.
RESTARTS = (3615.0, 12900.0, 16500.0)


def restarted(seed: int) -> NightB:
    """S6. Four boards, the first read of C refused (it is paused for a day), the analyst's line worked by three
    sessions, the engine restarted at 03:35 and at 04:35 and once while the sessions hold their first roles."""
    return NightB(
        grid=GRID, group_of=dict.fromkeys((A, B, C, D), SYSTEM), calm=frozenset({SYSTEM}), seed=seed,
        boards=boards(A, B, C, D),
        rules=(Rule(C, Answer(status=403, body="forbidden", label="refusal"), path="/jobs", nth=(1,)),),
        restarts=RESTARTS, roles=line_of(2, 1, 5), lanes=(Lane("p1"), Lane("p2"), Lane("slow", "late")))


@functools.cache
def played_restarted(seed: int) -> Trace:
    return run(restarted(seed))


def check_s6_restarts_lose_no_read_leave_no_run_without_a_task_and_break_no_rule(trace: Trace) -> None:
    assert [r.status for r in trace.runs][-1] == "done" and not [r for r in trace.runs if r.status == "running"]
    postings = [r.posting for r in trace.reads if "-" in r.posting]
    assert len(postings) == len(set(postings)), "no posting was stored twice"
    assert {"a-1", "a-2", "b-1", "b-2", "d-1", "d-2"} <= set(postings) and not any(p.startswith("c-") for p in postings)
    assert_clean(trace)


def check_s6_a_paused_host_stays_paused_across_the_restarts(trace: Trace) -> None:
    refused = [r for r in trace.rows if r.scope == C and r.status == "refusal"]
    assert len(refused) == 1
    assert not [r for r in trace.rows if r.scope == C and r.t > refused[0].t and r.board != "/robots.txt"], \
        "the board that refused is not asked again, restart or none"


def check_s6_a_session_holding_a_role_through_a_restart_still_answers_and_every_role_is_settled(trace: Trace) -> None:
    found = settled(trace)
    assert len(found["done"]) + len(found["given_up"]) == 8 and not found["lost"], found
    assert not [lease for lease in trace.leases if lease.end is None]


# --- S7: the queue and its sessions ---------------------------------------------------------------------------------


def queue_night(seed: int) -> NightB:
    """S7. Thirty roles in the analyst's line (four the owner asked for, three he added by their links, twenty-three
    challengers with their numbers), six sessions that are prompt, late, silent, crashed or answer twice, three boards
    read by the scan, and learning that reads a board of the scan's job system every ten minutes."""
    return NightB(
        grid=GRID, group_of=dict.fromkeys((A, C, D), SYSTEM), calm=frozenset({SYSTEM}), seed=seed,
        boards=boards(A, C, D),
        roles=line_of(4, 3, 23), learn=A,
        lanes=(Lane("p1"), Lane("p2"), Lane("late", "late"), Lane("never", "never"), Lane("crash", "crash"),
               Lane("twice", "twice")))


@functools.cache
def played_queue(seed: int) -> Trace:
    return run(queue_night(seed))


def check_s7_thirty_roles_go_out_in_the_owners_order_and_each_is_kept_with_a_reason(trace: Trace) -> None:
    found = settled(trace)
    assert len(found["done"]) + len(found["given_up"]) == 30 and not found["lost"], found
    first = [e.item for e in sorted(trace.queue, key=lambda e: e.t) if e.action == "handed"]
    assert {i[0] for i in first[:7]} == {"o", "a"}, "the owner's asks and his added jobs go out before any challenger"
    assert_clean(trace)


def check_s7_no_role_is_handed_over_more_than_the_limit_whatever_its_session_does(trace: Trace) -> None:
    from tests.night._rules import MAX_CLAIMS

    times: dict[str, int] = {}
    for h in trace.handovers:
        times[h.item] = times.get(h.item, 0) + 1
    assert times and max(times.values()) <= MAX_CLAIMS
    assert len(trace.handovers) > 30, "silent and late sessions had work taken back"
    assert not check(trace, only="hand_over")


def check_s7_learning_is_turned_away_while_the_scan_reads_and_reads_when_it_is_done(trace: Trace) -> None:
    learned = [r for r in trace.rows if r.actor_id.startswith("learn") and r.via == "db"]
    away, ok = [r for r in learned if r.status == "turned_away"], [r for r in learned if r.status == "ok"]
    scan = [r for r in trace.rows if r.via == "plain" and r.actor_id.startswith("read:")
            and (r.board or "").startswith("/jobs")]
    assert away and ok and max(r.t for r in away) < max(r.t for r in scan) < min(r.t for r in ok if r.t > away[-1].t)
    assert not check(trace, only="learning_yields")


def dead_lanes(seed: int) -> NightB:
    """S7, the other end: every session that comes for the line is silent or crashes, so each role is handed over the
    limit and no further, and is then given up on with its reason."""
    return NightB(grid=GRID, seed=seed, roles=line_of(2, 1, 5),
                  lanes=(Lane("never1", "never"), Lane("never2", "never"), Lane("crash", "crash")))


def check_s7_when_every_session_goes_quiet_each_role_is_given_up_on_after_the_limit(trace: Trace) -> None:
    from tests.night._rules import MAX_CLAIMS

    found = settled(trace)
    assert len(found["given_up"]) == 8 and not found["done"] and not found["lost"], found
    times: dict[str, int] = {}
    for h in trace.handovers:
        times[h.item] = times.get(h.item, 0) + 1
    assert set(times.values()) == {MAX_CLAIMS}
    assert_clean(trace)


# --- one test for each night: a night is played once, and every rule of it is read off its ledger --------------------
# (a night costs seconds of real time, and the suite deals tests to workers one by one, so a night's rules are read in
# one test of its own rather than in a test each, which would play it again on every worker that got one)


@pytest.mark.parametrize("seed", SEEDS)
def test_s4_the_apps_own_trouble_is_nobodys_refusal(seed):
    trace = played_own_trouble(seed)
    check_s4_trouble_of_the_apps_own_leaves_no_stop_rest_or_refusal_and_breaks_no_rule(trace)
    check_s4_a_failed_read_is_pinged_once_and_a_site_that_answered_is_not(trace)
    check_s4_a_run_that_found_the_database_busy_is_read_again_and_not_left_running_with_no_task(trace)
    check_s4_the_boards_that_were_not_in_trouble_are_read_whatever_the_others_met(trace)


@pytest.mark.parametrize("seed", SEEDS)
def test_s5_a_page_only_job_system_is_read_in_pages_alone_at_a_persons_pace(seed):
    trace = played_page_only(seed)
    check_s5_a_page_only_job_system_gets_no_plain_request_of_any_kind_and_breaks_no_rule(trace)
    check_s5_the_boards_are_visited_a_persons_gap_apart_and_a_refused_board_is_left_alone(trace)


@pytest.mark.parametrize("seed", SEEDS)
def test_s6_engine_restarts_lose_nothing_and_undo_no_pause(seed):
    trace = played_restarted(seed)
    check_s6_restarts_lose_no_read_leave_no_run_without_a_task_and_break_no_rule(trace)
    check_s6_a_paused_host_stays_paused_across_the_restarts(trace)
    check_s6_a_session_holding_a_role_through_a_restart_still_answers_and_every_role_is_settled(trace)


@pytest.mark.parametrize("seed", SEEDS)
def test_s7_the_line_goes_out_in_the_owners_order_whatever_the_sessions_do_and_learning_yields(seed):
    trace = played_queue(seed)
    check_s7_thirty_roles_go_out_in_the_owners_order_and_each_is_kept_with_a_reason(trace)
    check_s7_no_role_is_handed_over_more_than_the_limit_whatever_its_session_does(trace)
    check_s7_learning_is_turned_away_while_the_scan_reads_and_reads_when_it_is_done(trace)


@pytest.mark.parametrize("seed", SEEDS)
def test_s7_sessions_that_all_go_quiet_give_every_role_up_after_the_limit_with_its_reason(seed):
    check_s7_when_every_session_goes_quiet_each_role_is_given_up_on_after_the_limit(run(dead_lanes(seed)))
