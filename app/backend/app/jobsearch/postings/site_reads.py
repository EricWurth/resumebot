"""Reading the sites by the skill the scout learned (docs/PRD.md 29.2, 29.5 and 30.1 step 2: every posting from every
site goes into the index), the other half of the night's read of the boards (`playbooks/jobsearch/read_boards.bpmn`).

`postings.refresh` reads an employer's board through its job system's built-in adapter. A site the scout learned has a
skill instead, a saved recipe (`sites/skills.py`): a data request replayed (`request`) or list pages read
(`list_page`). The night runs it with the same runner the Check uses (`skills.run_recipe`, never a second one) through
the same polite fetcher (robots.txt, a pause between requests to a host, a refusal is a stop), and puts what it reads
in the posting index exactly as a board's postings go (`postings.store`: first seen, reopenings,
every link). The filter (`sift.py`) then treats them like any other.

**Who reads what, so no site is read twice.** An employer's site whose skill is a learned recipe is read here, and its
employer is left out of the built-in read (otherwise the adapter would read the board again each night, and when it
failed would retire the learned skill that works). An employer's site whose skill is an adapter recipe is the built-in
read's alone: the employer's job system decides what is read, and a board that is gone is let go (`resolve.forget`),
not read on from the recipe. A site that is not an employer's (a job board or an association's board) is read here
whatever the kind of its skill, an adapter recipe included: nothing else would read it. A site whose skill is
`browser` is left alone: it is the owner's browser session's to follow (docs/PRD.md 37.1). A site read in the owner's
browser, a site that is off, one to avoid and an employer the owner gated are not read.

**Where the postings are linked.** An employer's site is that employer's: `employer_id` is the employer and the company
its name, system `own_site`. A site that is not an employer's (a job board, an association's board, an address the owner
added) is treated as the browser reader does (`browser/reader.py`): `employer_id` is the site's id, the company is the
posting's own (a `request` recipe that maps `company`, an `html` or `page` recipe whose card names it: the recipe's
`company` selector), else the site's name, system `job_site`; the employer record is
made when a posting becomes a role, as always.

**When it fails** (docs/PRD.md 29.4), a read is classified as the adapters' are (`postings.fault_kind`): `refused`,
`shape` and `empty` (it had roles and answered none) retire the version in force (`where.retire_broken`), so the next
Scout mission starts the site's project again; `gone` and `network` leave the skill alone and are tried again
tomorrow. A learned recipe's refusals are told from its empty pages by a small table of data (`sites/refusals.py`, PRD
37.17): a read of a page that says there is nothing is a good night (it is no fault, and no bad night for a live
recipe), and a rest, a sign-in page or a bot check is a refusal that rests the site, never an empty read. Services
flush; the night's step commits."""

import asyncio
import contextlib
import logging
import math
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from datetime import datetime as _stamp  # `datetime` itself is patched by clock tests
from typing import Any

import httpx
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.jobsearch import adapters, ats, off_turn, posting_link
from app.jobsearch.fetch import groups, host_stops
from app.jobsearch.fetch.fault import own_trouble
from app.jobsearch.fetch.polite import Fetcher, Refused, Rested, RobotsRefused, timeup
from app.jobsearch.gating import employer_screen, title_screen
from app.jobsearch.gating.place_screen import PlaceScreen
from app.jobsearch.models import Employer, JobPosting
from app.jobsearch.postings import board_log, read_progress
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import text as role_text
from app.jobsearch.profile import store as profile_store
from app.jobsearch.profile.schema import SITE_READ_PAGES, Settings
from app.jobsearch.states import FetchKind
from app.jobsearch.work import clock as time_clock
from app.jobsearch.work import functions, hours, queue
from app.sites import added, avoid, recipes, refusals, robots_refused, search_fill, skills
from app.sites.models import BY_APP, SEARCH, Site, SiteRecipe, SiteSkill, read_is

log = logging.getLogger(__name__)

#: The ways a read is known to fail; anything else is a recipe doing something unforeseen, which is logged.
EXPECTED = (Refused, skills.SkillError, adapters.AdapterError, httpx.HTTPError, ValueError)

#: The recipe kinds the night runs: `browser` is the browser's to run.
RUNNABLE = ("adapter", "request", "list_page", "embedded", "page", "html")
#: The kinds a project learns for a site, as opposed to a known job system's adapter.
LEARNED = ("request", "list_page", "embedded", "page", "html")
#: What a failed read of a live recipe's site is when the site refused it (`recipes.blocked`): the site rests.
BLOCKED = "blocked"
#: A blocked read that robots.txt asked for: the site rests as for any stop, but nothing was read, so the night counts
#: it failed and `sites.try_read` never answers "read" for it. robots.txt is still honoured: no request was made.
ROBOTS = "robots"
#: What a failed read is when the app's own trouble failed it (a busy database, a lock wait, the night's clock, a
#: connection of ours that dropped): no answer of the site's, so nothing is judged, nothing is retired, no re-record
#: is asked, and the site is left unread for the next read.
OWN = "own"
#: What a read counts, as `postings.refresh` does; `unread` is the boards the night's time ran out before it began (or
#: before a posting of it was read), and `cut` the ones it ran out in the middle of (docs/PRD.md 28.17).
COUNTS = ("employers", "failed", "seen", "new", "closed", "reopened", "unread", "cut", "rested")


@dataclass
class SiteRead:
    """One site to read tonight: the site, the version of its skill in force and, when the site is an employer's, the
    employer."""

    site: Site
    skill: SiteSkill | SiteRecipe  # a live recipe (`browser/recipes/live.py`) reads its site in place of any skill
    employer: Employer | None
    #: The read group the site is in (`fetch/groups.py`): its job system's, else its host. Set by `plan`;
    #: empty: its host.
    group: str = ""
    #: The class name of the error that ended its read, told with its fault (`where.retire_broken` reads it).
    exc: str = ""

    @property
    def group_key(self) -> str:
        return self.group or groups.key_of(avoid.host_of(self.site.url))

    @property
    def source_id(self) -> uuid.UUID:
        """What the postings' `employer_id` holds: the employer, else the site (as the browser reader does)."""
        return self.employer.id if self.employer is not None else self.site.id

    @property
    def name(self) -> str:
        return self.employer.name if self.employer is not None else (
            (self.site.label or "").strip() or avoid.host_of(self.site.url) or self.site.url)

    @property
    def system(self) -> str:
        """What the postings' `ats` holds (`ats.OWN_SITE`, `ats.JOB_SITE`)."""
        return ats.OWN_SITE if self.employer is not None else ats.JOB_SITE


def kind_of(skill: SiteSkill | SiteRecipe | None) -> str | None:
    return (skill.recipe or {}).get("kind") if skill is not None else None


async def plan(session: AsyncSession, owner: str, watched: list[Employer]) -> tuple[list[Employer], list[SiteRead]]:
    """Split tonight's read. `watched` are the employers whose site is on and readable. Returns the employers the
    built-in read reads (all of them but those whose site is read by its learned skill) and the sites to read by their
    skill (see the module's docstring for who is left out)."""
    # A site whose skill is the reader of a job system the night does not read, or whose read route robots.txt refuses
    # (`robots_refused`), loses it: its employer's own page is learned, and its board is not asked for every night.
    from app.sites import where

    watching = {e.id for e in watched}  # the employers whose own board the night reads (read_set.employers)
    refused = await robots_refused.systems(session, owner)
    await where.retire_unread_adapters(session, owner, refused)
    refused_hosts = await robots_refused.hosts(session, owner)  # a per-tenant board host holds that board alone
    watched = [e for e in watched if e.ats not in refused and not (
        refused_hosts and robots_refused.read_host(e.ats or "", e.board) in refused_hosts)]
    # The owner's rule: a live recipe is THE reader of its site.
    live = {r.site_id: r for r in (await session.scalars(select(SiteRecipe).where(
        SiteRecipe.owner == owner, SiteRecipe.site_id.is_not(None), SiteRecipe.retired_at.is_(None),
        SiteRecipe.state == "live").order_by(SiteRecipe.version))).all()}
    sites = list((await session.scalars(
        select(Site).where(Site.owner == owner, Site.list_name == SEARCH, Site.on.is_(True),
                           or_(read_is(BY_APP), Site.id.in_(list(live))))
        .order_by(Site.created_at, Site.url))).all())
    current: dict[uuid.UUID, SiteSkill | SiteRecipe] = {}
    if sites:
        for skill in (await session.scalars(
            select(SiteSkill).where(SiteSkill.site_id.in_([s.id for s in sites]), SiteSkill.retired_at.is_(None))
            .order_by(SiteSkill.version))).all():
            current[skill.site_id] = skill  # the newest version last wins, as `skills.current_skill` has it
    employer_ids = [s.employer_id for s in sites if s.employer_id is not None]
    employers = {e.id: e for e in (await session.scalars(
        select(Employer).where(Employer.owner == owner, Employer.id.in_(employer_ids)))).all()} if employer_ids else {}
    reads: list[SiteRead] = []
    taken: set[uuid.UUID] = set()
    for site in sites:
        skill = live.get(site.id) or current.get(site.id)
        employer = employers.get(site.employer_id) if site.employer_id is not None else None
        # An employer's site whose skill is an adapter is the built-in read's alone: the employer's own job system
        # decides what is read (`resolve.forget` lets a gone board go), never the recipe.
        if kind_of(skill) not in (LEARNED if employer is not None else RUNNABLE):
            continue
        if employer is not None and (employer.gated or employer.id in taken):  # never a gated employer, or one twice
            continue
        if employer is not None and employer.id not in watching and not isinstance(skill, SiteRecipe):
            continue  # a job system switched off (or a site not read) is not read by a learned skill either; a live
            #           recipe is the site's reader whatever the job system says (the owner, 2026-12-07)
        if employer is not None:
            taken.add(employer.id)
        system = await where.adapter_system(session, site)
        reads.append(SiteRead(site, skill, employer, groups.group_of(system, avoid.host_of(site.url))))
    learned = {r.employer.id for r in reads if r.employer is not None}
    return [e for e in watched if e.id not in learned], reads


def last_begun(item: SiteRead) -> datetime | None:
    """When a recipe site's read last began: the newest stamped entry of its live recipe's health (`recipe_live.settle`
    writes one for each read that began). None for a site never read, or whose skill keeps no health."""
    for entry in reversed(list(getattr(item.skill, "health", None) or [])):
        try:
            at = _stamp.fromisoformat(str(entry.get("at")))
        except ValueError:
            continue
        return at if at.tzinfo else at.replace(tzinfo=UTC)
    return None


def nights_unread(item: SiteRead, now: datetime) -> float:
    """How many owner days since the site was last read (`inf` for one never read): an employer's by its board's last
    read, a recipe site's by its live recipe's last begun read. The order (`ordered`) and the board's record
    (`refresh`) take their days unread from this one figure (PRD 28.17, 28.17a)."""
    if item.employer is not None:
        return postings.nights_unread(item.employer, now)
    last = last_begun(item) if hasattr(item.skill, "health") else None
    return float("inf") if last is None else float(max((hours.day_of(now) - hours.day_of(last)).days, 0))


def ordered(night: groups.Night, reads: list[SiteRead]) -> list[SiteRead]:
    """Tonight's order of the reads: the groups in the night's own order (`Night.sequence`) and each group's sites in
    the night's own order (`Night.order`), both drawn anew each night (the same all night), what was left unread (an
    employer not read since last night) first."""
    by_group: dict[str, list[SiteRead]] = {}
    for item in reads:
        by_group.setdefault(item.group_key, []).append(item)

    now = datetime.now(UTC)

    def unread(i: SiteRead) -> bool:
        if i.employer is not None:
            return i.employer.fetched_at is None
        # A recipe site has no employer row: its last begun read is the newest entry of its live recipe's health. One
        # whose last read is older than yesterday was not begun yesterday (the day ran out), so it goes first today.
        if not hasattr(i.skill, "health"):
            return False  # a skill keeps no health: it was never counted as left unread
        last = last_begun(i)
        return last is None or hours.day_of(last) < hours.day_of(now) - timedelta(days=1)

    def nights(i: SiteRead) -> float:
        return nights_unread(i, now)

    return [item for group in night.sequence(by_group, lambda g: any(unread(i) for i in by_group[g]))
            for item in night.order(group, by_group[group], unread, nights)]


def _unjudged(error: str | None, listing: Any, fetch: Any) -> bool:
    """Whether a read ended short for a reason that says nothing of the site's recipe: the night's time ran out, or a
    refusal ended it after rows were listed (2.58.1, PRD 28.20; the host's stop is recorded already). What it read is
    kept, never judged against the recipe's recent median, so a refused night is no bad night for its size."""
    return error is None and listing is not None and listing.truncated and (
        postings.ran_out(fetch, listing) or bool(getattr(listing, "refused", False)))


def _share_cut(error: str | None, listing: Any) -> bool:
    """Whether a page read stopped at the board's own share of the night's time with the night itself still running
    (`page_run.SHARE_RAN_OUT`): it says nothing of the recipe, so what it read is kept and it is never judged against
    the recipe's recent median, nor counted a bad night (2.58.5, the owner, 2026-12-08; PRD 29.x)."""
    from app.jobsearch.browser.recipes import page_run  # here: it reaches back to this module's callers

    return error is None and listing is not None and bool(listing.truncated) and (
        page_run.SHARE_RAN_OUT in (getattr(listing, "note", None) or ""))


def fault_kind(exc: Exception) -> str:
    """Which kind of failed read this is (`postings.fault_kind`): the runner's own error carries the status the site
    answered with, as the adapters' do."""
    if isinstance(exc, skills.SkillError):
        return postings.fault_kind(adapters.AdapterError(str(exc), exc.status))
    return postings.fault_kind(exc)


async def _page_read(item: SiteRead, terms: list[str], search: search_fill.Search | None = None,
                     first_page: bool = False, limits: Settings | None = None,
                     allowed: Callable[[], float | None] | None = None, title_words: frozenset[str] = frozenset(),
                     screen: "employer_screen.ReadEmployers | None" = None,
                     place_screen: PlaceScreen | None = None):
    """A page recipe's read: the page browser, the owner's terms typed in the site's search box and, when the recipe
    has a place box, each of the owner's places beside them. `allowed` says how many seconds the site may take once it
    has its turn at the browser (its share of the night left, `Night.seconds_for`). A site whose turn at the browser did
    not come before the night's time ran out is `NOT_BEGUN`, as a site the clock stopped at the gate is (docs/PRD.md
    28.17). Read in one visit (the owner, 2026-11-24): each results page's rows that survive the title screen and whose
    posting the index holds no text of are opened in tabs of the page browser and read (`visit.Visit`), their text
    stored with the board's one write, never with a tab open. A row of an employer whose own board the night reads
    (`screen`, the employer screen, given for a job board) is not opened, nor a row whose place the owner's place rule
    clearly rules out (`place_screen`). Not on the owner's try of a site
    (`first_page`)."""
    from app.jobsearch.browser.recipes import page_run as page_recipe
    from app.jobsearch.browser.recipes import visit

    recipe = skills.parse_page(item.skill.recipe)
    one_visit = None if first_page or not recipe.text else visit.Visit(
        title_words, _known_text(item.site.owner, item.source_id, item.site.url), screen=screen,
        place_screen=place_screen,
        employer8=board_log.employer8(item.source_id), host=board_log.host_of(item.site.url), group=item.group_key)
    if one_visit is not None:  # a tab that gave no text is not opened again inside the retry days (2.58.1)
        one_visit.tried_lately = _tried_lately(item.site.owner, item.source_id, item.site.url)
        one_visit.mark_tried = _mark_tried(item.site.owner, item.source_id, item.site.url)
    try:
        return await page_recipe.run(recipe, terms,
                                     places=list(search.places) if search is not None else None,
                                     first_page=first_page, seconds=allowed, visit=one_visit,
                                     **_page_limits(limits))
    except page_recipe.NotBegun:
        return postings.NOT_BEGUN


def _forms(ext_ids: list[str], link: str | None) -> dict[str, list[str]]:
    """The index's own form of each id (`posting_link.ext_form`: the dropped parameters gone), with the ids the visit
    holds under each, so the index is asked in its form and the answer mapped back (deep review 2, item 5)."""
    forms: dict[str, list[str]] = {}
    for ext_id in ext_ids:
        forms.setdefault(posting_link.ext_form(ext_id, link), []).append(ext_id)
    return forms


def _tried_lately(
    owner: str, source_id: uuid.UUID, link: str | None = None,
) -> Callable[[list[str]], Awaitable[set[str]]]:
    """Which of a board's postings a text was tried for lately and none came (`detail_at` inside
    `postings.DETAIL_RETRY_DAYS`), read on a reader's session closed before any tab is opened. `link` is the board's
    address, as for `_known_text`."""

    async def tried(ext_ids: list[str]) -> set[str]:
        forms = _forms(ext_ids, link)
        since = _stamp.now(UTC) - timedelta(days=postings.DETAIL_RETRY_DAYS)
        async with db.read_session_factory()() as reader:
            held = set((await reader.scalars(select(JobPosting.ext_id).where(
                JobPosting.owner == owner, JobPosting.employer_id == source_id, JobPosting.ext_id.in_(list(forms)),
                JobPosting.detail_at > since, ~role_text.posting_has_text_sql()))).all())
        return {ext_id for form in held for ext_id in forms.get(form, ())}

    return tried


def _mark_tried(
    owner: str, source_id: uuid.UUID, link: str | None = None,
) -> Callable[[list[str]], Awaitable[None]]:
    """Stamp (`detail_at`) the board's postings whose tab gave no text, once no tab is open. A posting the index does
    not hold yet has no row to stamp; it is stamped on a later read."""

    async def mark(ext_ids: list[str]) -> None:
        forms = list(_forms(ext_ids, link))
        async with db.session_factory()() as session:
            with queue.exempt("a text tried and not read moves no role: the retry to-do beside it is its only ask"):
                await session.execute(update(JobPosting).where(
                    JobPosting.owner == owner, JobPosting.employer_id == source_id, JobPosting.ext_id.in_(forms),
                    ~role_text.posting_has_text_sql()).values(detail_at=_stamp.now(UTC))
                    .execution_options(synchronize_session=False))
            postings._retry_when_due(session, {owner})  # the to-do that tries them again when the days are up
            await session.commit()

    return mark


def _known_text(
    owner: str, source_id: uuid.UUID, link: str | None = None,
) -> Callable[[list[str]], Awaitable[set[str]]]:
    """Which of a board's postings the index holds text of (`visit.Visit.known_text`): a read of a reader's session that
    is closed before any tab is opened, so no transaction is open while one is. `link` is the board's address,
    which says the host a path-form id (a page recipe's) belongs to, as the index's own form of it is made."""

    async def known(ext_ids: list[str]) -> set[str]:
        forms = _forms(ext_ids, link)
        async with db.read_session_factory()() as reader:
            held = set((await reader.scalars(select(JobPosting.ext_id).where(
                JobPosting.owner == owner, JobPosting.employer_id == source_id, JobPosting.ext_id.in_(list(forms)),
                role_text.posting_has_text_sql()))).all())
        return {ext_id for form in held for ext_id in forms.get(form, ())}

    return known


def _page_limits(limits: Settings | None) -> dict:
    """What a page read is held to: the owner's most pages for one site (the profile's Settings, read once for the
    night); none given: the defaults of `run`. Its time is its share of the night (`_read`), no limit of its own."""
    if limits is None:
        return {}
    return {"most_pages": limits.site_read_pages}


def _blanks_of(item: SiteRead) -> bool:
    """Whether the site's recipe is a request recipe with search blanks: one the owner's Search settings fill."""
    recipe = getattr(item.skill, "recipe", None)
    if kind_of(item.skill) != "request" or not isinstance(recipe, dict):
        return False
    try:
        parsed = skills.parse_recipe(recipe)
    except ValueError:
        return False
    return isinstance(parsed, skills.RequestRecipe) and bool(parsed.blanks())


def _searches(item: SiteRead) -> bool:
    """Whether the site's recipe is filled with the owner's Search settings when it is read: a request recipe with
    blanks, an html recipe with a `search_url` or `fragment_url`, a page recipe with a place box."""
    if _blanks_of(item):
        return True
    recipe = getattr(item.skill, "recipe", None)
    return isinstance(recipe, dict) and (
        (recipe.get("kind") == "html" and bool(recipe.get("search_url") or recipe.get("fragment_url")))
        or (recipe.get("kind") == "page" and bool(recipe.get("place"))))


async def _read(fetch: Fetcher, item: SiteRead, gate: asyncio.Semaphore, terms: list[str] | None = None,
                search: search_fill.Search | None = None, night: groups.Night | None = None,
                limits: Settings | None = None, title_words: frozenset[str] = frozenset(),
                screen: "employer_screen.ReadEmployers | None" = None,
                clock: dict[uuid.UUID, board_log.Clock] | None = None, place_screen: PlaceScreen | None = None):
    """One site's read (`_read_site`), with its clock kept for the night log (`clock`, by the site's id). A site left
    unread says why in the fourth place of the result (`board_log.NOT_BEGUN_REASONS`)."""
    clk = clock.setdefault(item.source_id, board_log.Clock()) if clock is not None else None
    outcome = "failed"
    with functions.doing(functions.READING_SITES, item=str(getattr(item, "source_id", ""))[:8]) as acc:
        try:
            result = await _read_site(fetch, item, gate, terms, search, night, limits, title_words, screen, clk,
                                      place_screen)
            postings.mark_end(fetch, result)
            outcome = functions.board_outcome(result, postings.NOT_BEGUN)
            return result
        finally:
            if clk is not None:
                clk.stop()
            if acc is not None:
                got = acc.close(outcome)
                if clk is not None:
                    vars(clk)["cost"] = got  # the board.read line carries it: kb, loads, reqs, outcome


async def _read_site(fetch: Fetcher, item: SiteRead, gate: asyncio.Semaphore, terms: list[str] | None,
                     search: search_fill.Search | None, night: groups.Night | None, limits: Settings | None,
                     title_words: frozenset[str], screen: "employer_screen.ReadEmployers | None",
                     clk: board_log.Clock | None, place_screen: PlaceScreen | None = None):
    # A site the night's end has passed takes no turn and no place (found live, 2026-11-29: a part still queued for
    # turns half an hour after the night's end); one whose turn does not come before the end is not begun either.
    why = None if timeup(fetch) else host_stops.stopped_reason(item.site.url)
    if timeup(fetch) or why:  # rested or stopped, or the night is over: left unread at once, no turn taken
        if night is not None:
            night.done(str(item.source_id))
        return item, postings.NOT_BEGUN, why, ("rest" if host_stops.is_rest(why) else "stop") if why else "timeup"
    turn = (night.turn(item.group_key, str(item.source_id), deadline=getattr(fetch, "deadline", None))
            if night is not None else contextlib.nullcontext())
    try:
        async with turn, gate:
            if clk is not None:
                clk.turn()
                clk.share = night.seconds_for(str(item.source_id)) if night is not None else None
            try:
                return await _read_one(fetch, item, terms, search, night, limits, title_words, screen, place_screen)
            finally:
                if night is not None:
                    night.done(str(item.source_id))  # what is left of the night is divided among the others
    except groups.TurnTimeUp:
        if night is not None:
            night.done(str(item.source_id))
        return item, postings.NOT_BEGUN, None, "timeup"


async def _read_one(*args: Any, **kwargs: Any):
    """One site's read, once it has its turn (`_read`), in one time span of the night's ledger (`work/clock.py`)."""
    with time_clock.span(functions.READING_SITES):
        return await _do_read_one(*args, **kwargs)


async def _do_read_one(fetch: Fetcher, item: SiteRead, terms: list[str] | None, search: search_fill.Search | None,
                       night: groups.Night | None, limits: Settings | None, title_words: frozenset[str] = frozenset(),
                       screen: "employer_screen.ReadEmployers | None" = None, place_screen: PlaceScreen | None = None):
    """One site's read, once it has its turn (`_read`). A page recipe's board is read in one visit
    (`browser/recipes/visit.py`): `title_words` are the title screen's, `screen` the employer screen's set."""
    if timeup(fetch):  # the night's read ran out of time before this site was begun: it waits for the next read
        return item, postings.NOT_BEGUN, None, "timeup"
    if added.avoids_now(avoid.host_of(item.site.url)):  # an added site's terms ask not to be read at this hour
        return item, postings.NOT_BEGUN, None, "quiet_hours"
    from app.jobsearch.browser import code as bc  # here: the browser's modules reach back to this one's callers
    try:
        if search is not None:  # the date window is this site's: from when it was last read well
            search = replace(search, since=search_fill.last_good_read(getattr(item.skill, "health", None)))
        if kind_of(item.skill) == "page":
            first = getattr(fetch, "first_page_only", False) is True
            site = str(item.source_id)
            listing = await _page_read(item, terms or [], search, first, limits,
                                       (lambda: night.seconds_for(site)) if night is not None else None,
                                       title_words, screen if item.employer is None else None, place_screen)
            if night is not None and listing is not postings.NOT_BEGUN:  # tomorrow's plan is made of these
                night.pacer(item.group_key).done += int(getattr(listing, "requests", 0) or 0)
            return item, listing, None, "browser" if listing is postings.NOT_BEGUN else None
        if search is not None and not search.phrases and _blanks_of(item):
            return item, postings.NOT_BEGUN, None, "no_terms"  # it searches the owner's titles, none yet
        pages = SITE_READ_PAGES if limits is None else limits.site_read_pages
        return item, await skills.run_recipe(fetch, item.skill.recipe, search=search, most_pages=pages), None, None
    except Rested as exc:  # the host or its job system rests to the next off hours (PRD 28.5a): left unread
        return item, postings.NOT_BEGUN, str(exc), "rest"
    except bc.BrowserUnavailable as exc:  # the page browser is not there (or a page crashed it): ours, not the site's
        return item, postings.NOT_BEGUN, str(exc) or exc.__class__.__name__, "browser"
    except Exception as exc:  # a recipe is data the scout wrote: whatever it does, the night's read goes on
        if not isinstance(exc, EXPECTED):
            log.warning("reading %s by its skill failed unexpectedly", item.name, exc_info=True)
        if own_trouble(exc) or (isinstance(item.skill, SiteRecipe) and isinstance(
                exc, httpx.TransportError)):  # the app's own trouble says nothing of the site or its skill
            return item, None, str(exc) or exc.__class__.__name__, OWN
        if isinstance(item.skill, SiteRecipe) and recipes.blocked(exc):
            # a stop, not a broken recipe
            why = str(exc) or exc.__class__.__name__
            return item, None, why, ROBOTS if isinstance(exc, RobotsRefused) else BLOCKED
        item.exc = type(exc).__name__
        return item, None, str(exc) or exc.__class__.__name__, fault_kind(exc)


def _in_place(listing, place_screen: PlaceScreen | None):
    """The listing as the detail requests see it: without the rows whose place the owner's place rule clearly rules out,
    so none of the night's detail requests (`Settings.details_a_night`) goes to a posting the intake gate stops anyway
    (the postings are the listing's own, so a text read lands on them; deep review 2, item 29)."""
    if place_screen is None or listing is None:
        return listing
    return replace(listing, postings=[p for p in listing.postings if not place_screen.fails(p.get("location"), None)])


async def _open_postings(session: AsyncSession, owner: str, source_id: uuid.UUID) -> int:
    return int(await session.scalar(select(func.count()).select_from(JobPosting).where(
        JobPosting.owner == owner, JobPosting.employer_id == source_id, JobPosting.closed_at.is_(None))) or 0)


async def refresh(session: AsyncSession, owner: str, fetch: Fetcher, reads: list[SiteRead],
                  now: datetime | None = None, into: dict | None = None) -> dict:
    """Read each site by its skill and bring the index up to date. Returns what `postings.refresh` returns (a site read
    counts as a board read), with each fault carrying the `site_id` too: the site is what loses its skill. `into`, when
    given, is filled with the live `counts`, `faults` and `rests`, so a caller that sees the read fail keeps them."""
    now = now or datetime.now(UTC)
    gate = asyncio.Semaphore(postings.READ_AT_ONCE)
    await read_progress.set_part(session, "skilled", len(reads))
    already = await read_progress.sites_done()  # a read taken up after a restart skips the sites it finished
    total = len(reads)
    reads = [r for r in reads if str(r.source_id) not in already]
    finished: list[uuid.UUID] = []
    counts = {"employers": total, "failed": 0, "seen": 0, "new": 0, "closed": 0, "reopened": 0, "unread": 0,
              "cut": 0, "rested": 0}
    rests: dict[str, None] = {}  # why each site left unread by a rest was, each said once
    faults: list[tuple[int, dict]] = []  # with the site's place, so they are told in the order the sites are
    if into is not None:
        into.update(counts=counts, faults=faults, rests=rests)
    # Why a live recipe's night was bad or blocked. Told beside the faults, never as one: a fault retires a skill
    # (`where.retire_broken`), and a live recipe is judged on its own health instead (`recipe_live.settle`).
    reasons: list[dict] = []

    def fault(place: int, item: SiteRead, why: str, kind: str) -> None:
        faults.append((place, {"employer": item.name, "employer_id": str(item.employer.id) if item.employer else None,
                               "site_id": str(item.site.id), "why": why, "kind": kind,
                               **({"exc": item.exc} if item.exc else {})}))

    tonight = await groups.begin(session, owner, now, [r.group_key for r in reads])
    for r in reads:  # the night's plan: the time left is divided among these by what last night's reads took
        tonight.add(str(r.source_id), r.group_key, "page" if kind_of(r.skill) == "page" else r.group_key)
    reads = ordered(tonight, reads)
    terms: list[str] = []
    if any(kind_of(r.skill) == "page" for r in reads):  # the owner's own target terms, typed where a page needs them
        from app.jobsearch.browser.recipes import page_run as page_recipe

        terms = await page_recipe.terms_of(session, owner)
    profile = await profile_store.current(session, owner)
    limits = profile.settings  # the owner's limits on one site's read
    title_words = title_screen.for_criteria(profile.criteria)  # the title screen's words
    place_screen = PlaceScreen.of(profile)  # the owner's place rule, asked of a results row before a tab opens
    read_employers = await employer_screen.read_employers(session, owner, now=now)  # the employer screen's set
    search: search_fill.Search | None = None
    if any(_searches(r) for r in reads):  # the owner's titles and places, read once for the night: never stored
        search = await search_fill.read(session, owner)
    # each site's days unread and place in tonight's order, as the day's order drew it: the record of its read
    # (`js_board_reads`, PRD 28.17a), the same figures an employer board's read records
    seats = await board_log.seats(session, owner, hours.day_of(now))
    placed: dict[uuid.UUID, tuple[float | None, int]] = {}
    for item in reads:
        days, g = nights_unread(item, now), item.group_key
        placed[item.source_id] = (None if math.isinf(days) else days, seats[g])
        seats[g] += 1
    told = board_log.Reads(dict(Counter(r.group_key for r in reads)), placed, hours.day_of(now))
    clocks: dict[uuid.UUID, board_log.Clock] = {}

    async def checkpoint() -> None:
        # Each site is noted as it ends (the sites read, the counts so far, the requests made), so a read that is
        # killed in the next one has lost at most that one. Its line in the night log is written here, once saved.
        told.settle(counts, faults)
        await board_log.save(session, owner, told.take())
        await read_progress.note_sites(session, finished)
        await tonight.save_requests(session, owner)

    pause_ends: list[datetime] = []  # when the pause of each site left unread by a first refusal is over
    # Each site is saved once it is written (`finished_first` releases the session before each wait), never held while
    # the others are read.
    async for place, (item, listing, error, kind) in postings.finished_first(
            [_read(fetch, item, gate, terms, search, tonight, limits, title_words, read_employers, clocks,
                   place_screen)
             for item in reads], session, until=getattr(fetch, "deadline", None),
            cut=lambda place: (reads[place], postings.NOT_BEGUN, None, "timeup"), after=checkpoint):
        if listing is postings.NOT_BEGUN:  # the night's time ran out before it was begun (`_read`); nothing changes
            told.not_begun(item.group_key, kind)
            counts["unread"] += 1
            if kind == "stop" and (ends := host_stops.stop_ends(item.site.url)) is not None:
                pause_ends.append(ends)  # a pause that ends: the schedule starts the read again then (`ReadBoards`)
            if error:  # a rest left it unread: said in the night's summary, no fault, no refusal
                counts["rested"] += 1
                rests[error] = None
            continue
        # A read the night's time cut short (it is partial and the time is out, not a repeated page) says nothing of the
        # site: what it read is kept, but never judged against the recipe's recent median, and one that ended before it
        # read a posting is no board that answered none. It is a site not read, as one not begun is (docs/PRD.md 28.17).
        if kind == OWN:  # the app's own failure: the site is left unread, judged nowhere, and read again next time
            told.not_begun(item.group_key, "busy")
            counts["unread"] += 1
            continue
        cut = _unjudged(error, listing, fetch)
        # a read stopped at its board's own share with no posting is no read either: it goes first next time (2.58.5)
        if listing is not None and not listing.postings and (cut or (
                isinstance(item.skill, SiteRecipe) and _share_cut(error, listing))):
            told.not_begun(item.group_key, "timeup")
            counts["unread"] += 1
            continue
        told.begin(group=item.group_key, ident=item.source_id, name=item.name, system=item.system or item.group_key,
                   host=board_log.host_of(item.site.url),
                   reader=f"recipe:{kind_of(item.skill)}:{item.skill.id}", listing=listing, error=error,
                   counts=counts, faults=faults, clock=clocks.pop(item.source_id, None),
                   timed_out=postings.ran_out(fetch, listing))
        if not cut:  # a board the block's end cut short goes on in the day's next block, not noted as read
            finished.append(item.source_id)
        employer = item.employer
        if employer is not None:
            employer.fetched_at = now
        if isinstance(item.skill, SiteRecipe) and not cut and _share_cut(error, listing):
            pass  # stopped at its own share: stored below, not judged (a short read is no bad night)
        elif isinstance(item.skill, SiteRecipe) and not cut:
            # A live recipe is the site's reader (the owner, 2026-10-22): its night is judged on its own health, and
            # two bad nights in a row make it stale (the browser covers) and ask a re-record. It never retires a skill.
            from app.jobsearch.browser.recipes import live as recipe_live

            rows = len(listing.postings) if listing is not None else 0
            details = await recipe_live.with_details(session, fetch, item.skill, _in_place(listing, place_screen),
                                                    item.source_id, limits.details_a_night, title_words,
                                                    read_employers if employer is None else None) if (
                error is None and rows) else 0
            night = {"rows": rows, "stats": recipes.quality(listing.postings) if listing is not None else None,
                     "error": error, "blocked": kind in (BLOCKED, ROBOTS), "details": details,
                     "requests": fetch.requests,
                     "empty": listing is not None and refusals.said(listing)}
            word = await recipe_live.settle(session, item.skill, item.site, night, now)
            if word != "ok":
                said = (error or (item.skill.health or [{}])[-1].get("why") or str(word))[:500]
                reasons.append({"site_id": str(item.site.id), "why": said})
                counts["failed"] += word != "blocked" or kind == ROBOTS
                told.said(said)
                await session.flush()
                if error is not None or listing is None or not listing.postings or word == "blocked":
                    continue
                # A night judged bad for its size alone (a read that came back far under the median, a field filled
                # for too few) still read postings, texts among them: they are stored below, never dropped with the
                # judgement (2.54.4, PRD 28.20).
        elif error is not None:
            counts["failed"] += 1
            if employer is not None:
                employer.fetch_ok, employer.fetch_note, employer.fetch_kind = False, error[:500], kind
            fault(place, item, error[:500], kind)
            continue
        assert listing is not None  # no error: the read answered
        # The board is saved a slice at a time (`store`: each slice is committed), so what the site's
        # recipe and employer wrote above is committed first (`recipe_live.settle` has written what it needs) and the
        # baseline is counted with no turn held. The fault unit is the slice, as in `postings.refresh`: a failed slice
        # is logged, the slices before it stay, and the next read fills the rest.
        await db.release_if_free(session)
        if employer is not None:
            before = employer.open_roles
        else:
            async with off_turn.reading(session) as reader:
                before = await _open_postings(reader, owner, item.source_id)
        name, saved = item.name, (dict(counts), len(faults))
        # Only an employer's record says its last read was empty too; a job site's postings stay open until a read
        # that sees roles replaces them.
        again = employer is not None and postings.was_empty(employer)
        try:
            after = await postings.store(
                session, owner, listing, source_id=item.source_id, ats_name=item.system, company=item.name, now=now,
                counts=counts, company_from_postings=employer is None,
                reader=f"recipe:{kind_of(item.skill)}:{item.skill.id}", reader_version=item.skill.version)
            async with session.begin_nested():
                # It had roles and answered none: a fault, as in postings.refresh. Unless the site said there is nothing
                # (an empty results page, `sites/refusals.py`): that is its answer, and no bad read.
                emptied = (bool(before) or again) and after == 0 and not refusals.said(listing)
                if emptied:
                    note = postings.empty_note(before)
                    fault(place, item, note, FetchKind.EMPTY)
                else:
                    note = listing.note or ("stopped before the last page" if listing.truncated else None)
                    if cut and postings.ran_out(fetch, listing):  # cut by the night's time, not a repeat or refusal
                        counts["cut"] += 1
                if employer is not None:
                    employer.fetch_ok, employer.fetch_note = not emptied, note
                    employer.fetch_kind = FetchKind.EMPTY if emptied else None
                    if not emptied or again:  # a first empty read closed nothing: the roles it had are the baseline
                        employer.open_roles = after
                await session.flush()
        except Exception as exc:
            log.exception("saving the site %s failed; the slice it failed in is rolled back, the slices before it stay "
                          "saved, and the other sites go on", name)
            counts["failed"], counts["cut"] = saved[0]["failed"], saved[0]["cut"]
            del faults[saved[1]:]
            if own_trouble(exc):  # a busy moment, not a bad board: never noted as read, read again
                if item.source_id in finished:
                    finished.remove(item.source_id)
                counts["unread"] += 1
                continue
            counts["failed"] += 1
            fault(place, item, f"saving its board failed: {type(exc).__name__}: {exc}"[:500], "failed")
    told.settle(counts, faults)  # the last site's line, if the loop's last checkpoint did not write it
    await board_log.save(session, owner, told.take())
    told.lines("deadline" if timeup(fetch) else "complete")
    await read_progress.note_sites(session, finished)
    await tonight.save(session, owner)
    if pause_ends:  # the run says when to start the read again (`ReadBoards.starts_again`)
        await read_progress.note_pause_end(session, min(pause_ends))
    return {**counts, "faults": [told for _, told in sorted(faults, key=lambda f: f[0])],
            "reasons": reasons, "rests": list(rests), "requests": fetch.requests}


def combine(first: dict, second: dict) -> dict:
    """Two reads' results as one night's: the counts added, the faults joined."""
    return {**{k: first.get(k, 0) + second.get(k, 0) for k in COUNTS},
            "faults": [*first.get("faults", []), *second.get("faults", [])],
            "rests": list(dict.fromkeys([*first.get("rests", []), *second.get("rests", [])])),
            "requests": max(first.get("requests", 0), second.get("requests", 0))}
