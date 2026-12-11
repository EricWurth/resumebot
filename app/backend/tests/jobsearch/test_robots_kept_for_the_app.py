"""One robots.txt answer per host for the whole app, read once and kept with the date (the owner, 2026-11-24, from the
kind-visitor audit: every fetcher a night makes asked the same host again; 2026-11-27: "we read it ONCE when we draw up
the runbook for the site. not every time."). A fake transport and an injected clock; no network, no sleeps. Made-up
hosts."""

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.fetch import host_stops, polite, robots_kept
from app.jobsearch.models import RobotsCopy
from app.sites import skills, where
from tests.support import DEFAULT_OWNER as OWNER

HOST = "careers.employer-one.test"
PAGE = f"https://{HOST}/jobs"
TXT = "User-agent: *\nDisallow: /private/\n"


class Site:
    def __init__(self, robots_status=200, text=TXT, content_type=None):
        self.status, self.text, self.robots_reads = robots_status, text, 0
        self.headers = {"content-type": content_type} if content_type else {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            self.robots_reads += 1
            return httpx.Response(self.status, text=self.text, headers=self.headers)
        return httpx.Response(200, text="ok")

    def fetcher(self) -> polite.Fetcher:
        return polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(self)), per_host_seconds=0)


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(polite, "CLOCK", lambda: now[0])
    return now


async def test_two_fetchers_ask_a_host_for_robots_txt_once(clock):
    site = Site()
    first, second = site.fetcher(), site.fetcher()
    assert await first.allows(PAGE) is True
    assert await second.allows(PAGE) is True
    assert await second.allows(f"https://{HOST}/private/x") is False  # the second goes by the first's read
    assert site.robots_reads == 1


async def test_a_host_is_never_asked_again_however_long_it_is(clock):
    """Old: asked again after 24 hours, every night (found 2026-11-27). New: read once."""
    site = Site()
    await site.fetcher().allows(PAGE)
    clock[0] += 400 * 24 * 3600.0
    await site.fetcher().allows(PAGE)
    assert site.robots_reads == 1


async def test_an_exemption_on_one_fetcher_does_not_change_anothers_answer(clock):
    site = Site(text="User-agent: *\nDisallow: /\n")
    exempt, other = site.fetcher(), site.fetcher()
    exempt._exempt_robots(HOST, "/")
    assert await exempt.allows(PAGE) is True
    assert await other.allows(PAGE) is False
    assert await exempt.allows(PAGE) is True
    assert site.robots_reads == 1


async def test_a_read_that_failed_is_not_kept_and_the_next_night_asks_again(clock):
    site = Site(robots_status=503)
    assert await site.fetcher().allows(PAGE) is True  # cannot be read: everything is allowed (the owner, 2026-11-28)
    site.status, site.text = 200, "User-agent: *\nDisallow: /\n"
    assert await site.fetcher().allows(PAGE) is True  # not asked again tonight, by any fetcher
    assert site.robots_reads == 1
    polite.forget_down()  # the next night
    assert await site.fetcher().allows(PAGE) is False  # asked again, read this time, and its Disallow is honoured
    assert site.robots_reads == 2


@pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
async def test_robots_txt_that_cannot_be_read_allows_everything_whatever_the_answer(clock, status):
    """Old: a 429 or a 5xx made the host wait for the next night (2.37.4 to 2.39.0; before that a 429 was read as "no
    file" for 24 hours). New (the owner, 2026-11-28: "I dont' *care* if a site refuses your lookup of robots.txt. If we
    can't read it, assume we can still read their site."): the page is read."""
    site = Site(robots_status=status, text="User-agent: *\nDisallow: /\n")
    fetch = site.fetcher()
    assert (await fetch.get(PAGE)).status_code == 200
    assert (await fetch.get(f"https://{HOST}/private/x")).status_code == 200


@pytest.mark.parametrize("status", [401, 403, 404, 410, 451])
async def test_a_4xx_answer_but_429_means_no_rules_and_everything_may_be_read(clock, status):
    """RFC 9309 2.3.1.3. Found 2026-11-28: a job system's host answered 401 and 2.37.4 left it unread every night; the
    403 case changed on purpose (it was not kept before), per PRD 28.5g."""
    site = Site(robots_status=status)
    fetch = site.fetcher()
    assert await fetch.allows(f"https://{HOST}/private/x") is True
    assert await site.fetcher().allows(PAGE) is True
    assert site.robots_reads == 1  # kept like a 404: never asked again


@pytest.fixture
async def stored(js):
    """The data is there to keep a copy in: the stops are loaded, as at the engine's start."""
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)
    yield
    host_stops.reset()


async def _kept_copies() -> list[RobotsCopy]:
    """The copies kept: a row that is only the day's mark that the file could not be read is no copy."""
    return [c for c in await _copies() if c.unread_at is None]


async def _copies() -> list[RobotsCopy]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(RobotsCopy))).all())


async def test_the_copy_is_kept_in_the_data_with_its_date_and_followed_after_a_restart(stored, clock):
    site = Site()
    await site.fetcher().allows(PAGE)
    [copy] = await _copies()
    assert (copy.host, copy.body) == (HOST, TXT) and copy.read_at is not None
    polite.forget_robots()  # a new process: nothing held in memory
    again = site.fetcher()
    assert await again.allows(PAGE) is True
    assert await again.allows(f"https://{HOST}/private/x") is False  # the kept copy's rules are followed
    assert site.robots_reads == 1


async def test_a_site_with_no_robots_txt_is_kept_as_having_none(stored, clock):
    site = Site(robots_status=404)
    await site.fetcher().allows(PAGE)
    [copy] = await _copies()
    assert copy.body is None
    polite.forget_robots()
    assert await site.fetcher().allows(f"https://{HOST}/private/x") is True
    assert site.robots_reads == 1


async def test_an_answer_that_is_not_kept_leaves_no_copy(stored, clock):
    site = Site(robots_status=429)
    await site.fetcher().allows(PAGE)
    assert await _kept_copies() == []  # only the day's unread mark is written (2.48.0, PRD 28.5g), never a copy


async def test_drawing_the_runbook_up_again_drops_the_copy_so_the_file_is_read_afresh(stored, clock):
    site = Site()
    recipe = {"kind": "request", "method": "GET", "url": f"https://{HOST}/api/jobs", "items": "data",
              "fields": {"title": "name", "url": "path", "ext_id": "id"}, "url_prefix": f"https://{HOST}"}
    async with db.session_factory()() as session:
        added = await where.add(session, OWNER, PAGE, "job_board")
        await skills.save_skill(session, OWNER, added.id, recipe)  # the first drawing up reads nothing
        await session.commit()
    await site.fetcher().allows(PAGE)
    assert len(await _copies()) == 1
    async with db.session_factory()() as session:
        await skills.save_skill(session, OWNER, added.id, recipe)  # drawn up again
        await session.commit()
    assert await _copies() == []
    await site.fetcher().allows(PAGE)
    assert site.robots_reads == 2


async def test_forget_drops_this_processs_answer_too(stored, clock):
    site = Site()
    await site.fetcher().allows(PAGE)
    async with db.session_factory()() as session:
        await robots_kept.forget(session, OWNER, HOST)
        await session.commit()
    await site.fetcher().allows(PAGE)
    assert site.robots_reads == 2


@pytest.mark.parametrize("status", [429, 503])
async def test_a_host_whose_robots_txt_failed_is_not_asked_again_tonight_by_any_fetcher(clock, status):
    """Old: every fetcher asked again (73 of 126 requests to one job system on 2026-11-28 were repeats). New: asked once
    a night; every fetcher then reads the host."""
    site = Site(robots_status=status)
    for _ in range(5):
        assert await site.fetcher().allows(PAGE) is True
    assert site.robots_reads == 1


async def test_the_failed_answer_is_forgotten_when_a_new_night_begins(clock):
    from app.jobsearch.fetch import refusal_log

    site = Site(robots_status=429)
    assert await site.fetcher().allows(PAGE) is True
    refusal_log.new_night("night-a")
    assert await site.fetcher().allows(PAGE) is True
    assert site.robots_reads == 2


async def test_the_failed_answer_ends_after_the_hours_it_is_held(clock):
    site = Site(robots_status=503)
    assert await site.fetcher().allows(PAGE) is True
    clock[0] += polite.UNREAD_SECONDS + 1
    assert await site.fetcher().allows(PAGE) is True
    assert site.robots_reads == 2


OUTAGE = '{"errorCode":"ERR_TENANT_OUTAGE","message":"The tenant is down"}'
MAINTENANCE = "<html><head><title>Scheduled maintenance</title></head><body>We will be back soon.</body></html>"
BOT_CHECK = "<html><head><title>Just a moment...</title></head><body>Checking your browser</body></html>"


@pytest.mark.parametrize(("status", "text"), [(503, OUTAGE), (200, MAINTENANCE), (503, MAINTENANCE), (200, BOT_CHECK),
                                               (403, BOT_CHECK), (429, BOT_CHECK)])
async def test_a_maintenance_page_or_bot_check_in_place_of_the_file_allows_the_read(clock, status, text):
    """Old: a maintenance page came back as a site-down rest (`SiteDown`), a 429 or 5xx as a robots refusal. New: no
    refusal and no rest; the page is read, and the file is asked once tonight."""
    site = Site(robots_status=status, text=text)
    for _ in range(3):
        assert (await site.fetcher().get(PAGE)).status_code == 200
    assert site.robots_reads == 1


async def test_a_disallow_file_served_as_text_html_is_still_honoured(clock):
    """Old: a 200 answer whose content-type was html was taken for a page and so for an unread file (everything
    allowed). New: the words decide, so a real file served as text/html keeps its Disallow."""
    site = Site(text=TXT, content_type="text/html; charset=utf-8")
    assert await site.fetcher().allows(f"https://{HOST}/private/x") is False
    assert await site.fetcher().allows(PAGE) is True


async def test_a_maintenance_page_served_as_text_html_is_still_unread(clock):
    site = Site(text=MAINTENANCE, content_type="text/html; charset=utf-8")
    assert await site.fetcher().allows(f"https://{HOST}/private/x") is True


async def test_a_page_in_place_of_the_file_is_not_kept_as_the_hosts_robots_txt(clock):
    site = Site(robots_status=200, text=MAINTENANCE)
    assert await site.fetcher().allows(f"https://{HOST}/private/x") is True
    polite.forget_down()
    site.text = TXT
    assert await site.fetcher().allows(f"https://{HOST}/private/x") is False  # the next night reads the real file


async def test_a_robots_txt_that_cannot_be_read_never_counts_toward_a_rest_or_a_stop(clock):
    """It is no refusal: no rest of the job system, no stop and no pause is recorded for the host."""
    from app.jobsearch.fetch import host_stops

    site = Site(robots_status=429)
    fetch = site.fetcher()
    await fetch.get(PAGE)
    assert host_stops.stopped_reason(PAGE) is None and not fetch.refused_hosts


async def test_a_page_that_answers_429_after_an_unread_robots_txt_still_backs_off_and_rests(clock, monkeypatch):
    """The site's own pages keep every rule: a 429 from the page, answered again after the wait, is a rest."""
    waits: list[float] = []

    async def sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(polite.asyncio, "sleep", sleep)

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(429)
        return httpx.Response(429, headers={"Retry-After": "5"})

    fetch = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)
    with pytest.raises(polite.Refused):  # Stopped or Rested: nothing was sent
        await fetch.get(PAGE)
    assert 5.0 in waits


def test_the_answering_pages_title_is_in_the_refusal_log_line():
    page = MAINTENANCE.replace("Scheduled maintenance", "Just a moment")
    reply = httpx.Response(429, headers={"Server": "edge"}, text=page)
    said = polite._answer_of(reply)
    assert "title: Just a moment" in said and "Server: edge" in said
    assert "title: none" in polite._answer_of(httpx.Response(429, text="plain words"))


async def test_learning_a_host_reads_and_keeps_its_robots_txt_before_any_page(stored, clock):
    """New (the owner, 2026-11-29; PRD 28.5): a board found or a site learned has its host's robots.txt read once then
    and kept, so the night never asks."""
    site = Site()
    assert await robots_kept.learn([PAGE], site.fetcher()) == 1
    [copy] = await _copies()
    assert (copy.host, copy.body) == (HOST, TXT)
    assert site.robots_reads == 1
    polite.forget_robots()  # the night is a new process: the kept copy is followed and the site is not asked
    night = site.fetcher()
    assert await night.allows(f"https://{HOST}/private/x") is False
    assert await night.allows(PAGE) is True
    assert site.robots_reads == 1


async def test_learning_a_host_already_kept_asks_nothing(stored, clock):
    site = Site()
    await robots_kept.save(HOST, TXT)
    assert await robots_kept.learn([PAGE, f"https://{HOST}/other"], site.fetcher()) == 0
    assert site.robots_reads == 0


async def test_a_host_with_no_kept_copy_is_asked_once_at_its_first_page_as_before(stored, clock):
    """The fallback: a host nobody learned (rare) still asks once at its first read, and keeps the answer."""
    site = Site()
    fetch = site.fetcher()
    assert (await fetch.get(PAGE)).status_code == 200
    await fetch.get(f"https://{HOST}/jobs/2")
    assert site.robots_reads == 1
    assert len(await _copies()) == 1


async def test_a_learning_read_that_fails_keeps_nothing_and_never_raises(stored, clock):
    site = Site(robots_status=503)
    await robots_kept.learn([PAGE], site.fetcher())
    assert await _kept_copies() == []


async def test_a_stopped_host_is_sent_no_robots_request_by_a_plain_read(stored, clock):
    """New (the owner, 2026-11-30; PRD 28.5g): a plain `allows` with no kept copy asks `host_stops` first, and a stopped
    or rested host is sent nothing, not even its robots.txt (found: 19 plain robots reads went on to a rested host)."""
    site = Site()
    async with db.session_factory()() as session:
        await host_stops.stop(session, OWNER, host_stops.scope_key(PAGE), clock_now(), "a refusal", rest=True)
        await session.commit()
    with pytest.raises(polite.Refused):  # Stopped or Rested: nothing was sent
        await site.fetcher().allows(PAGE)
    assert site.robots_reads == 0


def clock_now():
    from app.timeutil import utc_now

    return utc_now()


async def test_a_stopped_host_with_a_kept_copy_still_answers_from_the_copy(stored, clock):
    site = Site()
    await robots_kept.save(HOST, TXT)
    async with db.session_factory()() as session:
        await host_stops.stop(session, OWNER, host_stops.scope_key(PAGE), clock_now(), "a refusal", rest=True)
        await session.commit()
    assert await site.fetcher().allows(f"https://{HOST}/private/x") is False
    assert site.robots_reads == 0


async def test_learning_asks_nothing_of_a_host_read_only_in_the_page_browser(stored, clock, monkeypatch):
    """New (the owner, 2026-11-30: "I only want robots.txt to be read if we are using the API."; PRD 28.5g): `learn`
    makes no plain robots read for a host whose job system is read only in the page browser."""
    from types import SimpleNamespace

    from app import jobsearch
    from app.sites import registry

    monkeypatch.setattr(registry, "for_host", lambda host: SimpleNamespace(kind="job_system", key="pageonly"))
    monkeypatch.setattr(jobsearch.adapters, "ADAPTERS", {"pageonly": SimpleNamespace(page_only=True)})
    assert robots_kept.page_only(HOST) is True
    site = Site()
    assert await robots_kept.learn([PAGE], site.fetcher()) == 0
    assert site.robots_reads == 0
    monkeypatch.setattr(jobsearch.adapters, "ADAPTERS", {"pageonly": SimpleNamespace()})
    assert robots_kept.page_only(HOST) is False
