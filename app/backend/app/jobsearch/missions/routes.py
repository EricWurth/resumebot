"""The missions over HTTP (docs/PRD.md path 18): the list with each mission's schedule and last run, the settings they
run with, run now, pause, resume, and change.

A mission there is none of is 404, one already running is 409, a schedule or setting that does not fit is 422
(`missions.MissionError`, `mission_numbers.NumbersError`); Claude work asked for inside the peak hours the owner chose
to avoid is 409 (`night.PeakHours`)."""

import uuid
from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel

from app import db
from app.db import ReadSession, Session
from app.errors import Busy, DomainError
from app.jobsearch.actors import BY_OWNER, actor_name
from app.jobsearch.missions import core as missions
from app.jobsearch.missions import numbers as mission_numbers
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import engine_calls, schedule_gate
from app.jobsearch.work import hours as night
from app.settings import settings

router = APIRouter(prefix="/api/v1")

#: How long the page waits for the engine to carry out Run now before it says the engine did not answer.
WAIT_SECONDS = 20


class _Refused(DomainError):
    """A refusal the engine's Run now gave (`missions.asked.run`), said again with the status and words it had."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class PauseBody(BaseModel):
    until: datetime | None = None
    why: str = ""


class MissionChangeBody(BaseModel):
    schedule: dict | None = None
    settings: dict | None = None
    why: str = ""


class NumbersBody(BaseModel):
    values: dict
    why: str = ""


def _peak_section(profile_settings) -> dict:
    """Claude's peak hours as the Missions screen draws them: where they stand now, and the settings that set them."""
    return {**night.peak_view(profile_settings),
            "numbers": mission_numbers.fields(mission_numbers.PEAK, profile_settings)}


def _gaps_section(profile_settings) -> dict:
    """Find Gaps and the Coach as the Missions screen draws them: the settings that set what a run reads and asks."""
    return {"numbers": mission_numbers.fields(mission_numbers.GAPS, profile_settings)}


async def _schedule_state(session) -> dict:
    """Whether search activity is paused (docs/PRD.md 25.10, "Pause search activity") and since when."""
    since = await schedule_gate.since(session, settings.owner)
    return {"paused": since is not None, "since": since.isoformat() if since is not None else None}


async def _detail(mission_id: uuid.UUID) -> dict:
    """The mission as the page reads it, after a write was committed: read on a reader, which takes no turn."""
    async with db.read_session_factory()() as reader:
        return await missions.detail(reader, settings.owner, mission_id)


@router.get("/missions")
async def mission_list(session: ReadSession) -> dict:
    """Every mission: what it is for, its schedule, when it next runs, how its last run ended, on or paused, and the
    profile settings it runs with. Claude's peak hours come with their own settings."""
    listed = await missions.listing(session, settings.owner)
    profile = await profile_store.current(session, settings.owner)
    return {"missions": listed, "peak": _peak_section(profile.settings), "gaps": _gaps_section(profile.settings),
            "schedule": await _schedule_state(session)}


@router.get("/missions/schedule-pause")
async def schedule_pause_state(session: ReadSession) -> dict:
    """Whether the owner paused search activity."""
    return await _schedule_state(session)


@router.post("/missions/schedule-pause")
async def schedule_pause(session: Session) -> dict:
    """"Pause search activity" (the owner, 2026-11-28): nothing the schedule runs starts, a scheduled run in flight
    stops after its current item, the browser stays open and the app keeps running, until it is resumed. What the owner
    starts himself, Agent Settings' "Pause all" and each mission's own pause are not touched."""
    await schedule_gate.pause(session, settings.owner)
    await session.commit()
    # The engine looks at the clock now, so a scheduled run in flight is stopped at once and not at the next look. With
    # the engine stopped the ask is kept and the look is made when it next runs: no answer is needed, no error shown.
    await engine_calls.ask(session, settings.owner, "mission.schedule_pass", {}, WAIT_SECONDS)
    async with db.read_session_factory()() as reader:
        return await _schedule_state(reader)


@router.post("/missions/schedule-resume")
async def schedule_resume(session: Session) -> dict:
    """Resume what "Pause search activity" held: the engine looks at the clock at once, as a pause makes it (the owner,
    2026-12-07), so what is due starts now, not at the next look, and a resume in a block's last minutes is not lost."""
    await schedule_gate.resume(session, settings.owner)
    await session.commit()
    await engine_calls.ask(session, settings.owner, "mission.schedule_pass", {}, WAIT_SECONDS)
    async with db.read_session_factory()() as reader:
        return await _schedule_state(reader)


@router.patch("/missions/numbers")
async def mission_numbers_change(body: NumbersBody, session: Session) -> dict:
    """Change the settings missions run with (`missions/numbers.py`: packets' bars, readers a night, when the classifier
    learns, peak hours). Each is a field of the profile's Settings, so the change is the next version of that
    document, with who and why, and every other field kept."""
    version = await mission_numbers.save(session, settings.owner, body.values, by=BY_OWNER, why=body.why)
    await session.commit()
    async with db.read_session_factory()() as reader:
        profile = await profile_store.current(reader, settings.owner)
    return {"saved": version is not None, "version": version,
            "peak": _peak_section(profile.settings), "gaps": _gaps_section(profile.settings)}


@router.get("/missions/{mission_id}")
async def mission_detail(mission_id: uuid.UUID, session: ReadSession) -> dict:
    return await missions.detail(session, settings.owner, mission_id)


@router.post("/missions/{mission_id}/run")
async def mission_run(mission_id: uuid.UUID, session: Session) -> dict:
    """Run now, whatever the schedule and even when paused. The engine does it (`missions.asked.run`): some kinds read
    the network to begin, and the page never does. This saves the ask and waits for the answer: the run as the page
    reads it, or the refusal the run met, said again with its status and words. With the engine stopped the ask is kept
    and the answer is 503 saying so: the run starts when the engine next runs."""
    answer = await engine_calls.ask(
        session, settings.owner, "mission.run", {"mission_id": str(mission_id)}, WAIT_SECONDS)
    if answer is None:
        raise Busy(engine_calls.WORKER_NOT_RUNNING)
    if "refused" in answer:
        raise _Refused(answer["refused"]["status"], answer["refused"]["message"])
    return answer["run"]


@router.post("/missions/{mission_id}/pause")
async def mission_pause(mission_id: uuid.UUID, body: PauseBody, session: Session) -> dict:
    mission = await missions.get(session, settings.owner, mission_id)
    await missions.pause(session, mission, by=await actor_name(session, settings.owner), until=body.until,
                         why=body.why)
    await session.commit()
    return await _detail(mission_id)


@router.post("/missions/{mission_id}/resume")
async def mission_resume(mission_id: uuid.UUID, body: PauseBody, session: Session) -> dict:
    mission = await missions.get(session, settings.owner, mission_id)
    await missions.resume(session, mission, by=await actor_name(session, settings.owner), why=body.why)
    await session.commit()
    return await _detail(mission_id)


@router.patch("/missions/{mission_id}")
async def mission_change(mission_id: uuid.UUID, body: MissionChangeBody, session: Session) -> dict:
    """Change the schedule or the settings; the change is kept with who and why."""
    mission = await missions.get(session, settings.owner, mission_id)
    await missions.change(session, mission, by=await actor_name(session, settings.owner), schedule=body.schedule,
                          values=body.settings, why=body.why)
    await session.commit()
    return await _detail(mission_id)
