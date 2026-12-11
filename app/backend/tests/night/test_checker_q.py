"""The browser queue's night invariants (`_invariants_q.py`) on hand-written traces: for each, one trace that breaks it
and one clean trace, so the rules are reviewable with no harness (docs/testing.md: a new invariant is shown failing on a
bad trace before it is trusted). Made-up hosts only; times are seconds from a Monday 00:00, and the grid ticks 1 to 6 AM
every day."""

from tests.night import Scenario, Trace, check
from tests.night._ledger import REFUSAL, Claim, Row, Settle, Start, Take, TryRise

H = 3600.0
NIGHT = frozenset(range(1, 7))
GRID = {d: NIGHT for d in range(7)}
HOST = "jobs.alpha.example.com"
AT = 2 * H


def sc(**more) -> Scenario:
    return Scenario(grid=GRID, **more)


def names(t: Trace, only: str) -> list[str]:
    return [v.invariant for v in check(t, only=only)]


def test_a_night_that_played_no_queue_breaks_none_of_the_queue_rules():
    assert check(Trace(sc()), only=["idle_session", "one_holder", "claims_end", "tries", "refused_host_waits",
                                    "no_work_outside_hours"]) == []


# --- no idle session ------------------------------------------------------------------------------------------------


def test_idle_session_flags_a_session_started_for_a_claim_that_was_handed_no_item():
    bad = Trace(sc(), starts=(Start(AT, "s1", "c1"), Start(AT, "s2", "c2")), takes=(Take(AT + 1, "s1", "x", "d"),),
                claims=(Claim(AT, "c1", "taken"), Claim(AT, "c2", "taken")))
    assert names(bad, "idle_session") == ["idle_session"]


def test_idle_session_passes_sessions_that_took_an_item_and_a_start_that_never_reached_its_runner():
    clean = Trace(sc(), starts=(Start(AT, "s1", "c1"), Start(AT, "s2", "c2")), takes=(Take(AT + 1, "s1", "x", "d"),),
                  claims=(Claim(AT, "c1", "taken"), Claim(AT, "c2", "released")))
    assert check(clean, only="idle_session") == []


# --- one holder -----------------------------------------------------------------------------------------------------


def test_one_holder_flags_an_item_given_to_a_second_taker_while_the_first_still_holds_it():
    bad = Trace(sc(), takes=(Take(AT, "s1", "x", "d"), Take(AT + 100, "code", "x", "d")),
                settles=(Settle(AT + 500, "s1", "x", "text"), Settle(AT + 120, "code", "x", "text")))
    assert names(bad, "one_holder") == ["one_holder"]


def test_one_holder_flags_an_item_given_again_to_the_same_taker_before_it_was_given_back():
    bad = Trace(sc(), takes=(Take(AT, "s1", "x", "d"), Take(AT + 100, "s1", "x", "d")))
    assert names(bad, "one_holder") == ["one_holder"]


def test_one_holder_passes_an_item_taken_back_by_the_app_and_given_on_and_one_tried_again_by_the_same_taker():
    takes = (Take(AT, "s1", "x", "d"), Take(AT + 700, "s2", "x", "d"), Take(AT + 2000, "s2", "x", "d"))
    clean = Trace(sc(), takes=takes,
                  settles=(Settle(AT + 700, "s1", "x", "no_result"), Settle(AT + 760, "s2", "x", "unreadable"),
                           Settle(AT + 2100, "s2", "x", "text")))
    assert check(clean, only="one_holder") == []


# --- claims -----------------------------------------------------------------------------------------------------------


def test_claims_end_flags_a_claim_that_lapsed_untaken_and_ungiven_back():
    bad = Trace(sc(), claims=(Claim(AT, "c1", "taken"), Claim(AT + 60, "c2", "lapsed")))
    assert names(bad, "claims_end") == ["claims_end"]


def test_claims_end_passes_claims_taken_or_given_back():
    clean = Trace(sc(), claims=(Claim(AT, "c1", "taken"), Claim(AT + 60, "c2", "released")))
    assert check(clean, only="claims_end") == []


# --- tries ------------------------------------------------------------------------------------------------------------


def test_tries_flags_a_try_used_by_a_block_a_pass_on_or_a_lease_that_ran_out_and_two_at_once():
    bad = Trace(sc(), rises=(TryRise(AT, "x", 0, 1, "blocked"), TryRise(AT, "y", 0, 1, "no_result"),
                             TryRise(AT, "z", 0, 2, "unreadable")))
    assert names(bad, "tries") == ["tries", "tries", "tries"]


def test_tries_passes_a_try_used_by_a_page_that_could_not_be_read():
    clean = Trace(sc(), rises=(TryRise(AT, "x", 0, 1, "unreadable"), TryRise(AT, "y", 1, 2, "not_found"),
                               TryRise(AT, "z", 0, 1, "failed")))
    assert check(clean, only="tries") == []


# --- a refused host waits its pause and is read again ---------------------------------------------------------------


def test_refused_host_waits_flags_a_host_never_read_again_after_its_pause_ended():
    bad = Trace(sc(days=3), rows=(Row(AT, HOST, "page", REFUSAL, "page:0"),))
    assert names(bad, "refused_host_waits") == ["refused_host_waits"]


def test_refused_host_waits_passes_a_host_read_again_after_its_pause_and_one_stopped_for_good():
    again = Trace(sc(days=3), rows=(Row(AT, HOST, "page", REFUSAL, "page:0"),
                                    Row(AT + 24 * H + 60, HOST, "page", "ok", "page:1")))
    stopped = Trace(sc(days=3), rows=(Row(AT, HOST, "page", REFUSAL, "page:0"),
                                      Row(AT + 24 * H + 60, HOST, "page", REFUSAL, "page:1")))
    assert check(again, only="refused_host_waits") == [] and check(stopped, only="refused_host_waits") == []


# --- the hours --------------------------------------------------------------------------------------------------------


def test_no_work_outside_hours_flags_an_item_given_in_an_hour_the_grid_does_not_tick():
    bad = Trace(sc(), takes=(Take(0.5 * H, "s1", "x", "d"),))
    assert names(bad, "no_work_outside_hours") == ["no_work_outside_hours"]


def test_no_work_outside_hours_passes_an_item_given_in_a_ticked_hour():
    assert check(Trace(sc(), takes=(Take(AT, "s1", "x", "d"),)), only="no_work_outside_hours") == []
