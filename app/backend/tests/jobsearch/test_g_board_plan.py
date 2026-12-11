"""Lane g-board-plan (app 2.58.5, the owner, 2026-12-08, bug-hunt findings 20 and 22). A board of a job system read only
in the page browser keeps the page loads its read made, so the next night's plan is not stuck on a stale count
(docs/PRD.md 28.17); a page read that stopped at the board's own share of the night is kept and not judged against the
recipe's recent median (29.x). Every host, title and number is made up."""

from types import SimpleNamespace

from sqlalchemy import select

from app import db
from app.jobsearch import adapters
from app.jobsearch.browser.recipes import page_run
from app.jobsearch.models import ReadGroup
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import site_reads
from tests.jobsearch import test_person_read as base
from tests.jobsearch.test_person_read import Adapter, _fetch, _marked, _target
from tests.support import EXAMPLE_SYSTEM, OWNER

world = base.world


async def test_a_page_only_systems_boards_keep_their_page_loads_and_boards_for_the_next_plan(js, monkeypatch, world):
    """Old: only plain requests were counted, so a page-read group stored nothing and its stored count stayed whatever
    an older night left (50), with no per-board figure. New: the loads of a visit are the group's requests and the board
    is counted, so the plan's per-board figure comes from them (PRD 28.17, 2.58.5)."""
    adapter = Adapter(page_only=True)
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    await _target("Director of Programs")
    async with db.session_factory()() as session:
        await _marked(session, adapter, marked=False)
        await postings.refresh(session, OWNER, _fetch(), now=base.NIGHT)
        await session.commit()
    async with db.session_factory()() as session:
        rows = (await session.scalars(select(ReadGroup))).all()
    assert len(rows) == 1 and rows[0].last_boards == 1 and rows[0].last_requests >= 2


def test_a_page_read_cut_by_the_boards_own_share_is_not_judged_against_the_recipes_median():
    share = SimpleNamespace(truncated=True, refused=False, note=f"{page_run.SHARE_RAN_OUT}; 10 postings",
                            postings=[{"title": "t"}])
    assert site_reads._share_cut(None, share)
    whole = SimpleNamespace(truncated=False, refused=False, note="", postings=[{"title": "t"}])
    assert not site_reads._share_cut(None, whole)
    assert not site_reads._share_cut("an error", share)
