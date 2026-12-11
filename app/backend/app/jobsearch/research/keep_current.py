"""What the log and the scores hold is kept current with the settings in force, by the app itself (docs/PRD.md 39.14,
39.21, 39.23).

A save of Hard pass checks the whole log and every role again (`regate.py`), and a save of Prioritization works every
score out again (`prioritize.py`); each records the version of the settings it ran under. But a save that changes
nothing makes no new version and runs nothing, so a release leaves what it finds as it was: stops made before the
version was kept as data, or by older gates, and scores worked out before their version was kept, until the owner next
changes the setting. This runs the same re-gate and the same re-score whenever they are stale, whoever last saved the
settings:

- **at every start of the app**, as background work once the engine serves (`start_background`, from `main._running`:
  never before the port is bound, since a re-gate of a large log took minutes and the supervisor judges a start by its
  `/health`), so a release is followed as soon as the engine is up; and
- **at the start of the night's read** (the first step of `read_boards.bpmn`, `actions.keep_current`), so the night's
  work, and the postings it filters, begin from a log that is current.

Both are code. The re-gate resumes and never repeats (`regate.catch_up`): it reads nothing that is closed and no stop
already under the Hard pass in force, and it ends between slices when the engine is told to stop. When every stop and
every score is current they do nothing and take no writer's turn, so running them often costs a few counts. Nothing
here reads a job board, fetches a page or calls Claude. Services flush; the caller commits, except the re-gate and the
scores, which commit in slices where they can (`regate.py`, `prioritize.rescore`).
"""

import asyncio
import logging
from collections.abc import Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.jobsearch.gating import regate
from app.jobsearch.research import prioritize

log = logging.getLogger(__name__)


async def run(session: AsyncSession, owner: str, *, stop: Callable[[], bool] | None = None) -> dict:
    """Re-gate when stops are judged under an older Hard pass than the one in force (or none), then work the scores out
    again when some are under an older Prioritization (or none), in the order of the stages. Returns what each did, in
    the line a save would say: `{"gates": str | None, "scores": str | None}`, None for the one that had nothing to do
    (or failed). One that fails is logged with its traceback and is tried again at the next start or night, and the
    other still runs.

    **No turn for the checks, none held across the work.** Whether any stop or score is stale is a read in a reader's
    session; the work is committed in slices as it goes: the re-gate's (`regate.run`) and the scores' (a page of
    `prioritize.rescore` at a time). A failure rolls back only the slice that was open: the ones before it stay, and the
    next check finds what was not reached. Inside a savepoint or the engine's call (`db.can_release`) each is one
    transaction that goes with its savepoint, as the whole pass always was, and a failure there leaves nothing.

    `stop` is asked between the re-gate's slices (`regate.catch_up`): when it says the engine is stopping, the re-gate
    ends at the slice it committed, and the scores are left for the next start or night."""
    gates: str | None = None
    scores: str | None = None
    nested = not db.can_release(session)
    try:
        if nested:
            async with session.begin_nested():
                report = await regate.catch_up(session, owner, stop=stop)
        else:
            report = await regate.catch_up(session, owner, stop=stop)
        if report is not None and report.halted:
            log.info("the gates were being checked again when the engine was told to stop; the next start finishes: %s",
                     report.said)
            return {"gates": None, "scores": None}
        if report is not None:
            gates = report.said
            log.info("the gates were checked again, stops were under an older Hard pass: %s", gates)
    except Exception:
        if not nested:
            await session.rollback()
        log.exception("couldn't check the gates again for stops under an older Hard pass")
    try:
        if nested:
            async with session.begin_nested():
                scores = await prioritize.catch_up(session, owner)
        else:
            scores = await prioritize.catch_up(session, owner)
        if scores:
            log.info("the scores were worked out again, some were under an older Prioritization: %s", scores)
    except Exception:
        if not nested:
            await session.rollback()
        log.exception("couldn't work the scores out again for scores under an older Prioritization")
    return {"gates": gates, "scores": scores}


#: Set when the engine is told to stop (`request_stop`), asked between slices by the background run.
_stop_requested = False
#: The one background run of this process (`start_background`).
_task: asyncio.Task[None] | None = None


def stop_requested() -> bool:
    return _stop_requested


def request_stop() -> None:
    """The engine is stopping: a run in the background ends at the slice it is on."""
    global _stop_requested
    _stop_requested = True


def reset_stop() -> None:
    """A start of the engine: nothing has asked it to stop yet."""
    global _stop_requested
    _stop_requested = False


async def _background(owner: str) -> None:
    """`run` in a session of its own, as work of the engine. It never raises: a failure is logged and the next start or
    night tries again. With nothing stale it reads on readers and takes no writer's turn."""
    try:
        with db.background():
            async with db.session_factory()() as session:
                done = await run(session, owner, stop=stop_requested)
                await session.commit()
        if done["gates"] or done["scores"]:
            log.info("kept current in the background: %s", done)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("keeping the log current in the background failed; the next start or night tries again")


def start_background(owner: str) -> asyncio.Task[None]:
    """Ask for the run once the engine serves: one task, so a second ask while it is running gets the same task and
    queues nothing more (what is not done then is found by `stale`, as ever). The caller cancels it at shutdown."""
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(_background(owner), name="keep-current")
    return _task
