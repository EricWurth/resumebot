"""A second "too many requests" after the wait the site asked for is a soft limit (docs/PRD.md 28.5a; the owner,
2026-11-21: "Yes, rest it"): the host, and the whole job-system group a job system's tenants share, rest until the
owner's next off hours start, counting toward no stop for good, and the read ends.
A 429 that clears on the retry rests nothing.
Made-up hosts and job systems; no network."""

from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import adapters
from app.jobsearch.fetch import groups, host_stops, polite
from app.jobsearch.models import BrowserDomain
from app.sites import registry
from tests.support import DEFAULT_OWNER as OWNER


@pytest.fixture
def system(monkeypatch):
    """One made-up job system, `sysa`, read through an adapter, with hosts under `sysa.test`."""
    boards = {"sysa.test": SimpleNamespace(key="sysa", name="Sysa Jobs", kind="job_system", public_api=True)}

    def for_host(host):
        host = (host or "").lower()
        return next((r for d, r in boards.items() if host == d or host.endswith("." + d)), None)

    monkeypatch.setattr(registry, "for_host", for_host)
    real = registry.current()

    class Stand:  # the real registry, with the made-up runbook
        runbooks = list(boards.values())

        def __getattr__(self, name):
            return getattr(real, name)

    monkeypatch.setattr(registry, "current", Stand)
    monkeypatch.setitem(adapters.ADAPTERS, "sysa", object())


def _fetcher(handle) -> polite.Fetcher:
    """The site's answers are the test's, except that it has no robots.txt: an answer that is not a file or no file (a
    429 or a 403 for it too) is no word that everything is allowed, and nothing is read (the owner, 2026-11-27)."""
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404) if request.url.path == "/robots.txt" else handle(request)

    return polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(answer)), per_host_seconds=0)


async def _row(key: str) -> BrowserDomain | None:
    async with db.session_factory()() as session:
        return await session.scalar(select(BrowserDomain).where(
            BrowserDomain.owner == OWNER, BrowserDomain.domain == key))


async def _loaded() -> None:
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)


def _too_many(request: httpx.Request) -> httpx.Response:
    return httpx.Response(429, headers={"Retry-After": "0"})


async def test_a_double_429_rests_the_job_system_group_to_the_next_off_hours_and_the_read_ends_unread(js, system):
    await _loaded()
    asked: list[str] = []

    def handle(request):
        if request.url.path == "/jobs":  # robots.txt is asked too
            asked.append(request.url.host)
        return _too_many(request)

    try:
        with pytest.raises(polite.Refused):
            await _fetcher(handle).get("https://acme.sysa.test/jobs")
        assert asked == ["acme.sysa.test"] * 2
        assert host_stops.stopped_reason("acme.sysa.test") and host_stops.stopped_reason("beta.sysa.test")
        group = await _row("system:sysa")
        assert group is not None and group.stopped_until is not None and group.refusals == 0
        # the next read of any tenant is not sent at all: the rest holds
        with pytest.raises(polite.Refused, match="stopped"):
            await _fetcher(handle).get("https://beta.sysa.test/jobs")
        assert len(asked) == 2
    finally:
        host_stops.reset()


@pytest.fixture
def slept(monkeypatch):
    """The fetcher's and the pacer's sleeps replaced by a clock they move: what was waited, at no cost."""
    clock, seconds = [1000.0], []

    async def sleep(wait, *args):
        seconds.append(wait)
        clock[0] += wait

    monkeypatch.setattr(polite.asyncio, "sleep", sleep)
    monkeypatch.setattr(groups, "sleep", sleep)
    monkeypatch.setattr(groups, "now", lambda: clock[0])
    return seconds


async def test_a_429_asking_no_wait_is_a_back_off_for_the_retry_and_for_the_whole_job_system(js, system, slept):
    """Found live 2026-11-27: the retry waited 5 s, under the system's 6 s gap, so it went at the ordinary pace."""
    await _loaded()
    answers = iter([429, 200, 200])
    try:
        fetch = _fetcher(lambda r: httpx.Response(200 if r.url.path == "/robots.txt" else next(answers)))
        assert (await fetch.get("https://acme.sysa.test/jobs")).status_code == 200
        assert polite.UNASKED_WAIT in slept and host_stops.stopped_reason("acme.sysa.test") is None
        slept.clear()
        await fetch.get("https://beta.sysa.test/jobs")
        assert slept and max(slept) >= 2 * groups.PUBLIC_API_FLOOR - 1e-9
    finally:
        host_stops.reset()


async def test_two_429s_asking_no_wait_still_rest_the_system_with_the_long_wait_between_them(js, system, slept):
    await _loaded()
    try:
        with pytest.raises(polite.Refused):
            await _fetcher(lambda r: httpx.Response(429)).get("https://acme.sysa.test/jobs")
        assert polite.UNASKED_WAIT in slept
        assert host_stops.stopped_reason("acme.sysa.test") and host_stops.stopped_reason("beta.sysa.test")
    finally:
        host_stops.reset()


async def test_a_double_429_on_a_plain_host_rests_that_host_only(js, system):
    await _loaded()
    try:
        with pytest.raises(polite.Refused):
            await _fetcher(_too_many).get("https://plain.example/jobs")
        assert host_stops.stopped_reason("plain.example")
        assert host_stops.stopped_reason("other.example") is None
        row = await _row("plain.example")
        assert row is not None and row.stopped_until is not None and row.refusals == 0
    finally:
        host_stops.reset()


async def test_a_429_asking_for_a_wait_over_the_cap_rests_the_host_and_its_group_to_the_next_off_hours(js, system):
    """The owner, 2026-11-24 (kind-visitor audit): a long Retry-After left nothing on record, so the next read asked
    again. It is the second-429 rest, without the wait."""
    await _loaded()
    asked: list[str] = []

    def handle(request):
        if request.url.path == "/jobs":
            asked.append(request.url.host)
        return httpx.Response(429, headers={"Retry-After": str(int(polite.MAX_RETRY_AFTER) + 1)})

    try:
        with pytest.raises(polite.Rested):
            await _fetcher(handle).get("https://acme.sysa.test/jobs")
        assert asked == ["acme.sysa.test"]
        assert host_stops.stopped_reason("acme.sysa.test") and host_stops.stopped_reason("beta.sysa.test")
        group = await _row("system:sysa")
        assert group is not None and group.stopped_until is not None and group.refusals == 0
    finally:
        host_stops.reset()


async def test_a_429_that_clears_on_the_retry_rests_nothing(js, system):
    await _loaded()
    answers = iter([429, 200])
    try:
        fetch = _fetcher(lambda r: httpx.Response(next(answers), headers={"Retry-After": "0"}))
        assert (await fetch.get("https://acme.sysa.test/jobs")).status_code == 200
        assert host_stops.stopped_reason("acme.sysa.test") is None
        assert await _row("system:sysa") is None and await _row("acme.sysa.test") is None
    finally:
        host_stops.reset()


async def test_a_rest_never_counts_toward_a_stop_for_good_however_often_it_comes(js, system):
    await _loaded()
    try:
        for _ in range(2):
            with pytest.raises(polite.Refused):
                await _fetcher(_too_many).get("https://acme.sysa.test/jobs")
            host_stops.reset()  # a later night: the stops are loaded again from the record
            await _loaded()
        row = await _row("system:sysa")
        assert row is not None and row.refusals == 0 and row.stopped_until is not None
    finally:
        host_stops.reset()


# --- a rest is never a refusal, and the read it ends is left unread (the owner's 2026-11-21 rule, PRD 28.5a) ----------


class _Reads:
    """A stand-in job system's reader: it asks its board's host for `/jobs` through the fetcher it is given."""

    async def read(self, fetch, board):
        reply = await fetch.get(f"https://{board['host']}/jobs")
        assert reply.status_code == 200
        return SimpleNamespace(postings=[], truncated=False, note=None, board=None)

    async def detail(self, fetch, board, posting):
        return {}


async def _boards(session):
    from app.jobsearch.employers import core as employers

    out = []
    for name, host in (("Acme", "acme.sysa.test"), ("Beta", "beta.sysa.test")):
        employer = await employers.find_or_make(session, OWNER, name)
        employer.ats, employer.board = "sysa", {"host": host}
        out.append(employer)
    await session.flush()
    return out


def test_a_rested_read_is_a_refusal_of_nothing_a_rested_host_is_not_a_refused_one(system):
    from app.jobsearch.postings import index as postings

    assert polite.Rested.__mro__[1] is polite.Refused  # every reader that ends a read on a Refused ends it on this
    assert postings.fault_kind(polite.Rested("x")) != postings.FetchKind.REFUSED
    assert postings.fault_kind(polite.Rested("x")) not in postings.BREAKS


async def test_a_night_read_that_meets_the_double_429_leaves_its_group_unread_no_fault(js, system, monkeypatch):
    from app.jobsearch import adapters as adapters_
    from app.jobsearch import ats
    from app.jobsearch.postings import index as postings

    adapters_.ADAPTERS["sysa"] = _Reads()
    monkeypatch.setattr(ats, "complete", lambda system, board: True)  # the made-up system has a whole board address
    await _loaded()
    asked: list[str] = []

    def handle(request):
        if request.url.path == "/jobs":
            asked.append(request.url.host)
        return _too_many(request)

    try:
        async with db.session_factory()() as session:
            acme, beta = await _boards(session)
            await session.commit()  # the night's read holds no transaction while it reads
            before = (acme.fetched_at, beta.fetched_at)
            result = await postings.refresh(session, OWNER, _fetcher(handle), only=[acme, beta],
                                            now=datetime.now(UTC))
            assert len(asked) == 2 and asked[0] == asked[1]  # one board asked twice; the group's rest holds the other
            # one real 429 is one rest: the other board was turned away by the app's own record of that rest
            # (`HeldRest`), which is unread but no rest of the site's (PRD 28.5; it was counted as a second rest)
            assert (result["unread"], result["failed"], result["rested"]) == (2, 0, 1)
            assert result["faults"] == []  # no fault of kind refused: no skill is retired, no refusal is recorded
            assert (acme.fetched_at, beta.fetched_at) == before  # left unread: the next night begins with them
            assert acme.fetch_kind is None and beta.fetch_kind is None
            assert result["rests"] and "Sysa Jobs" in result["rests"][0] and "system:" not in result["rests"][0]
        for key in ("acme.sysa.test", "beta.sysa.test"):
            row = await _row(key)
            assert row is None or row.refusals == 0
    finally:
        host_stops.reset()


def test_the_nights_summary_says_what_was_rested_and_leaves_it_out_of_the_ran_out_of_time_line():
    from app.jobsearch.missions import boards_night

    read = {"employers": 10, "new": 4, "unread": 3, "rested": 3, "cut": 0,
            "rests": ["Sysa answered 429 again after the wait it asked for, so it is rested until the next off hours"]}
    words = boards_night.summary_words(read, {"candidates": 1})
    assert "Sysa answered 429 again" in words and "3 employer boards not read" in words
    assert "ran out of time" not in words


async def test_stops_list_names_the_job_system_of_a_group_rest_and_lift_clears_it_by_name_or_by_a_tenant(js, system):
    await _loaded()
    try:
        with pytest.raises(polite.Refused):
            await _fetcher(_too_many).get("https://acme.sysa.test/jobs")
        assert host_stops.stopped_reason("beta.sysa.test")
        from app.jobsearch.owner_actions import runner

        async with db.session_factory()() as session:
            listed = (await runner.read(session, OWNER, "stops.list", {}))["result"]["hosts"]
        group = next(h for h in listed if "system" in h)
        assert group["host"] == "Sysa Jobs (every site read through it)" and group["system"] == "system:sysa"
        assert group["answered"] and not any("system:" in h["host"] for h in listed)
        async with db.session_factory()() as session:
            key, why, _ = await host_stops.lift(session, OWNER, "beta.sysa.test")
            await session.commit()
        assert key == "system:sysa" and why
        assert host_stops.stopped_reason("acme.sysa.test") is None
        assert (await _row("system:sysa")).stopped_at is None
    finally:
        host_stops.reset()


async def test_lifting_the_group_by_its_own_key_works(js, system):
    await _loaded()
    try:
        with pytest.raises(polite.Refused):
            await _fetcher(_too_many).get("https://acme.sysa.test/jobs")
        async with db.session_factory()() as session:
            key, why, _ = await host_stops.lift(session, OWNER, "system:sysa")
            await session.commit()
        assert key == "system:sysa" and why and host_stops.stopped_reason("beta.sysa.test") is None
    finally:
        host_stops.reset()


async def test_a_host_in_a_rest_raises_the_rest_not_a_refusal_so_no_reader_takes_it_for_one(js, system):
    await _loaded()
    try:
        with pytest.raises(polite.Rested) as first:
            await _fetcher(_too_many).get("https://acme.sysa.test/jobs")
        assert not isinstance(first.value, polite.HeldRest), "the 429 that began the rest is the site's rest"
        with pytest.raises(polite.HeldRest, match="rested"):  # a Rested still: every reader that ends on one ends here
            await _fetcher(_too_many).get("https://beta.sysa.test/jobs")
    finally:
        host_stops.reset()


def test_an_item_of_any_site_of_a_rested_job_system_is_held_with_the_group_and_no_other(system):
    assert host_stops.held("acme.sysa.test", {"system:sysa"}) and host_stops.held("a.example", {"a.example"})
    assert not host_stops.held("plain.example", {"system:sysa"}) and not host_stops.held("acme.sysa.test", set())


async def _rest_text_after_double_429(monkeypatch, headers):
    await _loaded()

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(polite.asyncio, "sleep", no_sleep)
    try:
        with pytest.raises(polite.Refused):
            await _fetcher(lambda request: httpx.Response(429, headers=headers)).get("https://plain.example/jobs")
        return host_stops.stopped_reason("plain.example")
    finally:
        host_stops.reset()


async def test_a_double_429_with_no_retry_after_says_no_wait_was_asked(js, system, monkeypatch):
    text = await _rest_text_after_double_429(monkeypatch, {})
    assert "answered 429 again (no wait asked; exit: " in text
    assert "after the wait it asked for" not in text and "Retry-After" not in text


async def test_a_double_429_that_asked_for_a_wait_keeps_the_wait_wording(js, system, monkeypatch):
    text = await _rest_text_after_double_429(monkeypatch, {"Retry-After": "0"})
    assert "answered 429 again after the wait it asked for (Retry-After: 0; exit: " in text
