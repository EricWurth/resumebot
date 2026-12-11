"""The employers whose own board the night reads (docs/PRD.md path 28): the owner's watched employers (their site
switched on and read by the app), less those whose site has no skill that works because one broke
(`where.unreadable_employer_ids`) and those on a job system the owner switched off (`job_systems.switched_off_ids`).
It is the one definition: `actions.read_boards` reads these boards, and the employer screen
(`gating/employer_screen.py`) asks the same set which job-board postings need no page opened."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.models import Employer
from app.sites import job_systems, where
from app.sites.models import SEARCH, Site


async def employers(session: AsyncSession, owner: str) -> list[Employer]:
    """The employers whose own board the night reads, by name."""
    skipped = await where.unreadable_employer_ids(session, owner) | await job_systems.switched_off_ids(session, owner)
    return [e for e in await where.watched_employers(session, owner) if e.id not in skipped]


async def board_addresses(session: AsyncSession, owner: str, ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    """The address of each of these employers' board (the site the night reads), by employer id: one address each."""
    if not ids:
        return {}
    rows = (await session.execute(select(Site.employer_id, Site.url).where(
        Site.owner == owner, Site.on.is_(True), Site.list_name == SEARCH, Site.employer_id.in_(ids))
        .order_by(Site.created_at, Site.url))).all()
    out: dict[uuid.UUID, str] = {}
    for employer_id, url in rows:
        if employer_id is not None:
            out.setdefault(employer_id, url)
    return out
