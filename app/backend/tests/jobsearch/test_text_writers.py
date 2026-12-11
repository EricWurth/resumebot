"""The writers stop writing the duplicate text (docs/PRD.md 58, wave 3 lane 4; the owner, 2026-11-25: "keep posting text
twice (raw + cleaned), not four times"): a posting's text is written once into the raw row and once into the cleansed
copy that follows, never into `js_postings.text`, and a role takes its text from the copy of the posting that holds it
(`text_posting_id`) and writes no description of its own, unless no posting can hold the text. A role's text follows its
posting's copy. Everything here is made up."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import actions, ats, stages
from app.jobsearch.adapters._common import _posting
from app.jobsearch.browser import add_link
from app.jobsearch.models import ADDED_LINK, CleansedPosting, JobPosting, Opportunity, RawPosting, SearchRun
from app.jobsearch.pipeline import from_posting as role_from_posting
from app.jobsearch.postings import cleanse, cleansed, hold, raw_copies, role_postings
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import text as posting_text
from app.jobsearch.research import analysis
from tests.employer_builders import make_employer, make_posting
from tests.jobsearch.test_posting_text import NOW, RESEARCHED, SEEN, posting, role_with, run, state
from tests.jobsearch.test_posting_text_fetch import WHOLE
from tests.support import EXAMPLE_SYSTEM, OWNER, load_profile

LATER = NOW + timedelta(days=2)
OTHER = "\n".join(f"Another paragraph {i} of the posting says something else about the work." for i in range(1, 21))


async def _posting_id(role_id) -> uuid.UUID:
    async with db.session_factory()() as session:
        return (await session.scalars(select(JobPosting.id).where(JobPosting.opportunity_id == role_id))).one()


async def _put(posting_id, words, *, now=NOW, source=None) -> int:
    """`hold.hold` of `words` on the posting, in a session of its own, committed."""
    async with db.session_factory()() as session:
        row = await session.get(JobPosting, posting_id)
        made = await hold.hold(session, row, source or hold.plain("code:text"), put=hold.Put(words, hold.KEEP), now=now)
        await session.commit()
        return made


async def _copy_text(posting_id) -> str | None:
    async with db.session_factory()() as session:
        row = await session.get(JobPosting, posting_id, populate_existing=True)
        return await cleansed.text_of(session, OWNER, row)


async def _raw(posting_id) -> list[RawPosting]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(RawPosting).where(RawPosting.posting_id == posting_id)
                                           .order_by(RawPosting.seq))).all())


# --- the posting: a raw row and a copy, no column ---------------------------------------------------------------------


async def test_a_text_put_on_a_posting_is_a_raw_row_and_a_pointed_copy_and_the_column_stays_empty(js):
    role_id = await role_with(posting(None, None))
    posting_id = await _posting_id(role_id)
    assert await _put(posting_id, WHOLE) == 1
    _, (row,), raw = await state(role_id)
    assert [r.text for r in raw] == [WHOLE], "the raw row holds the text the read brought"
    copy = await _copy_text(posting_id)
    assert copy and WHOLE.splitlines()[0] in copy, "and the posting is pointed at the copy that follows"


async def test_the_copy_of_a_posting_holds_its_own_rows_text_and_a_page_kept_beside_it_adds_none(js):
    """Old: the copy of a posting that did not take a role's text held the role's text. New: each posting's copy holds
    the text of its own rows."""
    role_id = await role_with(posting(None, None, ext="1"), posting(None, None, ext="2"))
    async with db.session_factory()() as session:
        first, second = (await session.scalars(select(JobPosting).where(JobPosting.opportunity_id == role_id)
                                               .order_by(JobPosting.ext_id))).all()
        await hold.hold(session, first, hold.plain("code:text"), put=hold.Put(WHOLE, hold.KEEP), now=NOW)
        await hold.hold(session, second, hold.page(b"<html>a board's page</html>", "code:page"), now=NOW)
        await session.commit()
        first_id, second_id = first.id, second.id
    assert WHOLE.splitlines()[0] in (await _copy_text(first_id) or "")
    assert not await _copy_text(second_id), "the second posting's copy holds the text of its own rows, which carry none"


async def _store_listing(session, employer, text, *, now):
    listed = _posting(raw={"slug": "x-1", "name": "Programs Lead", "body": text}, ext_id="x-1", title="Programs Lead",
                      text=text)
    counts = dict.fromkeys(("seen", "new", "closed", "reopened"), 0)
    listing = type("L", (), {"postings": [listed], "truncated": False, "note": None, "asked": None})()
    await postings.store(session, OWNER, listing, source_id=employer.id, ats_name=EXAMPLE_SYSTEM, company="Acme",
                         now=now, counts=counts)
    return counts


async def test_a_listing_that_gives_text_keeps_it_in_the_raw_item_and_the_copy_and_never_the_column(js):
    """Old: the listing's text was set on the posting's column as well as in the item. New: the item and its copy."""
    async with db.session_factory()() as session:
        employer = await make_employer(session, "Acme")
        assert (await _store_listing(session, employer, WHOLE, now=SEEN))["new"] == 1
        (made,) = (await session.scalars(select(JobPosting))).all()
        (raw,) = (await session.scalars(select(RawPosting))).all()
        assert raw.text == WHOLE
        assert WHOLE.splitlines()[0] in (await session.scalar(select(CleansedPosting.text_clean)) or "")
        await _store_listing(session, employer, WHOLE, now=NOW)
        assert len((await session.scalars(select(RawPosting))).all()) == 1, "the same item again writes nothing"
        await _store_listing(session, employer, OTHER, now=LATER)
        rows = (await session.scalars(select(RawPosting).order_by(RawPosting.seq))).all()
        assert [r.text for r in rows] == [WHOLE, OTHER], "an item that says another text is a new row"


async def test_a_detail_answer_gives_the_posting_its_text_through_the_raw_row_and_the_copy(js):
    async with db.session_factory()() as session:
        employer = await make_employer(session, "Acme")
        made = make_posting(employer, "d-1")
        session.add(made)
        await session.flush()
        assert await postings.keep_detail(session, made, {"text": WHOLE}, NOW) is True
        await session.commit()
        posting_id = made.id
    assert [r.text for r in await _raw(posting_id)] == [WHOLE]
    assert WHOLE.splitlines()[0] in (await _copy_text(posting_id) or "")


# --- a role: the copy of its posting, or its own description ----------------------------------------------------------


async def test_a_role_given_a_text_a_posting_holds_names_that_posting_and_writes_no_description(js):
    """Old: the role's description was written, a second copy of the posting's text. New: the role names the posting
    whose copy holds the text; it keeps its date and its label."""
    role_id = await role_with(posting(None, None))
    assert await run(role_id, posting_text.Capture(WHOLE, None, False), NOW) == posting_text.FETCHED
    role, (row,), raw = await state(role_id)
    assert role.description is None and role.text_posting_id == row.id
    assert (role.description_at, role.description_from) == (NOW, None)
    assert [r.text for r in raw] == [WHOLE]
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        assert posting_text.has_text(role)
        assert WHOLE.splitlines()[0] in (await posting_text.held(session, role)).text
        assert await session.scalar(select(posting_text.role_has_text_sql()).where(Opportunity.id == role_id))


async def test_a_role_with_no_posting_to_hold_its_text_keeps_the_description(js):
    role_id = await role_with()
    assert await run(role_id, posting_text.Capture(WHOLE, None, False), NOW) == posting_text.FETCHED
    role, _, _ = await state(role_id)
    assert role.description == WHOLE.strip() and role.text_posting_id is None and role.description_at == NOW


async def test_a_role_whose_posting_has_no_whole_copy_keeps_the_text_as_its_description(js):
    """A posting named as the holder that has no copy (a text still only in a column, a copy not made) is no text a role
    names: the role keeps its own."""
    role_id = await role_with(posting(None, None))
    posting_id = await _posting_id(role_id)
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        await posting_text._keep(session, role, WHOLE, read_at=NOW, fill=False,
                                 holder=await session.get(JobPosting, posting_id))
        await session.commit()
    role, _, _ = await state(role_id)
    assert role.text_posting_id is None and role.description == WHOLE, "no copy holds it: the role has its own"


async def test_a_text_a_posting_already_holds_is_named_by_the_role_that_adopts_it(js):
    role_id = await role_with(posting(None, None))
    posting_id = await _posting_id(role_id)
    await _put(posting_id, WHOLE)
    assert await run(role_id, posting_text.FromPostings(), NOW) == posting_text.HELD
    role, _, _ = await state(role_id)
    assert role.description is None and role.text_posting_id == posting_id


async def test_a_role_made_from_a_posting_holding_its_text_in_a_copy_has_no_description(js):
    """Old: `make_roles` wrote the posting's text into the role's description. New: it names the posting."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        made = JobPosting(owner=OWNER, employer_id=uuid.uuid4(), ats=EXAMPLE_SYSTEM, ext_id="p1", company="Contoso",
                          title="Programs Director", match_key="contoso|programs director", location="Remote",
                          work_mode="remote", url="https://jobs.example.test/1", first_seen=SEEN, last_seen=SEEN,
                          filtered_at=SEEN, route="roles", links=[])
        session.add(made)
        await session.flush()
        await hold.hold(session, made, hold.plain("code:text"), put=hold.Put(WHOLE, SEEN), now=SEEN)
        assert await role_from_posting.make_roles(session, OWNER) == 1
        role = (await session.scalars(select(Opportunity))).one()
        assert (role.description, role.text_posting_id) == (None, made.id)
        assert role.description_at is not None and posting_text.has_text(role)


async def test_a_role_made_from_a_posting_with_a_snippet_only_has_no_text_at_all(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        made = JobPosting(owner=OWNER, employer_id=uuid.uuid4(), ats=EXAMPLE_SYSTEM, ext_id="p1", company="Contoso",
                          title="Programs Director", match_key="contoso|programs director", location="Remote",
                          work_mode="remote", url="https://jobs.example.test/1", first_seen=SEEN, last_seen=SEEN,
                          filtered_at=SEEN, route="roles", links=[])
        session.add(made)
        await session.flush()
        await hold.hold(session, made, hold.plain("code:text"), put=hold.Put("Programs Director", SEEN), now=SEEN)
        assert await role_from_posting.make_roles(session, OWNER) == 1
        role = (await session.scalars(select(Opportunity))).one()
        assert (role.description, role.text_posting_id, role.description_at) == (None, None, None)


async def test_a_role_the_scouts_round_stores_from_a_posting_that_holds_its_text_names_that_posting(js):
    """Old: the stored role's description was the posting's text. New: it names the posting whose whole copy has it."""
    key = "contoso|programs director"
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        made = JobPosting(owner=OWNER, employer_id=uuid.uuid4(), ats=EXAMPLE_SYSTEM, ext_id="s1", company="Contoso",
                          title="Programs Director", match_key=key, location="Remote", work_mode="remote",
                          url="https://jobs.example.test/s1", first_seen=SEEN, last_seen=SEEN, links=[])
        session.add(made)
        await session.flush()
        await hold.hold(session, made, hold.plain("code:text"), put=hold.Put(WHOLE, SEEN), now=SEEN)
        run = SearchRun(owner=OWNER, reported=[{"company": "Contoso", "title": "Programs Director", "fit": 3,
                                                "url": "https://jobs.example.test/s1", "work_mode": "remote",
                                                "location": "Remote"}])
        session.add(run)
        await session.flush()
        data = {"owner": OWNER, "run": str(run.id), "fresh": {"roles": [{"key": key}]},
                "verdicts": [{"key": key, "keep": True, "fit": 3}]}
        assert (await actions.store(session, None, data))["kept"] == 1
        role = (await session.scalars(select(Opportunity))).one()
        assert (role.description, role.text_posting_id) == (None, made.id) and role.description_at is not None
        assert (await posting_text.own_text(session, role)).startswith(WHOLE.splitlines()[0])


# --- a role imported or reported: the posting's text is the role's description's --------------------------------------


async def test_the_posting_of_a_reported_role_holds_the_roles_description_in_its_row_and_copy_only(js):
    role_id = await role_with()
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        values = {"id": role.id, "owner": OWNER, "company": role.company, "title": role.title,
                  "match_key": role.match_key, "description": WHOLE, "description_at": SEEN,
                  "url": "https://jobs.example.test/9"}
        made = await role_postings.log_reported(session, values, SEEN)
        assert made.detail_at == SEEN
        await session.commit()
        posting_id = made.id
    assert [r.text for r in await _raw(posting_id)] == [WHOLE]
    assert WHOLE.splitlines()[0] in (await _copy_text(posting_id) or "")


# --- a job the owner added by its link --------------------------------------------------------------------------------


async def test_naming_an_added_link_keeps_a_raw_row_and_its_copy_in_the_same_turn(js):
    """Old: the text was set on the posting's column and no copy was made until a later pass. New: a raw row and the
    copy that follows, with the name."""
    async with db.session_factory()() as session:
        posting_row = JobPosting(owner=OWNER, employer_id=uuid.uuid4(), ats=ats.OWNER, ext_id="added-1",
                                 company=ADDED_LINK, title="jobs.example.test/jobs/1", match_key="added-1",
                                 url="https://jobs.example.test/jobs/1", first_seen=SEEN, last_seen=SEEN, links=[])
        session.add(posting_row)
        await session.flush()
        named = await add_link.name_posting(session, posting_row, {"title": "Programs Lead", "company": "Fabrikam",
                                                                   "text": WHOLE}, NOW)
        await session.commit()
        posting_id = posting_row.id
    assert named is True
    async with db.session_factory()() as session:
        row = await session.get(JobPosting, posting_id)
        assert (row.title, row.company, row.detail_at) == ("Programs Lead", "Fabrikam", NOW)
    assert [r.text for r in await _raw(posting_id)] == [WHOLE]
    assert WHOLE.splitlines()[0] in (await _copy_text(posting_id) or "")


async def test_naming_an_added_link_with_no_whole_text_keeps_no_row(js):
    async with db.session_factory()() as session:
        posting_row = JobPosting(owner=OWNER, employer_id=uuid.uuid4(), ats=ats.OWNER, ext_id="added-2",
                                 company=ADDED_LINK, title="jobs.example.test/jobs/2", match_key="added-2",
                                 url="https://jobs.example.test/jobs/2", first_seen=SEEN, last_seen=SEEN, links=[])
        session.add(posting_row)
        await session.flush()
        assert await add_link.name_posting(session, posting_row, {"title": "Programs Lead", "company": "Fabrikam",
                                                                  "text": "Hiring."}, NOW) is True
        await session.commit()
        posting_id = posting_row.id
    assert await _raw(posting_id) == []


# --- let go -----------------------------------------------------------------------------------------------------------


async def _let_go_world() -> tuple[uuid.UUID, uuid.UUID]:
    role_id = await role_with(posting(None, None))
    assert await run(role_id, posting_text.Capture(WHOLE, None, False), NOW) == posting_text.FETCHED
    return role_id, await _posting_id(role_id)


async def test_a_text_let_go_clears_the_postings_pointer_and_a_repair_or_a_rebuild_leaves_it_let_go(js, monkeypatch):
    role_id, posting_id = await _let_go_world()
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        await posting_text.let_go(session, role, await posting_text.own_text(session, role), now=LATER)
        await session.commit()
    role, (row,), _ = await state(role_id)
    assert (role.description, role.text_posting_id, row.current_cleansed_id) == (None, None, None)
    assert row.text_let_go_at == LATER
    async with db.session_factory()() as session:
        assert await raw_copies.repoint(session, OWNER) == 0, "the pointer's own repair skips a let-go posting"
        assert await posting_text.broken_pointers(session, OWNER) == []
        monkeypatch.setattr(cleanse, "CLEANER_VERSION", cleanse.CLEANER_VERSION + 1)
        mine = await session.get(JobPosting, posting_id)
        counts = await raw_copies.recleanse(session, OWNER, LATER + timedelta(hours=1),
                                            only={(mine.employer_id, mine.ext_id)})
        assert counts["rebuilt"] == 1
        await session.commit()
    assert await _copy_text(posting_id) is None, "a rebuilt copy is not pointed at while the let-go stands"
    async with db.session_factory()() as session:
        assert await raw_copies.repoint(session, OWNER) == 0


async def test_the_heal_gives_a_let_go_posting_to_no_role(js):
    role_id, posting_id = await _let_go_world()
    other = await role_with(posting(None, None, ext="2"), who="Initech")
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        await posting_text.let_go(session, role, await posting_text.own_text(session, role), now=LATER)
        second = await session.get(Opportunity, other)
        second.text_posting_id = posting_id  # another role names the posting that was let go
        await session.flush()
        healed = await posting_text.heal_pointers(session, OWNER, [other], LATER + timedelta(hours=1))
        await session.commit()
    assert (healed.let_go, healed.written, healed.repointed, healed.lost) == (1, 0, 0, [])
    second_role, _, _ = await state(other)
    assert second_role.description is None and second_role.text_posting_id is None


async def test_a_read_newer_than_the_let_go_lifts_it_and_the_text_comes_back_through_the_copy(js):
    role_id, posting_id = await _let_go_world()
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        await posting_text.let_go(session, role, await posting_text.own_text(session, role), now=LATER)
        await session.commit()
    assert await _put(posting_id, WHOLE, now=LATER - timedelta(hours=1), source=hold.plain("code:text")) == 0, (
        "the same bytes are not a new row")
    assert await _copy_text(posting_id) is None
    assert await _put(posting_id, OTHER, now=LATER + timedelta(hours=1)) == 1
    _, (row,), _ = await state(role_id)
    assert row.text_let_go_at is None, "a raw row newer than the let-go lifts it"
    assert OTHER.splitlines()[0] in (await _copy_text(posting_id) or "")
    async with db.session_factory()() as session:
        pairs = await role_postings.of_role_texts(session, await session.get(Opportunity, role_id))
        assert [OTHER.splitlines()[0] in words for _p, words in pairs] == [True]


# --- a role's text follows its posting's copy -------------------------------------------------------------------------


async def _named_role(status=stages.SECOND_IMPRESSION):
    """A researched role that names its posting for its text."""
    role_id = await role_with(posting(None, None), status=status)
    assert await run(role_id, posting_text.Capture(WHOLE, None, False), NOW) == posting_text.FETCHED
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        role.analysis_state, role.analysed_at, role.analysis = analysis.DONE, RESEARCHED, {"at": "x"}
        role.description_at = SEEN  # researched after the text was read
        await session.commit()
    return role_id, await _posting_id(role_id)


async def test_a_reread_that_changes_the_copy_settles_the_role_naming_the_posting_once(js):
    role_id, posting_id = await _named_role()
    assert await _put(posting_id, OTHER, now=LATER) == 1
    role, _, _ = await state(role_id)
    assert role.description is None and role.text_posting_id == posting_id
    assert role.description_at == LATER, "dated as a refreshed description was"
    assert role.analysis_state == analysis.WAITING, "and its research is of other words: queued again"


async def test_a_reread_that_leaves_the_copys_text_as_it_was_wakes_nothing(js):
    role_id, posting_id = await _named_role()
    first = await _copy_text(posting_id)
    async with db.session_factory()() as session:
        row = await session.get(JobPosting, posting_id)
        # another row (an item that says no text), whose copy folds the same text in
        assert await hold.hold(session, row, hold.item({"title": "Programs Lead", "again": True}), now=LATER) == 1
        await session.commit()
    assert await _copy_text(posting_id) == first
    role, _, _ = await state(role_id)
    assert role.description_at == SEEN and role.analysis_state == analysis.DONE


async def test_a_role_at_ready_to_launch_keeps_its_research_when_its_postings_copy_changes(js):
    role_id, posting_id = await _named_role(status=stages.READY_TO_LAUNCH)
    assert await _put(posting_id, OTHER, now=LATER) == 1
    role, _, _ = await state(role_id)
    assert role.text_posting_id == posting_id and role.description_at == SEEN
    assert role.analysis_state == analysis.DONE, "not re-analysed for this alone"


# --- the writers that were left out -----------------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["postings/hold.py", "postings/index.py", "browser/reader.py", "browser/add_link.py",
                                  "postings/repairs.py", "postings/role_postings.py", "employers/records.py"])
def test_no_writer_sets_a_postings_text_column_any_more(path):
    """The column is read as a fallback until the clear; the one thing that still writes it is `let_go`, which clears
    it (and the bridges, which copy a column into a raw row)."""
    import ast
    from pathlib import Path

    tree = ast.parse((Path(__file__).parents[2] / "app" / "jobsearch" / path).read_text(encoding="utf8"))
    writes = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == "text"
              and isinstance(n.ctx, ast.Store) and ast.unparse(n.value) in {"posting", "kept", "twin", "p", "row"}]
    assert writes == [], f"{path} writes a posting's text column"


def test_the_posting_of_a_role_is_a_row_in_the_same_turn_as_the_text_it_was_given():
    """`posting_of` builds the posting with no text: its text is `put_of`'s, put with the raw row by `hold`."""
    made = role_postings.posting_of(
        {"id": uuid.uuid4(), "owner": OWNER, "company": "Contoso", "title": "Lead", "match_key": "contoso|lead",
         "description": WHOLE, "description_at": SEEN}, ats.SCOUT, NOW)
    assert made.detail_at == SEEN
    put = role_postings.put_of({"description": f"  {WHOLE}  "})
    assert put is not None and put.text == WHOLE and put.detail_at is hold.KEEP
    assert role_postings.put_of({"description": None}) is None
