"""Go's checks: before a role's page opens, the role is checked (the owner, 2026-10-16), one role at a time in the order
Launch takes them (`Examiner`, the owner, 2026-11-24), and the batch is refilled.

1. **The mail** (`mail/reader.py`, read-only): a confirmation that the owner already applied moves the role to Applied,
with
   the mail's date and subject on its history, and it is skipped. An unsure match blocks nothing and is noted.
2. **The posting.** The main test (the owner, 2026-10-16) compares the page the role's text was read from with the
   posting held (`compared`, `posting_match.py`): the text there is open, part of it is open and flagged "posting
   changed" on the history (`note_changed`), neither its text nor its title is closed. Code takes a match only as
   evidence it is open. The quick signals beside it: in code first (`open_state`) the
   job system's own answer for the posting (a drawn system's board search, its reader's `listed`: a posting it does not
   find is closed), else the page, read
   politely (`polite.py`: robots.txt, a request a second to a host, an honest user agent). A 404 or 410, a schema.org
   JobPosting whose `validThrough` has passed, or a page that says it no longer takes applications or is missing (the
   one list, `closed_words.py`), is closed: the role
   ends as Gone Quiet, "the posting went", with that evidence (`quiet.end_gone`). Code says "open" only on
   evidence (the job system's own text, or a JobPosting whose `validThrough` has not passed): a plain page that merely
   says nothing proves nothing, because many pages draw "no longer accepting applications" only in a browser.
   What code cannot tell (a job board's page, one that refuses the app, one that says nothing) is looked at once by
   the page browser (Camoufox: one page load, under its job system's turn, `browser_verdict`) before the page opens in
   the owner's browser (the owner, 2026-11-24: "The page is checked for if its still active"); closed there ends the
   role the same way. Still unknown after that counts as open, and a page the app could not read stays a priority
   browser `read` item (`browser_queue._wanted`) that lives `BROWSER_LIFE`. The app's Chrome is not used: the page
   browser never loads a host only its own browser reads, which counts as open.
3. **The line**: `prepare` walks the line (Ready to apply, then Application is ready, in the board's order:
   `board.ready_line`), role by role, until `ready_to_launch_size` roles pass or the line runs out. A role with no
   apply link is skipped. A role at an employer applied to within `days_between_employer_applications` days is
   skipped too (`employer_gap`).

A role checked in the last `posting_check_fresh_hours` is not checked again (the night's pre-check, `precheck`, from
`posting_check_from`,
runs the same checks on the next batch and its refill so Go is quick). Nothing here clicks Apply or fills a form, and
nothing is written to the mailbox.

4. **The check on entering Ready to Launch** (the owner, 2026-11-06, docs/PRD.md 24.16): a role that comes into Ready to
Launch, by the deck, a star or the owner's hand, is checked at once and at any hour (`check_entered`, a step of the
pipeline's turn after the queue is balanced), without waiting for Go: the posting check of step 2 in code, with the page
of the role's own source compared with the posting held (`compared`). The result is on the role (`go_check`,
`go_checked_at`, a line of its history and its row's words). A posting that is gone ends the role as in step 2, and it
leaves Ready to Launch with its reason; a page that refuses the app, or a job board's, is looked at by the browser as
the owner's own item (`browser_checks`, priority 0, at any hour). A page that
said nothing either way (a timeout, a posting drawn in the browser, no answer: `UNKNOWN`, which Go counts as open) is
not: it says so on the role and Launch checks it again before its tab opens, so a short outage never queues a read for
every role that came in. At most `postings_per_check` roles are checked in one call, the rest by the next. Go's own run
still checks the role (the owner's mail for an application already sent, the posting again) unless the browser's check
is waiting (`_fresh`). Services flush; the route or the night's task commits."""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, timezone
from urllib.parse import urljoin, urlparse, urlsplit

import httpx
from sqlalchemy import case, func, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.jobsearch import adapters, as_read, ats, consent, stages
from app.jobsearch.address import is_board_link
from app.jobsearch.browser import launch_link, posting_match
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import bot_checks, host_stops, polite
from app.jobsearch.fetch.fault import judge as judge_fault
from app.jobsearch.fetch.polite import Fetcher, Refused
from app.jobsearch.mail import login as mail_login
from app.jobsearch.mail import reader as go_mail
from app.jobsearch.mail import sync as mail_sync
from app.jobsearch.missions import busy
from app.jobsearch.models import (
    ORIGIN_EMAIL,
    ORIGIN_TRACKER,
    STAGE_MOVES_AT,
    Employer,
    Opportunity,
    StageMove,
    posting_still_sought,
)
from app.jobsearch.pipeline import board, quiet
from app.jobsearch.postings import closed_page
from app.jobsearch.postings import closed_words as phrases
from app.jobsearch.postings import dates as posted_dates
from app.jobsearch.postings import text as posting_text
from app.jobsearch.profile import store as profile_store
from app.jobsearch.writing import packets
from app.mailmine import imap
from app.mailmine.message import Seen, scrub_quote
from app.sites import registry
from app.timeutil import aware, owner_today, owner_zone, utc_now
from app.trail import service as trail

log = logging.getLogger(__name__)

#: How long a browser check stays in the browser's queue: a short life, so a stale check never lingers.
BROWSER_LIFE = timedelta(hours=2)
#: How long the posting check of one role may take in code.
FETCH_SECONDS = 20.0
#: The longest one page of the page browser may take, the wait for its job system's turn (`groups.PAGE_TURN_WAIT`, 120
#: seconds) included.
BROWSER_SECONDS = 240.0
#: How long a role's check stays good, the night's pre-check's window and how many roles a call checks are the owner's
#: (Missions, Open my apply tabs: `Settings.posting_check_fresh_hours`, `posting_check_from`, `posting_check_until`,
#: `postings_per_check`).
#: What `go_check` holds: the posting is open (or nothing said it closed), or a browser checks it. The check made when
#: a role comes into Ready to Launch (`check_entered`) holds `ENTERED` (the posting was found open), `LOOKING` (code
#: could not read the page: the browser looks, `browser_checks`) or `UNCLEAR` (the page said nothing either way, and
#: Launch checks it again). Go's own run takes none of them as its check (`_fresh`), since it reads the owner's mail
#: too, and checks the role itself.
OPEN, BROWSER, ENTERED, LOOKING, UNCLEAR = "open", "browser", "entered", "looking", "unclear"
#: `check_entered` checks the owner's `postings_per_check` roles in one call: each page may take `FETCH_SECONDS`, and
#: the calls run in the pipeline's turn, so a long list of entries is taken a deck at a time (the turn goes on to the
#: rest). The two that wait for a browser's look (`browser_checks`).
BROWSER_LOOKS = (BROWSER, LOOKING)
#: What a posting check finds. `CHANGED`: the posting is up, in other words than the text held (it counts as open).
CLOSED, UNKNOWN, UNREADABLE, CHANGED = "closed", "unknown", "unreadable", "changed"
#: The statuses that say a page won't let the app read it (a browser looks instead).
REFUSING = (401, 403, 429)
APPLIED_EVENT, UNSURE_EVENT = "applied_in_mail", "mail_maybe_applied"
BROWSER_EVENT, CHANGED_EVENT = "go_browser_check", "posting_changed"
#: The history line of the check made when a role comes into Ready to Launch (`check_entered`).
READY_CHECK_EVENT = "ready_check"


@dataclass
class Outcome:
    """The roles to open, in order, and what was skipped (one short line each) and noted."""

    ready: list[Opportunity] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    #: The employer gap (`employer_gap`), read once: the days, and the days each employer's counted applications began.
    gap: _Gap | None = None


_web, _bare, _links = launch_link.web, launch_link.bare, launch_link.addresses


def link_of(role: Opportunity) -> str | None:
    """The address Go opens (`launch_link.link_of`): the employer's own posting when sourcing found it (`source_url` of
    kind "employer"), else the apply link, else the role's link; the first of those that is not a bare home page, else
    the first that is a web address."""
    return launch_link.link_of(role)


#: The stages a role is in after an application was made to its employer, bar Gone Quiet (`_gap`): Applied, in a
#: discussion, rejected, withdrawn.
APPLIED_STAGES = (stages.APPLIED, stages.ACTIVE_DISCUSSION, stages.REJECTED, stages.WITHDREW)


#: How many applications at one employer within the days hold the next one (the owner, 2026-11-30: "No, the rule was
#: Two within 60 days. Meaning pause the third. A spot clears if one is actively rejected."). Not
#: `GateSet.employer_limit_count`, which limits open applications (`pipeline.employer_limit`).
GAP_APPLICATIONS = 2


@dataclass
class _Gap:
    """`Settings.days_between_employer_applications` and, by employer key, the day each application that counts began
    (oldest first, those inside the days only)."""

    days: int
    today: date
    last: dict[str, list[date]]


def _counted(gap: _Gap, key: str) -> list[date]:
    return gap.last.get(key, [])


def _opens(gap: _Gap, key: str) -> date | None:
    """The day a place at the employer is next expected: the day the count falls below two. None when it is not held."""
    days = _counted(gap, key)
    if len(days) < GAP_APPLICATIONS:
        return None
    return days[len(days) - GAP_APPLICATIONS] + timedelta(days=gap.days)


def _key(employer_id: object, company: str) -> str:
    return str(employer_id) if employer_id else "name:" + employers.key_of(company)


def gap_key(role: Opportunity) -> str:
    """The key the employer gap counts a role under: its employer record when it has one, else its company name
    (`employers.key_of`); the key of `employer_limit` too."""
    return _key(role.employer_id, role.company)


#: While a call holds `gap_shared()`, the gap it reads is kept here by (owner, day) for the rest of that call.
_SHARED_GAP: ContextVar[dict[tuple[str, date], _Gap] | None] = ContextVar("shared_employer_gap", default=None)


@contextmanager
def gap_shared() -> Iterator[None]:
    """For the length of one call (a page's request): the employer gap is read from the database once, however many
    of the call's steps ask for it (the board's challenger ledger, its gap-held reads and the day each gap ends each
    asked, a read of every Applied move of the owner's). Nothing is kept past the `with`: the next call reads anew."""
    token = _SHARED_GAP.set({})
    try:
        yield
    finally:
        _SHARED_GAP.reset(token)


async def _gap(session: AsyncSession, owner: str, out: Outcome, today: date) -> _Gap | None:
    """The employer gap as it stands (read once per Go, or once per call under `gap_shared`); None when the owner left
    it blank."""
    shared = _SHARED_GAP.get()
    if out.gap is None and shared is not None and (owner, today) in shared:
        out.gap = shared[owner, today]
    if out.gap is None:
        days = (await profile_store.current(session, owner)).settings.days_between_employer_applications
        last: dict[str, list[date]] = {}
        if days and days > 0:
            # Each application started within the days counts, whatever has become of it since (Applied, in a
            # discussion, withdrawn or gone quiet), except one actively rejected (the role's stage is Rejected, or it
            # was closed with the reason they said no): that frees its spot (the owner, 2026-11-30). A role of those
            # stages with no application move (a tracker import) counts from the day it was found, except Gone Quiet,
            # which may have ended without ever being applied to, and Withdrew, which the tracker also uses for a role
            # deferred and never applied to. An application move is a move to Applied, or to Active Discussion (a role
            # the mail moved there was applied to). A role's day is its newest Applied move, else its newest Active
            # Discussion move (the Applied day of a re-applied role is kept as it was).
            # The two stages are written into the statement, not sent as arguments, as the partial index of migration
            # 0215 (`ix_js_stage_moves_applications`, 78 of 312,000 moves) writes them: the planner matches an index's
            # condition to the statement's text, and an argument is never a match.
            moved_to = [literal_column(f"'{stage}'") for stage in (stages.APPLIED, stages.ACTIVE_DISCUSSION)]
            application = (
                select(Opportunity.company, Opportunity.employer_id, Opportunity.created_at, Opportunity.status,
                       Opportunity.ended_reason, Opportunity.origin, Opportunity.go_opened_at,
                       func.max(case((StageMove.to_status == stages.APPLIED, StageMove.at))),
                       func.max(case((StageMove.to_status == stages.ACTIVE_DISCUSSION, StageMove.at))))
                .outerjoin(StageMove, (StageMove.role_id == Opportunity.id) & StageMove.to_status.in_(moved_to))
                .where(Opportunity.owner == owner).group_by(Opportunity.id))
            # The two ways in are two statements, each read through its own index; one statement with an OR between
            # them read every role of the owner (0.4 s of 77,000 roles for the 1,600 that count).
            by_stage = await session.execute(application.where(Opportunity.status.in_(APPLIED_STAGES)))
            by_move = await session.execute(application.where(
                Opportunity.status.not_in(APPLIED_STAGES),
                Opportunity.id.in_(select(StageMove.role_id).where(StageMove.to_status.in_(moved_to)))))
            rows = [*by_stage.all(), *by_move.all()]
            for company, employer_id, created, status, reason, origin, opened, applied, discussed in rows:
                if status == stages.REJECTED or reason == stages.THEY_SAID_NO:
                    continue
                fallback = created if status in APPLIED_STAGES and status != stages.WITHDREW else None
                if origin not in (ORIGIN_TRACKER, ORIGIN_EMAIL) and applied is None and opened is None:
                    # A role (any origin but the tracker's or a mail's own) the mail reader moved into Active
                    # Discussion, with no Applied move and no Launch, was never applied to: its move is no application
                    # (the owner, 2026-12-07).
                    discussed = None
                    if status == stages.ACTIVE_DISCUSSION:
                        fallback = None
                moved = applied or discussed
                when = aware(moved or fallback)
                if when is None:
                    continue
                day = when.astimezone(owner_zone()).date()
                if (today - day).days < days:
                    last.setdefault(_key(employer_id, company), []).append(day)
            for found in last.values():
                found.sort()
        out.gap = _Gap(days or 0, today, last)
        if shared is not None:
            shared[owner, today] = out.gap
    return out.gap if out.gap.days > 0 else None


async def employer_gap(session: AsyncSession, owner: str, role: Opportunity, out: Outcome, today: date) -> str | None:
    """The line that says why a role is skipped: two applications at its employer began within the owner's number of
    days and none was rejected; None when the number is blank or fewer count. Nothing is changed on the role."""
    gap = await _gap(session, owner, out, today)
    opens = _opens(gap, gap_key(role)) if gap else None
    if gap is None or opens is None:
        return None
    return (f"Two applications to {role.company} in the last {gap.days} days; "
            f"a place is expected on {opens:%b} {opens.day}.")


async def gap_ends(session: AsyncSession, owner: str, today: date) -> dict[str, date]:
    """The day a place is next expected for each employer (`gap_key`) the gap holds: the day the older of its
    two counted applications passes the owner's number of days (a rejection frees one sooner). Empty when blank."""
    gap = await _gap(session, owner, Outcome(), today)
    if gap is None:
        return {}
    return {k: o for k in gap.last if (o := _opens(gap, k)) is not None}


async def gapped_employers(session: AsyncSession, owner: str, today: date) -> set[str]:
    """The employers (`gap_key`) with two applications counted within the owner's number of days
    (`employer_gap`): no role at one takes a deck or Ready to Launch place (`pipeline.rebalance`). Empty when blank."""
    gap = await _gap(session, owner, Outcome(), today)
    return {k for k in gap.last if _opens(gap, k) is not None} if gap else set()


#: The last zone on Earth to see a date end: a date-only `validThrough` is past only once the day has ended there.
_LAST_ZONE = timezone(timedelta(hours=-12))


def past(valid_through: object, today: date | None = None, now: datetime | None = None) -> date | None:
    """The day a JobPosting's `validThrough` names, when it has passed at `now` (the clock; `today` is no longer used).
    An instant (a time with `Z` or an offset, or an epoch) has passed when it is before `now`, and names the owner's day
    of it; a date-only value has passed only after that day has ended in the last zone on Earth (UTC-12), so a posting
    is never called closed on its last day anywhere."""
    now = aware(now) or utc_now()
    text = str(valid_through or "")
    if (when := posted_dates.instant(valid_through if isinstance(valid_through, int | float) else text)) is not None:
        return when.astimezone(owner_zone()).date() if when < now else None
    m = re.match(r"\s*(\d{4})-(\d{2})-(\d{2})", text)
    if not m:
        return None
    try:
        day = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None
    return day if datetime.combine(day + timedelta(days=1), time(), _LAST_ZONE) <= now else None


_past = past  # the name older callers and tests use


def ended_note(link: str, data: dict | None, now: datetime | None = None) -> str | None:
    """The sentence for a posting whose own `validThrough` has passed (`past`), or None: built here once, for Go's two
    reads and the page recipes' (`html_run.closed_note`)."""
    if day := past((data or {}).get("validThrough"), now=now):
        return f"{link}: the posting's own data says it took applications until {day:%d %B %Y}."
    return None


def closed_words(text: str | None) -> str | None:
    """A closed or missing phrase on the page (`closed_words.py`, the one list), or None."""
    return phrases.found(text)


def source_link(role: Opportunity | None) -> str | None:
    """The page the role's held text was read from (`Opportunity.source_url`), when it is a web address."""
    text = ((role.source_url if role is not None else None) or "").strip()
    return text if text.lower().startswith(("http://", "https://")) else None


def _page_key(url: str) -> tuple[str, str]:
    """An address as a page: its host without "www." and its path in lower case, without a language ("en-US")."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower().removeprefix("www.")
    path = "/".join(p for p in parts.path.lower().split("/") if p and not re.fullmatch(r"[a-z]{2}-[a-z]{2}", p))
    return host, path


def compared(role: Opportunity | None, link: str, text: str | None) -> posting_match.Match | None:
    """How much of the role's held posting the page at `link` carries (`posting_match.compare`), or None when there is
    nothing to compare: the role holds no text, or `link` is not the page the text was read from (an application form
    or a careers home does not carry the posting, and is not judged by it)."""
    held = posting_text.stashed_text(role)
    if role is None or not held:
        return None
    source = source_link(role)
    if source is None or _page_key(source) != _page_key(link):
        return None
    return posting_match.compare(role.title, held, text)


#: A posting's id in an address: a GUID, or a long number with at most a short prefix ("R13956", "JR0027479").
_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|"
                 r"(?<![a-z0-9])[a-z]{0,4}-?\d{4,}(?:-\d+)?(?![a-z0-9])")


def _ids(url: str) -> set[str]:
    parts = urlsplit(url.lower())
    return {m.group(0).lstrip("-") for m in _ID.finditer(f"{parts.path}?{parts.query}")}


def _site(host: str | None) -> str:
    """The registered name of a host: its last two labels, three under a country domain such as `co.uk`
    (`polite.platform_of`, the one list)."""
    return polite.platform_of(host or "")


_FRAME = re.compile(r"<iframe\b[^>]*?\bsrc\s*=\s*[\"']([^\"']+)", re.I)


def _framed(html: str, url: str) -> bool:
    """Whether the page draws part of itself in a frame from its own site (a job system that shows the posting so): what
    the page's own markup lacks may be in the frame, so it is not judged missing."""
    here = _site(urlsplit(url).hostname)
    return any(_site(urlsplit(urljoin(url, src)).hostname) == here for src in _FRAME.findall(html or ""))


def moved_away(link: str, final: str) -> bool:
    """Whether the page at `link` sent the browser on to another page of the same site that names none of the posting's
    ids (a job search, or the careers home): the posting is not there any more. A link that carries no id, a page that
    stayed where it was, and a move to another site (a tracking link on to the employer) say nothing."""
    if not final.lower().startswith(("http://", "https://")):
        return False
    here, there = urlsplit(link), urlsplit(final)
    if _site(here.hostname) != _site(there.hostname) or _page_key(link) == _page_key(final):
        return False
    ids = _ids(link)
    return bool(ids) and not any(i in final.lower() for i in ids)


async def open_state(fetch: Fetcher, link: str, today: date, role: Opportunity | None = None) -> tuple[str, str]:
    """Whether the posting at `link` still takes applications, as code can tell: `OPEN`, `CHANGED` (up, in other words
    than the text held), `CLOSED` (with the evidence), `UNREADABLE` (a job board, or a page that refuses the app: a
    browser looks) or `UNKNOWN` (counts as open). With `role`, the page is compared with the posting it holds
    (`compared`); in code that is only ever evidence the posting is up, never that it is gone (a page drawn in the
    browser has no text in its markup): the browser's look decides that."""
    if is_board_link(link):
        return UNREADABLE, "a job board's page, which the app does not read"
    found = ats.parse(link)
    if found and found.read and found.drawn:
        # A system that draws its postings in a browser: its page says nothing, so its reader's answer for the posting
        # is the one thing code can judge by. Every other system's page is read below, as any page is.
        adapter, board, ref = found.read.reader, found.read.board.parts, found.read.posting
        if getattr(adapter, "page_only", False):  # read only in the page browser: no plain call, the browser looks
            return UNREADABLE, "a job system read only in the page browser"
        listed = getattr(adapter, "listed", None)
        if listed is not None:  # a drawn system: the board's own search says whether the posting is still on it
            try:
                on_board = await listed(fetch, board, ref["url"])
            except (Refused, httpx.HTTPError, ValueError):
                on_board = None
            if on_board is False:
                return CLOSED, (f"{link} is no longer on the employer's {ats.label(found.system)} board: "
                                "its search finds no such posting.")
        try:
            with polite.posting_page():
                got = await adapter.detail(fetch, board, ref)
        except adapters.AdapterError as exc:
            if said := polite.posting_gone(link, exc.status):
                return CLOSED, said
            return UNKNOWN, ""
        except (Refused, httpx.HTTPError, ValueError):
            return UNKNOWN, ""
        text = (got or {}).get("text")
        if said := closed_words(text):
            return CLOSED, f'{link} says "{said}".'
        found = compared(role, link, text) if text else None
        if found is not None and found.verdict in (posting_match.CHANGED, posting_match.MISSING):
            return CHANGED, found.words()  # the job system's own answer for this posting: up, in other words
        return (OPEN if text else UNKNOWN), ""
    try:
        reply = await fetch.get(link, patient=False, posting=True)
    except polite.NotPublic:
        return UNKNOWN, ""
    except Refused as refusal:
        if judge_fault(refusal).no_answer:
            # the host rests or was stopped by the app's own record, or our own line is down: none of it is the site's
            # answer, and none says anything of the posting
            return UNKNOWN, ""
        return UNREADABLE, "the site does not let the app read it"
    except (httpx.HTTPError, ValueError):
        return UNKNOWN, ""
    if said := polite.posting_gone(link, reply.status_code, reply.text, reply.headers):
        return CLOSED, said
    if reply.status_code in REFUSING:
        return UNREADABLE, f"the site answered HTTP {reply.status_code}"
    if reply.status_code != 200 or "html" not in reply.headers.get("content-type", "html").lower():
        return UNKNOWN, ""
    page = reply.text
    data = adapters.job_posting(page) or {}
    if ended := ended_note(link, data):
        return CLOSED, ended
    text = adapters.html_to_text(page[:400_000])  # the whole page, for the comparison with the posting held
    if said := closed_page.closed_in_own_words(page[:400_000]):
        return CLOSED, f'{link} says "{said}".'
    found = compared(role, link, text)
    if found is not None and found.verdict == posting_match.MATCH:
        return OPEN, ""
    if found is not None and found.verdict == posting_match.CHANGED:
        return CHANGED, found.words()
    return (OPEN if data else UNKNOWN), ""


async def browser_page(link: str):
    """The page at `link` as the page browser (Camoufox) shows it, once its job system's one-site-at-a-time turn is held
    (`code.open_page`; tests replace this); raises BrowserUnavailable."""
    from app.jobsearch.browser import (
        code as browser_code,  # imported here: browser_code imports modules that import this one
    )

    return await browser_code.open_page(link)


def _site_name(address: str | None) -> str:
    """What the site at an address is called, by its runbook; the site otherwise."""
    runbook = registry.by_address(address)
    return runbook.name if runbook else "the site"


_SIGN_IN_PAGE = re.compile(r"/(?:authwall|login|signin|sign-in|uas/login|checkpoint)\b", re.I)


async def browser_verdict(link: str, today: date, role: Opportunity | None = None) -> tuple[str, str]:
    """Whether the posting at `link` still takes applications, as the page browser shows it (`page_verdict`);
    `UNKNOWN` when the browser could not load it or took too long, and when the host is stopped or resting: nothing is
    loaded there (a stop in force counts for nothing, and a load would only be one more request to a host held back;
    deep review 2, item 38)."""
    if host_stops.stopped_reason(link):
        return UNKNOWN, ""
    try:
        page = await asyncio.wait_for(browser_page(link), BROWSER_SECONDS)
    except Exception:  # unavailable, too slow, or anything else: it says nothing of the posting
        return UNKNOWN, ""
    return await checked_verdict(page, link, today, role)


async def checked_verdict(page, link: str, today: date, role: Opportunity | None = None) -> tuple[str, str]:
    """`page_verdict`, and a bot check the page shows is counted (`bot_checks`) and refused like any other: its host is
    stopped (`host_stops.record_fetch_refusal`: the first pauses it to the owner's next off hours start, a second after
    that stops it for good), with the reason that it showed a bot check. The verdict is still `UNKNOWN`: a check says
    nothing of the posting."""
    from app.jobsearch.browser import code as browser_code  # imported here, as `page_verdict` does

    if role is not None and not posting_text.is_stashed(role):  # a role that takes its text from a posting's copy
        async with db.read_session_factory()() as reader:  # the tab is compared with it (a read: no turn is taken)
            await posting_text.stash_texts(reader, [role])
    if browser_code.page_state(page.html, page.url or "") == browser_code.STATE_CHECK:
        where = page.url or link
        host = urlsplit(where).hostname or urlsplit(link).hostname or ""
        await host_stops.record_fetch_refusal(where if urlsplit(where).hostname else host, 403,
                                              f"{host} showed a bot check", bot_checks.CODE)
    return page_verdict(page, link, today, role)


def page_verdict(page, link: str, today: date, role: Opportunity | None = None) -> tuple[str, str]:
    """What a page the page browser shows says about the posting at `link` (`browser_verdict`).

    The main test is the posting held (`compared`, on the page its text was read from): its text there is `OPEN`, part
    of it `CHANGED`, neither its text nor its title `UNKNOWN` (lacking the posting is not proof it is gone).
    Beside it, quick signals: a 404 or 410, a board's
    removed-posting redirect, a `validThrough` that has passed, a closed or missing phrase (`closed_words.py`), or a
    move to another page of the site that names none of the posting's ids (`moved_away`) are `CLOSED`. A sign-in wall
    or a bot check is `UNKNOWN`, and so is a page with no posting data and fewer than `posting_match.MIN_PAGE_WORDS`
    words (not confirmed, not open). Anything else is `OPEN`."""
    from app.jobsearch.browser import (
        code as browser_code,  # imported here: browser_code imports modules that import this one
    )

    if said := polite.posting_gone(link, page.status, page.html):
        return CLOSED, said
    links = registry.board_reader("links")
    if links is not None and links.removed_redirect(page.url):  # a board sends a removed posting to a search page
        return CLOSED, f"{link} was taken down: {_site_name(page.url)} sent it on to a job search instead."
    if _SIGN_IN_PAGE.search(page.url or ""):
        return UNKNOWN, ""
    data = adapters.job_posting(page.html) or {}
    if ended := ended_note(link, data):
        return CLOSED, ended
    # What the posting check reads leaves out a cookie banner's words: they say nothing of the posting, and a page that
    # is only a banner then shows too little to judge (`posting_match.MIN_PAGE_WORDS`), not a drawn page without it.
    text = adapters.html_to_text(consent.without_banners(page.html))
    if said := closed_page.closed_in_own_words(page.html):
        return CLOSED, f'{link} says "{said}" (as the browser shows it).'
    if browser_code.page_state(page.html, page.url or "") == browser_code.STATE_CHECK:
        return UNKNOWN, ""  # a bot check hides the posting: what is missing from it says nothing
    found = compared(role, link, text)
    if found is not None and found.verdict == posting_match.MATCH:
        return OPEN, ""
    if found is not None and found.verdict == posting_match.CHANGED:
        return CHANGED, found.words()
    if moved_away(link, page.url or ""):
        return CLOSED, f"{link} sent the browser on to {page.url}, which is not the posting (as the browser shows it)."
    if (found is not None and found.verdict == posting_match.MISSING and not found.title and not data
            and not _framed(page.html, page.url or link)):
        return UNKNOWN, ""  # a page that lacks the posting may be a shell or an interstitial: not proof it is gone
    if not data and len(posting_match.words(text)) < posting_match.MIN_PAGE_WORDS:
        return UNKNOWN, ""  # too little drawn to judge, and no posting data: not confirmed, which is not open
    return OPEN, ""


async def note_changed(session: AsyncSession, role: Opportunity, link: str, said: str) -> None:
    """A posting still up in other words than the text held: flagged on the role's history (it counts as open)."""
    await trail.record(
        session, role.owner, event=CHANGED_EVENT, link=("opportunity", role.id),
        sentence=f"Posting changed: {role.title} at {role.company} is up, in other words than the text held.",
        detail=f"{link}: {said}" if said else link)


def _failed_today(role: Opportunity, now: datetime) -> bool:
    """Whether the role's packet failed today (the owner, 2026-12-07, deep review 2 item 46): its skip names a packet
    failure and was written on the owner's day (`go.py` stamps `go_checked_at` with it), and no ready packet has cleared
    it since (`packets.stale_go_skips`). The next press that day leaves it out, said; a later day tries it again."""
    stamped = aware(role.go_checked_at)
    return (packets.is_packet_failure_skip(role.go_skip) and stamped is not None
            and stamped.astimezone(owner_zone()).date() == now.astimezone(owner_zone()).date())


def _fresh(role: Opportunity, now: datetime, within: timedelta) -> bool:
    checked = aware(role.go_checked_at)
    return checked is not None and role.go_check in (OPEN, BROWSER) and timedelta(0) <= now - checked < within


async def _names(session: AsyncSession, role: Opportunity) -> go_mail.Names:
    own: list[str | None] = [role.company]
    aliases: list[str] = []
    if role.employer_id is not None and (employer := await session.get(Employer, role.employer_id)) is not None:
        own.append(employer.name)
        aliases = [str(a) for a in (employer.aliases or [])]
    return go_mail.employer_names(own, aliases)


def _mail_words(seen: Seen) -> str:
    return f'The mail of {seen.day:%d %B %Y} from {seen.sender_name}: "{scrub_quote(seen.subject, 160)}".'


@contextmanager
def _on_the_mails_day(session: AsyncSession, day: date) -> Iterator[None]:
    """The stage moves flushed inside are stamped with the mail's own day (the owner's noon, as `mail.act.dated`), so
    the gap and quiet clocks count from the day the application was sent, not the day Launch read the mail. A mail of
    today is left to the clock. The caller flushes inside the block."""
    info = session.sync_session.info
    if day >= owner_today() or STAGE_MOVES_AT in info:
        yield
        return
    info[STAGE_MOVES_AT] = datetime.combine(day, time(12), owner_zone()).astimezone(UTC)
    try:
        yield
    finally:
        info.pop(STAGE_MOVES_AT, None)


async def _applied(session: AsyncSession, owner: str, role: Opportunity, seen: Seen) -> None:
    with _on_the_mails_day(session, seen.day):
        role.status, role.ended_reason = stages.APPLIED, None
        await session.flush()
    await trail.record(
        session, owner, event=APPLIED_EVENT, tier="result", link=("opportunity", role.id),
        sentence=f"Applied: your mail says you applied to {role.title} at {role.company}.", detail=_mail_words(seen))


class _Mail:
    """The owner's confirmations, read once, the first time a role needs them."""

    def __init__(self, session: AsyncSession, owner: str, notes: list[str], today: date) -> None:
        self.session, self.owner = session, owner
        self.notes, self.today = notes, today
        self.read = False
        self.mails: list[Seen] | None = None

    async def get(self) -> list[Seen] | None:
        if self.read:
            return self.mails
        self.read = True
        who = await mail_login.find(self.session, self.owner)
        if who is None:
            self.notes.append(mail_sync.NO_MAILBOX)
            return None
        settings = (await profile_store.current(self.session, self.owner)).settings
        days, leave_out = settings.email_lookback_days, settings.mail_leave_out_tabs
        await db.release(self.session)  # the mailbox may take seconds: no transaction is held while it answers
        try:
            async with asyncio.timeout(go_mail.READ_SECONDS):
                self.mails = await asyncio.to_thread(go_mail.read_confirmations, who, self.today, days, leave_out)
        except imap.MailReadError as exc:
            self.notes.append(f"Mail wasn't checked: {exc}")
        except TimeoutError:
            self.notes.append("Mail wasn't checked: the mailbox took too long to answer.")
        except Exception:  # the check never stops Go
            log.warning("reading the mail for Go failed", exc_info=True)
            self.notes.append("Mail wasn't checked: the mailbox couldn't be read.")
        return self.mails


async def applied_by_mail(session: AsyncSession, owner: str, now: datetime | None = None) -> int:
    """Move the roles Go opened to Applied when the owner's mail holds a sure confirmation of the application (the same
    matching Go's checks use, `go_mail.best`). A role Go opened that is not applied or closed and has no confirmation
    yet stays where it is. Such a role is in Ready to Launch, or before it: one that lost its read leaves Ready to
    Launch (the owner, 2026-11-03, docs/PRD.md 24.13) though its application was sent. Returns how many moved. The mail
    is read once, and only when a role needs it."""
    opened = (await session.scalars(select(Opportunity).where(
        Opportunity.owner == owner, Opportunity.status.in_(stages.PRE_APPLY),
        Opportunity.go_opened_at.is_not(None)))).all()
    if not opened:
        return 0
    notes: list[str] = []
    mails = await _Mail(session, owner, notes, owner_today(now)).get()
    moves: list[tuple[uuid.UUID, Seen]] = []
    for role in opened:
        said, seen = go_mail.best(mails or [], await _names(session, role), role.title)
        if said == go_mail.SURE and seen is not None:
            moves.append((role.id, seen))
    if not moves:
        return 0
    if not await db.release_if_free(session):  # inside a process step: the caller's own transaction takes the write
        return await _write_applied(session, owner, moves)
    # Applied feeds the employer gap rule, so the write is never dropped: a busy database is waited out, in a session of
    # its own, and the caller's next statement begins a fresh transaction that sees it
    return await busy.retrying("Launch's mail check", lambda: _write_applied_apart(owner, moves))


async def _write_applied(session: AsyncSession, owner: str, moves: list[tuple[uuid.UUID, Seen]]) -> int:
    """Move each role of `moves` to Applied (a role no longer before Applied is left): flushes, the caller commits."""
    moved = 0
    for role_id, seen in moves:
        role = await session.get(Opportunity, role_id)
        if role is not None and role.status in stages.PRE_APPLY:
            await _applied(session, owner, role, seen)
            moved += 1
    await session.flush()
    return moved


async def _write_applied_apart(owner: str, moves: list[tuple[uuid.UUID, Seen]]) -> int:
    async with db.session_factory()() as own:
        moved = await _write_applied(own, owner, moves)
        await own.commit()
    return moved


async def _code_check(fetch: Fetcher, role: Opportunity, link: str, today: date) -> tuple[str, str]:
    """The posting check of one role in code: `(state, evidence)`; a failure or a timeout is `UNKNOWN`."""
    try:
        async with asyncio.timeout(FETCH_SECONDS):
            return await open_state(fetch, link, today, role)
    except TimeoutError:
        return UNKNOWN, ""
    except Exception:  # one bad page never stops Go
        log.warning("checking the posting of role %s failed", role.id, exc_info=True)
        return UNKNOWN, ""


#: Why a role whose posting was found closed is not opened when Hard pass is set to keep such roles.
GONE_KEPT = "the posting is gone (Hard pass is set not to close it), so Launch did not open it."


async def _settle(session: AsyncSession, role: Opportunity, link: str, state: str, said: str, now: datetime,
                  unreadable: bool) -> str | None:
    """Record a verdict: None when the role may open, else the line that says why it was skipped. `unreadable` is
    whether code could not read the page (so a browser check is still queued when no browser settled it)."""
    if state == CLOSED:
        if await quiet.end_gone(session, role, link, said):
            return "the posting is closed; moved to Gone Quiet."
        return GONE_KEPT  # Hard pass keeps the role: it stays as it is, and Launch opens nothing for it
    if state == CHANGED:
        await note_changed(session, role, link, said)
    role.go_check = BROWSER if (unreadable and state not in (OPEN, CHANGED)) else OPEN
    role.go_checked_at = now
    return None


@dataclass
class _Looked:
    """A role whose posting code has checked: its link, and what code found."""

    role: Opportunity
    link: str
    state: str
    said: str


async def _look(session: AsyncSession, owner: str, role: Opportunity, link: str, mail: _Mail, fetch: Fetcher,
                today: date, out: Outcome) -> _Looked | None:
    """The mail and the posting in code, for one role; None when the mail already settled it (skipped, said)."""
    entry = {"id": str(role.id), "title": role.title, "company": role.company}
    mails = await mail.get()
    if mails:
        said, seen = go_mail.best(mails, await _names(session, role), role.title)
        if said == go_mail.SURE and seen is not None:
            await _applied(session, owner, role, seen)
            out.skipped.append({**entry, "why": f"You already applied ({seen.day:%d %b}); moved to Applied."})
            return None
        if said == go_mail.UNSURE and seen is not None:
            await trail.record(
                session, owner, event=UNSURE_EVENT, link=("opportunity", role.id),
                sentence=f"Maybe applied already: a confirmation from {role.company} may be for this role.",
                detail=_mail_words(seen) + " It names the employer but not the whole title, so nothing moved.")
    await db.release(session)  # what the role's checks wrote so far is kept; the page is read with no transaction open
    state, said_by_code = await _code_check(fetch, role, link, today)
    return _Looked(role, link, state, said_by_code)


async def prepare(session: AsyncSession, owner: str, now: datetime | None = None, *,
                  within: timedelta | None = None, progress: dict | None = None) -> Outcome:
    """Walk the line until the batch holds `ready_to_launch_size` roles that pass the checks (or the line runs out). A
    role checked within `within` (the owner's `posting_check_fresh_hours` when none is given) is taken as it stands.
    The line is taken a step at a time (as many roles as the batch still needs): each is checked in code, those code
    cannot tell go to the browser together, and a role found closed is replaced by the next step. `progress` (the run's
    state, which the page polls) is told how many roles of the batch
    are to be checked (`check_total`) and how many have been (`checked`)."""
    now = now or datetime.now(UTC)
    if within is None:
        within = timedelta(hours=(await profile_store.current(session, owner)).settings.posting_check_fresh_hours)
    today = owner_today(now)
    line, target = await board.ready_line(session, owner)
    out = Outcome()
    if progress is not None:
        progress.update(check_total=min(target, len(line)), checked=0)
    mail = _Mail(session, owner, out.notes, today)
    with polite.direct_ok():  # applying, not searching: it does not stop when the VPN is wanted and down
        fetch = polite.make()
    queue, place = iter(line), {str(r.id): n for n, r in enumerate(line)}
    try:
        while len(out.ready) < target:
            step = [r for _, r in zip(range(target - len(out.ready)), queue, strict=False)]
            if not step:
                break
            slots: list[Opportunity | _Looked | None] = []  # one per role of the step, in order
            await posting_text.stash_texts(session, step)  # the checks compare each with the page, with no session
            for role in step:
                link = link_of(role)
                if (waited := await employer_gap(session, owner, role, out, today)) is not None:
                    role.go_skip = waited
                    out.skipped.append({"id": str(role.id), "title": role.title, "company": role.company,
                                        "why": waited})
                    slots.append(None)
                elif link is None:
                    role.go_skip = "It has no apply link."
                    out.skipped.append({"id": str(role.id), "title": role.title, "company": role.company,
                                        "why": role.go_skip})
                    slots.append(None)
                elif _failed_today(role, now):  # its packet failed today: not checked nor asked for again
                    out.skipped.append({"id": str(role.id), "title": role.title, "company": role.company,
                                        "why": role.go_skip or ""})
                    slots.append(None)
                elif _fresh(role, now, within):
                    role.go_skip = None
                    slots.append(role)
                else:
                    role.go_skip = None  # it passed the gap and the link; the posting check may still skip it
                    slots.append(await _look(session, owner, role, link, mail, fetch, today, out))
                if progress is not None:
                    progress["checked"] = min(progress["checked"] + 1, progress["check_total"])
            for slot in slots:
                if isinstance(slot, _Looked) and slot.state == UNREADABLE and registry.own_browser(slot.link):
                    slot.state = UNKNOWN  # a board only its own browser reads: what code cannot tell counts as open
            for slot in slots:
                if slot is None:
                    continue
                if isinstance(slot, Opportunity):
                    out.ready.append(slot)
                    continue
                state, said, unreadable = slot.state, slot.said, slot.state == UNREADABLE
                why = await _settle(session, slot.role, slot.link, state, said, now, unreadable)
                if why is None:
                    out.ready.append(slot.role)
                else:
                    out.skipped.append({"id": str(slot.role.id), "title": slot.role.title,
                                        "company": slot.role.company, "why": why[0].upper() + why[1:]})
    finally:
        await fetch.close()
    await session.flush()
    out.skipped.sort(key=lambda s: place[s["id"]])  # in the line's order, whichever check said it
    return out


@dataclass
class Examined:
    """What one role's checks found: whether it may open, and the lines it left for the run's status."""

    active: bool
    skipped: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


class Examiner:
    """The checks of one run of Launch, one role at a time, in the order Launch takes the roles (the owner, 2026-11-24:
    "The page is checked for if its still active, then if it is the packet is built"). `open` begins it, `examine` is
    one role's turn, `close` ends it; the mail is read once and the fetcher is the polite one, shared by the run.

    A role's turn is the same as a role's turn in `prepare`: the employer gap, a link, the owner's mail, then the
    posting in code (`open_state`). What code cannot tell (`UNREADABLE` or `UNKNOWN`) is looked at once by the page
    browser, one page load, under its job system's turn (`browser_verdict`); a host only its own browser reads is not
    loaded and counts as open. A role found closed ends as Gone Quiet, as it does everywhere (`quiet.end_gone`)."""

    def __init__(self, owner: str, now: datetime | None = None, within: timedelta | None = None) -> None:
        self.owner = owner
        self.now = now or datetime.now(UTC)
        self.within = within
        self.today = owner_today(self.now)
        self.out = Outcome()
        self.mail: _Mail | None = None
        self.fetch: Fetcher | None = None

    async def open(self, session: AsyncSession) -> None:
        if self.within is None:
            self.within = timedelta(
                hours=(await profile_store.current(session, self.owner)).settings.posting_check_fresh_hours)
        self.mail = _Mail(session, self.owner, self.out.notes, self.today)
        self._make_fetch()

    def _make_fetch(self) -> None:
        with polite.direct_ok():  # applying, not searching: it does not stop when the VPN is wanted and down
            self.fetch = polite.make()

    async def close(self) -> None:
        fetch, self.fetch = self.fetch, None
        if fetch is not None:
            await fetch.close()

    async def idle(self) -> None:
        """The checks of a lap are done and the run waits for its packets: the fetcher is closed, so nothing is held
        through the wait, and the next role's turn makes another (the mail already read stays read)."""
        await self.close()

    async def examine(self, session: AsyncSession, role: Opportunity) -> Examined:
        """The checks of one role, in the caller's session (which the caller commits). No transaction is held while a
        page is read."""
        assert self.mail is not None, "open the examiner first"
        if self.fetch is None:  # closed while the run waited for its packets (`idle`)
            self._make_fetch()
        assert self.fetch is not None
        before, noted = len(self.out.skipped), len(self.out.notes)
        entry = {"id": str(role.id), "title": role.title, "company": role.company}

        def skipped(why: str) -> Examined:
            role.go_skip = why
            self.out.skipped.append({**entry, "why": why})
            return Examined(False, self.out.skipped[before:], self.out.notes[noted:])

        link = link_of(role)
        self.out.gap = None  # read afresh: an application the mail or the owner made since the last role counts
        if (waited := await employer_gap(session, self.owner, role, self.out, self.today)) is not None:
            return skipped(waited)
        if link is None:
            return skipped("It has no apply link.")
        if _failed_today(role, self.now):
            return skipped(role.go_skip or "")
        role.go_skip = None
        if _fresh(role, self.now, self.within or timedelta(0)):
            return Examined(True, notes=self.out.notes[noted:])
        self.mail.session = session
        looked = await _look(session, self.owner, role, link, self.mail, self.fetch, self.today, self.out)
        if looked is None:  # the mail says it was applied for: the skip line is in `out`
            return Examined(False, self.out.skipped[before:], self.out.notes[noted:])
        state, said, unreadable = looked.state, looked.said, looked.state == UNREADABLE
        if state in (UNREADABLE, UNKNOWN):
            if registry.own_browser(link):
                state, unreadable = UNKNOWN, False  # the page browser never loads that host: it counts as open
            else:
                seen_state, seen_said = await browser_verdict(link, self.today, role)
                if seen_state != UNKNOWN:  # a page that said nothing is not logged: it is no finding
                    await trail.record(session, self.owner, event=BROWSER_EVENT, link=("opportunity", role.id),
                                       sentence=f"Checked in the browser: {seen_state}.", detail=seen_said or None)
                    state, said = seen_state, seen_said
        why = await _settle(session, role, link, state, said, self.now, unreadable)
        if why is None:
            return Examined(True, notes=self.out.notes[noted:])
        self.out.skipped.append({**entry, "why": why[0].upper() + why[1:]})
        return Examined(False, self.out.skipped[before:], self.out.notes[noted:])


async def recheck(session: AsyncSession, owner: str, roles: list[Opportunity], now: datetime | None = None) -> dict:
    """The last look before Launch opens its tabs (the packets of a long run were built since the roles were
    checked): each role's posting in code alone, never the page browser, and what the posting says moves the role as
    it does everywhere (`_settle`: closed is Gone Quiet with its evidence). The owner's mail is read by the caller
    (`applied_by_mail`). A page code cannot tell counts as open. Returns `{role id: why}` for each role that is not
    to open. The caller's session is released before each page is read (nothing is held through a read) and the
    caller commits."""
    now = now or datetime.now(UTC)
    today = owner_today(now)
    with polite.direct_ok():  # applying, not searching: it does not stop when the VPN is wanted and down
        fetch = polite.make()
    left: dict = {}
    try:
        await posting_text.stash_texts(session, roles)  # the checks compare each with the page, with no session
        for role in roles:
            link = link_of(role)
            if link is None:
                left[role.id] = "It has no apply link."
                continue
            await db.release(session)
            state, said = await _code_check(fetch, role, link, today)
            if state in (UNREADABLE, UNKNOWN):
                state = UNKNOWN  # no page browser here: it counts as open
            why = await _settle(session, role, link, state, said, now, False)
            if why is not None:
                left[role.id] = why[0].upper() + why[1:]
    finally:
        await fetch.close()
    await session.flush()
    return left


async def browser_checks(session: AsyncSession, owner: str, now: datetime | None = None) -> list[tuple]:
    """The roles whose posting a browser checks (`browser_queue._wanted`): `(role id, link)` for each role still in
    Ready to Launch whose check code could not read (Go's, or the one made on entering Ready), within `BROWSER_LIFE` of
    that check."""
    now = now or datetime.now(UTC)
    rows = (await session.scalars(select(Opportunity).where(
        Opportunity.owner == owner, Opportunity.status == stages.READY_TO_LAUNCH,
        Opportunity.go_check.in_(BROWSER_LOOKS), Opportunity.go_checked_at >= now - BROWSER_LIFE,
        posting_still_sought()))).all()  # a posting found gone that Hard pass keeps is given up on, not looked at again
    return [(r.id, link) for r in rows if (link := link_of(r)) is not None]


# --- the check when a role comes into Ready to Launch ---------------------------------------------------------------


async def entered_unchecked(session: AsyncSession, owner: str, limit: int | None = None) -> list[Opportunity]:
    """The roles in Ready to Launch that came in after their posting was last checked, or were never checked: the move
    into Ready (`StageMove`, whichever way it was made) is later than `go_checked_at`, or the role holds no check. A
    role Go has opened is not one: Go checked it before its tab opened. In id order, the first `limit` of them."""
    ready = (Opportunity.owner == owner, Opportunity.status == stages.READY_TO_LAUNCH,
             Opportunity.go_opened_at.is_(None))
    entered = (select(StageMove.role_id, func.max(StageMove.at).label("at"))
               .where(StageMove.role_id.in_(select(Opportunity.id).where(*ready)),
                      StageMove.to_status == stages.READY_TO_LAUNCH)
               .group_by(StageMove.role_id).subquery())
    return list((await session.scalars(
        select(Opportunity).outerjoin(entered, entered.c.role_id == Opportunity.id)
        .where(*ready, or_(Opportunity.go_checked_at.is_(None), entered.c.at > Opportunity.go_checked_at))
        .order_by(Opportunity.id).limit(limit))).all())


async def _code_looks(fetch: Fetcher, wanted: list[tuple[Opportunity, str]], today: date) -> dict:
    """The posting check in code (`_code_check`) of each `(role, link)`: hosts side by side, a host's pages one after
    another, so no host is asked for pages faster than the polite reader allows. By role id."""
    by_host: dict[str, list[tuple[Opportunity, str]]] = {}
    for role, link in wanted:
        by_host.setdefault((urlparse(link).hostname or "").lower(), []).append((role, link))
    found: dict = {}

    async def one_host(items: list[tuple[Opportunity, str]]) -> None:
        for role, link in items:
            found[role.id] = await _code_check(fetch, role, link, today)

    await asyncio.gather(*(one_host(items) for items in by_host.values()))
    return found


def _ready_check_words(state: str) -> str:
    """The history line of one check made on entering Ready to Launch, from what it found."""
    if state == OPEN:
        return "Checked on entering Ready to Launch: the posting is still open."
    if state == CHANGED:
        return "Checked on entering Ready to Launch: the posting is up, in other words than the text held."
    if state == UNREADABLE:
        return "Checked on entering Ready to Launch: the app could not read the page, so the browser looks at it next."
    return ("Checked on entering Ready to Launch: the app could not tell from the page; Launch checks it again before "
            "its tab opens.")


async def check_entered(session: AsyncSession, owner: str, now: datetime | None = None) -> int:
    """Check the posting of the roles that came into Ready to Launch since they were last checked
    (`entered_unchecked`, the first `postings_per_check` of them): each is read in code as Go's check reads it
    (`open_state`: the role's own source, compared with the posting held), with no transaction open while a page is
    read. A posting found gone ends the role (`quiet.end_gone`: Gone Quiet, "the posting went", which takes it out of
    Ready to Launch with its reason). A page code could not read (a board's, or one that refuses the app) marks the role
    for the browser (`LOOKING`: `browser_checks` makes it the owner's item, priority 0, at any hour); a page that said
    nothing either way is marked `UNCLEAR` and is not the browser's (Launch checks it again); one that shows the
    posting in other words is flagged on its history as Go flags it (`note_changed`). Otherwise the role is marked as
    found open when it came in (`ENTERED`). Each check says so in a line of the role's history. A role with no link to
    check is marked checked and nothing more (Go says "It has no apply link" when it meets it). Only a role still in
    Ready to Launch and not opened when the checks are written is written (`as_read.lock`). Returns how many roles were
    checked or ended; a caller that gets the owner's `postings_per_check` back may call again."""
    now = now or datetime.now(UTC)
    per_check = (await profile_store.current(session, owner)).settings.postings_per_check
    roles = await entered_unchecked(session, owner, per_check)
    if not roles:
        return 0
    await posting_text.stash_texts(session, roles)
    links = {r.id: link for r in roles if (link := link_of(r))}
    looks: dict = {}
    if links:
        await db.release_if_free(session)  # the pages are read with no transaction open
        with polite.direct_ok():
            fetch = polite.make()
        try:
            looks = await _code_looks(fetch, [(r, links[r.id]) for r in roles if r.id in links], owner_today(now))
        finally:
            await fetch.close()
    held = await as_read.lock(session, Opportunity, roles,
                              stands=(Opportunity.status, Opportunity.go_opened_at, Opportunity.go_checked_at))
    done = 0
    for role in roles:
        if role not in held:
            continue
        done += 1
        link = links.get(role.id)
        if link is None:
            role.go_checked_at = now
            continue
        state, said = looks.get(role.id, (UNKNOWN, ""))
        if state == UNREADABLE and registry.own_browser(link):
            state = UNKNOWN  # no browser of the app's looks at that host: Launch opens it as it stands
        if state == CLOSED:
            if await quiet.end_gone(session, role, link, said):
                continue
            # Hard pass keeps the role: it is stamped checked, in no state that reads as open (Launch checks it again
            # before any tab, and the browser has no look of it), so no pipeline turn reads its page again
            role.go_check, role.go_checked_at = UNCLEAR, now
            done -= 1
            continue
        if state == CHANGED:
            await note_changed(session, role, link, said)
        role.go_check = ENTERED if state in (OPEN, CHANGED) else LOOKING if state == UNREADABLE else UNCLEAR
        role.go_checked_at = now
        await trail.record(session, owner, event=READY_CHECK_EVENT, actor="app", who=trail.APP_WHO,
                           link=("opportunity", role.id), sentence=_ready_check_words(state),
                           detail=f"{link}: {said}" if said else link)
    await session.flush()
    return done


# --- the night's pre-check ------------------------------------------------------------------------------------------

async def precheck(owner: str, now: datetime | None = None) -> Outcome:
    """Check the next batch and its refill now, whatever was checked before, so Go only re-checks what changed."""
    async with db.session_factory()() as session:
        out = await prepare(session, owner, now, within=timedelta(0))
        await session.commit()
    return out
