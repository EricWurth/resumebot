"""A stop of the app during the night's reading takes seconds and loses no work (the owner, 2026-12-01: "no more than
about a minute each hour"; 2.46.0's update took the app down 311 seconds, 233 of them in the stop).

The lanes' drain gives every held browser item back untried at once (a code worker's try is cancelled where it is, a
session's item is released), the doors' standing streams end at the stop request, and the launcher waits seconds, not
minutes. No test reaches a browser or the network; a pace wait is a wait on an event no one sets."""

import asyncio
import signal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app import db, stopping
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import leases as browser_leases
from app.jobsearch.browser import pace as bp
from app.jobsearch.models import BrowserAttempt
from app.jobsearch.work import availability
from tests.builders import WORKER, browser_world, items, next_item
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_code import NOW, _sourced, no_browser  # noqa: F401  (the fixture)
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures(
    "the_queue_is_made_before_a_hand_out", "map_window_open", "example_world", "no_browser")

CODE = "code-test0001"
#: Far longer than a drain takes, far shorter than the 45 to 150 seconds of a natural pace wait.
SOON = 10.0


async def _attempts() -> list[BrowserAttempt]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(BrowserAttempt))).all())


async def _in_a_pace_wait(monkeypatch, now=NOW) -> tuple[asyncio.Task, asyncio.Event]:
    """A code worker's turn that has leased its item and is waiting out a page gap (a wait nothing ever ends)."""
    await browser_world(extra_sites=False)
    await _sourced(1)
    inside = asyncio.Event()
    never = asyncio.Event()

    async def read(job, hosts, turn):
        inside.set()
        await never.wait()  # the natural gap: 45 to 150 seconds in life

    monkeypatch.setattr(browser_code, "read_by_code", read)
    turn = asyncio.create_task(browser_code.code_once(OWNER, CODE, now))
    await asyncio.wait_for(inside.wait(), SOON)
    return turn, never


async def test_a_drain_ends_a_try_in_a_pace_wait_and_the_item_is_takeable_again_untried(js, monkeypatch):
    turn, _ = await _in_a_pace_wait(monkeypatch)
    row = (await items(kind="read"))[0]
    assert (row.state, row.leased_by) == ("leased", CODE)

    assert await asyncio.wait_for(browser_code.hand_back_in_flight(), SOON) == 1

    assert await asyncio.wait_for(turn, SOON) is True, "the worker's turn ends as a turn does: it goes on"
    row = (await items(kind="read"))[0]
    assert (row.state, row.leased_by, row.lease_until, row.tries, row.last_result) == ("waiting", None, None, 0, None)
    assert await _attempts() == [], "no attempt row: nothing was tried"
    async with db.session_factory()() as session:
        assert not (await bp._pace(session, OWNER, row.domain)).blocks, "no refusal was counted"
    assert browser_code.turns_open() == 0


async def test_a_drain_with_no_try_in_flight_cancels_nothing(js):
    assert await browser_code.hand_back_in_flight() == 0


async def test_the_shutdown_cancel_is_not_taken_for_a_drain_but_gives_the_item_back(js, monkeypatch):
    turn, _ = await _in_a_pace_wait(monkeypatch)
    turn.cancel()  # the app's own shutdown cancels the worker's task
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(turn, SOON)
    row = (await items(kind="read"))[0]
    assert (row.state, row.leased_by, row.tries) == ("waiting", None, 0), "the next start finds it waiting"


@pytest.fixture
async def client(js, monkeypatch, tmp_path):
    from app.jobsearch.main import app
    from app.settings import settings

    monkeypatch.setattr(settings, "owner", OWNER)
    monkeypatch.setattr(settings, "agent_token_file", str(tmp_path / "secrets" / "agent-token"))
    path = settings.token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("drain-token", encoding="utf-8")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test",
                           headers={"Authorization": "Bearer drain-token"}) as c:
        yield c


async def test_the_drain_route_gives_back_a_sessions_item_and_a_code_workers_at_once(client, monkeypatch):
    from app.jobsearch.browser import takeable

    async def ticked(*_args, **_kwargs):  # the route reads the app clock; the test is about the drain
        return True

    monkeypatch.setattr(takeable, "_ticked", ticked)  # (PRD 25.10) else it fails by day and passes in the night's hours
    turn, _ = await _in_a_pace_wait(monkeypatch, now=None)  # the app's own clock: the route reads it
    await _sourced(2)
    got = await next_item(WORKER)
    assert got.get("item"), "a session holds a second item"
    answer = await asyncio.wait_for(client.post("/api/v1/agent/browser/drain", json={"on": True}), SOON * 3)
    assert answer.json() == {"ok": True, "draining": True, "holding": 0}
    assert await asyncio.wait_for(turn, SOON) is True
    rows = await items(kind="read")
    assert [(r.state, r.leased_by, r.tries) for r in rows] == [("waiting", None, 0)] * len(rows)
    assert [(a.outcome, a.note, a.session_id) for a in await _attempts()] == []
    state = (await client.get("/api/v1/agent/browser/drain")).json()
    assert state["holding"] == 0
    again = await next_item(WORKER)
    assert again["stop"] is True, "the session is told to stop"
    availability.drain(OWNER, False)


async def test_a_release_for_the_stop_leaves_no_try_no_attempt_and_the_items_time(js):
    await browser_world(extra_sites=False)
    await _sourced(1)
    got = await next_item(WORKER)
    assert got.get("item")
    before = (await items(kind="read"))[0]
    async with db.session_factory()() as session:
        assert await browser_leases.release_all_untried(session, OWNER, NOW) == 1
        await session.commit()
    after = (await items(kind="read"))[0]
    assert (after.state, after.tries, after.next_at) == ("waiting", before.tries, before.next_at)
    assert await _attempts() == []


# --- the doors' standing streams end at the stop request -------------------------------------------------------------


async def _open_stream(app, **scope_extra):
    """Runs `app` as a server does and returns (task, what it sent). The app never ends by itself."""
    sent: list[dict] = []

    async def receive():
        await asyncio.Event().wait()

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "GET", "path": "/mcp/", "headers": [], **scope_extra}
    task = asyncio.create_task(app(scope, receive, send))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    return task, sent


async def _stream_app(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b": ping\n\n", "more_body": True})
    await asyncio.Event().wait()  # an event stream a client holds open for as long as it lives


@pytest.fixture
def fresh_stop():
    stopping._reset()
    yield
    stopping._reset()


async def test_a_standing_stream_of_a_door_ends_when_a_stop_is_requested_and_its_response_is_closed(fresh_stop):
    app = stopping.EndStreamsOnStop(_stream_app, ("/mcp", "/mcp-browser"))
    task, sent = await _open_stream(app)
    assert not task.done(), "it is open"
    stopping.announce()
    await asyncio.wait_for(task, SOON)
    assert sent[-1] == {"type": "http.response.body", "body": b"", "more_body": False}


async def test_a_stream_opened_after_the_request_ends_at_once(fresh_stop):
    stopping.announce()
    app = stopping.EndStreamsOnStop(_stream_app, ("/mcp",))
    task, _ = await _open_stream(app)
    await asyncio.wait_for(task, SOON)


async def test_a_call_that_is_not_a_standing_get_is_left_to_finish(fresh_stop):
    app = stopping.EndStreamsOnStop(_stream_app, ("/mcp",))
    post, _ = await _open_stream(app, method="POST")
    elsewhere, _ = await _open_stream(app, path="/api/v1/roles")
    similar, _ = await _open_stream(app, path="/mcp-owner/")
    stopping.announce()
    await asyncio.sleep(0.05)
    assert not (post.done() or elsewhere.done() or similar.done())
    for task in (post, elsewhere, similar):
        task.cancel()


async def test_a_stop_request_reaches_the_streams_through_heard(fresh_stop):
    stop = getattr(signal, "SIGBREAK", signal.SIGTERM)
    before = signal.signal(stop, lambda *_: None)
    try:
        app = stopping.EndStreamsOnStop(_stream_app, ("/mcp",))
        with stopping.heard(lambda: None):
            task, _ = await _open_stream(app)
            signal.raise_signal(stop)
            await asyncio.wait_for(task, SOON)
    finally:
        signal.signal(stop, before)


@pytest.mark.parametrize("role,doors", [("engine", ("/mcp", "/mcp-browser")), ("page", ("/mcp-owner",))])
def test_each_program_ends_the_streams_of_the_doors_it_serves(role, doors):
    from app.jobsearch import factory

    built = factory.build_app(role)
    ends = [m for m in built.user_middleware if m.cls is stopping.EndStreamsOnStop]
    assert [m.kwargs["prefixes"] for m in ends] == [doors]
