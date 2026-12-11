"""The app records which hosts sit behind Cloudflare (the owner, 2026-11-24: "yes, record it", then "ok. Then yes" to
recording only): a `cf-ray` header, or `server: cloudflare` in any case, on an answer the app already had marks the host
with when it was last seen; no request is added; and Where to look carries it on the site's row. Made-up hosts; no
network."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.errors import Busy
from app.jobsearch.browser import camoufox as cf
from app.jobsearch.fetch import cloudflare, host_stops, polite, robots_kept
from app.jobsearch.models import CloudflareHost
from app.sites import where_view
from app.sites.models import Site
from tests.jobsearch.test_camoufox_crash_recovery import Tab, _driver
from tests.support import DEFAULT_OWNER as OWNER

HOST = "careers.example.test"
NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)


@pytest.fixture
async def stops(js):
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER, NOW)
    cloudflare.reset()
    yield
    host_stops.reset()
    cloudflare.reset()


async def marked() -> dict[str, datetime]:
    async with db.session_factory()() as session:
        return await cloudflare.seen(session, OWNER)


def fetcher(headers: dict, seen: list | None = None) -> polite.Fetcher:
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text="<html>Jobs</html>", headers=headers)

    return polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)


def test_cf_ray_or_the_server_name_in_any_case_is_behind_cloudflare_and_nothing_else_is():
    assert cloudflare.behind({"cf-ray": "8a1b2c-AMS"})
    assert cloudflare.behind({"CF-Ray": "8a1b2c-AMS"})
    assert cloudflare.behind({"Server": "Cloudflare"})
    assert cloudflare.behind(httpx.Headers({"server": "CLOUDFLARE"}))
    assert not cloudflare.behind({"server": "nginx"})
    assert not cloudflare.behind({"cf-ray": " "})
    assert not cloudflare.behind(None) and not cloudflare.behind({})


async def test_a_reply_with_cf_ray_marks_the_host(stops):
    await fetcher({"cf-ray": "8a1b2c-AMS"}).get(f"https://{HOST}/jobs")
    assert list(await marked()) == [HOST]


async def test_a_reply_with_server_cloudflare_marks_the_host(stops):
    await fetcher({"Server": "cloudflare"}).get(f"https://www.{HOST}/jobs")
    assert list(await marked()) == [HOST], "the same host with or without www"


async def test_a_reply_without_either_leaves_the_host_unmarked(stops):
    await fetcher({"server": "nginx"}).get(f"https://{HOST}/jobs")
    assert await marked() == {}


async def test_the_mark_costs_no_request(stops):
    plain, behind = [], []
    await fetcher({"server": "nginx"}, plain).get(f"https://{HOST}/jobs")
    async with db.session_factory()() as session:  # robots.txt is read once and kept; this one asks again to compare
        await robots_kept.forget(session, OWNER, HOST)
        await session.commit()
    await fetcher({"cf-ray": "8a1b2c-AMS"}, behind).get(f"https://{HOST}/jobs")
    assert behind == plain == [f"https://{HOST}/robots.txt", f"https://{HOST}/jobs"]


async def test_the_mark_is_written_after_the_hosts_turn_is_given_up(stops, monkeypatch):
    """Found in the 2026-12-01 code review (fetch-pacing-06): the write ran inside the request's turn, so a slow write
    held the host's lock and the job system's lease."""
    fetch = fetcher({"cf-ray": "8a1b2c-AMS"})
    held: list[bool] = []
    real = cloudflare.record

    async def record(host, headers, now=None):
        held.append(any(lock.locked() for lock in fetch._open.values()))
        await real(host, headers, now)

    monkeypatch.setattr(cloudflare, "record", record)
    await fetch.get(f"https://{HOST}/jobs")
    assert held and not any(held)


async def test_seen_again_later_moves_when_it_was_last_seen_and_a_second_one_soon_after_writes_nothing(stops):
    await cloudflare.record(HOST, {"cf-ray": "a"}, NOW)
    await cloudflare.record(HOST, {"cf-ray": "b"}, NOW + timedelta(minutes=5))
    assert await marked() == {HOST: NOW}, "within the hour: left alone"
    await cloudflare.record(HOST, {"cf-ray": "c"}, NOW + timedelta(hours=2))
    assert await marked() == {HOST: NOW + timedelta(hours=2)}
    async with db.session_factory()() as session:
        assert len((await session.scalars(select(CloudflareHost))).all()) == 1


async def test_nothing_is_written_until_the_host_stops_are_loaded(js):
    host_stops.reset()
    await cloudflare.record(HOST, {"cf-ray": "a"}, NOW)
    assert await marked() == {}


async def test_the_page_browsers_main_document_answer_marks_the_host(stops, tmp_path, monkeypatch):
    class Page(Tab):
        async def goto(self, address, **options):
            return SimpleNamespace(status=200, url=address, headers={"cf-ray": "8a1b2c-AMS"})

    monkeypatch.setattr(cf, "SETTLE_SECONDS", 0)
    driver = _driver(tmp_path)
    await driver.navigate(driver.context.add(Page()), f"https://{HOST}/jobs")
    assert list(await marked()) == [HOST]


async def test_the_site_row_carries_when_a_host_of_it_was_last_seen_behind_cloudflare(stops):
    async with db.session_factory()() as session:
        for url in (f"https://{HOST}/jobs", "https://other.example.test/jobs"):
            session.add(Site(owner=OWNER, url=url, kind="employer", created_at=NOW))
        await session.commit()
    await cloudflare.record(HOST, {"cf-ray": "a"}, NOW)
    async with db.session_factory()() as session:
        rows = {r["url"]: r for r in await where_view.listing(session, OWNER)}
    assert rows[f"https://{HOST}/jobs"]["cloudflare_seen_at"] == "2026-11-24T12:00:00+00:00"
    assert rows["https://other.example.test/jobs"]["cloudflare_seen_at"] is None


async def test_marks_gather_and_are_written_in_one_write_a_minute_each_with_its_own_seen_time(stops):
    await cloudflare.record("a.example.test", {"cf-ray": "1"}, NOW)  # the first write of the minute
    await cloudflare.record("b.example.test", {"cf-ray": "2"}, NOW + timedelta(seconds=10))
    await cloudflare.record("c.example.test", {"cf-ray": "3"}, NOW + timedelta(seconds=20))
    assert list(await marked()) == ["a.example.test"], "within the minute: held in memory"
    await cloudflare.record("d.example.test", {"cf-ray": "4"}, NOW + timedelta(seconds=70))
    assert await marked() == {
        "a.example.test": NOW,
        "b.example.test": NOW + timedelta(seconds=10),
        "c.example.test": NOW + timedelta(seconds=20),
        "d.example.test": NOW + timedelta(seconds=70),
    }, "each host keeps the time it was seen, not the time of the write"


async def test_a_failed_write_keeps_the_marks_logs_no_error_and_is_tried_again_next_minute(stops, monkeypatch, caplog):
    real = cloudflare.mark_all
    calls = []

    async def busy(session, owner, seen):
        calls.append(dict(seen))
        if len(calls) == 1:
            raise Busy("another call is writing")
        await real(session, owner, seen)

    monkeypatch.setattr(cloudflare, "mark_all", busy)
    with caplog.at_level("DEBUG"):
        await cloudflare.record(HOST, {"cf-ray": "a"}, NOW)
    assert await marked() == {}
    assert not [r for r in caplog.records if r.levelname in ("ERROR", "CRITICAL")], "a busy turn is not an error"
    await cloudflare.record("other.example.test", {"cf-ray": "b"}, NOW + timedelta(seconds=30))
    assert len(calls) == 1, "not retried within the minute"
    await cloudflare.record("other.example.test", {"cf-ray": "b"}, NOW + timedelta(seconds=61))
    assert await marked() == {HOST: NOW, "other.example.test": NOW + timedelta(seconds=61)}
