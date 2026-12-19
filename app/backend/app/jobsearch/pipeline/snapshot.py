"""What the matcher said of a role at the moment the owner decided about it (the accuracy plan's 0B, 2026-12-12).

The owner's moves and opens are the only outcomes the matcher can be measured against, and the numbers it gave a role
change as the profile, the analyst's version and the clock do: afterwards nobody can say what it said then. So each move
the owner makes (`StageMove.snapshot`) and each time a role is opened (`RoleOpen`: Launch opened it, or its page was
opened) keeps the numbers as they stood, from the same functions the card and the order read (`scoring`, `deck`), never
recomputed another way. Read by no screen; written, never edited. A snapshot never stops a move or an open: one that
cannot be made is left out (None) and logged."""

import logging
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.jobsearch.fit import freshness, scoring
from app.jobsearch.models import MOVE_SNAPSHOTS, Opportunity, RoleOpen
from app.jobsearch.pipeline import deck
from app.jobsearch.profile import store as profile_store
from app.jobsearch.research import analysis
from app.timeutil import owner_today, utc_now

log = logging.getLogger(__name__)

#: How a role was opened (`RoleOpen.how`).
LAUNCH, PAGE = "launch", "page"


def _round(value: float | None) -> float | None:
    return None if value is None else round(float(value), 4)


def _shares(breakdown: dict | None) -> dict[str, Any]:
    """The graded row's shares and counts, as `scoring.match_share` reads them: d, q and p (None when the section has
    no classed item), the items classed in each, the duty prior, the match and the asks' share."""
    grade = scoring._grade_row(breakdown) if breakdown is not None else None
    if breakdown is None or grade is None:
        return {"d": None, "q": None, "p": None, "duties": 0, "quals": 0, "preferred": 0, "duty_prior": None,
                "match": None, "asks_share": None}
    dn, dmet, qn, qmet, p = scoring._shares(grade)
    liked = grade[scoring.CARD_PREFERRED] if scoring.CARD_PREFERRED in grade else grade.get("preferred")
    return {
        "d": _round(dmet / dn) if dn else None, "q": _round(qmet / qn) if qn else None, "p": _round(p),
        "duties": dn, "quals": qn,
        "preferred": sum(scoring._count(liked, k) for k in ("proven", "transferable", "unproven")),
        "duty_prior": _round(scoring._prior_of(grade)),
        "match": _round(scoring.match_share(grade)), "asks_share": _round(scoring.asks_share(breakdown, grade)),
    }


def _made_under(role: Opportunity) -> dict | None:
    stamp = role.analysis_made_under
    if not isinstance(stamp, dict):
        return None
    return {k: v for k, v in stamp.items() if isinstance(v, int | str | bool | None)}


async def of(session: AsyncSession, owner: str, role: Opportunity, *, on: date | None = None,
             now: datetime | None = None) -> dict:
    """The matcher's numbers for the role as they stand: the queue number (`scoring.queue_percent`, with `source`
    saying whether it is the read's score or Haiku's rank), the card's number (`deck.shown`, the first-hours bonus and
    the stale penalty in it), the shown fit percent, the Haiku rank, the shares d, q and p and their item counts, the
    asks' share, the first-hours bonus, the scoring arithmetic's version (`scoring.MATH`, and the one the stored score
    was made under) and the analysis's made-under stamp. Every number from the function the card reads it by."""
    profile = await profile_store.current(session, owner)
    span = scoring.bounds(profile)
    rules = deck.queue_rules_of(profile.settings)
    on, now = on or owner_today(), now or utc_now()
    ranked = await deck.ranked(session, owner, [role.id])
    rank = ranked.estimates.get(role.id)
    read = role.id in await analysis.reads_graded(session, [role.id])
    posted = (await freshness.posted_by_role(session, owner, [role])).get(role.id)
    number, source = deck.score(role, rank, span, read)
    breakdown = role.fit_breakdown if isinstance(role.fit_breakdown, dict) else None
    return {
        "status": role.status, "queue_number": number, "source": source,
        "card_number": deck.shown(role, rank, span, read, on, now, posted, rules),
        "first_hours_bonus": deck.first_hours_bonus(role, rank, span, read, on, now, posted, rules),
        "fit_percent": scoring.percent_of(role, span), "haiku_rank": rank,
        **_shares(breakdown),
        "math": scoring.MATH, "stored_math": breakdown.get("math") if breakdown else None,
        "stored_version": breakdown.get("version") if breakdown else None,
        "analysis_made_under": _made_under(role),
    }


async def safely(session: AsyncSession, owner: str, role: Opportunity) -> dict | None:
    """`of`, or None (logged) when the numbers cannot be read: keeping them never stops what the owner did."""
    try:
        return await of(session, owner, role)
    except Exception:  # a record of the matcher must not break a move or an open
        log.exception("snapshot of role %s left out", role.id)
        return None


async def for_move(session: AsyncSession, owner: str, role: Opportunity) -> None:
    """Take the snapshot of the role as it is, before its status is changed, for the move the owner is about to make:
    the before-flush hook (`models._record_stage_moves`) puts it on the move's row."""
    snap = await safely(session, owner, role)
    if snap is not None:
        session.sync_session.info.setdefault(MOVE_SNAPSHOTS, {})[role.id] = snap


def forget_move(session: AsyncSession, role_id: uuid.UUID) -> None:
    """Drop a snapshot no move used (the status did not change after all)."""
    session.sync_session.info.get(MOVE_SNAPSHOTS, {}).pop(role_id, None)


async def opened(session: AsyncSession, owner: str, role: Opportunity, how: str) -> RoleOpen:
    """Keep one open of a role, with its snapshot. Adds the row to the session; the caller commits."""
    row = RoleOpen(owner=owner, role_id=role.id, how=how, snapshot=await safely(session, owner, role))
    session.add(row)
    return row



async def record_page_open(owner: str, role_id: uuid.UUID) -> bool:
    """Keep the open of a role's page. The role and the matcher's numbers are read on a reader; the writer's turn is
    taken only to add the row and commit. False for no such role of the owner's."""
    async with db.read_session_factory()() as reader:
        role = await reader.get(Opportunity, role_id)
        if role is None or role.owner != owner:
            return False
        snap = await safely(reader, owner, role)
    async with db.session_factory()() as session:
        session.add(RoleOpen(owner=owner, role_id=role_id, how=PAGE, snapshot=snap))
        await session.commit()
        return True
