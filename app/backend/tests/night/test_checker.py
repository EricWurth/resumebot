"""The night checker on hand-written traces: for each invariant one trace that breaks it and one clean trace, so the
rules are reviewable with no harness. Made-up hosts only; times are seconds from a Monday 00:00, and the grid ticks 1
to 6 AM every day."""

import pytest

from tests.night import Scenario, Trace, Violation, assert_clean, check
from tests.night import _rules as rules
from tests.night._ledger import (
    Backup,
    Fault,
    Handover,
    Lease,
    QueueEvent,
    Read,
    Row,
    RunRecord,
    Turn,
)

H = 3600.0
D = 24 * H
NIGHT = frozenset(range(1, 7))
GRID = {d: NIGHT for d in range(7)}
A, B, SYS = "a.example.test", "b.example.test", "jobs.example.test"
AT = 2 * H  # 02:00 on the first day, inside the grid


def sc(**more) -> Scenario:
    return Scenario(grid=GRID, **more)


def page(t, scope=A, status="ok", board=None, actor="w1", **more) -> Row:
    return Row(AT + t, scope, "page", status, actor, board, **more)


def plain(t, scope=A, status="ok", actor="w1", **more) -> Row:
    return Row(AT + t, scope, "plain", status, actor, **more)


def trace(*rows: Row, scenario: Scenario | None = None, **records) -> Trace:
    return Trace(scenario or sc(), rows=rows, **records)


def names(t: Trace, only: str) -> list[str]:
    return [v.invariant for v in check(t, only=only)]


def test_grid_flags_a_request_at_0059():
    bad = trace(Row(59 * 60.0, A, "plain", "ok", "w1"))
    assert names(bad, "grid") == ["grid"]


def test_grid_passes_inside_the_hours_and_for_the_owner_and_the_database():
    clean = trace(plain(0), Row(30 * 60.0, A, "plain", "ok", "owner:run-now"), Row(10.0, "db", "db", "ok", "w1"))
    assert check(clean, only="grid") == []


def test_ladder_flags_a_second_refusal_23_hours_after_the_first():
    bad = trace(plain(0, status="refusal"), plain(23 * H, status="refusal"))
    assert names(bad, "ladder") == ["ladder"]


def test_ladder_flags_an_added_site_read_again_after_30_hours():
    bad = trace(plain(0, status="refusal"), plain(30 * H), scenario=sc(added=frozenset({A})))
    assert names(bad, "ladder") == ["ladder"]


def test_ladder_passes_a_pause_of_a_day_then_a_second_refusal_stops_it_for_good():
    # +24 h is 02:00 the next day, a ticked hour: the pause ends at that very instant.
    clean = trace(plain(0, status="refusal"), plain(D, status="refusal"), plain(D + 10, status="refusal"))
    assert check(clean, only="ladder") == []
    after_stop = trace(plain(0, status="refusal"), plain(D, status="refusal"), plain(2 * D))
    assert names(after_stop, "ladder") == ["ladder"]


def test_ladder_pause_runs_on_to_the_next_ticked_hour():
    # A refusal at 07:30 pauses to 07:30 + 24 h, which is not ticked: it waits for 01:00 two days on.
    late = Row(7.5 * H, A, "plain", "refusal", "w1")
    assert rules.pause_end(GRID, late.t, added=False) == 2 * D + H
    early = trace(late, Row(D + 7.5 * H, A, "plain", "ok", "w1"))
    assert names(early, "ladder") == ["ladder"]
    ok = trace(late, Row(2 * D + H, A, "plain", "ok", "w1"))
    assert check(ok, only="ladder") == []


@pytest.mark.parametrize("status", ["rest", "posting_403", "posting_404", "5xx", "timeout", "bot_check_clears",
                                    "robots_unreadable"])
def test_ladder_counts_nothing_for_what_is_no_refusal(status):
    clean = trace(plain(0, status=status), plain(10, status=status), plain(20, status="refusal"), plain(D + 30))
    assert check(clean, only="ladder") == []


def test_ladder_a_success_forgets_the_first_refusal():
    clean = trace(plain(0, status="refusal"), plain(D), plain(D + 10, status="refusal"), plain(2 * D + 10))
    assert check(clean, only="ladder") == []


def test_page_only_flags_a_plain_request_to_a_page_only_host():
    only = sc(page_only=frozenset({SYS}))
    bad = trace(plain(0, SYS, status="robots_unreadable"), scenario=only)
    assert names(bad, "page_only") == ["page_only"]
    assert check(trace(page(0, SYS), scenario=only), only="page_only") == []


def test_pace_flags_two_page_loads_30_seconds_apart_on_one_board():
    bad = trace(page(0, board="x"), page(30, board="x"))
    assert names(bad, "pace") == ["pace"]


def test_pace_allows_a_board_change_at_20_seconds_but_not_at_10():
    scenario = sc(group_of={SYS: SYS})
    assert check(trace(page(0, SYS, board="x"), page(20, SYS, board="y"), scenario=scenario), only="pace") == []
    assert names(trace(page(0, SYS, board="x"), page(10, SYS, board="y"), scenario=scenario), "pace") == ["pace"]


def test_pace_flags_eight_pages_with_no_break_and_passes_a_break():
    bad = trace(*(page(i * 60, board="x") for i in range(8)))
    assert names(bad, "pace") == ["pace"]
    broken = trace(*(page(i * 60 + (200 if i >= 4 else 0), board="x") for i in range(8)))
    assert check(broken, only="pace") == []


def test_pace_flags_a_plain_and_a_page_request_2_seconds_apart_on_one_key():
    scenario = sc(pace={A: 5.0})
    assert names(trace(plain(0), page(2), scenario=scenario), "pace") == ["pace"]
    assert check(trace(plain(0), page(6), plain(12), scenario=scenario), only="pace") == []


def test_pace_shares_one_key_across_a_job_systems_hosts():
    scenario = sc(group_of={A: "sys", B: "sys"}, pace={"sys": 5.0})
    assert names(trace(plain(0, A), plain(1, B), scenario=scenario), "pace") == ["pace"]


def test_order_flags_two_in_flight_on_a_calm_system():
    calm = sc(calm=frozenset({A}))
    assert names(trace(plain(0, dur=5), plain(2, dur=1), scenario=calm), "order") == ["order"]
    assert check(trace(plain(0, dur=1), plain(2, dur=1), scenario=calm), only="order") == []
    assert check(trace(plain(0, dur=5), plain(2, dur=1)), only="order") == []


def test_order_flags_a_challenger_handed_out_before_an_owner_ask():
    bad = trace(queue=(
        QueueEvent(1, "ask-1", "owner", "asked"),
        QueueEvent(2, "role-9", "challenger", "handed", 71.0),
        QueueEvent(3, "ask-1", "owner", "handed"),
    ))
    assert names(bad, "order") == ["order"]
    clean = trace(queue=(
        QueueEvent(1, "ask-1", "owner", "asked"),
        QueueEvent(2, "ask-1", "owner", "handed"),
        QueueEvent(3, "role-9", "challenger", "handed", 71.0),
    ))
    assert check(clean, only="order") == []


def test_kept_roles_flags_a_posting_read_with_no_role_and_no_reason():
    bad = trace(reads=(Read(1, "p1", kept=False),))
    assert names(bad, "kept_roles") == ["kept_roles"]
    clean = trace(reads=(Read(1, "p1", kept=True), Read(2, "p2", kept=False, reason="title screen")))
    assert check(clean, only="kept_roles") == []


def test_hand_over_flags_an_item_handed_over_one_more_time_than_the_pool_allows():
    n = rules.MAX_CLAIMS
    bad = trace(handovers=tuple(Handover(float(i), "item") for i in range(n + 1)))
    assert names(bad, "hand_over") == ["hand_over"]
    clean = trace(handovers=tuple(Handover(float(i), "item") for i in range(n)))
    assert check(clean, only="hand_over") == []


def test_write_turn_flags_a_turn_held_over_the_warning_limit():
    over = rules.HOLD_WARN_SECONDS + 0.5
    assert names(trace(turns=(Turn(1, "w1", over),)), "write_turn") == ["write_turn"]
    assert check(trace(turns=(Turn(1, "w1", rules.HOLD_WARN_SECONDS),)), only="write_turn") == []


@pytest.mark.parametrize("fault_of", ["app", "network"])
def test_whose_fault_flags_the_apps_own_fault_that_left_a_stop(fault_of):
    bad = trace(faults=(Fault(1, A, fault_of, left_stop=True),))
    assert names(bad, "whose_fault") == ["whose_fault"]
    clean = trace(faults=(Fault(1, A, "app", left_stop=False), Fault(1, B, "network", left_stop=False),
                          Fault(2, B, "site", left_stop=True)))
    assert check(clean, only="whose_fault") == []


def test_whose_fault_phase_two_flags_a_label_that_is_not_the_scenarios_fault():
    bad = trace(faults=(Fault(1, A, "site_gone", False, label="site_down"),))
    assert names(bad, "whose_fault") == ["whose_fault"]
    clean = trace(faults=(Fault(1, A, "site_gone", False, label="site_gone"), Fault(2, B, "app", False)))
    assert check(clean, only="whose_fault") == []


def test_whose_fault_phase_two_lets_only_a_refusal_or_a_rest_leave_a_stop():
    for whose in ("site_down", "site_gone", "site_changed", "unknown", "our_line", "our_busy", "our_code", "claude",
                  "owner"):
        assert names(trace(faults=(Fault(1, A, whose, True, label=whose),)), "whose_fault") == ["whose_fault"], whose
    for whose in ("site_refused", "site_limited"):
        assert check(trace(faults=(Fault(1, A, whose, True, label=whose),)), only="whose_fault") == []


def test_backup_flags_one_taken_before_a_lease_ended_or_a_request_finished_or_twice():
    early = trace(plain(0, dur=100), leases=(Lease("w1", 0, AT + 100),), backups=(Backup(AT + 50),))
    assert names(early, "backup_last") == ["backup_last", "backup_last"]
    open_lease = trace(leases=(Lease("w1", 0, None),), backups=(Backup(AT + 50),))
    assert names(open_lease, "backup_last") == ["backup_last"]
    twice = trace(backups=(Backup(10), Backup(20)))
    assert names(twice, "backup_last") == ["backup_last"]
    clean = trace(plain(0, dur=1), leases=(Lease("w1", 0, AT + 5),), backups=(Backup(AT + 50),))
    assert check(clean, only="backup_last") == []


def test_restart_flags_a_run_left_running_with_no_task():
    bad = trace(runs=(RunRecord("r1", "running", None),))
    assert names(bad, "restart") == ["restart"]
    clean = trace(runs=(RunRecord("r1", "running", "task-1"), RunRecord("r2", "done", None)))
    assert check(clean, only="restart") == []


def test_nothing_alive_flags_what_a_night_left_running():
    assert names(trace(alive=("page browser",)), "nothing_alive") == ["nothing_alive"]
    assert check(trace(), only="nothing_alive") == []


def test_an_empty_trace_is_clean_and_every_invariant_is_registered():
    assert check(trace()) == []
    assert_clean(trace(plain(0), plain(10)))
    from tests.night import _registry

    assert set(_registry()) >= {"grid", "ladder", "page_only", "pace", "order", "hand_over", "restart", "write_turn",
                                "whose_fault", "backup_last", "kept_roles", "nothing_alive"}


def test_assert_clean_prints_the_ledger_lines_around_the_breach():
    bad = trace(Row(59 * 60.0, A, "plain", "ok", "w1"), plain(0))
    with pytest.raises(AssertionError) as caught:
        assert_clean(bad)
    text = str(caught.value)
    assert "grid at t=3540.0" in text and "ledger around the first breach" in text and "plain a.example.test" in text


def test_a_violation_names_its_invariant_and_time():
    v = check(trace(Row(59 * 60.0, A, "plain", "ok", "w1")), only=["grid"])[0]
    assert isinstance(v, Violation) and v.invariant == "grid" and v.t == 59 * 60.0
