"""Migration 0196 drops `js_postings.text` (docs/PRD.md 58, wave 3 release B), behind a guard: a text with no
replacement in the two layers is converted first, or the migration stops and drops nothing. The file is made from the
models (which have no such column), the column is added back to make the shape of a database at 0195, and the
migration's own code runs on it. Texts are made up; no network."""

import importlib.util
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text

from app import db
from app.jobsearch.models import CleansedPosting, JobPosting, RawPosting
from app.jobsearch.postings import cleanse, hold, role_postings, whole
from app.jobsearch.postings import text as posting_text
from tests.support import EXAMPLE_SYSTEM, OWNER

_path = db.BACKEND_DIR / "migrations" / "versions" / "0196_drop_posting_text.py"
_spec = importlib.util.spec_from_file_location("migration_0196", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
SOURCE = uuid.UUID(int=77)
WHOLE_WORDS = " ".join(f"The role owns work item number {n} and reports on it weekly." for n in range(1, 30))
SHORT_WORDS = "Short note on the role."


def _run(conn) -> None:
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    with Operations.context(MigrationContext.configure(conn)):
        m.upgrade()


async def _at_0195(session) -> None:
    """The column a database at 0195 still has."""
    await session.execute(text("ALTER TABLE js_postings ADD COLUMN text TEXT"))


async def _posting(session, ext_id: str, column: str | None, **fields) -> JobPosting:
    posting = JobPosting(owner=OWNER, employer_id=SOURCE, ats=EXAMPLE_SYSTEM, ext_id=ext_id, match_key=ext_id,
                         company="Acme", title=f"Role {ext_id}", first_seen=NOW, last_seen=NOW, links=[], **fields)
    session.add(posting)
    await session.flush()
    if column is not None:
        await session.execute(text("UPDATE js_postings SET text = :t WHERE id = :id"),
                              {"t": column, "id": posting.id.hex})
    return posting


async def _column_names(conn) -> list[str]:
    return [r[1] for r in (await conn.execute(text("PRAGMA table_info(js_postings)"))).all()]


async def _upgrade(lite) -> None:
    async with lite.begin() as conn:
        await conn.run_sync(_run)


async def test_a_text_with_no_layers_is_entered_as_a_raw_row_and_a_whole_copy_before_the_column_goes(lite):
    async with db.session_factory()() as session:
        await _at_0195(session)
        posting = await _posting(session, "a", WHOLE_WORDS)
        await session.commit()
    await _upgrade(lite)
    async with db.session_factory()() as session:
        assert "text" not in await _column_names(await session.connection())
        row = await session.get(JobPosting, posting.id)
        raws = (await session.scalars(select(RawPosting).where(RawPosting.ext_id == "a"))).all()
        assert [(r.kind, r.text, r.no_raw, r.posting_id) for r in raws] == [("legacy", WHOLE_WORDS, True, posting.id)]
        copy = await session.get(CleansedPosting, row.current_cleansed_id)
        assert copy is not None and copy.raw_id == raws[0].id and copy.no_raw
        assert copy.text_clean.strip() and not copy.partial and len(copy.text_clean) >= 300
        assert await role_postings.copy_texts(session, [row]) == {posting.id: (copy.text_clean, True)}


async def test_a_posting_that_already_has_a_whole_copy_of_its_text_is_left_as_it_is(lite):
    async with db.session_factory()() as session:
        await _at_0195(session)
        posting = await _posting(session, "b", None)
        await hold.hold(session, posting, hold.plain("code:text"), put=hold.Put(WHOLE_WORDS, NOW), now=NOW)
        await session.execute(text("UPDATE js_postings SET text = :t WHERE id = :id"),
                              {"t": WHOLE_WORDS, "id": posting.id.hex})
        await session.commit()
        before = (await session.execute(text("SELECT seq FROM js_raw_postings ORDER BY seq"))).all()
        copy_before = posting.current_cleansed_id
    await _upgrade(lite)
    async with db.session_factory()() as session:
        assert (await session.execute(text("SELECT seq FROM js_raw_postings ORDER BY seq"))).all() == before
        row = await session.get(JobPosting, posting.id)
        assert row.current_cleansed_id == copy_before
        assert "text" not in await _column_names(await session.connection())


async def test_a_text_too_short_to_be_whole_is_entered_once_and_kept_whatever_the_cleaner_makes_of_it(lite):
    async with db.session_factory()() as session:
        await _at_0195(session)
        posting = await _posting(session, "c", SHORT_WORDS)
        await session.commit()
    await _upgrade(lite)
    async with db.session_factory()() as session:
        raw = (await session.scalars(select(RawPosting).where(RawPosting.ext_id == "c"))).one()
        assert raw.text == SHORT_WORDS and raw.kind == "legacy", "the text is not lost, short as it is"
        row = await session.get(JobPosting, posting.id)
        copy = await session.get(CleansedPosting, row.current_cleansed_id)
        assert copy is not None and copy.raw_id == raw.id


async def test_a_text_made_into_layers_already_is_not_made_again(lite):
    async with db.session_factory()() as session:
        await _at_0195(session)
        posting = await _posting(session, "d", SHORT_WORDS)
        await session.commit()
    async with lite.begin() as conn:
        await conn.run_sync(lambda c: m.keep_the_text(c))
        again = await conn.run_sync(lambda c: m.keep_the_text(c))
    assert again == (0, 0), "a second look finds the layers made from that very text"
    async with db.session_factory()() as session:
        assert len((await session.scalars(select(RawPosting).where(RawPosting.posting_id == posting.id))).all()) == 1


async def test_a_blank_text_and_no_text_need_no_layers(lite):
    async with db.session_factory()() as session:
        await _at_0195(session)
        await _posting(session, "e", "  \n\t ")
        await _posting(session, "f", None)
        await session.commit()
    await _upgrade(lite)
    async with db.session_factory()() as session:
        assert (await session.scalars(select(RawPosting))).all() == []
        assert "text" not in await _column_names(await session.connection())


async def test_a_text_that_cannot_be_converted_stops_the_migration_with_a_plain_message_and_drops_nothing(
        lite, monkeypatch):
    async with db.session_factory()() as session:
        await _at_0195(session)
        await _posting(session, "g", WHOLE_WORDS)
        await _posting(session, "h", SHORT_WORDS)
        await session.commit()

    def broken(parsed):
        raise ValueError("the cleaner cannot read this")

    monkeypatch.setattr(cleanse, "cleanse", broken)
    with pytest.raises(RuntimeError, match="was not dropped: 2 posting") as stopped:
        await _upgrade(lite)
    assert "Nothing was dropped" in str(stopped.value) and "Restore the backup" in str(stopped.value)
    async with db.session_factory()() as session:
        assert "text" in await _column_names(await session.connection())
        kept = dict((await session.execute(text("SELECT ext_id, text FROM js_postings ORDER BY ext_id"))).all())
        assert kept == {"g": WHOLE_WORDS, "h": SHORT_WORDS}, "every text is where it was"


async def test_a_second_run_on_a_database_without_the_column_changes_nothing(lite):
    async with lite.begin() as conn:
        before = await _column_names(conn)
        await conn.run_sync(_run)
        assert await _column_names(conn) == before


async def test_a_database_made_from_the_models_has_no_text_column_and_one_migrated_has_the_same_shape(lite):
    async with lite.connect() as conn:
        made = (await conn.execute(text("PRAGMA table_info(js_postings)"))).all()
        made_indexes = {r[1] for r in (await conn.execute(text("PRAGMA index_list(js_postings)"))).all()}
    assert "text" not in [r[1] for r in made]
    assert not hasattr(JobPosting, "text") and "text" not in JobPosting.__table__.c
    async with lite.begin() as conn:
        await conn.execute(text("ALTER TABLE js_postings ADD COLUMN text TEXT"))
        await conn.run_sync(_run)
        migrated = (await conn.execute(text("PRAGMA table_info(js_postings)"))).all()
        migrated_indexes = {r[1] for r in (await conn.execute(text("PRAGMA index_list(js_postings)"))).all()}
    assert [r[1:] for r in migrated] == [r[1:] for r in made], "the same columns, types and defaults, in order"
    assert migrated_indexes == made_indexes


async def test_a_posting_with_no_copy_answers_no_text(lite):
    async with db.session_factory()() as session:
        posting = await _posting(session, "i", None)
        assert role_postings.working_text(posting, None) == ""
        assert role_postings.working_of(posting) == ""
        assert whole.of_text(posting, None) == ""
        assert not await session.scalar(select(posting_text.posting_has_text_sql()).where(JobPosting.id == posting.id))
        assert await session.scalar(select(whole.posting_thin_sql()).where(JobPosting.id == posting.id))


async def test_a_partial_copy_that_stayed_current_beside_a_text_already_made_into_layers_is_not_dropped_over(lite):
    """The guard's check from the rows: the layers of this text were made, but the posting still points at a partial
    copy. A reader of the posting answered with the whole column beside it (the heal, 2.34.1); with the column gone the
    partial copy would be all it found, so the pointer is put on the copy made from the column's text first."""
    async with db.session_factory()() as session:
        await _at_0195(session)
        posting = await _posting(session, "j", WHOLE_WORDS)
        await session.commit()
    async with lite.begin() as conn:
        await conn.run_sync(lambda c: m.keep_the_text(c))
    async with db.session_factory()() as session:
        row = await session.get(JobPosting, posting.id)
        whole_copy = await session.get(CleansedPosting, row.current_cleansed_id)
        partial = CleansedPosting(
            id=uuid.uuid4(), owner=OWNER, raw_id=whole_copy.raw_id, cleaner_version=whole_copy.cleaner_version + 1,
            from_raw=whole_copy.from_raw, title="Role j", text_clean=WHOLE_WORDS[:400], removed=[], marks=[],
            partial=True, no_raw=True, cleaned_at=NOW)
        session.add(partial)
        await session.flush()
        row.current_cleansed_id = partial.id
        await session.commit()
        made = whole_copy.id
    await _upgrade(lite)
    async with db.session_factory()() as session:
        row = await session.get(JobPosting, posting.id)
        assert row.current_cleansed_id == made, "the pointer is on the copy made from the column's text"
        assert "text" not in await _column_names(await session.connection())
        copy = await session.get(CleansedPosting, row.current_cleansed_id)
        assert len(copy.text_clean) > 400
        assert role_postings.working_text(row, copy.text_clean) == copy.text_clean.strip()


async def test_a_text_the_cleaner_leaves_nothing_of_stops_the_migration_and_undoes_the_conversion(lite, monkeypatch):
    """The guard refuses, from the rows, when a text would have no copy with text in it: the cleaner's answer is blank,
    so the posting would be left pointing at an empty copy. Nothing is dropped, and the raw row and copy the conversion
    wrote are rolled back with it. Fails without the check: the conversion alone reports success. (A text of 300
    characters or more is kept whole whatever the cleaner says, so the text here is a short one: 2.35.0 changed this
    test's text from whole to short with that rule.)"""
    async with db.session_factory()() as session:
        await _at_0195(session)
        await _posting(session, "k", SHORT_WORDS)
        await session.commit()
    real = cleanse.cleanse

    def blank(parsed):
        out = real(parsed)
        out.text_clean = ""
        return out

    monkeypatch.setattr(cleanse, "cleanse", blank)
    with pytest.raises(RuntimeError, match=r"1 posting\(s\) hold text that no cleansed copy") as stop:
        await _upgrade(lite)
    assert "Nothing was dropped" in str(stop.value)
    async with db.session_factory()() as session:
        assert "text" in await _column_names(await session.connection())
        assert (await session.scalars(select(RawPosting))).all() == [], "the conversion is undone with it"
        assert (await session.scalars(select(CleansedPosting))).all() == []
        assert (await session.execute(text("SELECT text FROM js_postings"))).scalar() == SHORT_WORDS


async def test_a_text_of_only_non_ascii_blanks_holds_none_and_does_not_stop_the_migration(lite):
    async with db.session_factory()() as session:
        await _at_0195(session)
        await _posting(session, "n", "  ")
        await session.commit()
    await _upgrade(lite)
    async with db.session_factory()() as session:
        assert (await session.scalars(select(RawPosting))).all() == []
        assert "text" not in await _column_names(await session.connection())


async def test_a_posting_whose_text_was_let_go_is_neither_converted_nor_checked(lite, caplog):
    async with db.session_factory()() as session:
        await _at_0195(session)
        posting = await _posting(session, "l", WHOLE_WORDS, text_let_go_at=NOW)
        await session.commit()
    with caplog.at_level("WARNING", logger="alembic.runtime.migration"):
        await _upgrade(lite)
    assert "1 posting(s) whose text was let go still hold text" in caplog.text
    async with db.session_factory()() as session:
        assert (await session.scalars(select(RawPosting))).all() == []
        row = await session.get(JobPosting, posting.id)
        assert row.current_cleansed_id is None and role_postings.working_text(row, None) == ""
        assert "text" not in await _column_names(await session.connection())


def _cut_by_the_cleaner(monkeypatch) -> None:
    """The cleaner as it was on a posting of the owner's file: a line it took whole for boilerplate was the whole text,
    so a few lines are left and the copy is flagged `partial`."""
    real = cleanse.cleanse

    def cut(parsed):
        out = real(parsed)
        out.text_clean = WHOLE_WORDS[:120]
        out.partial = True
        out.removed = [{"rule": "equal_opportunity", "lines": 2, "chars": len(WHOLE_WORDS) - 120}]
        return out

    monkeypatch.setattr(cleanse, "cleanse", cut)


async def test_a_whole_text_the_cleaner_cuts_to_a_few_lines_is_kept_whole_in_its_copy(lite, monkeypatch):
    """A reader answered with the whole column beside a partial copy; after the drop it must find the whole text.
    Fails without the rule: the copy is the 120 characters and the posting reads 120 where it read the column's text."""
    async with db.session_factory()() as session:
        await _at_0195(session)
        posting = await _posting(session, "p", WHOLE_WORDS)
        await session.commit()
    _cut_by_the_cleaner(monkeypatch)
    await _upgrade(lite)
    async with db.session_factory()() as session:
        row = await session.get(JobPosting, posting.id)
        copy = await session.get(CleansedPosting, row.current_cleansed_id)
        assert copy.text_clean == WHOLE_WORDS.strip() and not copy.partial and copy.removed == []
        assert role_postings.working_text(row, copy.text_clean) == WHOLE_WORDS.strip()
        assert await role_postings.copy_texts(session, [row]) == {posting.id: (WHOLE_WORDS.strip(), True)}


async def test_a_partial_copy_made_earlier_from_the_column_text_is_set_right_in_place(lite, monkeypatch):
    """The owner's shape: the copy already made from this very text is the cut one (the 2.34.1 readers kept answering
    with the column). The guard used to accept it because the copy was made from the exact text; the readers would find
    120 characters. Fails without the rule: the migration succeeds and the posting reads the cut copy."""
    async with db.session_factory()() as session:
        await _at_0195(session)
        posting = await _posting(session, "q", WHOLE_WORDS)
        await session.commit()
    _cut_by_the_cleaner(monkeypatch)
    async with lite.begin() as conn:  # an older conversion, made when the rule did not yet exist
        monkeypatch.setattr(m, "_as_copy", lambda text, cleaned: (cleaned.text_clean, cleaned.removed, cleaned.partial))
        await conn.run_sync(lambda c: m.keep_the_text(c))
        monkeypatch.undo()
    _cut_by_the_cleaner(monkeypatch)
    async with db.session_factory()() as session:
        row = await session.get(JobPosting, posting.id)
        old = await session.get(CleansedPosting, row.current_cleansed_id)
        assert old.partial and len(old.text_clean) == 120
        old_id = old.id
    await _upgrade(lite)
    async with db.session_factory()() as session:
        row = await session.get(JobPosting, posting.id)
        assert row.current_cleansed_id == old_id
        copy = await session.get(CleansedPosting, old_id)
        assert copy.text_clean == WHOLE_WORDS.strip() and not copy.partial
        assert "text" not in await _column_names(await session.connection())


async def test_a_guard_check_finds_a_cut_copy_of_a_whole_text_lost(lite, monkeypatch):
    """`lost` reads the rows: a copy made from the exact text that is not whole does not pass for a text of 300
    characters or more (it did, before 2.35.0)."""
    async with db.session_factory()() as session:
        await _at_0195(session)
        posting = await _posting(session, "r", WHOLE_WORDS)
        await session.commit()
    _cut_by_the_cleaner(monkeypatch)
    monkeypatch.setattr(m, "_as_copy", lambda text, cleaned: (cleaned.text_clean, cleaned.removed, cleaned.partial))
    async with lite.begin() as conn:
        await conn.run_sync(lambda c: m.keep_the_text(c))
        assert await conn.run_sync(lambda c: m.lost(c)) == [posting.id]
