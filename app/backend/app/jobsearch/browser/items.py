"""The browser's work, as a queue of small items the app owns (the owner 2026-10-16).

Code handles everything it can (job-system feeds, employer pages, text from job systems); the browser handles the
rest. Its work is five kinds of item (`BrowserItem`), made from the roles and sites as they stand (`refresh`):

- `source`: find a board role's original posting (the employer's page or job system, or the listing for an Easy Apply);
- `read`: get a posting's whole text from its known address (also Go's check that a Ready to apply role's posting is
  still open, where code could not read it: `go_checks.py`, ahead of the rest, for `go_checks.BROWSER_LIFE`);
- `scan`: read one site's new listings, following its runbook, every `scan_again_hours`;
- `map`: the Pathfinder writes or rewrites a site's runbook;
- `listing`: the app's own code alone opens a followed board's role's posting page in its own browser and keeps the
  text for the stage, the gates and the rank, and the work-mode chip (the board's `capture.keep`, docs/PRD.md 48.14):
  never the role's description, and no session takes one, so each outcome is a result the code hands back itself
  (`browser/code.py` `listing_by_code`, `handback._listing`): `text`, `gone`, `unreadable` (no whole text, no raw copy:
  three daily tries, then the role keeps the reason on its card and stays in Followup needed) or `blocked` (a check or a
  refusal stops the board; a slow-down or a sign-in page rests it, with no try used).

A worker never receives a plan. A session of the pool asks for the next item (`next_item`, the door's
`browser.next_item`), does it in its own tab, hands back what came of it (`hand_back`) and asks again, one item at a
time, until there is nothing it can take now; then it ends. The browser worker (`browser_reader`) takes `source`,
`read` and `scan` items, in that order, and a session that started on role work never takes a scan (nor the other way
round); the Pathfinder takes `map` items.

Leases, not claims. Taking an item leases it for `LEASE`; every call of the session that holds it renews the lease
(`touch`: a hand-in, a `browser.heartbeat`, the hand-back). A lease that runs out returns the item, logged as
`no_result` (`expire`, looked at whenever the queue is read: no sweep, no test of whether the session lives). Pausing
a session ending returns that session's items at once (`release_session`). Pausing a kind, the agents or the
mission, or peak hours, lets a worker finish the item it holds; the door then tells it to stop.

Time boxes, not a session cap (the owner, 2026-10-16). A session's lease of an item carries `due_by`: the item's time
box (`pace.timebox`) by kind (source and read 5 minutes, scan 15 until the owner sets others; a map none). An item a
live session holds past it is handed back for it as timed out (`_time_out`, in `expire`): `not_found` or `unreadable`,
retried after the owner's `unreadable_retry_hours` like any, a scan ended as it stands. A result the session hands back
before anything timed
the item out is still taken.

Code first (`browser/code.py`). Every `read` and every `source` (`takeable.code_first`; a `source` on any job board's
listing: where its Apply leads, `browser/apply_click.py`) is tried by the app's own code before any session, while its
code-first worker runs (`code_running`): it leases the item (`code_take`) under the same pace, and hands back
what it settled, or passes the item on with nothing used (`code_pass_on`). Until then no
session is given it (`takeable.ask`). A retry clears `code_at`, so code tries first again.

The pace lives here, per registrable domain (`BrowserDomain`), shared by every worker: one worker on a domain at a
time (no item is leased on a domain another item is leased on), pages at the natural pace (`fetch/natural.py`: a gap
of 45 to 150 seconds and a break every 4 to 7 pages, never under the runbook's `pace_seconds`; `natural_gap`, and the
wait `browser.heartbeat` gives before each page load), a short gap (`page_gap`) after a hand-back, and a block cools
the domain down:
`COOLING`, an hour, then eight hours if it happens again before a success.

What each result does (`hand_back`): `found` (an employer or job-system address only: a job board's is not a source) and
`easy_apply` (the listing is the source) source the role, and the text comes by code or by a `read` item; `text` keeps
the posting's whole text; `gone` ends the role as posting_gone; `not_found` and `unreadable` wait the owner's
`unreadable_retry_hours`, and after their `unreadable_tries` such tries the item is `stuck`: the role stays where it is
with the reason on its card (`Opportunity.browser_note`); `blocked` uses no try, returns the item and cools the domain.
A shortened or placeholder text, or a placeholder note, is refused.

Every session's work is a run of the "Read in your browser" mission (`session_run`): its line says what was handed
back, item by item (`summary_words`). The pool's workers have no fixed number: a free session takes browser work
while some domain with ready items is unworked (`browser_queue.free`, asked by `session_kinds`). A restart drains them
(`availability.drain`): no item is handed out, and each worker finishes the one it holds. The health of the queue
(`health`) and a stall over `STALL` while work waits (`watch`, raised to the owner only when it lasts `STALL_TELLS`)
are shown on the Agents page. Services flush; the door or the route commits.

The work is split by job, in these modules:

- `browser/pace.py`: the constants, the process's own state, the install's scope, the pace per domain and the order
  items are handed out in (`takeable.ask`);
- `browser/leases.py`: leases (`expire`, `touch`, `release_session`) and a session's run (`session_run`,
  `summary_words`, `end_run`, `settle_run`, `run_as_read`);
- `browser/queue.py`: making the queue from the roles and sites (`refresh`), and what the owner sees of it
  (`doing`, `health`, `watch`);
- `browser/takeable.py`: what a taker may be handed (`ask`, `backlog`) and the order it is handed in;
- `browser/items.py` (this one): handing items out (`next_item`, `heartbeat`, `code_take`) and the door's `postings`
  and `skill`;
- `browser/handback.py`: handing an item back (`hand_back`) and what each result does;
- `browser/session_tools.py`: a session's page tools (`page_open` and the rest of the door's `browser.page_*`);
- `browser/rested_page.py`: the read of a posting's page for an item whose feed is rested."""

import math
import random
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db, egress, night_log
from app import settings as app_settings
from app.errors import Busy
from app.jobsearch import as_read, off_turn, posting_link
from app.jobsearch.browser import leases as browser_leases
from app.jobsearch.browser import pace as browser_pace
from app.jobsearch.browser import reader as br
from app.jobsearch.browser import takeable
from app.jobsearch.browser.pace import (
    CODE,
    DROPPED,
    LEASE,
    LEASED,
    MAP,
    NO_RESULT,
    NOTE_MAX,
    PATHFINDER,
    READ,
    RESULTS,
    SCAN,
    SOURCE,
    TRACK,
    WAIT_UP_TO,
    WAITING,
    WORKER,
    BrowserWorkError,
)
from app.jobsearch.browser.takeable import Taker
from app.jobsearch.fetch import groups, host_stops, light_check, natural, polite
from app.jobsearch.models import BrowserItem, HandOut, JobPosting, MissionRun, Opportunity
from app.jobsearch.profile import store as profile_store
from app.jobsearch.profile.schema import Settings
from app.jobsearch.research import session_context
from app.jobsearch.work import availability, hand_outs, instruction_files
from app.planengine.budget import AGENT_PAYLOAD_BUDGET_CHARS, payload_chars
from app.sites import lessons as site_lessons
from app.sites import search_fill
from app.sites import skills as site_skills
from app.sites.models import Site
from app.timeutil import aware

#: How long a session is told to wait when the queue's row is busy past the lock wait (`next_item`).
BUSY_WAIT_SECONDS = 5


def _stop(why: str) -> dict:
    # `end_session` says this is the last word: a session's hook ends it at once, with no closing reply (a stop that
    # asks the session to hand back what it holds first lacks it).
    return {"ok": True, "stop": True, "end_session": True, "why": why,
            "next": f"{why} Reply with one line saying what you handed back, and stop."}


#: How long a check of the exit country holds for the browser's hand-outs: seconds.
EGRESS_CHECK_AGE = 300.0


async def _verify_egress(session: AsyncSession, owner: str) -> Settings:
    """Ask the exit country (cached for `EGRESS_CHECK_AGE`) with no transaction open, when the owner turned the
    feature on. The profile is read on a reader's session (no writer turn: under night load a hand-out that took the
    turn for this read starved the writes); returns the owner's settings as read."""
    async with off_turn.reading(session) as reader:
        profile = await profile_store.current(reader, owner)
    if light_check.paused():
        # Three pings of different sites in a row failed: our own connection is down. The exit country is asked
        # again, not taken from the last answer, and one ping looks whether anything connects now.
        await db.release_if_free(session)
        if egress.wanted(profile.settings):
            await egress.verify(profile.settings)
        fetch = polite.make()
        try:
            await light_check.resume(fetch)
        finally:
            await fetch.close()
    elif egress.wanted(profile.settings):
        await db.release_if_free(session)
        await egress.verify(profile.settings, max_age=EGRESS_CHECK_AGE)
    return profile.settings


async def _why_not(session: AsyncSession, owner: str, worker: str, now: datetime) -> str | None:
    """Why this kind of worker is handed no item now, or None."""
    from app.jobsearch.pool import core as pool  # the pool reads this module; imported here, never at the top

    if availability.draining(owner, now):
        return "The app is restarting: you have finished."
    if not await takeable.mission_on(session, owner, False):  # a session is never handed a code-only item
        return "The owner has paused reading in the browser."
    if worker in await pool.paused_kinds(session, owner):
        return "The owner has paused this kind of work."
    stop = await availability.barred(session, owner, availability.Question.WORKER, now=now)
    if stop is not None:
        return stop.words
    if light_check.paused():
        return light_check.PAUSED_WORDS
    # Reads leave from the country the owner chose or not at all (docs/PRD.md 28.14; `egress.verify` ran before the
    # lock).
    return egress.blocked((await profile_store.current(session, owner)).settings)


#: How many of the items a call could be handed it keeps from its read before the lock, to try under the lock (`_pick`).
CANDIDATES = 8


@dataclass(frozen=True)
class _Seen:
    """What a call read, with no lock, before it locked the mission's row: the taker it asked `takeable.ask` for (its
    kinds, and whether only the owner's items: `Taker.decided`) and the first items that were free at once, in the
    order they would be handed. Only
    ever a candidate list for a grant: every wait, stop and empty answer is decided under the lock, by the code that
    always decided it."""

    taker: Taker
    ids: tuple[uuid.UUID, ...]
    #: The challengers' numbers of those items' roles (`takeable.numbers_of`), read before the lock, which may not read
    #: the roles: the order the items are tried in under it goes by them (docs/PRD.md 24.15b).
    numbers: dict[uuid.UUID, int] = field(default_factory=dict)
    #: The words of the owner's target titles the Followup needed roles' titles hold (`takeable.matches_of`), read
    #: before the lock for the same reason: the chase over them goes best title first (docs/PRD.md 32.6).
    matches: dict[uuid.UUID, int] = field(default_factory=dict)


async def _look(session: AsyncSession, owner: str, sid: str, worker: str, now: datetime) -> _Seen | None:
    """The read of a hand-out that is made with no lock (read only: no row is written, and no run is opened, which
    before the mission's row is locked is the deadlock `lock_mission` describes): None unless this is a call that would
    be handed an item, a plain ask (a claim is taken, a write, under the lock) of a session that may be handed one (it
    is not stopped, holds no item and has not taken its share) and has items free now, so a call that is stopped or sent
    its held item reads no queue. Otherwise the first `CANDIDATES` items free at once."""
    if browser_pace.caller.get().claim:
        return None
    if await _why_not(session, owner, worker, now) is not None:
        return None
    if await browser_leases._held_item(session, owner, sid) is not None:
        return None
    started = ((entry.started if (entry := await browser_leases._run_of(session, owner, sid)) is not None else None)
               or {})
    # The most items one browser worker session takes is the owner's (`Settings.browser_items_per_session`). Every
    # page it read stays in its context, so a long session's turns grow dear; after this many it is told to stop, its
    # run closes, and the pool starts a fresh one that continues (nothing is lost: each item is handed back as it is
    # done). The Pathfinder is not capped: a map takes as long as a site needs.
    if worker == WORKER and int(started.get("taken") or 0) >= (
            await profile_store.current(session, owner)).settings.browser_items_per_session:
        return None
    taker = await Taker.session(owner, worker, track=started.get("track")).decided(session, now)
    ready = await takeable.ask(session, taker, now)
    first = [row for row, at in ready if at <= now][:CANDIDATES]
    ids = tuple(row.id for row in first)
    return _Seen(taker, ids, await takeable.numbers_of(session, owner, first),
                 await takeable.matches_of(session, owner, first)) if ids else None


async def _look_for_code(session: AsyncSession, owner: str, now: datetime) -> _Seen | None:
    """`_look` for the app's own code-first worker (`code_take`): None while the mission is paused, as it is paused
    (read again under the lock); else the first items the code has still to try that are free at once."""
    on = await takeable.missions_on(session, owner)
    if not any(on):
        return None
    taker = await Taker.code(owner).decided(session, now)
    ready = [(row, at) for row, at in await takeable.ask(session, taker, now) if takeable.governed(row, on)]
    first = [row for row, at in ready if at <= now][:CANDIDATES]
    ids = tuple(row.id for row in first)
    _looked_due[owner] = min((at for _, at in ready), default=None) if not ids else None
    return _Seen(taker, ids, await takeable.numbers_of(session, owner, first),
                 await takeable.matches_of(session, owner, first)) if ids else None


async def _pick(session: AsyncSession, owner: str, seen: _Seen, now: datetime) -> BrowserItem | None:
    """The first of the items a call read before the lock that is still free under it, whole and locked, or None (the
    caller then does what it always did: asks `takeable.ask` and answers). One statement locks the candidates in id
    order
    (`as_read.lock`: an item another transaction holds, or that is no longer waiting, of a kind asked or due, is left
    out), and one more reads the domains the workers are on and the claims, for the candidates' domains: the item is
    judged as `takeable.ask` judges it, by the same code (`takeable.recheck`), so what is leased is what `ask` would
    have handed first among them. The mission's row is held: no other call leases or gives back meanwhile."""
    held = await as_read.lock(session, BrowserItem, seen.ids, where=(
        BrowserItem.state == WAITING, BrowserItem.kind.in_(seen.taker.kinds), BrowserItem.next_at <= now + WAIT_UP_TO))
    if not held.rows:
        return None
    ready = await takeable.recheck(session, seen.taker, held.rows.values(), now,
                                    numbers=seen.numbers, matches=seen.matches)
    return next((row for row, at in ready if at <= now), None)


async def _seen(session: AsyncSession, owner: str, site: Site) -> list[str]:
    """The newest links the app holds for the site, by the day each was first seen (no window: a posting is not
    re-stamped when it is listed again, the owner, 2026-11-24)."""
    return [url for url in (await session.scalars(select(JobPosting.url).where(
        JobPosting.owner == owner, JobPosting.ats == br.ATS, JobPosting.employer_id == site.id,
        JobPosting.url.is_not(None)).order_by(JobPosting.first_seen.desc()).limit(br.SEEN_SHOWN))).all() if url]


async def _search(session: AsyncSession, owner: str) -> dict:
    profile = await profile_store.current(session, owner)
    search = search_fill.of_profile(profile)
    return {"phrases": list(search.phrases), "places": list(search.places),
            "window_hours": search.posted_within_days * 24}


async def _saved_search(session: AsyncSession, owner: str, saved: posting_link.SearchState) -> dict:
    """What a session is told of a read item whose link is a saved search on a careers home, not the posting (the owner,
    2026-12-06: open the employer's board and search for it the way a person would): the careers home to open, the
    owner's own title words to type (the one form rule: nothing else is typed) and the steps, so the link is never
    opened as it is."""
    criteria = (await profile_store.current(session, owner)).criteria
    return {"board_home": saved.home, "type_these_words": criteria.search_phrases(first_only=True),
            "steps": ("The item's link is a saved search on the employer's careers home, not the posting: never "
                      "open it as it is. Open `board_home`, use the site's own search box and type one of "
                      "`type_these_words` (the owner's own words, never the posting's title or number as such), "
                      "submit it, and click the "
                      "result row whose title is the role's title (and whose number is "
                      f"{saved.words!r}, when the row shows one), then read that posting. The search control has "
                      "no text box (browser.page_type is refused: only a text box takes text): type nothing, "
                      "click the site's own search button, then look through the results, scrolling or paging them "
                      "with the site's own next control, for the row whose title is the role's title (and its number "
                      "when several share the title), and click it. You have the saved-search box "
                      "(`timebox_minutes`): hand back as soon as you are done. The results run out with no such "
                      "row: `gone`, with the words the results showed. Never fill in or click anything else.")}


async def _offer(session: AsyncSession, owner: str, row: BrowserItem, entry: MissionRun, now: datetime, *,
                 again: bool = False) -> dict:
    """The item as the worker is sent it: what to open, about what, and what it may hand back; the site's runbook the
    first time this session works on that site; the instructions with the session's first item."""
    started = dict(entry.started or {})
    item: dict = {"item_id": str(row.id), "kind": row.kind, "domain": row.domain, "link": row.link,
                  "results": list(RESULTS[row.kind])}
    settings = (await profile_store.current(session, owner)).settings
    if (box := browser_pace.timebox(settings, row.kind, row.link)) is not None:
        item["timebox_minutes"] = int(box.total_seconds() // 60)
    if row.tries:
        item["tries_before"] = row.tries
        item["last_note"] = row.last_note
    sites = await br.browser_sites(session, owner)
    rows = sites.get(row.site or "") or []
    if row.kind in (SOURCE, READ):
        if row.role_id is not None:
            role = await session.get(Opportunity, row.role_id)
            if role is not None:
                item["role"] = {"title": role.title, "company": role.company, "location": role.location}
        else:
            item["added_by_link"] = True
    if row.kind == READ and (saved := posting_link.search_state(row.link)) is not None:
        item["saved_search"] = await _saved_search(session, owner, saved)
    if rows:
        item["site"], item["name"] = row.site, br.site_name(rows)
        recipe = await br.browser_recipe(session, rows[0])
        sent = list(started.get("runbooks_sent") or [])
        if recipe is not None and row.kind != MAP:
            if row.site in sent:
                item["runbook"] = "sent with an earlier item of this session: follow it again"
            else:
                item["runbook"] = br._as_sent(recipe)
                started["runbooks_sent"] = [*sent, row.site]
    if row.kind in (SCAN, MAP) and rows:
        item["start_urls"] = [s.url for s in rows]
        if portal := br.recorded_portal(rows):
            item["portal"] = portal
        item["search"] = await _search(session, owner)
        item["seen_recently"] = await _seen(session, owner, rows[0])
        item["batch"] = br.MAX_BATCH
    if row.kind == MAP and rows:
        recipes = {h: r for h, rs in sites.items() if (r := await br.browser_recipe(session, rs[0]))}
        item["learn_note"] = rows[0].learn_note
        item["lessons"] = await site_lessons.lessons_for_kind(session, owner, rows[0].kind)
        item.update(br._reuses(rows, row.site or "", recipes))
        item["runbook_template"] = await instruction_files.read(session, owner, "templates", br.RUNBOOK_TEMPLATE)
    reply: dict = {"ok": True, "item": item}
    if again:
        reply["note"] = "You hold this item already: finish it and hand it back before asking for another."
    if not started.get("instructed"):
        learning = browser_pace.worker_of(started.get("session_id")) == PATHFINDER
        # A session whose system prompt holds the text the app holds now (`X-Context`, `session_context.py`) is not sent
        # it again: the prompt is the cached prefix, a tool reply is written to the cache fresh each session.
        if await session_context.held(
                session, owner, session_context.PATHFINDER if learning else session_context.BROWSER_READER,
                browser_pace.caller.get().context):
            reply["in_your_system_prompt"] = "your instructions and the response template are in your system prompt"
        else:
            reply["instructions"] = await instruction_files.read(
                session, owner, "instructions", br.LEARNER if learning else br.INSTRUCTIONS)
            reply["response_template"] = await instruction_files.read(
                session, owner, "templates", br.SKILL_TEMPLATE if learning else br.TEMPLATE)
        if learning:
            reply["job_systems"] = site_skills.adapter_systems()
        started["instructed"] = True
    entry.started = started
    while payload_chars(reply) > AGENT_PAYLOAD_BUDGET_CHARS and item.get("seen_recently"):
        item["seen_recently"] = item["seen_recently"][: len(item["seen_recently"]) // 2]
    reply["next"] = ("Do this item, then hand it back with browser.hand_back (item_id, result and what the result "
                     "needs). Call browser.heartbeat before each page load and wait what it says. Read a page with "
                     "browser.page_digest first, and take a full snapshot only when the digest lacks what you need.")
    if "timebox_minutes" in item:
        reply["next"] += (f" Hand it back within {item['timebox_minutes']} minutes: past that the app hands it back "
                          "for you as timed out.")
    return reply


def _uuid(raw: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(raw))
    except ValueError:
        return None


async def _say_empty(session: AsyncSession, owner: str, taker: Taker, claimed: frozenset, now: datetime,
                     claim_id: object = None) -> None:
    """One night-log line (`browser.empty`) for a call that is handed nothing: why (no item of its kinds waits, items
    wait and none is takeable now, or the claimed item is no longer takeable) and the claimed ids with each one's
    state. In debug mode the line also names who holds each claimed item's lease (`leased_by`, a session id) and the
    claim ids involved (this call's, and any other claim naming the item). Log only; it never raises and changes
    nothing (PRD 17.12)."""
    try:
        waiting = list((await session.execute(select(BrowserItem.id, BrowserItem.next_at).where(
            BrowserItem.owner == owner, BrowserItem.state == WAITING,
            BrowserItem.kind.in_(list(taker.kinds))))).all())
        due = sum(1 for _, at in waiting if (when := aware(at)) is not None and when <= now)
        held = []
        leases = []
        if claimed:
            leases = (await session.execute(select(
                BrowserItem.id, BrowserItem.state, BrowserItem.kind, BrowserItem.domain, BrowserItem.next_at,
                BrowserItem.leased_by).where(BrowserItem.id.in_(list(claimed))))).all()
            for row in leases:
                at = aware(row.next_at)
                held.append(f"{row.id}:{row.state}:{row.kind}:{row.domain}:{'due' if at and at <= now else 'later'}"
                            f"{':leased' if row.leased_by else ''}")
        if claimed:
            why = "claimed_item_not_takeable"
        elif not waiting:
            why = "no_waiting_items"
        else:
            why = "waiting_items_not_takeable"  # held back by pace, a lease, a host stop or the taker's group
        more: dict[str, object] = {}
        if app_settings.settings.debug and claimed:  # for finding how two sessions come to claim one item
            more["claim"] = str(claim_id) if claim_id else "none"
            more["leased_by"] = ",".join(f"{r.id}:{r.leased_by or '-'}" for r in leases)
            rows = (await session.execute(select(HandOut).where(
                HandOut.owner == owner, HandOut.kind.in_(hand_outs.BROWSER_KINDS),
                HandOut.created_at > now - timedelta(minutes=10)))).scalars().all()
            more["claims"] = ",".join(str(h.id) for h in rows if claimed & {u for i in h.items if (u := _uuid(i))}) \
                or "none"
        night_log.emit("browser", "empty", why=why, waiting=len(waiting), due=due, claimed=",".join(held) or "none",
                       **more)
    except Exception:  # a log that fails says nothing
        return


async def next_item(session: AsyncSession, owner: str, now: datetime | None = None) -> dict:
    """The next item for the calling session, leased to it (the door's `browser.next_item`). A session that holds one
    is sent it again. The order: for the browser worker `source`, then `read`, then `scan` (a session keeps to the track
    of its first item); for the Pathfinder `map`. An item is handed out only on a domain no other worker is on, after
    its next page's time and out of any cooling. When the next one is free within `WAIT_UP_TO` the session is told to
    wait; when nothing is, it is told to stop, and its run closes."""
    now = now or datetime.now(UTC)
    sid = browser_pace._asker()
    worker = browser_pace.worker_of(sid)
    await _verify_egress(session, owner)
    # The hand-out makes no queue (`browser.reconcile` does), so the mission's row is never held while every role and
    # item of the owner is read.
    await db.release_if_free(session)  # what the caller read is over before the mission's row is locked
    # What the call would be handed is read before the lock, with nothing held (`_look`), so the lock is held for the
    # decision and the writes and not for the read of every waiting item. The read
    # only names candidates: the mission's row, and the items, are locked before one is leased, and any answer but a
    # grant is decided under the lock as it always was.
    async with off_turn.reading(session) as reader:  # read with no turn, as `code_take` does
        seen = await _look(reader, owner, sid, worker, now)
    await db.release_if_free(session)  # the read's connection goes back to the pool while the call waits its turn
    # One hand-out at a time (two sessions asking at once must never take the same domain), and the mission's row is
    # locked before anything else is: see `browser_pace.lock_mission`. Busy past the lock wait: the session waits and
    # asks again, as when nothing is free.
    try:
        await browser_pace.lock_mission(session, owner)
    except Busy:
        return {"ok": True, "wait_seconds": BUSY_WAIT_SECONDS,
                "next": "The queue is busy this moment: wait that many seconds (wait without loading any page), "
                        "then call browser.next_item again."}
    expired = await browser_leases.expire(session, owner, now)
    if (why := await _why_not(session, owner, worker, now)) is not None:
        held = await browser_leases._held_item(session, owner, sid)
        if held is not None:  # a pause, peak hours or a restart: the item it holds is finished first
            return {"ok": True, "stop": True, "why": why, "next": "Hand back the item you hold first, then stop."}
        await browser_leases.release_session(session, owner, sid, why, now)
        return _stop(why)
    entry = await browser_leases.session_run(session, owner, sid, now)
    held = await browser_leases._held_item(session, owner, sid)
    if held is not None:
        held.lease_until = now + LEASE
        return await _offer(session, owner, held, entry, now, again=True)
    if worker == PATHFINDER:  # a site that failed as many maps as the owner allows is not tried again: switched off
        for host in await br.switch_off_over_tried(session, owner):
            for waiting in (await session.scalars(select(BrowserItem).where(
                    BrowserItem.owner == owner, BrowserItem.kind == MAP, BrowserItem.site == host,
                    BrowserItem.state == WAITING))).all():
                waiting.state = DROPPED
        await session.flush()
    settings = (await profile_store.current(session, owner)).settings  # one read under the lock
    share = settings.browser_items_per_session  # the session's cap: see `_look`
    if worker == WORKER and int((entry.started or {}).get("taken") or 0) >= share:
        browser_leases.end_run(entry, now)
        return _stop(f"You have taken {share} items, a session's share: a fresh session continues.")
    # The item the app claimed for this session when it started it (`X-Claim`, `hand_outs.py`): taken now, and handed
    # first if it can still be; what is claimed for another session is passed over.
    claimed = frozenset(uuid.UUID(i) for i in await hand_outs.take(
        session, owner, hand_outs.PATHFINDER if worker == PATHFINDER else hand_outs.BROWSER_READER,
        browser_pace.caller.get().claim, sid) or [])
    taker = await Taker.session(owner, worker, track=(entry.started or {}).get("track"), claimed=claimed).decided(
        session, now)
    # A grant from the read before the lock: the first candidate still free. Not after a lease `expire` just returned
    # (an item it freed is not in a read made before it, and may be first in line: the candidates would hand the second,
    # `test_the_first_item_in_line_whose_lease_ran_out_is_handed_before_the_items_the_read_before_the_lock_named`), and
    # never for a call that names a claim. `not claimed` is defence in depth: `_look` already reads nothing for a call
    # that names a claim, so `seen` is None then; the guard keeps a claim's items first if that ever changes.
    row = (await _pick(session, owner, seen, now)
           if seen is not None and not expired and not claimed and seen.taker == taker else None)
    granted = row is not None
    if row is None:
        ready = await takeable.ask(session, taker, now)
        now_ready = [r for r, at in ready if at <= now]
        if not now_ready:
            if not ready:  # the natural gap is longer than `WAIT_UP_TO`: items a pace away are waited for, not left
                ready = await _paced_ahead(session, taker, now)
            if ready:
                wait = min(min(at for _, at in ready) - now, MAX_WAIT)
                entry.started = {**(entry.started or {}), "last_call": now.isoformat()}
                return {"ok": True, "wait_seconds": max(math.ceil(wait.total_seconds()), 1),
                        "next": "Nothing is free this moment: wait that many seconds (wait without loading any page), "
                                "then call browser.next_item again."}
            await _say_empty(session, owner, taker, claimed, now, browser_pace.caller.get().claim)
            browser_leases.end_run(entry, now)
            return _stop("There is nothing more you can take now: you have finished.")
        row = await browser_pace.whole(session, next((r for r in now_ready if r.id in claimed), now_ready[0]))
    row.state, row.leased_by, row.lease_until, row.run_id = LEASED, sid, now + LEASE, entry.id
    box = browser_pace.timebox(settings, row.kind, row.link)
    row.due_by = now + box if box is not None else None  # a map has no time box
    pace = await browser_pace._pace(session, owner, row.domain)
    pace.next_page_at = now + browser_pace.page_gap(row.domain)  # the item's first page loads now
    if row.kind == MAP:
        for site in (await br.browser_sites(session, owner)).get(row.site or "", []):
            site.learn_tried_at = now
    entry.started = {**(entry.started or {}), "track": TRACK[row.kind], "last_call": now.isoformat(),
                     "taken": int((entry.started or {}).get("taken") or 0) + 1}
    await session.flush()
    if granted:
        # The lease is whole: commit before the offer is read (the runbook, the role, the instructions: about a dozen
        # statements and no write that cannot wait), so the mission's row is held for the grant and not for the offer.
        # An offer that fails is made good by the session's next call, which is sent the item it holds again.
        await db.release_if_free(session)
    return await _offer(session, owner, row, entry, now)


#: How far ahead a session is told to wait for an item held back only by its domain's pace (the longest natural break,
#: `fetch/natural.BREAK_SECONDS`), and the most one answer asks it to wait (the client gives up at 300 seconds).
PACE_HORIZON = timedelta(seconds=natural.BREAK_SECONDS[1])
MAX_WAIT = timedelta(seconds=240)


async def _paced_ahead(session: AsyncSession, taker: Taker, now: datetime) -> list:
    """The items nothing hands out within `WAIT_UP_TO` that are held back only by their domain's pace or cooling (their
    own time, `next_at`, has come): the natural gap is 45 to 150 seconds and a break up to eight minutes, so a session
    that is told to stop when only such items wait is replaced by a cold one later. Read as of a later moment, by the
    same rules as `takeable.ask`, except that the domains a worker is on or that are claimed for another session are
    read now: a claim's lease runs out before that later moment, and the item it holds is not this session's to wait
    for."""
    later = await takeable.ask(session, taker, now + PACE_HORIZON, report=False)
    busy = await takeable.busy_groups(session, taker, now)
    return [(row, at) for row, at in later
            if at > now and (aware(row.next_at) or now) <= now + WAIT_UP_TO
            and groups.group_of_host(row.domain) not in busy]


class PaceAhead(Exception):
    """The next page load of a domain is further off than the try has time to wait: nothing was reserved, and the item
    is to be held until `until` (`code_hold`), with no try, no attempt row and no refusal counted."""

    def __init__(self, until: datetime) -> None:
        super().__init__(f"the domain's next page is not due until {until.isoformat()}")
        self.until = until


async def page_turn(session: AsyncSession, owner: str, domain: str, now: datetime,
                    rng: random.Random | None = None, wall_left: float | None = None, peek: bool = False) -> float:
    """Reserve the next page load on a domain: how many seconds to wait before it, so the domain sees the natural pace
    (`fetch/natural.py`: a gap, and a break every few pages) whoever loads it (a session, the digest, the code).
    With `wall_left` (the code worker's seconds left of its try), a wait longer than that is peeked, not reserved:
    `PaceAhead` is raised with the moment the domain is free (the latest of its group's and its own next page, its
    cooling, and the end of any rest or stop), and nothing is written. With `peek` nothing is reserved either way: the
    wait is only read (a caller whose own read reserves the turn after it)."""
    own = await browser_pace._pace(session, owner, domain)
    pace = await browser_pace.group_pace(session, owner, domain)  # the natural pace is counted per read group
    start = max(now, aware(pace.next_page_at) or now, aware(own.next_page_at) or now)
    if wall_left is not None and (start - now).total_seconds() > wall_left:
        until = max([start, *(t for t in (aware(own.cool_until), host_stops.stop_ends(domain, now)) if t is not None)])
        raise PaceAhead(until)
    if peek:
        return max((start - now).total_seconds(), 0.0)
    pace.next_page_at = start + browser_pace.natural_gap(pace, domain, rng)
    await session.flush()
    return max((start - now).total_seconds(), 0.0)


#: What a session's pace wait leaves of its item's time box (seconds): the page still has to load and be read.
PACE_MARGIN = 20.0

RETURNED_NEXT = ("The site's next page is not due before your item's time box ends, so the item went back to the "
                 "queue with nothing used (no try). Its tab is already closed: just call browser.next_item.")


def _box_left(row: BrowserItem, now: datetime) -> float | None:
    """Seconds of the item's time box a pace wait may take, or None for an item with no box (a map)."""
    if (due := aware(row.due_by)) is None:
        return None
    return max((due - now).total_seconds() - PACE_MARGIN, 0.0)


async def session_page_turn(session: AsyncSession, owner: str, row: BrowserItem, domain: str, now: datetime,
                            peek: bool = False) -> float | None:
    """`page_turn` for a session that holds `row`: the item's time box is for the item's work, so a pace wait that
    would outlast it is not taken (the code worker's guard, `PaceAhead`). The item goes back to waiting until the
    domain is free, with no try, no attempt row and no refusal, and None is returned. Else the wait in seconds."""
    try:
        return await page_turn(session, owner, domain, now, wall_left=_box_left(row, now), peek=peek)
    except PaceAhead as ahead:
        await code_hold(session, owner, row.leased_by or "", row.id, ahead.until, now, domain)
        return None


async def digest_turn_fits(session: AsyncSession, owner: str, url, now: datetime | None = None) -> bool:
    """Before a session's `browser.page_digest` waits its page's turn: whether the wait fits the item's box. When it
    does not, the item went back (`session_page_turn`) and this is False. Nothing is reserved here: the digest reserves
    its own turn. True too when the session holds no item or the address is not one (the digest refuses those)."""
    now = now or datetime.now(UTC)
    row, _ = await browser_leases.touch(session, owner, now)
    if row is None:
        return True
    try:
        domain = br.domain(br.web_address(str(url or ""))) or row.domain
    except br.BrowserError:
        return True
    return await session_page_turn(session, owner, row, domain, now, peek=True) is not None


#: When the earliest item the code-first worker `sid` was not handed will be ready, set by `code_take` when it found
#: items that were not ready yet (None: none queued); `code_due` reads it, so the worker wakes then and not on a flat
#: timer.
_due: dict[str, datetime | None] = {}


#: When `_look_for_code` last found the owner's earliest item not yet ready due (None: it saw none, or one is ready).
_looked_due: dict[str, datetime | None] = {}


def code_due(sid: str) -> datetime | None:
    """When the earliest item the worker's last `code_take` passed over is ready, once; None when it saw none."""
    return _due.pop(sid, None)


async def code_take(session: AsyncSession, owner: str, sid: str, now: datetime | None = None,
                    only: uuid.UUID | None = None) -> BrowserItem | None:
    """With `only` (the owner door's `browser.try_item`): that one waiting item, leased to `sid` whatever the hour, the
    grid hours, its retry time or the code's earlier tries; None when it is not waiting, its host's read group has a
    worker on it, the owner has paused reading in the browser or the app is restarting. Else: the next item the app's
    code tries before any session (`takeable.code_first`), leased to the code-first worker
    `sid`: on a domain no worker is on, out of its cooling and past its next page. No time box (the code keeps its
    own) and no
    run. None when there is none now (`code_due` then says when the earliest waiting item is ready), the owner has
    paused reading in the browser, or the app is restarting."""
    now = now or datetime.now(UTC)
    _due.pop(sid, None)
    if availability.draining(owner, now):
        return None
    if egress.blocked(await _verify_egress(session, owner)) is not None:
        return None
    if light_check.paused():  # our own connection looks down (PRD 28.5e): reading stops, as for sessions (`_why_not`)
        return None
    await db.release_if_free(session)
    if only is not None:
        return await _take_one(session, owner, sid, only, now)
    async with off_turn.reading(session) as reader:  # read with no lock and no turn, as in next_item: candidates only
        seen = await _look_for_code(reader, owner, now)
        on = await takeable.missions_on(reader, owner)  # read here, with the look: the lock is for the write
        # An empty poll takes no turn: nothing to try and no lease to give back (`leases.owed`, the predicates of
        # `leases.expire`) means nothing to write; a paused mission also reads None here and is answered None under
        # the lock as before.
        if seen is None and not await browser_leases.owed(reader, owner, now):
            _due[sid] = _looked_due.pop(owner, None)
            return None
    await db.release_if_free(session)
    try:
        await browser_pace.lock_mission(session, owner)  # first, as in next_item
    except Busy:  # busy past the lock wait: the code takes nothing this turn and tries again on its next
        return None
    if not any(on):
        return None
    expired = await browser_leases.expire(session, owner, now)
    # Self-started like any worker: outside the owner's off hours it takes only their items (`Taker.decided`).
    taker = await Taker.code(owner).decided(session, now)
    # Not after a lease `expire` just returned: an item it freed is not in the read before the lock, and may be first.
    row = (await _pick(session, owner, seen, now)
           if seen is not None and not expired and seen.taker == taker else None)
    if row is None:
        asked = [(r, at) for r, at in await takeable.ask(session, taker, now) if takeable.governed(r, on)]
        ready = [r for r, at in asked if at <= now]
        if not ready:  # the earliest an item waits for is when the worker may look again (`code_loop`)
            _due[sid] = min((at for _, at in asked), default=None)
            return None
        row = await browser_pace.whole(session, ready[0])  # the caller reads the whole item
    row.state, row.leased_by, row.lease_until, row.due_by = LEASED, sid, now + LEASE + await _saved_extra(
        session, owner, row), None
    await session.flush()
    return row


async def _saved_extra(session: AsyncSession, owner: str, row: BrowserItem) -> timedelta:
    """How much longer than `LEASE` the code worker's lease of a saved-search read lasts: the saved-search box (the
    owner, 2026-12-06) is longer than a lease, and the worker keeps no heartbeat, so its lease must outlast it."""
    if row.kind != READ or posting_link.search_state(row.link) is None:
        return timedelta(0)
    box = browser_pace.timebox((await profile_store.current(session, owner)).settings, row.kind, row.link)
    return box if box is not None else timedelta(0)


async def _take_one(session: AsyncSession, owner: str, sid: str, item_id: uuid.UUID,
                    now: datetime) -> BrowserItem | None:
    """`code_take` for one named item (the owner's try, on demand): the lease is made as `code_take` makes it."""
    try:
        await browser_pace.lock_mission(session, owner)
    except Busy:
        return None
    await browser_leases.expire(session, owner, now)
    row = await session.get(BrowserItem, item_id, populate_existing=True)
    if row is None or row.owner != owner or row.state != WAITING:
        return None
    if not await takeable.mission_on(session, owner, bool(row.code_only)):
        return None
    group = groups.group_of_host(row.domain)
    busy = (await session.scalars(select(BrowserItem.domain).where(
        BrowserItem.owner == owner, BrowserItem.state == LEASED))).all()
    claimed = await hand_outs.held_of_kinds(session, owner, hand_outs.BROWSER_KINDS, now)  # for a session not started
    if claimed:  # what is claimed holds its domain, as in `takeable._judge`
        busy = [*busy, *(await session.scalars(select(BrowserItem.domain).where(BrowserItem.id.in_(claimed)))).all()]
    if any(groups.group_of_host(d) == group for d in busy):
        return None  # one read at a time in a read group, as the hand-out keeps it
    row.state, row.leased_by, row.lease_until, row.due_by = LEASED, sid, now + LEASE + await _saved_extra(
        session, owner, row), None
    await session.flush()
    return row


async def code_pass_on(session: AsyncSession, owner: str, sid: str, item_id, why: str,
                       now: datetime | None = None) -> bool:
    """The app's code could not settle the item: it goes to a session, as before, with nothing used (no try, no wait).
    Returns whether the code-first worker held it."""
    now = now or datetime.now(UTC)
    row = await browser_leases._held_item(session, owner, sid)
    if row is None or str(row.id) != str(item_id):
        return False
    browser_leases._log(session, row, sid, NO_RESULT, f"the app's code passed it on: {why}"[:NOTE_MAX], now)
    row.state, row.leased_by, row.lease_until, row.code_at = WAITING, None, None, now
    await session.flush()
    return True


async def code_hold(session: AsyncSession, owner: str, sid: str, item_id, until: datetime,
                    now: datetime | None = None, domain: str | None = None) -> bool:
    """The app's code found the host of the item it holds stopped or resting as it came to read it (a rest made between
    the lease and the read): nothing is tried. The item goes back to waiting until the stop or rest ends, with no
    attempt row, no try and no request (the owner, 2026-11-24: "Once walls start to go up, we should avoid spending
    cycles beaitng our head against the desk"). Returns whether the code-first worker held it."""
    now = now or datetime.now(UTC)
    row = await browser_leases._held_item(session, owner, sid)
    if row is None or str(row.id) != str(item_id):
        return False
    row.state, row.leased_by, row.lease_until, row.due_by = WAITING, None, None, None
    row.next_at = max(aware(row.next_at) or now, until)
    if domain is not None:
        # a wait that ran past its cap is the domain's, not the item's: none of its items (nor its read group's) is
        # offered until `until`, so the worker does not wait out the same pace on the next one
        for pace in (await browser_pace._pace(session, owner, domain),
                     await browser_pace.group_pace(session, owner, domain)):
            pace.next_page_at = max(aware(pace.next_page_at) or now, until)
    await session.flush()
    return True


async def code_release(session: AsyncSession, owner: str, sid: str) -> bool:
    """The app is stopping while the code-first worker `sid` holds an item: it goes back to waiting untried, with no
    attempt row, no try, no refusal and no change to its time, so the next start takes it as it was. The domain's and
    the group's pace stay as they were reserved (the database keeps them), so the next start obeys the same waits.
    Returns whether the worker held an item."""
    row = await browser_leases._held_item(session, owner, sid)
    if row is None:
        return False
    row.state, row.leased_by, row.lease_until, row.due_by = WAITING, None, None, None
    await session.flush()
    return True


async def code_release_all(session: AsyncSession, owner: str, now: datetime | None = None) -> int:
    """What a code-first worker of an earlier start held goes back (untried by code, so code tries it again)."""
    now = now or datetime.now(UTC)
    rows = (await session.scalars(select(BrowserItem).where(
        BrowserItem.owner == owner, BrowserItem.state == LEASED, BrowserItem.leased_by.like(f"{CODE}-%")))).all()
    for row in rows:
        browser_leases._give_back(session, row, now, "the app restarted while its code tried this item")
    await session.flush()
    return len(rows)


async def heartbeat(session: AsyncSession, owner: str, now: datetime | None = None) -> dict:
    """The worker is about to load a page (the door's `browser.heartbeat`): its lease is renewed, and it is told how
    long to wait first, so its domain sees one page every `PAGE_GAP` seconds whoever loads it."""
    now = now or datetime.now(UTC)
    await browser_leases.expire(session, owner, now)
    row, _ = await browser_leases.touch(session, owner, now)
    if row is None:
        if await browser_leases._timed_out_last(session, owner, browser_pace._asker()):
            return {"ok": True, "holding": False, "next": "Your item ran past its time box and was handed back as "
                                                          "timed out: close what you opened for it and call "
                                                          "browser.next_item."}
        return {"ok": True, "holding": False, "next": "You hold no item: call browser.next_item."}
    if await host_stops.refresh(session, owner, row.link or row.domain, now):
        # the site was stopped or rested after the item was leased: nothing is loaded; the item waits until it ends
        await code_hold(session, owner, row.leased_by or "", row.id, host_stops.stop_ends(row.domain, now) or now, now)
        return {"ok": True, "holding": False, "item_returned": True,
                "next": "The site is stopped or resting now, so the item went back to the queue with nothing used "
                        "(no try). Its tab is already closed: just call browser.next_item."}
    turn = await session_page_turn(session, owner, row, row.domain, now)
    if turn is None:  # the wait would outlast the item's time box: the item went back, nothing used
        return {"ok": True, "holding": False, "item_returned": True, "next": RETURNED_NEXT}
    wait_ms = int(turn * 1000)
    reply = {"ok": True, "holding": True, "wait_ms": wait_ms,
             "next": (f"Wait {wait_ms} ms (wait without loading any page), then load the page." if wait_ms else
                      "Load the page now.")}
    if availability.draining(owner, now):
        reply["note"] = "The app is restarting: finish this item, hand it back, then stop."
    return reply


async def postings(session: AsyncSession, owner: str, postings_in, portals=None, now: datetime | None = None) -> dict:
    """Postings the session read on the site of the scan or map item it holds (the door's `browser.postings`)."""
    now = now or datetime.now(UTC)
    row, entry = await browser_leases.touch(session, owner, now)
    if row is None or row.kind not in (SCAN, MAP) or entry is None:
        raise BrowserWorkError("postings go with a scan or map item you hold: call browser.next_item")
    return await br.hand_in(session, owner, entry, row.site or "", postings_in, learning=row.kind == MAP,
                            portals=portals, now=now)


async def skill(session: AsyncSession, owner: str, site, recipe, page_says=None, lessons=None,
                now: datetime | None = None) -> dict:
    """The runbook for the site of the map item the session holds (the door's `browser.skill`)."""
    now = now or datetime.now(UTC)
    row, entry = await browser_leases.touch(session, owner, now)
    if row is None or row.kind != MAP or entry is None:
        raise BrowserWorkError("browser.skill is for a map item you hold: call browser.next_item")
    return await br.hand_skill(session, owner, entry, row.site or "", site, recipe, page_says, lessons, now)
