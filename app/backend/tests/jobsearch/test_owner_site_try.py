"""The owner's `sites.try_read` and `sites.sample` actions (docs/PRD.md path 50.5): a dry run
changes nothing, a stopped host is refused in words and never read, each reader kind goes to its own reader, a request
recipe's read stores its postings, and the sample takes the biggest site of each group and skips the stopped ones.
Made-up sites; the readers are fakes or a mock transport; no network, no browser, no sleeping."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select

from app import db
from app import settings as app_settings
from app.jobsearch.fetch import groups, polite
from app.jobsearch.models import BrowserDomain, Employer, JobPosting
from app.jobsearch.owner_actions import runner
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import site_reads
from app.sites.models import Site, SiteSkill
from app.timeutil import utc_now
from tests.support import EXAMPLE_SYSTEM, OWNER

from .test_owner_actions import _snapshot

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
HOST = "jobs.example.test"
RECIPE = {"kind": "request", "method": "GET", "url": f"https://{HOST}/api/jobs", "items": "data",
          "fields": {"title": "name", "url": "path", "ext_id": "id", "location": "loc"},
          "url_prefix": f"https://{HOST}"}
SKIP = ("js_action_runs", "js_trail_events")


@pytest.fixture(autouse=True)
def acts_for_the_tester(monkeypatch):
    monkeypatch.setattr(app_settings.settings, "owner", OWNER)


async def _site(host: str, *, kind: str = "request", employer: Employer | None = None, on: bool = True) -> Site:
    async with db.session_factory()() as session:
        site = Site(owner=OWNER, url=f"https://{host}/jobs", kind="job_board", read_by="app", on=on, created_at=NOW,
                    employer_id=employer.id if employer is not None else None)
        session.add(site)
        await session.flush()
        if kind != "none":
            session.add(SiteSkill(owner=OWNER, site_id=site.id, version=1, created_at=NOW,
                                  recipe=RECIPE if kind == "request" else {"kind": kind}))
        await session.commit()
        return site


async def _employer(name: str) -> Employer:
    async with db.session_factory()() as session:
        employer = Employer(owner=OWNER, key=name.lower(), name=name, ats=EXAMPLE_SYSTEM, board={"slug": name.lower()})
        session.add(employer)
        await session.commit()
        return employer


async def _stop(host: str) -> None:
    async with db.session_factory()() as session:
        session.add(BrowserDomain(owner=OWNER, domain=host, blocks=1, stopped_at=utc_now(), stopped_for="403",
                                  refusals=1, stopped_until=utc_now() + timedelta(hours=5)))
        await session.commit()


async def _never(*_a, **_k):
    raise AssertionError("nothing may be read")


async def test_a_dry_run_says_the_reader_and_changes_nothing(js, monkeypatch):
    await _site(HOST)
    monkeypatch.setattr(polite, "make", _never)
    before = await _snapshot(skip=SKIP)
    dry = await runner.do(OWNER, "sites.try_read", {"site": HOST}, True)
    assert dry["ok"] is True
    assert "would read" in dry["said"] and "request" in dry["said"]
    assert await _snapshot(skip=SKIP) == before


async def test_a_stopped_host_is_refused_in_words_and_never_read(js, monkeypatch):
    await _site(HOST)
    await _stop(HOST)
    monkeypatch.setattr(polite, "make", _never)
    dry = await runner.do(OWNER, "sites.try_read", {"site": HOST}, True)
    assert "refuse to read" in dry["said"] and "stopped or resting" in dry["said"]
    real = await runner.do(OWNER, "sites.try_read", {"site": HOST})
    assert real["result"]["status"] == "refused" and "stopped or resting" in real["result"]["refusal"]
    assert real["result"]["seen"] == 0


async def test_a_switched_off_site_and_one_no_reader_reads_are_refused(js, monkeypatch):
    await _site("off.example.test", on=False)
    await _site("bare.example.test", kind="none")
    monkeypatch.setattr(polite, "make", _never)
    off = await runner.do(OWNER, "sites.try_read", {"site": "off.example.test"})
    bare = await runner.do(OWNER, "sites.try_read", {"site": "bare.example.test"})
    assert off["result"]["status"] == "refused" and "switched off" in off["result"]["refusal"]
    assert bare["result"]["reader"] == "none" and "no reader" in bare["result"]["refusal"]


async def test_each_reader_kind_goes_to_its_own_reader(js, monkeypatch):
    employer = await _employer("Acme")
    await _site("acme.example.test", kind="none", employer=employer)
    for kind in ("request", "html", "page"):
        await _site(f"{kind}.example.test", kind=kind)
    sent: list[tuple[str, str]] = []

    async def built_in(session, owner, fetch, only=None, **_k):
        assert groups._ONE_OFF.get(), "a try's read is no part of a night: no start offset (`groups.one_off`)"
        sent.append(("job_system", only[0].name))
        return {"seen": 3, "new": 2, "failed": 0, "unread": 0, "faults": []}

    async def by_skill(session, owner, fetch, reads, now=None):
        assert groups._ONE_OFF.get()
        sent.append((site_reads.kind_of(reads[0].skill) or "", reads[0].name))
        return {"seen": 5, "new": 1, "failed": 0, "unread": 0, "faults": []}

    class Quiet:
        deadline = None

        async def close(self):
            pass

    monkeypatch.setattr(polite, "make", Quiet)
    monkeypatch.setattr(postings, "refresh", built_in)
    monkeypatch.setattr(site_reads, "refresh", by_skill)
    answers = {name: (await runner.do(OWNER, "sites.try_read", {"site": f"{name}.example.test"}))["result"]
               for name in ("acme", "request", "html", "page")}
    assert sent == [("job_system", "Acme"), ("request", "request.example.test"), ("html", "html.example.test"),
                    ("page", "page.example.test")]
    assert answers["acme"]["reader"] == "job_system" and answers["acme"]["job_system"] == EXAMPLE_SYSTEM
    assert answers["acme"]["browser"] == "none" and answers["page"]["browser"] == "camoufox"
    assert answers["request"]["status"] == "read" and answers["request"]["seen"] == 5
    assert answers["acme"]["seen"] == 3 and answers["acme"]["new"] == 2


async def test_a_request_recipe_is_read_one_page_and_its_postings_are_stored(js, monkeypatch):
    await _site(HOST)
    pages: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        pages.append(str(request.url))
        rows = [{"id": n, "name": f"Programs Role {n}", "path": f"/jobs/{n}", "loc": "Remote"} for n in range(4)]
        return httpx.Response(200, json={"data": rows})

    monkeypatch.setattr(polite, "make", lambda: polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(answer)),
                                                                per_host_seconds=0))
    got = await runner.do(OWNER, "sites.try_read", {"site": HOST})
    assert got["result"]["status"] == "read" and got["result"]["seen"] == 4 and got["result"]["new"] == 4
    assert got["result"]["browser"] == "none" and got["result"]["bot_check"] is False
    assert len(pages) == 1
    async with db.session_factory()() as session:
        assert await session.scalar(select(func.count()).select_from(JobPosting)) == 4


async def test_a_board_that_held_roles_and_answers_none_is_a_fault_in_a_try_even_when_its_state_reads_healthy(
        js, monkeypatch):
    """Found when sites.try_read of a board whose 819 roles were all closed answered "read", 0 postings, no fault: the
    nights before the empty-read fix had left the employer healthy (fetch_ok True) with every posting closed, so the
    last read had no "empty" state to go on and no open roles to compare with."""
    from app.jobsearch import adapters

    class Empty:
        async def read(self, fetch, board):
            return type("Listing", (), {"postings": [], "truncated": False, "note": None})()

    monkeypatch.setitem(adapters.ADAPTERS, EXAMPLE_SYSTEM, Empty())
    employer = await _employer("Acme")
    await _site("acme.example.test", kind="none", employer=employer)
    async with db.session_factory()() as session:
        held = await session.get(Employer, employer.id)
        held.fetch_ok, held.fetch_kind, held.open_roles = True, None, 0
        session.add(JobPosting(owner=OWNER, employer_id=employer.id, ats=EXAMPLE_SYSTEM, ext_id="1", title="Role 1",
                               company="Acme", url="https://x.example.test/1", first_seen=NOW, last_seen=NOW,
                               closed_at=NOW))
        await session.commit()
    monkeypatch.setattr(polite, "make", lambda: polite.Fetcher(
        httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))), per_host_seconds=0))
    got = (await runner.do(OWNER, "sites.try_read", {"site": "acme.example.test"}))["result"]
    assert got["seen"] == 0 and "answered none" in got.get("fault", ""), got
    async with db.session_factory()() as session:
        assert (await session.get(Employer, employer.id)).fetch_kind == "empty"


async def test_the_sample_takes_the_biggest_site_of_each_group_and_skips_the_stopped(js):
    small, big = await _site("small.example.test"), await _site("big.example.test")
    stopped = await _site("stopped.example.test")
    await _site("html.example.test", kind="html")
    await _site("off.example.test", on=False)
    await _site("bare.example.test", kind="none")
    await _stop("stopped.example.test")
    async with db.session_factory()() as session:
        for site, count in ((small, 2), (big, 5), (stopped, 9)):
            for n in range(count):
                session.add(JobPosting(owner=OWNER, employer_id=site.id, ats="job_site", ext_id=str(n),
                                       title=f"Role {n}", company="Co", url=f"https://x.example.test/{n}",
                                       first_seen=NOW, last_seen=NOW))
        await session.commit()
    before = await _snapshot()
    async with db.session_factory()() as session:
        got = (await runner.read(session, OWNER, "sites.sample", {}))["result"]
    assert await _snapshot() == before
    names = {s["address"]: s["group"]["reader"] for s in got["sites"]}
    assert names == {"https://big.example.test/jobs": "request", "https://html.example.test/jobs": "html"}
    assert got["groups"] == 2
    assert got["left_out"] == {"stopped or resting": 1, "switched off": 1, "no reader": 1}


async def test_a_page_site_is_labelled_with_the_browser_that_reads_it_and_is_read_one_page(js, monkeypatch):
    """Found when a dry run said "browser" for a site the page browser (Camoufox) reads, and the real read walked every
    page: the label asked who refuses browser, and the first-page limit never reached a page recipe."""

    await _site("page.example.test", kind="page")
    seen: dict = {}

    class Quiet:
        deadline = None

        async def close(self):
            pass

    async def by_skill(session, owner, fetch, reads, now=None):
        seen["first_page"] = getattr(fetch, "first_page_only", False)
        return {"seen": 1, "new": 0, "failed": 0, "unread": 0, "faults": []}

    monkeypatch.setattr(polite, "make", Quiet)
    monkeypatch.setattr(site_reads, "refresh", by_skill)
    answer = (await runner.do(OWNER, "sites.try_read", {"site": "page.example.test"}))["result"]
    assert answer["browser"] == "camoufox" and seen["first_page"] is True


async def test_a_read_a_refusal_stopped_answers_refused_and_names_the_refusal(js, monkeypatch):
    """Found when sites.try_read answered "read" with no refusal for a site whose read got a 403, while the fetcher had
    stopped the host: the answer looked at the stop only when the reader reported a fault."""
    from app.jobsearch.fetch import host_stops

    await _site(HOST)

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(403, text="forbidden")

    monkeypatch.setattr(polite, "make", lambda: polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(answer)),
                                                                per_host_seconds=0))
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)
    got = (await runner.do(OWNER, "sites.try_read", {"site": HOST}))["result"]
    assert got["status"] == "refused"
    assert f"{HOST} answered 403" in got["refusal"]
    assert got["seen"] == 0


async def test_a_refusal_the_reader_did_not_report_is_still_answered_refused(js, monkeypatch):
    """The reader answers no fault and a clean count, but the fetcher stopped the host on a bot check: the answer says
    refused, names it and sets bot_check."""
    from app.jobsearch.fetch import host_stops

    await _site(HOST)

    class Quiet:
        deadline = None

        async def close(self):
            pass

    async def swallowed(session, owner, fetch, reads, now=None):
        await host_stops.record_fetch_refusal(HOST, 403, f"{HOST} showed a bot check (answered 403)")
        return {"seen": 0, "new": 0, "failed": 0, "unread": 0, "faults": []}

    monkeypatch.setattr(polite, "make", Quiet)
    monkeypatch.setattr(site_reads, "refresh", swallowed)
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)
    got = (await runner.do(OWNER, "sites.try_read", {"site": HOST}))["result"]
    assert got["status"] == "refused" and "answered 403" in got["refusal"] and got["bot_check"] is True


async def test_a_failed_read_of_a_live_page_recipe_says_why(js, monkeypatch):
    """Found when sites.try_read answered "failed" after 16 seconds with no fault text: a live recipe's bad night was
    judged and counted (`recipe_live.settle`) but its reason was told nowhere, so the answer carried none."""
    from app.jobsearch.browser import code as browser_code
    from app.jobsearch.browser.recipes import page_run
    from app.sites.models import SiteRecipe

    site = await _site("page.example.test", kind="none")
    async with db.session_factory()() as session:
        session.add(SiteRecipe(
            owner=OWNER, site_id=site.id, version=1,
            recipe={"kind": "page", "url": "https://page.example.test/jobs", "links": "a.job"},
            state="live", created_at=NOW,
        ))
        await session.commit()

    class Quiet:
        deadline = None
        requests = 0

        async def close(self):
            pass

    async def no_browser(*_a, **_k):
        raise browser_code.BrowserUnavailable("the browser did not answer on its port")

    monkeypatch.setattr(polite, "make", Quiet)
    monkeypatch.setattr(page_run, "run", no_browser)
    monkeypatch.setattr(page_run, "terms_of", lambda *_a, **_k: _empty())
    got = (await runner.do(OWNER, "sites.try_read", {"site": "page.example.test"}))["result"]
    # A page browser that is not there is the app's own trouble, no fault of the site: the site is left unread, so the
    # try says "not_read" (7a8d6a207, PRD 29.4; it said "failed" before).
    assert got["status"] == "not_read"


async def _empty():
    return []


async def test_a_robots_refusal_of_a_live_request_recipe_is_failed_never_read(js, monkeypatch):
    """Found when sites.try_read answered "read" with 0 postings for a live request recipe whose route robots.txt
    disallows, while its fault said so: a blocked night was never counted failed. robots.txt stays honoured."""
    from app.sites.models import SiteRecipe

    site = await _site(HOST, kind="none")
    async with db.session_factory()() as session:
        session.add(SiteRecipe(owner=OWNER, site_id=site.id, version=1, recipe=RECIPE, state="live", created_at=NOW))
        await session.commit()
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /api/")
        asked.append(request.url.path)
        return httpx.Response(200, json={"data": []})

    monkeypatch.setattr(polite, "make", lambda: polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(answer)),
                                                                per_host_seconds=0))
    got = (await runner.do(OWNER, "sites.try_read", {"site": HOST}))["result"]
    assert got["status"] == "failed" and "robots.txt" in got["fault"]
    assert asked == []
