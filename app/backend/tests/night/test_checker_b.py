"""The second set of night invariants (`_invariants_b.py`) on hand-written traces: for each, one trace that breaks it
and one clean trace, so the rules are reviewable with no harness. Made-up hosts only; times are seconds from a Monday
00:00, and the grid ticks 1 to 6 AM every day."""

from tests.night import Scenario, Trace, check
from tests.night._ledger import Fault, QueueEvent, Row

H = 3600.0
NIGHT = frozenset(range(1, 7))
GRID = {d: NIGHT for d in range(7)}
A, B, SYS = "a.example.test", "b.example.com", "jobs"
AT = 2 * H


def sc(**more) -> Scenario:
    return Scenario(grid=GRID, **more)


def names(t: Trace, only: str) -> list[str]:
    return [v.invariant for v in check(t, only=only)]


def test_stop_needs_refusal_flags_a_stop_on_a_host_that_only_timed_out_or_answered_5xx():
    rows = (Row(AT, A, "plain", "timeout", "read:a"), Row(AT + 9, B, "plain", "5xx", "read:b"))
    bad = Trace(sc(), rows=rows, faults=(Fault(AT, A, "site", True), Fault(AT + 9, B, "site", True)))
    assert names(bad, "stop_needs_refusal") == ["stop_needs_refusal", "stop_needs_refusal"]


def test_stop_needs_refusal_passes_a_stop_after_a_refusal_a_rest_and_a_fault_that_left_none():
    rows = (Row(AT, A, "plain", "refusal", "read:a"), Row(AT, B, "plain", "rest", "read:b"))
    clean = Trace(sc(), rows=rows, faults=(Fault(AT, A, "site", True), Fault(AT, B, "site", True),
                                           Fault(AT, "db", "app", False)))
    assert check(clean, only="stop_needs_refusal") == []


# --- the page browser's one tab -------------------------------------------------------------------------------------


def test_page_lease_flags_two_visits_in_flight_together_on_different_hosts():
    rows = (Row(AT, A, "page", "ok", "page:a", "A", 40.0), Row(AT + 30.0, B, "page", "ok", "page:b", "B", 40.0))
    bad = Trace(sc(), rows=rows)
    assert names(bad, "page_lease") == ["page_lease"]


def test_page_lease_passes_visits_one_after_another_and_plain_requests_beside_a_visit():
    clean = Trace(sc(), rows=(Row(AT, A, "page", "ok", "page:a", "A", 40.0), Row(AT + 20.0, A, "plain", "ok", "read:a"),
                              Row(AT + 40.0, B, "page", "ok", "page:b", "B", 40.0)))
    assert check(clean, only="page_lease") == []


# --- the order of the line ------------------------------------------------------------------------------------------


def queue(*events: tuple[float, str, float, str]) -> tuple[QueueEvent, ...]:
    return tuple(QueueEvent(t, item, "challenger", action, number) for t, item, number, action in events)


def test_challengers_by_number_flags_a_lower_number_handed_out_while_a_higher_one_waits():
    bad = Trace(sc(), queue=queue((0, "c1", 90, "asked"), (0, "c2", 80, "asked"), (10, "c2", 80, "handed")))
    assert names(bad, "challengers_by_number") == ["challengers_by_number"]


def test_challengers_by_number_passes_best_first_and_a_second_hand_out_of_an_item_taken_back():
    clean = Trace(sc(), queue=queue(
        (0, "c1", 90, "asked"), (0, "c2", 80, "asked"), (10, "c1", 90, "handed"), (20, "c2", 80, "handed"),
        (400, "c1", 90, "handed")))
    assert check(clean, only="challengers_by_number") == []


# --- learning yields to the scan ------------------------------------------------------------------------------------


def learner(t: float, status: str = "ok") -> Row:
    return Row(AT + t, A, "plain", status, f"learn:{A}", "/jobs", 0.3)


def scan(t: float) -> Row:
    return Row(AT + t, A, "plain", "ok", f"read:{A}", "/jobs", 0.3)


def test_learning_yields_flags_a_learning_read_between_two_reads_of_the_scan():
    bad = Trace(sc(), rows=(scan(0), learner(500), scan(1000)))
    assert names(bad, "learning_yields") == ["learning_yields"]


def test_learning_yields_passes_learning_before_the_scan_after_it_and_on_a_host_the_scan_does_not_read():
    clean = Trace(sc(), rows=(learner(-500), scan(0), scan(1000), learner(1500),
                              Row(AT + 500, B, "plain", "ok", f"learn:{B}", "/jobs", 0.3)))
    assert check(clean, only="learning_yields") == []


def test_learning_yields_counts_the_hosts_of_one_job_system_as_one():
    both = sc(group_of={A: SYS, B: SYS})
    bad = Trace(both, rows=(scan(0), Row(AT + 500, B, "plain", "ok", f"learn:{B}", "/jobs", 0.3), scan(1000)))
    assert names(bad, "learning_yields") == ["learning_yields"]


# --- a restart does not undo the pace -------------------------------------------------------------------------------


def test_restart_pace_flags_the_first_request_after_a_restart_sooner_than_the_pace_after_the_last_before_it():
    bad = Trace(sc(restarts=(AT + 10.0,), pace={A: 30.0}), rows=(scan(0), scan(10.5)))
    assert names(bad, "restart_pace") == ["restart_pace"]


def test_restart_pace_flags_a_page_load_after_a_restart_sooner_than_a_page_gap_after_a_page():
    rows = (Row(AT, A, "page", "ok", "page:a", "A", 2.0), Row(AT + 20.0, A, "page", "ok", "page:a", "A", 2.0))
    assert names(Trace(sc(restarts=(AT + 10.0,)), rows=rows), "restart_pace") == ["restart_pace"]


def test_restart_pace_passes_a_start_a_pace_after_the_last_request_and_hosts_not_read_before():
    rows = (scan(0), scan(20.0), Row(AT + 11.0, B, "plain", "ok", "x"))
    clean = Trace(sc(restarts=(AT + 10.0,), pace={A: 8.0}), rows=rows)
    assert check(clean, only="restart_pace") == []
