"""The stored copies of a posting that a newer copy replaced are cleared seven days after it did
(`housekeeping.clear_old_copies`, docs/PRD.md 47.9): a raw row with a newer row of its kind and reader, and a cleansed
copy with a newer copy, each with what keeps it. No posting, role, pointer or rank is touched. Everything is made up."""

import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import inspect, select, text

from app import db
from app.jobsearch.models import CleansedPosting, JobPosting, Opportunity, RawPosting, RoleRank
from app.jobsearch.postings import raw_copies
from app.jobsearch.work import housekeeping
from app.jobsearch.work.queue import handlers, service, topics
from tests.employer_builders import make_employer, make_posting, make_role
from tests.support import EXAMPLE_SYSTEM, OWNER

NOW = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
BOARD = f"adapter:{EXAMPLE_SYSTEM}"
RANKS_BY_COPY = "ix_js_role_ranks_cleansed_id"


def _ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


async def _posting(session, ext: str = "1", role: bool = True) -> JobPosting:
    """A posting of an employer of its own, with a role unless the test says not."""
    employer = await make_employer(session, f"Northwind Labs {ext}")
    made = make_role(employer, f"Lead {ext}") if role else None
    if made is not None:
        session.add(made)
        await session.flush()
    posting = make_posting(employer, ext, opportunity_id=made.id if made is not None else None)
    session.add(posting)
    await session.flush()
    return posting


async def _row(session, posting: JobPosting, days: float, kind: str = "item", reader: str = BOARD,
               url: str | None = None, names: bool = True) -> RawPosting:
    """A raw row of the posting fetched so many days before NOW, written after the rows made before it."""
    row = RawPosting(owner=OWNER, source_id=posting.employer_id, posting_id=posting.id if names else None,
                     reader=reader, kind=kind, ext_id=posting.ext_id, url=url, fetched_at=_ago(days), body=b"x",
                     body_sha256=uuid.uuid4().hex + uuid.uuid4().hex, body_bytes=1)
    session.add(row)
    await session.flush()
    return row


async def _copy(session, row: RawPosting, days: float, version: int = 1) -> uuid.UUID:
    """A cleansed copy of the raw row, cleaned so many days before NOW."""
    copy = CleansedPosting(owner=OWNER, raw_id=row.id, cleaner_version=version, text_clean="Lead the programs team.",
                           cleaned_at=_ago(days))
    session.add(copy)
    await session.flush()
    return copy.id


async def _read(session, posting: JobPosting, days: float, **row) -> tuple[uuid.UUID, uuid.UUID]:
    """The posting read so many days before NOW: a raw row and its cleansed copy, which the posting now names.
    Returns (the row's id, the copy's id)."""
    made = await _row(session, posting, days, **row)
    posting.current_cleansed_id = await _copy(session, made, days)
    await session.flush()
    return made.id, posting.current_cleansed_id


async def _rank(session, posting: JobPosting, copy: uuid.UUID) -> None:
    session.add(RoleRank(owner=OWNER, role_id=posting.opportunity_id, cleansed_id=copy, profile_version=1, fit=50))
    await session.flush()


async def _left() -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    """(the raw rows, the cleansed copies) the database holds now, by id."""
    async with db.session_factory()() as session:
        rows = set((await session.scalars(select(RawPosting.id))).all())
        copies = set((await session.scalars(select(CleansedPosting.id))).all())
    return rows, copies


async def _rows_after_a_pass() -> tuple[int, set[uuid.UUID]]:
    """Run a pass: (how many raw rows it cleared, the raw rows left). For the tests of what keeps a raw row, whose
    cleansed copies the pass judges apart (the tests further down)."""
    rows, _ = await housekeeping.clear_old_copies(NOW)
    return rows, (await _left())[0]


# --- raw rows -------------------------------------------------------------------------------------------------------


async def test_a_raw_row_replaced_over_seven_days_ago_is_cleared_with_its_cleansed_copy(js):
    async with db.session_factory()() as session:
        posting = await _posting(session)
        old_row, old_copy = await _read(session, posting, 20)
        new_row, new_copy = await _read(session, posting, 8)
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (1, 1)
    assert await _left() == ({new_row}, {new_copy})
    assert old_row != new_row and old_copy != new_copy


async def test_a_raw_row_replaced_under_seven_days_ago_is_kept(js):
    async with db.session_factory()() as session:
        posting = await _posting(session)
        old_row, old_copy = await _read(session, posting, 20)
        new_row, new_copy = await _read(session, posting, 6)
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (0, 0)
    assert await _left() == ({old_row, new_row}, {old_copy, new_copy})


async def test_the_newest_row_of_each_kind_and_reader_is_kept(js):
    link = "https://jobs.example.test/1"
    async with db.session_factory()() as session:
        posting = await _posting(session)
        await _read(session, posting, 40)
        await _read(session, posting, 38, kind="detail", url=link)
        item, _ = await _read(session, posting, 30)
        detail, _ = await _read(session, posting, 28, kind="detail", url=link)
        await session.commit()
    assert await _rows_after_a_pass() == (2, {item, detail})


async def test_a_row_that_only_another_reader_replaced_is_kept(js):
    async with db.session_factory()() as session:
        posting = await _posting(session)
        first, _ = await _read(session, posting, 20, reader="recipe:careers")
        second, _ = await _read(session, posting, 10, reader=BOARD)
        await session.commit()
    assert await _rows_after_a_pass() == (0, {first, second})


async def test_a_boardone_page_row_is_kept(js):
    async with db.session_factory()() as session:
        posting = await _posting(session)
        first, _ = await _read(session, posting, 20, kind="detail", reader=raw_copies.board_page())
        second, _ = await _read(session, posting, 10, kind="detail", reader=raw_copies.board_page())
        await session.commit()
    assert await _rows_after_a_pass() == (0, {first, second})


async def test_the_detail_rows_fetched_with_the_newest_one_are_kept(js):
    """One answer may be several rows, written at one fetch time: they are read together and stay together."""
    async with db.session_factory()() as session:
        posting = await _posting(session)
        first, _ = await _read(session, posting, 10, kind="detail")
        second, _ = await _read(session, posting, 10, kind="detail")
        await session.commit()
    assert await _rows_after_a_pass() == (0, {first, second})


async def test_a_detail_row_is_replaced_only_by_a_newer_row_of_its_own_link(js):
    """An answer of two replies of which one changed: the other reply's row is still the newest of its link, which a
    re-parse replays (`reparse.parsed`), though a newer detail row of the same reader exists."""
    one, two = "https://jobs.example.test/1", "https://jobs.example.test/1/pay"
    async with db.session_factory()() as session:
        posting = await _posting(session)
        await _read(session, posting, 30, kind="detail", url=one)
        other, _ = await _read(session, posting, 30, kind="detail", url=two)
        newest, _ = await _read(session, posting, 20, kind="detail", url=one)
        await session.commit()
    assert await _rows_after_a_pass() == (1, {other, newest})


async def test_a_row_whose_copy_a_rank_names_is_kept(js):
    async with db.session_factory()() as session:
        posting = await _posting(session)
        old_row, old_copy = await _read(session, posting, 20)
        await _rank(session, posting, old_copy)
        new_row, new_copy = await _read(session, posting, 8)
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (0, 0)
    assert await _left() == ({old_row, new_row}, {old_copy, new_copy})


async def test_a_row_whose_copy_is_its_postings_current_copy_is_kept(js):
    async with db.session_factory()() as session:
        posting = await _posting(session, role=False)
        old_row, old_copy = await _read(session, posting, 20)
        new_row, new_copy = await _read(session, posting, 8)
        posting.current_cleansed_id = old_copy  # the pointer did not follow the newer read
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (0, 0)
    assert await _left() == ({old_row, new_row}, {old_copy, new_copy})


async def test_a_row_whose_copy_is_another_postings_current_copy_is_kept(js):
    async with db.session_factory()() as session:
        posting, other = await _posting(session, "1"), await _posting(session, "2")
        old_row, old_copy = await _read(session, posting, 20)
        new_row, new_copy = await _read(session, posting, 8)
        other.current_cleansed_id = old_copy
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (0, 0)
    assert await _left() == ({old_row, new_row}, {old_copy, new_copy})


async def test_a_row_that_names_no_posting_is_left_alone(js):
    async with db.session_factory()() as session:
        posting = await _posting(session)
        old_row = await _row(session, posting, 20, names=False)
        old_copy = await _copy(session, old_row, 20)
        new_row = await _row(session, posting, 8, names=False)
        new_copy = await _copy(session, new_row, 8)
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (0, 0)
    assert await _left() == ({old_row.id, new_row.id}, {old_copy, new_copy})


# --- cleansed copies ------------------------------------------------------------------------------------------------


async def _two_kinds(session, newer_days: float = 8) -> tuple[JobPosting, uuid.UUID, uuid.UUID, set[uuid.UUID]]:
    """A posting read as an item and then as a detail answer: both raw rows stay (each is the newest of its kind), and
    the item's cleansed copy is the one the detail's replaced. Returns (the posting, the replaced copy, the current
    one, the two raw rows)."""
    posting = await _posting(session)
    item, replaced = await _read(session, posting, 20)
    detail, current = await _read(session, posting, newer_days, kind="detail")
    return posting, replaced, current, {item, detail}


async def test_a_cleansed_copy_replaced_over_seven_days_ago_is_cleared_and_its_raw_row_kept(js):
    async with db.session_factory()() as session:
        _, _, current, rows = await _two_kinds(session)
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (0, 1)
    assert await _left() == (rows, {current})


async def test_a_cleansed_copy_replaced_under_seven_days_ago_is_kept(js):
    async with db.session_factory()() as session:
        _, replaced, current, rows = await _two_kinds(session, newer_days=6)
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (0, 0)
    assert await _left() == (rows, {replaced, current})


async def test_a_replaced_cleansed_copy_a_rank_names_is_kept(js):
    async with db.session_factory()() as session:
        posting, replaced, current, rows = await _two_kinds(session)
        await _rank(session, posting, replaced)
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (0, 0)
    assert await _left() == (rows, {replaced, current})


async def test_a_cleansed_copy_that_is_its_postings_current_copy_is_kept(js):
    async with db.session_factory()() as session:
        posting, replaced, current, rows = await _two_kinds(session)
        posting.current_cleansed_id = replaced  # the pointer did not follow the newer read
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (0, 0)
    assert await _left() == (rows, {replaced, current})


async def _re_cleaned(session, v2_days: float, v1_days: float = 20, ext: str = "1"):
    """A posting's newest row cleaned by two cleaners: (the posting, the row, the older copy, the newer one)."""
    posting = await _posting(session, ext)
    row = await _row(session, posting, v1_days)
    earlier = await _copy(session, row, v1_days, version=1)
    posting.current_cleansed_id = later = await _copy(session, row, v2_days, version=2)
    await session.flush()
    return posting, row, earlier, later


async def test_an_older_cleaners_copy_on_the_newest_row_is_cleared_once_the_newer_one_is_seven_days_old(js):
    """Was: both copies stayed on the posting's newest row, which left every re-cleaned row's old copy for ever (the
    residue of the 2026-11-22 audit; no reader takes anything but the highest or the current version)."""
    async with db.session_factory()() as session:
        _, row, _, later = await _re_cleaned(session, 8)
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (0, 1)
    assert await _left() == ({row.id}, {later})
    assert await housekeeping.clear_old_copies(NOW) == (0, 0)


async def test_an_older_cleaners_copy_on_the_newest_row_is_kept_while_the_newer_one_is_under_seven_days_old(js):
    async with db.session_factory()() as session:
        _, row, earlier, later = await _re_cleaned(session, 6)
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (0, 0)
    assert await _left() == ({row.id}, {earlier, later})


async def test_an_older_cleaners_copy_a_rank_names_is_kept_on_the_newest_row(js):
    async with db.session_factory()() as session:
        posting, row, earlier, later = await _re_cleaned(session, 8)
        await _rank(session, posting, earlier)
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (0, 0)
    assert await _left() == ({row.id}, {earlier, later})


async def test_a_pass_with_more_old_copies_than_its_cap_goes_on_at_the_next_and_keeps_a_ranks(js, monkeypatch):
    monkeypatch.setattr(housekeeping, "CLEAR_BATCH", 2)
    monkeypatch.setattr(housekeeping, "CLEAR_CAP", 3)
    async with db.session_factory()() as session:
        survivors: set[uuid.UUID] = set()
        for n in range(6):
            posting, _, earlier, later = await _re_cleaned(session, 8, ext=str(n))
            survivors.add(later)
            if n == 0:
                await _rank(session, posting, earlier)
                survivors.add(earlier)
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (0, 3)
    assert await housekeeping.clear_old_copies(NOW) == (0, 2)
    assert (await _left())[1] == survivors
    assert await housekeeping.clear_old_copies(NOW) == (0, 0)


# --- what a pass leaves alone, and how much it does ------------------------------------------------------------------


def _as_stored(row) -> dict:
    return {c.key: getattr(row, c.key) for c in inspect(type(row)).mapper.column_attrs}


async def _posting_and_role(posting_id: uuid.UUID) -> tuple[dict, dict]:
    async with db.session_factory()() as session:
        posting = await session.get_one(JobPosting, posting_id)
        return _as_stored(posting), _as_stored(await session.get_one(Opportunity, posting.opportunity_id))


async def test_a_pass_leaves_the_posting_its_role_and_its_pointer_as_they_were(js):
    async with db.session_factory()() as session:
        posting = await _posting(session)
        await _read(session, posting, 30)
        await _read(session, posting, 20)
        _, current = await _read(session, posting, 8, kind="detail")
        await session.commit()
        posting_id = posting.id
    before = await _posting_and_role(posting_id)
    assert await housekeeping.clear_old_copies(NOW) == (1, 2)
    assert await _posting_and_role(posting_id) == before
    assert before[0]["current_cleansed_id"] == current


async def test_a_pass_clears_no_more_than_its_cap_and_the_next_pass_goes_on(js, monkeypatch):
    monkeypatch.setattr(housekeeping, "CLEAR_BATCH", 2)
    monkeypatch.setattr(housekeeping, "CLEAR_CAP", 3)
    async with db.session_factory()() as session:
        kept: set[uuid.UUID] = set()
        for n in range(5):
            posting = await _posting(session, str(n))
            await _read(session, posting, 20)
            kept.add((await _read(session, posting, 8))[0])
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (3, 3)
    assert len((await _left())[0]) == 7
    assert await housekeeping.clear_old_copies(NOW) == (2, 2)
    assert (await _left())[0] == kept
    assert await housekeeping.clear_old_copies(NOW) == (0, 0)


async def test_a_pass_that_cleared_something_logs_one_line_with_the_two_counts(js, caplog):
    caplog.set_level(logging.INFO)
    async with db.session_factory()() as session:
        posting = await _posting(session)
        await _read(session, posting, 30)
        await _read(session, posting, 20)
        await _read(session, posting, 8, kind="detail")
        await session.commit()
    await housekeeping.clear_old_copies(NOW)
    assert [m for m in caplog.messages if "stored copies" in m] == [
        "housekeeping: cleared 1 raw rows and 2 cleansed copies of postings (stored copies a newer copy replaced over "
        "7 days ago)"]


async def test_a_pass_that_cleared_nothing_logs_nothing(js, caplog):
    caplog.set_level(logging.INFO)
    async with db.session_factory()() as session:
        await _read(session, await _posting(session), 8)
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (0, 0)
    assert not [m for m in caplog.messages if "stored copies" in m]


# --- the hour tick --------------------------------------------------------------------------------------------------


def _hour(now: datetime) -> handlers.Run:
    group = service.Group(owner=OWNER, topic=topics.TICK_HOUR, keys=("",), ids=(1,), causes=frozenset({"tick"}),
                          attempts=0, waiting_since=now)
    return handlers.Run(OWNER, group, now, handlers.Tally())


async def _no_parts(owner, parts):
    return None


async def test_the_hour_tick_clears_the_old_copies_by_its_own_clock(js, monkeypatch):
    monkeypatch.setattr(handlers, "_housekeeping", _no_parts)
    async with db.session_factory()() as session:
        posting = await _posting(session)
        await _read(session, posting, 20)
        new_row, new_copy = await _read(session, posting, 8)
        await session.commit()
    await handlers.tick_hour(_hour(_ago(2)))  # two days earlier the newer read was six days old
    assert len((await _left())[0]) == 2
    await handlers.tick_hour(_hour(NOW))
    assert await _left() == ({new_row}, {new_copy})


async def test_a_clean_up_that_fails_does_not_stop_the_hour_tick(js, monkeypatch, caplog):
    async def broken(now):
        raise RuntimeError("made up")

    monkeypatch.setattr(handlers, "_housekeeping", _no_parts)
    monkeypatch.setattr(housekeeping, "clear_old_copies", broken)
    done = await handlers.tick_hour(_hour(NOW))
    assert done.again == handlers.HOUR_EVERY
    assert [m for m in caplog.messages if "stored copies" in m] == [
        "work-queue: clearing the old stored copies of postings failed; the next hour tries again"]


# --- a pass that found nothing is not repeated the same day ----------------------------------------------------------


async def _scans(monkeypatch) -> list[str]:
    """Which searches a pass makes: the names of the queries `_found` is asked to run."""
    seen: list[str] = []
    found = housekeeping._found

    async def spy(statement):
        seen.append(str(statement)[:40])
        return await found(statement)

    monkeypatch.setattr(housekeeping, "_found", spy)
    return seen


async def test_a_pass_that_cleared_nothing_is_not_made_again_the_same_day(js, monkeypatch):
    async with db.session_factory()() as session:
        posting = await _posting(session)
        await _read(session, posting, 20)
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (0, 0)
    seen = await _scans(monkeypatch)
    assert await housekeeping.clear_old_copies(NOW + timedelta(hours=3)) == (0, 0)
    assert seen == []


async def test_the_next_day_looks_again_and_clears_what_has_come_due(js):
    async with db.session_factory()() as session:
        posting = await _posting(session)
        old_row, old_copy = await _read(session, posting, 20)
        new_row, new_copy = await _read(session, posting, 6.5)
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (0, 0)
    # due by the clock, but not looked at again the same day
    assert await housekeeping.clear_old_copies(NOW + timedelta(hours=3)) == (0, 0)
    assert await _left() == ({old_row, new_row}, {old_copy, new_copy})
    assert await housekeeping.clear_old_copies(NOW + timedelta(days=1)) == (1, 1)
    assert await _left() == ({new_row}, {new_copy})


async def test_a_pass_that_cleared_something_is_made_again_at_the_next_tick(js, monkeypatch):
    async with db.session_factory()() as session:
        posting = await _posting(session)
        await _read(session, posting, 20)
        await _read(session, posting, 8)
        await session.commit()
    assert await housekeeping.clear_old_copies(NOW) == (1, 1)
    seen = await _scans(monkeypatch)
    assert await housekeeping.clear_old_copies(NOW + timedelta(hours=1)) == (0, 0)
    assert seen  # a backlog is gone through over the day's passes; only a pass that found nothing rests


async def test_a_pass_that_failed_is_made_again_at_the_next_tick(js, monkeypatch):
    async with db.session_factory()() as session:
        posting = await _posting(session)
        await _read(session, posting, 20)
        await session.commit()
    found = housekeeping._found
    calls = []

    async def broken(statement):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("made up")
        return await found(statement)

    monkeypatch.setattr(housekeeping, "_found", broken)
    with pytest.raises(RuntimeError):
        await housekeeping.clear_old_copies(NOW)
    seen = await _scans(monkeypatch)
    await housekeeping.clear_old_copies(NOW + timedelta(hours=1))
    assert seen


# --- the ranks by their copy (migration 0159) -----------------------------------------------------------------------


async def test_deleting_a_cleansed_copy_finds_its_ranks_by_the_index(js):
    """A rank names its copy with a foreign key, so each deleted copy asks for the ranks that name it: by the index,
    not by a read of every rank."""
    async with db.session_factory()() as session:
        rows = (await session.execute(text(
            "EXPLAIN QUERY PLAN DELETE FROM js_cleansed_postings WHERE id = 'made-up'"))).all()
    plan = "\n".join(str(row[-1]) for row in rows)
    assert f"SEARCH js_role_ranks USING COVERING INDEX {RANKS_BY_COPY}" in plan, plan
