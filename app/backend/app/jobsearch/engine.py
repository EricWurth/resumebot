"""The engine program: `uvicorn app.jobsearch.engine:app`, on the page's port plus 100.

It runs the schedule, the work queue, the fetchers and the doors the lanes use: the lane doors (`ROUTERS`, the runner's
routes under `/api/v1/agent/`) and the mounts `/mcp` and `/mcp-browser` (`DOORS`), and it answers its own `/health`.
Every other route is the page's (`page.ROUTERS`). Its start-up is `main.lifespan_for("engine")`: the instance lock,
the schema (the only migration), the start-up fix-ups, the lookups (the roles index and the classifier, built on
readers), then the doors, the schedule, the dispatcher and the workers.
`main` is imported when the engine starts, not when this module is imported: `main` builds the whole app, which asks
this module for its lists, so a top-level import would be circular. That costs memory, not behaviour, and the doors are
built once for the process (`factory._door`). `_start` is the one place that reaches `main`, and a test replaces it."""

import asyncio
import contextlib
from collections.abc import AsyncIterator

from fastapi import FastAPI

from app import notice
from app.jobsearch.factory import build_app
from app.jobsearch.fetch import tunnel_meter
from app.jobsearch.pipeline import live_sink
from app.settings import settings
from app.sites import added

#: The routers the engine puts on its app ("package.module:attribute"): the lane doors (the runner's hand-out,
#: instructions, context, heartbeat, drain, busy, tabs and reconcile, capabilities and seat).
ROUTERS: tuple[str, ...] = ("app.jobsearch.routes.runner:router", "app.jobsearch.routes.otlp:router")

#: The doors the engine mounts (paths in `factory.MOUNTS`): the scout's door and the browser door, which the pool's
#: sessions call and whose tools hold the browser's state.
DOORS: tuple[str, ...] = ("/mcp", "/mcp-browser")


def _start(application: FastAPI) -> contextlib.AbstractAsyncContextManager[None]:
    """The engine's start and stop as `main` has them. `main` is imported here and not at the top: see the module
    docstring. `tests/split/test_live_signal.py` replaces this function with a recorder, so it keeps this name."""
    from app.jobsearch import main

    return main.lifespan_for("engine")(application)


@contextlib.asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """`_start`'s start and stop, with one thing added: while the engine runs, a commit's live items are sent to the
    page as a datagram (`live_sink.WireSink`) and not published here, where no stream is open. The local sink is put
    back at the end, because the tests enter more than one program's start in one process."""
    live_sink.use(live_sink.WireSink())
    try:
        async with _start(application):
            # The sites the owner added are read by their own asks (`sites/added.py`): made as the engine starts, and
            # again at each bell, since the page rings it after a change the owner made.
            await added.reload()
            notice.observe(added.heard)
            meter = asyncio.create_task(tunnel_meter.loop(), name="tunnel-meter") if settings.egress_info else None
            try:
                yield
            finally:
                from app.jobsearch.fetch import day_counts
                from app.jobsearch.missions import catch_up
                from app.jobsearch.work import day_tally, old_bodies

                # A loop that holds a tab (up to PAGE_SECONDS) must not write after the teardown below. (The Go
                # pre-check's task, `loops.schedule.start_go_precheck`, is not cancelled here: it is left as it was.)
                await catch_up.stop_looking()
                if meter is not None:
                    meter.cancel()
                    await asyncio.gather(meter, return_exceptions=True)
                    await tunnel_meter.stop()  # the last bytes go to the day's row
                day_counts.note()  # the last change of the meter, before the final flush
                with contextlib.suppress(Exception):
                    await day_tally.flush(settings.owner)  # the day's numbers outlive this process
                await old_bodies.stop()  # the clear of old page bodies ends at once; it keeps no progress
                notice.unobserve(added.heard)
                await added.settled()
    finally:
        live_sink.use(None)


app = build_app("engine", lifespan)
