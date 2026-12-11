"""Deep review 2 (2026-12-07), the polite-follow lane: a ping made by a fetcher built inside `direct_ok` stays direct
whatever context it is called in (item 47); the in-memory "robots.txt unread" mark ends with the owner's day, not only
after twelve hours (item 72); one tenant host's robots.txt refusal holds that board host, not its whole job system
(item 11, the owner, 2026-12-07); a refusal at a neighbour host of an added site pauses it 48 hours, never for good
(item 82, the owner, 2026-12-07). Made-up hosts, fake transports, injected clocks; no network."""

from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import httpx
import pytest

from app import db, egress
from app.jobsearch.fetch import host_stops, polite, refusal_log, robots_kept
from app.jobsearch.postings import site_reads
from app.sites import added, feed_read, registry, robots_refused
from app.sites.added import Added
from app.timeutil import utc_now
from tests.sites.builders import SYSTEM_A
from tests.sites.test_job_systems import _world
from tests.support import DEFAULT_OWNER as OWNER

HOST = "careers.employer-two.test"
PRIVATE = f"https://{HOST}/private/x"


# --- item 47: the ping is direct where its fetcher was made direct ---------------------------------------------------


async def test_a_ping_by_a_fetcher_made_under_direct_ok_raises_no_egress_down_outside_it(monkeypatch):
    monkeypatch.setattr(egress.settings, "egress_wanted", True)
    monkeypatch.setattr(egress.settings, "egress_proxy", "")
    asked = []

    async def direct(host, port):
        asked.append((host, port))
        return True

    monkeypatch.setattr(polite, "_connect_direct", direct)
    with polite.direct_ok():
        fetcher = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200))),
                                 per_host_seconds=0)
    assert await fetcher.ping("https://posting.example.test/x") is True
    assert asked == [("posting.example.test", 443)]


async def test_a_ping_by_a_fetcher_made_outside_direct_ok_still_refuses_when_the_vpn_is_down(monkeypatch):
    monkeypatch.setattr(egress.settings, "egress_wanted", True)
    monkeypatch.setattr(egress.settings, "egress_proxy", "")
    fetcher = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200))),
                             per_host_seconds=0)
    with pytest.raises(egress.EgressDown):
        await fetcher.ping("https://posting.example.test/x")


# --- item 72: the unread mark ends with the owner's day --------------------------------------------------------------


class Site:
    def __init__(self):
        self.reads = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            self.reads += 1
            return httpx.Response(503, text="down")
        return httpx.Response(200, text="ok")

    def fetcher(self) -> polite.Fetcher:
        return polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(self)), per_host_seconds=0)


@pytest.fixture
async def stored(js, monkeypatch):
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)
    wall = [datetime(2026, 12, 1, 23, 0, tzinfo=UTC)]
    mono = [1000.0]
    monkeypatch.setattr(robots_kept, "utc_now", lambda: wall[0])
    monkeypatch.setattr(polite, "CLOCK", lambda: mono[0])
    polite.forget_robots()
    yield wall, mono
    polite.forget_robots()
    host_stops.reset()
    refusal_log.new_night("none")


async def test_the_in_memory_unread_mark_ends_at_the_owners_midnight(stored):
    wall, mono = stored
    site = Site()
    assert await site.fetcher().allows(PRIVATE) is True
    wall[0] += timedelta(hours=8)  # inside the twelve hours, but the owner's next calendar day
    mono[0] += 8 * 3600
    assert await site.fetcher().allows(PRIVATE) is True
    assert site.reads == 2, "asked again on the new day"


async def test_the_in_memory_unread_mark_holds_inside_the_day(stored):
    wall, mono = stored
    wall[0] = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)
    site = Site()
    await site.fetcher().allows(PRIVATE)
    wall[0] += timedelta(minutes=30)
    mono[0] += 1800
    await site.fetcher().allows(PRIVATE)
    assert site.reads == 1


# --- item 11: one tenant's refusal does not rest the system ----------------------------------------------------------


def _tenant_system() -> tuple[str, str]:
    """A job system whose list is read on each board's own host, and a made-up board host of it."""
    for runbook in registry.current().runbooks:
        read = feed_read.of(runbook) if runbook.kind == "job_system" else None
        host = urlsplit(read.url).hostname if read is not None else None
        if host and "{" in host:
            import re
            return runbook.key, re.sub(r"\{[^}]*\}", "acme", host)
    pytest.skip("no job system reads each board on its own host")


async def test_one_tenant_hosts_refusal_holds_that_board_host_only(js):
    key, host = _tenant_system()
    other = host.replace("acme", "other")
    assert robots_refused.system_of(host) == key
    async with db.session_factory()() as session:
        await robots_refused.record(session, OWNER, f"robots.txt on {host} asks not to read /x", utc_now())
        assert key not in await robots_refused.systems(session, OWNER), "the system is not rested"
        assert await robots_refused.hosts(session, OWNER) == {host}
        assert other not in await robots_refused.hosts(session, OWNER)


# --- item 82: a neighbour host of an added site ----------------------------------------------------------------------


def test_a_neighbour_host_of_an_added_site_ends_with_the_night_and_is_an_added_site(js):
    added.replace({"board.example.test": Added()})
    try:
        assert registry.ends_with_the_night("jobs.board.example.test") is True
        assert host_stops.ends_with_the_night("jobs.board.example.test") is True
        assert host_stops.is_added_site("jobs.board.example.test") is True
        assert host_stops.ends_with_the_night("elsewhere.other.test") is False
    finally:
        added.clear()


async def test_the_nights_read_leaves_a_refused_tenant_board_host_to_the_employers_own_page(js, monkeypatch):
    """Item 11 follow-through (the owner, 2026-12-07; deep review 2): the host-only hold has a consumer. A board whose
    tenant host robots.txt refused is left out of the built-in read, while another board of the same system and a board
    of another system are still read."""
    monkeypatch.setattr(robots_refused, "per_tenant", lambda key: key == SYSTEM_A)
    monkeypatch.setattr(robots_refused, "system_of", lambda host: SYSTEM_A if host.endswith(".tenant.test") else None)
    monkeypatch.setattr(robots_refused, "read_host", lambda key, board: (
        f"{board['slug']}.tenant.test" if key == SYSTEM_A and board and board.get("slug") else None))
    async with db.session_factory()() as session:
        world = await _world(session)
        await robots_refused.record(session, OWNER, "robots.txt on acme.tenant.test asks not to read /x", utc_now())
        assert await robots_refused.systems(session, OWNER) == set()
        assert await robots_refused.hosts(session, OWNER) == {"acme.tenant.test"}
        built_in, _ = await site_reads.plan(session, OWNER, list(world.values()))
        names = {e.name for e in built_in}
        assert "Acme" not in names, "the refused board host is not asked again tonight"
        assert {"Borealis", "Cirrus"} <= names, "another board of the system, and another system, are still read"
