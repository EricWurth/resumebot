"""The guards that keep a posting's only whole text (docs/PRD.md 58, Wave 3 lane 2): once `js_postings.text` is gone the
cleansed copy is the one whole text, so (a) housekeeping never clears the newest raw row whose copy is whole, that copy
or the rows it was built from; (b) the pointer stays on a whole copy while a thinner newer one is made; (c) every
posting delete first hands the roles that name the posting their text; (d) a sweep heals a role whose pointer is
dangling or names a copy that is not whole. Everything is made up."""

import ast
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from app import db
from app.jobsearch.employers import records as employer_records
from app.jobsearch.models import CleansedPosting, JobPosting, Opportunity, RawPosting
from app.jobsearch.postings import raw_copies, text
from app.jobsearch.work import housekeeping
from tests.employer_builders import make_employer, make_posting, make_role
from tests.support import EXAMPLE_SYSTEM, OWNER

NOW = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
BOARD = f"adapter:{EXAMPLE_SYSTEM}"
WHOLE = "Lead the programs team and its budget. " * 12  # over cleansed.MIN_TEXT
THIN = "Lead the programs team."
APP = Path(__file__).parents[2] / "app"


def _ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


async def _posting(session, ext: str = "1", *, role: bool = True, employer=None):
    employer = employer or await make_employer(session, f"Northwind Labs {ext}")
    made = make_role(employer, f"Lead {ext}") if role else None
    if made is not None:
        session.add(made)
        await session.flush()
    posting = make_posting(employer, ext, opportunity_id=made.id if made is not None else None)
    session.add(posting)
    await session.flush()
    return posting, made


async def _row(session, posting: JobPosting, days: float, kind: str = "item") -> RawPosting:
    row = RawPosting(owner=OWNER, source_id=posting.employer_id, posting_id=posting.id, reader=BOARD, kind=kind,
                     ext_id=posting.ext_id, fetched_at=_ago(days), body=b"x",
                     body_sha256=uuid.uuid4().hex + uuid.uuid4().hex, body_bytes=1)
    session.add(row)
    await session.flush()
    return row


async def _copy(session, row: RawPosting, words: str, days: float, version: int = 1, *, partial: bool = False,
                from_raw: list[RawPosting] | None = None) -> CleansedPosting:
    copy = CleansedPosting(owner=OWNER, raw_id=row.id, cleaner_version=version, text_clean=words, partial=partial,
                           cleaned_at=_ago(days), from_raw=[str(r.id) for r in (from_raw or [row])])
    session.add(copy)
    await session.flush()
    return copy


async def _left() -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    async with db.session_factory()() as session:
        rows = set((await session.scalars(select(RawPosting.id))).all())
        copies = set((await session.scalars(select(CleansedPosting.id))).all())
    return rows, copies


async def _pointer(posting_id: uuid.UUID) -> uuid.UUID | None:
    async with db.session_factory()() as session:
        return await session.scalar(select(JobPosting.current_cleansed_id).where(JobPosting.id == posting_id))


# --- (a) the keep set ------------------------------


async def test_a_thin_newer_item_row_moves_no_pointer_and_housekeeping_keeps_the_older_whole_row_and_copy(js):
    """The 10,986 shape: an older item row has the whole copy, a newer item row came back with no text."""
    async with db.session_factory()() as session:
        posting, _role = await _posting(session)
        old = await _row(session, posting, 30)
        whole = await _copy(session, old, WHOLE, 30)
        posting.current_cleansed_id = whole.id
        new = await _row(session, posting, 10)
        empty = await _copy(session, new, "", 10, partial=True)
        await raw_copies._point(session, OWNER, [(posting.employer_id, posting.ext_id, empty.id)])
        await session.commit()
        posting_id, old_id, whole_id = posting.id, old.id, whole.id
    assert await _pointer(posting_id) == whole_id, "a thin newer copy moves no pointer"
    async with db.session_factory()() as session:
        assert await raw_copies.repoint(session, OWNER) == 0, "nor does the check of the pointers"
    await housekeeping.clear_old_copies(NOW + timedelta(days=8))
    rows, copies = await _left()
    assert old_id in rows and whole_id in copies, "the only whole text is still there 8 days later"
    assert await _pointer(posting_id) == whole_id


async def test_a_newer_empty_copy_over_an_older_whole_one_does_not_hold_the_pointer_and_clears_nothing(js):
    """The 963 shape: the pointer names a newer empty copy, an older raw row holds the whole copy."""
    async with db.session_factory()() as session:
        posting, _role = await _posting(session)
        old = await _row(session, posting, 30)
        whole = await _copy(session, old, WHOLE, 30)
        new = await _row(session, posting, 10)
        empty = await _copy(session, new, "", 10)
        posting.current_cleansed_id = empty.id
        await session.commit()
        posting_id, old_id, whole_id = posting.id, old.id, whole.id
    async with db.session_factory()() as session:
        assert await raw_copies.repoint(session, OWNER) == 1
        await session.commit()
    assert await _pointer(posting_id) == whole_id, "the newest whole copy is current when the newest row's is not whole"
    await housekeeping.clear_old_copies(NOW + timedelta(days=8))
    rows, copies = await _left()
    assert old_id in rows and whole_id in copies


async def test_a_whole_newer_copy_still_replaces_an_older_whole_one(js):
    """The guard is for the only whole text: two whole copies, the older goes as before."""
    async with db.session_factory()() as session:
        posting, _role = await _posting(session)
        old = await _row(session, posting, 30)
        await _copy(session, old, WHOLE, 30)
        new = await _row(session, posting, 20)
        newest = await _copy(session, new, WHOLE + " More.", 20)
        posting.current_cleansed_id = newest.id
        await session.commit()
        old_id, new_id, newest_id = old.id, new.id, newest.id
    assert await housekeeping.clear_old_copies(NOW) == (1, 1)
    assert await _left() == ({new_id}, {newest_id}) and old_id != new_id


async def test_a_copy_built_from_an_item_row_and_a_detail_row_keeps_both_rows(js):
    async with db.session_factory()() as session:
        posting, _role = await _posting(session)
        item = await _row(session, posting, 30)
        detail = await _row(session, posting, 25, kind="detail")
        whole = await _copy(session, detail, WHOLE, 25, from_raw=[detail, item])
        later = await _row(session, posting, 20)  # a newer item row with no text
        await _copy(session, later, "", 20, partial=True)
        posting.current_cleansed_id = whole.id
        await session.commit()
        item_id, detail_id, whole_id = item.id, detail.id, whole.id
    await housekeeping.clear_old_copies(NOW)
    rows, copies = await _left()
    assert {item_id, detail_id} <= rows and whole_id in copies, "the item row the whole copy was made from stays"


async def test_the_newest_whole_copy_is_never_a_replaced_copy(js):
    """An older row's whole copy under a newer row whose copy is thin, and the older cleaner's copy of the same row."""
    async with db.session_factory()() as session:
        posting, _role = await _posting(session)
        old = await _row(session, posting, 30)
        whole = await _copy(session, old, WHOLE, 30)
        new = await _row(session, posting, 20)
        thin = await _copy(session, new, THIN, 20)
        await _copy(session, new, "", 20, version=2, partial=True)  # a newer cleaner made it empty
        posting.current_cleansed_id = thin.id
        await session.commit()
        whole_id = whole.id
    await housekeeping.clear_old_copies(NOW)
    assert whole_id in (await _left())[1]


# --- (b) the pointer is sticky ------------------------------


async def test_a_pointer_on_a_copy_that_is_not_whole_moves_to_the_newest_row(js):
    async with db.session_factory()() as session:
        posting, _role = await _posting(session)
        old = await _row(session, posting, 30)
        thin = await _copy(session, old, THIN, 30)
        posting.current_cleansed_id = thin.id
        new = await _row(session, posting, 10)
        newer = await _copy(session, new, "A little more text.", 10)
        await raw_copies._point(session, OWNER, [(posting.employer_id, posting.ext_id, newer.id)])
        await session.commit()
        posting_id, newer_id = posting.id, newer.id
    assert await _pointer(posting_id) == newer_id


async def test_a_whole_newer_copy_takes_the_pointer(js):
    async with db.session_factory()() as session:
        posting, _role = await _posting(session)
        old = await _row(session, posting, 30)
        posting.current_cleansed_id = (await _copy(session, old, WHOLE, 30)).id
        new = await _row(session, posting, 10)
        newer = await _copy(session, new, WHOLE + " More.", 10)
        await raw_copies._point(session, OWNER, [(posting.employer_id, posting.ext_id, newer.id)])
        await session.commit()
        posting_id, newer_id = posting.id, newer.id
    assert await _pointer(posting_id) == newer_id


# --- (c) the delete rule ------------------------------


async def _pointed_role(session, posting: JobPosting, role: Opportunity, words: str = WHOLE) -> CleansedPosting:
    row = await _row(session, posting, 3)
    copy = await _copy(session, row, words, 3)
    posting.current_cleansed_id = copy.id
    role.description, role.text_posting_id = None, posting.id
    await session.flush()
    return copy


async def test_a_posting_deleted_without_a_merge_leaves_its_role_its_text_and_no_dangling_pointer(js):
    async with db.session_factory()() as session:
        posting, role = await _posting(session)
        await _pointed_role(session, posting, role)
        await text.delete_posting(session, posting)
        await session.commit()
        role_id = role.id
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        assert role.text_posting_id is None and role.description == WHOLE
        assert text.has_text(role)


async def test_a_merge_gives_the_role_the_twin_when_the_twin_has_a_whole_copy(js):
    async with db.session_factory()() as session:
        keep, away = await make_employer(session, "Harbor Mutual"), await make_employer(session, "Harborview Mutual")
        twin, _none = await _posting(session, "5", role=False, employer=keep)
        folded, role = await _posting(session, "5", employer=away)
        await _pointed_role(session, twin, make_role(keep, "Other"), WHOLE * 2)
        await _pointed_role(session, folded, role, WHOLE)
        await session.commit()
        keep_id, away_id, role_id, twin_id = keep.id, away.id, role.id, twin.id
    async with db.session_factory()() as session:
        await employer_records.merge(session, OWNER, keep_id, away_id, why="a test")
        await session.commit()
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        assert role.text_posting_id == twin_id and not role.description


async def test_a_merge_whose_twin_has_no_copy_writes_the_folded_text_to_the_role(js):
    async with db.session_factory()() as session:
        keep, away = await make_employer(session, "Harbor Mutual"), await make_employer(session, "Harborview Mutual")
        twin, _none = await _posting(session, "5", role=False, employer=keep)
        folded, role = await _posting(session, "5", employer=away)
        await _pointed_role(session, folded, role, WHOLE)
        await session.commit()
        keep_id, away_id, role_id = keep.id, away.id, role.id
    async with db.session_factory()() as session:
        await employer_records.merge(session, OWNER, keep_id, away_id, why="a test")
        await session.commit()
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        assert role.text_posting_id is None and role.description == WHOLE, "the role keeps the text it had"


async def test_a_merge_whose_twin_holds_a_longer_copy_that_is_not_whole_still_gives_the_role_its_text(js):
    """`fuller_text` says nothing is fuller (the twin's copy is longer), but that copy is partial: not a text a role may
    name, so the folded text, which the role had, goes into its description."""
    async with db.session_factory()() as session:
        keep, away = await make_employer(session, "Harbor Mutual"), await make_employer(session, "Harborview Mutual")
        twin, _none = await _posting(session, "5", role=False, employer=keep)
        folded, role = await _posting(session, "5", employer=away)
        row = await _row(session, twin, 3)
        twin.current_cleansed_id = (await _copy(session, row, WHOLE * 3, 3, partial=True)).id
        await _pointed_role(session, folded, role, WHOLE)
        await session.commit()
        keep_id, away_id, role_id = keep.id, away.id, role.id
    async with db.session_factory()() as session:
        await employer_records.merge(session, OWNER, keep_id, away_id, why="a test")
        await session.commit()
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        assert role.text_posting_id is None and role.description == WHOLE


def _delete_sites() -> set[tuple[str, str]]:
    """Every `x.delete(arg)` call in the app and every delete of the posting table, as (file, the call's text)."""
    found: set[tuple[str, str]] = set()
    for path in sorted(APP.rglob("*.py")):
        rel = path.relative_to(APP).as_posix()
        if rel.startswith(("migrate/", "migrations/")):
            continue
        source = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            if not (isinstance(node, ast.Call) and node.args):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
            if name == "delete" and not isinstance(node.args[0], ast.Constant):  # a route's path is no delete
                found.add((rel, ast.unparse(node)))
        if re.search(r"DELETE\s+FROM\s+js_postings\b", source, re.IGNORECASE):
            found.add((rel, "DELETE FROM js_postings"))
    return found


#: Every place the app deletes a row, as it is today. None is a posting but `text.delete_posting`'s own: a new entry
#: that deletes a posting goes through that helper (it hands the roles that name the posting their text first), and
#: any other new delete is a decision to add here with the reason it is not a posting.
KNOWN_DELETES = {
    ("agents/roster.py", "delete(AgentRunner)"),
    ("jobsearch/browser/tabs.py", "delete(OpenTab)"),
    ("jobsearch/employers/employer_list.py", "session.delete(old)"),
    ("jobsearch/employers/pairs.py", "session.delete(task)"),
    ("jobsearch/employers/pairs.py", "session.delete(open_one)"),
    ("jobsearch/employers/records.py", "session.delete(site)"),
    ("jobsearch/employers/records.py", "session.delete(away)"),
    ("jobsearch/fetch/robots_kept.py", "session.delete(row)"),  # a kept robots.txt, dropped when a runbook is redrawn
    ("jobsearch/facts.py", "session.delete(row)"),
    ("jobsearch/gaps/coach.py", "delete(GapCoachJob)"),
    ("jobsearch/gaps/drafts.py", "delete(GapDraft)"),
    ("jobsearch/gaps/runs.py", "delete(GapRun)"),
    ("jobsearch/gaps/runs.py", "session.delete(row)"),
    ("jobsearch/interviews/core.py", "session.delete(interview)"),
    ("jobsearch/mail/haiku.py", "delete(MailMessage)"),
    ("jobsearch/mail/haiku.py", "session.delete(row)"),
    ("jobsearch/mail/login.py", "delete(MailLogin)"),
    ("jobsearch/owner_actions/runner.py", "session.delete(row)"),
    ("jobsearch/pipeline/stored_order.py", "delete(QueueDirty)"),
    ("jobsearch/pool/core.py", "delete(AgentKindPause)"),
    ("jobsearch/postings/raw_copies.py", "session.delete(old)"),
    ("jobsearch/postings/text.py", "session.delete(posting)"),
    ("jobsearch/work/hand_outs.py", "delete(HandOut)"),
    ("jobsearch/work/housekeeping.py", "session.delete(row)"),
    ("jobsearch/work/housekeeping.py", "session.delete(copy)"),
    ("jobsearch/work/job_queue.py", "delete(model)"),
    ("jobsearch/work/queue/janitor.py", "delete(Todo)"),
    ("jobsearch/work/queue/service.py", "delete(Todo)"),
    ("planengine/handouts.py", "delete(TaskHandout)"),
    ("sites/where.py", "session.delete(site)"),
}


def test_no_posting_is_deleted_outside_the_one_helper():
    """The ratchet: a posting row is deleted in one place, `text.delete_posting`. Every delete in the app is known by
    file and call; a new one fails here until it is either routed through the helper or named above as not a posting."""
    sites = _delete_sites()
    posting_sites = {site for site in sites if "JobPosting" in site[1] or "js_postings" in site[1]}
    assert not posting_sites, f"delete a posting through text.delete_posting: {sorted(posting_sites)}"
    unknown = sites - KNOWN_DELETES
    assert not unknown, f"a new delete: use text.delete_posting for a posting, or list it as not one: {sorted(unknown)}"


# --- (d) the sweep ------------------------------


async def test_the_sweep_gives_a_role_whose_pointer_names_a_copy_that_is_not_whole_the_text_it_can_still_have(js):
    async with db.session_factory()() as session:
        posting, role = await _posting(session)
        await _pointed_role(session, posting, role, THIN)
        gone, role_b = await _posting(session, "2")
        role_b.text_posting_id = gone.id
        gone.current_cleansed_id = uuid.uuid4()  # a copy that is gone
        old = await _row(session, gone, 30)
        await _copy(session, old, WHOLE, 30)  # but the address still holds a whole one
        await session.commit()
        ids = (role.id, role_b.id)
    assert await housekeeping.heal_role_texts() == 2
    async with db.session_factory()() as session:
        thin_role, healed_role = [await session.get(Opportunity, i) for i in ids]
        assert thin_role.text_posting_id is None and thin_role.description == THIN
        assert healed_role.description is None and healed_role.text_posting_id == gone.id, "repointed to the whole copy"
        assert await text.broken_pointers(session, OWNER) == []


async def test_the_sweep_reports_a_role_whose_text_can_no_longer_be_had(js, caplog):
    async with db.session_factory()() as session:
        role = make_role(await make_employer(session, "Northwind Labs"), "Lead")
        role.text_posting_id = uuid.uuid4()  # a posting that is gone, with nothing at its address
        session.add(role)
        await session.commit()
        role_id = role.id
    async with db.session_factory()() as session:
        done = await text.heal_pointers(session, OWNER, [role_id])
        assert done.lost == [role_id] and done.written == 0
    assert await housekeeping.heal_role_texts() == 0


# --- the Python and SQL whole_copy agree (arch-5) ------------------------------


async def test_the_python_and_the_sql_whole_copy_agree_with_cleansed_whole_on_every_shape(js):
    from app.jobsearch.gating import check
    from app.jobsearch.postings import cleansed

    shapes = [("empty", "", False), ("empty_partial", "", True), ("short", "x" * 299, False),
              ("edge", "x" * 300, False), ("edge_partial", "x" * 300, True), ("long_partial", WHOLE, True),
              ("long", WHOLE, False), ("multibyte_under", "é" * 299, False), ("multibyte_over", "é" * 300, False),
              ("multibyte_big_under", "😀" * 299, False)]
    async with db.session_factory()() as session:
        made = {}
        for i, (name, text_, partial) in enumerate(shapes):
            posting, _ = await _posting(session, str(i), role=False)
            row = await _row(session, posting, 1)
            made[name] = await _copy(session, row, text_, 1, partial=partial)
        await session.commit()
        ids = {c.id: n for n, c in made.items()}
        in_sql = {ids[i] for i in await session.scalars(
            select(CleansedPosting.id).where(raw_copies.whole_copy(CleansedPosting)))}
        for name, copy in made.items():
            assert check.whole_copy(copy) == cleansed.whole(copy), name
            assert (name in in_sql) == cleansed.whole(copy), name
    assert check.whole_copy(None) is False and cleansed.whole(None) is False
