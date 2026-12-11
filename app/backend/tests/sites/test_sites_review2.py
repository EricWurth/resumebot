"""Deep review 2 (2026-12-07), the site-learning lane: what the seed, the monthly look-again, the project queue, the
recording requests, `skill.try` and `site.learn` do with sites that cannot be settled, are gated, avoided or off. Every
name and host is made up and nothing here reaches the network."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser.recipes import record as recipe_record
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import host_stops, polite
from app.jobsearch.models import ParseJob
from app.jobsearch.work import engine_asks, engine_calls
from app.sites import auto_watch, autostart, read_probe, terms_read, watch_record, where
from app.sites import tools as site_tools
from app.sites.models import AVOID, Site, SiteRecipe, SiteRecording
from app.timeutil import utc_now
from tests.employer_builders import make_employer, make_site
from tests.jobsearch.test_inbox_quality import _fetcher
from tests.sites.builders import SYSTEM_A, board_link, board_of
from tests.sites.test_auto_watch import _employer, _role
from tests.sites.test_retire_sites import _seeded
from tests.sites.test_site_tools import _recipe, _use, _world, mcp_server, plan, start
from tests.support import OWNER, load_profile, save_settings


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(engine_asks, "TERMS_POLL_S", 0.01)


def _page(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/robots.txt":
        return httpx.Response(200, text="")
    return httpx.Response(200, html="<html><title>Jobs</title><body>" + "Open roles. " * 200 + "</body></html>")


# --- item 14 and 80: a stale site that cannot be settled -------------------------------------------------------------


async def test_a_stale_retired_site_on_an_avoided_host_does_not_raise_and_stays_off(js):
    async with db.session_factory()() as session:
        employer, site = await _seeded(session)
        employer.ats, employer.board, employer.board_url, employer.careers_url = None, {}, None, None
        await session.flush()
        await where.seed_employer_sites(session, OWNER)
        await where.add(session, OWNER, board_link(SYSTEM_A, "acme2"), list_name=AVOID)
        employer.ats, employer.board, employer.board_url = SYSTEM_A, board_of("acme2"), board_link(SYSTEM_A, "acme2")
        await session.flush()
        await where.seed_employer_sites(session, OWNER)  # raised OnTheOtherList before
        assert (site.on, site.off_note) == (False, where.RETIRED_NOTE)


async def test_a_retired_site_whose_employer_has_no_address_is_not_listed_as_stale_again(js):
    async with db.session_factory()() as session:
        employer, site = await _seeded(session)
        employer.ats, employer.board, employer.board_url, employer.careers_url = None, {}, None, None
        await session.flush()
        await where.seed_employer_sites(session, OWNER)
        assert site.off_note == where.RETIRED_NOTE
        await session.commit()
        async with db.read_session_factory()() as reader:
            assert await where._stale_sites(reader, OWNER) == []


async def test_a_stale_site_that_holds_a_skill_of_its_own_is_not_listed_every_seed(js):
    from app.sites.models import Project

    async with db.session_factory()() as session:
        employer, site = await _seeded(session)
        session.add(Project(owner=OWNER, site_id=site.id, title="Read it", outcome="Read it", created_by="you"))
        employer.board, employer.board_url = board_of("acme2"), board_link(SYSTEM_A, "acme2")
        await session.commit()
        async with db.read_session_factory()() as reader:
            assert await where._stale_sites(reader, OWNER) == [], "reaim_sites leaves a site with a project alone"


# --- item 13, 77, 78: the monthly look-again ------------------------------------------------------------------------


async def _off_sites(session, *names, gated=(), ages=None) -> dict[str, Site]:
    await load_profile(session, OWNER)
    out = {}
    for name in names:
        employer = await make_employer(session, f"Co {name}")
        employer.gated = name in gated
        site = make_site(employer, f"https://{name}.example.test/jobs", on=False, off_by="app",
                         off_note="it asks not to be read",
                         off_at=utc_now() - timedelta(days=(ages or {}).get(name, 40)))
        session.add(site)
        out[name] = site
    await session.flush()
    return out


async def test_the_look_again_keeps_the_owners_watch_record(js):
    async with db.session_factory()() as session:
        sites = await _off_sites(session, "open")
        employer = await session.get(employers.Employer, sites["open"].employer_id)
        watch_record.note(employer, watch_record.BY_OWNER)
        fetch = _fetcher(_page)
        try:
            assert await read_probe.recheck_unreadable(session, OWNER, fetch) == 1
        finally:
            await fetch.close()
        assert watch_record.set_by(employer) == watch_record.BY_OWNER, "a runbook's switch is nobody's word"


async def test_the_look_again_asks_nothing_of_an_avoided_host_or_a_gated_employers_site(js):
    async with db.session_factory()() as session:
        sites = await _off_sites(session, "avoided", "gated", "fine", gated=("gated",))
        await where.add(session, OWNER, "https://avoided.example.test", list_name=AVOID)
        asked: list[str] = []

        def handle(request: httpx.Request) -> httpx.Response:
            asked.append(request.url.host)
            return _page(request)

        fetch = _fetcher(handle)
        try:
            await read_probe.recheck_unreadable(session, OWNER, fetch)
        finally:
            await fetch.close()
        assert set(asked) == {"fine.example.test"}, asked
        assert sites["avoided"].on is False and sites["gated"].on is False


async def test_the_look_again_skips_a_host_that_is_stopped_so_the_others_are_looked_at(js, monkeypatch):
    async with db.session_factory()() as session:
        await _off_sites(session, "stopped", "fine", ages={"stopped": 90})  # the stopped one is longest unchecked
        await session.commit()
    await save_settings(OWNER, rechecks_a_night=1)
    monkeypatch.setattr(host_stops, "stopped_reason", lambda host, now=None: "refused" if "stopped" in host else None)
    asked: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        return _page(request)

    async with db.session_factory()() as session:
        fetch = _fetcher(handle)
        try:
            assert await read_probe.recheck_unreadable(session, OWNER, fetch) == 1
        finally:
            await fetch.close()
    assert set(asked) == {"fine.example.test"}, "the stopped host did not take the night's only look"


# --- item 15, 16: which sites get a Claude project ------------------------------------------------------------------


async def test_a_gated_employers_site_gets_no_project(js):
    async with db.session_factory()() as session:
        employer = await make_employer(session, "Gated Co")
        employer.gated = True
        session.add(make_site(employer, "https://gated.example.test/jobs", on=True, read_by="app",
                              turned_on_at=utc_now()))
        await session.flush()
        assert await autostart.ensure_projects(session, OWNER, by_switch=True) == []


async def test_a_site_read_by_a_live_recorded_recipe_gets_no_project(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        employer = await make_employer(session, "Recipe Co")
        site = make_site(employer, "https://recipe.example.test/jobs", on=True, turned_on_at=utc_now())
        session.add(site)
        await session.flush()
        session.add(SiteRecipe(owner=OWNER, site_id=site.id, version=1, recipe={"kind": "request"},
                               state="live", created_at=datetime.now(UTC)))
        await session.flush()
        assert await autostart.ensure_projects(session, OWNER, by_switch=True) == []


# --- item 17: recording requests ------------------------------------------------------------------------------------


async def _requested(session, url: str, *, employer=None, **changes) -> Site:
    site = make_site(employer or await make_employer(session, f"Co {uuid.uuid4().hex[:6]}"), url, on=True,
                     turned_on_at=utc_now(), **changes)
    session.add(site)
    await session.flush()
    await recipe_record.request(session, OWNER, site, "repeat")
    return site


async def test_switching_a_site_off_closes_the_recording_requested_for_it(js):
    async with db.session_factory()() as session:
        site = await _requested(session, "https://rec.example.test/jobs")
        await where.switch(session, OWNER, site.id, False)
        rows = (await session.scalars(select(SiteRecording).where(SiteRecording.site_id == site.id))).all()
        assert [r.state for r in rows] == ["failed"]
        assert await recipe_record.wanted(session, OWNER) == []


async def test_a_gated_employers_site_and_an_avoided_host_are_asked_no_recording(js):
    async with db.session_factory()() as session:
        employer = await make_employer(session, "Gated Rec Co")
        employer.gated = True
        await _requested(session, "https://gated-rec.example.test/jobs", employer=employer)
        moved = await _requested(session, "https://moved.example.test/jobs")
        await _requested(session, "https://fine-rec.example.test/jobs")
        moved.list_name = AVOID  # the owner moved the host to the list of sites to avoid
        await session.flush()
        assert [w["site"] for w in await recipe_record.wanted(session, OWNER)] == ["fine-rec.example.test"]


# --- item 81: the watch plan ---------------------------------------------------------------------------------------


async def test_the_watch_plan_does_not_list_a_site_on_an_avoided_host_every_pass(js):
    async with db.session_factory()() as session:
        acme = await _employer(session, "Acme")
        await _role(session, acme)
        await where.seed_employer_sites(session, OWNER)
        await where.add(session, OWNER, "https://careers.acme.example.test", list_name=AVOID)
        await auto_watch.set_on(session, OWNER, True)
        assert await auto_watch.plan(session, OWNER) == []


# --- item 12: skill.try -------------------------------------------------------------------------------------------


async def test_a_first_refusal_in_skill_try_says_try_again_later_not_cannot_be_read(js, door, monkeypatch):
    _use(monkeypatch, _world())
    pid = await start()
    await plan(door, pid)
    held = (await mcp_server.task_next(door, pid))["task"]
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)

    async def refused(*_a, **_k):
        await host_stops.record_fetch_refusal("https://jobs.example.test/careers", 403, path="plain")
        raise polite.Refused("jobs.example.test refused the request (403)")

    monkeypatch.setattr(site_tools.skills, "run_recipe", refused)
    said = await mcp_server.skill_try(door, held["task_id"], _recipe())
    assert said["ok"] is False and "cannot_be_read" not in said["how_to_fix"], said
    assert "later" in said["how_to_fix"]
    host_stops.reset()


# --- item 66: site.learn does not hold the ask lane ----------------------------------------------------------------


async def test_a_site_learn_ask_posts_the_terms_job_and_returns_without_waiting_for_it(js, monkeypatch):
    knocked: list[str] = []

    async def ask(owner, site_id, fetch=None, now=None):
        async with db.session_factory()() as session:  # what `terms_read.ask` leaves: a waiting job
            site = await session.get(Site, site_id)
            page = terms_read.Page("https://board.example.test/terms", "Please be gentle.")
            await terms_read.queue(session, owner, site, page, datetime.now(UTC))
            await session.commit()
        return "queued"

    async def knock(run_id, reason="x"):
        knocked.append(run_id)  # the parse session is slow: the job stays waiting
        return True

    async def schedule_open(session, owner):
        return True

    monkeypatch.setattr(terms_read, "ask", ask)
    monkeypatch.setattr(engine_calls, "knock", knock)
    monkeypatch.setattr(engine_asks, "schedule_open", schedule_open)
    monkeypatch.setattr(engine_asks, "TERMS_WAIT_S", 60.0)
    async with db.session_factory()() as session:
        site = await where.add(session, OWNER, "https://board.example.test/jobs", read_by="app")
        site.added_by = where.OWNER_ADDED
        site_id = site.id
        await session.commit()

    async def learn() -> dict:
        async with db.session_factory()() as session:
            answer = await engine_asks._asks["site.learn"](session, OWNER, {"site_id": str(site_id)})
            await session.commit()
        return answer

    answer = await asyncio.wait_for(learn(), timeout=5)
    assert answer == {"learning": True, "why": None} and len(knocked) == 1
    async with db.read_session_factory()() as reader:
        job = await reader.scalar(select(ParseJob))
        assert job is not None and job.state not in ("done", "failed")
        assert [r.state for r in await reader.scalars(select(SiteRecording))] == ["requested"]
