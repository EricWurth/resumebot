"""Deep review 2 (2.58.1), the skill-read lane: the known-text question is asked of the index's own link form, a
switched-off job system's employer is not read by a learned skill, a recipe's detail requests skip rows the place
rule rules out, and a read is judged cut from its own end (never from the clock when it is saved). Made-up hosts."""

import asyncio
import time
from datetime import UTC, datetime, timedelta

import httpx

from app import db
from app.jobsearch import adapters
from app.jobsearch.adapters._common import TIME_RAN_OUT, Listing, _posting, stopped_at
from app.jobsearch.browser.recipes import live as recipe_live
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import polite
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import Employer, JobPosting
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import site_reads
from app.jobsearch.profile import store as profile_store
from app.sites import skills
from app.sites.models import Site, SiteRecipe, SiteSkill
from tests.jobsearch.text_layers import enter_texts, holding
from tests.support import EXAMPLE_SYSTEM, OWNER, PROFILE, load_profile

NOW = datetime(2026, 12, 7, 1, 0, tzinfo=UTC)
HOST = "careers.example.test"
REQUEST = {"kind": "request", "url": f"https://{HOST}/api/jobs", "method": "GET", "list": "jobs",
           "map": {"ext_id": "id", "title": "title", "url": "url"}}


def _row(ext_id: str, title: str = "Programs Director", place: str = "Springdale", **more) -> dict:
    return _posting(ext_id=ext_id, title=title, location=place, url=f"https://{HOST}/job/{ext_id}", **more)


def _fetch() -> polite.Fetcher:
    return polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))),
                          per_host_seconds=0)


# --- item 5: the known-text question is asked of the index's link form ---


async def test_an_id_with_a_dropped_query_parameter_is_found_as_known(js):
    """The index keeps `ext_form` ids, so a card link with a tracking parameter was never found and its tab opened
    every night (deep review 2, item 5)."""
    kept = f"https://{HOST}/job/1"
    async with db.session_factory()() as session:
        employer = await employers.find_or_make(session, OWNER, "Initech")
        session.add(holding(JobPosting(
            owner=OWNER, employer_id=employer.id, ext_id=kept, company="Initech", title="Programs Director",
            match_key=match_key("Initech", "Programs Director"), first_seen=NOW, last_seen=NOW, links=[],
            ats="own_site", url=kept), "Five years of programs experience. " * 20))
        await enter_texts(session)
        await session.commit()
    known = site_reads._known_text(OWNER, employer.id)
    got = await known([f"{kept}?utm_source=card", f"https://{HOST}/job/2?utm_source=card"])
    assert got == {f"{kept}?utm_source=card"}, "found by the id as the visit asked it, and the other is not known"


async def test_a_path_form_id_with_a_dropped_query_parameter_is_found_as_known(js):
    """The page-recipe visit makes path-form ids (path and query); the index keeps them without the dropped
    parameters, given the posting's link (deep review 2, item 5, second look)."""
    kept = "/job/1"
    async with db.session_factory()() as session:
        employer = await employers.find_or_make(session, OWNER, "Initech")
        session.add(holding(JobPosting(
            owner=OWNER, employer_id=employer.id, ext_id=kept, company="Initech", title="Programs Director",
            match_key=match_key("Initech", "Programs Director"), first_seen=NOW, last_seen=NOW, links=[],
            ats="own_site", url=f"https://{HOST}{kept}"), "Five years of programs experience. " * 20))
        await enter_texts(session)
        await session.commit()
    known = site_reads._known_text(OWNER, employer.id, f"https://{HOST}/careers")
    asked = ["/job/1?locale=en_US", "/job/1?utm_source=card", "/job/2?locale=en_US"]
    assert await known(asked) == set(asked[:2])


# --- item 9: a learned skill does not read a switched-off job system's employer ---


async def _employer_site(name: str, *, recipe_row: bool) -> Employer:
    async with db.session_factory()() as session:
        employer = await employers.find_or_make(session, OWNER, name)
        site = Site(owner=OWNER, url=f"https://{name.lower()}.example.test/careers", kind="employer", read_by="app",
                    created_at=NOW - timedelta(days=1), employer_id=employer.id)
        session.add(site)
        await session.flush()
        if recipe_row:
            session.add(SiteRecipe(owner=OWNER, site_id=site.id, version=1, recipe=REQUEST, state="live",
                                   created_at=NOW))
        else:
            session.add(SiteSkill(owner=OWNER, site_id=site.id, version=1, recipe=REQUEST, created_at=NOW))
        await session.commit()
        return employer


async def test_an_employer_the_night_does_not_watch_is_not_read_by_a_learned_skill_a_watched_one_is(js):
    off = await _employer_site("Offsys", recipe_row=False)
    on = await _employer_site("Onsys", recipe_row=False)
    async with db.session_factory()() as session:
        _built_in, reads = await site_reads.plan(session, OWNER, [await session.get(Employer, on.id)])
    assert [r.employer.id for r in reads] == [on.id], f"only the watched employer is read, not {off.name}"


async def test_an_unwatched_employer_with_a_live_recipe_is_still_read_by_it(js):
    """The owner's rule: a live recipe is THE reader of its site (docs/PRD.md 29)."""
    live = await _employer_site("Livesys", recipe_row=True)
    async with db.session_factory()() as session:
        _built_in, reads = await site_reads.plan(session, OWNER, [])
    assert [r.employer.id for r in reads] == [live.id]


# --- item 29: a recipe's detail requests skip a row the place rule rules out ---


async def _gated_profile() -> None:
    gates = {"location": {"remote": {"on": True, "locations": ["United States"]},
                          "hybrid": {"on": True, "locations": ["Oakfield, OH"]},
                          "in_person": {"on": True, "locations": ["Oakfield, OH"]}}}
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await profile_store.save(session, OWNER, "gates", {**PROFILE["gates"], **gates}, by="test")
        await session.commit()


async def _board_site() -> None:
    async with db.session_factory()() as session:
        site = Site(owner=OWNER, url=f"https://{HOST}/jobs", kind="job_board", read_by="app",
                    created_at=NOW - timedelta(days=1))
        session.add(site)
        await session.flush()
        session.add(SiteRecipe(owner=OWNER, site_id=site.id, version=1, recipe=REQUEST, state="live", created_at=NOW))
        await session.commit()


async def _refresh(monkeypatch, listing: Listing, fetch: polite.Fetcher) -> dict:
    async def answer(_fetch, _recipe, **_kw):
        return listing

    monkeypatch.setattr(skills, "run_recipe", answer)
    async with db.session_factory()() as session:
        _built_in, reads = await site_reads.plan(session, OWNER, [])
        counts = await site_reads.refresh(session, OWNER, fetch, reads, NOW)
        await session.commit()
    return counts


async def test_an_out_of_place_row_takes_no_detail_request(js, monkeypatch):
    await _gated_profile()
    await _board_site()
    seen: list[list[str]] = []

    async def details(_session, _fetch, _row, listing, *_a, **_kw):
        seen.append([p["ext_id"] for p in listing.postings])
        return 0

    monkeypatch.setattr(recipe_live, "with_details", details)
    listing = Listing([_row("1", place="Budapest, Hungary"), _row("2", place="Oakfield, OH")])
    await _refresh(monkeypatch, listing, _fetch())
    assert seen == [["2"]], "the row abroad uses none of the night's detail requests"


# --- item 34: a read is judged cut from its own end ---


def _deadline_passes_after_the_read(fetch: polite.Fetcher) -> None:
    """The night's deadline passes as the read hands its answer back, before the board is saved."""
    fetch.deadline = time.monotonic() + 3600
    asyncio.get_running_loop().call_soon(setattr, fetch, "deadline", time.monotonic() - 1)


async def test_a_board_that_finished_before_the_deadline_but_is_saved_after_it_is_not_cut(js, monkeypatch):
    await _board_site()
    fetch = _fetch()
    fetch.deadline = time.monotonic() + 3600

    async def answer(_fetch, _recipe, **_kw):
        _deadline_passes_after_the_read(fetch)
        return Listing([_row("1")], truncated=True, note="read for 1 search terms: programs")

    async def nothing(*_a, **_kw):
        return 0

    monkeypatch.setattr(skills, "run_recipe", answer)
    monkeypatch.setattr(recipe_live, "with_details", nothing)
    async with db.session_factory()() as session:
        _built_in, reads = await site_reads.plan(session, OWNER, [])
        counts = await site_reads.refresh(session, OWNER, fetch, reads, NOW)
        await session.commit()
    assert (counts["cut"], counts["unread"]) == (0, 0), "its search was done: it is not read again in the next block"


async def test_an_employers_board_that_finished_before_the_deadline_but_is_saved_after_it_is_not_cut(js, monkeypatch):
    class Late:
        async def read(self, fetch, board):
            _deadline_passes_after_the_read(fetch)
            return Listing([_row("1")], truncated=True, note="read for 1 search terms: programs")

        async def detail(self, fetch, board, posting):
            return {}

    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Late()})
    async with db.session_factory()() as session:
        acme = await employers.find_or_make(session, OWNER, "Acme")
        acme.ats, acme.board = EXAMPLE_SYSTEM, {"slug": "acme"}
        await session.flush()
        fetch = _fetch()
        result = await postings.refresh(session, OWNER, fetch, now=NOW)
    assert result["cut"] == 0


async def test_a_read_that_stopped_for_the_nights_time_before_the_deadline_is_cut(js, monkeypatch):
    """A page read that stops FOR the time just ahead of the deadline says so in its note: it is cut, though the
    clock at its end is not yet past the deadline (deep review 2, item 34, second look)."""
    await _board_site()
    fetch = _fetch()
    fetch.deadline = time.monotonic() + 3600

    async def answer(_fetch, _recipe, **_kw):
        return Listing([_row("1")], truncated=True, note=stopped_at(1, TIME_RAN_OUT))

    async def nothing(*_a, **_kw):
        return 0

    monkeypatch.setattr(skills, "run_recipe", answer)
    monkeypatch.setattr(recipe_live, "with_details", nothing)
    async with db.session_factory()() as session:
        _built_in, reads = await site_reads.plan(session, OWNER, [])
        counts = await site_reads.refresh(session, OWNER, fetch, reads, NOW)
        await session.commit()
    assert counts["cut"] == 1, "it goes on in the day's next block"


async def test_a_board_refused_after_rows_is_not_counted_as_cut_by_the_nights_time(js, monkeypatch):
    """2.58.1, found on integration: a refusal after rows is left unjudged like a cut, but the night's `cut` count
    (boards the time cut) took it too. Old: cut 1. New: 0, the board still left out of the finished ones."""
    await _board_site()
    fetch = _fetch()
    fetch.deadline = time.monotonic() + 3600

    async def answer(_fetch, _recipe, **_kw):
        return Listing([_row("1")], truncated=True, refused=True, note="the site refused after one page")

    async def nothing(*_a, **_kw):
        return 0

    monkeypatch.setattr(skills, "run_recipe", answer)
    monkeypatch.setattr(recipe_live, "with_details", nothing)
    async with db.session_factory()() as session:
        _built_in, reads = await site_reads.plan(session, OWNER, [])
        counts = await site_reads.refresh(session, OWNER, fetch, reads, NOW)
        await session.commit()
    assert counts["cut"] == 0
