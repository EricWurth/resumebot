"""On a host shared by employers (a job system's page host), a refusal is counted, paused and stopped for the one
employer's board that was refused, not for the host: the other employers on it keep being read and their queue items
stay takeable. A host that is one employer's, and an address that names no board, keep the host's own key. Made-up
hosts under `example.test`; no network."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import ats
from app.jobsearch.adapters.unread import DataSystem
from app.jobsearch.browser import pace as bp
from app.jobsearch.fetch import host_stops, polite
from app.jobsearch.models import BrowserDomain, BrowserItem
from app.sites import registry
from app.sites.registry import Registry
from app.sites.schema import Runbook
from tests.jobsearch.test_takeable import _ask, _item, _no_reader, _seed, _taker
from tests.support import DEFAULT_OWNER as OWNER

SHARED = "boards.sharedsys.example.test"
A = f"https://{SHARED}/board-a/jobs/101"
B = f"https://{SHARED}/board-b/jobs/202"
A_KEY, B_KEY = f"{SHARED}|board-a", f"{SHARED}|board-b"
SOLO = "https://acme.solosys.example.test/jobs/1"
SEG = "segsys.example.test"
GENERIC = "generic.example.test"
GENERIC_PORTAL = "CandidatePortal"

DOCS = [
    {"schema": 1, "key": "sharedsys", "name": "Sharedsys", "kind": "job_system", "hosts": ["sharedsys.example.test"],
     "order": 70, "stop_scope": "board",
     "address": {"board": [{"host": r"boards\.sharedsys\.example\.test", "path": r"(?P<slug>[^/]+)(?:/(?s:.*))?",
                            "capture": {"slug": "group:slug"}}],
                 "one_posting": [{"path": r"[^/]+/jobs/\d+"}]}},
    {"schema": 1, "key": "solosys", "name": "Solosys", "kind": "job_system", "hosts": ["solosys.example.test"],
     "order": 71, "address": {}},
    {"schema": 1, "key": "segsys", "name": "Segsys", "kind": "job_system", "hosts": [SEG], "order": 72,
     "stop_scope": "first_path_segment", "address": {}},
    {"schema": 1, "key": "genericsys", "name": "Genericsys", "kind": "job_system", "hosts": [GENERIC], "order": 73,
     "stop_scope": "first_path_segment", "address": {}},
]


@pytest.fixture
async def shared(js, monkeypatch):
    """The registry with the made-up systems, `ats.parse` knowing the shared one, and the stops loaded."""
    real = registry.current()
    reg = Registry([*real.runbooks, *(Runbook.model_validate(d) for d in DOCS)], real.problems,
                   restricted_present=real.restricted_present, terms=real._terms,  # pyright: ignore[reportPrivateUsage]
                   hook_folder=real._hook_folder)  # pyright: ignore[reportPrivateUsage]
    with registry.replaced(reg):
        systems, readers = ats._loaded()  # pyright: ignore[reportPrivateUsage]
        every = {"sharedsys": DataSystem(reg.get("sharedsys")), **systems}
        monkeypatch.setattr(ats, "_loaded", lambda: (every, readers))
        _no_reader(monkeypatch)
        async with db.session_factory()() as session:
            await host_stops.load(session, OWNER)
        yield reg
    host_stops.reset()


def _fetcher(handle) -> polite.Fetcher:
    return polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)


def _refuse_a(request):
    if request.url.path == "/robots.txt":
        return httpx.Response(404)
    return httpx.Response(403 if "/board-a/" in request.url.path else 200, text="ok")


async def _row(key: str) -> BrowserDomain | None:
    async with db.session_factory()() as session:
        return await session.scalar(select(BrowserDomain).where(BrowserDomain.domain == key))


def _clock(monkeypatch, at: datetime) -> None:
    monkeypatch.setattr(host_stops, "utc_now", lambda: at)


async def test_a_refusal_at_one_board_pauses_that_board_and_reads_the_others_on_the_host(shared):
    fetch = _fetcher(_refuse_a)
    with pytest.raises(polite.Refused):
        await fetch.get(A)
    assert host_stops.stopped_reason(A) is not None
    assert host_stops.stopped_reason(B) is None
    assert host_stops.stopped_reason(SHARED) is None, "the host itself is not stopped"
    assert (await fetch.get(B)).status_code == 200
    with pytest.raises(polite.Refused):
        await fetch.get(A.replace("101", "102"))
    row = await _row(A_KEY)
    assert row is not None and row.refusals == 1
    assert await _row(SHARED) is None
    assert fetch.refused_hosts == {A_KEY}


async def test_a_boards_stop_leaves_the_other_boards_items_takeable(shared):
    domain = host_stops.domain_of(SHARED)
    await _seed(_item("a", domain=domain, link=A), _item("b", domain=domain, link=B))
    assert sorted(await _ask(_taker())) == ["a", "b"]
    await host_stops.record_fetch_refusal(A, 403)
    assert await _ask(_taker()) == ["b"]


async def test_a_second_refusal_after_the_pause_stops_the_board_for_good_and_ends_only_its_waiting_items(
        shared, monkeypatch):
    domain = host_stops.domain_of(SHARED)
    await _seed(_item("a", domain=domain, link=A), _item("b", domain=domain, link=B))
    t0 = datetime.now(UTC)
    _clock(monkeypatch, t0)
    await host_stops.record_fetch_refusal(A, 403)
    first = await _row(A_KEY)
    assert first is not None and (first.refusals, first.stopped_until is not None) == (1, True)
    _clock(monkeypatch, t0 + timedelta(days=3))
    await host_stops.record_fetch_refusal(A, 403)
    second = await _row(A_KEY)
    assert second is not None and (second.refusals, second.stopped_until) == (2, None)
    async with db.session_factory()() as session:
        assert await host_stops.end_waiting(session, OWNER, t0 + timedelta(days=3)) == 1
        await session.commit()
    async with db.session_factory()() as session:
        rows = {r.target: r for r in (await session.scalars(select(BrowserItem))).all()}
    assert (rows["a"].state, rows["b"].state) == (bp.STUCK, bp.WAITING)
    assert A_KEY in (rows["a"].last_note or ""), "the note names the employer's board, not the bare host"


async def test_a_success_at_a_board_after_one_refusal_clears_its_count(shared, monkeypatch):
    t0 = datetime.now(UTC)
    _clock(monkeypatch, t0)
    await host_stops.record_fetch_refusal(A, 403)
    row = await _row(A_KEY)
    assert row is not None and row.refusals == 1
    _clock(monkeypatch, t0 + timedelta(days=3))
    fetch = _fetcher(lambda r: httpx.Response(404 if r.url.path == "/robots.txt" else 200, text="ok"))
    assert (await fetch.get(A)).status_code == 200
    row = await _row(A_KEY)
    assert row is not None and row.refusals == 0
    await host_stops.record_fetch_refusal(A, 403)
    row = await _row(A_KEY)
    assert row is not None and row.refusals == 1, "a refusal long after is a first again"


async def test_a_server_error_is_never_a_refusal(shared):
    fetch = _fetcher(lambda r: httpx.Response(404 if r.url.path == "/robots.txt" else 503))
    try:
        await fetch.get(A)
    except Exception:  # what a 503 raises is not this test's subject
        pass
    assert await _row(A_KEY) is None
    assert not fetch.refused_hosts
    assert host_stops.stopped_reason(A) is None


def test_a_host_that_is_one_employers_keeps_the_host_key(shared):
    assert host_stops.scope_key(SOLO) == "acme.solosys.example.test"
    assert host_stops.scope_key("https://www.acme.solosys.example.test/x") == "acme.solosys.example.test"


def test_a_shared_host_with_no_board_in_the_address_falls_back_to_the_host(shared):
    assert host_stops.scope_key(f"https://{SHARED}/") == SHARED
    assert host_stops.scope_key(SHARED) == SHARED
    assert host_stops.scope_key(None) == ""


def test_a_board_is_told_from_its_address_and_a_scoped_key_is_given_back(shared):
    assert host_stops.scope_key(A) == A_KEY
    assert host_stops.scope_key(B) == B_KEY
    assert host_stops.scope_key(A_KEY) == A_KEY
    assert host_stops.host_of_key(A_KEY) == SHARED


def test_a_first_path_segment_runbook_scopes_by_that_segment(shared):
    assert host_stops.scope_key(f"https://{SEG}/Acme/careers/55") == f"{SEG}|acme"
    assert host_stops.scope_key(f"https://{SEG}/en-US/Acme/careers/55") == f"{SEG}|acme"
    assert host_stops.scope_key(f"https://{SEG}/") == SEG


def test_a_feed_address_with_a_generic_first_segment_is_keyed_by_its_tenant(shared):
    """3.0.0 (a fix): `api` first no longer keys every tenant's stop as `<host>|api`."""
    keys = {host_stops.scope_key(f"https://{GENERIC}/api/geo/{t}/jobposting/search") for t in ("acme", "bolt")}
    assert keys == {f"{GENERIC}|acme", f"{GENERIC}|bolt"}
    assert host_stops.scope_key(f"https://{GENERIC}/en-US/{GENERIC_PORTAL}/acme/jobs") == f"{GENERIC}|acme"
    assert host_stops.scope_key(f"https://{GENERIC}/api/") == GENERIC  # only generic segments: no board named
