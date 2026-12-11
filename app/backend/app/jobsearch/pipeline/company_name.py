"""A role's company is never a website host (docs/PRD.md 32.3l, 2.58.1). A company that is only the host of the
posting's own link, or a web address, names a server or a job system, not an employer; where the role has an employer
its name is the company, stored when the role is made and shown on every row of a role that was stored with a host."""

import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.employers import core as employers
from app.jobsearch.models import Employer, Opportunity


def host_like(name: str | None, links: Iterable[str | None]) -> bool:
    """Whether a company is only a host of one of these links, or a web address (a scheme, or a path after a host)."""
    said = (name or "").strip().lower()
    if not said:
        return False
    if "://" in said or (" " not in said and "." in said.split("/")[0] and "/" in said):
        return True
    return employers.host_named(name, links)


def of_employer(company: str, employer: Employer | None, links: Iterable[str | None]) -> str:
    """The company to store or show: the employer's name when the company is a host and the role has an employer, else
    the company as it is."""
    if employer is not None and employer.name and host_like(company, links):
        return employer.name
    return company


async def shown_for(session: AsyncSession, rows: Iterable[Opportunity]) -> dict[uuid.UUID, str]:
    """The company to show for each of these roles whose stored company is a host and which has an employer: one read
    of the employers' names, and none when no role has a host as company."""
    hosts = {r.id: (r.employer_id, r) for r in rows if r.employer_id is not None
             and host_like(r.company, (r.url, r.apply_url, r.board_url))}
    if not hosts:
        return {}
    names = dict((await session.execute(select(Employer.id, Employer.name).where(
        Employer.id.in_({e for e, _ in hosts.values()})))).all())
    return {i: names[e] for i, (e, _) in hosts.items() if names.get(e)}
