"""The night rule of 2026-12-08 on hand-written traces (`_invariants_texts.py`): for the rule, one trace that breaks it
(written first) and clean ones, so it is reviewable with no harness. Made-up hosts only; times are seconds from a Monday
00:00, and the grid ticks 1 to 6 AM every day."""

from tests.night import Scenario, Trace, check
from tests.night._ledger import Row

H = 3600.0
NIGHT = frozenset(range(1, 7))
GRID = {d: NIGHT for d in range(7)}
A, B, SYS = "a.example.test", "b.example.test", "jobs"
AT = 2 * H
ONLY = "texts_before_boards"


def sc() -> Scenario:
    return Scenario(grid=GRID, group_of={A: SYS, B: SYS})


def listing(t: float, host: str, status: str = "ok") -> Row:
    return Row(t, host, "plain", status, f"read:{host}", "/jobs", 0.3)


def owed(t: float, host: str, n: int = 1, status: str = "ok") -> Row:
    return Row(t, host, "plain", status, f"read:{host}", f"/jobs/owed-{n}", 0.3)


def names(t: Trace) -> list[str]:
    return [v.invariant for v in check(t, only=ONLY)]


def test_texts_before_boards_flags_a_new_board_that_began_while_an_owed_text_of_its_job_system_was_read_later():
    bad = Trace(sc(), rows=(owed(AT, A, 1), listing(AT + 60, B), owed(AT + 120, A, 2)))
    assert names(bad) == [ONLY]


def test_texts_before_boards_passes_a_board_handed_the_lease_after_the_yield_bound_with_texts_still_owed():
    """3.0.0: the yield is bounded (`groups.YIELD_SECONDS`): a board that begins after the bound while more owed texts
    wait is the lease handed back at a posting boundary."""
    clean = Trace(sc(), rows=(owed(AT, A, 1), owed(AT + 130, A, 2), listing(AT + 140, B), owed(AT + 400, A, 3)))
    assert check(clean, only=ONLY) == []


def test_texts_before_boards_passes_every_owed_text_read_before_the_next_board_begins():
    clean = Trace(sc(), rows=(owed(AT, A, 1), owed(AT + 20, A, 2), listing(AT + 60, B), listing(AT + 90, A)))
    assert check(clean, only=ONLY) == []


def test_texts_before_boards_passes_a_board_in_flight_whose_listing_began_before_any_text_could_run():
    """A board's first request that came before the group's first owed text, and ended with nothing owed after: no
    owed text is read after a board began."""
    clean = Trace(sc(), rows=(listing(AT, A), listing(AT + 5, A), listing(AT + 60, B)))
    assert check(clean, only=ONLY) == []


def test_texts_before_boards_passes_texts_that_come_after_a_refusal_of_the_job_system():
    """A refusal or a rest holds the group: its owed texts could not run, so its boards go on and the texts that come
    later (the step after the boards) are no breach."""
    for answer in ("refusal", "rest"):
        clean = Trace(sc(), rows=(owed(AT, A, 1, answer), listing(AT + 60, B), owed(AT + 4000, A, 2)))
        assert check(clean, only=ONLY) == []


def test_texts_before_boards_counts_only_the_owed_postings_not_the_texts_of_postings_listed_tonight():
    """The step after the boards reads the text of a posting tonight's list brought (its page is `/jobs/<n>`): that is
    not an owed text, and it comes after the boards by design."""
    tonight = Row(AT + 4000, A, "plain", "ok", f"read:{A}", "/jobs/1", 0.3)
    clean = Trace(sc(), rows=(listing(AT, A), listing(AT + 60, B), tonight))
    assert check(clean, only=ONLY) == []


def test_texts_before_boards_keeps_each_job_system_apart():
    other = Scenario(grid=GRID, group_of={A: SYS, B: "other"})
    clean = Trace(other, rows=(owed(AT, A, 1), listing(AT + 60, B), owed(AT + 120, A, 2)))
    assert check(clean, only=ONLY) == [], "B is another job system's board: A's owed texts do not hold it"
