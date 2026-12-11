"""The owner's two ad-hoc role actions (docs/spec/backlog/adhoc-role-actions.md; docs/PRD.md 24.10a and 24.10b).

`role.add` puts one role the owner names, with whatever he has for it (his pasted posting text included), into the
pipeline in one small write: it looks first on a reader (the role held already, by link, board link, then company and
title) and takes the writer's turn only to write. `role.vet` vets one role now and answers the verdict: the gates
again, the Haiku rank (First Impression) and, with `second`, the analyst's Second Impression, waiting for each.

Neither reads a page nor asks a model on its own account: `role.add` waits for the next ticked hour like anything the
owner adds (a link's page is read then); `role.vet` asks the app's own ranker and analyst and waits for their answers.
Services flush; the runner commits."""

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.errors import Unprocessable
from app.jobsearch import ats, off_turn, stages
from app.jobsearch.browser import link_held
from app.jobsearch.browser.link_text import read_link
from app.jobsearch.employers import core as employers
from app.jobsearch.employers import follow as employer_posting
from app.jobsearch.fit import scoring
from app.jobsearch.imports.tracker import slugify
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import (
    DESCRIPTION_OWNER_PASTE,
    ORIGIN_OWNER,
    ActionRun,
    JobPosting,
    Opportunity,
    RoleRank,
)
from app.jobsearch.owner_actions.reads import find_role
from app.jobsearch.owner_actions.registry import Args, Ctx, Outcome, register
from app.jobsearch.pipeline import board, favorites, lifecycle
from app.jobsearch.pipeline import page as roles
from app.jobsearch.postings import hold, role_postings, whole
from app.jobsearch.postings import sourced as sourcing
from app.jobsearch.postings import text as posting_text
from app.jobsearch.research import analysis, rank
from app.jobsearch.work import engine_calls
from app.jobsearch.work import hours as night
from app.timeutil import owner_today

#: How long `role.vet` sleeps between looks for an answer, and the most it waits for the rank and for the research.
POLL_S = 5.0
RANK_WAIT_S = 30 * 60.0
ANALYSIS_WAIT_S = 60 * 60.0

CAUSE_ADDED = "You added it by hand (Claude, on demand)"
CAUSE_VET = "Claude vetted it on demand"


class AddArgs(Args):
    title: str
    company: str
    place: str | None = None
    link: str | None = None
    board_link: str | None = None
    text: str | None = None
    pay: str | None = None
    note: str | None = None

    @field_validator("title", "company")
    @classmethod
    def _named(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("a role needs its title and its employer's name")
        return value


def _kept_text(text: str | None) -> str | None:
    """The pasted text when it is a whole posting (`whole.why_not`, `whole.too_long`), else None: a fragment is
    no text."""
    kept = (text or "").strip()
    return kept if kept and whole.why_not(kept) is None and whole.too_long(kept, "text") is None else None


def _address(link: str | None) -> str | None:
    """The cleaned address of a pasted link (`read_link`), or None; a link that is no public address is refused."""
    return read_link(link)[1] if link and link.strip() else None


async def _held(reader: AsyncSession, owner: str, args: AddArgs) -> uuid.UUID | None:
    """The role the owner already holds for this job: by link, then by board link, then by company and title."""
    boards = await employer_posting.job_board_hosts(reader, owner)
    for link in (args.link, args.board_link):
        if link and link.strip():
            key, address = read_link(link)
            found, _loose = await link_held.held(reader, owner, key, address, boards)
            if found is not None:
                return found
    return await reader.scalar(select(Opportunity.id).where(
        Opportunity.owner == owner, Opportunity.match_key == match_key(args.company, args.title)))


def _to_fill(role: Opportunity, args: AddArgs) -> dict[str, Any]:
    """What a role held has empty that this call can fill (nothing set is overwritten): field name to the value."""
    fills: dict[str, Any] = {}
    if args.link and not role.url and (address := _address(args.link)):
        fills["link"] = address
    if args.board_link and not role.board_url and (address := _address(args.board_link)):
        fills["board_link"] = address
    if args.place and args.place.strip() and not role.location:
        fills["place"] = args.place.strip()
    if not posting_text.has_text(role) and (kept := _kept_text(args.text)):
        fills["text"] = kept
    return fills


async def _posting_of(session: AsyncSession, role: Opportunity, now: datetime) -> JobPosting:
    """The role's posting in the log: the one it has, else one of the owner's own (`ats.OWNER`), made as the scout's
    reported role gets one (`role_postings.posting_of`)."""
    held = await role_postings.of_role(session, role)
    if held:
        return held[0]
    values = {"id": role.id, "owner": role.owner, "company": role.company, "title": role.title,
              "match_key": role.match_key, "location": role.location, "move_type": role.move_type, "comp": role.comp,
              "posted": role.posted, "found": role.found, "url": role.url, "apply_url": role.apply_url}
    posting = role_postings.posting_of(values, ats.OWNER, now)
    session.add(posting)
    await session.flush()
    return posting


async def _put_text(session: AsyncSession, role: Opportunity, text: str, now: datetime) -> None:
    """The owner's pasted text is the role's: held by its posting (the raw row and the cleansed copy the rank reads) and
    labelled as his paste on the role."""
    posting = await _posting_of(session, role, now)
    await hold.hold(session, posting, hold.plain("owner:paste"), put=hold.Put(text, now), now=now)
    role.description, role.description_at, role.description_from = text, now, DESCRIPTION_OWNER_PASTE
    await session.flush()


async def _regate(session: AsyncSession, owner: str, role: Opportunity, *, cause: str) -> str | None:
    """The gates again for this one role (`regate.one_role`, as the engine's ask `role.regate` runs them)."""
    from app.jobsearch.gating import regate  # engine-side: loaded when called, never by the page's import

    return await regate.one_role(session, owner, role, cause=cause)


async def _answer(session: AsyncSession, owner: str, role_id: uuid.UUID, **more: Any) -> dict[str, Any]:
    """Where the role stands and each gate's result, from what the session sees."""
    shown = await roles.detail(session, owner, role_id)
    role = await session.get(Opportunity, role_id)
    assert role is not None
    stopped = ({"gate": role.screened_out_by, "step": role.screened_out_step, "why": role.screened_out_reason}
               if role.status == stages.GATED_OUT else None)
    return {"role": str(role_id), "stage": stages.LABELS.get(role.status, role.status), "stopped": stopped,
            "gates": [{"id": g["id"], "says": g["says"], "result": g["result"], "fact": g["fact"]}
                      for g in shown["gates"]], "sourced": role.sourced_at is not None,
            "has_text": posting_text.has_text(role), **more}


@register("role.add", "Add one role you name, with whatever you have: title and company (required), place, the "
          "employer's own posting link, the job board link, the posting's own text (pasted: the body of the posting, "
          "not the board's page), pay and a note. A role you already hold (by link, board link, or company and title) "
          "has only its empty fields filled (link, board link, place, text), and one in Gated out is brought back. A "
          "new one is yours: with text it goes the normal way (Cleansed Data, the gates, the Haiku rank); with an "
          "employer link and no text it waits for its page to be read in the next ticked hour; with neither it waits "
          "in Followup needed. The code gates run at once. Nothing is read from the network and no model is asked.",
          AddArgs, writes=True)
async def add_role(ctx: Ctx, args: AddArgs) -> Outcome:
    owner = ctx.owner
    async with off_turn.reading(ctx.session) as reader:
        held_id = await _held(reader, owner, args)
        held = await reader.get(Opportunity, held_id) if held_id is not None else None
        fills = _to_fill(held, args) if held is not None else {}
        if held is not None and not fills and held.status != stages.GATED_OUT:
            # nothing to write: answered from the reader, with no writer's turn
            return _held_outcome(await _answer(reader, owner, held.id, new=False, filled=[]), args, held.id, [])
    if ctx.dry_run:
        return _dry(args, held, fills)
    if held is not None:
        return await _fill(ctx.session, owner, args, held.id, fills)
    return await _make(ctx.session, owner, args)


def _held_outcome(answer: dict, args: AddArgs, role_id: uuid.UUID, filled: list[str]) -> Outcome:
    said = f"found {args.title} at {args.company} already in {answer['stage']}"
    if filled:
        said += f" and filled its {', '.join(filled)}"
    return Outcome(answer, did=said, would=said, link=("opportunity", role_id))


def _dry(args: AddArgs, held: Opportunity | None, fills: dict[str, Any]) -> Outcome:
    if held is not None:
        stage = stages.LABELS.get(held.status, held.status)
        said = f"find {args.title} at {args.company} already in {stage}"
        if fills:
            said += f" and fill its {', '.join(fills)}"
        if held.status == stages.GATED_OUT:
            said += ", and bring it back from Gated out"
        return Outcome({"role": str(held.id), "new": False, "would_fill": sorted(fills)}, would=said,
                       link=("opportunity", held.id))
    if _kept_text(args.text):
        lands = "go the normal way (its text is kept as your paste)"
    elif args.link and args.link.strip():
        lands = "wait for its page to be read in the next ticked hour"
    else:
        lands = "wait in Followup needed"
    return Outcome({"role": None, "new": True}, would=f"add {args.title} at {args.company}: it would {lands}")


async def _fill(session: AsyncSession, owner: str, args: AddArgs, role_id: uuid.UUID,
                fills: dict[str, Any]) -> Outcome:
    role = await session.get(Opportunity, role_id, populate_existing=True)
    assert role is not None
    now = datetime.now(UTC)
    filled: list[str] = []
    if role.status == stages.GATED_OUT:
        await board.move(session, owner, role.id, stages.FIRST_IMPRESSION)
        filled.append("stage (brought back from Gated out)")
    if "link" in fills:
        role.url = fills["link"]
        filled.append("link")
        if role.sourced_at is None and role.status in sourcing.IN_PLAY:
            await sourcing.source_given(session, role, fills["link"])
    if "board_link" in fills:
        role.board_url = fills["board_link"]
        filled.append("board_link")
    if "place" in fills:
        role.location = fills["place"]
        filled.append("place")
    if "text" in fills:
        await _put_text(session, role, fills["text"], now)
        filled.append("text")
    await session.flush()
    await _regate(session, owner, role, cause=CAUSE_ADDED)
    names = [f for f in filled if not f.startswith("stage")]
    return _held_outcome(await _answer(session, owner, role.id, new=False, filled=names), args, role.id, filled)


async def _make(session: AsyncSession, owner: str, args: AddArgs) -> Outcome:
    now = datetime.now(UTC)
    address, board_address, text = _address(args.link), _address(args.board_link), _kept_text(args.text)
    employer = (await employers.find_many(session, owner, [args.company]))[args.company]
    if employer is None and (key := employers.key_of(args.company)) and key != employers.PLACEHOLDER_KEY:
        employer = await employers.make(session, owner, args.company)
    pay = " ".join((args.pay or "").split()) or None
    role = Opportunity(
        id=uuid.uuid4(), owner=owner, slug=slugify(args.company, args.title), company=args.company,
        title=args.title[:500], status=stages.LANDING_ZONE, found=owner_today(now), url=address,
        board_url=board_address, location=(args.place or "").strip() or None, comp=pay,
        comp_source="posting" if pay else None, notes=(args.note or "").strip() or None,
        match_key=match_key(args.company, args.title), origin=ORIGIN_OWNER, ats=ats.OWNER,
        employer_id=employer.id if employer else None, fit_breakdown={}, gate_answers=[])
    session.add(role)
    await session.flush()
    await _posting_of(session, role, now)
    if text:
        await _put_text(session, role, text, now)
    sourced = bool(address) and await sourcing.source_given(session, role, address or "")
    if not text and not sourced:  # no text of the posting and no employer link to read it from (docs/PRD.md 32.6a)
        role.status = stages.FOLLOWUP_NEEDED
    await session.flush()
    await _regate(session, owner, role, cause=CAUSE_ADDED)
    answer = await _answer(session, owner, role.id, new=True, filled=[])
    return Outcome(answer, did=f"added {args.title} at {args.company}: it is in {answer['stage']}",
                   would="", link=("opportunity", role.id))


# --- role.vet ---------------------------------------------------------------------------------------------------------


class VetArgs(Args):
    role: str
    depth: Literal["first", "second"] = "first"


async def _vet_conflict(session: AsyncSession, owner: str, args: VetArgs) -> str | None:
    """One vet per role at a time: a running one names the role it holds."""
    running = (await session.scalars(select(ActionRun).where(
        ActionRun.owner == owner, ActionRun.action == "role.vet", ActionRun.dry_run.is_(False),
        ActionRun.state == "running"))).all()
    for row in running:
        if (row.arguments or {}).get("role") == args.role:
            return f"role.vet is running already for that role (job {row.id})"
    return None


async def _wait_for[T](what: Callable[[AsyncSession], Awaitable[T | None]], limit: float) -> T | None:
    """Look on a reader every `POLL_S` until `what` answers something, or `limit` seconds are out (None)."""
    until = time.monotonic() + limit
    while True:
        async with db.read_session_factory()() as reader:
            found = await what(reader)
        if found is not None or time.monotonic() >= until:
            return found
        await asyncio.sleep(POLL_S)


async def _latest_rank(reader: AsyncSession, owner: str, role_id: uuid.UUID) -> dict[str, Any] | None:
    row = await reader.scalar(select(RoleRank).where(RoleRank.owner == owner, RoleRank.role_id == role_id)
                              .order_by(RoleRank.created_at.desc()).limit(1))
    return None if row is None else {"fit": row.fit, "why": [x for x in row.why.splitlines() if x.strip()]}


@register("role.vet", "Vet one role now and answer the verdict. role is a role id, a posting link or a job id; depth "
          "is first (the default: the gates again, then the Haiku rank) or second (adds the analyst's Second "
          "Impression). Refused for a role with no posting text (add it with role.add and text) and in Claude's peak "
          "hours when you avoid them. A gate that stops the role moves it to Gated out and the answer names it.",
          VetArgs, writes=True, long=True, refuses="the same role is being vetted already", conflict=_vet_conflict)
async def vet_role(ctx: Ctx, args: VetArgs) -> Outcome:
    owner = ctx.owner
    async with off_turn.reading(ctx.session) as reader:
        await night.refuse_in_blackout(reader, owner)
        found = await find_role(reader, owner, args.role)
        role_id = found.id
        name = f"{found.title} at {found.company}"
        has_text = await reader.scalar(select(Opportunity.id).where(
            Opportunity.id == role_id, posting_text.role_holds_posting_text_sql()))
    if has_text is None:
        raise Unprocessable(f"{name} holds no text of its posting, and a role gets no number without it: add the "
                            "posting's own text with role.add (text) first")
    if ctx.dry_run:
        said = f"vet {name}: gates again, then the Haiku rank" + (", then the analyst's research"
                                                                   if args.depth == "second" else "")
        return Outcome({"role": str(role_id), "depth": args.depth}, would=said, link=("opportunity", role_id))
    session = ctx.session
    role = await session.get(Opportunity, role_id, populate_existing=True)
    assert role is not None
    await lifecycle.cleanse_missing(session, owner, [role_id])
    await _regate(session, owner, role, cause=CAUSE_VET)
    await session.commit()
    result: dict[str, Any] = {"depth": args.depth, "rank": None, "analysis": None}
    role = await session.get(Opportunity, role_id, populate_existing=True)
    assert role is not None
    if role.status != stages.GATED_OUT:
        await _rank(ctx, role, result)
        if args.depth == "second":
            await _research(ctx, role_id, result)
    answer = await _answer(session, owner, role_id, **result)
    return Outcome(answer, did=f"vetted {name}: {answer['stage']}", link=("opportunity", role_id))


async def _rank(ctx: Ctx, role: Opportunity, result: dict[str, Any]) -> None:
    """First Impression for this one role, outside the batch of 25: asked first in the line, then waited for."""
    session, owner = ctx.session, ctx.owner
    if await favorites.needs_rank(session, owner, role):
        asked = await rank.ask_first(session, owner, role)
        await session.commit()
        if asked:
            await engine_calls.dispatch_now()
    result["rank"] = await _wait_for(lambda r: _latest_rank(r, owner, role.id), RANK_WAIT_S)
    if result["rank"] is None:
        result["rank_note"] = "no rank yet: it is still waiting for a session, or the role has no copy to rank"


async def _research(ctx: Ctx, role_id: uuid.UUID, result: dict[str, Any]) -> None:
    """Second Impression: the role first in the analyst's line, as `role.research` puts it, then waited for."""
    session, owner = ctx.session, ctx.owner
    asked = await analysis.ask(session, owner, role_id)
    await session.commit()
    if not asked["already"]:
        await engine_calls.knock(str(role_id), reason=engine_calls.ANALYSIS_ASKED)
    await engine_calls.dispatch_now()

    async def done(reader: AsyncSession) -> Opportunity | None:
        role = await reader.get(Opportunity, role_id, populate_existing=True)
        return role if role is not None and role.analysis_state in (analysis.DONE, analysis.FAILED, analysis.NO_TEXT) \
            else None

    finished = await _wait_for(done, ANALYSIS_WAIT_S)
    if finished is None:
        result["analysis"] = {"state": "waiting", "note": "the analyst has not finished; ask role.state later"}
        return
    result["analysis"] = {"state": finished.analysis_state,
                          "fit": None if scoring.has_no_percent(finished) else scoring.own_fit(finished),
                          "score": finished.fit, "evidence": finished.fit_evidence}
