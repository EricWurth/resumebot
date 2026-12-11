"""A bot check or refusal on one employer's board path of a job system's shared page host stops only that board;
a refusal of the system's own API, or of the host as a whole, stops the host and so every board on it. Every shipped
job system whose boards share a host says so in its runbook (`stop_scope`). Made-up hosts under `example.test`; no
network."""

import json
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest

from app import db
from app.jobsearch import ats
from app.jobsearch.adapters.unread import DataSystem
from app.jobsearch.fetch import host_stops, polite
from app.sites import registry
from app.sites.registry import Registry
from app.sites.schema import Runbook
from tests.jobsearch.test_takeable import _ask, _item, _no_reader, _seed, _taker
from tests.support import DEFAULT_OWNER as OWNER

HOST = "apply.apisys.example.test"
A, B = f"https://{HOST}/board-a/", f"https://{HOST}/board-b/"
API = f"https://{HOST}/api/v1/widget/accounts/board-a?details=true"
DOC = {"schema": 1, "key": "apisys", "name": "Apisys", "kind": "job_system", "hosts": ["apisys.example.test"],
       "order": 73, "stop_scope": "board",
       "address": {"board": [{"host": r"apply\.apisys\.example\.test",
                              "path": r"(?P<slug>(?!api(?:/|$))[^/]+)(?:/(?s:.*))?",
                              "capture": {"slug": "group:slug"}}]}}


@pytest.fixture
async def shared(js, monkeypatch):
    real = registry.current()
    reg = Registry([*real.runbooks, Runbook.model_validate(DOC)], real.problems,
                   restricted_present=real.restricted_present, terms=real._terms,  # pyright: ignore[reportPrivateUsage]
                   hook_folder=real._hook_folder)  # pyright: ignore[reportPrivateUsage]
    with registry.replaced(reg):
        systems, readers = ats._loaded()  # pyright: ignore[reportPrivateUsage]
        every = {"apisys": DataSystem(reg.get("apisys")), **systems}
        monkeypatch.setattr(ats, "_loaded", lambda: (every, readers))
        _no_reader(monkeypatch)
        async with db.session_factory()() as session:
            await host_stops.load(session, OWNER)
        yield reg
    host_stops.reset()


def _fetcher(handle) -> polite.Fetcher:
    return polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)


def _check_on(prefix: str):
    def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(403 if request.url.path.startswith(prefix) else 200, text="ok")
    return handle


def test_the_systems_own_api_address_names_no_board_and_a_board_path_does(shared):
    assert host_stops.scope_key(API) == HOST
    assert host_stops.scope_key(A) == f"{HOST}|board-a"
    assert host_stops.scope_key(f"{A}j/ABC123") == f"{HOST}|board-a"


async def test_a_check_on_one_board_path_leaves_another_board_on_the_host_readable(shared):
    fetch = _fetcher(_check_on("/board-a"))
    with pytest.raises(polite.Refused):
        await fetch.get(f"{A}j/ABC123")
    assert host_stops.stopped_reason(f"{A}j/ABC123") is not None
    assert host_stops.stopped_reason(f"{B}j/XYZ789") is None
    assert (await fetch.get(f"{B}j/XYZ789")).status_code == 200


async def test_a_refusal_of_the_systems_api_stops_the_host_and_every_board_on_it(shared):
    fetch = _fetcher(_check_on("/api/"))
    with pytest.raises(polite.Refused):
        await fetch.get(API)
    assert host_stops.stopped_reason(HOST) is not None
    assert host_stops.stopped_reason(B) is not None
    assert host_stops.stopped_reason(A) is not None
    with pytest.raises(polite.Refused):
        await fetch.get(f"{B}j/XYZ789")


async def test_a_stop_of_the_whole_host_holds_the_items_of_its_boards(shared):
    domain = host_stops.domain_of(HOST)
    await _seed(_item("a", domain=domain, link=A), _item("b", domain=domain, link=B))
    assert sorted(await _ask(_taker())) == ["a", "b"]
    await host_stops.record_fetch_refusal(API, 403)
    assert await _ask(_taker()) == []


async def test_a_stop_of_one_board_holds_only_its_own_items(shared):
    domain = host_stops.domain_of(HOST)
    await _seed(_item("a", domain=domain, link=A), _item("b", domain=domain, link=B))
    await host_stops.record_fetch_refusal(A, 403)
    assert await _ask(_taker()) == ["b"]


def _shipped() -> list[Runbook]:
    folder = Path(registry.__file__).parent / "runbooks"
    return [Runbook.model_validate(json.loads(p.read_text(encoding="utf-8"))) for p in sorted(folder.glob("*.json"))]


def test_every_shipped_job_system_whose_boards_share_a_host_scopes_its_stops_per_board():
    """A board rule that tells employers apart by the path of one host is a shared host: no runbook of one may leave
    its stops at the host."""
    missing = []
    for runbook in _shipped():
        rules = runbook.address.get("board", [])
        shared = any(r.get("path") and not r.get("customer_host") for r in rules)
        if runbook.kind == "job_system" and shared and runbook.stop_scope is None:
            missing.append(runbook.key)
    assert not missing, f"shared job-system hosts with a stop for the whole host: {missing}"


def test_a_shipped_systems_own_api_path_on_its_board_host_names_no_board():
    """Where a runbook reads its feed from `/api/...` on the host that holds its boards, that address must not read as a
    board called `api`: a refusal of the feed is the host's."""
    for runbook in _shipped():
        url = (runbook.read or {}).get("url") or ""
        if runbook.stop_scope == "board" and urlsplit(url).path.startswith("/api/"):
            host = urlsplit(url).hostname
            reg = registry.current()
            assert reg.stop_scope_of(host) == "board"
            assert host_stops.scope_key(url.replace("{slug}", "acme")) == host_stops.stop_key(host), runbook.key
