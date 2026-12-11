"""A board's visit is entered once for the board and logs one `board.visit` line for each results page it walks (the
night of 2026-12-03 showed 31 such lines four seconds apart for one board, which read as a repeat). The lines are the
pages of one walk, each listing rows the earlier pages did not: a page whose rows all hold their text opens no tab, and
the board is neither visited again nor offered again. A fake page browser: no network, no sleeps."""

import logging

from sqlalchemy import select

from app import db
from app.jobsearch.browser.recipes import page_run as page_recipe
from app.jobsearch.fetch import polite
from app.jobsearch.models import Employer
from app.jobsearch.postings import site_reads
from tests.builders import browser_world
from tests.jobsearch.test_one_visit import NOW, World, reset  # noqa: F401  (reset: the autouse fixture)
from tests.jobsearch.test_page_recipes import _live_site, row
from tests.support import OWNER

PAGES, PER_PAGE = 6, 3


def _pages() -> list[list[tuple]]:
    return [[row(p * PER_PAGE + n) for n in range(1, PER_PAGE + 1)] for p in range(PAGES)]


def _lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("board.visit")]


async def test_a_board_whose_rows_all_hold_text_is_walked_once_with_a_line_for_each_page_and_nothing_opened(
        monkeypatch, caplog):
    world = World(monkeypatch, [])
    world.listing.results = {"": _pages()}
    world.known = {f"/job/{p * PER_PAGE + n}" for p in range(PAGES) for n in range(1, PER_PAGE + 1)}
    with caplog.at_level(logging.INFO, logger="app.night"):
        await world.run()
    lines = _lines(caplog)
    assert len(lines) == PAGES, "one line for each results page of the one walk"
    assert all("listed=3" in ln and "to_open=0" in ln and "tabs=" not in ln.replace("tabs=0", "") for ln in lines)
    assert world.driver.clicks == [] and world.driver.by_address == []
    asked = [i for batch in world.known_asked for i in batch]
    assert len(asked) == len(set(asked)) == PAGES * PER_PAGE, "no posting was looked at twice: the pages are distinct"


async def test_a_visit_that_opens_nothing_still_settles_the_board_and_it_is_not_read_again_in_the_same_hour(
        js, monkeypatch, caplog):
    await browser_world(extra_sites=False)
    await _live_site(employer=True)
    world = World(monkeypatch, [])
    world.listing.results = {"": _pages()}
    runs: list[int] = []
    real = page_recipe.run

    async def counted(*args, **kwargs):
        runs.append(1)
        return await real(*args, **kwargs)

    monkeypatch.setattr(page_recipe, "run", counted)
    monkeypatch.setattr(site_reads, "_known_text", lambda owner, source, link=None: _all_known)

    async with db.session_factory()() as session:
        _built_in, reads = await site_reads.plan(session, OWNER, [])
        fetch = polite.Fetcher()
        try:
            with caplog.at_level(logging.INFO, logger="app.night"):
                await site_reads.refresh(session, OWNER, fetch, reads, NOW)
        finally:
            await fetch.close()
        await session.commit()
    assert len(runs) == 1, "the board is visited once for its turn"
    assert len(_lines(caplog)) == PAGES
    async with db.session_factory()() as session:
        employer = (await session.scalars(select(Employer))).one()
        assert employer.fetched_at is not None, "nothing new was stored and the board is settled all the same"
        _built_in, again = await site_reads.plan(session, OWNER, [])
    assert all(r.employer is None or r.employer.fetched_at is not None for r in again)


async def _all_known(ids):
    return set(ids)
