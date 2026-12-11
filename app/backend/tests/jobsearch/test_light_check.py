"""One ping after a failed page read (the owner, 2026-11-24: "test if a site will load lightly. ping it or something if
it fails?"; 2026-11-29: "no extra probing. no extra side requests to confirm anything."; "can we ping the site
instead"; docs/PRD.md 28.5e): one connection opened to the host's web port and closed at once, with nothing sent to the
site, tells a site that is down from our own connection being down. A fake network (the page's answers through a mock
transport, the connection through a fake `polite._open`), a fake proxy and an injected clock; no real connection, no
sleeps. Made-up hosts."""

import asyncio
import uuid
from urllib.parse import urlsplit

import httpx
import pytest
from sqlalchemy import select

from app import db, egress
from app.jobsearch.browser import items as browser_items
from app.jobsearch.fetch import groups, host_stops, light_check, polite, refusal_log
from app.jobsearch.models import BrowserDomain, BrowserItem
from tests.builders import WORKER, browser_world, hand_back, next_item
from tests.jobsearch.made_up_sites_b import made_up_boards  # noqa: F401 (used through pytestmark)
from tests.jobsearch.test_browser_work import NOW, _role
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "made_up_boards")

HOST = "careers.employer-one.test"
LIST = f"https://{HOST}/search?q=x"
HOST_ADDRESS = "93.184.216.34"  # what the fake resolver gives every name


@pytest.fixture(autouse=True)
def lit(monkeypatch):
    """Light checks on, the clock the test's own (`lit[0]` seconds)."""
    now = [1000.0]
    monkeypatch.setattr(light_check, "on", True)
    monkeypatch.setattr(light_check, "clock", lambda: now[0])
    return now


@pytest.fixture
async def stops(js):
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)
    yield
    host_stops.reset()


class FakeWriter:
    def __init__(self, site: "Site", where: tuple[str, int]):
        self.site, self.where, self.closed = site, where, False

    def write(self, data: bytes) -> None:
        self.site.written.append((self.where, data))

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True
        self.site.closed.append(self.where)

    async def wait_closed(self) -> None:
        return None


class FakeReader:
    def __init__(self, lines: list[bytes]):
        self.lines = list(lines)

    async def readline(self) -> bytes:
        return self.lines.pop(0) if self.lines else b""


class Site:
    """A fake network: what the page of every host answers (robots.txt has no file, 404) and the pings made at it. A
    ping is a connection opened (`opened`: where to, `written`: every byte sent, `closed`); `front` is what it meets:
    "up" (it connects), an exception class (raised), or a number (the proxy's status line).
    `seen` is every HTTP request."""

    def __init__(self, page=200, front="up"):
        self.page, self.front = page, front
        Site.current = self
        self.seen: list[tuple[str, str]] = []
        self.opened: list[tuple[str, int]] = []
        self.written: list[tuple[tuple[str, int], bytes]] = []
        self.closed: list[tuple[str, int]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        self.seen.append((host, path))
        what = 404 if path == "/robots.txt" else self.page
        if isinstance(what, type) and issubclass(what, Exception):
            raise what("no answer", request=request)
        return httpx.Response(what, text="ok")

    async def open(self, host: str, port: int):
        where = (host, port)
        self.opened.append(where)
        if isinstance(self.front, type) and issubclass(self.front, Exception):
            raise self.front("no connection")
        if egress.proxy_url():  # the proxy answers a CONNECT with a status line, headers, a blank line
            status = 200 if self.front == "up" else self.front
            lines = [f"HTTP/1.1 {status} x\r\n".encode(), b"Via: fake\r\n", b"\r\n"]
            return FakeReader(lines), FakeWriter(self, where)
        return FakeReader([]), FakeWriter(self, where)

    def pings(self) -> int:
        return len(self.opened)

    def robots_requests(self) -> int:
        return sum(1 for _, p in self.seen if p == "/robots.txt")

    def fetcher(self) -> polite.Fetcher:
        return polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(self)), per_host_seconds=0)


@pytest.fixture(autouse=True)
def network(monkeypatch):
    """Pings go to the last Site made; names resolve to a public address."""

    async def open_(host, port):
        return await Site.current.open(host, port)

    async def resolve(host, port):
        return ["93.184.216.34"]

    monkeypatch.setattr(polite, "_open", open_)
    monkeypatch.setattr(polite, "resolve", resolve)
    monkeypatch.setattr(egress.settings, "egress_proxy", "")
    monkeypatch.setattr(egress.settings, "egress_wanted", False)


async def _domain(host: str) -> BrowserDomain | None:
    async with db.session_factory()() as session:
        return await session.scalar(select(BrowserDomain).where(BrowserDomain.domain == host))


async def _all_domains() -> list[BrowserDomain]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(BrowserDomain))).all())


# --- the fetcher: a 403 on a list page ----------------------------------------------------------------------------


async def test_a_403_is_a_refusal_and_asks_the_site_nothing_more(stops):
    site = Site(page=403, front="up")
    with pytest.raises(polite.Refused, match="403"):
        await site.fetcher().get(LIST)
    domain = await _domain(HOST)
    assert domain is not None and domain.refusals == 1 and "light check" not in (domain.stopped_for or "")


@pytest.mark.parametrize("front", [ConnectionRefusedError, TimeoutError, OSError])
async def test_a_403_is_a_refusal_even_when_the_ping_after_it_does_not_connect(stops, front):
    """Changed on purpose (found in the 2026-12-01 code review, fetch-pacing-03; PRD 28.5e). Old: a 403 followed by a
    ping that did not connect was judged "down", no refusal recorded, and the host was read again. New: a 403 is an
    answer, so the refusal is recorded first and no ping follows it; the ping only tells a down site from our own line
    for a read that got no answer (a timeout, a load error). The owner's 2026-11-19 "one site down is not a refusal"
    is about 5xx and timeouts, which are unchanged."""
    site = Site(page=403, front=front)
    with pytest.raises(polite.Refused, match="403"):
        await site.fetcher().get(LIST)
    domain = await _domain(HOST)
    assert domain is not None and domain.refusals == 1 and site.pings() == 0


@pytest.mark.parametrize("front", [ConnectionRefusedError, TimeoutError])
async def test_a_site_that_gave_no_answer_and_does_not_connect_to_the_ping_is_down_and_no_refusal(stops, front):
    site = Site(page=httpx.ReadTimeout, front=front)
    with pytest.raises(httpx.ReadTimeout):
        await site.fetcher().get(LIST)
    assert site.pings() == 1 and await _domain(HOST) is None and host_stops.stopped_reason(LIST) is None


async def test_a_ping_that_is_not_answered_in_time_is_down_and_no_refusal(stops, monkeypatch):
    monkeypatch.setattr(light_check, "LIGHT_SECONDS", 0.05)
    site = Site(page=httpx.ReadTimeout)

    async def hangs(host, port):
        await asyncio.sleep(5)

    site.open = hangs
    with pytest.raises(httpx.ReadTimeout):
        await site.fetcher().get(LIST)
    assert await _domain(HOST) is None


async def test_one_ping_is_made_for_one_failure_and_it_is_no_request(stops, monkeypatch):
    # the failure is a page that did not answer: a 403 answered and is no longer pinged (fetch-pacing-03, PRD 28.5e)
    sent: list[str] = []
    monkeypatch.setattr(refusal_log, "sent", lambda host, **_kw: sent.append(host))
    site = Site(page=httpx.ReadTimeout, front="up")
    fetch = site.fetcher()
    with pytest.raises(httpx.ReadTimeout):
        await fetch.get(LIST)
    assert site.pings() == 1 and site.robots_requests() == 1  # the one ping, and the normal robots.txt read
    assert [path for _, path in site.seen] == ["/robots.txt", "/search"], "only the normal reads reached the site"
    assert fetch.requests == 2 and sent == [HOST, HOST], "robots.txt and the page count; the ping does not"


async def test_no_ping_follows_a_429_the_site_already_gave(stops):
    site = Site(page=429, front=ConnectionRefusedError)
    reply = await site.fetcher().get(LIST, patient=False)
    assert reply.status_code == 429
    assert site.pings() == 0  # no ping; the wait is as before


async def test_the_ping_asks_nothing_of_the_site_not_even_robots_txt(stops):
    """Old (until 2.41.0): a GET of the host's front page with the app's user agent. New (PRD 28.5e, 2026-11-29): a
    connection opened to the web port and closed at once, nothing written."""
    site = Site(page=httpx.ReadTimeout, front="up")  # a failure with no answer (a 403 is no longer pinged)
    with pytest.raises(httpx.ReadTimeout):
        await site.fetcher().get(LIST)
    assert site.opened == [(HOST_ADDRESS, 443)] and site.written == [] and site.closed == [(HOST_ADDRESS, 443)]
    assert site.robots_requests() == 1


@pytest.mark.parametrize(("url", "port"),
                         [("http://plain.example.test/x", 80), ("https://plain.example.test:8443/x", 8443)])
async def test_the_ping_goes_to_the_web_port_the_address_names(stops, url, port):
    site = Site()
    assert await site.fetcher().ping(url) is True
    assert site.opened == [(HOST_ADDRESS, port)]


async def test_through_the_tunnel_a_connect_to_the_proxy_is_the_only_thing_written_and_nothing_reaches_the_site(
        stops, monkeypatch):
    monkeypatch.setattr(egress.settings, "egress_proxy", "http://127.0.0.1:8630")
    site = Site(page=403, front="up")
    assert await site.fetcher().ping(LIST) is True
    assert site.opened == [("127.0.0.1", 8630)], "the connection is the proxy's, never the site's"
    assert [where for where, _ in site.written] == [("127.0.0.1", 8630)]
    assert site.written[0][1] == f"CONNECT {HOST}:443 HTTP/1.1\r\nHost: {HOST}:443\r\n\r\n".encode()
    assert site.closed == [("127.0.0.1", 8630)] and site.seen == []


async def test_through_the_tunnel_a_proxy_that_cannot_reach_the_site_is_a_ping_that_did_not_connect(stops, monkeypatch):
    monkeypatch.setattr(egress.settings, "egress_proxy", "http://127.0.0.1:8630")
    site = Site(front=502)
    assert await site.fetcher().ping(LIST) is False
    verdict = await light_check.after(site.fetcher(), LIST)
    assert verdict.kind == light_check.DOWN


async def test_with_the_tunnel_wanted_and_not_up_nothing_is_pinged_directly(stops, monkeypatch):
    monkeypatch.setattr(egress.settings, "egress_wanted", True)
    site = Site()
    with pytest.raises(egress.EgressDown):
        await site.fetcher().ping(LIST)
    assert site.opened == []


async def test_a_ping_of_an_address_that_is_not_public_asks_nothing(stops, monkeypatch):
    site = Site()
    assert await site.fetcher().ping("https://127.0.0.1/") is None
    async def private(host, port):
        return ["10.0.0.5"]

    monkeypatch.setattr(polite, "resolve", private)
    assert await site.fetcher().ping(LIST) is None
    assert site.opened == []


# --- the fetcher: a page that did not load ------------------------------------------------------------------------


async def test_a_timeout_with_the_site_up_is_judged_as_before_with_its_normal_tries(stops):
    site = Site(page=httpx.ReadTimeout, front="up")
    with pytest.raises(httpx.ReadTimeout):
        await site.fetcher().get(LIST)
    assert site.pings() == 1 and await _domain(HOST) is None


async def test_a_timeout_where_the_ping_connects_is_never_a_refusal(stops):
    """Removed (PRD 28.5e): a ping has no answer to refuse with, so "the light check was refused too" is gone."""
    site = Site(page=httpx.ReadTimeout, front="up")
    with pytest.raises(httpx.ReadTimeout):
        await site.fetcher().get(LIST)
    assert host_stops.stopped_reason(LIST) is None


# --- our own connection --------------------------------------------------------------------------------------------


def _down(site: Site, host: str):
    return site.fetcher().get(f"https://{host}/search")


async def test_three_hosts_down_in_a_row_pause_reading_and_give_no_refusal(stops, lit):
    site = Site(page=httpx.ConnectError, front=ConnectionRefusedError)
    for host in ("one-site.test", "two-site.test"):
        with pytest.raises(httpx.ConnectError):
            await _down(site, host)
        assert not light_check.paused()
        lit[0] += 30
    with pytest.raises(polite.OwnConnectionDown):
        await _down(site, "three-site.test")
    assert light_check.paused()
    assert not any([await _domain(h) for h in ("one-site.test", "two-site.test", "three-site.test")])
    before = (len(site.seen), site.pings())
    with pytest.raises(polite.OwnConnectionDown):  # while paused nothing is asked of any host
        await site.fetcher().get("https://four-site.test/search")
    assert (len(site.seen), site.pings()) == before


async def test_a_ping_that_connects_lets_reading_go_on(stops, lit):
    site = Site(page=httpx.ConnectError, front=ConnectionRefusedError)
    for host in ("one-site.test", "two-site.test", "three-site.test"):
        with pytest.raises((httpx.ConnectError, polite.OwnConnectionDown)):
            await _down(site, host)
    assert light_check.paused()
    site.page, site.front = 200, "up"
    lit[0] += light_check.RESUME_EVERY - 1
    assert await light_check.resume(site.fetcher()) is True, "too soon to look again"
    lit[0] += 2
    assert await light_check.resume(site.fetcher()) is False
    assert (await site.fetcher().get("https://four-site.test/search")).status_code == 200


async def test_three_hosts_over_more_than_ten_minutes_are_not_our_connection(stops, lit):
    site = Site(page=httpx.ConnectError, front=ConnectionRefusedError)
    for host in ("one-site.test", "two-site.test", "three-site.test"):
        with pytest.raises(httpx.ConnectError):
            await _down(site, host)
        lit[0] += 400
    assert not light_check.paused()


async def test_an_answer_between_ends_the_run_of_failures(stops, lit):
    site = Site(page=httpx.ConnectError, front=ConnectionRefusedError)
    for host in ("one-site.test", "two-site.test"):
        with pytest.raises(httpx.ConnectError):
            await _down(site, host)
    with pytest.raises(polite.Refused):
        await Site(page=403, front="up").fetcher().get("https://up-site.test/search")
    with pytest.raises(httpx.ConnectError):
        await _down(site, "three-site.test")
    assert not light_check.paused()


async def test_the_same_host_failing_three_times_is_one_host_down(stops):
    site = Site(page=httpx.ConnectError, front=ConnectionRefusedError)
    fetch = site.fetcher()
    for _ in range(3):
        with pytest.raises(httpx.ConnectError):
            await fetch.get("https://one-site.test/search")
    assert not light_check.paused()


async def test_with_light_checks_off_nothing_is_asked_and_nothing_pauses(monkeypatch):
    monkeypatch.setattr(light_check, "on", False)
    site = Site()
    verdict = await light_check.after(site.fetcher(), "https://x.example.test/")
    assert verdict.kind == light_check.UP and not light_check.paused() and site.seen == []


# --- a session's or the code worker's hand-back --------------------------------------------------------------------


@pytest.fixture
def web(monkeypatch):
    """The fetcher the hand-back's ping uses: its answers are the test's."""
    site = Site()
    monkeypatch.setattr(polite, "make", site.fetcher)
    return site


async def _blocked(note: str) -> BrowserItem:
    await browser_world(extra_sites=False)
    await _role(1)
    got = await next_item(WORKER, NOW)
    await hand_back(WORKER, got["item"]["item_id"], "blocked", now=NOW, note=note)
    async with db.session_factory()() as session:
        return await session.get(BrowserItem, uuid.UUID(got["item"]["item_id"]))


NO_ANSWER = "the page would not load and showed nothing"


async def test_a_blocked_hand_back_whose_site_answers_the_light_check_is_blocked_as_before(js, web):
    web.front = "up"
    row = await _blocked(NO_ANSWER)
    assert row.last_result == "blocked" and web.pings() == 1


async def test_a_blocked_hand_back_whose_site_is_down_is_a_failure_and_no_stop(js, web, stops):
    web.front = ConnectionRefusedError
    row = await _blocked(NO_ANSWER)
    assert row.last_result != "blocked" and "found the site down" in row.last_note
    assert not any(r.refusals for r in await _all_domains())


async def test_a_blocked_hand_back_for_a_stopped_host_is_not_light_checked(js, web, stops, monkeypatch):
    monkeypatch.setattr(host_stops, "stopped_reason", lambda host, now=None: "rested until off hours")
    row = await _blocked("HTTP 403 forbidden: a bot check")
    assert row.last_result == "blocked" and web.pings() == 0


async def test_a_rate_limit_hand_back_is_not_light_checked(js, web):
    row = await _blocked("429 too many requests")
    assert row.last_result == "blocked" and web.pings() == 0


async def test_the_third_site_down_in_a_row_waits_the_item_with_no_refusal_and_pauses_hand_outs(js, web, stops):
    web.front = ConnectionRefusedError
    await light_check.after(web.fetcher(), "https://one-site.test/")
    await light_check.after(web.fetcher(), "https://two-site.test/")
    row = await _blocked(NO_ANSWER)
    assert row.state == "waiting" and row.last_result != "blocked"
    assert light_check.paused()
    assert not any(r.refusals for r in await _all_domains())
    async with db.session_factory()() as session:
        assert await browser_items._why_not(session, OWNER, WORKER, NOW) == light_check.PAUSED_WORDS


async def test_a_paused_hand_out_asks_the_exit_country_again_and_looks_once(js, web, lit, monkeypatch):
    web.front = ConnectionRefusedError
    for host in ("one", "two", "three"):
        await light_check.after(web.fetcher(), f"https://{host}-site.test/")
    assert light_check.paused()
    asked: list[float] = []

    async def verify(settings, *, max_age=0.0):
        asked.append(max_age)

    monkeypatch.setattr(browser_items.egress, "wanted", lambda settings: True)
    monkeypatch.setattr(browser_items.egress, "verify", verify)
    web.front = "up"
    lit[0] += light_check.RESUME_EVERY + 1
    async with db.session_factory()() as session:
        await browser_items._verify_egress(session, OWNER)
    assert asked == [0.0] and not light_check.paused()


async def test_a_blocked_hand_back_that_shows_a_bot_check_is_an_answer_and_is_not_pinged(js, web, stops):
    """Found in the 2026-12-01 code review (fetch-pacing-03): a page that showed a bot check answered, so a ping that
    did not connect must not turn it into a "site down"."""
    web.front = ConnectionRefusedError
    row = await _blocked("HTTP 403 forbidden: a bot check")
    assert row.last_result == "blocked" and web.pings() == 0 and not light_check.paused()


# --- an answer is an answer (found in the 2026-12-01 code review, fetch-pacing-01, -02, -03, -09; PRD 28.5e) ----------


async def test_three_dead_hosts_with_a_good_read_between_them_do_not_pause(stops, lit):
    dead = Site(page=httpx.ConnectError, front=ConnectionRefusedError)
    with pytest.raises(httpx.ConnectError):
        await _down(dead, "one-site.test")
    with pytest.raises(httpx.ConnectError):
        await _down(dead, "two-site.test")
    assert (await Site(page=200).fetcher().get("https://good-site.test/search")).status_code == 200
    with pytest.raises(httpx.ConnectError):
        await _down(dead, "three-site.test")
    assert not light_check.paused()


async def test_three_dead_hosts_of_one_platform_are_one_platform_down_not_our_connection(stops, lit):
    site = Site(page=httpx.ConnectError, front=ConnectionRefusedError)
    for host in ("a.jobs.example.test", "b.jobs.example.test", "c.jobs.example.test"):
        with pytest.raises(httpx.ConnectError):
            await _down(site, host)
    assert not light_check.paused()


async def test_a_page_the_browser_loaded_is_an_answer_too(stops, lit):
    site = Site(page=httpx.ConnectError, front=ConnectionRefusedError)
    for host in ("one-site.test", "two-site.test"):
        with pytest.raises(httpx.ConnectError):
            await _down(site, host)
    light_check.answered("https://loaded-site.test/jobs")
    with pytest.raises(httpx.ConnectError):
        await _down(site, "three-site.test")
    assert not light_check.paused()


async def test_a_pause_whose_hosts_stay_dead_ends_once_the_host_that_answered_last_connects(stops, lit, monkeypatch):
    site = Site(page=httpx.ConnectError, front=ConnectionRefusedError)
    light_check.answered("https://good-site.test/")
    for host in ("one-site.test", "two-site.test", "three-site.test"):
        with pytest.raises((httpx.ConnectError, polite.OwnConnectionDown)):
            await _down(site, host)
    assert light_check.paused()
    lit[0] += light_check.RESUME_EVERY + 1
    pinged: list[str] = []

    async def ping(self, url):
        pinged.append(urlsplit(url).hostname)
        return pinged[-1] == "good-site.test"

    monkeypatch.setattr(polite.Fetcher, "ping", ping)
    assert await light_check.resume(site.fetcher()) is False
    assert pinged == ["good-site.test"] and not light_check.paused()


async def test_a_pause_ends_at_its_ceiling_when_nothing_connects_and_the_next_failure_counts_afresh(stops, lit):
    site = Site(page=httpx.ConnectError, front=ConnectionRefusedError)
    for host in ("one-site.test", "two-site.test", "three-site.test"):
        with pytest.raises((httpx.ConnectError, polite.OwnConnectionDown)):
            await _down(site, host)
    assert light_check.paused()
    lit[0] += light_check.PAUSE_CEILING + 1
    assert await light_check.resume(site.fetcher()) is False and not light_check.paused()
    with pytest.raises(httpx.ConnectError):  # one failure alone does not pause again
        await _down(site, "four-site.test")
    assert not light_check.paused()


async def test_a_ping_that_runs_out_of_its_turn_does_not_drop_the_failure_it_follows(stops, monkeypatch):
    site = Site(page=httpx.ReadTimeout, front="up")
    fetch = site.fetcher()
    real = fetch._wait_turn
    calls: list[str] = []

    async def wait_turn(host):
        calls.append(host)
        if len(calls) >= 3:  # robots.txt, the page, then the ping at a block's end
            raise groups.TurnTimeUp("the block ended")
        await real(host)

    monkeypatch.setattr(fetch, "_wait_turn", wait_turn)
    with pytest.raises(httpx.ReadTimeout):
        await fetch.get(LIST)
    assert len(calls) == 3
