"""Figure `site_learning` (docs/PRD.md path 50.5, G3; the owner, 2026-12-03): what learning sites cost and came to in
the day. Door only: no screen shows it.

`door` = {projects: {started, ended, succeeded, given_up}, rounds, usd_per_project, days_to_readable, relearns,
waiting}. Started and ended are the site projects created and finished in the window (`Project.created_at`,
`finished_at`). A project succeeded when the review accepted it (the `project_finished` line the loop writes, which no
stop writes); one that rested (`oversight.RESTED_REASON`, tried fresh on a later day) is ended and neither learned nor
given up; every other ended project is given up (stopped, unreadable, handed to the owner's browser). Rounds are the
check reports written in the window. `usd_per_project` is what the day's `site` and `site_review` sessions cost
(`AgentSpend`) shared by the projects that ended. `days_to_readable` is the median, over the sites whose first skill was
made in the window, of the days from the site's add to that skill. A relearn is a project that ended in the window on a
site an earlier project had already learned. `waiting` is the searched sites that are on and have no project ended
yet, as they are now: it is given for a day still going (`waiting_as_of` is the moment) and is None for a day that is
over (the owner, 2026-12-08).
None when no project started or ended and no round or dollar was recorded: never an invented zero."""

from datetime import datetime
from statistics import median

from sqlalchemy import func, select

from app.jobsearch.figures import Figure, register
from app.jobsearch.models import AgentSpend
from app.models.work import TrailEvent
from app.sites import oversight
from app.sites.models import SEARCH, Project, ReviewReport, Site, SiteSkill
from app.sites.records import PROJECT_LINK
from app.timeutil import utc_now

#: The kinds of Claude session that learn a site and review the learning (`cost_report.KINDS`).
SPEND_KINDS = ("site", "site_review")
ACCEPTED_EVENT = "project_finished"


async def accepted_ids(session, owner: str, start: datetime, end: datetime) -> set:
    """The projects whose review accepted them in [start, end)."""
    return set((await session.execute(select(TrailEvent.link_id).where(
        TrailEvent.owner == owner, TrailEvent.event == ACCEPTED_EVENT, TrailEvent.link_kind == PROJECT_LINK,
        TrailEvent.at >= start, TrailEvent.at < end))).scalars().all())


async def learned(session, owner: str, start: datetime, end: datetime) -> int:
    """How many site projects ended accepted in [start, end): the unit of a site's cost (`cost_report.UNIT_NAMES`)."""
    return len(await accepted_ids(session, owner, start, end))


async def _days_to_readable(session, owner: str, start: datetime, end: datetime) -> float | None:
    first = (await session.execute(select(SiteSkill.site_id, func.min(SiteSkill.created_at)).where(
        SiteSkill.owner == owner).group_by(SiteSkill.site_id))).all()
    made = {site_id: at for site_id, at in first if start <= at < end}
    if not made:
        return None
    added = dict((await session.execute(select(Site.id, Site.created_at).where(Site.id.in_(list(made))))).all())
    days = [(at - added[site_id]).total_seconds() / 86400 for site_id, at in made.items() if site_id in added]
    return round(median(days), 1) if days else None


async def _relearns(session, owner: str, ended: list) -> int:
    sites = {site_id for _, site_id, _ in ended if site_id is not None}
    if not sites:
        return 0
    learned_at: dict = {}
    for site_id, at in (await session.execute(
            select(Project.site_id, TrailEvent.at).join(TrailEvent, TrailEvent.link_id == Project.id).where(
                Project.owner == owner, Project.site_id.in_(sites), TrailEvent.event == ACCEPTED_EVENT,
                TrailEvent.link_kind == PROJECT_LINK))).all():
        learned_at.setdefault(site_id, []).append(at)
    return sum(1 for _, site_id, began in ended if any(at < began for at in learned_at.get(site_id, ())))


@register("site_learning")
async def section(session, owner: str, day, start: datetime, end: datetime) -> Figure | None:
    started = int(await session.scalar(select(func.count()).select_from(Project).where(
        Project.owner == owner, Project.created_at >= start, Project.created_at < end)) or 0)
    ended = (await session.execute(select(Project.id, Project.site_id, Project.created_at, Project.finish_summary)
                                   .where(Project.owner == owner, Project.finished_at >= start,
                                          Project.finished_at < end))).all()
    rounds = int(await session.scalar(select(func.count()).select_from(ReviewReport).where(
        ReviewReport.owner == owner, ReviewReport.created_at >= start, ReviewReport.created_at < end)) or 0)
    spent = float(await session.scalar(select(func.coalesce(func.sum(AgentSpend.cost_usd), 0.0)).where(
        AgentSpend.owner == owner, AgentSpend.kind.in_(SPEND_KINDS), AgentSpend.at >= start,
        AgentSpend.at < end)) or 0.0)
    days = await _days_to_readable(session, owner, start, end)
    if not (started or ended or rounds or spent or days is not None):
        return None
    ids = {i for i, _, _, _ in ended}
    won = ids & await accepted_ids(session, owner, start, end)
    rested = {i for i, _, _, why in ended if why == oversight.RESTED_REASON} - won
    now = utc_now()
    never = None if end <= now else int(await session.scalar(select(func.count()).select_from(Site).where(
        Site.owner == owner, Site.on.is_(True), Site.list_name == SEARCH,
        ~select(Project.id).where(Project.site_id == Site.id, Project.finished_at.is_not(None)).exists())) or 0)
    return Figure(door={
        "projects": {"started": started, "ended": len(ids), "succeeded": len(won),
                     "given_up": len(ids - won - rested)},
        "rounds": rounds,
        "usd_per_project": round(spent / len(ids), 2) if ids else None,
        "days_to_readable": days,
        "relearns": await _relearns(session, owner, [(i, s, b) for i, s, b, _ in ended]),
        "waiting": never,
        "waiting_as_of": None if never is None else now.isoformat(),
    })
