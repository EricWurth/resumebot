"""The scenario lane A's invariants on hand-written traces: for each one a trace that breaks it and one that does not,
so the rules are reviewable with no harness. Made-up hosts only; times are seconds from a Monday 00:00 and the grid
ticks 1 to 6 AM every day, as in `test_checker.py`."""

from tests.night import Trace, check
from tests.night._ledger import Backup, Lease, Read, Row
from tests.night._rules_a import DAY, HOUR, NightA

NIGHT = frozenset(range(1, 7))
GRID = {d: NIGHT for d in range(7)}
A, B, C = "a.example.test", "b.example.test", "c.example.test"
AT = 2 * HOUR  # 02:00 on the first day


def sc(days: int = 4, **more) -> NightA:
    return NightA(grid=GRID, group_of={A: "jobs", B: "jobs"}, days=days, **more)


def row(t, scope=A, status="ok", actor="read", **more) -> Row:
    return Row(AT + t, scope, "plain", status, actor, **more)


def trace(*rows: Row, scenario: NightA | None = None, **records) -> Trace:
    return Trace(scenario or sc(), rows=rows, **records)


def names(t: Trace, only: str) -> list[str]:
    return [v.invariant for v in check(t, only=only)]


# --- rest_system -------------------------------------------------------------------------------------------------


def test_rest_system_flags_a_request_to_the_other_host_of_the_system_10_hours_after_the_rest():
    bad = trace(row(0, A, "rest"), row(10 * HOUR, B), row(DAY + 1, A))
    assert names(bad, "rest_system") == ["rest_system"]


def test_rest_system_flags_a_system_never_read_again_after_its_rest():
    bad = trace(row(0, A, "rest"), row(3 * DAY + 10, C))
    assert names(bad, "rest_system") == ["rest_system"]


def test_rest_system_passes_a_rest_of_a_day_then_a_read_of_the_system_again():
    clean = trace(row(0, A, "rest"), row(DAY + 1, B), row(DAY + 2, A))  # 02:00 + 24 h is a ticked instant
    assert check(clean, only="rest_system") == []
    other = trace(row(0, A, "rest"), row(10 * HOUR, C), scenario=sc(days=2))
    assert check(other, only="rest_system") == [], "a host of another system"


def test_rest_system_does_not_ask_a_night_too_short_for_the_read_after_it_for_that_read():
    short = trace(row(0, A, "rest"), scenario=sc(days=2))
    assert check(short, only="rest_system") == []


# --- resumes -----------------------------------------------------------------------------------------------------


def test_resumes_flags_a_board_paused_by_a_first_refusal_and_never_read_again():
    bad = trace(row(0, A, "refusal"))
    assert names(bad, "resumes") == ["resumes"]


def test_resumes_passes_a_stop_for_good_a_good_read_after_the_pause_and_a_night_too_short():
    stopped = trace(row(0, A, "refusal"), row(DAY, A, "refusal"))
    assert check(stopped, only="resumes") == []
    resumed = trace(row(0, A, "refusal"), row(DAY + 1, A))
    assert check(resumed, only="resumes") == []
    assert check(trace(row(0, A, "refusal"), scenario=sc(days=2)), only="resumes") == []


def test_resumes_counts_a_first_refusal_after_a_good_read_as_a_first_one_again():
    forgotten = trace(row(0, A, "refusal"), row(DAY + 1, A), row(DAY + 2, A, "refusal"))
    assert names(forgotten, "resumes") == ["resumes"], "paused again at the second refusal, and not read after it"
    assert check(trace(*forgotten.rows, row(2 * DAY + 3, A)), only="resumes") == []


# --- resumes_in_block --------------------------------------------------------------------------------------------


def test_resumes_in_block_flags_a_board_whose_pause_ends_inside_a_block_and_is_read_a_day_late():
    # Refused at 02:00; the pause ends at 02:00 the next day, in the 01:00 to 07:00 block, and the read is a day on.
    bad = trace(row(0, A, "refusal"), row(2 * DAY, A), scenario=sc(days=4))
    assert names(bad, "resumes_in_block") == ["resumes_in_block"]


def test_resumes_in_block_passes_a_read_after_the_pause_in_the_same_block_and_a_block_with_no_time_left():
    clean = trace(row(0, A, "refusal"), row(DAY + 8, A))
    assert check(clean, only="resumes_in_block") == []
    late = trace(row(4 * HOUR + 1800, A, "refusal"), row(2 * DAY, A), scenario=sc(days=4))
    assert check(late, only="resumes_in_block") == [], "the pause ends at 06:30 with half an hour left"
    short = trace(row(0, A, "refusal"), scenario=sc(days=1))
    assert check(short, only="resumes_in_block") == [], "a night too short to see the block"


# --- counts_nothing ----------------------------------------------------------------------------------------------


def test_counts_nothing_flags_a_board_not_read_on_the_day_after_a_bare_403_on_a_posting():
    bad = trace(row(0, A, "posting_403"), row(10, A))
    assert names(bad, "counts_nothing") == ["counts_nothing"]


def test_counts_nothing_passes_a_board_read_on_the_next_day_and_ignores_a_scope_that_was_refused():
    clean = trace(row(0, A, "posting_403"), row(DAY + 5, A), row(0, B, "robots_unreadable"), row(DAY + 5, B))
    assert check(clean, only="counts_nothing") == []
    refused = trace(row(0, A, "posting_403"), row(10, A, "refusal"))
    assert check(refused, only="counts_nothing") == []


def test_counts_nothing_flags_an_unreadable_robots_that_left_the_host_unread_the_next_day():
    assert names(trace(row(0, A, "robots_unreadable"), row(5, A)), "counts_nothing") == ["counts_nothing"]


# --- roles_read --------------------------------------------------------------------------------------------------


def one_board(**more):
    from tests.night import Board

    return sc(boards=(Board(A, "Alpha", "jobs", ("Director of Programs", "Director of Data")),), **more)


def test_roles_read_flags_a_role_a_clean_system_never_read():
    bad = trace(row(0), scenario=one_board(), reads=(Read(5.0, "a-1", True),))
    assert names(bad, "roles_read") == ["roles_read"]


def test_roles_read_passes_when_every_role_is_read_and_ignores_a_system_that_met_trouble():
    both = trace(row(0), scenario=one_board(), reads=(Read(5.0, "a-1", True), Read(9.0, "a-2", True)))
    assert check(both, only="roles_read") == []
    troubled = trace(row(0), row(5, A, "refusal"), scenario=one_board())
    assert check(troubled, only="roles_read") == []


# --- backup_at_end and backup_last -------------------------------------------------------------------------------


def day_one(**more) -> NightA:
    return sc(days=1, **more)


def test_backup_at_end_flags_a_day_with_no_backup_at_the_end_of_its_last_block_and_one_made_at_noon():
    first = row(0)
    assert names(trace(first, scenario=day_one()), "backup_at_end") == ["backup_at_end"]
    noon = trace(first, scenario=day_one(), backups=(Backup(7 * HOUR), Backup(12 * HOUR)))
    assert names(noon, "backup_at_end") == ["backup_at_end"]


def test_backup_at_end_passes_one_backup_at_the_last_block_end_even_when_that_is_midnight():
    clean = trace(row(0), scenario=day_one(), backups=(Backup(7 * HOUR),))
    assert check(clean, only="backup_at_end") == []
    late = NightA(grid={d: frozenset({22, 23}) for d in range(7)}, days=2)
    midnight = Trace(late, rows=(Row(22 * HOUR + 5, A, "plain", "ok", "read"),), backups=(Backup(DAY),))
    assert check(midnight, only="backup_at_end") == []
    early = Trace(late, rows=midnight.rows, backups=(Backup(23 * HOUR),))
    assert names(early, "backup_at_end") == ["backup_at_end", "backup_at_end"]


def test_backup_last_over_several_days_flags_a_backup_in_a_request_or_a_lease_and_not_later_days_requests():
    scene = sc(days=2)
    inside = trace(row(0, dur=7 * HOUR), scenario=scene, backups=(Backup(AT + HOUR),))
    assert names(inside, "backup_last") == ["backup_last"]
    leased = trace(row(0), scenario=scene, backups=(Backup(7 * HOUR),), leases=(Lease("w1", HOUR, None),))
    assert names(leased, "backup_last") == ["backup_last"]
    later = trace(row(0), row(DAY + 5), scenario=scene, backups=(Backup(7 * HOUR),))
    assert check(later, only="backup_last") == [], "a later day's request is not the first backup's business"


# --- pause_holds and owner_runs ----------------------------------------------------------------------------------


def test_pause_holds_flags_a_scheduled_request_begun_in_a_pause_and_not_the_owners():
    scene = sc(pauses=((AT, AT + HOUR),))
    assert names(trace(row(60), scenario=scene), "pause_holds") == ["pause_holds"]
    assert check(trace(row(60, actor="owner:run"), row(2 * HOUR), scenario=scene), only="pause_holds") == []


def test_owner_runs_flags_an_ask_that_left_no_request_of_his_and_passes_one_that_did():
    scene = sc(owner_runs=(12 * HOUR,))
    assert names(trace(row(0), scenario=scene), "owner_runs") == ["owner_runs"]
    assert check(trace(Row(12 * HOUR + 3, A, "plain", "ok", "owner:run"), scenario=scene), only="owner_runs") == []
