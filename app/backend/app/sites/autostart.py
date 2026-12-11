"""The facts the round's gateway reads about a plan's site (docs/PRD.md 29.3), read with no model.

The deciding is the process file's: one gateway over the
published facts `start.unreadable` and `start.needs_browser` (`playbooks/sites/project.round.bpmn`, PR-7N). This module
only reads the facts the gateway needs and the words that say why:

- a site plan only reads public pages, so it starts without asking: the owner is never asked about a plan;
- a plan that says its site cannot be read starts nothing (the owner decided not to spend cycles on something that will
  fail). The scout says so in an item's data. `asks_not_to_be_read`: the site refuses to be read by anyone, so it is
  switched off and the owner told (`unreadable_clause`, the round's step PR-7U). `needs_browser`: the server cannot
  read it but the browser has not been tried (a page that only loads in one, a sign-in), so the site is set to be read
  in the owner's browser and that path decides (`needs_browser`, step PR-7B); only if the browser fails is it switched
  off (`where.turn_off_unreadable`);
- a project that has used the owner's `learn_rounds` is given up the same way as a site that asks not to be read: the
  only going-in-circles rule is the app's, never a question to the owner.

There are no other safeguards (kinds within a daily limit, a destructive kind, standing rules,
wheel-spinning): a site loop has one kind of work, reading, and no standing rules.

Also here (a second, separate meaning of "autostart", docs/PRD.md 29.1): `ensure_projects` gives a site the owner
switched on a project of its own, so the round that learns to read it starts without anyone asking. The night's Scout
mission calls it (`jobsearch/missions/kinds/scout.py`, `start_sites`, at most `Settings.site_projects_per_night` new
projects a night, 5 by default and -1 for none): a switch never starts one.
Nor does a skill that breaks (29.4): the night's read retires it (`where.retire_broken`) and the next mission starts
the project.
"""

from datetime import UTC, datetime
from urllib.parse import urlparse

from sqlalchemy import Select, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.fetch import host_stops
from app.jobsearch.models import Employer
from app.sites import records
from app.sites.models import (
    BY_APP,
    DEFAULT_ROUND_BUDGET,  # noqa: F401  (read from here by `resolution._out_of_rounds` and the tests)
    SEARCH,
    Plan,
    PlanItem,
    PlanItemAction,
    PlanStatus,
    Project,
    Site,
    SiteRecipe,
    SiteRecording,
    SiteSkill,
    read_is,
)

#: A plan version that ran (or is running): the rounds a project has used.
RAN = (PlanStatus.approved, PlanStatus.superseded)
#: What a project started for a switched-on site is for (the owner's words are the site's own, never a person's).
OUTCOME = "This site's job listings can be read every night"
#: What a project started for a waiting role's employer is for (PRD 32.3e, 2.37.0). It is also the project's mark: a
#: project with this outcome keeps the skill it learns and switches nothing on (`skills.keep_skill`), so the owner's
#: watch is as he set it. No column carries it: the outcome is the project's own text.
WAITING_OUTCOME = "This careers page's job listings can be read when a role waits for them"
#: The most rounds the app lets one site project run before it gives the site up is the owner's, Where to look
#: (`Settings.learn_rounds`). Within it the app carries on by itself (the owner is never asked "keep going?"); past it
#: the site is switched off with a plain reason on Where to look (`TOO_MANY_CLAUSE`), and tried again like any site
#: that cannot be read.
TOO_MANY_CLAUSE = "it took too many tries to learn how to read it"
#: The item data the scout sets when a site needs the owner (Plan item `data` keys).
BROWSER_KEY = "needs_browser"
NOT_READ_KEY = "asks_not_to_be_read"


async def rounds_before(session: AsyncSession, project: Project, plan: Plan) -> int:
    """How many plan versions ran before this one. A round whose checks failed only because the site did not answer
    (`plan_check.site_was_down`: a timeout, a closed connection, a 5xx) is no round of the owner's: it did not fail on
    its own work, and the project rests to the next night (PRD 29.2). A round that failed on its own work counts."""
    from app.sites import (
        oversight,  # oversight reads this module's RAN
        plan_check,  # plan_check reads the records, which read this module's models
    )

    earlier = (await session.scalars(
        select(Plan.id).where(Plan.project_id == project.id, Plan.version < plan.version, Plan.status.in_(RAN))
    )).all()
    own = sum([1 for plan_id in earlier if not await plan_check.site_was_down(session, project.id, plan_id)])
    # The rounds of the site's earlier projects that rested count too (`oversight.carried_rounds`): a site that never
    # becomes readable is given up after the owner's `learn_rounds`, not rested and started fresh for ever.
    return own + await oversight.carried_rounds(session, project)


async def over_cap(session: AsyncSession, project: Project, plan: Plan) -> bool:
    """Whether this plan would be a round past the owner's `learn_rounds`."""
    from app.jobsearch.profile import store as profile_store  # the profile reads the whole job-search side

    rounds = (await profile_store.current(session, project.owner)).settings.learn_rounds
    return await rounds_before(session, project, plan) + 1 > rounds


async def do_items(session: AsyncSession, plan: Plan) -> list[PlanItem]:
    return list((await session.scalars(
        select(PlanItem).where(PlanItem.plan_id == plan.id, PlanItem.action == PlanItemAction.do)
        .order_by(PlanItem.position)
    )).all())


#: Why the site is handed to the browser (`needs_browser`) and why it is switched off (`unreadable_clause`): one plain
#: clause each, the one the owner reads.
BROWSER_CLAUSE = "its listings only load in a browser"
NOT_READ_CLAUSE = "it asks not to be read"


async def _flagged(session: AsyncSession, plan: Plan, key: str) -> bool:
    return any((i.data or {}).get(key) for i in await do_items(session, plan))


async def unreadable_clause(session: AsyncSession, plan: Plan) -> str | None:
    """Why the plan's site cannot be read by anyone, as one plain clause: a `do` item of the plan says it asks not to
    be read (`asks_not_to_be_read`: its robots rules or its terms refuse), or the project has used the owner's
    `learn_rounds` on it already (`TOO_MANY_CLAUSE`). None for any other plan. The round's gateway reads it as the fact
    `start.unreadable` (PR-7N)."""
    if await _flagged(session, plan, NOT_READ_KEY):
        return NOT_READ_CLAUSE
    project = await session.get(Project, plan.project_id)
    return TOO_MANY_CLAUSE if project is not None and await over_cap(session, project, plan) else None


async def needs_browser(session: AsyncSession, plan: Plan) -> bool:
    """Whether the plan says the server cannot read the site but the browser might (`needs_browser`: its listings only
    load in a browser, or it asks for a sign-in), and nothing says the site refuses to be read at all. The round's
    gateway reads it as the fact `start.needs_browser` (PR-7N)."""
    return await _flagged(session, plan, BROWSER_KEY) and await unreadable_clause(session, plan) is None


def title_for(site: Site) -> str:
    """The title of a project started for a site: its address without the scheme ("Read careers.example.test")."""
    parts = urlparse(site.url if "//" in site.url else f"//{site.url}")
    return f"Read {(parts.netloc or site.url).strip().rstrip('/')}"[:255]


NEW, SWITCHED, BROKE, RESTED = "new", "switched", "broke", "rested"


async def _why_project(
    session: AsyncSession, site: Site, *, by_switch: bool = False, settings=None, now: datetime | None = None,
) -> tuple[str, SiteSkill | None] | None:
    """Why a switched-on site wants a project started now, or None when it does not: it has none that is not
    finished and no skill that works, and then one of

    - `BROKE`: its skill broke (was retired with nothing to replace it) after its last project finished, or it never had
      a project (docs/PRD.md 29.4: a read that returned nothing where it had roles, or a changed shape, starts the
      next cycle). The broken version comes with it;
    - `NEW`: it never had a project;
    - `RESTED`: the last project rested after a stronger agent's review (`oversight`) and the first ticked hour of the
      scout's grid on a later calendar day than it ended on has come (`settings`, `now`): until then the site gets
      nothing;
    - `SWITCHED`, only with `by_switch` (the night's mission, 29.1): the last project ended with no skill and the owner
      has switched the site on again since (`turned_on_at`).

    A project the owner stopped, or that finished without making a skill, is not started again by itself: that is the
    owner's to start (a switch off and on, tonight)."""
    from app.sites import oversight, skills  # skills imports the job-search adapters

    open_project = await session.scalar(
        select(Project.id).where(Project.owner == site.owner, Project.site_id == site.id, Project.finished_at.is_(None))
        .limit(1)
    )
    if open_project is not None or await skills.current_skill(session, site.id) is not None:
        return None
    # A live recorded recipe is THE reader of the site (`SiteRecipe`): nothing is left for a project to learn.
    if await session.scalar(select(SiteRecipe.id).where(
            SiteRecipe.site_id == site.id, SiteRecipe.retired_at.is_(None), SiteRecipe.state == "live").limit(1),
    ) is not None:
        return None
    # A recording requested for the site (`site.learn`) is the site's night: a project is not started beside it.
    if await session.scalar(select(SiteRecording.id).where(
            SiteRecording.owner == site.owner, SiteRecording.site_id == site.id, SiteRecording.state == "requested",
    ).limit(1)) is not None:
        return None
    last = await session.scalar(
        select(Project).where(Project.owner == site.owner, Project.site_id == site.id)
        .order_by(Project.created_at.desc()).limit(1)
    )
    broke = await skills.broken(session, site.id, last.finished_at if last is not None else None)
    if broke is not None:
        return BROKE, broke
    if last is None:
        return NEW, None
    if last.finish_summary == oversight.RESTED_REASON and last.finished_at is not None:
        from app.jobsearch.profile import store as profile_store  # the profile reads the whole job-search side
        from app.jobsearch.work import hours

        settings = settings or (await profile_store.current(session, site.owner)).settings
        due = hours.later_day_tick(settings, "scout_boards", last.finished_at)
        return (RESTED, None) if (now or datetime.now(UTC)) >= due else None
    if by_switch and site.turned_on_at is not None and last.finished_at is not None \
            and site.turned_on_at > last.finished_at:
        return SWITCHED, None
    return None


async def _broke_words(session: AsyncSession, site: Site, skill: SiteSkill) -> str:
    """What the new project's first plan is told of the skill that broke: its version and kind, and, for an employer's
    site, what the last read said (kept on the employer)."""
    from app.jobsearch.models import Employer  # the job-search tables

    employer = await session.get(Employer, site.employer_id) if site.employer_id else None
    kind = (skill.recipe or {}).get("kind", "recipe")
    said = f" The last read said: {employer.fetch_note}." if employer is not None and employer.fetch_note else ""
    return f"This site's skill (version {skill.version}, a {kind}) stopped working and was retired.{said}"[:1000]


async def _rested_words(session: AsyncSession, site: Site) -> str | None:
    """What the fresh project after a rest is told: what the rested project's review said (`oversight`)."""
    from app.sites import oversight

    last = await session.scalar(
        select(Project).where(Project.owner == site.owner, Project.site_id == site.id)
        .order_by(Project.created_at.desc()).limit(1))
    return await oversight.fresh_start_words(session, last) if last is not None else None


def start_queue(owner: str) -> Select:
    """The sites the night's Scout mission may start a project for, in the order it takes them: the ones switched on
    longest ago first (`ensure_projects`, and the status that says whose turn it is, `where_view._status`)."""
    return (select(Site).outerjoin(Employer, Site.employer_id == Employer.id)
            .where(Site.owner == owner, Site.on.is_(True), Site.list_name == SEARCH, read_is(BY_APP),
                   or_(Site.employer_id.is_(None), Employer.gated.is_(False)))  # a blocked employer is not read
            .order_by(Site.turned_on_at.asc().nulls_last(), Site.created_at))


async def waiting_queue(session: AsyncSession, owner: str) -> list[Site]:
    """The sites of the employers a waiting role depends on that want a project now, in the order they are taken: the
    employer's best waiting role's number first (PRD 32.3e). An employer is one when a role beats the read bar
    (`deck.own_site_challengers`), its site may be learned (`waiting.sites_of`: off, the app's to read, undecided, no
    address guessed, none of the things never done), its careers page was read and looked at and names no job system
    (`resolve.page_settled`, `awaiting_look`: cheap first, the night's step 1 comes before a session is spent), and the
    site has no skill, no project that is not finished and no project that ever ran (a project that ended is never
    started again: the site is
    left alone). Reads only."""
    from app.jobsearch.employers import resolve, waiting  # the job-search side; imported here, never at the top
    from app.jobsearch.pipeline import deck

    best: dict = {}
    for role, number in await deck.own_site_challengers(session, owner):
        if role.employer_id is not None and number > best.get(role.employer_id, float("-inf")):
            best[role.employer_id] = number
    sites = await waiting.sites_of(session, owner, best, off_only=True)
    queue = []
    for employer_id, site in sorted(sites.items(), key=lambda pair: -best[pair[0]]):
        employer = await session.get(Employer, employer_id)
        if employer is None or employer.ats is not None:
            continue  # a job system is known: its reader is the site's skill, nothing is to be learned
        if not resolve.page_settled(employer) or resolve.awaiting_look(employer):
            continue  # cheap first: the page was not read, or not looked at, for a job system yet (the night's step 1)
        why = await _why_project(session, site)
        if why is not None and why[0] == NEW:
            queue.append(site)
    return queue


async def ensure_projects(
    session: AsyncSession, owner: str, *, limit: int | None = None, by_switch: bool = False,
    scheduled: bool = False, now: datetime | None = None, waiting: bool = False,
) -> list[Project]:
    """Start a project for each site the owner switched on that wants one (`_why_project`), and return the projects
    made. Each is the owner's own (`created_by="you"`: the switch was theirs): a title from the site, the outcome "This
    site's job listings can be read every night" and the default round budget, with its round open and waiting for the
    scout's plan. A site never gets a second project while one is not finished (`create_project` refuses it), so this is
    safe to call as often as the schedule likes. `limit` caps how many are started in one call (the sites switched on
    longest ago come first, the rest wait for the next night); `by_switch` is `_why_project`'s.
    `scheduled`: the schedule is the one starting them, and outside the ticked hours of the missions that search
    (`schedule_gate.SEARCHING`), or while search activity is paused, none is: the sites wait for a ticked hour (the
    owner's own Run now starts them at any hour). Services flush, routes commit; the caller wakes the scout
    (`wake_ops.send`) for what was made, after its commit. A site to avoid, one read in the owner's own browser and one
    not read by the app (`models.effective_read`; an `auto` site is
    tested when it is added, `read_probe.settle`, docs/PRD.md 30.3) never gets a project, and a site whose host is
    stopped or resting
    (`host_stops.stopped_reason`) gets none until the stop ends: no session goes to a host that refuses every read.
    `waiting`: after the switched-on sites, within the same `limit` (one cap, no new limit), a project for each employer
    a waiting role depends on (`waiting_queue`), whose site stays off and whose skill switches nothing on."""
    from app.jobsearch.profile import store as profile_store  # the profile reads the whole job-search side
    from app.jobsearch.work import schedule_gate  # as above
    from app.sites import projects  # projects imports round_process, which imports this module

    made: list[Project] = []
    settings = (await profile_store.current(session, owner)).settings
    if scheduled and not await schedule_gate.running(session, owner, settings, schedule_gate.SEARCHING, now):
        return made  # not a ticked hour: learning a site is reading the network, so the schedule starts none
    if scheduled:
        from app.jobsearch.fetch import light_check

        if light_check.paused():
            return made  # reading is paused: a project started now would be refused at its first read
    for site in (await session.scalars(start_queue(owner))).all():
        if limit is not None and len(made) >= limit:
            break
        if host_stops.stopped_reason(site.url) is not None:
            continue  # its host is stopped or resting: a project could only be refused; it starts once the stop ends
        why = await _why_project(session, site, by_switch=by_switch, settings=settings, now=now)
        if why is not None:
            reason, skill = why
            words = await _broke_words(session, site, skill) if reason == BROKE and skill else None
            if reason == RESTED:  # a fresh start is told what the stronger agent's review said
                words = await _rested_words(session, site)
            made.append(await projects.create_project(
                session, owner, site.id, title_for(site), OUTCOME, created_by="you", context=words,
            ))
            records.say("project.start", host=records.host_of(site.url), reason=reason,
                        cap=settings.learn_rounds, started=len(made), limit=limit, by_switch=by_switch)
    if waiting:
        for site in await waiting_queue(session, owner):
            if limit is not None and len(made) >= limit:
                break
            made.append(await projects.create_project(
                session, owner, site.id, title_for(site), WAITING_OUTCOME, created_by="you",
                context="A role the owner wants is waiting for this employer's own posting, and the careers page "
                        "names no job system the app reads. Learn how to read it."))
            records.say("project.start", host=records.host_of(site.url), reason="waiting",
                        cap=settings.learn_rounds, started=len(made), limit=limit, by_switch=by_switch)
    return made
