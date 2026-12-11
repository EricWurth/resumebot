"""An item's time box covers its work, not its waits (release 2.39.0, lane G).

A browser item's try is boxed (`browser/code.py` `CODE_SECONDS`) so work that hangs is cut off. The waits the app itself
puts in front of the work (the job system's page lease, the pace gap of a host or group, the page-turn gap, a
Retry-After it honours) are not the work: a box that kept running through them cut off items that had done nothing yet
and recorded a timeout for them. Inside a box, a wait stops the clock and starts it again with what was left. Outside a
box nothing changes."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import time
from collections.abc import AsyncIterator

from app.jobsearch.work import clock


class Box:
    """One item's box: the seconds of work it allows, and how its waits went."""

    def __init__(self, seconds: float, cm: asyncio.Timeout) -> None:
        self.seconds = seconds
        self.cm = cm
        self.depth = 0
        self.left = seconds
        self.began = time.monotonic()
        self.waited = 0.0
        self.last_wait: str | None = None
        self._paused_at = 0.0

    def _pause(self, label: str) -> None:
        self.depth += 1
        if self.depth > 1:  # a wait inside a wait is the same wait
            return
        loop = asyncio.get_running_loop()
        when = self.cm.when()
        self.left = max((when - loop.time()) if when is not None else self.left, 0.0)
        self.cm.reschedule(None)
        self.last_wait = label
        self._paused_at = time.monotonic()

    def _resume(self) -> None:
        self.depth -= 1
        if self.depth > 0:
            return
        self.waited += time.monotonic() - self._paused_at
        self.cm.reschedule(asyncio.get_running_loop().time() + self.left)

    def ran_out(self) -> str:
        """What the log says when the box ran out: the work taken, the waiting that did not count, the last wait."""
        spent = time.monotonic() - self.began - self.waited
        last = f"; its last wait was for {self.last_wait}" if self.last_wait else "; it waited for nothing"
        return (f"the box of {self.seconds:.0f} seconds ran out after {spent:.0f} seconds of work and "
                f"{self.waited:.0f} waited{last}")


_CURRENT: contextvars.ContextVar[Box | None] = contextvars.ContextVar("time_box", default=None)


@contextlib.asynccontextmanager
async def box(seconds: float) -> AsyncIterator[Box]:
    """Time the work inside to `seconds`, waits (`waiting`) not counted; `TimeoutError` when the work runs over."""
    async with asyncio.timeout(seconds) as cm:
        made = Box(seconds, cm)
        token = _CURRENT.set(made)
        try:
            yield made
        finally:
            _CURRENT.reset(token)


@contextlib.asynccontextmanager
async def waiting(label: str, kind: str = "other") -> AsyncIterator[None]:
    """A wait the app puts before its work: inside a box the box's clock stops for it. `label` names the wait. Box or no
    box, the wait is also timed under `kind` in the time ledger (`work/clock.py`: `pace`, `lease`, `page_gap`, `backoff`
    ... and left out of the work's seconds when it is the owner's pace)."""
    current = _CURRENT.get()
    with clock.wait(kind):
        if current is None:
            yield
            return
        current._pause(label)
        try:
            yield
        finally:
            current._resume()
