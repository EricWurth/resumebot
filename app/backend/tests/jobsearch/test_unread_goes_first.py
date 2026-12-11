"""What the day's last ticked hour came before goes first the next day, whatever that day's random draw (CLAUDE.md, the
day; R-SCH-14 of the 2026-12-07 rule-coverage audit). `test_recipe_site_first_after_a_missed_day.py` holds one night
key for the recipe site; this holds the rule over many days for an employer's own board (a board never begun yesterday
leads; the weighted draw of test_board_order_nights.py covers the rest). Made-up boards; no network."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx

from app import db
from app.jobsearch import adapters
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.postings import index as postings
from app.sites import where
from tests.support import EXAMPLE_SYSTEM, NO_SCREEN, OWNER, PROFILE, load_profile

NOON = datetime(2026, 11, 24, 17, 0, tzinfo=UTC)


async def test_a_board_the_day_ended_before_is_read_first_on_every_following_day(js, monkeypatch):
    asked: list = []

    class Each:
        async def read(self, fetch, board):
            asked.append(board["slug"])
            return SimpleNamespace(postings=[], truncated=False, note=None)

    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Each()})
    start = datetime(2026, 11, 20, 3, 0, tzinfo=UTC)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria={**PROFILE["criteria"], **NO_SCREEN, "search_plan": ["manager"]})
        for name in ("Contoso", "Fabrikam", "Northwind"):
            e = await employers.find_or_make(session, OWNER, name)
            e.ats, e.board = EXAMPLE_SYSTEM, {"slug": name.lower()}
            e.board_url, e.check_directly = f"https://boards.example.test/{name.lower()}", True
        await where.seed_employer_sites(session, OWNER)
        await session.commit()
    fetch = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))),
                    per_host_seconds=0)
    for day in range(10):
        now = start + timedelta(days=day)
        async with db.session_factory()() as session:
            for name, ago in (("Contoso", timedelta(hours=2)), ("Fabrikam", timedelta(hours=30)),
                              ("Northwind", timedelta(hours=3))):
                e = await employers.find_or_make(session, OWNER, name)
                e.fetched_at = now - ago
            await session.commit()
        asked.clear()
        async with db.session_factory()() as session:
            await postings.refresh(session, OWNER, fetch, now=now)
            await session.commit()
        assert asked[0] == "fabrikam", f"day {day}: the board not begun in the last day leads"
