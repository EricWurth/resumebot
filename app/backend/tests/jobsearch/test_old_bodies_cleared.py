"""The clear of the old page bodies and the repeated text (the database plan's W5c: `housekeeping.clear_old_bodies`, run
by `work/old_bodies.py`). A row's body is emptied only when everything the code reads from it is held elsewhere;
the text moves in one statement; the pass keeps no progress, so a stop loses nothing and a second run is a no-op; it
starts only behind a verified backup; and each batch lets the writer's turn go. Everything is made up."""

import asyncio
import gzip
import json
import uuid
import zlib
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from app import backups, db
from app.jobsearch import facts
from app.jobsearch.models import RawPosting
from app.jobsearch.postings import raw_copies
from app.jobsearch.work import day_tally, housekeeping, night_backup, old_bodies
from app.models.work import TrailEvent
from tests.employer_builders import make_employer, make_posting
from tests.support import EXAMPLE_SYSTEM, OWNER

NOW = datetime(2026, 11, 24, 9, 0, tzinfo=UTC)
BOARD = f"adapter:{EXAMPLE_SYSTEM}"
TEXT = "Lead the programs team and own the roadmap."


async def _row(session, posting, *, body: bytes, parsed: dict, text_column: str | None = None, reader: str = BOARD,
               kind: str = "item") -> RawPosting:
    row = RawPosting(owner=OWNER, source_id=posting.employer_id, posting_id=posting.id, reader=reader, kind=kind,
                     ext_id=posting.ext_id, fetched_at=NOW, body=body, body_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
                     body_bytes=len(body), parsed=parsed, text=text_column)
    session.add(row)
    await session.flush()
    return row


async def _posting(session, ext: str):
    employer = await make_employer(session, f"Northwind Labs {ext}")
    posting = make_posting(employer, ext)
    session.add(posting)
    await session.flush()
    return posting


def _body(item: dict) -> bytes:
    return zlib.compress(json.dumps(item).encode())


async def _by_id(row_id: uuid.UUID) -> RawPosting:
    async with db.read_session_factory()() as reader:
        return (await reader.scalars(select(RawPosting).where(RawPosting.id == row_id))).one()


async def _old_row(parsed_extra: dict | None = None, **row) -> uuid.UUID:
    async with db.session_factory()() as session:
        posting = await _posting(session, uuid.uuid4().hex[:6])
        parsed = {"title": "Lead", "text": TEXT, **(parsed_extra or {})}
        made = await _row(session, posting, **{"body": _body({"a": 1}), "parsed": parsed, **row})
        await session.commit()
        return made.id


# --- what is cleared ------------------------------------------------------------------------------------------------


async def test_an_old_row_moves_its_text_to_the_column_and_loses_its_body_in_one_pass(js):
    row_id = await _old_row()
    assert await housekeeping.clear_old_bodies() == (1, 1)
    row = await _by_id(row_id)
    assert (row.body, row.text, row.parsed) == (b"", TEXT, {"title": "Lead"})
    assert (row.body_sha256, row.body_bytes) != ("", 0), "the hash and the size of what was fetched stay"
    assert raw_copies.restored(row.parsed, row.text)["text"] == TEXT, "the cleaner is given the same text as before"


async def test_a_second_run_clears_nothing_and_touches_no_row(js):
    row_id = await _old_row()
    await housekeeping.clear_old_bodies()
    before = await _by_id(row_id)
    assert await housekeeping.old_bodies_owed() is False
    assert await housekeeping.clear_old_bodies() == (0, 0)
    after = await _by_id(row_id)
    assert (after.body, after.text, after.parsed) == (before.body, before.text, before.parsed)


async def test_a_row_the_text_of_which_is_said_as_none_still_loses_its_body(js):
    row_id = await _old_row(parsed_extra={"text": None})
    assert await housekeeping.clear_old_bodies() == (1, 0)
    row = await _by_id(row_id)
    assert (row.body, row.text, row.parsed.get("text", "gone")) == (b"", None, None)


async def test_a_row_whose_text_is_already_in_its_column_loses_its_body_and_keeps_the_column(js):
    row_id = await _old_row(parsed_extra={"text": None}, text_column=TEXT)
    assert await housekeeping.clear_old_bodies() == (1, 0)
    assert (await _by_id(row_id)).text == TEXT


async def test_a_row_with_no_body_but_a_repeated_text_has_the_text_moved(js):
    row_id = await _old_row(body=b"")
    assert await housekeeping.clear_old_bodies() == (0, 1)
    row = await _by_id(row_id)
    assert (row.text, "text" in row.parsed) == (TEXT, False)


# --- what is kept ---------------------------------------------------------------------------------------------------


async def test_a_row_that_lacks_its_text_keeps_its_body(js):
    row_id = await _old_row(parsed_extra={"text": None})
    async with db.session_factory()() as session:
        row = (await session.scalars(select(RawPosting).where(RawPosting.id == row_id))).one()
        row.parsed = {"title": "Lead"}  # the text is said nowhere: the body may be the only place it is
        await session.commit()
    assert await housekeeping.clear_old_bodies() == (0, 0)
    assert (await _by_id(row_id)).body != b""


async def test_a_page_row_whose_read_out_cannot_be_read_keeps_its_body(js, monkeypatch):
    monkeypatch.setattr(raw_copies, "board_page", lambda: "browser:page-test")
    row_id = await _old_row(reader="browser:page-test", body=b"not a deflated object")
    assert await housekeeping.clear_old_bodies() == (0, 1)
    row = await _by_id(row_id)
    assert row.body == b"not a deflated object" and row.text == TEXT, "the text moves; the body stays for a reader"


async def test_a_page_rows_read_out_is_put_in_parsed_before_its_body_goes_and_reads_back_the_same(js, monkeypatch):
    monkeypatch.setattr(raw_copies, "board_page", lambda: "browser:page-test")
    said = {"text": TEXT, "work_mode": "Remote", "applicants": 12, "title": "Lead"}
    row_id = await _old_row(reader="browser:page-test", body=_body(said),
                            parsed_extra={"read": {"work_mode": "Hybrid"}})
    before = raw_copies.page_read_out(_body(said), {"text": TEXT}, None)
    assert await housekeeping.clear_old_bodies() == (1, 1)
    row = await _by_id(row_id)
    assert row.body == b""
    read = raw_copies.page_read_out(row.body, row.parsed, row.text)
    assert read["text"] == before["text"] and read["applicants"] == 12 and read["title"] == "Lead"
    assert read["work_mode"] == "Hybrid", "what the row already said under `read` is not overwritten"


async def test_a_page_whose_text_is_not_the_rows_keeps_its_own_text_under_read(js, monkeypatch):
    monkeypatch.setattr(raw_copies, "board_page", lambda: "browser:page-test")
    row_id = await _old_row(reader="browser:page-test", body=_body({"text": "another text", "work_mode": "Remote"}))
    await housekeeping.clear_old_bodies()
    row = await _by_id(row_id)
    assert raw_copies.page_read_out(row.body, row.parsed, row.text)["text"] == "another text"


# --- a stop loses nothing -------------------------------------------------------------------------------------------


async def test_a_stop_between_batches_loses_nothing_and_the_next_run_finishes(js, monkeypatch):
    ids = [await _old_row() for _ in range(5)]
    seen = {"batches": 0}

    def stopped() -> bool:
        seen["batches"] += 1
        return seen["batches"] > 2  # two batches, then the engine stops

    for name in ("BODY_BATCH_FIRST", "BODY_BATCH_LEAST", "BODY_BATCH_MOST"):
        monkeypatch.setattr(housekeeping, name, 2)
    assert await housekeeping.clear_old_bodies(stopped) is None
    half = [(await _by_id(i)) for i in ids]
    assert sum(r.body == b"" for r in half) == 4, "it stopped part of the way"
    assert all(r.text == TEXT or r.parsed.get("text") == TEXT for r in half), "no row is left without its text"
    assert await housekeeping.old_bodies_owed() is True
    assert await housekeeping.clear_old_bodies() is not None
    assert await housekeeping.old_bodies_owed() is False
    assert [(await _by_id(i)).text for i in ids] == [TEXT] * 5


async def test_the_pass_stops_when_cancelled_mid_run_and_a_new_run_goes_on(js):
    ids = [await _old_row() for _ in range(3)]
    task = asyncio.create_task(housekeeping.clear_old_bodies())
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert await housekeeping.clear_old_bodies() is not None
    assert [(await _by_id(i)).text for i in ids] == [TEXT] * 3


# --- a batch lets the turn go ---------------------------------------------------------------------------------------


async def test_each_batch_commits_and_lets_the_writers_turn_go_before_the_pause(js, monkeypatch):
    for _ in range(4):
        await _old_row()
    monkeypatch.setattr(housekeeping, "BODY_BATCH_FIRST", 1)
    monkeypatch.setattr(housekeeping, "BODY_BATCH_LEAST", 1)
    monkeypatch.setattr(housekeeping, "BODY_BATCH_MOST", 1)
    pauses = []
    real_sleep = asyncio.sleep

    async def pause(seconds):
        # a writer of another transaction gets in at once: the pass holds no turn while it waits
        async with db.session_factory()() as other:
            await asyncio.wait_for(other.execute(text("UPDATE js_raw_postings SET http_status = 200 WHERE 0")), 3)
            await other.commit()
        pauses.append(seconds)
        await real_sleep(0)

    monkeypatch.setattr(housekeeping.asyncio, "sleep", pause)
    assert await housekeeping.clear_old_bodies(target_ms=1000) == (4, 4)
    assert len(pauses) == 4, "one pause, and so one released turn, for each batch of one row"


# --- the gate: no clear without a verified backup -------------------------------------------------------------------


@pytest.fixture
def data_folder(js, monkeypatch, tmp_path):
    monkeypatch.setenv("RESUMEBOT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(old_bodies, "_running", None)
    monkeypatch.setattr(old_bodies, "_finished", False)
    monkeypatch.setattr(old_bodies, "_failed_at", None)
    monkeypatch.setattr(old_bodies, "_verified", set())
    return tmp_path


async def _done_running() -> None:
    task = old_bodies._running
    if task is not None:
        await task


async def test_without_a_backup_made_after_the_code_the_run_makes_one_first_and_only_then_clears(data_folder):
    row_id = await _old_row()
    order = []
    real_ensure, real_clear = old_bodies.ensure_backup, housekeeping.clear_old_bodies

    def ensure(folder, source, since):
        made = real_ensure(folder, source, since)
        order.append(("backup", made.name))
        return made

    async def clear(stopped, **kw):
        assert any(p.name.endswith(".sqlite3.gz") for p in (data_folder / "backups").iterdir()), "the backup is there"
        order.append(("clear",))
        return await real_clear(stopped, **kw)

    old_bodies.ensure_backup, housekeeping.clear_old_bodies = ensure, clear
    try:
        assert await old_bodies.start_if_due(OWNER, NOW) is True
        await _done_running()
    finally:
        old_bodies.ensure_backup, housekeeping.clear_old_bodies = real_ensure, real_clear
    assert [step[0] for step in order] == ["backup", "clear"]
    assert (await _by_id(row_id)).body == b""


async def test_a_backup_made_before_the_code_began_does_not_count_and_a_whole_one_after_it_does(data_folder):
    folder, source = data_folder / "backups", night_backup.folder_and_source()[1]
    since = NOW
    before = backups.files.write(source, folder, NOW - timedelta(hours=2))
    assert old_bodies.verified_backup_after(folder, since) is None
    after = backups.files.write(source, folder, NOW + timedelta(hours=1))
    assert old_bodies.verified_backup_after(folder, since) == after
    assert old_bodies.ensure_backup(folder, source, since) == after, "none is made when one will do"
    assert before.exists()


async def test_a_backup_that_cannot_be_read_does_not_count_and_nothing_is_cleared(data_folder):
    row_id = await _old_row()
    folder = data_folder / "backups"
    folder.mkdir()
    stamp = backups.files.stamp_name("sqlite3.gz", datetime.now(UTC) + timedelta(days=1))
    (folder / stamp).write_bytes(b"not a gzip")
    assert old_bodies.verified_backup_after(folder, datetime.now(UTC)) is None
    with gzip.open(folder / "x.gz", "wb") as broken:
        broken.write(b"not a database")
    (folder / "x.gz").rename(folder / backups.files.stamp_name("sqlite3.gz", datetime.now(UTC) + timedelta(days=2)))
    assert old_bodies.verified_backup_after(folder, datetime.now(UTC)) is None
    assert (await _by_id(row_id)).body != b""


async def test_when_the_backup_cannot_be_made_nothing_is_cleared_and_the_run_waits_an_hour(data_folder, monkeypatch):
    row_id = await _old_row()

    def refuse(*args, **kw):
        raise backups.files.base.Stop("the disk is full")

    monkeypatch.setattr(old_bodies, "ensure_backup", refuse)
    assert await old_bodies.start_if_due(OWNER, NOW) is True
    await _done_running()
    assert (await _by_id(row_id)).body != b""
    assert await old_bodies.start_if_due(OWNER, utc_now_plus(minutes=10)) is False
    assert await old_bodies.start_if_due(OWNER, utc_now_plus(hours=2)) is True
    await _done_running()  # a run left going would clear the next test's rows


def utc_now_plus(**by) -> datetime:
    return datetime.now(UTC) + timedelta(**by)


async def test_the_run_says_one_line_in_activity_when_it_finishes_and_is_done_for_the_program(data_folder):
    await _old_row()
    assert await old_bodies.start_if_due(OWNER, NOW) is True
    assert await old_bodies._running is True
    async with db.read_session_factory()() as reader:
        lines = (await reader.scalars(select(TrailEvent).where(TrailEvent.event == old_bodies.EVENT))).all()
    assert len(lines) == 1 and not any(ch.isdigit() for ch in lines[0].sentence), "one line, no count on a screen"
    assert await old_bodies.start_if_due(OWNER, NOW + timedelta(minutes=1)) is False


async def test_with_nothing_owed_no_run_starts_and_no_backup_is_made(data_folder):
    assert await old_bodies.start_if_due(OWNER, NOW) is False
    assert not (data_folder / "backups").exists()


async def test_the_moment_the_code_began_is_kept_for_its_version_and_made_again_for_a_new_one(data_folder, monkeypatch):
    first = await old_bodies.installed_at(OWNER, NOW)
    assert await old_bodies.installed_at(OWNER, NOW + timedelta(days=3)) == first == NOW
    monkeypatch.setattr(old_bodies.app_settings, "VERSION", "9.9.9")
    assert await old_bodies.installed_at(OWNER, NOW + timedelta(days=3)) == NOW + timedelta(days=3)
    async with db.read_session_factory()() as reader:
        assert (await facts.get(reader, OWNER, old_bodies.FACT)).startswith("9.9.9 ")


async def test_stopping_the_engine_ends_a_run_at_once_and_loses_nothing(data_folder, monkeypatch):
    ids = [await _old_row() for _ in range(3)]
    held = asyncio.Event()

    def slow(folder, source, since):
        return None  # the backup step is not what this test is about

    async def forever(stopped, **kw):
        held.set()
        await asyncio.sleep(3600)

    monkeypatch.setattr(old_bodies, "ensure_backup", slow)
    monkeypatch.setattr(housekeeping, "clear_old_bodies", forever)
    await old_bodies.start_if_due(OWNER, NOW)
    await asyncio.wait_for(held.wait(), 30)
    await asyncio.wait_for(old_bodies.stop(), 5)
    assert old_bodies._running.done()
    assert [(await _by_id(i)).text for i in ids] == [None] * 3, "nothing was changed by the stop"


# --- the owner's compaction -----------------------------------------------------------------------------------------


def _sqlite_file(tmp_path, body: bytes):
    import sqlite3

    path = tmp_path / "x.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE js_raw_postings (body BLOB)")
    conn.execute("INSERT INTO js_raw_postings VALUES (?)", (body,))
    conn.commit()
    conn.close()
    return path


def test_the_compaction_refuses_while_a_page_body_is_still_held(tmp_path):
    path = _sqlite_file(tmp_path, b"x")
    with pytest.raises(RuntimeError, match="still held"):
        old_bodies.compact(path)


def test_the_compaction_refuses_while_something_holds_the_file(tmp_path):
    import sqlite3

    path = _sqlite_file(tmp_path, b"")
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(RuntimeError, match="holds the database"):
            old_bodies.compact(path)
    finally:
        holder.execute("ROLLBACK")
        holder.close()


def test_the_compaction_refuses_without_twice_the_file_in_free_disk(tmp_path, monkeypatch):
    path = _sqlite_file(tmp_path, b"")
    monkeypatch.setattr("shutil.disk_usage", lambda p: type("U", (), {"free": 10})())
    with pytest.raises(RuntimeError, match="free disk"):
        old_bodies.compact(path)


def test_the_compaction_vacuums_a_cleared_file_and_checks_it(tmp_path):
    import sqlite3

    path = _sqlite_file(tmp_path, b"")
    conn = sqlite3.connect(path)
    conn.executemany("INSERT INTO js_raw_postings VALUES (?)", [(b"y" * 5000,)] * 200)
    conn.commit()
    conn.execute("UPDATE js_raw_postings SET body = x''")
    conn.commit()
    conn.close()
    big = path.stat().st_size
    assert "quick_check ok" in old_bodies.compact(path)
    assert path.stat().st_size < big


async def test_a_run_tallies_what_was_owed_and_what_it_cleared_for_the_figure_storage(js, monkeypatch, tmp_path):
    day_tally.reset()
    for _ in range(3):
        await _old_row()
    monkeypatch.setattr(night_backup, "folder_and_source", lambda: (tmp_path, tmp_path / "x.db"))
    monkeypatch.setattr(old_bodies, "ensure_backup", lambda folder, source, since: tmp_path)
    assert await old_bodies.run(OWNER) is True
    day = old_bodies.night.day_of(old_bodies.utc_now())
    async with db.read_session_factory()() as reader:
        tally = await day_tally.read(reader, OWNER, day)
    assert tally["maxes"]["bodies:owed"] == 3 and tally["sums"]["bodies:cleared"] >= 3
    day_tally.reset()


async def _turns_taken(work) -> int:
    """How many writer's turns `work` (an awaitable factory) asked for."""
    asked: list[float] = []
    db.turn_watchers.append(asked.append)
    try:
        await work()
    finally:
        db.turn_watchers.remove(asked.append)
    return len(asked)


async def test_the_minute_s_look_with_nothing_owed_takes_no_writers_turn_once_the_version_is_marked(data_folder,
                                                                                                    monkeypatch):
    """Deep review 2, item 56: the fact of the install was read on the writer's session every minute, and the look
    went on every minute of the program's life. The first look marks the version (a write); the ones after read it on
    a reader."""
    assert await old_bodies.start_if_due(OWNER, NOW) is False
    monkeypatch.setattr(old_bodies, "_finished", False)  # the fact alone must be read with no turn
    turns = await _turns_taken(lambda: old_bodies.start_if_due(OWNER, NOW + timedelta(minutes=1)))
    assert turns == 0


async def test_a_look_that_finds_nothing_owed_ends_the_looking_for_the_life_of_the_program(data_folder):
    assert await old_bodies.start_if_due(OWNER, NOW) is False
    assert old_bodies._finished is True
