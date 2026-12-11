"""The employers a waiting role depends on, and what may be done for them (PRD 32.3e, 2.37.0).

A waiting role is an unsourced role from the followed board that beats the read bar (`deck.own_site_candidates`); the
app looks for it on its employer's own site (`sourced`). When that employer's careers page names no job system the app
reads, the app learns the page the way it learns any site, and reads the skill on demand. Everything done for such an
employer is held to one list of things never done, kept here so the look, the project and the read agree:

- never an employer that is gated, or whose site is not the app's to read (the owner's own browser reads it, it is on
  the list of sites to avoid, or its read has not been tested);
- never a site the owner decided about: one the app switched off for a reason it kept (`off_by`), one that was on once
  (`turned_on_at`), or one whose employer's watch someone set (`watch_record`);
- never a host that is stopped now, a careers page that refused the plain read, a host the owner avoids, a board only
  its own browser reads (48.16), a host whose terms deny automated reading (55), or an address that is not public;
- never an address the app guessed: only `where.employer_address`, the careers page, else the job-system board.

It writes nothing and asks the database a few small questions for the employers it is given."""

import uuid
from collections import Counter
from collections.abc import Collection

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch import stages
from app.jobsearch.fetch import host_stops
from app.jobsearch.models import Employer, Opportunity
from app.jobsearch.states import FetchKind
from app.sites import avoid, registry, watch_record, where
from app.sites.models import BY_APP, SEARCH, Site, effective_read
from app.sites.skills import public_url


def allowed(employer: Employer, site: Site | None, avoided: Collection[str]) -> bool:
    """Whether anything may be done for this employer on its site: none of the things the module never does."""
    if site is None or employer.gated or site.employer_id != employer.id or site.list_name != SEARCH:
        return False
    if effective_read(site) != BY_APP or site.off_by is not None:
        return False
    if not site.on and (site.turned_on_at is not None or watch_record.set_by(employer) is not None):
        return False  # the owner decided about it (or someone did: the watch's record keeps the word)
    if employer.fetch_kind == FetchKind.REFUSED:
        return False
    address = where.employer_address(employer)
    if address is None or not public_url(site.url):
        return False
    reg = registry.current()
    for url in (address, site.url):
        host = avoid.host_of(url)
        if (not host or avoid.on_list([url], avoided) or reg.own_browser(url) or reg.verdict(host) == "forbids"
                or host_stops.stopped_reason(url) is not None):
            return False
    return True


async def sites_of(session: AsyncSession, owner: str, employer_ids: Collection[uuid.UUID], *,
                   off_only: bool = False) -> dict[uuid.UUID, Site]:
    """The site of each of these employers (id to its employer site) that anything may be done for (`allowed`); with
    `off_only`, only a site that is switched off (the one the owner has not asked to be watched)."""
    ids = list(employer_ids)
    if not ids:
        return {}
    avoided = await avoid.hosts(session, owner)
    employers = {e.id: e for e in (await session.scalars(select(Employer).where(
        Employer.owner == owner, Employer.id.in_(ids)))).all()}
    out: dict[uuid.UUID, Site] = {}
    for site in (await session.scalars(select(Site).where(
            Site.owner == owner, Site.employer_id.in_(ids), Site.kind == "employer", Site.list_name == SEARCH)
            .order_by(Site.created_at))).all():
        employer = employers.get(site.employer_id) if site.employer_id else None
        if (employer is not None and employer.id not in out and not (off_only and site.on)
                and allowed(employer, site, avoided)):
            out[employer.id] = site
    return out


async def without_system(session: AsyncSession, owner: str) -> set[uuid.UUID]:
    """The employers a waiting role depends on (`deck.own_site_challengers`) whose job system is not known, and for whom
    anything may be done (`sites_of`, a site that is off): the ones the night's careers-page reads are widened to, and
    whose site stays as the owner left it when a system is found for them (PRD 32.3e). Reads only; asks the ranking
    once."""
    from app.jobsearch.pipeline import deck  # the deck reads this module's neighbours; imported here, never at the top

    wanted = {role.employer_id for role, _number in await deck.own_site_challengers(session, owner) if role.employer_id}
    if not wanted:
        return set()
    unknown = set((await session.scalars(select(Employer.id).where(
        Employer.owner == owner, Employer.id.in_(wanted), Employer.ats.is_(None)))).all())
    return set(await sites_of(session, owner, unknown, off_only=True))


async def of_held_roles(session: AsyncSession, owner: str) -> dict[uuid.UUID, int]:
    """The employers of the roles in Followup needed that are still worth chasing (`chase.wanted`, the freshness margin
    the chase keeps) whose job system is not known and for whom anything may be done (`sites_of`, a site that is off),
    as `{employer id: how many such roles}`, the one with the most roles first (then by name). They are the employers
    the night's careers-page reads and looks are widened to, so the code-only title match can read more of the roles
    the app already holds (the owner, 2026-12-03: "yes"); the caps are the night's own (`CAREERS_PAGES_A_NIGHT`,
    `LOOKS_A_NIGHT`) and the never-list is `allowed`'s. Reads only."""
    from app.jobsearch.postings import chase  # it reads the postings, which read this module

    roles = await chase.wanted(session, owner, Opportunity.employer_id.is_not(None),
                               base=Opportunity.status == stages.FOLLOWUP_NEEDED)
    held = Counter(r.employer_id for r in roles)
    if not held:
        return {}
    unknown = {i: n for i, n in (await session.execute(select(Employer.id, func.count()).where(
        Employer.owner == owner, Employer.id.in_(list(held)), Employer.ats.is_(None)).group_by(Employer.id))).all()}
    allowed_sites = await sites_of(session, owner, unknown, off_only=True)
    names = dict((await session.execute(select(Employer.id, Employer.name).where(
        Employer.id.in_(list(allowed_sites))))).all())
    order = sorted(allowed_sites, key=lambda i: (-held[i], names.get(i) or "", str(i)))
    return {i: held[i] for i in order}


async def count_without_system(session: AsyncSession, owner: str) -> int:
    """How many employers of the roles in Followup needed still have no job system known, whatever may be done for them
    (the night's summary, its left section). Reads only."""
    return int(await session.scalar(select(func.count(func.distinct(Employer.id))).join(
        Opportunity, Opportunity.employer_id == Employer.id).where(
        Employer.owner == owner, Employer.ats.is_(None), Opportunity.owner == owner,
        Opportunity.status == stages.FOLLOWUP_NEEDED)) or 0)
