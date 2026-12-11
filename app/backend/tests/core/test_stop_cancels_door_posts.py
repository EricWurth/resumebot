"""A door call cut by the program's own stop ends quietly.

At a restart the server's graceful wait ends while a door's POST is still open and it cancels that call; the
cancellation reached the server as an uncaught error ("Exception in ASGI application") and `night.verdict` counted it.
When a stop was requested, the cancellation of a door POST is the stop's own and is not re-raised; with no stop
requested, or off the doors, it still propagates."""

import asyncio
import logging

import pytest

from app import stopping

PREFIXES = ("/mcp",)


@pytest.fixture(autouse=True)
def _fresh_stop():
    stopping._reset()
    yield
    stopping._reset()


async def _blocking(scope, receive, send):
    await asyncio.Event().wait()


def _scope(method="POST", path="/mcp/x"):
    return {"type": "http", "method": method, "path": path}


async def _cut(scope, *, stop: bool):
    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request"}

    app = stopping.EndStreamsOnStop(_blocking, PREFIXES)
    call = asyncio.ensure_future(app(scope, receive, send))
    await asyncio.sleep(0)
    if stop:
        stopping.announce()
    call.cancel()
    return call, sent


async def test_a_door_post_cancelled_by_the_stop_ends_quietly(caplog):
    caplog.set_level(logging.DEBUG)
    call, sent = await _cut(_scope(), stop=True)
    await call  # not re-raised to the server
    assert not call.cancelled()
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert sent[0]["type"] == "http.response.start" and sent[0]["status"] == 503, "the server gets an answer"


async def test_a_door_post_cancelled_with_no_stop_still_propagates():
    call, _sent = await _cut(_scope(), stop=False)
    with pytest.raises(asyncio.CancelledError):
        await call


async def test_a_post_off_the_doors_cancelled_by_the_stop_still_propagates():
    call, _sent = await _cut(_scope(path="/api/v1/x"), stop=True)
    with pytest.raises(asyncio.CancelledError):
        await call
