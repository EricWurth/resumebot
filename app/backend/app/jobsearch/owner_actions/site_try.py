"""The owner's way to try one site's read now, and to pick the sites a systematic try covers (docs/PRD.md path 50.5,
`sites.try_read` and `sites.sample`).

`sites.try_read` reads ONE site through the reader the night uses for it, at most its first page, in the engine program
with the app's own fetcher (`polite.make()`: robots.txt, the host's pace, the stops and refusal rules), and stores what
it finds as any read stores it. The reader is told as the night's plan tells it (`postings/site_reads.py`):
its employer's job system's built-in adapter, else the recipe in force (`request`, `list_page`, `embedded`, `html`,
`page`, `adapter`). A `page` recipe is read in a tab of the page browser, Camoufox; the others read by request and use
none. A host that is stopped or resting, a switched-off site, a job system the owner switched off, a gated employer
and an added site's quiet hours are refused in words, and nothing is read. "First page" is held by the fetcher: once
the first page request has answered, the read's deadline is past, so a reader that loops over pages stops there and
keeps what it has.

`sites.sample` reads only what the app holds: one site for each group of reader kind, job system and browser, the one
that found the most postings, leaving out the stopped or resting hosts, the sites to avoid, the switched-off sites and
the sites that no reader of the app reads. No site is named here."""

import time
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db, egress
from app.errors import Unprocessable
from app.jobsearch.browser import reader as br
from app.jobsearch.fetch import bot_checks, groups, host_stops, polite
from app.jobsearch.missions import core as missions
from app.jobsearch.models import Employer, JobPosting
from app.jobsearch.owner_actions.registry import Args, Ctx, NoArgs, Outcome, register
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import site_reads
from app.jobsearch.profile import store as profile_store
from app.jobsearch.states import FetchKind
from app.jobsearch.work import functions
from app.sites import added, avoid, job_systems
from app.sites.models import SEARCH, Site, SiteRecipe, SiteSkill

JOB_SYSTEM = "job_system"
NO_READER = "none"
CAMOUFOX, NO_BROWSER = "camoufox", "none"


@dataclass
class Plan:
    """How one site is read, and why not when it is not."""

    site: Site
    employer: Employer | None
    skill: SiteSkill | SiteRecipe | None
    reader: str  # JOB_SYSTEM, a recipe kind, or NO_READER
    system: str | None
    browser: str
    refusal: str | None = None

    @property
    def host(self) -> str:
        return br.host_of(self.site.url)

    @property
    def group(self) -> tuple[str, str | None, str]:
        return (self.reader, self.system, self.browser)

    @property
    def name(self) -> str:
        return self.employer.name if self.employer is not None else (
            (self.site.label or "").strip() or self.host or self.site.url)


def _browser_of(site: Site, reader: str) -> str:
    if reader != "page":
        return NO_BROWSER
    return CAMOUFOX


async def plans(session: AsyncSession, owner: str, sites: list[Site]) -> list[Plan]:
    """Each site's plan, the reader told as `site_reads.plan` tells it, with no write (that one retires skills)."""
    if not sites:
        return []
    ids = [s.id for s in sites]
    live = {r.site_id: r for r in (await session.scalars(select(SiteRecipe).where(
        SiteRecipe.owner == owner, SiteRecipe.site_id.in_(ids), SiteRecipe.retired_at.is_(None),
        SiteRecipe.state == "live").order_by(SiteRecipe.version))).all()}
    current: dict[uuid.UUID, SiteSkill] = {}
    for skill in (await session.scalars(select(SiteSkill).where(
            SiteSkill.site_id.in_(ids), SiteSkill.retired_at.is_(None)).order_by(SiteSkill.version))).all():
        current[skill.site_id] = skill
    employer_ids = [s.employer_id for s in sites if s.employer_id is not None]
    employers = {e.id: e for e in (await session.scalars(select(Employer).where(
        Employer.owner == owner, Employer.id.in_(employer_ids)))).all()} if employer_ids else {}
    off_systems = await job_systems.switched_off_ids(session, owner)
    out: list[Plan] = []
    for site in sites:
        skill = live.get(site.id) or current.get(site.id)
        employer = employers.get(site.employer_id) if site.employer_id is not None else None
        kind = site_reads.kind_of(skill)
        system = employer.ats if employer is not None else None
        refusal = None
        if employer is not None and kind not in site_reads.LEARNED and postings.due([employer]):
            reader = JOB_SYSTEM
        elif kind in (site_reads.LEARNED if employer is not None else site_reads.RUNNABLE):
            reader = str(kind)
        else:
            reader = NO_READER
            refusal = "no reader of the app reads this site (it has no job system the app reads and no recipe in force)"
        if refusal is None and not site.on:
            refusal = "the site is switched off"
        if refusal is None and employer is not None and (employer.gated or employer.id in off_systems):
            refusal = "its employer is gated" if employer.gated else "its job system is switched off"
        if refusal is None and added.avoids_now(avoid.host_of(site.url)):
            refusal = "an added site's own terms ask not to be read at this hour"
        out.append(Plan(site, employer, skill, reader, system, _browser_of(site, reader), refusal))
    return out


async def _stopped(session: AsyncSession, owner: str, plan: Plan) -> str | None:
    host = plan.host
    if not host:
        return None
    why = await host_stops.refresh(session, owner, host)
    return f"{host} is stopped or resting: {why}" if why else None


def _first_page_only(fetch: Any) -> None:
    """After the first page request has answered, the fetcher's deadline is past: a reader that loops over pages stops
    there (`polite.timeup`). The robots.txt read is not a page request."""
    fetch.first_page_only = True  # a page recipe's walk (`page_run.run`) reads its first page and no other
    real = getattr(fetch, "request", None)
    if real is None:
        return

    async def one_page(method: str, url: str, **kwargs: Any):
        reply = await real(method, url, **kwargs)
        fetch.deadline = time.monotonic() - 1.0
        return reply

    fetch.request = one_page


# --- sites.try_read -------------------------------------------------------------------------------------------------


class TryArgs(Args):
    site: str


@register("sites.try_read", "Read ONE site now through the reader the night uses for it (its job system's adapter, or "
          "its recipe: request, list_page, embedded, html, page, adapter; a page recipe in "
          "Camoufox), at most its first page, with the app's fetcher, pace, stops and robots rules; the postings found "
          "are stored as any read stores them. site is its id, address or host. A stopped or resting host, a "
          "switched-off site and a site no reader reads are refused in words. Answers the site, reader, job system, "
          "browser, status, postings seen and new, whether a bot check was seen, any refusal and the seconds.",
          TryArgs, writes=True, long=True, one_at_a_time=True, limit=300.0, refuses="another sites.try_read is running")
@functions.tagged(functions.LEARNING_SITES, explicit=True)
async def try_read(ctx: Ctx, args: TryArgs) -> Outcome:
    from app.jobsearch.browser.recipes import record as recipe_record  # an engine module: not loaded by the page

    s, owner = ctx.session, ctx.owner
    site = await recipe_record.find_site(s, owner, args.site)
    if site is None:
        raise Unprocessable(f"no site to search matches {args.site!r}: send its id, address or host")
    plan = (await plans(s, owner, [site]))[0]
    told = {"site": str(site.id), "address": site.url, "name": plan.name, "reader": plan.reader,
            "job_system": plan.system, "browser": plan.browser}
    refusal = plan.refusal or await _stopped(s, owner, plan)
    if ctx.dry_run:
        if refusal:
            return Outcome({**told, "status": "refused", "refusal": refusal, "would_read": False},
                           would=f"refuse to read {plan.name}: {refusal}")
        return Outcome({**told, "status": "would_read", "would_read": True},
                       would=f"read {plan.name} through {plan.reader}"
                             + (f" in {plan.browser}" if plan.browser != NO_BROWSER else "") + ", its first page")
    nothing = {"seen": 0, "new": 0, "bot_check": False, "seconds": 0.0}
    if refusal:
        return Outcome({**told, **nothing, "status": "refused", "refusal": refusal},
                       did=f"read nothing of {plan.name}: {refusal}")

    # Reads leave from the country the owner chose or not at all (docs/PRD.md 28.14).
    await missions.verify_egress(s, owner)
    held = egress.blocked((await profile_store.current(s, owner)).settings)
    if held is not None:
        return Outcome({**told, **nothing, "status": "refused", "refusal": held},
                       did=f"read nothing of {plan.name}: {held}")
    await ctx.say(f"reading {plan.name} ({plan.host or site.url}) through {plan.reader}"
                  + (f" in {plan.browser}" if plan.browser != NO_BROWSER else ""))
    await db.release_if_free(s)
    fetch = polite.make()
    _first_page_only(fetch)
    began = time.monotonic()
    try:
        with groups.one_off():  # a try is no part of a night: no start offset, the pace between requests stays
            if plan.reader == JOB_SYSTEM:
                assert plan.employer is not None
                got = await postings.refresh(s, owner, fetch, only=[plan.employer])
            else:
                assert plan.skill is not None
                got = await site_reads.refresh(s, owner, fetch,
                                               [site_reads.SiteRead(site, plan.skill, plan.employer)])
    finally:
        await fetch.close()
    seconds = round(time.monotonic() - began, 1)
    fault = (got.get("faults") or [None])[0]
    why = fault.get("why") if fault else None
    if why is None and got.get("rests"):  # a rest (a soft limit, PRD 28.5a) left it unread: said, never a refusal
        why = got["rests"][0]
    if why is None and (got.get("reasons") or []):  # a live recipe's bad night: judged, not a fault (`site_reads`)
        why = got["reasons"][0].get("why")
    # A refusal the reader swallowed (a 403 on a page it went on without, a fault it did not report) still stopped the
    # host in the fetcher: the stop is what says the read met one, so it is looked at with or without a fault.
    stop = await host_stops.refresh(s, owner, plan.host)
    refused = (None if host_stops.is_rest(stop) else f"{plan.host} is now stopped or resting: {stop}") if (
        stop is not None) else (why if fault and fault.get("kind") == FetchKind.REFUSED else None)
    status = ("refused" if refused else "failed" if got.get("failed") else "not_read" if got.get("unread")
              else "read")
    result = {**told, "status": status, "seen": got.get("seen", 0), "new": got.get("new", 0),
              "bot_check": bot_checks.looks_like(why) or bot_checks.looks_like(stop), "refusal": refused,
              "seconds": seconds, "first_page_only": True, **({"fault": why} if why else {})}
    return Outcome(result, did=f"tried a read of {plan.name} ({plan.reader}): {status}, {result['seen']} postings "
                               f"seen, {result['new']} new" + (f"; refused: {refused}" if refused else ""))


# --- sites.sample ---------------------------------------------------------------------------------------------------


@register("sites.sample", "For a systematic try of the sites: one site for each group of reader kind, job system and "
          "browser, the one that found the most postings, leaving out stopped or resting hosts, sites to avoid, "
          "switched-off sites and sites no reader reads. Answers each with the group it stands for, and counts what "
          "was left out. Reads only what the app holds; try each with sites.try_read.", NoArgs)
async def sample_sites(ctx: Ctx, args: NoArgs) -> Outcome:
    s, owner = ctx.session, ctx.owner
    avoided = await avoid.hosts(s, owner)
    sites = list((await s.scalars(select(Site).where(
        Site.owner == owner, Site.list_name == SEARCH).order_by(Site.created_at, Site.url))).all())
    found = {row[0]: row[1] for row in (await s.execute(
        select(JobPosting.employer_id, func.count()).where(JobPosting.owner == owner)
        .group_by(JobPosting.employer_id))).all()}
    left_out: dict[str, int] = {}
    best: dict[tuple, tuple[int, Plan]] = {}
    for plan in await plans(s, owner, sites):
        why = None
        if not plan.site.on:
            why = "switched off"
        elif plan.reader == NO_READER:
            why = "no reader"
        elif any(avoid.covers(a, plan.host) for a in avoided):
            why = "a site to avoid"
        elif plan.refusal:
            why = "refused (gated, system off or quiet hours)"
        elif await _stopped(s, owner, plan):
            why = "stopped or resting"
        if why is not None:
            left_out[why] = left_out.get(why, 0) + 1
            continue
        count = found.get(plan.employer.id if plan.employer is not None else plan.site.id, 0)
        if plan.group not in best or count > best[plan.group][0]:
            best[plan.group] = (count, plan)
    chosen = [{"site": str(p.site.id), "address": p.site.url, "name": p.name, "postings": n,
               "group": {"reader": p.reader, "job_system": p.system, "browser": p.browser}}
              for n, p in sorted(best.values(), key=lambda b: (b[1].reader, b[1].system or "", b[1].browser))]
    return Outcome({"sites": chosen, "groups": len(chosen), "left_out": left_out})
