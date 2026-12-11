"""A night with owed texts and boards in one job system (the owner, 2026-12-08: "yes, A and B"; docs/PRD.md 28.5k): the
postings the code gates let through that have no text are read before the job system's next new board begins, and
no board is begun while one of them could run now (`_invariants_texts.py`). Played through the harness (`run`): the
app's own engine, schedule, fetcher and BPMN, on the virtual clock, over made-up hosts. The control plays the same
night with the texts' worker taken away, to show the rule can fail on a night like this one."""

import contextlib
import functools

import pytest

from app.jobsearch.fetch import groups
from app.jobsearch.postings import list_text
from tests.night import Board, Scenario, assert_clean, check, run
from tests.night._seeds import SEEDS
from tests.support import made_once_for_the_run

NIGHT = frozenset(range(1, 7))
GRID = {d: NIGHT for d in range(7)}
SYSTEM = "jobs"
A, B = "a.example.test", "b.example.test"
OWED = "/jobs/owed-"


def night(seed: int) -> Scenario:
    """Two employers' boards on one job system, each already holding three postings the code gates let through that have
    no text."""
    return Scenario(
        grid=GRID, group_of={A: SYSTEM, B: SYSTEM}, seed=seed,
        boards=(Board(A, "Alpha Works", SYSTEM, ("Director of Programs",), owed=3),
                Board(B, "Bravo Works", SYSTEM, ("Director of Operations",), owed=3)))


def run_with_a_list_that_carries_no_texts(scenario: Scenario):
    """The made-up job system's list carries no texts (a job system whose list does waits for its board instead,
    `list_text`, docs/PRD.md 28.8a), so its owed texts are the one-by-one read this night is about."""
    with contextlib.ExitStack() as stack:
        before = list_text.carries
        list_text.carries = lambda system: False
        stack.callback(setattr, list_text, "carries", before)
        return run(scenario)


@functools.cache
def played(seed: int):
    return made_once_for_the_run(f"texts-{seed}", lambda: run_with_a_list_that_carries_no_texts(night(seed)))


def _owed_reads(trace):
    return [r for r in trace.rows if r.via == "plain" and (r.board or "").startswith(OWED)]


@pytest.mark.parametrize("seed", SEEDS)
def test_s12_owed_texts_are_read_before_the_job_systems_next_board_begins_until_the_yield_bound(seed):
    trace = played(seed)
    owed = _owed_reads(trace)
    lists = [r for r in trace.rows if r.via == "plain" and r.board == "/jobs"]
    lines = [r.line() for r in trace.rows if r.via == "plain"]
    assert len(owed) == 6 and {r.scope for r in lists} == {A, B}, chr(10).join(lines)
    first_board = min(r.t for r in lists)
    assert min(r.t for r in owed) < first_board, "an owed text came before the first board began"
    assert first_board - min(r.t for r in owed) >= groups.YIELD_SECONDS, "the board stood back for the yield bound"
    assert check(trace, only="texts_before_boards") == []
    assert_clean(trace)


def test_s12_with_the_texts_worker_taken_away_the_boards_come_first_and_the_rule_breaks(monkeypatch):
    """The control: the step after the boards reads the owed texts last, as it did, and the rule says so."""
    import contextlib

    from app.jobsearch.postings import texts_first

    @contextlib.asynccontextmanager
    async def nothing(owner, details_per_night, fetch):
        yield None

    monkeypatch.setattr(texts_first, "alongside", nothing)
    trace = run_with_a_list_that_carries_no_texts(night(1))
    owed = _owed_reads(trace)
    assert owed, "the step after the boards read them"
    found = check(trace, only="texts_before_boards")
    assert found and found[0].invariant == "texts_before_boards"


def test_s12_a_job_system_whose_list_carries_the_texts_has_its_boards_read_before_any_text_one_by_one():
    """The owed texts of a job system whose list carries them wait for the board's read (`list_text`, PRD 28.8a): no
    one-by-one read of one begins before the first board's list has been read."""
    trace = run(night(1))
    lists = [r for r in trace.rows if r.via == "plain" and r.board == "/jobs"]
    owed = _owed_reads(trace)
    assert lists and owed, "the boards were read, and the texts their lists left out were read one by one after them"
    assert all(r.t > min(x.t for x in lists) for r in owed), "no owed text was read before the first board"


@contextlib.contextmanager
def _gates_let_through_what_a_board_stores():
    """In the app the work queue's filter (`POSTING_SIFT`) judges a stored posting soon after it is stored, and one the
    code gates let through is owed its text from then; the night harness runs no queue, so this stands in for it: every
    posting a board read stores is marked as passed."""
    from datetime import UTC, datetime

    from sqlalchemy import event

    from app.jobsearch.models import JobPosting

    def passed(_mapper, _connection, posting):
        posting.filtered_at = posting.filtered_at or datetime.now(UTC)

    event.listen(JobPosting, "before_insert", passed)
    try:
        yield
    finally:
        event.remove(JobPosting, "before_insert", passed)


def _played_once(name, scenario):
    """The night played once for the run, with what the texts' workers said they came to (`texts.first`'s fields)."""
    from app.jobsearch.postings import board_log

    def make():
        said = []
        real = board_log.texts_first

        def record(**fields):
            said.append(fields)
            return real(**fields)

        board_log.texts_first = record
        try:
            with _gates_let_through_what_a_board_stores():
                return run_with_a_list_that_carries_no_texts(scenario), said
        finally:
            board_log.texts_first = real

    return made_once_for_the_run(name, make)


def test_s12_a_text_that_arrives_mid_night_with_a_board_read_is_read_beside_the_boards():
    """Nothing is owed when the block begins; the board's read stores a posting the gates let through with no text (its
    list carries none). The texts' worker of its job system looks again (`texts_first.LOOK_AGAIN`) and reads it inside
    the block, beside the boards (other boards of another job system keep them going for hours), not in the step after
    them, which begins past the deadline (PRD 28.5k; found
    2026-12-09: texts.first owed=38 all no_text, texts.end owed=209 filled=0). Before the fix no worker was made for a
    job system with nothing owed at the block's start, so `texts.first` was never said."""
    others = tuple(f"{n}.example.test" for n in "cdef")
    trace, said = _played_once("texts-mid-night", Scenario(
        grid=GRID, group_of={A: SYSTEM, **{h: "other" for h in others}}, seed=1,
        boards=(Board(A, "Alpha Works", SYSTEM, ("Director of Programs",)),
                *(Board(h, f"Works {h[0]}", "other", ("Director of Operations",)) for h in others))))
    lines = chr(10).join(r.line() for r in trace.rows if r.via == "plain")
    assert said, "the texts' workers were never made" + chr(10) + lines
    assert sum(f["filled"] for f in said) >= 1, f"{said}" + chr(10) + lines


def test_s12_a_board_behind_a_long_slice_is_handed_the_lease_at_the_next_posting_after_the_yield_bound():
    """A slice of 20 owed texts, each waiting out the job system's pace (hours apart on this night), held the lease for
    the whole slice while the board's turn waited. The slice hands the lease back at a posting boundary once it has held
    it longer than `groups.YIELD_SECONDS` (the Kanban rule's bounded yield), so the board begins after a posting or two,
    not after all twenty (found 2026-12-09: a slice of 20 held a lease 2.3 h while 7 boards waited about 4 h)."""
    trace, _ = _played_once("texts-long-slice", Scenario(
        grid=GRID, group_of={A: SYSTEM}, seed=1,
        boards=(Board(A, "Alpha Works", SYSTEM, ("Director of Programs",), owed=20),)))
    plain = [r for r in trace.rows if r.via == "plain"]
    owed = [r for r in plain if (r.board or "").startswith(OWED)]
    lists = [r for r in plain if r.board == "/jobs"]
    lines = chr(10).join(r.line() for r in plain)
    assert owed and lists, lines
    first_board = min(r.t for r in lists)
    assert len([r for r in owed if r.t < first_board]) <= 3, lines
