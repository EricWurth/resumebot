"""A record of every board read (3.0.0; the owner, 2026-12-09: "Yeah, add tools to measure this. do we track the last
time a board was read?"): one `js_board_reads` row per board a read finished, the door read `boards.reads` over them,
and the morning check that the boards unread longest went first. Made-up boards and rows; the rows are written with
plain SQL so the tests name no model."""

import uuid
from datetime import UTC, date, datetime, timedelta

import httpx
from sqlalchemy import select, text

from app import db
from app.jobsearch import adapters, ats
from app.jobsearch.adapters import Listing, _posting
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import groups
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.models import Employer
from app.jobsearch.owner_actions import runner
from app.jobsearch.postings import index as postings
from app.jobsearch.work import hours
from tests.support import EXAMPLE_SYSTEM, OWNER

NIGHT = datetime(2026, 11, 29, 17, 0, tzinfo=UTC)
DAY = date(2026, 11, 10)


def _fetch() -> Fetcher:
    return Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))), per_host_seconds=0)


def _listing(slug: str, n: int) -> Listing:
    return Listing([_posting(raw={"id": i}, ext_id=f"{slug}-{i}", title=f"Programs Role {i}", location="Remote",
                             work_mode="remote", url=f"https://boards.example.test/{slug}/{i}",
                             text="<p>Lead the programs team.</p>", posted="2026-11-28") for i in range(n)])


class Fake:
    def __init__(self, answers):
        self.answers = answers

    async def read(self, fetch, board):
        return self.answers[board["slug"]]

    async def detail(self, fetch, board, posting):
        return {}


async def _sql(sql: str, **params) -> list:
    async with db.session_factory()() as session:
        return list((await session.execute(text(sql), params)).all())


def _seed_row(session, *, system: str, day: date, days_unread: float | None, position: int,
              employer: uuid.UUID | None = None, read_s: float = 5.0, listed: int = 10, new: int = 1):
    at = datetime(day.year, day.month, day.day, 8, position, tzinfo=UTC).replace(tzinfo=None)
    return session.execute(text(
        "insert into js_board_reads (id, owner, employer_id, job_system, owner_day, started_at, ended_at, result, "
        "listed, new, closed, read_s, turn_wait_s, days_unread, position) values (:id, :owner, :e, :sys, :day, :at, "
        ":at, 'ok', :listed, :new, 0, :read_s, 0.5, :du, :pos)"),
        {"id": uuid.uuid4().hex, "owner": OWNER, "e": (employer or uuid.uuid4()).hex, "sys": system,
         "day": day.isoformat(), "at": at.isoformat(sep=" "), "listed": listed, "new": new, "read_s": read_s,
         "du": days_unread, "pos": position})


async def seed_day(system: str, day: date, days: list[float | None], **more) -> None:
    """One board per entry of `days`, read in that order (position 0, 1, ...)."""
    async with db.session_factory()() as session:
        for pos, du in enumerate(days):
            await _seed_row(session, system=system, day=day, days_unread=du, position=pos, **more)
        await session.commit()


async def test_a_board_read_writes_one_row_with_its_days_unread_and_its_place_in_the_order(js, monkeypatch):
    answers = {"a": _listing("a", 3), "b": _listing("b", 2), "c": _listing("c", 1)}
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Fake(answers)})
    monkeypatch.setattr(ats, "board_url", lambda system, board: f"https://jobs.example.test/{board['slug']}")
    ago = {"a": 5, "b": None, "c": 1}
    async with db.session_factory()() as session:
        for slug, days in ago.items():
            e = await employers.find_or_make(session, OWNER, f"Employer {slug}")
            e.ats, e.board = EXAMPLE_SYSTEM, {"slug": slug}
            e.fetched_at = None if days is None else NIGHT - timedelta(days=days)
        await session.commit()
    async with db.session_factory()() as session:
        await postings.refresh(session, OWNER, _fetch(), now=NIGHT)
        await session.commit()
    rows = await _sql("select r.days_unread, r.position, r.listed, r.new, r.job_system, r.owner_day, r.result, "
                      "r.employer_id from js_board_reads r")
    assert len(rows) == 3
    assert sorted(r[1] for r in rows) == [0, 1, 2]
    assert sorted(r[0] for r in rows if r[0] is not None) == [1.0, 5.0] and [r[0] for r in rows].count(None) == 1
    assert sorted(r[2] for r in rows) == [1, 2, 3] and sorted(r[3] for r in rows) == [1, 2, 3]
    assert {r[4] for r in rows} == {groups.group_of(EXAMPLE_SYSTEM, None)} and {r[6] for r in rows} == {"ok"}
    assert {str(r[5]) for r in rows} == {hours.day_of(NIGHT).isoformat()}
    async with db.session_factory()() as session:
        known = {str(i) for i in (await session.scalars(select(Employer.id))).all()}
    assert {str(uuid.UUID(r[7])) for r in rows} == known


async def test_the_door_read_computes_the_rank_correlation_of_a_seeded_day(js):
    await seed_day("good", DAY, [10, 8, 6, 4, 2, 1])  # the longest unread went first
    await seed_day("bad", DAY, [1, 2, 4, 6, 8, 10])  # the shortest went first
    async with db.session_factory()() as session:
        got = (await runner.read(session, OWNER, "boards.reads", {"days": 3650}))["result"]
    by = {o["job_system"]: o for o in got["orderings"]}
    assert by["good"]["rank_correlation"] == -1.0 and by["good"]["longest_unread_half_first_share"] == 1.0
    assert by["bad"]["rank_correlation"] == 1.0 and by["bad"]["longest_unread_half_first_share"] == 0.0
    assert by["good"]["boards"] == 6 and by["good"]["day"] == DAY.isoformat()
    assert len(got["reads"]) == 12


async def test_the_door_read_lists_the_biggest_reads_with_their_new_share(js):
    await seed_day("one", DAY, [3, 2], read_s=400.0, listed=200, new=50)
    await seed_day("two", DAY, [3, 2], read_s=2.0, listed=10, new=0)
    async with db.session_factory()() as session:
        got = (await runner.read(session, OWNER, "boards.reads", {"days": 3650}))["result"]
    top = got["biggest"][0]
    assert top["read_s"] == 400.0 and top["listed"] == 200 and top["new"] == 50 and top["new_share"] == 0.25


async def test_a_later_read_of_the_same_day_places_its_boards_after_the_ones_already_read(js, monkeypatch):
    answers = {s: _listing(s, 1) for s in "abcd"}
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Fake(answers)})
    monkeypatch.setattr(ats, "board_url", lambda system, board: f"https://jobs.example.test/{board['slug']}")
    async with db.session_factory()() as session:
        for slug in answers:
            e = await employers.find_or_make(session, OWNER, f"Employer {slug}")
            e.ats, e.board = EXAMPLE_SYSTEM, {"slug": slug}
        await session.commit()
    for slugs in ("ab", "cd"):  # two blocks of one day, each reading two of the four boards
        async with db.session_factory()() as session:
            only = [e for e in (await session.scalars(select(Employer))).all() if e.board["slug"] in slugs]
            await postings.refresh(session, OWNER, _fetch(), now=NIGHT, only=only)
            await session.commit()
    rows = await _sql("select r.position from js_board_reads r")
    assert sorted(r[0] for r in rows) == [0, 1, 2, 3]  # one place each in the day's order, none numbered again from 0


# --- a recipe site's read is recorded like an employer board's (3.1.2, PRD 28.17a) ---


async def _recipe_sites(n: int) -> None:
    from app.sites.models import Site, SiteRecipe

    async with db.session_factory()() as session:
        for i in range(n):
            site = Site(owner=OWNER, url=f"https://careers{i}.example.test/jobs", kind="job_board", read_by="app",
                        created_at=NIGHT - timedelta(days=3))
            session.add(site)
            await session.flush()
            session.add(SiteRecipe(
                owner=OWNER, site_id=site.id, version=1, state="live", created_at=NIGHT,
                recipe={"kind": "request", "url": f"https://careers{i}.example.test/api", "method": "GET",
                        "list": "jobs", "map": {"ext_id": "id", "title": "title", "url": "url"}}))
        await session.commit()


async def _read_recipe_sites(monkeypatch) -> None:
    from app.jobsearch.browser.recipes import live as recipe_live
    from app.jobsearch.postings import site_reads
    from app.sites import skills

    async def answer(_fetch, recipe, **_kw):
        return _listing("r", 2)

    async def nothing(*_a, **_kw):
        return 0

    monkeypatch.setattr(skills, "run_recipe", answer)
    monkeypatch.setattr(recipe_live, "with_details", nothing)
    async with db.session_factory()() as session:
        _built_in, reads = await site_reads.plan(session, OWNER, [])
        await site_reads.refresh(session, OWNER, _fetch(), reads, NIGHT)
        await session.commit()


async def test_a_recipe_site_read_writes_one_row_with_the_fields_of_an_index_read(js, monkeypatch):
    await _recipe_sites(2)
    await _read_recipe_sites(monkeypatch)
    rows = await _sql("select r.days_unread, r.position, r.listed, r.owner_day, r.result, r.employer_id, "
                      "r.job_system from js_board_reads r")
    assert len(rows) == 2
    assert [r[1] for r in rows] == [0, 0]  # each in its own host group, first in it
    assert [r[0] for r in rows] == [None, None]  # never read: no days unread
    assert {r[2] for r in rows} == {2} and {r[4] for r in rows} == {"ok"}
    assert {str(r[3]) for r in rows} == {hours.day_of(NIGHT).isoformat()}
    assert len({r[5] for r in rows}) == 2 and len({r[6] for r in rows}) == 2


async def test_a_second_recipe_read_of_the_day_goes_on_after_the_seats_already_taken(js, monkeypatch):
    await _recipe_sites(1)
    await _read_recipe_sites(monkeypatch)
    await _read_recipe_sites(monkeypatch)  # the same site, the same day (a later block)
    rows = await _sql("select r.position from js_board_reads r")
    assert sorted(r[0] for r in rows) == [0, 1], "the second read is the group's second seat, not 0 again"


async def test_a_failure_to_save_a_recipe_sites_row_never_fails_the_read(js, monkeypatch):
    from app.jobsearch.postings import board_log

    def broken(*_a, **_kw):
        raise RuntimeError("no rows today")

    await _recipe_sites(1)
    real = board_log.save

    async def saving(session, owner, rows):
        monkeypatch.setattr(board_log, "BoardRead", broken)
        await real(session, owner, rows)

    monkeypatch.setattr(board_log, "save", saving)
    await _read_recipe_sites(monkeypatch)  # raises nothing
    assert await _sql("select count(*) from js_board_reads") == [(0,)]
