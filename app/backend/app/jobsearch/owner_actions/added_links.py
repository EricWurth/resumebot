"""The owner's action for a bare Added link (docs/PRD.md path 50, and 24.10 for the closing).

`link.close` closes a posting the owner added by its link that nothing has named and no role holds, so it leaves Added
links. `POST /roles/{id}/move` takes a role, and such a posting has none. It closes and never deletes: the row stays,
with `closed_at` set as a read that finds the page gone sets it (`browser/handback.py`), and the reason is in the
Activity line the action's run writes (the posting has no place of its own for one). Nothing is read from the network
and no model is asked. Services flush; the runner commits."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import Unprocessable
from app.jobsearch import off_turn
from app.jobsearch.models import JobPosting
from app.jobsearch.owner_actions.reads import _link_forms
from app.jobsearch.owner_actions.registry import Args, Ctx, Outcome, register
from app.jobsearch.pipeline import from_posting


class CloseArgs(Args):
    posting: str
    note: str = ""


async def _named(session: AsyncSession, owner: str, ref: str) -> list[JobPosting]:
    """The owner's postings that `ref` names: a posting id, or a link as given or in the forms the app may hold it."""
    ref = (ref or "").strip()
    if not ref:
        raise Unprocessable("name the posting: its id or its link")
    try:
        found = await session.get(JobPosting, uuid.UUID(ref))
        return [found] if found is not None and found.owner == owner else []
    except ValueError:
        pass
    forms = _link_forms(ref)
    return list((await session.scalars(select(JobPosting).where(
        JobPosting.owner == owner, or_(JobPosting.url.in_(forms), JobPosting.apply_url.in_(forms)))
        .order_by(JobPosting.first_seen))).all())


def _refusal(posting: JobPosting) -> str:
    """Why this posting is not a bare Added link, in words."""
    if posting.opportunity_id is not None:
        return "it has a role: move the role instead (its stage's move)"
    if posting.closed_at is not None:
        return "it is closed already"
    return "it is not in Added links"


async def _waiting(session: AsyncSession, owner: str, ref: str) -> tuple[JobPosting, str]:
    """The one posting of Added links `ref` names, with its name for Activity; anything else is refused with why."""
    found = await _named(session, owner, ref)
    if not found:
        raise Unprocessable("no posting of yours matches that id or link")
    ids = set((await session.scalars(select(JobPosting.id).where(
        JobPosting.id.in_([p.id for p in found]), *from_posting.waiting_added_where(owner)))).all())
    waiting = [p for p in found if p.id in ids]
    if not waiting:
        raise Unprocessable(f"not closed: {_refusal(found[0])}")
    posting = waiting[0]
    return posting, (posting.url or posting.title or str(posting.id)).removeprefix("https://")


@register("link.close", "Close one link in Added links that no role holds (nothing has named it): posting is its id or "
          "its link, note says why. It is closed, not deleted: the row is kept and leaves Added links. A posting that "
          "has a role (use that role's move), is closed already or is not in Added links is refused. The reason is "
          "kept in Activity. Nothing is read from the network.", CloseArgs, writes=True)
async def close_link(ctx: Ctx, args: CloseArgs) -> Outcome:
    async with off_turn.reading(ctx.session) as reader:
        posting, name = await _waiting(reader, ctx.owner, args.posting)
        posting_id = posting.id
    note = args.note.strip()
    why = f": {note}" if note else ""
    if ctx.dry_run:
        return Outcome({"posting": str(posting_id), "closed": False}, would=f"close the added link {name}{why}")
    row = await ctx.session.get(JobPosting, posting_id, populate_existing=True)
    assert row is not None
    if row.closed_at is None and row.opportunity_id is None:
        row.closed_at = datetime.now(UTC)
        await ctx.session.flush()
    return Outcome({"posting": str(posting_id), "closed": True, "note": note or None},
                   did=f"closed the added link {name}{why}")
