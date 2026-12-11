"""A role with a title and a company but no link is looked up on the web for its employer's own site (docs/PRD.md 32.3;
the owner, 2026-12-03: "Log the employer. Log the role. Then try to find the employers site? most of the time its as
simple as 'company name + careers' on a search. Then we can look up the posting to validate it from the source.").

Which roles: Followup needed, no `url`, `apply_url` or `board_url`, a company that is a name (not `ADDED_LINK`) and an
employer record (`employers.link_roles`). For each employer with no careers site and no job-system board: one search of
the owner's own engine (`Settings.search_engine_url`, `fetch/engine_search.py`) for '<company> careers'; when that gives
no usable result, one for '<company> <title>' for each of its roles. The employer's own careers site is taken from the
results, never a job board, aggregator or recruiter, never a host the owner avoids, and only a result whose host or
title holds the company's name. Two different sites that fit equally are ambiguous: recorded, nothing learned. A site is
recorded only where the employer has none (`employers.learn_careers_url`: an owner's value is never touched), and the
app's existing reads do the rest (`lookup_own_boards` finds the posting with the role's title on its board). A
'<company> <title>' result that is one posting on the employer's own site or job system sources the role at once.

The outcome is kept on the employer (`sources['card_lookup']` = {at, outcome}) so an employer is searched at most once a
day. No engine set: no search is made, and the employer is handed to the scout's web search
(`employers.ask_scout_again`), once. A search with no answer ends the pass and writes nothing. The searches are made
with no transaction open; each employer's result is written in a short turn of its own that looks at the rows again,
before the next employer is searched, and the schedule's gate is asked again between two. A posting is taken as a
role's source only when its title is the role's job (`this_posting.same_job`)."""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.jobsearch import stages
from app.jobsearch.address import is_single_posting
from app.jobsearch.employers import core as employers
from app.jobsearch.employers import engine_pick
from app.jobsearch.employers import follow as employer_posting
from app.jobsearch.fetch import engine_search
from app.jobsearch.missions import busy
from app.jobsearch.models import ADDED_LINK, Employer, Opportunity, is_unnamed
from app.jobsearch.postings import sourced, this_posting
from app.jobsearch.profile import store as profile_store
from app.sites import avoid

log = logging.getLogger(__name__)

#: The key of `Employer.sources` that holds the outcome, and the outcomes.
MARK = "card_lookup"
FOUND, AMBIGUOUS, NONE, SCOUT = "found", "ambiguous", "none", "scout"
#: An employer is searched at most this often.
RETRY = timedelta(days=1)
HOW = "found by a web search for the company and title"
WRITES = 3


@dataclass
class _Employer:
    id: uuid.UUID
    name: str
    roles: list[tuple[uuid.UUID, str]] = field(default_factory=list)


@dataclass
class _Result:
    employer_id: uuid.UUID
    outcome: str
    careers: str | None = None
    postings: list[tuple[uuid.UUID, str]] = field(default_factory=list)


def _origin(link: str) -> str:
    parts = urlsplit(link)
    return f"{parts.scheme}://{parts.netloc}/"


def _own_posting(results: list[dict], employer: _Employer, hosts: frozenset[str], avoided: frozenset[str],
                 careers: str | None, title: str | None = None) -> str | None:
    """The first result that is one posting on the employer's own domain or job system, titled for the role's job (the
    result's title is the role's or the role's with a tag: `this_posting.same_job`), and passes the same check a link
    found for a role does (`employers.follow.check_employer_link`)."""
    for result, fit in engine_pick.candidates(results, employer.name, hosts, avoided):
        link = result["url"]
        if fit != "host" or not is_single_posting(link) or not this_posting.same_job(title, result.get("title")):
            continue
        known = Employer(name=employer.name)  # a stand-in that holds what is known: the name, and no site yet
        if employer_posting.check_employer_link(link, known, website=_origin(link), careers_url=careers,
                                                hosts=hosts) is None:
            return link
    return None


async def _plan(session: AsyncSession, owner: str) -> tuple[str, list[_Employer], frozenset[str], frozenset[str]]:
    """The engine's address (blank: none), and the employers to look up with their linkless roles, in a reader."""
    address = (await profile_store.current(session, owner)).settings.search_engine_url
    blank = func.trim(func.coalesce(Opportunity.url, "")) == ""
    roles = (await session.scalars(select(Opportunity).where(
        Opportunity.owner == owner, Opportunity.status == stages.FOLLOWUP_NEEDED, Opportunity.sourced_at.is_(None),
        Opportunity.company != ADDED_LINK, Opportunity.employer_id.is_not(None), blank,
        func.trim(func.coalesce(Opportunity.apply_url, "")) == "",
        func.trim(func.coalesce(Opportunity.board_url, "")) == "")
        .order_by(Opportunity.created_at, Opportunity.id))).all()
    by_employer: dict[uuid.UUID, list[Opportunity]] = {}
    for role in roles:
        if role.employer_id is not None and not is_unnamed(role):
            by_employer.setdefault(role.employer_id, []).append(role)
    planned = []
    for employer in (await session.scalars(select(Employer).where(
            Employer.owner == owner, Employer.id.in_(list(by_employer))))).all() if by_employer else []:
        if _settled(employer):
            continue
        planned.append(_Employer(employer.id, employer.name, [(r.id, r.title) for r in by_employer[employer.id]]))
    planned.sort(key=lambda e: e.name)
    hosts = await employer_posting.job_board_hosts(session, owner) if planned else frozenset()
    avoided = await avoid.hosts(session, owner) if planned else frozenset()
    return address, planned, hosts, avoided


def _settled(employer: Employer, now: datetime | None = None) -> bool:
    """Whether an employer is not for this lookup: it has a careers site or a board (or the owner set or cleared one),
    is gated, or was looked up within a day."""
    if (employer.careers_url or employer.ats or employer.board or employer.gated
            or "careers_url" in (employer.owner_fields or [])):
        return True
    at = ((employer.sources or {}).get(MARK) or {}).get("at")
    if not at:
        return False
    try:
        return (now or datetime.now(UTC)) - datetime.fromisoformat(at).replace(tzinfo=UTC) < RETRY
    except ValueError:
        return False


async def _search_one(address: str, employer: _Employer, hosts: frozenset[str], avoided: frozenset[str],
                      ) -> tuple[_Result | None, bool]:
    """The searches for one employer, with no transaction open: its result (None when there is nothing to keep) and
    whether the pass ends (a search that gives no answer ends it: nothing is concluded)."""
    first = await engine_search.search(address, f"{employer.name} careers")
    if first is None:
        return None, True
    careers, ambiguous = engine_pick.careers_of(first, employer.name, hosts, avoided)
    result = _Result(employer.id, AMBIGUOUS if ambiguous else FOUND if careers else NONE, careers)
    no_answer = False
    if not careers and not ambiguous:  # the first gave nothing usable: the company and each role's title
        for role_id, title in employer.roles:
            second = await engine_search.search(address, f"{employer.name} {title}")
            if second is None:
                no_answer = True
                break
            if (posting := _own_posting(second, employer, hosts, avoided, None, title)) is not None:
                result.postings.append((role_id, posting))
                result.outcome = FOUND
            if result.careers is None and not result.postings:
                careers, ambiguous = engine_pick.careers_of(second, employer.name, hosts, avoided)
                if ambiguous:
                    result.outcome = AMBIGUOUS
                    break
                if careers:
                    result.careers, result.outcome = careers, FOUND
    if no_answer:  # no answer is no conclusion: what was found stays, a 'none' is not kept for a day, the pass ends
        keep = result.careers or result.postings or result.outcome == AMBIGUOUS
        return (result if keep else None), True
    return result, False


async def _write(owner: str, results: list[_Result]) -> int:
    """Keep each result in a short turn that looks at the rows again. Returns the sites learned and roles sourced."""

    async def write() -> int:
        kept = 0
        async with db.session_factory()() as session:
            for result in results:
                employer = await session.scalar(select(Employer).where(Employer.id == result.employer_id)
                                                .execution_options(populate_existing=True))
                if employer is None:
                    continue
                if result.careers and employers.learn_careers_url(employer, result.careers,
                                                                  "found by a search of the web", by="app"):
                    kept += 1
                employer.sources = {**(employer.sources or {}),
                                    MARK: {"at": datetime.now(UTC).isoformat(), "outcome": result.outcome}}
                for role_id, link in result.postings:
                    role = await session.scalar(select(Opportunity).where(
                        Opportunity.id == role_id, Opportunity.status == stages.FOLLOWUP_NEEDED,
                        Opportunity.sourced_at.is_(None)).execution_options(populate_existing=True))
                    if role is not None and not (role.url or role.apply_url or role.board_url):
                        if (await sourced.accept_source(session, role, link, sourced.EMPLOYER, None, False, "code",
                                                        fetch=False, how=HOW)).startswith(("sourced", "no_text")):
                            kept += 1
            await session.commit()
        return kept

    return await busy.retrying("card lookup write", write, tries=WRITES)


async def _hand_to_the_scout(planned: list[_Employer]) -> None:
    """No engine set: the employers go to the scout's web search, once each (`employers.ask_scout_again`)."""

    async def write() -> None:
        async with db.session_factory()() as session:
            for item in planned:
                employer = await session.scalar(select(Employer).where(Employer.id == item.id)
                                                .execution_options(populate_existing=True))
                if employer is None or MARK in (employer.sources or {}):
                    continue
                employers.ask_scout_again(employer)
                employer.sources = {**(employer.sources or {}),
                                    MARK: {"at": datetime.now(UTC).isoformat(), "outcome": SCOUT}}
            await session.commit()

    await busy.retrying("card lookup scout", write, tries=WRITES)


async def lookup_cards(owner: str) -> int:
    """Look up the employers of the roles that have a title and a company but no link (above). Returns how many sites
    were learned and roles sourced."""
    async with db.read_session_factory()() as session:
        address, planned, hosts, avoided = await _plan(session, owner)
        await session.commit()
    if not planned:
        return 0
    if not address:
        await _hand_to_the_scout(planned)
        return 0
    kept = 0
    for position, employer in enumerate(planned):
        # One employer at a time: what it found is kept in a short turn of its own before the next is asked, and the
        # schedule's gate is asked again between two (the grid may have closed, or search activity been paused).
        if position and not await sourced.own_lookup_open(owner):
            break
        result, ends = await _search_one(address, employer, hosts, avoided)
        if result is not None:
            kept += await _write(owner, [result])
        if ends:
            break
    return kept
