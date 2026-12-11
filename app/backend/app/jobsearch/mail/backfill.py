"""Mail already acted on that matched no role makes the role now (docs/PRD.md path 57.8). Until `create.py` a mail about
a role the app did not have ended `UNMATCHED` (or, for recruiter outreach, in one Inbox note) and nothing was made. This
goes once over those stored rows and gives each the same code a new mail gets (`act.make_from`, `create.make`): the same
kinds, the same start stage, no employer or no title makes nothing, and a role the owner already has (made by hand, in
any stage) is named by the row and not made again.

It reads only what the row kept (kind, employer and title said, sender): no model, no mailbox. The row's opening and
details were cleared when it was acted on, so an invitation's time is not there to add. A row that makes a role ends
`created`, one whose role the owner has ends `known`; either way a second run finds it done. Services flush; the caller
commits, and a run that is not a dry one ends its transaction between batches (`Ctx.say`)."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.mail import act as mail_act
from app.jobsearch.mail import create
from app.jobsearch.mail import kinds as mail_kinds
from app.jobsearch.models import MailMessage, Opportunity

BATCH = 25


async def candidates(session: AsyncSession, owner: str) -> list[uuid.UUID]:
    """The mail rows to go over, oldest first: acted on, of a kind that makes a role, and either unmatched or (outreach)
    ended with no role (an Activity line, or earlier an Inbox note)."""
    kinds = list(create.STARTS)
    return list((await session.scalars(select(MailMessage.id).where(
        MailMessage.owner == owner, MailMessage.state == "acted", MailMessage.kind.in_(kinds),
        MailMessage.employer_said.is_not(None), MailMessage.title_said.is_not(None),
        or_(MailMessage.outcome == mail_act.UNMATCHED,
            (MailMessage.outcome == mail_act.ASKED) & (MailMessage.kind == mail_kinds.OUTREACH)
            & MailMessage.role_id.is_(None))).order_by(MailMessage.day, MailMessage.read_at))).all())


async def one(session: AsyncSession, owner: str, row: MailMessage) -> str | None:
    """Go over one row: `created` (it made, or acted on, a role), `known` (the owner already had the role: the row names
    it), or None (it makes nothing: no employer or title). Sets the row's outcome and role."""
    company, title = await create.employer_of(session, owner, row), " ".join((row.title_said or "").split())
    if not company or not title or (row.kind or "") not in create.STARTS:
        return None
    known = await create.the_role(session, owner, company, title)
    if row.kind == mail_kinds.OUTREACH:
        if known is None and await create.make(session, owner, row) is not None:
            row.outcome = mail_act.CREATED
            return mail_act.CREATED
    else:
        outcome = await mail_act.make_from(session, owner, row)
        if outcome == mail_act.CREATED:
            row.outcome = outcome
            return outcome
    if known is None:
        return None
    row.role_id, row.outcome = known, mail_act.KNOWN
    return mail_act.KNOWN


async def run(session: AsyncSession, owner: str, *,
              between: Callable[[str], Awaitable[None]] | None = None) -> dict[str, list[dict[str, str]] | int]:
    """Go over every candidate row, a batch at a time (`between` is called after each, with how far it is: the runner's
    way of ending the transaction), and say what was made: each role's employer, title and start stage."""
    ids = await candidates(session, owner)
    made: list[dict[str, str]] = []
    known = 0
    for at in range(0, len(ids), BATCH):
        outcomes: list[str] = []
        rows = (await session.scalars(select(MailMessage).where(MailMessage.id.in_(ids[at:at + BATCH]))
                                      .order_by(MailMessage.day, MailMessage.read_at))).all()
        for row in rows:
            before = row.role_id
            result = await one(session, owner, row)
            if result is None:
                continue
            outcomes.append(result)
            await session.flush()
            if result == mail_act.KNOWN:
                known += 1
                continue
            role = await session.get(Opportunity, row.role_id) if row.role_id else None
            if role is not None and (before is None or before != role.id) and not any(
                    m["role"] == str(role.id) for m in made):
                made.append({"role": str(role.id), "employer": role.company, "title": role.title,
                             "start": role.status})
        await mail_act.settle(session, owner, outcomes)
        if between is not None:
            await between(f"went over {min(at + BATCH, len(ids)):,} of {len(ids):,} mails, made {len(made):,} roles")
    return {"created": made, "known": known, "looked_at": len(ids)}
