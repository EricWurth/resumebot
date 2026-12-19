"""Handing a browser item back: what each result does to the role, the posting or the site (see `browser/items.py`)."""

import json
import re
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.jobsearch import stages
from app.jobsearch.actors import CODE_CHECKER, CODE_CHECKER_BY
from app.jobsearch.address import is_board_link
from app.jobsearch.browser import go_checks
from app.jobsearch.browser import leases as browser_leases
from app.jobsearch.browser import pace as browser_pace
from app.jobsearch.browser import reader as br
from app.jobsearch.browser.pace import (
    BLOCKED,
    COOLING,
    DONE,
    DROPPED,
    EASY_APPLY,
    FAILED,
    FINISHED,
    FOUND,
    GONE,
    LISTING,
    MAP,
    NOT_FOUND,
    NOTE_MAX,
    NOTE_MIN,
    READ,
    RECORD,
    RESULTS,
    RUN_ITEMS,
    SCAN,
    SOURCE,
    STUCK,
    TEXT,
    UNREADABLE,
    WAITING,
    BrowserWorkError,
)
from app.jobsearch.browser.top_of_page import PLACE_OUT
from app.jobsearch.employers import follow as employer_posting
from app.jobsearch.fetch import bot_checks, fault, host_stops, light_check, polite, traffic
from app.jobsearch.gating import stated_place
from app.jobsearch.models import BrowserItem, JobPosting, MissionRun, Opportunity, is_board_copy
from app.jobsearch.pipeline import quiet
from app.jobsearch.postings import noise, whole
from app.jobsearch.postings import sourced as sourcing
from app.jobsearch.postings import text as posting_text
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import availability, day_tally, hours
from app.sites import added, registry
from app.textutil import squash
from app.timeutil import aware

#: A note that says nothing ("placeholder", "tbd", "n/a", dots).
_PLACEHOLDER = re.compile(r"^\W*(?:placeholder|tbd|todo|n/?a|none|null|test|x+|\.+|-+|\?+)\W*$|\bplaceholder\b", re.I)

#: The items whose session found the app's browser would not open a tab for them (`note_tab_failed`, from the digest),
#: until a page of theirs loads (`note_tab_opened`).
_tab_failed: set[str] = set()
#: The items whose page the app's own digest could not load at all (`note_page_unloaded`), until the try ends.
_unloaded: set[str] = set()
#: A `not_found` or `unreadable` because the browser would not open a tab is no try: the item goes back and waits this
#: long.
TAB_RETRY = timedelta(minutes=15)
#: A session's note that says the browser would not open a tab (its own `new_page`, which the app does not see).
_NO_TAB = re.compile(
    r"Target\.createTarget|\b(?:tab|tabs|browser)\b[^.;]{0,40}\b(?:did not|didn't|would not|wouldn't|could not|"
    r"couldn't|cannot|can't|won't|failed to)\s+open", re.I)


#: When an item of `_tab_failed` is to be taken again, where it is later than `TAB_RETRY`: the end of the stop or rest
#: that held its host, or of the time a robots.txt is kept (`note_tab_failed`).
_wait_until: dict[str, datetime] = {}


#: The day tally's names for the hours Follow up worked and the texts filled (`missions/measures.py`, `night_left.py`).
RAN_FOLLOWUP, RAN_BROWSER, DONE_TEXTS = "ran:followup", "ran:read_browser", "done:texts"


def note_tab_failed(item_id: str, until: datetime | None = None) -> None:
    """The item's page was never seen: no try is used, and it is asked again in `TAB_RETRY`, or, with `until`, then."""
    _tab_failed.add(str(item_id))
    if until is not None:
        _wait_until[str(item_id)] = until


def note_page_unloaded(item_id: str) -> None:
    """The item's page could not be loaded at all (the digest's load timed out or failed at the network): a failure
    handed back for it counts like a site that is down, whatever words the session writes (`hand_back`)."""
    _unloaded.add(str(item_id))


def note_tab_opened(item_id: str) -> None:
    _tab_failed.discard(str(item_id))
    _unloaded.discard(str(item_id))
    _wait_until.pop(str(item_id), None)


def _no_tab(row: BrowserItem, note: str) -> bool:
    """Whether a `not_found` or `unreadable` came of the browser not opening a tab, not of the page."""
    return str(row.id) in _tab_failed or bool(_NO_TAB.search(note or ""))


#: A gate refusal is said to the night log this many times an hour for each gate, then not again until the hour is
#: over (a gate that refuses 204 times a night said it 204 times before). Log only.
REFUSAL_LINES_PER_HOUR = 3


def say_refused(gate: str, *, length: int, min: int | None = None, max: int | None = None, why: str | None = None,
                kind: str | None = None) -> None:
    """One night line `handback.refused` for a hand-back a gate refused: the gate and the measured values (a length, a
    limit), never the text. Rate limited for each gate. Never raises."""
    if traffic.allow(("handback.refused", gate), REFUSAL_LINES_PER_HOUR):
        traffic.say("handback.refused", gate=gate, length=length, min=min, max=max, why=why, kind=kind)


def _note(note, required: str | None) -> str:
    """A note as kept, or a refusal: a few words that say something (never a placeholder)."""
    text = squash(note)
    if required is None and not text:
        return ""
    if not NOTE_MIN <= len(text) <= NOTE_MAX:
        say_refused("note_length", length=len(text), min=NOTE_MIN, max=NOTE_MAX)
        raise BrowserWorkError(f"note: {required or 'say'} in a few words ({NOTE_MIN} to {NOTE_MAX} characters)")
    if _PLACEHOLDER.search(text):
        say_refused("note_placeholder", length=len(text))
        raise BrowserWorkError(f"note: {text[:40]!r} says nothing; {required or 'say'} in a few words of your own")
    return text


def _with_suffix(note, suffix: str) -> str:
    """The note with a few words of the app's own added, the session's words cut to leave room: a note over `NOTE_MAX`
    is refused, and the hand-back would be redone for words the app itself added."""
    base = squash(note)[:max(NOTE_MAX - len(suffix) - 1, 0)].rstrip()
    return f"{base} {suffix}".strip()


def _whole(text) -> str:
    """The text as kept, or a refusal: the whole posting, never shortened, a placeholder, or too long to hold."""
    body = br._text(text)
    if not body:
        say_refused("text_missing", length=0)
        raise BrowserWorkError("text is required: the posting's whole text, copied exactly as the page shows it")
    if why := whole.why_not(body):
        say_refused("text_not_whole", length=len(body), why=why[:60])
        raise BrowserWorkError(f"text refused: {why}. Send the whole posting, never shortened or summarised; if you "
                               "cannot, hand the item back as unreadable (or not_found) with why")
    if too_long := whole.too_long(body, "text"):
        say_refused("text_too_long", length=len(body))
        raise BrowserWorkError(too_long)
    return body


async def _settle_now(session: AsyncSession, owner: str, row: BrowserItem, final: bool) -> None:
    """`final`: the try that follows is the item's last, so it ends stuck and is never handed to the page browser
    again (a page that crashed the browser's tab twice)."""
    if final:
        row.tries = max(row.tries or 0, (await profile_store.current(session, owner)).settings.unreadable_tries - 1)


async def _source(session: AsyncSession, owner: str, row: BrowserItem, role: Opportunity, result: str, url, text,
                  note: str, source_kind, now: datetime, raw: bytes | None = None, final: bool = False) -> str:
    """A `source` item handed back: what it does to the role. Returns the item's new state. An item only the app's code
    takes (`code_only`: a role in Followup needed) that ends stuck on a try that found nothing closes the role as noise
    (`postings/noise.py`, the owner, 2026-11-13); `final`: the code found the answer certain (no address to open, a page
    that holds no apply data), so the item is stuck at once and not after three tries."""
    from app.jobsearch.research import analysis  # analysis reads the runs; imported here, never at the top

    if result in (FOUND, EASY_APPLY):
        address = br.web_address(squash(url))
        hosts = await employer_posting.job_board_hosts(session, owner)
        on_board = is_board_link(address, hosts)
        if result == FOUND and on_board:
            raise BrowserWorkError(
                "a job board's address is not a source: send the employer's own posting "
                "or its job system's; if the listing itself is where you apply, hand back easy_apply; else not_found")
        if result == EASY_APPLY and not on_board:
            raise BrowserWorkError("easy_apply is the board's own listing; an address off the board is found")
        body = _whole(text) if (text or result == EASY_APPLY) else ""
        kind = sourcing.BOARD if result == EASY_APPLY else (
            source_kind if source_kind in (sourcing.EMPLOYER, sourcing.RECRUITER) else sourcing.EMPLOYER)
        by = CODE_CHECKER_BY if browser_pace.is_code(row.leased_by) else br.SOURCE_BY
        said = await sourcing.accept_source(session, role, address, kind, body or None, bool(body), by,
                                            trust_system=True, page=(raw or None) if body else None)
        if said.startswith("rejected:"):
            why = said.removeprefix("rejected:")
            raise BrowserWorkError(f"that address is not taken as this role's posting: {why}")
        role.browser_note = None
        if body:
            await analysis.resume_waiting(session, owner, [role.id])
        return DONE
    if result == GONE:
        await quiet.end_gone(session, role, squash(url) or row.link or "", note,
                                    CODE_CHECKER if browser_pace.is_code(row.leased_by) else None)
        role.browser_note = None
        return DONE
    if final:
        row.tries = max(row.tries or 0, (await profile_store.current(session, owner)).settings.unreadable_tries - 1)
    state = await browser_leases._retry(session, row, now)
    if state == STUCK:
        role.browser_note = note
        if row.code_only and result in (NOT_FOUND, UNREADABLE) and browser_pace.is_code(row.leased_by):
            if await noise.close(session, role, note, link=row.link):
                role.browser_note = None
    return state


async def _read(session: AsyncSession, owner: str, row: BrowserItem, result: str, url, text, note: str, title,
                company, now: datetime, raw: bytes | None = None, place: str | None = None,
                way: str | None = None, posted: str | None = None) -> str:
    """A `read` item handed back: the text kept, the role ended, or a retry. Returns the item's new state."""
    from app.jobsearch.research import analysis  # analysis reads the runs; imported here, never at the top

    role = await session.get(Opportunity, row.role_id) if row.role_id is not None else None
    posting = await br._added_posting(session, owner, row.posting_id) if row.posting_id is not None else None
    if result == PLACE_OUT:
        return await _place_out(session, row, role, posting, place, way, note, now)
    if result == TEXT:
        body = _whole(text)
        if posting is not None:
            facts = {"title": title, "company": company, "posted": posted}
            if not await br._name_added(session, owner, posting, facts, body, now):
                raise BrowserWorkError("send the title and the company exactly as the page shows them, both, with the "
                                       "text: this job has no name yet")
            return DONE
        if role is None:
            return DROPPED
        if role.go_check == go_checks.BROWSER:  # Go's check: the page still shows the posting
            role.go_check = go_checks.OPEN
        elif role.go_check == go_checks.LOOKING:  # the check made on entering Ready to Launch: so it does
            role.go_check = go_checks.ENTERED
        if not posting_text.role_is_thin(role) and not is_board_copy(role):  # a usable text is kept; a snippet and
            return DONE  # the board's copy give way to the posting (`take`)
        if await posting_text.take(session, role, posting_text.Capture(body, page=raw or None, posted=posted),
                                   now=now) == posting_text.FETCHED:
            role.browser_note = None
            await analysis.resume_waiting(session, owner, [role.id])
            return DONE
        note = "the app could not keep the text against the role's original posting"
        row.last_note = note
        state = await browser_leases._retry(session, row, now)
        if state == STUCK:
            role.browser_note = note
        return state
    if result == GONE:
        if posting is not None:
            posting.closed_at = now
        elif role is not None:
            await quiet.end_gone(session, role, squash(url) or row.link or "", note,
                                        CODE_CHECKER if browser_pace.is_code(row.leased_by) else None)
            role.browser_note = None
        return DONE
    state = await browser_leases._retry(session, row, now)
    if state == STUCK and role is not None:
        role.browser_note = note
        if role.status == stages.LANDING_ZONE and posting_text.role_is_thin(role):
            # The tries are spent on a role that waited in Landing Zone while its employer's page was read (PRD 32.6a):
            # it holds no text, so it is a Followup needed role now, and the close below applies to it as to any.
            role.status = stages.FOLLOWUP_NEEDED
        # The last try found the page unreadable: the code has no other way to the text, so a Followup needed role is
        # closed as noise (`noise.close` keeps the owner's roles and a board page still to read). A block is a stop's.
        if (result == UNREADABLE and not note.startswith(noise.FEED_CLOSED_NOTE)  # kept, never closed for that
                and await noise.close(session, role, note, link=row.link)):
            role.browser_note = None
    return state


async def _place_out(session: AsyncSession, row: BrowserItem, role: Opportunity | None, posting: JobPosting | None,
                     place: str | None, way: str | None, note: str, now: datetime) -> str:
    """The app's code read the top of a posting's page and its place is a clear mismatch with the owner's place rule
    (`top_of_page`): the place goes on the role, the gates run again, and the role is Gated out with the gate's own
    reason, kept. A posting added by the owner has no role: nothing is set. A role the gates do not stop (its own place
    stands, and the gate passes it) is a read that found nothing: the normal try, so the tries bound it."""
    from app.jobsearch.research import settle  # the settling reads the runs; imported here, never at the top

    if posting is not None or role is None:
        return DONE
    stated_place.keep_facts(role, {"location": place, "work_mode": way})
    await settle.roles(session, [role], cause="The posting's page states a place the work location rule rules out")
    if role.status == stages.GATED_OUT:
        role.browser_note = None
        return DONE
    return await browser_leases._retry(session, row, now)


async def _site_item(session: AsyncSession, owner: str, row: BrowserItem, entry: MissionRun, result: str, note: str,
                     now: datetime, breaks_skill: bool = True) -> str:
    """A `scan` or `map` item handed back. Returns the item's new state. `breaks_skill`: the failure says something of
    the runbook (`fault.Verdict.breaks_skill`); a site that did not answer or our own browser failing does not, so it
    retires no runbook and counts toward no switching off."""
    rows = (await br.browser_sites(session, owner)).get(row.site or "", [])
    if row.kind == SCAN:
        if result != FINISHED and breaks_skill:
            await br.no_longer_fits(session, rows, note)  # failed: the runbook no longer fits; the site is mapped again
        return DONE
    if result == FINISHED:
        if row.site not in ((entry.started or {}).get("learned") or {}):
            raise BrowserWorkError("hand in the runbook with browser.skill first (it must be kept), or hand the item "
                                   "back as failed with why")
        return DONE
    if breaks_skill:
        await br.learn_failed(session, rows, note)
    return await browser_leases._retry(session, row, now)


async def _record(session: AsyncSession, owner: str, row: BrowserItem, result: str, note: str, now: datetime) -> str:
    """A `record` item the app's code handed back: finished (the traffic is kept, or the page had none a recipe could
    repeat), or failed: tried again after the owner's `unreadable_retry_hours`, and after their `unreadable_tries` the
    request for the recording ends as failed.
    Returns the item's new state."""
    from app.jobsearch.browser.recipes import record as recipe_record

    if result == FINISHED:
        return DONE
    state = await browser_leases._retry(session, row, now)
    if state == STUCK:
        await recipe_record.give_up(session, owner, row.site or "", note)
    return state


async def _listing(session: AsyncSession, owner: str, row: BrowserItem, role: Opportunity, result: str, url, note: str,
                   raw: bytes | None, now: datetime) -> str:
    """A `listing` item the app's code handed back: a followed board's role's posting page, read in its own browser
    (docs/PRD.md 48.14). Only the app's code hands one back (no session is given one), so each outcome is a result.

    - `text`: the page's read-out (JSON, `raw`: `capture.READ_KEYS`) is kept as the posting's own copy by
      `capture.keep`: its text is the posting's text where it holds none, its chip the posting's way of working. Never
      `posting_text.take` of the page as the employer's text: the description of the role stays empty, since the
      employer's posting is what is read, unless the employer's text is out of reach (the owner, 2026-11-05: its site
      refused, the posting is gone, the lookup found none), when the page's text becomes the role's description,
      labelled as the board's copy (the board-copy module's `apply`: only a role that needs it, which is what this item
      was made for when the role is not in Followup needed). A read-out the app would not keep (no whole text, a removed
      page, a posting that is not this role's) is refused, and the caller hands back `unreadable`; nothing is kept for
      it, no raw copy, because a raw copy by the page reader counts the posting as read and the item would drop with the
      role in Followup needed and no note.
    - `gone`: the role ends as `posting_gone`, with no raw copy.
    - `unreadable`: a try that found nothing, tried again after the owner's `unreadable_retry_hours`; after their
    `unreadable_tries` the item is stuck, the
      reason on the role's card, and the role stays in Followup needed.

    Returns the item's new state."""
    from app.jobsearch.browser import code as browser_code  # it reads this module
    capture = registry.board_reader("capture")  # it reads the browser code, which reads this module
    board_copy = registry.board_reader("copy")

    if result == TEXT:
        if capture is None or board_copy is None:
            raise BrowserWorkError("the app has no reader of this board's pages")
        try:
            view = json.loads((raw or b"").decode("utf-8"))
        except ValueError:
            view = None
        if not isinstance(view, dict):
            raise BrowserWorkError("the page's read-out is not JSON: hand the item back as unreadable")
        posting = await session.get(JobPosting, row.posting_id) if row.posting_id is not None else None
        if posting is None or posting.opportunity_id != role.id:
            raise BrowserWorkError("the posting this page was read for is no longer this role's")
        text = (view.get("text") or "").strip()
        if view.get("state") == browser_code.STATE_REMOVED or not text:
            raise BrowserWorkError("the read-out holds no text, or says the page is removed: hand back unreadable "
                                   "or gone")
        if said := whole.refusal(text, f"the {browser_pace.site_name(row.domain)} posting's text"):
            raise BrowserWorkError(f"text refused: {said}")
        own = await capture.holds_employers_text(session, owner, role)
        await capture.keep(session, posting, view, employers_own=own, now=now)
        await board_copy.apply(session, role, now)  # a role whose employer's text is out of reach takes the copy
        role.browser_note = None
        return DONE
    if result == GONE:
        await quiet.end_gone(session, role, squash(url) or row.link or "", note,
                             CODE_CHECKER if browser_pace.is_code(row.leased_by) else None)
        role.browser_note = None
        return DONE
    state = await browser_leases._retry(session, row, now)
    if state == STUCK:
        role.browser_note = note
        if result == UNREADABLE and await noise.close(session, role, note, link=row.link):
            role.browser_note = None  # the copy route has failed by code too: a Followup needed role is closed as noise
    return state


def _what(row: BrowserItem, role: Opportunity | None, names: dict[str, str]) -> str:
    if row.kind in (SCAN, MAP):
        return names.get(row.site or "", row.site or row.domain)
    if role is not None:
        return f"{role.title} at {role.company}"
    return row.link or row.domain


async def _light(session: AsyncSession, owner: str, sid: str, result: str, url: str | None,
                 note: str | None) -> light_check.Verdict | None:
    """The one ping of a failed page read (`light_check`), or None when the hand-back is not one: a block
    (never a cookie notice, our own browser failing, or a 429 the site already gave: that wait is as before) or a
    failure that says the site did not answer. Made by the app's own fetcher for the host of the page, with no
    transaction open (the item is read first, then the session's transaction ends)."""
    failed = result == BLOCKED or (result in (FAILED, UNREADABLE) and host_stops.is_site_down(note))
    if not light_check.on:
        return None
    if not failed:
        if squash(url):  # the page loaded: the connection works (an answer ends a run of failed pings)
            light_check.answered(br.web_address(squash(url)))
        return None
    if (host_stops.is_cookie_notice(note) or host_stops.is_own_failure(note) or host_stops.is_rate_limit(note)):
        return None
    row = await browser_leases._held_item(session, owner, sid)
    if row is None:
        return None
    address = br.web_address(squash(url)) if squash(url) else ""
    address = address or br.web_address(row.link or "") or f"https://{row.domain}/"
    if host_stops.stopped_reason(address):
        return None  # a host that is stopped or resting is not asked, not even for a ping: a stop holds
    if result == BLOCKED and host_stops.REFUSAL_NAMED.search(note or ""):
        # The page answered (a bot check, a 403): an answer is an answer, and a ping that does not connect must not
        # turn it into a site that is down (found in the 2026-12-01 code review, fetch-pacing-03; PRD 28.5e).
        light_check.answered(address)
        return None
    await db.release_if_free(session)
    fetch = polite.make()
    try:
        return await light_check.after(fetch, address)
    finally:
        await fetch.close()


def _tally_settled(row: BrowserItem, result: str, state: str, now: datetime, own_down: bool) -> None:
    """What the day's tally keeps of a settled item (docs/PRD.md 28.8c, 50.5a): a code-only item (Follow up's) marks its
    hour cell in `ran:followup`, since Follow up opens no mission run to show its hours, and any other item (a
    session's) marks its hour in `ran:read_browser`; a text taken (a read item that ended done with the result text,
    from a session or from code) adds one to `done:texts`, which the night's left list shows as filled. In memory
    only, never raises, no database."""
    if own_down:
        return
    day = hours.day_of(now)
    if row.code_only:
        day_tally.member(day, RAN_FOLLOWUP, hours.cell_start(now).isoformat())
    else:  # a session's item: Read in your browser worked in this hour, whether or not a run span covers it
        day_tally.member(day, RAN_BROWSER, hours.cell_start(now).isoformat())
    if row.kind == READ and result == TEXT and state == DONE:
        day_tally.add(day, DONE_TEXTS)


async def hand_back(session: AsyncSession, owner: str, item_id, result, url=None, text=None, note=None, title=None,
                    company=None, source_kind=None, now: datetime | None = None, *, sid: str | None = None,
                    raw: bytes | None = None, final: bool = False, place: str | None = None,
                    way: str | None = None, posted: str | None = None) -> dict:
    """What came of the item the calling session holds (the door's `browser.hand_back`), and what it does: see the
    module's text. A hand-back with a problem is refused with what to fix, and the item stays the session's. The
    domain's next page is held `PAGE_GAP` off; a block cools the domain instead (`COOLING`) and uses no try. `sid`:
    the app's own code-first worker (`browser/code.py`), which has no run of its own; else the calling session.
    `place` and `way`: what the app's code read at the top of a posting's page for `PLACE_OUT`, its one result no
    session may send (`top_of_page`). `posted`: the day a job system's own answer gave for a text; only the app's code
    sends it (a session's is never taken, the door has no such field)."""
    now = now or datetime.now(UTC)
    sid = sid or browser_pace._asker()
    code = browser_pace.is_code(sid)
    verdict = await _light(session, owner, sid, result, url, note)
    if not code:  # it may insert the session's run (a KEY SHARE on the mission's row): lock that row first
        await browser_pace.lock_mission(session, owner)
    # A result in hand is never thrown away: an item past its time box that nothing has timed out yet (the next page
    # load's heartbeat, any next_item, the schedule's look) is still taken.
    row = await browser_leases._held_item(session, owner, sid)
    if row is None or str(row.id) != squash(item_id):
        if not code and await browser_leases._timed_out_last(session, owner, sid):
            raise BrowserWorkError("that item ran past its time box and was handed back as timed out (it is tried "
                                   "again later): call browser.next_item")
        raise BrowserWorkError("that is not the item you hold: call browser.next_item")
    if result not in RESULTS[row.kind] and not (code and result == PLACE_OUT and row.kind == READ):
        raise BrowserWorkError(f"result for a {row.kind} item is one of {', '.join(RESULTS[row.kind])}")
    # what an item of this kind hands back when it failed
    honest = {SOURCE: NOT_FOUND, READ: UNREADABLE, LISTING: UNREADABLE}.get(row.kind, FAILED)
    if result == BLOCKED and host_stops.is_cookie_notice(note):
        say_refused("cookie_notice", length=len(squash(note)), kind=row.kind)
        # A cookie or consent banner is no block and no stop (the owner, 2026-11-04): it is accepted, and the page read.
        raise BrowserWorkError(
            "a cookie or consent banner is not a block: click its option that accepts the cookies (Accept "
            "all, I agree, Got it), or close it, then read the page and hand back what you "
            "found; a banner with no accept option is read past. If the page still cannot be read, "
            f"hand back `{honest}` with why")
    # One verdict for the whole ladder (`fault.judge`): the ping, then the words. A ping that says the app's own
    # connection is down, our own browser failing, the site not answering and a posting taken down are no refusal, no
    # stop and no rest; what is left of a blocked page is the site refusing (or asking for a rest).
    ping = verdict.kind if verdict is not None else None
    fault_verdict = fault.judge(fault.Note(note, ping))
    whose = fault_verdict.whose
    own_down = whose is fault.Whose.OUR_LINE
    told_whose = whose if own_down or result == BLOCKED else None  # a failed page's fault, as the run tells it
    if own_down:
        # Three sites in a row did not answer their pings: it is our own connection, not this site. No
        # refusal and no failure: the item waits, no try used, and reading is paused (`light_check`).
        result = honest
        note = _with_suffix(note, "(the ping of this site and two others failed: this app's connection is down)")
    elif result == BLOCKED:
        if whose is fault.Whose.SITE_DOWN or whose is fault.Whose.OUR_CODE:
            # The site did not answer (a ping, a 5xx, a closed connection, a timeout; the owner, 2026-11-19) or our own
            # browser failed (a tab that would not open, a DevTools error): no refusal, no stop and no rest. The item
            # goes back as a plain failure, on the normal tries.
            result = honest
            if ping == fault.PING_DOWN:
                note = _with_suffix(note, "(the ping found the site down)")
        elif (whose is fault.Whose.SITE_GONE and not code and row.kind in (SOURCE, READ)
                and (not url or br.domain(br.web_address(squash(url))) in ("", row.domain))):
            # A posting's page that answered 403 and shows no bot check is a posting taken down, not a block (the owner,
            # 2026-11-23: "only the first two. Two postings being removed isn't a sign the site is blocking us."): it
            # is gone like a 404, and counts toward no stop or pause.
            result = GONE
    needs = {NOT_FOUND: "say why no posting was found", UNREADABLE: "say why the page could not be read in full",
             BLOCKED: "say what the page showed (a CAPTCHA, a block or rate-limit page)",
             GONE: "give the words the page showed", FAILED: "say why"}
    kept_note = _note(note, needs.get(result))
    # A page that could not be loaded at all (a time out, a network-level load error) counts like a site that is down
    # (the owner, 2026-12-08: "yes count it like a site that's down"): no try, no closing, a later day. The app's own
    # code says so in the note's start (`NO_LOAD_NOTE`); a session's note is its own words, so the digest's mark says
    # it.
    # Our own connection being down keeps its quarter of an hour (`own_down`); every other failure is as it was.
    marked = str(row.id) in _unloaded
    _unloaded.discard(str(row.id))
    unloadable = (not own_down and result in (NOT_FOUND, UNREADABLE, FAILED)
                  and (marked or (kept_note or "").startswith(browser_pace.NO_LOAD_NOTE)))
    # A block cools the domain of the page that blocked (an employer's page that answered 403 after a
    # board item's Apply must not cool the board's domain). For `source`, where Apply leads is the result itself.
    blocked_at = row.domain
    rate_limited = host_stops.is_rate_limit(kept_note)  # decided on the session's words, before the address is added
    stop_key = host_stops.item_key(row)  # a stop is the host that refused, not its domain (`host_stops.py`)
    if result == BLOCKED:
        address = br.web_address(squash(url)) if squash(url) else ""
        blocked_at = br.domain(address) or row.domain
        stop_key = host_stops.scope_key(address) if address else stop_key  # its employer's board on a shared host
        if host_stops.domain_of(host_stops.host_of_key(stop_key)) != blocked_at:
            stop_key = blocked_at
        if row.kind == SOURCE and blocked_at != row.domain and not code:
            raise BrowserWorkError(
                "where Apply leads is this item's result: hand it back as found with that address, even when that "
                "page answers 403 or shows a CAPTCHA (reading its text is a separate read item); "
                "blocked is only for the listing's own site")
        if address:
            kept_note = f"{kept_note} (at {address})"[:NOTE_MAX + 200]
    entry = None if code else await browser_leases.session_run(session, owner, sid, now)
    role = await session.get(Opportunity, row.role_id) if row.role_id is not None else None
    stops = result == BLOCKED and not rate_limited  # a refusal stops; a rate limit rests
    # A refusal or bot check is a stop for the domain (`host_stops.py`): the first pauses it to the owner's next off
    # hours start and the second, after that pause, is for good (the owner, 2026-11-19); a site whose runbook says its
    # stop ends is stopped to then at every refusal (PRD 48.14 d). Made first: the item and the role are settled by
    # what it came to.
    held = await host_stops.stop(session, owner, stop_key, now, kept_note) if stops else None
    if stops and row.kind != RECORD and bot_checks.looks_like(kept_note):
        # A bot check is counted (Where to look). A recording's own detectors count theirs where they see it
        # (`recipes/record.py`, `page_run.py`), so a recording's hand-back adds none a second time.
        own_browser = registry.own_browser(row.link)
        via = (bot_checks.BOARD if own_browser else bot_checks.CODE) if code else bot_checks.SESSION
        host = br.host_of(address) or br.host_of(row.link) or row.domain
        await bot_checks.add(session, owner, host, via, now)
    ends_at = held.stopped_until if held is not None and host_stops.in_force(held, now) else None
    ends = ends_at is not None
    no_tab = own_down or (result in (NOT_FOUND, UNREADABLE) and row.kind in (SOURCE, READ, LISTING)
                          and _no_tab(row, kept_note)) or (  # or a recording the browser never began
        row.kind == RECORD and result == FAILED and str(row.id) in _tab_failed)
    _tab_failed.discard(str(row.id))
    wait_until = _wait_until.pop(str(row.id), None)
    # The same failure twice in one day: no try, and the item waits for the first ticked hour of a later day
    # (`leases.repeats_today`). Not for a last try the app's code made final (a page that crashed the tab twice), our
    # own connection being down, nor an item with nothing to settle.
    repeat_until = (None if final or own_down or unloadable or (row.kind in (SOURCE, LISTING) and role is None)
                    or row.kind not in (SOURCE, READ, LISTING, RECORD) else await browser_leases.repeats_today(
            session, row, result, kept_note or squash(url) or None, now))
    if row.kind in (SOURCE, LISTING) and role is None:
        state = DROPPED
    elif result == BLOCKED:
        # Only a rate-limit page is a rest. A stop that ends (a first refusal's pause, or a night's) leaves the item
        # waiting for its end, no try used, and no note on the role (the item is not given up on); a stop for good (the
        # second refusal) ends it stuck with the reason on the role.
        state = STUCK if stops and not ends else WAITING
        if stops and not ends and role is not None:
            role.browser_note = f"{blocked_at} is stopped: {kept_note}"[:NOTE_MAX + 100]
    elif unloadable:
        from app.jobsearch.browser import takeable  # it reads the leases, which read this module
        from app.jobsearch.work import hours as grid  # `hours` is a number of hours further down

        settings = (await profile_store.current(session, owner)).settings
        state, row.next_at = WAITING, grid.later_day_tick(settings, takeable.grid_of_item(bool(row.code_only)), now)
    elif repeat_until is not None:
        state, row.next_at = WAITING, repeat_until  # failed this way earlier today: no try, a later day's first tick
    elif no_tab:
        # no try used: the page was never seen; a host that rests or a path robots.txt refuses waits for that to end
        state, row.next_at = WAITING, max(now + TAB_RETRY, wait_until or now)
    elif row.kind == SOURCE:
        assert role is not None
        state = await _source(session, owner, row, role, result, url, text, kept_note, source_kind, now, raw, final)
    elif row.kind == READ:
        await _settle_now(session, owner, row, final)
        state = await _read(session, owner, row, result, url, text, kept_note, title, company, now, raw, place, way,
                            posted if code else None)
    elif row.kind == LISTING:
        assert role is not None
        await _settle_now(session, owner, row, final)
        state = await _listing(session, owner, row, role, result, url, kept_note, raw, now)
    elif row.kind == RECORD:
        await _settle_now(session, owner, row, final)
        state = await _record(session, owner, row, result, kept_note, now)
    else:
        if entry is None:
            raise BrowserWorkError("the app's code hands back only source, read, record and listing items")
        state = await _site_item(session, owner, row, entry, result, kept_note, now, fault_verdict.breaks_skill)
    pace = await browser_pace._pace(session, owner, blocked_at)
    if result == BLOCKED:
        if not ends:  # a stop that ends is not a block in a row: a slow-down after it rests an hour, then eight
            pace.blocks = (pace.blocks or 0) + 1
        if ends_at is not None:
            row.next_at = ends_at
        elif stops:
            row.done_at = now
        else:
            cool_until = now + (COOLING[0] if pace.blocks == 1 else COOLING[1])
            pace.cool_until = pace.next_page_at = row.next_at = cool_until
            if pace.blocks >= 2:  # rested again before a success: an added site is read more slowly from now on
                await added.slow_down(session, owner, blocked_at)
        if blocked_at != row.domain:  # the item's own domain only keeps its page gap
            own = await browser_pace._pace(session, owner, row.domain)
            own.next_page_at = max(aware(own.next_page_at) or now, now + browser_pace.page_gap(row.domain))
    else:
        # only a page that was read ends a run of blocks
        if not (own_down or no_tab or unloadable or result in (FAILED, UNREADABLE)):
            pace.blocks = 0
        pace.next_page_at = max(aware(pace.next_page_at) or now, now + browser_pace.page_gap(blocked_at))
        if result in (FOUND, EASY_APPLY, TEXT, FINISHED, PLACE_OUT):  # a page was read: a first refusal is forgotten
            await host_stops.clear_count(session, owner, host_stops.item_key(row), now)
    row.state, row.leased_by, row.lease_until, row.due_by = state, None, None, None
    _tally_settled(row, result, state, now, own_down)
    if result == BLOCKED and stops:
        await session.flush()
        await host_stops.end_waiting(session, owner, now)
    row.last_result, row.last_note = result, kept_note or (squash(url) or None)
    if state in (DONE, DROPPED):
        row.done_at = now
    browser_leases._log(session, row, sid, result, kept_note or squash(url) or None, now)
    if entry is not None:
        started = dict(entry.started or {})
        names = {h: br.site_name(rs) for h, rs in (await br.browser_sites(session, owner)).items()}
        started["items"] = [*(started.get("items") or []), {
            "kind": row.kind, "result": result, "domain": row.domain,
            "blocked_at": blocked_at if result == BLOCKED else None, "what": _what(row, role, names),
            "note": kept_note or None, "whose": told_whose.value if told_whose is not None else None}][-RUN_ITEMS:]
        started["fault_tally"] = browser_leases.tally(started.get("fault_tally"), told_whose)
        started["last_call"] = now.isoformat()
        entry.started = started
        entry.summary = browser_leases.summary_words(started)
    await session.flush()
    reply: dict = {"ok": True, "result": result, "item": state}
    if result == BLOCKED and stops:
        reply["note"] = (
            f"{blocked_at} is stopped until {ends_at.isoformat()}, its first ticked hour after the pause: a refusal is "
            "a stop. Its items wait for then." if ends_at is not None and held is not None and not held.refusals else
            f"{blocked_at} is paused until {ends_at.isoformat()}, its first ticked hour after the pause: its first "
            "refusal. Its items wait for then; a refusal after that stops it for good." if ends_at is not None else
            f"{blocked_at} is stopped for good: its second refusal. Its other items end with the reason.")
    elif state == STUCK:
        reply["note"] = f"That was its last try ({row.tries}): it is left for the owner, with your reason."
    elif own_down:
        reply["note"] = ("The app's own connection looks down (pings of three sites in a row failed), so this "
                         "used no try and reading is paused until one passes.")
    elif unloadable:
        reply["note"] = ("The page could not be loaded at all, which counts like a site that is down: no try was used, "
                         "and it waits for the first ticked hour of a later day.")
    elif repeat_until is not None:
        reply["note"] = ("That failed the same way as the try before it today, so it used no try: it waits for the "
                         "first ticked hour of a later day.")
    elif no_tab:
        reply["note"] = ("The browser would not open a tab, so this used no try: it goes back in the queue. If tabs "
                         "still do not open, stop taking items.")
    elif state == WAITING and result != BLOCKED:
        hours = (await profile_store.current(session, owner)).settings.unreadable_retry_hours
        reply["note"] = f"It will be tried again in {hours} {'hour' if hours == 1 else 'hours'}."
    elif result == BLOCKED:
        until = aware(pace.cool_until)
        reply["note"] = f"{blocked_at} rests until {until.isoformat() if until else 'later'}."
    reply["next"] = ("The app is restarting: you have finished. Reply with one line and stop."
                     if availability.draining(owner, now) else "Call browser.next_item for your next item.")
    return reply
