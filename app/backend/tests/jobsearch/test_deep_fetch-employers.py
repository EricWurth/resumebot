"""Defects of the fetch and employers deep review (findings 25, 26, 49, 50, 51, 52). Made-up hosts; no network."""

from datetime import timedelta
from types import SimpleNamespace

import pytest

from app import db
from app.jobsearch.browser import go_checks
from app.jobsearch.employers import follow, resolve
from app.jobsearch.fetch import fault, groups, host_stops, polite
from app.jobsearch.models import BrowserDomain
from app.timeutil import utc_now
from tests.jobsearch.test_host_stops_board_scope import A_KEY, SHARED, A, shared  # noqa: F401  (a fixture)
from tests.support import DEFAULT_OWNER as OWNER


def test_a_captcha_note_that_says_the_browser_could_not_is_a_refusal():
    said = fault.judge(fault.Note("CAPTCHA shown; the browser could not get past it"))
    assert said.whose is fault.Whose.SITE_REFUSED


def test_a_plain_browser_failure_note_is_still_our_own():
    assert fault.judge(fault.Note("the tab would not open")).whose is fault.Whose.OUR_CODE


async def test_a_refusal_in_flight_when_the_host_stop_began_counts_nothing_for_the_board(shared):  # noqa: F811
    host_stops._stopped[SHARED] = "the host refused"  # pyright: ignore[reportPrivateUsage]
    host_stops._ends[SHARED] = utc_now() + timedelta(hours=20)  # pyright: ignore[reportPrivateUsage]
    await host_stops.record_fetch_refusal(A, 403, "late")
    assert A_KEY not in host_stops._stopped  # pyright: ignore[reportPrivateUsage]
    async with db.session_factory()() as session:
        rows = (await session.execute(BrowserDomain.__table__.select().where(BrowserDomain.domain == A_KEY))).all()
    assert rows == []


def test_the_three_domain_helpers_agree_on_second_level_labels():
    hosts = ("jobs.example.or.jp", "x.example.ne.jp", "careers.example.go.jp", "jobs.example.co.uk", "a.b.example.test")
    for host in hosts:
        assert follow.base_domain(host) == go_checks._site(host) == polite.platform_of(host)  # pyright: ignore[reportPrivateUsage]
    assert follow.base_domain("jobs.example.or.jp") == "example.or.jp"


def _employers(n):
    return [SimpleNamespace(id=i, careers_url=f"https://c{i}.example.test/jobs") for i in range(n)]


async def test_the_nights_limit_is_not_spent_on_stopped_hosts(monkeypatch):
    from app.jobsearch.browser import camoufox

    rows = _employers(4)

    async def wanting(*_a, **_k):
        return rows

    async def held(*_a, **_k):
        return {}

    seen = []

    def banned(url, employer):
        seen.append(employer.id)
        raise RuntimeError("stop here")

    monkeypatch.setattr(camoufox, "installed", lambda: True)
    monkeypatch.setattr(resolve, "_wanting_look", wanting)
    monkeypatch.setattr(resolve, "held_boards", held)
    monkeypatch.setattr(resolve, "_look_ban", banned)
    monkeypatch.setattr(host_stops, "stopped_reason",
                        lambda url, now=None: "stopped" if "c0." in url or "c1." in url else None)

    class _S:
        pass

    monkeypatch.setattr(resolve.db, "release_if_free", lambda *_a, **_k: _noop())
    with pytest.raises(RuntimeError):
        await resolve.look(_S(), OWNER, limit=2)
    assert seen == [2]  # the first two are stopped: the two places go to the next two, the first of which is looked at


async def _noop():
    return None


async def test_a_careers_page_429_rests_the_host_and_is_no_counted_refusal(monkeypatch):
    from app.jobsearch.browser import camoufox

    async def wanting(*_a, **_k):
        return _employers(1)

    async def held(*_a, **_k):
        return {}

    async def page(url):
        return url, [], "answered 429", "", 429

    async def gap(*_a, **_k):
        return 0.0

    async def sleep(*_a, **_k):
        return None

    got = []

    async def refusal(url, status, why, via=None, path="page"):
        got.append((status, via))

    monkeypatch.setattr(camoufox, "installed", lambda: True)
    monkeypatch.setattr(resolve, "_wanting_look", wanting)
    monkeypatch.setattr(resolve, "held_boards", held)
    monkeypatch.setattr(resolve, "_look_ban", lambda *_a: None)
    monkeypatch.setattr(resolve, "_page_of", page)
    monkeypatch.setattr(resolve, "_page_gap", gap)
    monkeypatch.setattr(resolve.polite, "pace_of", lambda host: 0.0)
    monkeypatch.setattr(host_stops, "stopped_reason", lambda *_a, **_k: None)
    rested = []

    async def rest(host, why):
        rested.append(host)

    monkeypatch.setattr(host_stops, "record_fetch_refusal", refusal)
    monkeypatch.setattr(host_stops, "record_fetch_rest", rest)
    monkeypatch.setattr(resolve.db, "release_if_free", lambda *_a, **_k: _noop())
    monkeypatch.setattr("app.jobsearch.browser.code.sleep", sleep)

    async def reaim(*_a, **_k):
        return None

    monkeypatch.setattr(resolve.where, "reaim_sites", reaim)
    await resolve.look(SimpleNamespace(), OWNER)
    assert got == [] and rested == ["c0.example.test"]  # old: a counted refusal with status 429


async def test_a_careers_page_load_takes_the_job_systems_page_lease(monkeypatch):
    from app.jobsearch.browser import camoufox

    asked = []

    class _Lease:
        async def __aenter__(self):
            asked.append("lease")
            raise groups.TurnTimeUp("busy")

        async def __aexit__(self, *_a):
            return False

    monkeypatch.setattr(groups, "page_turn_lease", lambda host: _Lease())
    monkeypatch.setattr(camoufox, "shared", lambda: pytest.fail("a tab was opened with no lease"))
    with pytest.raises(groups.TurnTimeUp):
        await resolve._page_of("https://c.example.test/jobs")  # pyright: ignore[reportPrivateUsage]
    assert asked == ["lease"]
