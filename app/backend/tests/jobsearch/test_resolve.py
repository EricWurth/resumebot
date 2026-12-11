"""Which job system each employer posts on (docs/PRD.md 28.1 and 28.2): read from links with no network, then asked of
the open feeds politely (robots.txt, a refusal is a stop), accepted only when the answer names the same employer. All
network is a mock transport. Synthetic data only."""


import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.employers import core as employers
from app.jobsearch.employers import resolve
from app.jobsearch.fetch.polite import EarlierRefusal, Fetcher, OwnConnectionDown, Refused, Stopped
from app.jobsearch.imports import tracker
from app.jobsearch.models import Opportunity
from tests.jobsearch.example_world import FEEDSYS, SLUGSYS, example_world  # noqa: F401
from tests.support import OWNER, tracker_row, tracker_workbook


async def _roles(rows):
    """Import roles, then give them links, as the scout and the tracker would have."""
    async with db.session_factory()() as session:
        await tracker.import_tracker(session, OWNER, tracker_workbook([tracker_row(c, t) for c, t, _u in rows]))
        await employers.link_roles(session, OWNER)
        for company, title, link in rows:
            role = await session.scalar(select(Opportunity).where(
                Opportunity.company == company, Opportunity.title == title))
            role.url = link
        await session.commit()


async def _employer(session, name):
    return await employers.find_or_make(session, OWNER, name)


async def test_robots_txt_and_a_refusal_are_respected():
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private\n")
        if request.url.path.startswith("/blocked"):
            return httpx.Response(403)
        return httpx.Response(200, json={"ok": True})
    fetch = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)
    with pytest.raises(Refused, match="robots.txt"):
        await fetch.get("https://site.example/private/jobs")
    assert (await fetch.get("https://site.example/jobs")).json() == {"ok": True}
    with pytest.raises(Refused, match="403"):
        await fetch.get("https://site.example/blocked")
    with pytest.raises(EarlierRefusal, match="refused an earlier request"):
        await fetch.get("https://site.example/jobs"), "after a refusal the host is left alone for the run"


async def test_an_employer_the_scout_answered_with_its_own_careers_page_is_not_offered_again_as_time_passes(js):
    """Employers were offered again and again because an answer on the employer's own site (the careers
    link the scout was given, sent back) named no job system and left the employer on the list. Since 2026-11-05 no
    timer brings it back either (docs/PRD.md 28.3): only a failed read of its site does."""
    from datetime import timedelta

    from app.jobsearch.doors import tools
    from app.timeutil import utc_now

    await _roles([("Acme", "Director of Programs", "https://www.boardone.test/jobs/view/1")])
    async with db.session_factory()() as session:
        acme = await employers.find(session, OWNER, "Acme")
        acme.careers_url = "https://careers.acme.example/jobs"
        assert [e["company"] for e in (await tools.boards_reply(session, OWNER))["employers"]] == ["Acme"]
        said = await tools.board_found_reply(session, OWNER, "Acme", "https://careers.acme.example/jobs")
        assert said["system"] == "its own site"
        assert (await tools.boards_reply(session, OWNER))["employers"] == [], "answered, so not offered again"
        for days in (31, 400):
            acme.sources = {**acme.sources, tools.ASKED: {"at": (utc_now() - timedelta(days=days)).isoformat()}}
            assert (await tools.boards_reply(session, OWNER))["employers"] == [], f"{days} days on, nothing has failed"


@pytest.mark.parametrize("link", [
    "http://127.0.0.1:8430/api/health", "http://169.254.169.254/latest/meta-data", "http://localhost/jobs",
    "http://0x7f.1/", "http://2130706433/", "http://[::ffff:7f00:1]/", "http://100.64.0.1/", "http://intranet/jobs",
    "https://user:pass@acme.example/jobs", "ftp://acme.example/jobs"])
async def test_a_board_or_careers_page_that_is_not_a_public_address_is_never_kept(js, link):
    from app.jobsearch.doors import tools

    await _roles([("Acme", "Director of Programs", "https://www.boardone.test/jobs/view/1")])
    async with db.session_factory()() as session:
        with pytest.raises(Exception, match="whole address"):
            await tools.board_found_reply(session, OWNER, "Acme", link)
        acme = await employers.find(session, OWNER, "Acme")
        assert acme.careers_url is None and acme.ats is None and acme.board_url is None
        assert employers.learn_careers_url(acme, link, "the analyst") is False
        assert acme.careers_url is None
        assert employers.learn_careers_url(acme, "https://careers.acme.example/jobs", "the analyst") is True
        assert acme.careers_url == "https://careers.acme.example/jobs"


async def test_a_careers_page_the_server_is_refused_is_noted_said_who_refused_and_robots_txt_is_not_asked_again(js):
    """A 403 and a robots.txt that asks not to read the page are the site saying no (docs/PRD.md 28.5): the caller is
    told which employers and who refused. A robots.txt no is noted as refused and is a stop; a site's own 403 settles
    the page only until the host's pause ends (the owner, 2026-12-07, 32.3b): the employer is noted as not read and the
    page is tried again after the pause."""
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/robots.txt":
            if request.url.host == "rules.example":
                return httpx.Response(200, text="User-agent: *\nDisallow: /jobs\n")
            return httpx.Response(404)
        if request.url.host == "blocked.example":
            return httpx.Response(403)
        return httpx.Response(200, text="<html>Email us your resume.</html>")
    fetch = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)
    async with db.session_factory()() as session:
        blocked = await _employer(session, "Blocked Co")
        blocked.careers_url = "https://blocked.example/careers"
        rules = await _employer(session, "Rules Co")
        rules.careers_url = "https://rules.example/jobs"
        plain = await _employer(session, "Plain Co")
        plain.careers_url = "https://plain.example/careers"
        result = await resolve.from_pages(session, OWNER, fetch)
        assert result == {"read": 3, "found": {}, "refused": {blocked.id: resolve.BY_THE_SITE,
                                                              rules.id: resolve.BY_ROBOTS}}
        assert (blocked.fetch_kind, rules.fetch_kind, plain.fetch_kind) == ("careers_page", "refused", "careers_page")
        assert blocked.fetch_note == "careers page: couldn't be read (blocked.example refused the request (403))"
        assert rules.fetch_note.startswith(
            "careers page: couldn't be read (robots.txt on rules.example asks not to read /jobs")
        assert plain.fetch_note == "careers page: names no job system the app knows"
        asked = len(seen)
        assert await resolve.from_pages(session, OWNER, fetch) == {"read": 1, "found": {}, "refused": {}}
        assert len(seen) == asked, "the host is left alone while it is paused: nothing is asked of the site again"
        assert not resolve.page_settled(blocked) and resolve.page_settled(rules)


@pytest.mark.parametrize("trouble", [Stopped("a host is stopped"), OwnConnectionDown("line down"),
                                     EarlierRefusal("a host refused an earlier request in this run")])
async def test_the_apps_own_trouble_marks_no_employer_as_refusing_the_server(js, trouble):
    """Found in the 2026-12-01 review (gating-data-01): a stopped host or our own line down is no refusal by the site.
    The employer keeps no kind and no note, nothing is handed to the owner's browser, and the page is read again."""
    class Failing:
        refused_hosts: set = set()

        async def get(self, url, **kwargs):
            raise trouble

    async with db.session_factory()() as session:
        acme = await _employer(session, "Acme Works")
        acme.careers_url = "https://careers.acme.example/jobs"
        assert await resolve.from_pages(session, OWNER, Failing()) == {"read": 1, "found": {}, "refused": {}}
        assert acme.fetch_kind is None and acme.fetch_note is None
        assert not resolve.page_settled(acme)


async def test_a_page_refused_earlier_in_the_run_for_another_employer_is_not_this_employers_refusal(js):
    """Found in the 2026-12-01 review (gating-data-01): the second employer on a host that the first one's 403 had
    refused got "refused an earlier request in this run" and was marked refused too. Only the first is."""
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404) if request.url.path == "/robots.txt" else httpx.Response(403)
    fetch = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)
    async with db.session_factory()() as session:
        first = await _employer(session, "A Co")
        first.careers_url = "https://blocked.example/a"
        second = await _employer(session, "B Co")
        second.careers_url = "https://blocked.example/b"
        result = await resolve.from_pages(session, OWNER, fetch)
        assert result["refused"] == {first.id: resolve.BY_THE_SITE}
        assert first.fetch_kind == "careers_page" and second.fetch_kind is None and second.fetch_note is None


async def test_an_employer_the_old_night_noted_as_unread_is_read_again_and_one_that_named_no_system_is_not(js):
    """Before refusals had their own kind a page that could not be read, a refusal included, was a `careers_page` with
    this note: it is read again (a site's own 403 is noted as not read and settles nothing for good: the owner,
    2026-12-07), and a page that named no system stays read."""
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(403) if request.url.host == "blocked.example" else httpx.Response(200, text="<p>Hi</p>")
    fetch = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)
    async with db.session_factory()() as session:
        old = await _employer(session, "Old Co")
        old.careers_url = "https://blocked.example/careers"
        old.fetch_kind = "careers_page"
        old.fetch_note = "careers page: couldn't be read (blocked.example refused the request (403))"
        quiet = await _employer(session, "Quiet Co")
        quiet.careers_url = "https://quiet.example/careers"
        quiet.fetch_kind, quiet.fetch_note = "careers_page", "careers page: names no job system the app knows"
        result = await resolve.from_pages(session, OWNER, fetch)
        assert result == {"read": 1, "found": {}, "refused": {old.id: resolve.BY_THE_SITE}}
        assert old.fetch_kind == "careers_page" and quiet.fetch_kind == "careers_page"
        assert not resolve.page_settled(old) and resolve.page_settled(quiet)


# --- each employer is written and committed as soon as it is read (docs/PRD.md 28.2a, 36.3a) -------------------

def _page_fetch(held: list[bool] | None = None, link: str = "https://jobs.slugsys.test/{}") -> Fetcher:
    """A fetcher whose every careers page links to a board named for its host, noting whether a transaction was open."""
    def handle(request: httpx.Request) -> httpx.Response:
        if held is not None:
            held.append(db.in_transaction())
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text=f'<a href="{link.format(request.url.host.split(".")[0])}">Jobs</a>')
    return Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)


FEED_LINK = "https://job-boards.feedsys.test/{}"


def _busy_on_the_third(monkeypatch) -> None:
    """`flush_changes` is answered busy for the third employer written."""
    real, calls = resolve.flush_changes, []

    async def flaky(session, employers):
        calls.append(1)
        if len(calls) == 3:
            raise RuntimeError("database busy")
        return await real(session, employers)
    monkeypatch.setattr(resolve, "flush_changes", flaky)


@pytest.mark.usefixtures("example_world")
async def test_a_busy_write_for_the_third_careers_page_loses_the_first_two(js, monkeypatch):
    async with db.session_factory()() as session:
        for name in ("Aaa Co", "Bbb Co", "Ccc Co"):
            (await _employer(session, name)).careers_url = f"https://{name.split()[0].lower()}.example/careers"
        await session.commit()
    _busy_on_the_third(monkeypatch)
    async with db.session_factory()() as session:
        with pytest.raises(RuntimeError, match="busy"):
            await resolve.from_pages(session, OWNER, _page_fetch())
        await session.rollback()  # what run_deferred does with the failed step
    async with db.session_factory()() as session:
        stored = {e.name: e.ats for e in (await session.scalars(select(resolve.Employer))).all()}
    assert stored == {"Aaa Co": SLUGSYS, "Bbb Co": SLUGSYS, "Ccc Co": None}


@pytest.mark.usefixtures("example_world")
async def test_the_board_step_stores_each_employer_before_it_asks_for_the_next(js, monkeypatch):
    """A partial board is completed from its careers page; a busy write for the third loses the first two no more."""
    async with db.session_factory()() as session:
        for name in ("Aaa Co", "Bbb Co", "Ccc Co"):
            e = await _employer(session, name)
            e.careers_url = f"https://{name.split()[0].lower()}.example/careers"
            resolve.take(e, FEEDSYS, {"partial": "x"}, "link")
        await session.commit()
    held: list[bool] = []
    fetch = _page_fetch(held, FEED_LINK)
    async with db.session_factory()() as session:
        assert await resolve.complete_boards(session, OWNER, fetch) == {"partial": 3, "completed": 3}
        await session.commit()
    assert held and not any(held), "no page was read with a transaction open"
    async with db.session_factory()() as session:
        for e in (await session.scalars(select(resolve.Employer))).all():
            e.board = {}
        await session.commit()
    _busy_on_the_third(monkeypatch)
    async with db.session_factory()() as session:
        with pytest.raises(RuntimeError, match="busy"):
            await resolve.complete_boards(session, OWNER, _page_fetch(None, FEED_LINK))
        await session.rollback()
    async with db.session_factory()() as session:
        stored = {e.name: e.board for e in (await session.scalars(select(resolve.Employer))).all()}
    assert stored["Aaa Co"] == {"slug": "aaa"} and stored["Bbb Co"] == {"slug": "bbb"} and stored["Ccc Co"] == {}


@pytest.mark.usefixtures("example_world")
async def test_no_careers_page_is_read_while_a_transaction_is_open(js):
    held: list[bool] = []
    async with db.session_factory()() as session:
        for name in ("Aaa Co", "Bbb Co"):
            (await _employer(session, name)).careers_url = f"https://{name.split()[0].lower()}.example/careers"
        await session.commit()
        await resolve.from_pages(session, OWNER, _page_fetch(held))
        await session.commit()
    assert len(held) >= 2 and not any(held)
