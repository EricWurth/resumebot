"""Roles of one posting are merged (the owner, 2026-12-03: yes to merging duplicates, "a dry-run count first", every
role kept with its reason; docs/PRD.md 32.6). The owner door's `followup.merge_duplicates` runs it.

A duplicate is a role in Followup needed that shares a posting with another: the same employer and the same posting
address or job id as the audit counts them (`followup_audit.duplicate_groups`, the address folded: tracking, a
trailing slash, `www.`). Nothing else makes two roles one: the same title in two places is two openings, on purpose.

**The kept role** of a group is the one with a text, else the starred one, else the oldest (their stage is the same:
every role of a group is in Followup needed). **The others are closed** as Gone Quiet with the reason Duplicate
("duplicate or already applied"), a line in their history that names the kept role by its id, and they stay on the
Pipeline with that reason. Their postings are not touched and nothing is deleted; the kept role keeps its own data.

**Never closed:** a role the owner has a hand in (starred, asked first, opened in Go or skipped there, with a note of
their own, moved by hand, asked a packet of, one with a packet, their own data, one a mail made). Such a role stays
beside the kept one.

One call closes at most `CAP` roles and says how many remain; a second call goes on and a third finds nothing to do.
A dry run (`dry_run: true`) writes nothing and returns the counts with up to `SHOWN` pairs (the kept role and the
role that would close, ids only). Services flush; the caller commits."""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.jobsearch import stages
from app.jobsearch.models import Opportunity
from app.jobsearch.pipeline import quiet
from app.jobsearch.postings import followup_audit, noise, text

EVENT = "followup_duplicate_closed"
SENTENCE = "Closed as a duplicate of another role for the same posting."
#: How many closures one call makes, and how many id pairs a dry run shows.
CAP = 500
SHOWN = 5


def _kept(group: list[Opportunity], texted: set[uuid.UUID]) -> Opportunity:
    """The role of a group that stays: text first, then starred, then the oldest (its id breaks a tie)."""
    return min(group, key=lambda r: (r.id not in texted, r.favorited_at is None, r.created_at, str(r.id)))


async def _held(session: AsyncSession, role: Opportunity) -> bool:
    """Whether the owner has a hand in the role: what noise closing never closes, a note of their own, a star."""
    return bool((role.notes or "").strip()) or role.favorited_at is not None or await noise._owner_holds(session, role)


async def run(session: AsyncSession, owner: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Close the duplicates (the module's top), or say what would close. A role the owner holds is left."""
    roles = list((await session.scalars(
        select(Opportunity).where(Opportunity.owner == owner, Opportunity.status == stages.FOLLOWUP_NEEDED)
        .order_by(Opportunity.created_at, Opportunity.id).options(defer(Opportunity.description)))).all())
    by_id = {r.id: r for r in roles}
    texted = set((await session.scalars(select(Opportunity.id).where(
        Opportunity.id.in_(by_id), text.role_has_text_sql()))).all())
    groups = followup_audit.duplicate_groups(roles)
    plan: list[tuple[Opportunity, Opportunity]] = []  # (kept, to close)
    held = 0
    for ids in groups:
        group = [by_id[i] for i in ids]
        keep = _kept(group, texted)
        for role in group:
            if role is keep:
                continue
            if await _held(session, role):
                held += 1
            else:
                plan.append((keep, role))
    today = plan[:CAP]
    result: dict[str, Any] = {"groups": len(groups), "followup_needed": len(roles), "held_by_owner": held}
    if dry_run:
        result.update(would_close=len(plan), remaining=0)
    else:
        result.update(closed=len(today), remaining=len(plan) - len(today))
    if dry_run:
        result["pairs"] = [{"kept": str(k.id), "duplicate": str(d.id)} for k, d in plan[:SHOWN]]
        result["more_than_one_call"] = len(plan) > CAP
        return result
    for keep, dup in today:
        await quiet.end_role(
            session, owner, dup, reason=stages.DUPLICATE, event=EVENT, sentence=SENTENCE, who=None,
            detail=f"Duplicate of role {keep.id}: the same posting address at the same employer. The app kept that "
                   f"role, which is further along or older, and closed this one; it is kept, with this reason "
                   f"(the owner, 2026-12-03; docs/PRD.md 32.6).")
    await session.flush()
    return result

