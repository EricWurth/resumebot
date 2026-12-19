"""Read the employers' boards: the night's read of every known employer's own job board into the posting index, the new
postings filtered in code and the descriptions read for the candidates (docs/PRD.md 28.4 to 28.10). The app's own work,
with no Claude. The read itself is `boards_night.py`, a background task that writes its outcome on the run when it ends;
this kind starts it once the run is saved, brings a run that never ended up to date, and takes up or closes a read the
app's restart cut short."""

import contextlib
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.missions import boards_night, record
from app.jobsearch.missions.kinds.base import Kind, Seed, Start, is_limit, limit
from app.jobsearch.missions.record import READ, Woken
from app.jobsearch.models import Mission, MissionRun
from app.jobsearch.postings import read_progress
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import hours, schedule_gate
from app.settings import settings
from app.sites import registry
from app.timeutil import aware, utc_now

#: The part of the read that reads a followed board's search alone (`ReadBoards.parts`).
BOARD_ONLY = "board"
#: What a failed read of the day leaves on its run that the next read of the day keeps: the sites done, the texts and
#: the counts (the same notes `read_progress.reset` carries from a read a block's end cut).
FAILED_KEEPS = ("sites_done", "read_parts", "details_done", "details_total", "read_counts", "read_counts_base",
                "read_snaps", "spent_before")


class ReadBoards(Kind):
    key = READ
    name = "Read the employers' boards"
    activity = "reading"
    defaults = {"details_per_night": 150}

    def first(self, last_search: datetime | None) -> Seed:
        return Seed(playbook=None, schedule={"kind": "daily", "at": "01:00"}, settings=dict(self.defaults),
                    state="on")

    def check(self, values: dict) -> dict:
        return {"details_per_night": limit(values, "details_per_night", 0, 2000, "descriptions to read a night")}

    def done_when(self, settings: dict) -> str | None:
        per_night = settings.get("details_per_night")
        return ("every known employer's board · "
                + (f"up to {per_night} descriptions read" if is_limit(per_night) else "every description read"))

    def parts(self) -> dict[str, tuple[str, ...]]:
        """The read of a followed board's search alone, at each time the board's runbook names (`read_times`), each
        starting 0 to 40 minutes after its time (`start_offset.py`, drawn once a day): the night's read does the rest of
        the work once a day, at the mission's own time."""
        return {BOARD_ONLY: registry.read_times()} if registry.read_times() else {}

    async def start_part(self, session: AsyncSession, owner: str, mission: Mission, by: str, part: str) -> Start:
        """The board-only read (docs/PRD.md 48.14): the board's search, the following of its roles and the filter, none
        of the employers' boards and no description. Launched as the night's read is, from its saved run."""
        if part != BOARD_ONLY:
            raise ValueError(f"the read has no part called {part}")
        return Start("running", "Reading a followed board's job search.",
                     {"reading": True, "board_only": True, "details_per_night": 0},
                     launch=lambda run_id: boards_night.start_in_background(run_id, owner, 0))

    async def start(self, session: AsyncSession, owner: str, mission: Mission, by: str) -> Start:
        """The read runs in the background (`boards_night.py`) and writes its own outcome on this run when it ends. The
        caller launches it once the run is saved: a task that began before the commit could look for a run that isn't
        there."""
        per_night = int(mission.settings.get("details_per_night") or 0)
        started: dict[str, Any] = {"reading": True, "details_per_night": per_night}
        if (earlier := await self._cut_today(session, mission)) is not None:
            if earlier.outcome == "failed":
                # It finished only the boards it noted: this read keeps them, with the texts and counts (as a resumed
                # read keeps its run's, `boards_night._run_holds_progress`), and does the rest again, careers pages and
                # feed searches included: they are not the day's done work (`read_progress.carried`).
                started.update({k: (earlier.started or {})[k] for k in FAILED_KEEPS if (earlier.started or {}).get(k)})
                started["carry_failed"] = True
            else:
                started["carry_from"] = str(earlier.id)  # the day's earlier read left this one its place (`reset`)
        return Start("running", "Reading the employers' boards.", started,
                     launch=lambda run_id: boards_night.start_in_background(run_id, owner, per_night))

    async def _cut_today(self, session: AsyncSession, mission: Mission) -> MissionRun | None:
        """The mission's latest run, when a block's end cut it with work left, or the schedule's own read of the night
        failed (the owner, 2026-12-07: it goes on with the boards it finished, not from scratch), and it began on the
        owner's calendar day it is now: the read that begins goes on with it. A run of an earlier day is no part of
        this day's night."""
        latest = await session.scalar(select(MissionRun).where(MissionRun.mission_id == mission.id, record.own_run())
                                      .order_by(MissionRun.started_at.desc()).limit(1))
        began = aware(latest.started_at) if latest is not None else None
        failed = latest is not None and latest.outcome == "failed" and not (latest.started or {}).get("board_only")
        if (latest is None or began is None or not (self.continues(latest) or failed)
                or latest.started_by != "schedule" or hours.day_of(began) != hours.day_of(utc_now())):
            return None
        return latest

    def starts_again(self, entry: MissionRun) -> bool:
        """The night's own read (not a board-only part) that the schedule started and that failed, or that a block's
        end cut with sites or texts left (the owner, 2026-11-28: it goes on in the day's next ticked block)."""
        board_only = (entry.started or {}).get("board_only")
        return entry.started_by == "schedule" and not board_only and (
            entry.outcome == "failed" or bool((entry.started or {}).get("block_cut")) and entry.outcome == "done"
            or self.pause_over(entry))

    def pause_over(self, entry: MissionRun) -> bool:
        """A read that left a board unread because its host was paused by a first refusal, once that pause has ended:
        the first ticked hour at or after the refusal plus 24 hours reads the board, in the block the pause ends in and
        not a day later (the owner, 2026-11-28: "Next block after 24 hours have passed"; the instant, not an hour's
        start)."""
        ends = (entry.started or {}).get("pause_ends")
        when = None
        if isinstance(ends, str):
            with contextlib.suppress(ValueError):
                when = aware(datetime.fromisoformat(ends))
        return entry.outcome == "done" and when is not None and when <= utc_now()

    def continues(self, entry: MissionRun) -> bool:
        """A read the end of its block cut with work left: the day's next block takes it up, as many times as the day
        has blocks (a failed read is tried again only `RESTARTS_A_DAY` times)."""
        return entry.outcome == "done" and (bool((entry.started or {}).get("block_cut"))
                                            or bool((entry.started or {}).get("pause_ends")))

    async def stop(self, session: AsyncSession, entry: MissionRun, stop: Literal["finish", "usage"],
                   note: str = "") -> bool:
        """The owner paused search activity (or the block ended): the read stops after its current request and ends
        "done" with its unread work waiting (`boards_night.cut`), so it goes on in the day's next ticked block once
        search activity runs. It is no stop for the usage limit (the read uses no Claude). True when a read in flight
        took it."""
        return stop == "finish" and boards_night.cut(entry.id)

    async def settle(self, session: AsyncSession, entry: MissionRun) -> None:
        """A read still marked running past the end of its night and the grace it is given is lost: it is closed as
        failed. Its own task stops itself at that time and writes why (`boards_night._finish`), so what is found here
        is one that did not (still running in this program, or left with no task): the words say which."""
        if not (entry.started or {}).get("reading"):
            return
        began = aware(entry.started_at)
        settings = (await profile_store.current(session, entry.owner)).settings
        if began is not None and utc_now() > boards_night.lost_after(settings, began):
            alive = boards_night.stop_run(entry.id)  # its task, if still alive in this program, stops with it
            record.end(entry, "failed", boards_night.lost_summary(settings, alive))
            if not alive:  # nothing runs it, so the process it left open at its step is closed with it
                await boards_night.end_unfinished(session, entry.owner, "the read ran past the night's end")

    async def reads_as(self, session: AsyncSession, entry: MissionRun) -> None:
        """What `settle` would leave on a run, on the read's copy: the close alone. The task is not asked to stop and
        the process it left open is not cancelled (that writes, and the page program has no task), and nothing is said
        in the night log: the schedule pass does all three."""
        if not (entry.started or {}).get("reading"):
            return
        began = aware(entry.started_at)
        settings = (await profile_store.current(session, entry.owner)).settings
        if began is not None and utc_now() > boards_night.lost_after(settings, began):
            record.end(entry, "failed", boards_night.lost_summary(settings, boards_night.alive(entry.id)), quiet=True)

    async def tend(self, session: AsyncSession, owner: str, mission: Mission, entry: MissionRun, peak: bool,
                   now: datetime) -> Woken:
        """The schedule pass found a read marked running that nothing in this program drives (its task died: its steps
        and its closing write stayed busy, found 2026-12-01 night): it is taken up again as a resume, in this ticked
        hour, with the sites and texts it had not reached, as a restart would. The pass reaches here only in a ticked
        hour of an unpaused grid, and a read past its night is closed by `settle` first."""
        if (entry.started or {}).get("reading") and not boards_night.alive(entry.id):
            boards_night.note_driver_missing(entry.id)
        if (entry.started or {}).get("reading") and settings.run_schedule and not boards_night.alive(entry.id):
            entry.started = {**(entry.started or {}), "resumed": int((entry.started or {}).get("resumed") or 0) + 1}
            record.after_commit(session, _resume(entry, owner))
        return []

    async def recover(self, session: AsyncSession, owner: str, now: datetime) -> int:
        """At the start: a board read still marked running was cut short by the restart (it lives in the app's own
        process, `boards_night.py`). It carries on with the sites and job texts it had not reached (its process is open
        at the step it was at, and the run holds what it finished: `read_progress.py`), launched once this transaction
        commits, until it is older than the owner's `board_read_resume_hours` (the next night's read is due by then):
        that one is closed as failed, and so is the process it left open. With no run to carry on, an open process is
        closed as before. A held start (the schedule off, `stack.py start --hold`: nothing runs by itself) carries
        nothing on and leaves a run it could carry on, and its open process, as they are for the next start that runs
        the schedule:
        the read fetches the employers' pages. A run already past the end of its block and the grace it is given
        (`boards_night.lost_after`) is closed as failed at once, and one found while search activity is paused is
        left as a held start leaves it: `tend` takes it up in the first ticked hour of an unpaused grid (deep review
        2, items 73 and 74). Returns how many runs were cut short."""
        rows = (await session.scalars(
            select(MissionRun).join(Mission, Mission.id == MissionRun.mission_id)
            .where(MissionRun.owner == owner, Mission.key == READ, MissionRun.outcome == "running"))).all()
        cut = [r for r in rows if (r.started or {}).get("reading")]
        current = (await profile_store.current(session, owner)).settings
        resume_hours = current.board_read_resume_hours
        paused = await schedule_gate.paused(session, owner)
        resumed = 0
        for entry in cut:
            began = aware(entry.started_at)
            age = int((now - began).total_seconds() // 3600) if began is not None else None
            if began is not None and now > boards_night.lost_after(current, began) and not resumed:
                # Past the end of its block and the grace it is given: a resume would be begun and stopped at once
                # (deep review 2, item 73).
                record.say("read", "read.recover", run=record.short(entry.id), hours=age, decision="closed",
                           why="past the end of its night and its grace")
                record.end(entry, "failed", "The read was cut short: the app restarted while it was running, "
                           "and its night was over.")
            elif began is not None and now - began <= timedelta(hours=resume_hours) and not resumed:
                resumed += 1
                carries = settings.run_schedule and not paused
                record.say("read", "read.recover", run=record.short(entry.id), hours=age,
                           decision="resume" if carries else "left",
                           why=None if carries else ("a held start carries nothing on" if not settings.run_schedule
                                                     else "search activity is paused"))
                if carries:
                    entry.started = {**(entry.started or {}),
                                     "resumed": int((entry.started or {}).get("resumed") or 0) + 1}
                    record.after_commit(session, _resume(entry, owner))
            else:
                record.say("read", "read.recover", run=record.short(entry.id), hours=age, decision="closed",
                           why="older than the resume limit" if not resumed else "another cut read was taken up")
                record.end(entry, "failed", "The read was cut short: the app restarted while it was running.")
        if not resumed:
            await boards_night.end_unfinished(session, owner, "the app restarted while the read was running")
        await session.flush()
        return len(cut)

    def progress(self, entry: MissionRun) -> dict[str, Any] | None:
        """While it reads: its own words and its sites against the sites there are (`read_progress.label`)."""
        started = entry.started or {}
        if entry.outcome == "running" and started.get("reading"):
            return read_progress.label(started)
        return super().progress(entry)


def _resume(entry: MissionRun, owner: str):
    run_id, per_night = entry.id, int((entry.started or {}).get("details_per_night") or 0)
    return lambda: boards_night.start_in_background(run_id, owner, per_night, True)


KIND = ReadBoards()
