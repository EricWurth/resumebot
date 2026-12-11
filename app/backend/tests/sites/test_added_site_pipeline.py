"""What happens after the owner adds a site under Where to look (docs/PRD.md 29.11, 55.12): a site on a job system the
app reads is read at the night's read; a host a registry runbook covers is not learned; the engine's test of an added
site never meets the robots.txt rule of other hosts. Every host is made up (`example.test`); no network, no model."""

import uuid

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import adapters, ats
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.postings import site_reads
from app.jobsearch.work import engine_asks
from app.settings import settings
from app.sites import added, read_probe, registry, skills, where
from app.sites.models import Site, SiteRecording
from tests.support import EXAMPLE_SYSTEM, OWNER

BOARD_HOST = "board.example.test"


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(engine_asks, "TERMS_POLL_S", 0.0)
    monkeypatch.setattr(engine_asks, "TERMS_WAIT_S", 0.0)
    yield
    added.clear()


class Board:
    async def read(self, fetch, board):
        raise AssertionError("not read in these tests")


async def _added(url: str) -> uuid.UUID:
    async with db.session_factory()() as session:
        site = await where.add(session, OWNER, url, read_by="app")
        site_id = site.id
        await session.commit()
    return site_id


async def _learn(site_id: uuid.UUID) -> dict:
    async with db.session_factory()() as session:
        answer = await engine_asks._asks["site.learn"](session, OWNER, {"site_id": str(site_id)})
        await session.commit()
    return answer


async def test_a_site_added_on_a_job_system_the_app_reads_is_read_at_the_next_nights_read(js, monkeypatch):
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Board()})
    monkeypatch.setattr(skills, "ADAPTERS", {EXAMPLE_SYSTEM: Board()})
    site_id = await _added(ats.board_url(EXAMPLE_SYSTEM, {"slug": "umber"}))
    assert (await _learn(site_id))["why"] == "adapter"
    async with db.session_factory()() as session:
        employers, reads = await site_reads.plan(session, OWNER, [])
        assert employers == [] and [r.site.id for r in reads] == [site_id]
        assert reads[0].skill.recipe == {"kind": "adapter", "ats": EXAMPLE_SYSTEM, "board": {"slug": "umber"}}


async def test_a_second_ask_for_an_adapter_site_makes_no_second_skill(js, monkeypatch):
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Board()})
    monkeypatch.setattr(skills, "ADAPTERS", {EXAMPLE_SYSTEM: Board()})
    site_id = await _added(ats.board_url(EXAMPLE_SYSTEM, {"slug": "umber"}))
    await _learn(site_id)
    await _learn(site_id)
    async with db.session_factory()() as session:
        assert len(await skills.skills_of_site(session, site_id)) == 1


async def test_a_host_a_registry_runbook_covers_is_not_learned(js):
    host = next(r.hosts[0] for r in registry.current().runbooks if r.kind == "job_system" and r.key == EXAMPLE_SYSTEM)
    site_id = await _added(f"https://{host}/jobs")
    assert (await _learn(site_id)) == {"learning": False, "why": "runbook"}
    async with db.read_session_factory()() as reader:
        assert (await reader.scalars(select(SiteRecording).where(SiteRecording.site_id == site_id))).all() == []
        site = await reader.get(Site, site_id)
    assert site is not None and not site.polite, "its terms are not read either"


def test_the_page_does_not_ask_for_the_learning_of_a_host_a_runbook_covers(js):
    from app.jobsearch.routes import site as route

    host = next(r.hosts[0] for r in registry.current().runbooks if r.kind == "job_system" and r.key == EXAMPLE_SYSTEM)
    row = Site(owner=OWNER, url=f"https://{host}/jobs", kind="job_board", on=True, added_by="owner",
               list_name="search", read_by="app")
    assert route._learnable(row) is False
    assert route._learnable(Site(owner=OWNER, url=f"https://{BOARD_HOST}/jobs", kind="job_board", on=True,
                                 added_by="owner", list_name="search", read_by="app")) is True


@pytest.mark.usefixtures("map_window_open")
async def test_the_engines_test_of_an_added_site_knows_the_host_even_before_its_overlay_was_rebuilt(js, monkeypatch):
    """The engine hears of a new site by a datagram that rebuilds the overlay beside the ask; the ask must not depend on
    which comes first, or a Disallow in robots.txt would send an added site to the browser (docs/PRD.md 29.11)."""
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        return httpx.Response(200, text="<html><body>" + "Open roles. " * 200 + "</body></html>")

    monkeypatch.setattr(read_probe, "make_fetcher", lambda: Fetcher(
        httpx.AsyncClient(transport=httpx.MockTransport(answer), follow_redirects=True), per_host_seconds=0))
    async with db.session_factory()() as session:
        site = await where.add(session, OWNER, f"https://{BOARD_HOST}/jobs", read_by="auto")
        site_id = site.id
        await session.commit()
    monkeypatch.setattr(settings, "owner", OWNER)
    added.clear()  # the overlay has not heard of it yet
    assert not added.has(BOARD_HOST)
    async with db.session_factory()() as session:
        done = await engine_asks._asks["site.probe"](session, OWNER, {"site_id": str(site_id)})
        await session.commit()
    assert done["read"] == "app", done["note"]
    assert read_probe.ROBOTS_NOTE != done["note"]
