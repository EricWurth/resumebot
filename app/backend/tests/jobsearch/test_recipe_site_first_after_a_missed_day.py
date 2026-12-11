"""A site the day's last ticked hour came before is not begun and goes first the next day (CLAUDE.md, the day: the
2026-12-07 rule-coverage audit, R-SCH-14). Recipe sites carry no employer row, so their last begun read is the newest
entry of the live recipe's health. Made-up boards and sites; no network."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx

from app import db
from app.jobsearch import adapters
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import groups
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import site_reads
from app.sites import where
from tests.support import EXAMPLE_SYSTEM, NO_SCREEN, OWNER, PROFILE, load_profile

NOON = datetime(2026, 11, 24, 17, 0, tzinfo=UTC)


def _recipe_site(name: str, read_days_ago: float | None):
    health = [] if read_days_ago is None else [{"at": (NOON - timedelta(days=read_days_ago)).isoformat(), "rows": 5}]
    return site_reads.SiteRead(SimpleNamespace(url=f"https://{name}.example.test/jobs", id=name),
                               SimpleNamespace(recipe={"kind": "page"}, health=health), None, group="g")


def test_a_recipe_site_not_begun_yesterday_goes_before_one_read_yesterday(monkeypatch):
    monkeypatch.setattr(site_reads, "datetime", SimpleNamespace(now=lambda tz=None: NOON))
    for k in range(60):
        missed = _recipe_site("missed", 3)  # its last day's read never began: the last begun read is 3 days old
        yesterday = _recipe_site("yesterday", 1)
        out = site_reads.ordered(groups.Night(f"k{k}"), [yesterday, missed])
        assert out[0] is missed, f"night k{k}"


def test_a_recipe_site_never_read_goes_before_one_read_yesterday(monkeypatch):
    monkeypatch.setattr(site_reads, "datetime", SimpleNamespace(now=lambda tz=None: NOON))
    for k in range(60):
        never, yesterday = _recipe_site("never", None), _recipe_site("yesterday", 1)
        assert site_reads.ordered(groups.Night(f"k{k}"), [yesterday, never])[0] is never


def test_a_skill_site_with_no_health_keeps_the_nights_random_order(monkeypatch):
    """A site read by a skill (no health column, no employer) was never "left unread": it is ordered as before."""
    monkeypatch.setattr(site_reads, "datetime", SimpleNamespace(now=lambda tz=None: NOON))
    firsts = set()
    for k in range(80):
        skill_site = site_reads.SiteRead(SimpleNamespace(url="https://skill.example.test/jobs", id="skill"),
                                         SimpleNamespace(recipe={"kind": "page"}), None, group="g")
        others = [_recipe_site(f"s{i}", 1) for i in range(3)]
        firsts.add(site_reads.ordered(groups.Night(f"k{k}"), [skill_site, *others])[0].site.id)
    assert len(firsts) == 4


def test_recipe_sites_all_read_yesterday_keep_the_nights_random_order(monkeypatch):
    monkeypatch.setattr(site_reads, "datetime", SimpleNamespace(now=lambda tz=None: NOON))
    firsts = set()
    for k in range(80):
        sites = [_recipe_site(f"s{i}", 1) for i in range(4)]
        firsts.add(site_reads.ordered(groups.Night(f"k{k}"), sites)[0].site.id)
    assert len(firsts) == 4


async def test_a_board_the_day_ended_before_is_read_first_the_next_day(js, monkeypatch):
    asked: list = []

    class Each:
        async def read(self, fetch, board):
            asked.append(board["slug"])
            return SimpleNamespace(postings=[], truncated=False, note=None)

    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Each()})
    now = datetime.now(UTC)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria={**PROFILE["criteria"], **NO_SCREEN, "search_plan": ["manager"]})
        for name, ago in (("Contoso", timedelta(hours=2)), ("Fabrikam", timedelta(hours=30)),
                          ("Northwind", timedelta(hours=3))):
            e = await employers.find_or_make(session, OWNER, name)
            e.ats, e.board = EXAMPLE_SYSTEM, {"slug": name.lower()}
            e.board_url, e.check_directly, e.fetched_at = f"https://boards.example.test/{name.lower()}", True, now - ago
        await where.seed_employer_sites(session, OWNER)
        await session.commit()
    fetch = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))),
                    per_host_seconds=0)
    async with db.session_factory()() as session:
        await postings.refresh(session, OWNER, fetch)
        await session.commit()
    assert asked[0] == "fabrikam", "the board not begun in the last day leads, whatever the night's draw"
