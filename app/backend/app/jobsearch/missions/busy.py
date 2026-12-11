"""One retry for a night step that finds the database too busy for its turn (`Busy`: it rolled back and changed
nothing), shared by every runner of a process's steps (the board read, Go, the mail read; PRD 28.17)."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from app import night_log
from app.errors import Busy

log = logging.getLogger(__name__)

#: A step is tried this many times in all, waiting `BUSY_WAIT_SECONDS` times the try's number between tries; `sleep`
#: is what a test replaces.
BUSY_TRIES = 4
BUSY_WAIT_SECONDS = 30
#: A run's own end (the write that closes the read's process or its run) is bookkeeping that must land: it is tried
#: this many times in all, about a quarter of an hour of waits, where a step has `BUSY_TRIES`.
END_TRIES = 8
sleep = asyncio.sleep


async def retrying[T](what: str, attempt: Callable[[], Awaitable[T]], *, tries: int | None = None,
                   wait: float | None = None, pause: Callable[[float], Awaitable[None]] | None = None,
                   run: str | None = None, state: str | None = None) -> T:
    """Run `attempt` (one try at the step, in a session of its own); when it raises `Busy`, wait and run it again, up
    to `tries` in all, then raise the last `Busy`. Any other error is raised at once, untried again. The arguments
    default to this module's values, read at the call so a test can replace them. When the last try is Busy too, the
    night log says so (`busy.giveup`), naming `run` (the run's first eight characters) and `state`, what the give-up
    leaves the run in, in a few words."""
    tries = BUSY_TRIES if tries is None else tries
    wait = BUSY_WAIT_SECONDS if wait is None else wait
    for n in range(1, tries + 1):
        try:
            return await attempt()
        except Busy as busy:
            if n == tries:
                try:
                    logging.getLogger(f"{night_log.LOGGER}.busy").warning(
                        night_log.line("busy.giveup", what=what, n=tries, run=run, state=state))
                except Exception:  # a log that fails says nothing
                    pass
                raise
            seconds = wait * n
            log.warning("%s found the database busy (%s); trying again in %s seconds", what, busy, seconds)
            await (pause or sleep)(seconds)
    raise AssertionError("unreachable")
