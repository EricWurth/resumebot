"""Hearing a stop request when it arrives, not when the server gets round to the app.

The server (uvicorn) listens for the stop request itself (Ctrl+C, SIGTERM, and Ctrl+Break on Windows, which is what
`app/scripts/local/stack.py` sends), stops taking new calls, and then waits for every open response to finish before
it runs the app's own shutdown. A response that never finishes by itself (the page's live updates,
`jobsearch/pipeline/live.py`) is never told by that shutdown, because the shutdown waits for it: with a page left open
the app never finished a stop, and the launcher ended it after its whole wait, every time. So whatever must end for
the server to finish is told here, at the request."""

import asyncio
import contextlib
import json
import logging
import os
import signal
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from starlette.types import ASGIApp, Receive, Scope, Send

from app import night_log

#: The stop requests the server listens for (uvicorn's `HANDLED_SIGNALS`).
SIGNALS = tuple(getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGBREAK") if hasattr(signal, name))


#: Whether a stop was requested in this process, and the open streams waiting to be told (`EndStreamsOnStop`).
_requested = False
_requested_at: float | None = None
_waiting: set[asyncio.Event] = set()


def announce() -> None:
    """A stop was requested: every open stream under `EndStreamsOnStop` ends. Called on the running event loop, by the
    `then` that `heard` runs."""
    global _requested, _requested_at
    _requested = True
    if _requested_at is None:
        _requested_at = time.monotonic()
    for gone in list(_waiting):
        gone.set()


def _reset() -> None:
    global _requested, _requested_at
    _requested = False
    _requested_at = None


# --- the restart ledger -----------------------------------------------------------------------------------------------
# What a stop leaves behind in night.log: a line naming what was in flight when it came and what went back, and, at the
# next start, a line with the seconds the program did not serve (from the stop's end to the first answer). Every line
# is written without raising, and nothing here takes the write turn.

#: What the program leaves in the logs folder for the next start to read: `serving-<program>.json`.
STAMP = "serving-{role}.json"
#: The kinds of work the ledger names, in the order it writes them.
KINDS = ("queue", "code", "reads", "owner_jobs", "tabs")


def seconds_not_serving(now: float | None = None) -> float | None:
    """Seconds since the stop was requested (the server stops taking calls then), None when none was."""
    if _requested_at is None:
        return None
    return (time.monotonic() if now is None else now) - _requested_at


def stop_ledger(role: str, in_flight: Mapping[str, list[str] | int], handed_back: int, *,
                not_serving: float | None = None) -> str:
    """Write the line of what a stop found in flight: per kind, how many (the queue's topics by name), how many items
    went back untried, and the seconds not serving so far. A WARNING when anything was in flight (it was cancelled),
    INFO when nothing was. Returns the text (the tests read it)."""
    counts: dict[str, str] = {}
    total = 0
    topics = ""
    for kind in KINDS:
        found = in_flight.get(kind, 0)
        n = len(found) if isinstance(found, list) else int(found)
        counts[kind] = str(n)
        total += n
        if kind == "queue" and isinstance(found, list) and found:
            topics = ",".join(sorted(found)[:12])
    text = night_log.line(
        "stop.ledger", program=role, cancelled=str(total), **counts, queue_topics=topics or None,
        handed_back=str(handed_back), not_serving_s=None if not_serving is None else f"{not_serving:.1f}")
    try:
        logging.getLogger(f"{night_log.LOGGER}.{role}").log(logging.WARNING if total else logging.INFO, text)
    except Exception:
        pass
    return text


def _stamp(folder: Path, role: str) -> Path:
    return folder / STAMP.format(role=role)


def _read(folder: Path, role: str) -> dict[str, Any]:
    try:
        found = json.loads(_stamp(folder, role).read_text(encoding="utf-8"))
    except Exception:
        return {}
    return found if isinstance(found, dict) else {}


def _write(folder: Path, role: str, facts: dict[str, Any]) -> None:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _stamp(folder, role).write_text(json.dumps(facts), encoding="utf-8")
    except Exception:
        return


def mark_started(folder: Path | None, role: str, *, now: float | None = None) -> dict[str, Any]:
    """Read what the previous process of `role` left (its pid, whether it ended cleanly, when it stopped) and leave this
    one's: not yet clean. Returns the previous one's facts (empty when there was none). Never raises."""
    if folder is None:
        return {}
    before = _read(folder, role)
    _write(folder, role, {"pid": os.getpid(), "started": time.time() if now is None else now, "clean": False})
    return before


def mark_stopped(folder: Path | None, role: str, *, now: float | None = None) -> None:
    """Leave the stop's end: this process ended cleanly, at this time. Never raises."""
    if folder is None:
        return
    current: dict[str, Any] = _read(folder, role)
    if current.get("pid") != os.getpid():
        current = {"pid": os.getpid()}
    current["clean"] = True
    current["stopped"] = time.time() if now is None else now
    _write(folder, role, current)


def restart_line(role: str, before: Mapping[str, Any], *, now: float | None = None) -> str:
    """Write the line of a start that serves: the previous pid, whether it ended cleanly and the seconds not serving
    (from its stop to now, so the start's own time is in it); no seconds when the previous one did not end cleanly,
    and nothing about a previous one when there was none. Returns the text. A WARNING when the previous one did not end
    cleanly."""
    fields: dict[str, object] = {"program": role, "pid": os.getpid()}
    clean = bool(before.get("clean")) if before else False
    if before:
        old = before.get("pid")
        if isinstance(old, int):
            fields["old_pid"] = old
        fields["clean"] = clean
        stopped = before.get("stopped")
        if clean and isinstance(stopped, int | float):
            fields["not_serving_s"] = f"{max(0.0, (time.time() if now is None else now) - stopped):.1f}"
    text = night_log.line("restart", **fields)
    try:
        logging.getLogger(f"{night_log.LOGGER}.{role}").log(logging.WARNING if before and not clean else logging.INFO,
                                                            text)
    except Exception:
        pass
    return text


class EndStreamsOnStop:
    """ASGI middleware: a GET that is still open under one of `prefixes` (the doors' standing event streams, which a
    client keeps open for as long as it lives) ends when a stop is requested, so the server's wait for open responses
    is over in a moment and not at its backstop (`--timeout-graceful-shutdown`). Any other call under a prefix (a
    door's tool call) is left to finish; if the shutdown cancels it after a stop was requested, it ends quietly with a
    503 instead of an uncaught error (2.57.4). The response is closed properly where it had started."""

    def __init__(self, app: ASGIApp, prefixes: tuple[str, ...]) -> None:
        self.app = app
        self.prefixes = prefixes

    def _under_prefix(self, scope: Scope) -> bool:
        path = scope.get("path", "")
        return any(path == prefix or path.startswith(prefix + "/") for prefix in self.prefixes)

    def _watched(self, scope: Scope) -> bool:
        return scope["type"] == "http" and scope.get("method", "GET").upper() == "GET" and self._under_prefix(scope)

    async def _post_cut_by_stop(self, scope: Scope, receive: Receive, send: Send) -> None:
        """A door call that is not a GET runs as it did; if the server cancels it after a stop was requested (its
        graceful wait ended), that cancellation is the stop's own: the call ends with a 503 and the cancellation is not
        re-raised, so the server does not log it as an uncaught error. Any other cancellation propagates."""
        started = False

        async def tracked(message: Any) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracked)
        except asyncio.CancelledError:
            if not _requested:
                raise
            with contextlib.suppress(Exception):
                if not started:
                    await send({"type": "http.response.start", "status": 503, "headers": []})
                await send({"type": "http.response.body", "body": b"", "more_body": False})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not self._watched(scope) and self._under_prefix(scope):
            await self._post_cut_by_stop(scope, receive, send)
            return
        if not self._watched(scope):
            await self.app(scope, receive, send)
            return
        gone = asyncio.Event()
        if _requested:
            gone.set()
        _waiting.add(gone)
        started = False

        async def tracked(message: Any) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        work = asyncio.ensure_future(self.app(scope, receive, tracked))
        ender = asyncio.ensure_future(gone.wait())
        try:
            await asyncio.wait({work, ender}, return_when=asyncio.FIRST_COMPLETED)
            if work.done():
                work.result()
                return
            work.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await work
            if started:
                with contextlib.suppress(Exception):
                    await send({"type": "http.response.body", "body": b"", "more_body": False})
        finally:
            _waiting.discard(gone)
            ender.cancel()
            if not work.done():  # this call was itself cancelled: the stream goes with it
                work.cancel()


@contextlib.contextmanager
def heard(then: Callable[[], None]) -> Iterator[None]:
    """While this is open, a stop request runs `then` on the running event loop, and is then handed, unchanged, to
    whoever listened for it before (the server, which must have started listening already: it does before it starts
    the app). Where nothing listens for a request nothing is put in its way, so it still ends the process as it did;
    and off the main thread, where a process's requests cannot be listened for, this does nothing. The listeners that
    were there are put back at the end."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    _reset()
    loop = asyncio.get_running_loop()
    before: dict[int, Any] = {}

    def on_stop(sig: int, frame: Any) -> None:
        # A request arrives between any two steps of whatever the loop is running: `then` waits its turn on the loop.
        with contextlib.suppress(RuntimeError):  # the loop is closed: nothing is left to tell
            loop.call_soon_threadsafe(then)
            loop.call_soon_threadsafe(announce)
        before[sig](sig, frame)

    for sig in SIGNALS:
        listener = signal.getsignal(sig)
        if callable(listener):
            before[sig] = listener
            signal.signal(sig, on_stop)
    try:
        yield
    finally:
        for sig, listener in before.items():
            if signal.getsignal(sig) is on_stop:
                signal.signal(sig, listener)
