"""What the scout's runner says and asks, over HTTP (`app/scout/scout.mjs`): the work to start next, the instruction
files a session starts with, its heartbeat, a seat to take and its answer (`seats.py`), and what is behind it. The
runner's calls carry the agent token
(`Authorization`); `GET /agent/ready` is not here: it is the page's, in `routes/agent_ready.py`."""

import logging
from typing import Annotated

from fastapi import APIRouter, Header, Query

from app import db
from app.agents import roster
from app.db import LifelineSession, ReadSession, Session
from app.errors import DomainError, Unauthorized, Unprocessable
from app.harness import instructions as instruction_render
from app.jobsearch.browser import leases as browser_leases
from app.jobsearch.doors.scout import token_ok
from app.jobsearch.gaps import sample as gap_sample
from app.jobsearch.interviews import coach_checks
from app.jobsearch.profile import agent_models
from app.jobsearch.profile import store as profile_store
from app.jobsearch.research import rank, session_context
from app.jobsearch.work import availability, instruction_files, session_kinds, session_lifecycle
from app.jobsearch.work import heartbeat as night_hb
from app.jobsearch.writing import seats
from app.settings import settings

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/agent")


def _scout_only(authorization: str | None) -> None:
    if not token_ok(authorization):
        night_hb.door_refused("runner", "token")
        raise Unauthorized("no valid agent token")


@router.get("/work")
async def agent_work(
    session: Session, authorization: Annotated[str | None, Header()] = None,
    only: Annotated[str | None, Query(max_length=100)] = None,
    runner: Annotated[str | None, Query(max_length=40)] = None,
) -> dict:
    """What the runner should start next: a pasted posting to split, a search, a role to research, a packet, or nothing
    (docs/PRD.md 23.3), with the exact item claimed for it (`claim`, `item`: `session_kinds.hand_out`). It only reads
    what is waiting; the settling and the expiring are the app's own pass (`housekeeping.settle`). The pool is the one
    lane (`only=any`, or none): a runner named `session-<n>` (`runner`) past the owner's limit on active sessions is
    told nothing; research is told only when a role is waiting that no session has taken, and on a site no other session
    is on."""
    _scout_only(authorization)
    if only not in (None, "any"):
        raise Unprocessable(f"the pool is the only lane: only=any, not {only!r}")
    reply = await session_kinds.hand_out(session, settings.owner, runner)
    await session.commit()  # the claim of the item and the answer are one transaction
    return reply


@router.get("/session-settings")
async def agent_session_settings(session: ReadSession, authorization: Annotated[str | None, Header()] = None) -> dict:
    """What the sessions run on and how long they may run (Agent Settings, docs/PRD.md 16.6): the model and effort of
    each kind of session, the longest a session may run, its most steps and a browser session's own time limit. The
    runner asks at the start of every session."""
    _scout_only(authorization)
    return agent_models.for_runner((await profile_store.current(session, settings.owner)).settings)


def _fill(text: str, numbers: dict[str, object]) -> str:
    """`text` with the placeholders this door has a number for filled; any other is left as the file wrote it."""
    for name in instruction_render.placeholders(text) & set(numbers):
        text = text.replace("{{" + name + "}}", str(numbers[name]))
    return text


@router.get("/instructions")
async def agent_instructions(
    session: ReadSession, names: Annotated[str, Query(max_length=2000)],
    authorization: Annotated[str | None, Header()] = None,
) -> dict:
    """The instruction files a session starts with, by the names the runner asks for (comma-separated, with or without
    the `.instructions.md` suffix): each as the owner's newest saved version, else the shipped file (docs/PRD.md 16.1).
    A name that is no instruction file is left out; the runner then reads its own copy."""
    _scout_only(authorization)
    found: dict[str, dict] = {}
    cfg = (await profile_store.current(session, settings.owner)).settings
    fewest, most = await gap_sample.reads(session, settings.owner)
    numbers: dict[str, object] = {"gap_postings_most": most, "gap_postings_fewest": fewest,
                                  "coach_questions_per_theme": cfg.coach_questions_per_theme,
                                  **coach_checks.opener_numbers(cfg), **coach_checks.budget_numbers(cfg),
                                  "ranking_scale": rank.scale(cfg.ranking_bands)}
    for ref in (n.strip() for n in names.split(",")):
        try:
            now = await instruction_files.resolve(session, settings.owner, "instructions", ref)
        except DomainError:
            continue
        # the owner's numbers fill the placeholders the system prompt carries, as the tool replies fill theirs
        found[ref] = {"text": _fill(now.text, numbers), "version": now.version}
    return {"files": found}


@router.get("/context")
async def agent_context(
    session: ReadSession, kind: Annotated[str, Query(max_length=40)],
    authorization: Annotated[str | None, Header()] = None,
) -> dict:
    """The owner's stable material for a kind of session (`analysis`, `browser_reader`, `pathfinder`:
    `session_context.py`), as text for the end of the session's system prompt, with its digest. The runner names the
    digest in the session's MCP configuration; a tool leaves the material out of its replies only for a session that
    holds the app's current text. A kind with no such material answers an empty text."""
    _scout_only(authorization)
    if kind not in session_context.KINDS:
        return {"text": "", "digest": ""}
    text = await session_context.text(session, settings.owner, kind)
    return {"text": text, "digest": session_context.digest(text)}


@router.post("/heartbeat")
async def heartbeat(
    session: LifelineSession, body: dict, authorization: Annotated[str | None, Header()] = None,
) -> dict:
    """The scout's session says it started, is alive, or ended: the page can say it is working. The runner itself says
    `idle` every few minutes while it is up between sessions, so the app knows an agent is there to take work now
    (`GET /api/v1/agent/ready`). `stop` tells the runner to end the session it has (inside the blackout). On the
    lifeline pool (`db.LifelineSession`), so a check-in answers while the shared pool is busy."""
    _scout_only(authorization)
    if isinstance(body, dict) and body.get("state") == "ended":
        # The usage limit needs no write: held before any database call, so a word refused as busy still holds it.
        availability.hold_limit_in_memory(settings.owner, body)
    try:
        with db.turn_for("POST /api/v1/agent/heartbeat"):
            stop = await session_lifecycle.settle(session, settings.owner, body)
            await session.commit()
    except Exception as exc:
        # A check-in is best effort: the runner says it again within a minute, so a turn that did not come in time is
        # not an answer of 503 (161 of them on the night of 2026-11-25). Only `boot` and `ended` are refused, because
        # the runner sends them again on any answer but 200 (`announceStart`, `reportEnded`) and a lost start or end
        # (the session's cost, its claims, the usage limit) is not made up later (2026-12-01 review, pool-spend-02/06).
        if not db.is_busy(exc) or (body or {}).get("state") in ("boot", "ended"):
            night_hb.door_refused("runner", "busy" if db.is_busy(exc) else "bug")  # boot, ended: said again
            raise
        await session.rollback()
        night_hb.count("dispatch.heartbeat_busy")
        log.info("heartbeat %s: the write turn was busy, so this word was not kept", (body or {}).get("state"))
        return {"ok": True, "stop": False}
    return {"ok": True, "stop": stop}


@router.post("/browser/drain")
async def browser_drain(session: Session, body: dict, authorization: Annotated[str | None, Header()] = None) -> dict:
    """The lanes are stopping (a stop, a release): `{"on": true}` drains the browser workers (no item is handed out
    and no session starts) and gives back at once every item a worker holds, untried: a code worker's try in flight is
    cancelled (it closes its tab, and waits out no pace) and its item goes back to waiting with no try, attempt or
    refusal counted; a session's item goes back the same way and the session is ended by the lanes. `{"on": false}`
    ends the drain. Answers how many items workers still hold (none, unless a try would not let go), which the lanes
    wait on."""
    _scout_only(authorization)
    on = bool((body or {}).get("on"))
    availability.drain(settings.owner, on)
    if on:
        from app.jobsearch.browser import code as browser_code  # it reads the doors, which read this module

        await browser_code.hand_back_in_flight()
        await browser_leases.release_all_untried(session, settings.owner)
    held = await browser_leases.leased_count(session, settings.owner)
    await session.commit()
    return {"ok": True, "draining": availability.draining(settings.owner), "holding": held}


@router.get("/browser/drain")
async def browser_drain_state(session: ReadSession, authorization: Annotated[str | None, Header()] = None) -> dict:
    """How many items browser workers still hold, and whether a drain is on. Reads only: a lease that ran out is
    counted until the engine's minute tick gives it back (`browser_leases.held_count`)."""
    _scout_only(authorization)
    held = await browser_leases.held_count(session, settings.owner)
    return {"ok": True, "draining": availability.draining(settings.owner), "holding": held}


@router.post("/capabilities")
async def capabilities(session: Session, body: dict, authorization: Annotated[str | None, Header()] = None) -> dict:
    """The runner states once on start what is behind the scout (model, where it runs, its limits)."""
    _scout_only(authorization)
    await roster.declare(session, settings.owner, roster.SCOUT, body if isinstance(body, dict) else {})
    await session.commit()
    return {"ok": True}


@router.post("/seat/take")
async def seat_take(session: Session, body: dict, authorization: Annotated[str | None, Header()] = None) -> dict:
    """The next seat for a session of the writer's kind (`seats.take`): its run id, model, effort, system prompt and
    prompt, or `{"seat": null}` when none waits. The session's id (`session`) holds it until it answers."""
    _scout_only(authorization)
    reply = await seats.take(session, settings.owner, str((body or {}).get("session") or ""),
                             claim=str((body or {}).get("claim") or "") or None)
    await session_kinds.saw(session, settings.owner, session_kinds.SEAT, empty=reply["seat"] is None,
                           sid=str((body or {}).get("session") or "") or None)
    await session.commit()
    return reply


@router.post("/seat/{run_id}/answer")
async def seat_answer(run_id: str, session: Session, body: dict,
                      authorization: Annotated[str | None, Header()] = None) -> dict:
    """A seat's answer (`seats.answer`): the turn's reply text (`text`) or why it failed (`error`), with what it cost
    (`spend`). A usable reply completes the process's step; one that can't be used is a failed try."""
    _scout_only(authorization)
    reply = await seats.answer(session, settings.owner, run_id, body if isinstance(body, dict) else {})
    await session.commit()
    return reply
