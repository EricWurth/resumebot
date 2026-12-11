"""Read the employers' boards (docs/PRD.md 28.4 to 28.10), the app's own work before the search, with no Claude: new
links resolved to job systems, every due board read into the posting index, the new postings filtered in code, and
the descriptions read for the candidates whose list left them out. A posting the filter lets through becomes a role at
once (`sift.py`, `pipeline/from_posting.py`); there is no title pass to wait for.

It runs as a background task beside the scheduler and writes its outcome onto the mission's run when it ends. A read
still going when its night and the grace it is given are over (`lost_after`) stops itself and says which step it was at
(`_ran_out`); a run left with no task is closed by the mission's refresh, and one the app's restart cut short at the
start-up (`ReadBoards.recover`).

**Each step is a transaction of its own.** A read is long (a quarter of an hour on a quiet night, hours on a big one),
and a transaction that long holds every row it wrote until its end, so anything else that touches those rows waits for
the whole read and may fail. So the read is driven here, not run by the engine in one session: the
engine (`process.stepped_engine`) stops at every step, this driver runs the step's action in a session of its own, hands
the outcome to the engine (`complete`, which moves the process to the next step) and commits, so a step's rows are held
for that step and no longer. The two longest loops name their safe points as they go (`checkpoint`: a board read, a
slice of descriptions), and the same commit is made there. The layer that commits is this driver, never the services:
they flush, as ever.

What a read that stops part-way leaves is whole and is taken up by the next read: every step is the night's work to do
again and does only what is left (a posting not yet filtered is filtered, one without its text is read, a filter
board is read in full only every `Settings.full_read_every_days` and otherwise asks for what is new, docs/PRD.md 39.5
and 39.24), a merge is one unit inside its step, and a screened-out posting keeps its reason on its row. A step
that raised is rolled back, the steps before it stay, and the process is marked failed; a read cut short by a restart
leaves its process open, and the start-up (`end_unfinished`) and the next read close it.

Boards are read to their last page, so a big night can be long; the read ends with the night instead (the owner,
2026-11-24: "expand the window from 1 to 7am. We spend as much time as we need"; `read_ends`, docs/PRD.md 28.17),
with no limit of its own. It gives every fetcher it makes the same deadline
(`polite.READ_BY`), and the loops that read pages, boards and descriptions look at it between requests: past it nothing
new is begun, the board being read keeps the pages it has and is marked cut short (it closes nothing), and the run ends
done with what was read, the rest left for the next
read.

A night is one calendar day (the owner, 2026-11-28: "Can one night not be reframed to 24 hour window? Just one calendar
day?"), and a day's ticked hours may be several blocks. The read ends at its block's end (what is in flight finishes,
nothing new begins, a board cut part-way is stored with what was read and is not noted as read), and when sites or texts
were left because of it the run says so (`block_cut`): the schedule starts the read again in the day's next ticked
hour (`ReadBoards.starts_again`), and that read goes on with the sites, the job texts and the counts the earlier one
left (`read_progress.reset`, `carry_from`), so the day's boards are read once and its number of descriptions is one
number."""

import asyncio
import contextlib
import contextvars
import copy
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta

from process_engine.engine import Engine
from process_engine.errors import ActionError, NotWaiting
from process_engine.models import RUNNING, WAITING, ProcInstance
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db, night_log
from app.jobsearch import process, stages
from app.jobsearch.fetch import fault, groups, polite, traffic
from app.jobsearch.missions import busy, record
from app.jobsearch.models import JobPosting, Mission, MissionRun, Opportunity
from app.jobsearch.pipeline.quiet import report_lines
from app.jobsearch.postings import read_progress
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import checkpoint, engine_calls, stuck
from app.timeutil import aware

log = logging.getLogger(__name__)

#: What the board feed's part of the read did, as the night's report carries it (`read_night` of the board's reader).
BOARD_FEED_COUNTS = ("requests", "backoffs", "searches", "searches_read", "skipped", "unread", "stopped", "mode",
                     "details", "lists_read", "lists_missed", "gated_skips", "employer_skips", "dismissed",
                     "status_skips")
#: The counts a step may put in its `read.step` line: every other key of its answer is left out, so no text of a posting
#: or of a summary reaches the log. They are written as one text (`counts="employers=3 new=5"`).
STEP_COUNTS = ("employers", "seen", "new", "closed", "reopened", "failed", "unread", "cut", "rested", "candidates",
               "filled", "left", "read", "followed", "went", "silent")
#: A read whose driver is gone is said again after this long (seconds).
DRIVER_MISSING_EVERY = 900.0
_missing: night_log.Bounded = night_log.Bounded(16)


def _step_counts(result: object) -> str | None:
    """The allow-listed whole numbers of a step's answer, as "key=n key=n"; None when it has none."""
    if not isinstance(result, dict):
        return None
    shown = [f"{key}={result[key]}" for key in STEP_COUNTS
             if isinstance(result.get(key), int) and not isinstance(result.get(key), bool)]
    return " ".join(shown) or None


def note_driver_missing(entry_id: uuid.UUID, now: float | None = None) -> bool:
    """Say, at ERROR, that a run marked running has no task driving it in this program: the first time, then every
    quarter of an hour. True when a line was written."""
    at = time.monotonic() if now is None else now
    last = _missing.get(entry_id)
    if last is not None and at - last < DRIVER_MISSING_EVERY:
        return False
    _missing[entry_id] = at
    record.say("read", "read.driver_missing", level=logging.ERROR, run=record.short(entry_id))
    return True


def forget_driver_missing() -> None:
    """Clear `note_driver_missing`'s memory (the tests'; a new process starts empty)."""
    _missing.clear()


def _driver_done(entry_id: uuid.UUID, task: asyncio.Task) -> None:
    """The task's done-callback: a driver that raised, or was cancelled, is said with its run; one that ended well says
    nothing (its run's own `mission.end` does)."""
    if task.cancelled():
        record.say("read", "read.driver", run=record.short(entry_id), state="cancelled")
        return
    exc = task.exception()  # retrieved here, so the loop never reports it as "never retrieved"
    if exc is not None:
        record.say("read", "read.driver", level=logging.ERROR, run=record.short(entry_id), state="raised",
                   error=f"{type(exc).__name__}: {exc}")


def lost_after(settings, began: datetime) -> datetime:
    """When a read begun at `began` and still marked running is taken for lost: the end of its night and the grace.

    A read goes on reading until the end of its block of ticked hours (`read_ends`). What it is given after that to
    finish what it was doing (the requests in flight, the filter) and how long a read the app's restart cut short may
    carry on are the owner's, on the Read mission (`Settings.board_read_grace_minutes`, `board_read_resume_hours`). A
    run still going after the first is taken for lost, and the mission's refresh closes it as failed."""
    return read_ends(settings, began) + timedelta(minutes=settings.board_read_grace_minutes)


def read_ends(settings, at: datetime) -> datetime:
    """When the read begun at `at` ends: the end of the block of ticked hours of the mission's grid it is in, the day's
    end when the block never ends (docs/PRD.md 25.10). A read the owner starts outside every ticked hour has the length
    of the next block (`groups.block_left`). What is cut there goes on in the day's next block."""
    at = at.astimezone(UTC)
    return at + timedelta(seconds=groups.block_left(settings, at, record.READ))

#: Whether this read is the board-only one the schedule starts at a time the followed board's runbook names
#: (`read_times`): the board's own reader then reads whatever the hour (`read_night` of the board's reader asks). Set by
#: `read_boards` for the task that runs it, as `polite.READ_BY` is.
AT_ITS_TIME: contextvars.ContextVar[bool] = contextvars.ContextVar("at_its_time", default=False)

#: The reads in flight in this program, by their run's id.
_tasks: dict[uuid.UUID, asyncio.Task] = {}


#: The stop cell of each read in flight (`polite.READ_STOP`), by the run's id: `cut` sets it.
_stops: dict[uuid.UUID, list[bool]] = {}


def cut(entry_id: uuid.UUID) -> bool:
    """Stop a read after its current request, as its block's end does (`polite.READ_STOP`): nothing new is begun, what
    was read is kept, and the read ends "done" with its unread work waiting (`block_cut`) for the schedule to start
    again once search activity runs. True when a read of this run is in flight in this program."""
    cell = _stops.get(entry_id)
    if cell is None:
        return False
    cell[0] = True
    return True


def stop_run(entry_id: uuid.UUID) -> bool:
    """Stop the task of a run that is being marked lost, so two reads of one mission never go at once. True when a task
    was alive in this program and is now cancelled."""
    task = _tasks.get(entry_id)
    if task is None or task.done():
        return False
    task.cancel()
    return True


def _counted(n: int, one: str, many: str) -> str:
    return f"{n:,} {one if n == 1 else many}"


def _with_downloads(words: str) -> str:
    """The account with the night's downloads (`traffic.line`) as its last line, when anything was downloaded."""
    downloaded = traffic.line()
    return f"{words}\n{downloaded}" if downloaded else words


async def kept_since(owner: str, since: datetime) -> int:
    """How many of the postings first seen from `since` on are kept, that is passed the gates: their role is open (a
    role a gate stopped after it was made is screened out, not kept: the count `night.summary` gives as
    `postings.kept`), or they passed the filter and their role is not made yet. It is not `sifted["candidates"]`: that
    counts only what the filter step itself passed, and is 0 when the work queue filtered the postings first (found
    2026-11-30: "0 passed the filter" beside 681 kept)."""
    async with db.read_session_factory()() as reader:
        return int(await reader.scalar(select(func.count()).select_from(JobPosting).outerjoin(
            Opportunity, Opportunity.id == JobPosting.opportunity_id).where(
            JobPosting.owner == owner, JobPosting.first_seen >= since,
            or_(Opportunity.status.is_not(None) & (Opportunity.status != stages.GATED_OUT),
                JobPosting.opportunity_id.is_(None) & JobPosting.filtered_at.is_not(None)
                & JobPosting.filtered_by.is_(None)))) or 0)


def _kept_line(kept: int | None) -> list[str]:
    """The line for the postings kept, or none when the number is not known."""
    return [] if kept is None else [f"{kept:,} kept."]


def summary_words(read: dict, sifted: dict, details: dict | None = None, quiet: dict | None = None,
                  kept: int | None = None, fed: dict | None = None) -> str:
    """The run's account, in job-search words: the boards read and what is new on them, what the filter let through
    (each becomes a role), then what it stopped and why, a line for each with its count first.
    The machine's own tallies (every posting seen, the closed ones, reads that failed, descriptions fetched) are in the
    run's numbers, not here. A read whose time ran out says what was left: "Read 41 of 63 employer boards: ...", and
    "The read ran out of time (3 hours): 22 employer boards not read, 3 read in part, 1,204 descriptions not read.
    They wait for the next read." (`read` and `details` are the steps' own answers, `unread`, `cut` and `left`).
    The Applied roles that heard nothing back and moved to Gone Quiet are one line of their own, before the stops
    (`quiet` is the step's answer; the wording is `quiet.report_lines`, and nothing is said of none or of a blank
    number)."""
    employers, unread = int(read.get("employers") or 0), int(read.get("unread") or 0)
    rested = min(int(read.get("rested") or 0), unread)  # left unread by a rest (a soft limit), not by the clock
    unread -= rested
    employers_read = employers - unread - rested
    boards = _counted(employers, "employer board", "employer boards")
    lines = [
        f"Read {f'{employers_read:,} of {boards}' if unread or rested else boards}: "
        f"{_counted(read.get('new', 0), 'new posting', 'new postings')}.",
        *_kept_line(kept),
    ]
    cut, left = int(read.get("cut") or 0), int((details or {}).get("left") or 0)
    short = [f"{_counted(unread, 'employer board', 'employer boards')} not read"] if unread else []
    short += [f"{cut:,} read in part"] if cut else []
    short += [f"{_counted(left, 'description', 'descriptions')} not read"] if left else []
    if short:
        lines.append(f"The night ended before the read did: {', '.join(short)}. "
                     "They wait for the next read.")
    if rested:
        why = "; ".join(read.get("rests") or []) or "a site asked the reader to slow down again and again"
        boards_rested = _counted(rested, "employer board", "employer boards")
        lines.append(f"Rested until the next off hours ({why}): {boards_rested} not read. "
                     "They wait for the next read.")
    lines += report_lines(quiet)
    stopped = sorted((sifted.get("stopped") or {}).items(), key=lambda kv: -kv[1])
    if stopped:
        lines.append("Stopped:")
        lines += [f"{n:,} {why}" for why, n in stopped]
    # the followed board's search ended early: said here as the board-only line says it
    if fed and fed.get("stopped"):
        lines.append(f"The search stopped: {fed['stopped']}.")
    return "\n".join(lines)


def board_words(fed: dict, sifted: dict, kept: int | None = None) -> str:
    """The account of a board-only read, in job-search words: what the board's search found and what the filter let
    through, and why the search ended early when it did."""
    new = _counted(int(fed.get("new") or 0), "new posting", "new postings")
    lines = [f"Read a followed board's job search: {new}.", *_kept_line(kept)]
    if fed.get("stopped"):
        lines.append(f"The search stopped: {fed['stopped']}.")
    return "\n".join(lines)


def _run8() -> str | None:
    """The read's run, as a night line names it (its first eight characters); None outside a read's task."""
    run_id = read_progress.READ_RUN.get()
    return None if run_id is None else record.short(run_id)


def _subject(owner: str) -> str:
    return f"jobsearch-read:{owner}"


async def being_read(session: AsyncSession, owner: str) -> bool:
    """Whether the night's read of the employers' boards is still going: postings it has not filtered yet are still to
    become roles."""
    return await session.scalar(
        select(MissionRun.id).join(Mission, Mission.id == MissionRun.mission_id)
        .where(Mission.owner == owner, Mission.key == record.READ, MissionRun.outcome == "running").limit(1)
    ) is not None


async def end_unfinished(session: AsyncSession, owner: str, why: str) -> int:
    """Close the process of a read that never ended (the app restarted in the middle of it, or the task was cancelled):
    its steps were committed one by one, so it is left open at the step it was at, and nothing will go on with it. Never
    called while a read of the owner's is going (one at a time: `missions.refuse_a_second`). Flushes; the caller
    commits. Returns how many were closed."""
    open_ones = (await session.scalars(select(ProcInstance.id).where(
        ProcInstance.process_key == process.READ_BOARDS, ProcInstance.subject == _subject(owner),
        ProcInstance.status.in_((RUNNING, WAITING))))).all()
    for instance_id in open_ones:
        await stuck.cancel_instance(session, instance_id, why, "the night's read")
    await session.flush()
    return len(open_ones)


#: How long past the night's end a step that began after it is let run before the log says what it waits on.
PAST_END_LOOK_SECONDS = 30.0


def _waiting_on(task: asyncio.Task | None) -> str:
    """Where a task is suspended, as the innermost call it awaits: "file.py:123 function"."""
    coro = task.get_coro() if task is not None else None
    frame = None
    while coro is not None:
        frame = (getattr(coro, "cr_frame", None) or getattr(coro, "ag_frame", None) or getattr(coro, "gi_frame", None)
                 or frame)
        coro = getattr(coro, "cr_await", None) or getattr(coro, "ag_await", None) or getattr(coro, "gi_yieldfrom", None)
    if frame is None:
        return "nothing it can name"
    name = frame.f_code.co_filename.replace("\\", "/").rsplit("/", 1)[-1]
    return f"{name}:{frame.f_lineno} {frame.f_code.co_name}"


def _say_past_the_end(step: str, task: asyncio.Task | None) -> None:
    log.warning("the read's step '%s' is still going past the night's end; it waits on %s", step, _waiting_on(task))


def _watch_the_end(step: str) -> asyncio.Handle | None:
    """One log line when the step is still running past the night's end (`polite.READ_BY`), naming what it waits on, so
    a stalled step says who holds it. None with no deadline."""
    if (by := polite.READ_BY.get()) is None:
        return None
    late = by - time.monotonic()
    delay = late if late > 0 else PAST_END_LOOK_SECONDS
    return asyncio.get_running_loop().call_later(delay, _say_past_the_end, step, asyncio.current_task())


async def _run_step(engine: Engine, instance_id: uuid.UUID) -> bool:
    """Do the step the read's process waits at, in a session of its own, and commit it with the process's move to the
    next step. False when the process has ended (done, failed or cancelled) and there is none. The step's action is
    given what any action is (the session, the instance, a copy of its data) and may name safe points
    (`checkpoint.reached`), where this session is committed too. An action's named error goes to the engine as one; any
    other failure rolls the step back, marks the process failed (in a session of its own, so it holds) and is raised."""
    step = None
    try:
        async with db.read_session_factory()() as reader:  # where the process waits: no writer's turn for the look
            where = await engine.where_is(reader, instance_id)
            if where["status"] not in (RUNNING, WAITING):
                return False
            waits = [w for w in where["waiting_for"] if w["kind"] == "deferred"]
            if not waits:
                raise RuntimeError(f"the read waits at '{where['step']}', which no code does")
            step = waits[0]["step"]
            action = engine.registry.get(waits[0]["payload"]["action"])
            instance = await reader.get(ProcInstance, instance_id)
            if action is None or instance is None:  # the engine only waits at an action that is registered
                raise RuntimeError(f"the read's step '{step}' has no action to run")
            data = copy.deepcopy(instance.data or {})
        watch = _watch_the_end(step)
        try:
            return await busy.retrying(
                f"the read's step '{step}'", lambda: _do_step(engine, instance_id, step, action, instance, data),
                run=_run8(), state="the read's process is marked failed and the run ends failed")
        finally:
            if watch is not None:
                watch.cancel()
    except Exception as exc:
        if step is not None:
            await _fail(engine, instance_id, step, exc)
        raise


async def _do_step(engine: Engine, instance_id: uuid.UUID, step: str, action, instance: ProcInstance,
                   data: dict) -> bool:
    """One try at a step, in a session of its own, committed with the process's move to the next step. `Busy`
    (the writer's turn did not come in time) rolls the try back and is raised to `_run_step`, which tries again."""
    began = time.monotonic()
    async with db.session_factory()() as session:  # untouched until the step's first statement: that takes the turn
        counts, failed = None, None
        try:
            async with checkpoint.saving_as_it_goes(session):
                result = await action.fn(session, instance, copy.deepcopy(data))
        except ActionError as error:
            await session.rollback()
            failed = error.code
            try:
                await engine.complete(session, instance_id, step, error=error.code, error_message=error.message)
            except NotWaiting:  # the process was closed (its run was marked lost): the read ends quietly
                await session.rollback()
                return False
        else:
            counts = _step_counts(result)
            try:
                await engine.complete(session, instance_id, step, result)
            except NotWaiting:
                await session.rollback()
                return False
        await session.commit()
    # said once the step is saved (its end only), from what is in hand: no turn is taken for it
    record.say("read", "read.step", run=_run8(), step=step, seconds=int(time.monotonic() - began),
               counts=counts, error=failed)
    return True


async def _fail(engine: Engine, instance_id: uuid.UUID, step: str, exc: Exception) -> None:
    """Mark the read's process failed at the step that raised, with why. Never raises: the failure that is being
    reported matters more than the record of it."""
    async def mark() -> None:
        async with db.session_factory()() as session:
            await engine.complete(session, instance_id, step, error="step_failed",
                                  error_message=f"{type(exc).__name__}: {exc}"[:300])
            await session.commit()

    try:  # a busy database is waited out, as a step is (found 2026-12-01: the process stayed open)
        await busy.retrying("marking the read's process failed", mark, tries=busy.END_TRIES, run=_run8(),
                            state="the process stays open at its step until a later read closes it")
    except Exception:
        log.exception("couldn't mark the read's process failed")


async def _open_instance(session: AsyncSession, owner: str) -> uuid.UUID | None:
    return await session.scalar(select(ProcInstance.id).where(
        ProcInstance.process_key == process.READ_BOARDS, ProcInstance.subject == _subject(owner),
        ProcInstance.status.in_((RUNNING, WAITING))).order_by(ProcInstance.created_at.desc()).limit(1))


def _numbers_of(data: dict, instance_id: uuid.UUID, noted: dict | None) -> tuple[dict, dict, dict, dict]:
    """(the read's counts, the filter's, the descriptions', and the run's numbers) from what the read's process holds.
    `noted` is the whole night's counts the run holds (`read_progress.counts_noted`): the run's own, a stretch taken up
    again too. Shared by a read that ended and one that was stopped at its time (`_ran_out`)."""
    read, sifted, details = data.get("read") or {}, data.get("sifted") or {}, data.get("details") or {}
    if noted:
        read = {**read, **noted}
    warn, went = data.get("notices") or {}, data.get("quiet") or {}
    fed = data.get("board_feed") or {}
    # (when the run's counts hold the feed's, noted search by search, they are not added a second time)
    if not (noted or {}).get(read_progress.BOARD_FEED_NOTED):
        read = {**read, "seen": read.get("seen", 0) + int(fed.get("seen") or 0),
                "new": read.get("new", 0) + int(fed.get("new") or 0)}
    counts = {**{k: read.get(k, 0) for k in ("employers", "failed", "seen", "new", "closed", "reopened", "unread",
                                             "cut", "rested")},
              "candidates": sifted.get("candidates", 0), "filtered_out": sifted.get("stopped") or {},
              "routes": sifted.get("routes") or {},
              "details": int(details.get("filled") or 0) + int(read.get("texts_filled") or 0),
              "details_left": int(details.get("left") or 0),
              "faults": read.get("faults") or [], "rests": read.get("rests") or [], "layoff_notices": warn,
              "followed": int((data.get("followed") or {}).get("followed") or 0),
              "posting_went": int(went.get("went") or 0), "no_reply": int(went.get("silent") or 0),
              "no_reply_days": went.get("days"),
              "board_feed": {key: fed.get(key) for key in BOARD_FEED_COUNTS},
              "instances": [str(instance_id)],
              # how many failed reads of the night were whose fault (`fault.count`): the summary, the refusal counting
              # and the log say the same answer
              "fault_tally": fault.tally_of()}
    return read, sifted, details, counts


async def _run_holds_progress(resume: bool = True) -> bool:
    """Whether the run this task reads for already notes sites it has read (`read_progress.sites_done`), as a resumed
    read's run does, or as the run of a read that goes on from a failed one of the same day (`carry_failed`, the owner,
    2026-12-07) does: its sites are those the failed read finished."""
    run_id = read_progress.READ_RUN.get()
    if run_id is None:
        return False
    async with db.read_session_factory()() as reader:
        entry = await reader.get(MissionRun, run_id)
    started = (entry.started or {}) if entry is not None else {}
    return bool(started.get("sites_done") and (resume or started.get("carry_failed")))


async def read_boards(owner: str, details_per_night: int, resume: bool = False,
                      board_only: bool = False, began: datetime | None = None) -> tuple[str, str, dict]:
    """One night's read, run as its playbook (playbooks/jobsearch/read_boards.bpmn), so every step shows in the
    process view. Returns (outcome, summary, counts). It reads until the night's end (see the module's docstring):
    then it ends "done" with what it read. Each step is committed when it ends (see
    the module's docstring); a step that raises ends the read by raising, with the steps before it kept. `resume`: the
    app restarted in the middle of the read, so it takes up the process it left open at its step instead of beginning
    another (the sites and texts it had done are on its run: `read_progress.py`); with no process open it begins a new
    one, keeping what its run holds.
    `board_only`: the read the schedule starts at a time the followed board's runbook names (`read_times`): the
    process is the same one and its gateways take the short way, the board's search, the following of its roles and
    the filter, and no employer's board and no description (`details_per_night` is 0).
    `began` is when the run began (a read taken up again after the night's end has the run's, not a fresh start): the
    night's end is counted from it, so a read resumed after the night ends ends at once and the steps after it run in
    the grace, and is never given the whole night again."""
    async with db.read_session_factory()() as reader:  # the owner's hours, read at this read's start
        settings = (await profile_store.current(reader, owner)).settings
    now = datetime.now(UTC)
    # every fetcher the steps make takes the night's end as its deadline
    left = (read_ends(settings, began or now) - now).total_seconds()
    by = time.monotonic() + max(left, 0.0)
    token = polite.READ_BY.set(by)
    # ... and none of them begins a request once that end has passed, however long the request waited its turn (a
    # board's page behind one in flight, the feed a later step asks): what is in flight finishes, nothing new starts.
    nothing_new = polite.NOTHING_NEW_AFTER_END.set(True)
    at_its_time = AT_ITS_TIME.set(board_only)
    fault.begin_tally()  # this read's task: every failed read it records is counted by whose fault it was
    try:
        engine = process.stepped_engine()
        async with db.session_factory()() as session:
            instance_id = await _open_instance(session, owner) if resume else None
            if instance_id is None:
                await end_unfinished(session, owner, "a later read began")
                # A read taken up again whose process was closed (it failed at a step, or its end was lost) begins a
                # new process but keeps the sites and counts its run holds, so the boards it read are not read twice.
                if not await _run_holds_progress(resume):
                    await read_progress.reset(session)
                instance = await engine.start(
                    session, process.READ_BOARDS,
                    {"owner": owner, "details_per_night": details_per_night, "board_only": board_only},
                    subject=_subject(owner))
                await session.commit()
                instance_id = instance.id
        while await _run_step(engine, instance_id):
            pass
        async with db.session_factory()() as session:
            instance = await session.get(ProcInstance, instance_id)
            if instance is None:
                raise RuntimeError("the read's process is gone")
            data, status, error = dict(instance.data or {}), instance.status, instance.error
    finally:
        AT_ITS_TIME.reset(at_its_time)
        polite.NOTHING_NEW_AFTER_END.reset(nothing_new)
        polite.READ_BY.reset(token)
    read, sifted, details, counts = _numbers_of(data, instance_id, await read_progress.counts_noted())
    # The block's end cut the read when its time was out and work was left: the day's next block goes on with it (the
    # owner, 2026-11-28; `ReadBoards.starts_again`). The pages the filter read to learn where postings are come out of
    # the day's number of descriptions (`read_progress.reset`).
    counts["places_read"] = int(sifted.get("read") or 0)
    kept = await kept_since(owner, began or now)
    stopped = bool((polite.READ_STOP.get() or [False])[0])  # paused by the owner: cut like the block's end
    counts["block_cut"] = bool((time.monotonic() >= by or stopped) and not board_only and (
        counts.get("unread") or counts.get("cut") or counts.get("details_left")))
    warn = data.get("notices") or {}
    quiet = data.get("quiet")  # what the step that moves roles to Gone Quiet answered: nothing when the read failed
    fed = data.get("board_feed") or {}  # the board feed's postings join the same index: they count among the boards'
    # Roles move with no read at all (no Claude, no fetching), so they can have moved on a night whose read failed after
    # the step or found no site to read: both exits say so on a line after their own sentence. The cut to 500 characters
    # is for the failure's sentence alone, so the line is never cut off.
    after = "".join(f"\n{line}" for line in report_lines(quiet))
    if status == "failed":
        return "failed", f"The read failed: {error}"[:500] + after, counts
    if board_only:
        return "done", _with_downloads(board_words(fed, sifted, kept)), counts
    if not read.get("employers") and read.get("faults") and not int(fed.get("requests") or 0):
        # the read failed before it counted a site, and the board feed read nothing either: not "no site"
        return "failed", f"The read failed: {read['faults'][0].get('why')}"[:500] + after, counts
    if not read.get("employers"):
        nothing = "No switched-on site can be read yet: switch one on, or wait while its job system is found."
        return "done", nothing + after, counts
    words = _with_downloads(summary_words(read, sifted, details, quiet, kept, fed))
    if warn.get("added"):
        notices = _counted(warn["added"], "new layoff notice", "new layoff notices")
        words += f"\n{notices} at {_counted(warn['employers'], 'employer', 'employers')}."
    tried = int(read.get("employers") or 0) - int(read.get("unread") or 0)  # the boards the read began
    return ("failed" if tried and read.get("failed") == tried else "done"), words, counts


def lost_summary(settings, task_alive: bool, step: str | None = None) -> str:
    """Why a read taken for lost was closed, in the owner's words. A read that was still running in this program ran
    past its night and the grace it is given (`lost_after`): it was stopped, and the step it was at is named when it is
    known. One with no task left no word of how it ended: a restart is closed at the start-up
    (`ReadBoards.recover`), with its own words, so none is blamed here."""
    if not task_alive:
        return ("The read never finished: it was still marked running past the night's end and the grace, and nothing "
                "was running it.")
    at = f" at the step '{step}'" if step else ""
    return (f"The read ran out of time{at}: it was still going {settings.board_read_grace_minutes} minutes after the "
            "night's end, so it was stopped. What it had read is saved; the rest waits for the next read.")


async def _ran_out(owner: str, settings) -> tuple[str, str, dict]:
    """The outcome of a read stopped at its time (`_finish`): which step it was at, what it had read by then (what its
    process holds and the run's own notes), and its process closed so none is left open at that step. The stop is
    recorded as the failure it is: the steps after the one it was at never ran."""
    step, counts = None, {}
    async with db.read_session_factory()() as reader:
        instance_id = await _open_instance(reader, owner)
        if instance_id is not None:
            where = await process.stepped_engine().where_is(reader, instance_id)
            step = where.get("step_name") or where.get("step")
            instance = await reader.get(ProcInstance, instance_id)
            data = dict(instance.data or {}) if instance is not None else {}
            counts = _numbers_of(data, instance_id, await read_progress.counts_noted())[3]
    async def close() -> None:
        async with db.session_factory()() as session:
            await end_unfinished(session, owner, "the read ran out of time")
            await session.commit()

    await busy.retrying("closing the read's process", close, tries=busy.END_TRIES, run=_run8(),
                        state="the process stays open until a later read closes it")
    summary = lost_summary(settings, True, step)
    if counts.get("employers"):
        read = _counted(counts["employers"], "employer board", "employer boards")
        summary += f" It had begun {read} and found {_counted(counts['new'], 'new posting', 'new postings')}."
    return "failed", summary, counts


@db.background_work  # the background limits, though a request started it (`db.background`)
async def _finish(entry_id: uuid.UUID, owner: str, details_per_night: int, resume: bool = False) -> None:
    """The background task: read, then write the outcome on the mission's run. It is launched once that run is saved
    (`missions.start`); a run that isn't there (its transaction was rolled back) is no read. A read still going when its
    night and the grace it is given are over (`lost_after`) stops itself and says where (`_ran_out`), whatever it was
    waiting on, so the run ends with its own reason; the mission's refresh closes only a run that has no task."""
    async with db.session_factory()() as session:
        entry = await session.get(MissionRun, entry_id)
    if entry is None or entry.outcome != "running":
        return
    read_progress.READ_RUN.set(entry_id)  # this task's own context: the steps note their progress on the run
    stop = _stops[entry_id] = [False]
    polite.READ_STOP.set(stop)  # `cut` sets it; the fetchers the steps make read it
    async with db.read_session_factory()() as reader:
        settings = (await profile_store.current(reader, owner)).settings
    began = aware(entry.started_at)
    left = (lost_after(settings, began) - datetime.now(UTC)).total_seconds() if began is not None else None
    limit = asyncio.timeout(None if left is None else max(left, 0.0))
    try:
        async with limit:
            outcome, summary, counts = await read_boards(owner, details_per_night, resume,
                                                         bool((entry.started or {}).get("board_only")), began)
    except TimeoutError as exc:
        if limit.expired():
            outcome, summary, counts = await _ran_out(owner, settings)
        else:  # a timeout of the read's own: it failed, as any other error does
            log.exception("reading the boards failed")
            outcome, summary, counts = "failed", f"The read failed: {exc}"[:500], {}
    except Exception as exc:  # the run must end with a reason, whatever went wrong
        log.exception("reading the boards failed")
        outcome, summary, counts = "failed", f"The read failed: {exc}"[:500], {}
    _stops.pop(entry_id, None)

    async def write() -> None:
        async with db.session_factory()() as session:
            entry = await session.get(MissionRun, entry_id)
            if entry is not None and entry.outcome == "running":
                entry.outcome, entry.summary, entry.ended_at = outcome, summary, datetime.now(UTC)
                entry.started = {**(entry.started or {}), "reading": False, **counts}
                await session.commit()

    try:  # busy is waited out; if it stays, the run stays running and the schedule pass drives it again
        await busy.retrying("writing the read's outcome", write, tries=busy.END_TRIES, run=record.short(entry_id),
                            state="the run stays running and the schedule pass takes it up again")
    except Exception:
        log.exception("couldn't write the read's outcome; the schedule pass takes the run up again")


def alive(entry_id: uuid.UUID) -> bool:
    """Whether a read of this run is in flight in this program."""
    task = _tasks.get(entry_id)
    return task is not None and not task.done()


def _launch(key: tuple[uuid.UUID, str, int, bool]) -> None:
    """The task itself: `engine_calls.start("boards_night", key)` runs this in the program that does the work. `key` is
    (the run's id, the owner, the descriptions a night, whether it carries on a cut-short read)."""
    entry_id, owner, details_per_night, resume = key
    if (alive := _tasks.get(entry_id)) is not None and not alive.done():
        return  # this run's read is going already
    task = asyncio.get_running_loop().create_task(_finish(entry_id, owner, details_per_night, resume))
    _tasks[entry_id] = task
    record.say("read", "read.driver", run=record.short(entry_id), state="resumed" if resume else "started")
    task.add_done_callback(lambda t: _tasks.pop(entry_id, None) if _tasks.get(entry_id) is t else None)
    task.add_done_callback(lambda _t: _stops.pop(entry_id, None))
    task.add_done_callback(lambda t: _driver_done(entry_id, t))


engine_calls.register("boards_night", _launch)


def start_in_background(entry_id: uuid.UUID, owner: str, details_per_night: int, resume: bool = False) -> None:
    """Start the read of a saved run: asked of the engine door by name, so no request path makes the task itself."""
    engine_calls.start("boards_night", (entry_id, owner, details_per_night, resume))


async def stop_all() -> None:
    """At shutdown: cancel the reads in flight (their runs are closed by the refresh after the restart)."""
    for task in list(_tasks.values()):
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
