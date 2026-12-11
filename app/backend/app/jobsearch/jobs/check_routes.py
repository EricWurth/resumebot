"""Check my roles and Fits none of my roles, over HTTP (docs/PRD.md 31.2 and 31.3), under What to look for:

- `POST /profile/check` asks for a dry run of the title check (`jobs/check.py`) over the roles the owner pursued, a
  sample of the postings the title check stopped, or one pasted posting; `GET /profile/check/{id}` says
  how it is going and, when done, what it found. A small Claude session judges, woken by the request
  (`wake.CHECK_ASKED`); whether an agent can take it now is `GET /agent/ready`.
- `GET /profile/fits-none` counts and lists the roles the owner pursued that fit none of their target roles and the
  postings found this week that fit none (`fits_none.py`, counted from the database); a role or posting's title can
  be gated (`POST /profile/fits-none/{id}/gate`: Title words of Hard pass), and a draft target role can be made from
  one (not saved).
"""

from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from app import db
from app.db import ReadSession, Session
from app.errors import NotFound
from app.jobsearch.actors import BY_OWNER
from app.jobsearch.jobs import check as role_check
from app.jobsearch.jobs import fits_none
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import engine_calls
from app.settings import settings

router = APIRouter(prefix="/api/v1/profile")

#: How long the page waits for the engine's answer to the check a gate asks for (as a save of Hard pass does).
ASK_WAIT_S = 20.0


class CheckBody(BaseModel):
    #: pursued | gated | posting
    scope: str = Field(max_length=10)
    #: The pasted posting (scope posting).
    text: str | None = None
    #: How many stopped postings to sample (scope gated), within the bounds.
    sample: int | None = Field(default=None, ge=1, le=role_check.MAX_SAMPLE * 10)


@router.post("/check")
async def check_start(body: CheckBody, session: Session):
    """Ask for a check of the owner's role tabs. The runner is woken for it. 409 with `why` when no agent can take it
    now; 422 in words when it cannot be asked for (no role yet, nothing to check, a posting too short)."""
    try:
        job, new = await role_check.start(session, settings.owner, body.scope, body.text, body.sample)
    except role_check.CheckError:  # a NotReady is answered 409 with `why`, any other 422
        await session.commit()  # the jobs that took too long were failed on the way
        raise
    await session.commit()
    if new or job.state == role_check.WAITING:
        await engine_calls.knock(str(job.id), reason=engine_calls.CHECK_ASKED)
    return {"id": str(job.id)}


@router.get("/check/{job_id}")
async def check_read(job_id: str, session: ReadSession) -> dict:
    """Where a check is: waiting for an agent, working (with how far along), done (with its result) or failed (with
    why). A result is kept for a day."""
    told = await role_check.told(session, settings.owner, job_id)  # on a reader: a late job is told failed
    if told is None:
        raise NotFound("That check is gone. Ask for it again.")
    return told


@router.get("/fits-none")
async def fits_none_read(
    session: ReadSession,
    limit: Annotated[int, Query(ge=1, le=fits_none.MOST_PER_PAGE)] = fits_none.PAGE,
    pursued_offset: Annotated[int, Query(ge=0)] = 0,
    this_week_offset: Annotated[int, Query(ge=0)] = 0,
) -> dict:
    """What the role tabs miss: `{pursued: {count, items}, this_week: {count, items}}`. The roles the owner pursued with
    no target role, and the postings found in the last 7 days that fit none, each with a page of items (`limit` of them
    from its offset), newest first: `{id, kind, title, company, stage, stage_label, found_at}`."""
    return await fits_none.view(session, settings.owner, pursued_offset, this_week_offset, limit)


@router.post("/fits-none/{subject_id}/gate")
async def fits_none_gate(subject_id: str, session: Session, reader: ReadSession) -> dict:
    """Gate this role: the row's title, as one whole phrase, is added to the owner's Title words line of Hard pass (made
    when there is none) and saved as a new Hard pass version whose reason names the title; a title already in the line
    adds nothing. The engine then checks the gates again (`profile.after_save`, as any save of Hard pass; for a title
    already there, the one role, `role.regate`), so an open role the line now stops moves to Gated out with it as its
    reason, and an ended role stays ended. The row leaves the list either way (`fits_none.leave_list`). Answers `{id,
    kind, title, added, gated}`, the new counts and, when the engine answered in time, `said`: its line about the check.
    `gated` is false when the Title words line is switched off: the phrase is added all the same, nothing is gated."""
    plan = await fits_none.gate_plan(reader, settings.owner, subject_id)
    said: list[str] = []
    version = None
    if plan["data"] is not None:
        await profile_store.refuse_what_a_save_refuses(reader, settings.owner, "gates", plan["data"])
        version = await profile_store.save(
            session, settings.owner, "gates", plan["data"], by=BY_OWNER,
            why=f"Gate this role: {plan['title']}", said=said, defer_works_out=True)
    await fits_none.leave_list(session, settings.owner, subject_id)
    if version is not None:
        answer = await engine_calls.ask(
            session, settings.owner, "profile.after_save",
            {"kind": "gates", "version": version, "how": "was saved"}, ASK_WAIT_S)
    elif plan["role_id"] is not None:
        answer = await engine_calls.ask(
            session, settings.owner, "role.regate", {"role_id": str(plan["role_id"])}, ASK_WAIT_S)
    else:
        await session.commit()
        answer = None
    line = answer.get("said") if isinstance(answer, dict) else None
    if line:
        said.insert(0, line)
    await session.commit()  # asking commits when the engine is another program; in one process it ran here
    async with db.read_session_factory()() as after:  # the plan's reader began before the commit: it would count old
        counts = await fits_none.counts(after, settings.owner)
    return {"id": plan["id"], "kind": plan["kind"], "title": plan["title"], "added": version is not None,
            "gated": not plan["line_off"], **({"said": " ".join(said)} if said else {}), **counts}


@router.post("/roles/from-role/{subject_id}")
async def role_from_role(subject_id: str, session: ReadSession) -> dict:
    """A target role drafted from a role (or a posting): name, an example title, a description from its text. Nothing is
    saved: the page adds it as a new tab, and it is kept when the owner saves the page."""
    return await fits_none.draft(session, settings.owner, subject_id)
