"""What the owner sees of the sites they search (docs/PRD.md 29.1, 30.3): each site's row for Where to look (its state,
what it needs from the owner and the words that say how it is being read), the roles each site or job system brought,
and the page of both. Split from `where.py`, which holds the owner's controls and the app's own switching; this reads
that module's words and changes nothing."""

import uuid
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from functools import lru_cache
from urllib.parse import urlsplit

from sqlalchemy import literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch import adapters, ats, limits
from app.jobsearch.fetch import bot_checks, cloudflare
from app.jobsearch.fit import scoring
from app.jobsearch.missions import core as missions
from app.jobsearch.missions import record
from app.jobsearch.missions.core import Standing
from app.jobsearch.models import BrowserItem, Employer, JobPosting, Opportunity
from app.jobsearch.postings import group_board
from app.jobsearch.profile import store as profile_store
from app.jobsearch.stages import GATED_OUT
from app.jobsearch.work import hours, schedule_gate
from app.models.work import TASK_OPEN, Task
from app.sites import autostart, avoid, learned_line, resolution, robots_refused, skills, terms_read
from app.sites.models import (
    AVOID,
    BY_BROWSER,
    OFF_BY_APP,
    SEARCH,
    Project,
    Site,
    SiteRecording,
    SiteSkill,
    effective_read,
)
from app.sites.records import PROJECT_LINK
from app.sites.where import (
    BROWSER,
    ENDED_WORDS,
    LEARN_OFF,
    LEARNING,
    NEEDS_MAX,
    NEEDS_YOU,
    OFF,
    PAUSED_WORDS,
    STARTS_TONIGHT,
    STATE_WORDS,
    STOPPED,
    WAITING,
    WORKING,
    _host,
    _site,
)
from app.textutil import one_line
from app.timeutil import aware, iso_utc, owner_today, owner_zone

# --- what the owner sees ----------------------------------------------------------------------------------------------


def _state(
    site: Site, skill: SiteSkill | None, projects: list[Project], tasks: dict[uuid.UUID, list[Task]],
    broke: bool = False,
) -> tuple[str, str | None]:
    """The state and what the owner can do about it. `projects` are the site's, newest first. `broke`: its skill broke
    after its last project ended (docs/PRD.md 29.4), so it is waiting for tonight's project, not stopped."""
    if not site.on:
        return OFF, None
    open_project = next((p for p in projects if p.finished_at is None), None)
    if open_project is not None and tasks.get(open_project.id):
        return NEEDS_YOU, one_line(tasks[open_project.id][0].title, NEEDS_MAX)
    if skill is not None:
        return WORKING, None
    if open_project is not None:
        return (STOPPED, PAUSED_WORDS) if open_project.stopped_at is not None else (LEARNING, None)
    last = projects[0] if projects else None
    if last is None or broke:
        return WAITING, None
    if site.turned_on_at is not None and last.finished_at is not None and site.turned_on_at > last.finished_at:
        return WAITING, None
    return STOPPED, ENDED_WORDS


def _clock(at: object) -> tuple[str, bool] | None:
    """A daily time such as "00:30" as "12:30 AM", and whether it is in the night (8 PM to 6 AM); None if it is not a
    time."""
    try:
        hour, minute = (int(part) for part in str(at).split(":"))
    except ValueError:
        return None
    if not (0 <= hour < 24 and 0 <= minute < 60):
        return None
    return f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}", hour >= 20 or hour < 6


def _short_date(when: datetime) -> str:
    """A day in the install's time zone as "Oct 7", with the year when it is not this one."""
    zone = owner_zone()
    local = aware(when).astimezone(zone)
    text = f"{local:%b} {local.day}"
    return text if local.year == datetime.now(zone).year else f"{text}, {local.year}"


def _search_hour(settings, day: date | None = None) -> str | None:
    """The first ticked hour of the day (the owner's `day`, today by default, else the next day with one in the week) of
    the missions that search, as "HH:MM" on the owner's clock: when a site waiting for its map starts (the maps follow
    the grids of the boards, the scout and the browser, `schedule_gate.RUNG_GRIDS`; docs/PRD.md 25.10). None when none
    is ticked."""
    first = day or owner_today()
    for step in range(7):
        at = hours.first_ticked_of_day(settings, schedule_gate.SEARCHING, first + timedelta(days=step))
        if at is not None:
            return f"{at.astimezone(owner_zone()).hour:02d}:00"
    return None


def read_words(read: Standing) -> str:
    """What is true of a site, or a job system, the night's read of the boards reads: it is read at that mission's
    time, unless the mission is paused. `read` is the mission's standing (`missions.standing`); one this install has not
    made yet is read nightly."""
    if not read.made:
        return "Read nightly"
    if not read.on:
        return read.waits
    clock = _clock(read.schedule.get("at")) if read.schedule.get("kind") == "daily" else None
    if clock is not None:
        return f"Read {'nightly' if clock[1] else 'every day'} at {clock[0]}"
    return f"Read {read.when}"


RECORD_KIND, LEASED_STATE = "record", "leased"
#: What a site the owner added says while its recording is being made (`record.request`, the ask `site.learn`): text
#: only.
LEARNING_NOW = "Learning how to read it now"
#: What a site the owner added says after the recording that was to teach the app to read it ended with no recipe. The
#: site stays on the list and is read as before; it is not switched off.
LEARN_FAILED_WORDS = "It stays listed; switch it off and on to try again."


def start_words(scout: Standing, turn: int | None = None, per_night: int | None = None) -> str:
    """What is true of a site waiting for its project: the night's Scout mission starts at most `per_night` projects a
    night (the owner's Sites to learn a night, `Settings.site_projects_per_night`; `missions.SITE_PROJECTS_A_NIGHT`
    when not given; -1: no limit, so every waiting site starts tonight), so `turn` (0 for the first in its order,
    `autostart.start_queue`) says whether it is one of tonight's, "Starts tonight at 1:00 AM" (the mission's time, as
    `read_words` has the read's), or waits, "Waits its turn: starts in about 2 nights". None is not in the queue
    (nothing says when): tonight's words."""
    per_night = missions.SITE_PROJECTS_A_NIGHT if per_night is None else per_night
    if scout.made and not scout.on:
        return scout.waits
    if turn is not None and not limits.unlimited(per_night) and turn >= per_night:
        nights = -(-(turn - per_night + 1) // per_night)
        return f"Waits its turn: starts in about {nights} night{'s' if nights != 1 else ''}"
    clock = _clock(scout.schedule.get("at")) if scout.schedule.get("kind") == "daily" else None
    return f"{STARTS_TONIGHT} at {clock[0]}" if clock is not None else STARTS_TONIGHT


def _status(
    state: str, read: Standing, scout: Standing, browser_ran: datetime | None, system_off: str | None = None,
    unreadable: str | None = None, turn: int | None = None, learned: bool = False, learn_note: str | None = None,
    per_night: int | None = None, no_route: str | None = None, by_hand: bool = False,
    recording: bool | None = None, map_start: str | None = None,
) -> str:
    """The Status column, in plain words: the state, and what the mission behind it is doing (`read` and `scout`: the
    missions' standing; `browser_ran`: when the browser mission last ran, None if it never has; `system_off`: the
    name of the job system the owner switched off that this site's employer posts on, if it is one). The night's read
    skips such a site whatever its state, so that is said first; when that system is one no screen offers while it is
    off (`by_hand`: `ats.NOT_OFFERED`), the words send the owner to no switch. Off says nothing, unless the app
    switched the site
    off because it cannot be read (`unreadable`: why, as `off_note` has it): "Off: can't be read (<why>)", or, when
    it could not learn how to read it in the owner's browser, "Off: couldn't learn how to read it in your browser
    (<why>)" (its `off_note` is that whole clause). A site read in the browser (docs/PRD.md 37.8) says "Read in your
    browser: not set up yet" until that mission has run; then "Learning in your browser: <note>" with no recipe and a
    note (`learn_note`: the last attempt failed, or its recipe stopped fitting), "Read in your browser: waiting to be
    learned" with neither, and "Read in your browser: last run Oct 7" once `learned` (it has a browser recipe). A
    site waiting for its project whose employer posts on a system the app can't read, and knows why (`no_route`: "Acme
    Jobs can't be read: its job list is behind a route its robots.txt disallows"), says that and that it goes to the
    owner's browser tonight: no project starts for it (`read_probe.hand_no_reader` hands it over, in the night's read
    and before the Scout mission starts its projects). While a recording of the site is being made (`recording` True:
    the owner added it and a session holds it) a site waiting or read in the browser says `LEARNING_NOW`; while it
    waits for the grid's hours (False) a site waiting says "Starts tonight at <the hour it starts>" (`map_start`: the
    first ticked hour of the missions that search, "HH:MM", docs/PRD.md 25.10)."""
    if state == OFF:
        if not unreadable:
            return ""
        return f"Off: {unreadable}" if unreadable.startswith(LEARN_OFF) else f"Off: can't be read ({unreadable})"
    if system_off:
        if by_hand:
            return f"Off: resumebot doesn't read {system_off} unless it is switched on by hand"
        return f"Off: {system_off} is switched off"
    if state == WORKING:
        return read_words(read)
    if recording and state in (WAITING, BROWSER):
        return LEARNING_NOW
    if recording is False and state == WAITING and (clock := _clock(map_start)) is not None:
        return f"{STARTS_TONIGHT} at {clock[0]}"
    if state == WAITING:
        if no_route:
            return f"{no_route}. Goes to your browser tonight"
        return start_words(scout, turn, per_night)
    if state == BROWSER:
        if browser_ran is None:
            return "Read in your browser: not set up yet"
        if not learned:
            return (f"Learning in your browser: {learn_note}" if learn_note
                    else "Read in your browser: waiting to be learned")
        return f"Read in your browser: last run {_short_date(browser_ran)}"
    return STATE_WORDS.get(state, "")


def _with_learned(status: str, learned: str | None) -> str:
    """The status with the one line of what was learned of the site (`sites/learned_line.py`) after it; the status
    alone when there is none."""
    return f"{status.rstrip('.')}. {learned}" if learned and status else learned or status


#: The kind of a skill that is a job system's built-in reader (`skills.AdapterRecipe`), as against a recipe learned for
#: the site (`request`, `list_page`, `browser`).
ADAPTER_KIND = "adapter"


def _no_route(employer: Employer | None) -> str | None:
    """Why the app can't read a site through its employer's job system, when it knows for sure: "Acme Jobs can't be
    read: its job list is behind a route its robots.txt disallows" (`System.why_not`, the reason the Job systems section
    gives). None when the system has a reader, or none is known, or nothing is known for sure of why it has none."""
    system = ats.SYSTEMS.get(employer.ats or "") if employer is not None else None
    if system is None or not system.why_not or system.key in adapters.ADAPTERS:
        return None
    return f"{system.name} can't be read: {system.why_not}"


def _read_note(site: Site, history: list[Project], failed: str | None = None) -> str | None:
    """Why a site is read the way it is, as one sentence the open row says as "Found out: ...": the note kept on the
    site (what the server's test found, or the reason it was handed to the owner's browser), else, for a site in the
    browser, the reason the project that handed it over ended with (a site handed over before its row kept the note).
    `history` is the site's projects, newest first. A site the owner added also says what its terms asked of a reader
    (`terms_read.note_of`), or that they could not be read and the app's own pace and hours apply. `failed` is
    why the last recording of it ended with no recipe (`LEARN_FAILED_WORDS` follows it)."""
    return _joined(_found_out(site, history), terms_read.note_of(site.polite) if site.added_by == "owner" else None,
                   f"Couldn't learn how to read it yet ({failed}). {LEARN_FAILED_WORDS}" if failed else None)


async def _recordings(
    session: AsyncSession, owner: str, rows: list[Site], current: Iterable[uuid.UUID] = (),
) -> tuple[dict[uuid.UUID, bool], dict[uuid.UUID, str], dict[uuid.UUID, list[SiteRecording]]]:
    """Of the sites the owner added: the recordings of each, oldest first (`learned_line`), and, of those that have no
    skill in force (not in `current`): those with a recording being made (its item held by a session, or captured and
    being written; a request still waiting for the grid's hours is not, the owner, 2026-11-23: "it waits until
    midnight"), and why the last one that ended failed, when no later one is open. The first answer maps each site
    with a recording asked for to whether it is being made (False: it waits for the grid's hours). Other sites say
    nothing of recordings."""
    mine = [s.id for s in rows if s.added_by == "owner" and s.list_name == SEARCH and s.on]
    if not mine:
        return {}, {}, {}
    kept = set(current)
    open_now: set[uuid.UUID] = set()
    asked: set[uuid.UUID] = set()
    failed: dict[uuid.UUID, str] = {}
    every: dict[uuid.UUID, list[SiteRecording]] = {}
    for rec in (await session.scalars(select(SiteRecording).where(
            SiteRecording.owner == owner, SiteRecording.site_id.in_(mine))
            .order_by(SiteRecording.requested_at))).all():
        if rec.site_id is None:
            continue
        every.setdefault(rec.site_id, []).append(rec)
        if rec.site_id in kept:
            continue
        if rec.state in ("requested", "recorded"):  # asked for, or captured and being written
            asked.add(rec.site_id)
            if rec.state == "recorded":
                open_now.add(rec.site_id)
        elif rec.state == "failed":
            failed[rec.site_id] = one_line(rec.note or "no recipe could be made", 200)
        else:
            failed.pop(rec.site_id, None)
    if asked - open_now:  # a request is being made while a session holds its record item
        from app.jobsearch.browser import reader as br
        hosts = {s.id: br.host_of(s.url) for s in rows if s.id in asked}
        held = set((await session.scalars(select(BrowserItem.target).where(
            BrowserItem.owner == owner, BrowserItem.kind == RECORD_KIND, BrowserItem.state == LEASED_STATE,
            BrowserItem.target.in_({h for h in hosts.values() if h})))).all())
        open_now |= {sid for sid, host in hosts.items() if host in held}
    return {sid: sid in open_now for sid in asked}, {sid: why for sid, why in failed.items() if sid not in asked}, every


def _joined(*notes: str | None) -> str | None:
    return " ".join(n for n in notes if n) or None


def _found_out(site: Site, history: list[Project]) -> str | None:
    if site.read_note or effective_read(site) != BY_BROWSER:
        return site.read_note
    for project in history:
        reason = resolution.browser_reason((project.resolution or {}).get("outcome"))
        if reason:
            return reason
    return None


def _place(url: object) -> tuple[str, str] | None:
    """A link as `(host, path)`: the host as `avoid.host_of` says it (lowercase, no `www.`), the path lowercase without
    its trailing slash (empty for the host's front page). None for a link with no host."""
    if not isinstance(url, str) or not url.strip():
        return None
    return _place_of(url.strip())


@lru_cache(maxsize=32768)
def _place_of(text: str) -> tuple[str, str] | None:
    """`_place` of a stripped address. It depends on the text alone, so it is remembered: the same thousands of role
    links are read on every request."""
    host = avoid.host_of(text)
    if host is None:
        return None
    return host, urlsplit(text if "//" in text else f"//{text}").path.rstrip("/").lower()


@lru_cache(maxsize=32768)
def _board_of(text: str) -> tuple[str | None, bool]:
    """What `ats.parse` says of a link, as `(its job system's key or None, whether it names a board)`. `parse` reads
    the address alone and the job systems are fixed once loaded, so the answer is remembered by the text."""
    named = ats.parse(text)
    return (named.board.system if named and named.board else None), bool(named and named.board)


def _suffixes(hosts: Iterable[str]) -> dict[str, list[str]]:
    """Each host under every name that covers it (`avoid.covers`: the host itself and what follows each of its dots),
    so a site finds the hosts it covers by looking up its own host."""
    index: dict[str, list[str]] = {}
    for host in hosts:
        index.setdefault(host, []).append(host)
        for i, char in enumerate(host):
            if char == ".":
                index.setdefault(host[i + 1:], []).append(host)
    return index


def _at_path(made: dict[str, dict[str, list[uuid.UUID]]], host: str, links: list[tuple[uuid.UUID, str]]
             ) -> dict[str, list[uuid.UUID]]:
    """The roles linked at a host, by each path they are under (a whole step of it: `/acme` holds `/acme/jobs` and not
    `/acmeco`), so a site with a path finds its roles by that path and does not test every role of a shared host."""
    if host not in made:
        by_path: dict[str, list[uuid.UUID]] = {}
        for role_id, path in links:
            while path:
                by_path.setdefault(path, []).append(role_id)
                path = path.rpartition("/")[0]
        made[host] = by_path
    return made[host]


def _postings_of(owner: str, sites: list[Site], systems: list[str]):
    """The statement for the postings that can say where a role was found: those of a role that is not gated out (the
    rest are dropped by `rank` below, so they are not read), and only the sources asked for: a posting is a site's by
    its `employer_id` (the site's id, or the id of its employer) and a job system's by its `ats`."""
    source_ids = {s.id for s in sites} | {s.employer_id for s in sites if s.employer_id is not None}
    wanted = [JobPosting.employer_id.in_(source_ids)] if source_ids else []
    if systems:
        wanted.append(JobPosting.ats.in_(systems))
    if not systems:
        # only sites asked for: the owner-and-employer index (migration 0184) drives it, a few employers' postings
        return (select(JobPosting.opportunity_id, JobPosting.employer_id, JobPosting.ats, JobPosting.closed_at)
                .join(Opportunity, Opportunity.id == JobPosting.opportunity_id)
                .where(JobPosting.owner == owner, Opportunity.owner == owner, Opportunity.status != GATED_OUT,
                       or_(*wanted)))
    # many sources or job systems asked for (the whole list): the kept roles drive the statement (an IN
    # subquery, not a join): a join lets the planner walk every posting of the owner (hundreds of thousands) and probe a
    # role for each, which ran past the statement time limit
    # `owner > ''` (always true, a literal, which is what SQLite matches) is in the condition of the covering index
    # `ix_js_postings_owner_role_source` (migration 0192) and only here, so no other statement can pick it
    kept = select(Opportunity.id).where(Opportunity.owner == owner, Opportunity.status != GATED_OUT)
    return (select(JobPosting.opportunity_id, JobPosting.employer_id, JobPosting.ats, JobPosting.closed_at)
            .where(JobPosting.owner == owner, JobPosting.owner > literal_column("''"),
                   JobPosting.opportunity_id.in_(kept), or_(*wanted)))


def _roles_of(owner: str):
    """The statement for the links of the owner's roles that are not gated out, newest first. `owner > ''` (always
    true, a literal, which is what SQLite matches) is in the condition of the covering index
    `ix_js_opportunities_owner_links` (migration 0192) and only here, so no other statement can pick it."""
    return (select(Opportunity.id, Opportunity.board_url, Opportunity.url, Opportunity.apply_url)
            .where(Opportunity.owner == owner, Opportunity.owner > literal_column("''"),
                   Opportunity.status != GATED_OUT)
            .order_by(Opportunity.created_at.desc(), Opportunity.id))


async def roles_by_source(
    session: AsyncSession, owner: str, sites: Iterable[Site] = (), systems: Iterable[str] = (),
) -> dict[str, list[uuid.UUID]]:
    """The one rule for where a role was found (docs/PRD.md 30.3), which is the count on a row and the list behind it:
    the ids of the owner's roles found at each source, newest first, by the source's key (a site's `str(id)`, a job
    system's key; one with none has `[]`). A role that is gated out is never found anywhere.

    A role was found at a site when EITHER one of the site's postings became it (`JobPosting.opportunity_id`) OR
    the link it was found at points there. A job system's roles are only the open postings its listed boards read
    (`ats` its key; a link on its host is not enough: a role a learned recipe found for another employer, or one whose
    posting closed, is not one the system brought). A site's are those
    it read itself: for an employer's site, the postings at that employer that no job system read (`ats` is not a
    system's key: the site's own learned skill, `own_site`), and, for any site, the postings under the site's own id (a
    job board's, or one the owner's browser read). The link is the job board link the role was found at (`board_url`,
    kept when the employer's own posting became its `url`), else its `url`, else its `apply_url`: it points at a
    site when it is on the site's host or a subdomain of it (`www.` ignored, `_suffixes`), and, when the site's
    address is on a job system's shared host (`ats.parse` names its board), under the site's path (`_at_path`).

    Roles are few, so this reads them once and matches here, not in a statement per source."""
    sites, systems = list(sites), list(systems)
    found: dict[str, list[uuid.UUID]] = {**{str(s.id): [] for s in sites}, **{key: [] for key in systems}}
    if not found:
        return found
    roles = (await session.execute(_roles_of(owner))).all()
    if not roles:
        return found
    rank = {role_id: i for i, (role_id, _, _, _) in enumerate(roles)}  # newest first
    at_host: dict[str, list[tuple[uuid.UUID, str]]] = {}
    for role_id, board_url, url, apply_url in roles:
        # Where it was found: the job board link it was found at, kept when the employer's own posting became its `url`.
        link = (board_url or "").strip() or (url or "").strip() or (apply_url or "").strip()
        place = _place(link)
        if place is not None:
            at_host.setdefault(place[0], []).append((role_id, place[1]))
    # what the source's postings became: by job system, by the employer or site they were read under, and (for an
    # employer's own site) by the employer when no job system read them
    by_system: dict[str, set[uuid.UUID]] = {}
    by_source: dict[uuid.UUID, set[uuid.UUID]] = {}
    own_site: dict[uuid.UUID, set[uuid.UUID]] = {}
    for role_id, source_id, system, closed_at in (await session.execute(_postings_of(owner, sites, systems))).all():
        if role_id is None:
            continue
        if closed_at is None:  # a job system's roles are the open ones its listed boards brought
            by_system.setdefault(system, set()).add(role_id)
        by_source.setdefault(source_id, set()).add(role_id)
        if system not in ats.SYSTEMS:
            own_site.setdefault(source_id, set()).add(role_id)
    for key in systems:
        found[key] = sorted(by_system.get(key, set()) & rank.keys(), key=rank.__getitem__)
    covering = _suffixes(at_host)
    under_path: dict[str, dict[str, list[uuid.UUID]]] = {}  # per host, made when a site with a path asks
    for site in sites:
        mine = set(by_source.get(site.id, ()))
        if site.employer_id is not None:
            mine |= own_site.get(site.employer_id, set())
        address = _place(site.url)
        # A path narrows the match only on a job system's shared host, where many employers sit under one host
        # (recruiting.example-ats.test/acme): a board's own address (jobs.example.test/search) is the whole host.
        if address is not None and address[1] and not _board_of(site.url)[1]:
            address = (address[0], "")
        if address is not None:
            for host in covering.get(address[0], ()):  # the host is covered by the site's already: only a path narrows
                if address[1]:
                    mine.update(_at_path(under_path, host, at_host[host]).get(address[1], ()))
                else:
                    mine.update(role_id for role_id, _ in at_host[host])
        found[str(site.id)] = sorted(mine & rank.keys(), key=rank.__getitem__)
    return found


async def role_page(session: AsyncSession, owner: str, ids: list[uuid.UUID], offset: int, limit: int) -> dict:
    """A page of the roles in `ids` (`roles_by_source`, newest first, kept in that order): `{total, items: [{id, title,
    company, status, fit, fit_pct, found_at}]}`. `status` is the role's stage as stored; `found_at` is when the role was
    made; `fit` is the stored fit and `fit_pct` the same as a share of what the owner's asks allow (as the board shows
    it), each null for a role not scored yet."""
    page = ids[offset:offset + limit]
    found = {o.id: o for o in (await session.scalars(
        select(Opportunity).where(Opportunity.owner == owner, Opportunity.id.in_(page)))).all()} if page else {}
    span = scoring.bounds(await profile_store.current(session, owner)) if found else None
    return {"total": len(ids), "items": [
        {"id": str(o.id), "title": o.title, "company": o.company, "status": o.status, "fit": scoring.own_fit(o),
         "fit_pct": scoring.own_percent(o, span), "found_at": iso_utc(o.created_at)}
        for o in (found[i] for i in page if i in found)]}


async def roles_of_site(
    session: AsyncSession, owner: str, site_id: uuid.UUID, offset: int = 0, limit: int = 10,
) -> dict:
    """The roles found at a site (`roles_by_source`), newest first, a page at a time. `NoSuchSite` for a site that is
    not the owner's. A site to avoid has none."""
    site = await _site(session, owner, site_id)
    if site.list_name == AVOID:
        return {"total": 0, "items": []}
    ids = (await roles_by_source(session, owner, sites=[site]))[str(site.id)]
    return await role_page(session, owner, ids, offset, limit)


async def through_systems(
    session: AsyncSession, owner: str, rows: list[dict], refused: set[str] | None = None,
) -> dict[str, str]:
    """The sites in `rows` (as `listing` made them) that belong to a job system, as `{site id: system key}`: an
    employer's site on the list to search that is on, read by the app, working, with the built-in reader of the system
    its employer posts on as the skill in force, that system being one the app has a reader for (`adapters.ADAPTERS`)
    and the employer's board complete. A learned recipe, the owner's browser, a question for the owner, a project still
    learning or waiting, a board the app cannot address and a system with no reader all leave a site on its own.
    Whether the owner switched the system off is not asked here: the caller decides what that means. (A site is
    `working` only when the app reads it: `listing` gives the browser and the not-known-yet their own states.)"""
    mine = {r["id"]: uuid.UUID(r["employer_id"]) for r in rows if r["employer_id"] and r["list"] == SEARCH and r["on"]
            and r["state"] == WORKING and (r["skill"] or {}).get("kind") == ADAPTER_KIND}
    if not mine:
        return {}
    if refused is None:
        refused = await robots_refused.systems(session, owner)
    employers = {e.id: e for e in (await session.scalars(
        select(Employer).where(Employer.owner == owner, Employer.id.in_(set(mine.values()))))).all()}
    return {site_id: employer.ats for site_id, employer_id in mine.items()
            if (employer := employers.get(employer_id)) is not None and employer.ats in adapters.ADAPTERS
            and employer.ats not in refused
            and ats.complete(employer.ats, employer.board)}


#: The recipe kinds the app runs by code alone (an ATS adapter, a replayed data request or feed, embedded data, plain
#: list pages): a site with one in force is read without the browser and is listed in the API section of Where to look.
CODE_KINDS = ("adapter", "request", "embedded", "list_page", "page", "html")


class _SeenHosts:
    """The hosts something was seen at (a bot check, a Cloudflare header), looked up by a site's host: the site's own
    host, a host under it or one above it (`avoid.related`; a check at `www` is the site's, as is one at its domain).
    Made once for the page, so a site finds its hosts by its own name and does not walk every host seen."""

    def __init__(self, seen: Iterable[str]) -> None:
        self.hosts = set(seen)
        self.under = _suffixes(self.hosts)

    def of(self, site: Site) -> set[str]:
        host = _host(site.url).lower().removeprefix("www.")
        if site.list_name == AVOID or not host:
            return set()
        found = set(self.under.get(host, ()))
        for i, char in enumerate(host):
            if char == "." and host[i + 1:] in self.hosts:
                found.add(host[i + 1:])
        return found


def _bot_checks_of(site: Site, checked: dict[str, int], hosts: _SeenHosts | None = None) -> int:
    """The bot checks of the last 14 days at a site's hosts: the site's own host, or a host under it or above it (a
    check at `www` is the site's, as is one at its domain), for a site to search (a site to avoid is never read)."""
    return sum(checked[seen] for seen in (hosts or _SeenHosts(checked)).of(site))


def _cloudflare_of(site: Site, marked: dict[str, datetime], hosts: _SeenHosts | None = None) -> str | None:
    """When a host of the site was last seen behind Cloudflare, or None (the same hosts as `_bot_checks_of`)."""
    times = [marked[seen] for seen in (hosts or _SeenHosts(marked)).of(site)]
    return iso_utc(max(times)) if times else None


async def listing(
    session: AsyncSession, owner: str, site_id: uuid.UUID | None = None, *, with_roles: bool = True,
    sites: list[Site] | None = None, roles: dict[str, list[uuid.UUID]] | None = None,
) -> list[dict]:
    """The owner's sites on both lists, each as `{id, url, kind, label, on, employer_id, state, off_by, off_note,
    status, skill, needs, roles, added_by, list, read_by, read_found, read_note, created_at}`.

    `status` is what is true of the site now, in plain words, from its state and the missions behind it (the module
    docstring); empty when it is off, except a site the app switched off because it cannot be read: `off_by` is `app`,
    `off_note` says why in one clause and the status is "Off: can't be read (<why>)" (both null for any other site).
    `by_code` is true for a site that is on and read by code alone (a working skill of a kind in `CODE_KINDS`); `off_at`
    is when the app switched it off (with `off_by`). `created_at` is when the site was added to the list.
    A site the app switched off because it could not learn it has
    the status "Off: couldn't learn how to read it in your browser (<why>)" and `off_note` that clause.

    `list` is `search` or `avoid` (a site to avoid is never on and has no state, skill or roles); `read_by` is `auto`,
    `app` or `browser`; an `auto` site's `read_found` is what the test found (`app` or `browser`) and `read_note`
    why; so is the `read_note` of a site handed to the browser (why it was: `_read_note`). A site that is on and read
    in the browser (`effective_read`) has the state `browser`, or `needs_you` while an
    Inbox item says the browser could not read it (its `needs` is that item's sentence).
    `label` is the employer's name (2.54.4: and the group whose board it holds, if a group's),
    else what the owner called it, else the address's host. `skill` is the working skill `{version, kind}` or null.
    `bot_checks` is how many bot checks the site's hosts showed in the last 14 days (`bot_checks.counts`; 0 when none,
    and Where to look says it only when there is at least one). `cloudflare_seen_at` is when a host of the site was
    last seen behind Cloudflare (`fetch/cloudflare.py`: a `cf-ray` header or `server: cloudflare` on an answer the app
    already had), null when none was; Where to look says "Behind Cloudflare" when it is set.
    `needs` is one plain line, only in the states `needs_you` and `stopped`. `roles` is how many distinct roles were
    found at the site (`roles_by_source`; 0, never blank, when none; 0 for a site to avoid, and when `with_roles` is
    off, for a caller that only wants the states). Every site is here, an employer's that is off too, and an employer's
    that belongs to its job system (`through_systems`); `page` is what Where to look shows.

    A caller that has already read what the listing would read passes it: `sites` (the owner's sites, all of them) and
    `roles` (`roles_by_source` for the sites that are not to avoid, the lists by `str(site id)`)."""
    if sites is None:
        query = select(Site).where(Site.owner == owner)
        if site_id is not None:
            query = query.where(Site.id == site_id)
        sites = list((await session.scalars(query)).all())
    rows = sites
    if not rows:
        return []
    ids = [s.id for s in rows]
    employer_ids = [s.employer_id for s in rows if s.employer_id is not None]
    # Every employer of the owner, one read: the listed sites' own, and the names a group's board is judged by
    # (`group_board.label`, 2.55.1).
    everyone = (await session.scalars(select(Employer).where(Employer.owner == owner))).all()
    wanted = set(employer_ids)
    employers = {e.id: e for e in everyone if e.id in wanted}
    current: dict[uuid.UUID, SiteSkill] = {}
    for skill in (await session.scalars(
        select(SiteSkill).where(SiteSkill.site_id.in_(ids), SiteSkill.retired_at.is_(None)).order_by(SiteSkill.version)
    )).all():
        current[skill.site_id] = skill  # the newest version last wins
    projects: dict[uuid.UUID, list[Project]] = {}
    for project in (await session.scalars(
        select(Project).where(Project.site_id.in_(ids)).order_by(Project.created_at.desc())
    )).all():
        projects.setdefault(project.site_id, []).append(project)
    recording, failed, recorded = await _recordings(session, owner, rows, current)
    learned = await learned_line.lines(
        session, owner, rows, {sid: sk.recipe or {} for sid, sk in current.items()}, recorded)
    open_ids = [p.id for ps in projects.values() for p in ps if p.finished_at is None]
    tasks: dict[uuid.UUID, list[Task]] = {}
    if open_ids:
        for task in (await session.scalars(
            select(Task).where(Task.owner == owner, Task.state == TASK_OPEN, Task.link_kind == PROJECT_LINK,
                               Task.link_id.in_(open_ids)).order_by(Task.created_at.desc())
        )).all():
            tasks.setdefault(task.link_id, []).append(task)
    if roles is None:
        roles = (await roles_by_source(session, owner, sites=[s for s in rows if s.list_name != AVOID])
                 if with_roles else {})
    read_standing = await missions.standing(session, owner, record.READ)
    scout_standing = await missions.standing(session, owner, record.SCOUT)
    settings = (await profile_store.current(session, owner)).settings  # read once: the listing's every statement counts
    systems_off = set(settings.job_systems_off)
    browser_ran = None
    if any(s.on and effective_read(s) == BY_BROWSER for s in rows):
        browser_ran = (await missions.standing(session, owner, record.BROWSER)).last_run_at
    # A site with no skill in force, switched on, with no project at work: has its skill broken since the last project?
    unread = {site.id: (projects[site.id][0].finished_at if projects.get(site.id) else None) for site in rows
              if site.list_name != AVOID and site.on and effective_read(site) != BY_BROWSER
              and current.get(site.id) is None and not any(p.finished_at is None for p in projects.get(site.id, []))}
    broke_ids = await skills.broken_sites(session, unread)
    states: dict[uuid.UUID, tuple[str, str | None]] = {}
    for site in rows:
        skill = current.get(site.id)
        history = projects.get(site.id, [])
        read = effective_read(site)
        if site.list_name == AVOID:
            states[site.id] = OFF, None
        elif site.on and read == BY_BROWSER:
            states[site.id] = BROWSER, None
        else:
            states[site.id] = _state(site, skill, history, tasks, site.id in broke_ids)
    # The sites waiting for a project, in the order tonight's Scout mission takes them (`autostart.start_queue`), and
    # each one's turn in it. (One site asked for alone: its turn is found below, from the whole list.) A site whose
    # employer is on a system nothing reads goes to the browser instead, so it has no turn and takes none.
    queue = [s.id for s in (await session.scalars(autostart.start_queue(owner))).all()
             if states.get(s.id, (None,))[0] == WAITING
             and _no_route(employers.get(s.employer_id) if s.employer_id else None) is None] if site_id is None else []
    turns = {sid: turn for turn, sid in enumerate(queue)}
    per_night = settings.site_projects_per_night
    checked = await bot_checks.counts(session, owner)
    marked = await cloudflare.seen(session, owner)
    checked_at, marked_at = _SeenHosts(checked), _SeenHosts(marked)
    names = group_board.Names(everyone)
    out = []
    for site in rows:
        skill = current.get(site.id)
        state, needs = states[site.id]
        employer = employers.get(site.employer_id) if site.employer_id else None
        # An employer whose job system the owner switched off is skipped by the night's read, whatever its site's state.
        off_system = ats.label(employer.ats) if employer is not None and employer.ats in systems_off else None
        out.append({
            "id": str(site.id), "url": site.url, "kind": site.kind,
            "label": (group_board.label(employer, names) if employer else None) or site.label or _host(site.url),
            "on": site.on, "employer_id": str(site.employer_id) if site.employer_id else None,
            "state": state, "off_by": site.off_by, "off_note": site.off_note,
            "off_at": iso_utc(site.off_at) if site.off_at else None,
            "by_code": bool(site.on and site.list_name != AVOID and skill is not None
                            and (skill.recipe or {}).get("kind") in CODE_KINDS),
            "status": _with_learned(_status(
                state, read_standing, scout_standing, browser_ran, off_system,
                site.off_note if site.off_by == OFF_BY_APP else None,
                turns.get(site.id), (skill.recipe or {}).get("kind") == "browser" if skill else False,
                site.learn_note, per_night, _no_route(employer) if state == WAITING else None,
                by_hand=employer is not None and employer.ats in ats.NOT_OFFERED,
                recording=recording.get(site.id), map_start=_search_hour(settings)),
                learned.get(site.id) if state != OFF and not off_system else None),
            "skill": {"version": skill.version, "kind": (skill.recipe or {}).get("kind")} if skill else None,
            "needs": needs if state in (NEEDS_YOU, STOPPED) else None,
            "roles": len(roles.get(str(site.id), ())),
            "bot_checks": _bot_checks_of(site, checked, checked_at),
            "cloudflare_seen_at": _cloudflare_of(site, marked, marked_at),
            "added_by": site.added_by, "list": site.list_name, "read_by": site.read_by,
            "read_found": site.read_found,
            "read_note": _read_note(site, projects.get(site.id, []), failed.get(site.id)),
            "created_at": iso_utc(site.created_at),
        })
    if site_id is not None and out and out[0]["state"] == WAITING:
        # Whose turn it is depends on the other waiting sites, so a site asked for alone takes its words from the list.
        everyone = {row["id"]: row for row in await listing(session, owner, with_roles=False)}
        out[0]["status"] = everyone[out[0]["id"]]["status"]
    return sorted(out, key=lambda s: (not s["on"], s["label"].lower(), s["url"]))


async def page(
    session: AsyncSession, owner: str, *, rows: list[dict] | None = None, through: dict[str, str] | None = None,
) -> list[dict]:
    """What Where to look shows (docs/PRD.md 30.3), the sites that are read on their own: the sites to avoid, the sites
    the owner added (on or off) and the employers' sites that are switched on. An employer's site that is off is not
    listed: it is switched on from the Employers screen. Nor is one that belongs to its job system (`through_systems`)
    while the owner has that system on: the system's row speaks for it, and it comes back here, saying the system is
    off, when the owner switches the system off. An employer's site the app switched off because it cannot be read
    (`off_by`) stays here, saying so, since the owner is told to turn it back on on this page. A caller that has made
    `listing` and `through_systems` already passes them as `rows` and `through`."""
    if rows is None:
        rows = await listing(session, owner)
    if through is None:
        through = await through_systems(session, owner, rows)
    off = set((await profile_store.current(session, owner)).settings.job_systems_off)
    return [s for s in rows if (s["list"] == AVOID or not s["employer_id"] or s["on"] or s["off_by"] == OFF_BY_APP)
            and not (s["id"] in through and through[s["id"]] not in off)]
