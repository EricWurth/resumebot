"""The app's own code tries browser items first (the owner, 2026-10-16).

The owner's priorities for finding job descriptions, in order: the best data; coverage, without compromising it;
efficiency, without compromising coverage; when in doubt, capture. A text is whole and verbatim from its source, or
nothing; nothing here signs in, fills in or submits a form (the clicks are a listing's Apply, to see where it leads
(PRD 32.3a), and, in the followed board's own browser, a role card's own dismiss X on its results page (PRD 48.15);
nothing else).

Before a `read` or a `source` item (`takeable.code_first`) reaches a Claude session, a code-first worker of the app
(`code_loop`, beside the schedule) leases it like any worker, under the same pace per domain, and tries it:

- `read`: the job system's own answer for that posting (`index.read_link`: every system whose reader reads one),
  else the page opened in a tab of the page browser (`open_page`: Camoufox). What counts is the schema.org JobPosting
  the page embeds (`posting_facts`: its description, title and company) or, when the page embeds none, the page's main
  readable text (`adapters.page_text`), or the system's answer, and only when it is the whole posting
  (`whole.why_not`) of this role (the titles agree). A 404 or 410 is `gone`. A refusal (403, robots.txt) is
  left to a session, as before. The page's HTML is kept as the raw copy.
- `source` at an address no job board owns (the employer's own posting page): read the same way; when it is the whole
  posting of the role, the role is sourced at that address with the text.
- `source` on any job board's listing (the owner, 2026-11-25; before, only a followed board or a board whose posting
  page code reads): the listing opened in the page browser, and the destination of its offsite Apply read from the
  page (`apply_link`: the Apply anchor's address, the board's offsite-apply data or its redirect parameter).
  A clear employer or job-system address is `found`; a removed listing ("no longer accepting applications") is `gone`;
  an Easy Apply with no offsite link and the listing's whole text is `easy_apply`. When the page holds no address, the
  control labelled Apply is pressed once with a real pointer click (`apply_click`: nothing is typed, no sign-in, form
  or upload is touched) and where it leads is judged (`_judged`): an employer's or a job system's posting is `found`;
  a dead link is `gone`; the employer's career site, or a job system's board, is added as the employer's career site
  (the path the scout's board answer takes) and the item ends not found for good, so the next night's full read covers
  it; another job board is skipped for good (`Apply leads to another job board`); a page that stayed on the board is
  an Easy Apply when its text is readable. No session is used for any of them.

Anything unclear (several addresses, a sign-in wall, no whole text, a refusal) goes to a session as before, with nothing
used (`browser_door.code_pass_on`), except the `source` item of a role in Followup needed (`code_only`, the owner,
2026-11-13): no session takes it, so a try that found nothing is a counted not found (three daily tries, or one when
the answer is certain: `final`), a try that could not look rests with no try used, and after the last the role is
closed as noise (`postings/noise.py`). On a board whose page carries it the address comes from the page data
(`apply_data`). The worker has no run and no Claude.

The sessions' trimmed page tool is here too: `page_digest` (the door's `browser.page_digest`) loads an address in the
app's browser, under the pace, and returns only what a job needs (`digest`): title, company, location, the posting's
text, the Apply link's address and the page's state (open, removed, a sign-in wall, a check)."""

import asyncio
import contextlib
import contextvars
import html as htmllib
import json
import logging
import random
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from types import SimpleNamespace
from typing import Any, NoReturn
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.errors import Busy
from app.jobsearch import adapters, ats, consent, posting_link
from app.jobsearch.adapters import _common
from app.jobsearch.adapters.feeds import FeedAdapter
from app.jobsearch.address import is_board_link, is_single_posting
from app.jobsearch.browser import apply_click, rested_page, top_of_page, use
from app.jobsearch.browser import handback as browser_handback
from app.jobsearch.browser import items as browser_door
from app.jobsearch.browser import leases as browser_leases
from app.jobsearch.browser import pace as browser_pace
from app.jobsearch.browser import reader as br
from app.jobsearch.employers import follow as employer_posting
from app.jobsearch.fetch import bot_checks, fault, groups, host_stops, light_check, polite, time_box, traffic
from app.jobsearch.gating.place_screen import PlaceScreen
from app.jobsearch.measures import employer_name
from app.jobsearch.missions import busy
from app.jobsearch.models import Employer, JobPosting, Opportunity
from app.jobsearch.postings import closed_page, closed_words, noise, this_posting, whole
from app.jobsearch.postings import index as postings
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import clock, functions
from app.sites import html_select, registry, robots_refused, skills
from app.textutil import squash

log = logging.getLogger(__name__)

#: How many code-first workers run side by side (each on a domain of its own), and how long one waits when the queue
#: has nothing for it.
CODE_WORKERS, CODE_IDLE_SECONDS = 3, 20.0
#: A worker with nothing to take sleeps until the earliest waiting item is ready, never less than the first or more
#: than the second (seconds), plus up to `WAKE_JITTER` more, so three workers do not look together.
WAKE_LEAST, WAKE_MOST, WAKE_JITTER = 5.0, 60.0, 3.0
#: The most one item's code-first try may take in all; past it the item goes to a session.
CODE_SECONDS = 120.0
#: The most one item's try may take counting its waits (the page lease, the pace gap, a break): the box above stops its
#: clock for a wait, so with no cap on the whole a worker slept through a pace planned for a long night while its
#: lease ran out unheard and every other item went untaken (found on the night of 2026-11-29: the queue made no
#: attempt for 46 and 157 minutes with 2,083 items waiting). Past it the item goes back untried (no try, no attempt),
#: to be asked again when its turn may have come, and the worker takes the next item. Under half a lease, so a lease
#: never runs out under a worker that is alive.
CODE_WALL_SECONDS = 300.0
#: The pause after a page in the page browser loads, for what the page draws itself.
SETTLE_SECONDS = 2.0
#: A page that is "complete" but has drawn almost no text yet (a page that fills itself in with script) is given up to
#: `FILL_SECONDS` more, asked every `FILL_EVERY`, to show `FILL_CHARS` characters before it is read. A page that never
#: shows that many waits `SETTLE_SECONDS + FILL_SECONDS` in all, so a caller's own time limit must be longer than that.
FILL_SECONDS, FILL_EVERY, FILL_CHARS = 8.0, 1.0, 400
#: The most of a page the browser hands back (its markup).
PAGE_MAX_CHARS = 8_000_000

STATE_OPEN, STATE_REMOVED, STATE_SIGN_IN, STATE_CHECK = "open", "removed", "sign_in_wall", "check"

# --- reading a page ---------------------------------------------------------------------------------------------------

#: A page that asks the visitor to sign in before it shows the job, by its address or its words.
_SIGN_IN_URL = re.compile(r"/(?:authwall|login|signin|sign-in|uas/login|checkpoint/(?:lg|rp))\b", re.I)
_SIGN_IN_WORDS = re.compile(r"\b(?:sign in|log in|join) to (?:view|see|apply)\b|\bjoin now to see\b", re.I)
#: A bot check or block page.
_CHECK = re.compile(r"verify(?:ing)? (?:that )?you(?:'re| are) (?:a )?human|security verification|unusual activity|"
                    r"are you a robot|checkpoint/challenge|captcha|just a moment|checking your browser", re.I)
#: The keys a job page's own data names its offsite Apply address by (a board's `companyApplyUrl`, and the like).
_APPLY_KEYS = re.compile(
    r'"(?:companyApplyUrl|externalApplyUrl|offsiteApplyUrl|applyUrl|applyLink|apply_url)"\s*:\s*"((?:[^"\\]|\\.)*)"')
#: A board's page data (a Next.js flight payload, escaped JSON inside script text) names where THIS job's Apply leads in
#: `applyButtonData.jobApplyData.applicationDetail`: a small object of scalars, so it ends at its first `}`.
_APPLICATION_DETAIL = re.compile(r'applicationDetail(\\?)"\s*:\s*(\{[^{}]*\})')
#: The query parameters a board's redirect carries the destination in (a safety page's `?url=`).
_REDIRECT_PARAMS = ("url", "redirect", "redirectUrl", "dest", "destination", "target", "u")
_ANCHOR = re.compile(r"<a\b([^>]*)>(.*?)</a\s*>", re.I | re.S)
_BUTTON = re.compile(r"<(?:button|a)\b([^>]*)>(.*?)</(?:button|a)\s*>", re.I | re.S)
_ATTR = re.compile(r"""([\w:-]+)\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""")
_APPLY = re.compile(r"\bapply\b", re.I)
_EASY = re.compile(r"^\s*easy apply\b", re.I)
#: The elements that hold a job board's posting body (a followed board's, and job systems' usual ones).
_BODY_IDS = {"job-details", "jobdescriptiontext", "job-description", "jobdescription"}
_BODY_CLASSES = ("jobs-description__content", "show-more-less-html__markup", "description__text", "job-description")
_BODY_TESTIDS = {"jobdescriptionhtml", "job-description"}
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


def _code_reads(found: "ats.Link") -> bool:
    """Whether code, never a session, reads this link (`reader.code_reads`)."""
    return br.code_reads(found)


def _attrs(text: str) -> dict[str, str]:
    return {k.lower(): htmllib.unescape(v.strip("\"'")) for k, v in _ATTR.findall(text or "")}


def _visible(page: str) -> str:
    return adapters.html_to_text(page or "")


def posting_facts(page: str | None) -> dict:
    """What the schema.org JobPosting a page embeds says: `title`, `company`, `text` (its description as text) and the
    other fields `adapters.page_facts` gives. {} when the page embeds none; nothing is guessed from the markup."""
    return adapters.page_facts(page) if page else {}


def whole_text(text: str | None) -> str | None:
    """The text when it is a whole posting, else None (`whole.why_not`)."""
    kept = (text or "").strip()
    return kept if kept and whole.why_not(kept) is None else None


class _Section(HTMLParser):
    """The inner markup of the first element `want(tag, attrs)` picks, by counting its tags."""

    def __init__(self, want) -> None:
        super().__init__(convert_charrefs=True)
        self.want, self.depth, self.parts, self.done = want, 0, [], False

    def handle_starttag(self, tag, attrs) -> None:
        if self.done:
            return
        if self.depth:
            self.parts.append(self.get_starttag_text() or "")
            if tag not in _VOID:
                self.depth += 1
        elif tag not in _VOID and self.want(tag, {k.lower(): (v or "") for k, v in attrs}):
            self.depth = 1

    def handle_endtag(self, tag) -> None:
        if self.depth and not self.done:
            self.depth -= 1
            if self.depth == 0:
                self.done = True
            else:
                self.parts.append(f"</{tag}>")

    def handle_data(self, data) -> None:
        if self.depth and not self.done:
            self.parts.append(htmllib.escape(data, quote=False))


def _is_body(_tag: str, attrs: dict[str, str]) -> bool:
    classes = attrs.get("class", "").lower()
    return (attrs.get("id", "").lower() in _BODY_IDS or attrs.get("data-testid", "").lower() in _BODY_TESTIDS
            or any(c in classes.split() for c in _BODY_CLASSES))


def _section_text(page: str, want) -> str:
    parser = _Section(want)
    try:
        parser.feed(page or "")
        parser.close()
    except Exception:  # markup the parser cannot read gives no section
        return ""
    return adapters.html_to_text("".join(parser.parts)) if parser.parts else ""


#: An embedded description of this many characters with no line break is a long posting flattened to one line (a short
#: one loses little: about 250 words, a page of paragraphs the analyst cannot tell apart). 1,500 is the line the audit
#: of 2026-12 drew; its flat texts were all far over it.
FLAT_TEXT_MIN = 1500


def _description(page: str, link: str | None) -> str:
    """The text of the page's own description element: the one the link's job system says holds it (its reader's
    `person_page`, which the board read opens postings by), else one the app knows (`_is_body`)."""
    from app.jobsearch.postings import person_read  # it reads this module's neighbours; imported here, never at the top

    found = ats.parse(link) if link else None
    recipe = person_read.recipe_of(found.reader, found.board.parts) if found and found.board else None
    if recipe is not None and (selector := recipe.text):
        text = _section_text(page, lambda tag, attrs: html_select.matches(html_select.Node(tag, attrs, None), selector))
        if text:
            return text
    return _section_text(page, _is_body)


def lined(page: str, embedded: str, link: str | None = None) -> str:
    """The description a page embeds, or, when that is one long line with no markup, the same words with the lines the
    page's own description element gives them (audit class 13). The two are compared by their letters and digits, as
    markup can split a word. Taken: an element that holds the whole embedded text and not much more (much more is the
    page's chrome), or one that holds its opening half or more, with the rest kept behind it as the page embeds it (the
    company's own block, which the page shows elsewhere). No embedded word is ever lost."""
    if len(embedded) < FLAT_TEXT_MIN or "\n" in embedded.strip():
        return embedded
    element = _description(page, link)
    if "\n" not in element.strip():
        return embedded
    said, held = ("".join(re.findall(r"\w+", text)) for text in (embedded, element))
    if said in held:
        return element if len(held) <= 1.5 * len(said) + 300 else embedded
    if not said.startswith(held) or 2 * len(held) < len(said):
        return embedded
    left = len(held)
    for word in re.finditer(r"\w+", embedded):
        if left <= len(word.group()):
            rest = embedded[word.start() + left:]
            return element + "\n" + re.sub(r"^[^\w\s]*\s*", "", rest)  # less the mark the element's last word ends in
        left -= len(word.group())
    return embedded


def listing_text(page: str | None) -> str | None:
    """A listing's whole text: its embedded JobPosting's description, else the board's own description element, copied
    as the page holds it. None unless it is whole."""
    if not page:
        return None
    embedded = posting_facts(page).get("text")
    return whole_text(lined(page, embedded) if embedded else None) or whole_text(_section_text(page, _is_body))


def _unwrap(url: str, hosts: frozenset[str]) -> str:
    """A board's redirect (`<board>/safety/go/?url=...`) as the address it leads to; any other as it is."""
    for _ in range(3):
        parts = urlsplit(url)
        if not is_board_link(url, hosts):
            return url
        query = parse_qs(parts.query)
        inner = next((v[0] for k in _REDIRECT_PARAMS for v in [query.get(k) or []] if v and
                      v[0].lower().startswith(("http://", "https://"))), None)
        if inner is None:
            return url
        url = inner
    return url


def _offsite(url: str, page_url: str, hosts: frozenset[str]) -> str | None:
    """The address as an offsite destination (an employer's or a job system's), or None: a board's own address, a
    relative one, or one that is not a web address."""
    url = htmllib.unescape((url or "").strip())
    if not url or url.startswith(("#", "javascript:", "mailto:")):
        return None
    url = _unwrap(urljoin(page_url or "", url), hosts)
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or "." not in parts.hostname:
        return None
    if is_board_link(url, hosts):
        return None
    return url


def _same(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    return f"{host}{parts.path.rstrip('/')}?{parts.query}".rstrip("?")


def _json_string(raw: str) -> str:
    try:
        return json.loads(f'"{raw}"')
    except ValueError:
        return raw


def _own_words(page: str | None) -> str:
    """The posting's own part of the page, for the closed-words check: its main content from the title down, with the
    page's chrome and its similar-jobs blocks left out (`adapters.main_text`), never the whole page's words (another
    listing's "No longer accepting applications" in a sidebar is not this posting's). Empty when none can be found."""
    return closed_page.own_words(page)


def page_state(page: str | None, page_url: str = "") -> str:
    """What the page is: removed (the job is gone), a sign-in wall, a bot check, or open. A cookie or consent banner
    is none of them: its words are left out of the reading (`consent.without_banners`; the owner, 2026-11-04)."""
    words = _visible(consent.without_banners(page))
    if _CHECK.search(page_url or "") or (len(words) < 3000 and _CHECK.search(words)):
        return STATE_CHECK
    if _SIGN_IN_URL.search(urlsplit(page_url or "").path or ""):
        return STATE_SIGN_IN
    if closed_words.found(_own_words(page)):
        return STATE_REMOVED
    if len(words) < 3000 and _SIGN_IN_WORDS.search(words):
        return STATE_SIGN_IN
    return STATE_OPEN


def apply_data(page: str | None) -> dict | None:
    """Where a job's Apply leads, as the page's own data says: the `applicationDetail` object of its
    `applyButtonData` (`type`, and for `APPLY_TO_URL` the employer's `url`), read from the escaped payload in the
    page's script text or from plain JSON. Only that object: other keys of the page (an `easyApply` flag) belong to the
    jobs the page lists as similar. None when the page has no such object. Pure."""
    if not page or "applyButtonData" not in page:
        return None
    for found in _APPLICATION_DETAIL.finditer(page):
        raw = found.group(2)
        try:
            detail = json.loads(json.loads(f'"{raw}"') if found.group(1) else raw)
        except ValueError:
            continue
        if isinstance(detail, dict):
            return detail
    return None


def apply_link(page: str | None, page_url: str, hosts: frozenset[str] = frozenset()) -> dict:
    """Where a listing's Apply leads, read from the page's own text and attributes (the click that follows Apply when
    the page carries no address is `apply_click`'s, not this function's). Returns `state` (`page_state`), `url` (the
    one offsite address, or None), `candidates` (every distinct offsite address seen), `easy_apply` (the Apply button
    itself says Easy Apply and there is no offsite address) and `gone_words` (what the page said, when removed)."""
    page = page or ""
    found: dict[str, str] = {}
    unescaped = htmllib.unescape(page)
    for raw in _APPLY_KEYS.findall(unescaped):
        if (url := _offsite(_json_string(raw), page_url, hosts)) is not None:
            found.setdefault(_same(url), url)
    for attrs_text, inner in _ANCHOR.findall(page):
        attrs = _attrs(attrs_text)
        label = f"{attrs.get('aria-label', '')} {adapters.html_to_text(inner)}"
        if not _APPLY.search(label) or _EASY.search(label.strip()) or "easy apply" in label.lower():
            continue
        if (url := _offsite(attrs.get("href", ""), page_url, hosts)) is not None:
            found.setdefault(_same(url), url)
    detail = apply_data(page)
    if (detail is not None and str(detail.get("type") or "").upper() == "APPLY_TO_URL"
            and isinstance(detail.get("url"), str)):
        if (url := _offsite(detail["url"], page_url, hosts)) is not None:
            found.setdefault(_same(url), url)
    easy = detail is not None
    for attrs_text, inner in _BUTTON.findall(page):
        attrs = _attrs(attrs_text)
        if _EASY.search(attrs.get("aria-label", "")) or _EASY.search(adapters.html_to_text(inner)):
            easy = True
            break
    state = page_state(page, page_url)
    gone = None
    if state == STATE_REMOVED:
        gone = closed_words.found(_own_words(page))
    candidates = list(found.values())
    return {"state": state, "url": candidates[0] if len(candidates) == 1 else None, "candidates": candidates,
            "easy_apply": easy and not candidates, "gone_words": gone,
            "apply_type": str(detail.get("type")) if detail is not None and detail.get("type") else None}


def _title_of(page: str) -> str | None:
    for pattern in (r'<meta[^>]+property=["\']og:title["\'][^>]*content=["\']([^"\']+)', r"<h1\b[^>]*>(.*?)</h1\s*>",
                    r"<title\b[^>]*>(.*?)</title\s*>"):
        if m := re.search(pattern, page, re.I | re.S):
            text = squash(adapters.html_to_text(m.group(1)))
            if text:
                return text
    return None


def _page_body(page: str) -> str:
    """The page's own main content, its chrome and markup left out (`adapters.main_text`): never the whole page."""
    return adapters.main_text(page) or ""


def digest(page: str | None, page_url: str, hosts: frozenset[str] = frozenset()) -> dict:
    """Only what a job needs from a page, in place of its whole accessibility snapshot: `title`, `company` and
    `location` (as the page's JobPosting states them; the title from the page's heading when it states none), `text`
    (the posting's body: the JobPosting's description, else the board's description element, else the page's main
    text; `text_from` says which, and `text_whole` whether it reads as the whole posting), `apply_url` (the one offsite
    Apply address, or the several in `apply_candidates`), `easy_apply`, and `state` (open, removed, sign_in_wall,
    check)."""
    page = page or ""
    facts = posting_facts(page)
    apply = apply_link(page, page_url, hosts)
    text, source = facts.get("text"), "job_posting"
    if text:
        kept = lined(page, text, page_url)
        text, source = kept, ("job_posting" if kept == text else "description")
    if not text:
        text, source = _section_text(page, _is_body), "description"
    if not text:
        text, source = _page_body(page), "page"
    out = {"url": page_url, "title": facts.get("title") or _title_of(page), "company": facts.get("company"),
           "location": facts.get("location"), "text": text or "", "text_from": source,
           "text_whole": whole_text(text) is not None, "apply_url": apply["url"], "easy_apply": apply["easy_apply"],
           "state": apply["state"]}
    if len(apply["candidates"]) > 1:
        out["apply_candidates"] = apply["candidates"]
    if apply["gone_words"]:
        out["gone_words"] = apply["gone_words"]
    return out


# --- the page browser --------------------------------------------------------------------------------


@dataclass
class Page:
    """A page as the app's browser shows it: where it ended up, the status it was answered with (0 when unknown) and
    its markup."""

    url: str
    status: int
    html: str
    check: bool = False  # the page browser's own driver saw a bot check that stayed (the status is then 403)
    place_out: dict | None = None  # the page's place is a clear mismatch with the owner's rule: it was not scrolled


class BrowserUnavailable(Exception):
    """The app's browser could not be reached or would not load the page."""


class SiteTimeout(BrowserUnavailable):
    """The site's page did not come in time. The browser is there; the wait was the page's, so the note says the page
    took too long, never that the browser was not available. A subclass, so every handler of a `BrowserUnavailable`
    treats it as before (no try is used unless the call's own rules count one)."""


class PageUnloadable(BrowserUnavailable):
    """The page could not be loaded at all (a load that timed out, a network-level load error). It counts like a site
    that is down (the owner, 2026-12-08: "yes count it like a site that's down"): no try is used, no role is closed as
    noise, and the item is tried again on the first ticked hour of a later calendar day, with no end to the repeats
    (`browser_pace.NO_LOAD_NOTE`, `handback.hand_back`). A refusal, a crashed tab and a closed browser are not it."""


class PageCrashed(BrowserUnavailable):
    """The page crashed the browser's tab while it was read. The browser is there; this page is the failure, so a
    caller settles it as a counted try (a page that always crashes stops after the usual tries), never as a browser
    that was not available (which uses no try)."""


#: What the page browser says when the page, not the browser, failed a call (its tab died, it would not load).
_PAGE_FAULTS = ("the page could not be asked", "a page of the page browser would not load",
                "the page could not be scrolled", "the page did not answer",
                "the page browser did not answer")


def _page_fault(exc: BaseException) -> bool:
    """Whether a `BrowserUnavailable` is the page's own failure (a tab that died under a call, a page that would not
    load) and not the browser's (not started, no tab to open, the whole browser or its context closed): only the
    browser's uses no try."""
    from app.jobsearch.browser import camoufox

    seen, link = 0, exc
    while link is not None and seen < 5:  # the whole browser going away is the browser's, whatever the call was
        text = str(link).lower()
        whole = "browser has been closed" in text or "context has been closed" in text
        if whole and "target page, context or browser" not in text:
            return False
        link, seen = link.__cause__, seen + 1
    return str(exc).startswith(_PAGE_FAULTS) or camoufox._says_tab_died(exc)


class Held(BrowserUnavailable):
    """The page was not loaded for a reason that is no word on the page: nothing was loaded, nothing tried; the item
    goes back waiting, as one whose lease is another site's does."""


class MemoryHeld(Held):
    """The page was not loaded because the page browser or the machine has no memory to spare for another tab (or the
    browser's restart is still waiting for reads under way): nothing was loaded, nothing tried."""


class DrainHeld(MemoryHeld):
    """The page was not loaded because the page browser is waiting to start again (for its memory or its age) and reads
    under way still hold it: nothing was loaded, nothing tried, no page-gap slot taken. The item waits for the restart
    (2.54.4), not for a retry every two minutes."""


class ConnectionDown(Held):
    """The page was not loaded because the app's own connection looks down (three sites in a row failed their light
    check, PRD 28.5e): reading stops, nothing was loaded, nothing tried."""


#: How many tabs the code workers hold open now (`_load_page`): they count toward the visit's cap (`recipes/visit.py`).
_code_tabs = 0
#: The last look at the memory (monotonic seconds, the reasons it gave): asked at most every `MEMORY_LOOK_SECONDS`.
_memory_look: tuple[float, str | None] = (-1e9, None)


def code_tabs_open() -> int:
    """How many tabs the code-first workers have open now."""
    return _code_tabs


async def _room_for_a_tab() -> None:
    """Raises `MemoryHeld` while the page browser holds over `visit.BROWSER_MEMORY_MAX` or the machine has under
    `visit.FREE_MEMORY_MIN` free, the same limits as a visit's tabs; looked at every `camoufox.MEMORY_LOOK_SECONDS`."""
    global _memory_look
    from app.jobsearch.browser import camoufox
    from app.jobsearch.browser.recipes import visit  # it imports this module

    looked, why = _memory_look
    if time.monotonic() - looked >= camoufox.MEMORY_LOOK_SECONDS:
        driver = getattr(camoufox.shared(), "driver", None)
        if driver is None:  # no browser is up: it holds nothing, and its start is no tab to be held back
            return
        measure = functions.carrying(visit._measure, driver)
        browser, free = await asyncio.get_running_loop().run_in_executor(None, measure)
        why = visit.too_much(browser, free)
        _memory_look = (time.monotonic(), why)
    if why:
        raise MemoryHeld(f"no new tab while {why}")


async def page_guards() -> None:
    """What holds a page load back for a reason that is no word on the page: the app's own connection looking down
    (PRD 28.5e, and "when the tunnel is wanted and not up it reads nothing") or no memory for another tab. Asked before
    a page-gap slot is reserved too (`_turn`), so a hold does not spend the slot and the break count."""
    if light_check.paused():
        raise ConnectionDown("the app's own connection looks down, so no page is loaded now")
    await _room_for_a_tab()


class LeaseHeld(BrowserUnavailable):
    """The page could not be loaded because another site of the host's job system holds the system's page lease: nothing
    was loaded, nothing tried (PRD 28.5c)."""


#: What a read of a board only its own browser reads says when that browser cannot be had.
NEEDS_OWN_BROWSER = "this board's pages are read only in its own browser, which is not installed or not signed in yet"


async def open_tab(tools, url: str = "about:blank") -> tuple[str, str]:
    """A new tab of the page browser, attached: (targetId, sessionId). `tools` is what speaks to the tab
    (`record_camoufox.CamoufoxTools`)."""
    target = (await tools.call("Target.createTarget", {"url": url}))["targetId"]
    attached = await tools.call("Target.attachToTarget", {"targetId": target, "flatten": True})
    return target, attached["sessionId"]


_TEXT_LENGTH = "((document.body && document.body.innerText) || '').length"


async def open_page(url: str) -> Page:
    """The page at `url` as the page browser (Camoufox) shows it (tests replace this), once the lease of its job
    system's one-site-at-a-time turn is held (the night's reads and other loads hold it too); a lease that does not
    come in time raises BrowserUnavailable. See `_load_page` for what the load is."""
    timing = _timing.get()
    asked = time.monotonic()
    try:
        async with groups.page_turn_lease(br.host_of(url)):
            if timing is not None:
                timing.lock_wait += time.monotonic() - asked
                timing.paged = True
            return await _load_page(url)
    except groups.TurnTimeUp as late:
        raise LeaseHeld(f"the page could not be loaded now: {late}") from None


async def _load_page(url: str) -> Page:
    """The page at `url` loaded in a tab of the shared
    browser, a bot check waited out and a cookie banner accepted by the driver, then scrolled down at the natural pace
    and read. A bot check that stays is a refusal: the page's status is then 403. Raises BrowserUnavailable, and for a
    board only its own browser reads, nothing is opened."""
    from app.jobsearch.browser import camoufox
    from app.jobsearch.fetch import natural

    if registry.own_browser(url):
        raise BrowserUnavailable("a page of a board only its own browser reads: the page browser does not load it")
    await page_guards()
    global _code_tabs
    _code_tabs += 1
    try:
        return await _read_in_tab(url, camoufox, natural)
    finally:
        _code_tabs -= 1


async def _read_in_tab(url: str, camoufox: Any, natural: Any) -> Page:
    """`_load_page`'s tab: opened, the page loaded, scrolled and read."""
    bound = camoufox.drain_wait.set(0.0)  # a restart's wait is not spent: the item is held at once for a later try
    try:
        return await _in_tab(url, camoufox, natural)
    finally:
        camoufox.drain_wait.reset(bound)


async def _in_tab(url: str, camoufox: Any, natural: Any) -> Page:
    place_out: dict | None = None
    async with camoufox.shared().tab(br.host_of(url) or url) as (driver, tab):
        went = await driver.navigate(tab, url)
        rng = random.Random()
        if went.check != camoufox.STAYS:
            await sleep(SETTLE_SECONDS)
            for _ in range(int(FILL_SECONDS / FILL_EVERY)):  # loaded is not drawn: wait for the page's text to appear
                try:
                    with camoufox.running(tab, "wait for the page's text (text length)"):
                        shown = int(await driver.evaluate(tab, _TEXT_LENGTH) or 0)
                except (TypeError, ValueError):
                    shown = 0
                if shown >= FILL_CHARS:
                    break
                await sleep(FILL_EVERY)
            steps = natural.dwell_steps(rng, registry.natural_for(br.host_of(url)))
            if (screen := _place_screen.get()) is not None:  # the place, before the page is scrolled
                place_out = await top_of_page.read(driver, tab, screen, camoufox.running)
            if place_out is None:
                try:
                    for fraction, pause in steps:
                        if await driver.scroll(tab, fraction, rng):
                            break
                        await sleep(pause)
                except BrowserUnavailable as exc:  # the page is read all the same
                    log.info("a posting's page could not be scrolled (%s): it is read as it is", exc)
        with camoufox.running(tab, "final read (outerHTML)"):
            html = await driver.evaluate(tab, f"document.documentElement.outerHTML.slice(0, {PAGE_MAX_CHARS})")
    status = went.settled_status  # a check that cleared by itself is no refusal (CLAUDE.md, 2026-11-20)
    if went.check == camoufox.STAYS and not _says_no(status):
        status = 403
    return Page(url=went.url or url, status=status, html=str(html or ""), check=went.check == camoufox.STAYS,
                place_out=place_out)


#: How the code waits out a page gap (tests replace it).
sleep = asyncio.sleep


# --- what code makes of an item ---------------------------------------------------------------------------------------


@dataclass
class Job:
    """What the code-first worker needs of an item, read while it is leased."""

    item_id: str
    kind: str
    link: str
    domain: str
    title: str | None
    named: bool  # a job added by its link: its title and company must come with the text
    site: str = ""  # a record item: the site's key
    recipe: dict | None = None  # a live posting recipe of the link's host (`recipe_live.posting_recipe_for`)
    recipe_id: object = None
    page_recipe: dict | None = None  # a live page recipe of the link's site (`recipe_live.page_recipe_for`)
    ext_id: str = ""  # a listing item: the board posting's id, whose page is read
    code_only: bool = False  # a role in Followup needed's source item: only the code takes it, no session does
    detail_refused: str | None = None  # robots.txt refused the job system's own route for this posting (what it said)
    stopped: str | None = None  # the job system's own read met a refusal or a rest of the host: no browser fallback
    feed_unasked: str = ""  # why the job system's feed was never asked and its page was read instead (feed_then_page)
    page_note: str = ""  # what the page read in the browser after the job system's own answer failed came to
    employer: "ats.Board | None" = None  # the board its employer has recorded: it names the customer a link does not
    crashed_before: bool = False  # the item's last try crashed the page browser's tab (its kept note says so)
    why: str = ""  # why code could not settle it, when it says (a pass-on's reason, logged with the host)
    place_screen: PlaceScreen | None = None  # a read of a role's posting page: the owner's place rule, asked at the top
    page_for_rest: bool = False  # its job system's feed rests: its posting's page is read instead (`rested_page`)
    page_instead: bool = False  # the job system's feed gave no word on it (a rest, or robots.txt): its page is
    feed_closed: bool = False  # robots.txt closes the feed to automated readers: a page it closes too ends the item
    role_id: Any = None  # the role the item is for, when it is for one
    company: str | None = None  # that role's company as the board gave it (an unnamed client has no employer's site)
    search_terms: tuple[str, ...] = ()  # the owner's target-title words, typed in a board's own search box
    box_seconds: float | None = None  # a saved-search read's own work box (the owner's scan box), not `CODE_SECONDS`
    recipe_ran: bool = False  # the host's posting recipe made its own read (a held, rested or refused try did not)


def _is_this_job(page: str, job: Job) -> bool:
    """Whether a page with no embedded JobPosting is this job's: a heading of the page (its `og:title`, its `h1`, its
    title) is the role's title (`this_posting.is_title`: the title with a tail that says the site or the job's number,
    not a heading that lists many jobs). The title merely being in the text is not enough: a page that lists many jobs
    holds it too. A role with no title cannot be told, so it is not."""
    return this_posting.has_title_heading(page, job.title)


def _its_title(job: Job, said: str | None) -> bool:
    """Whether the title a page's JobPosting states is this job's: the same title once folded, or one that holds the
    other with a tag of its own ("Title (US Field)", "Title - Unit"; `this_posting.same_job`). Found when four postings
    of a job system came back unreadable (2026-11-29): the page held the whole description, but its title carried a tag
    the role's did not, and the read took the page for another job's. True when the job has no title or the page states
    none."""
    said = htmllib.unescape(said) if said else said
    return not (job.title and said) or employer_posting.titles_match(job.title, said) or this_posting.same_job(
        job.title, said)


def _from_page(page: str, job: Job) -> dict | None:
    """A `text` result from the JobPosting a page embeds, or, when it embeds no description, from its main readable text
    (`adapters.page_text`), when it is the whole posting of this job, else None. A page's own text names no company, so
    a job added by its link (which needs the title and the company with the text) is read only from an embedded
    JobPosting."""
    facts = posting_facts(page)
    if not facts.get("text"):
        found = None if job.named else adapters.page_text(page)
        text = whole_text(found)
        return {"result": browser_pace.TEXT, "text": text} if text and _is_this_job(page, job) else None
    text = whole_text(lined(page, facts["text"], job.link))
    if text is None:
        return None
    if not _its_title(job, facts.get("title")):
        return None  # another job's posting
    if job.named and not (facts.get("title") and facts.get("company")):
        return None
    return {"result": browser_pace.TEXT, "text": text, "title": facts.get("title"), "company": facts.get("company")}


def _parse(job: Job) -> "ats.Link | None":
    """What the job's link says of a job system, with the board its employer has recorded to name the customer a link
    does not (`ats.parse`)."""
    return ats.parse(job.link, job.employer) if job.employer is not None else ats.parse(job.link)


def _feed_reader(reader: object) -> bool:
    """Whether a job system's reader answers from a public feed (a runbook's `read`) and not from its posting's own
    page (a `detail` that is a page: asking that page again is the same read) or from code."""
    if not isinstance(reader, FeedAdapter):
        return False
    return reader.feed.detail is None or reader.feed.detail.answer == "json"


def _feed_then_page(reader: object) -> bool:
    """Whether a job system's runbook says its posting is read from the feed first and its page when the feed fails
    (`flags.feed_then_page`, the owner, 2026-12-08)."""
    return isinstance(reader, FeedAdapter) and reader.runbook.flags.feed_then_page


def _page_for(job: Job, why: str, *, asked: bool = False) -> None:
    """A `feed_then_page` item goes to its page, with one engine log line saying why (no part for the feed's address,
    no word from the feed, a rest). `asked`: the feed was asked and gave no word; otherwise it was never asked and the
    note says so."""
    job.page_instead = True
    if not asked:
        job.feed_unasked = why
    log.info("feed_then_page: item %s reads its page, not the feed: %s", job.item_id, why)


def _feed(found: "ats.Link | None") -> bool:
    """Whether the job system a link is on answers for it from a public feed, so its posting page is never asked: the
    link names a posting the system's reader reads from a feed, or sits on the system's own host with no board the app
    can name for it (`_no_board`). A system whose reader is code, whose feed is its posting's page, or that has no
    reader keeps the page fallback."""
    if found is None:
        return False
    return _feed_reader(getattr(found.read, "reader", None)) if found.read is not None else _no_board(found)


def _no_board(found: "ats.Link") -> bool:
    """Whether a link is on a job system with a feed whose board the app cannot name for it (an old embed form that
    names none, and no board recorded for the employer): the feed has nothing to be asked, and the page is not asked
    instead."""
    return (found.system is not None and found.board is None and _feed_reader(found.reader)
            and not _feed_then_page(found.reader))


async def _read_by_feed(job: Job, found: "ats.Link") -> dict | None:
    """The posting's text from the job system's public feed (`postings.read_link`: its own answer, then its board's
    list), the posting's page never asked, so a block of the page host holds no role. The role is closed when the system
    says it is gone; a refused or resting feed holds the role with its own reason (`job.stopped`); a feed that answers
    with no whole text is no word on the posting (None, and the page is not read around it). A system whose runbook
    says `feed_then_page` (the owner, 2026-12-08) is the exception: its page is read when its board lacks a part the
    feed's address needs, and when the feed gave no word on the posting (it failed, or gave no text)."""
    read = found.read
    reader = read.reader if read is not None else None
    flagged = _feed_then_page(reader)
    if read is None or (not flagged and not ats.complete(read.board.system, read.board.parts)):
        job.stopped = "no board of this job system is known for the link, and its page is not read instead"
        return None
    if isinstance(reader, FeedAdapter) and flagged and (
            lacking := [n for n in reader.feed.board_parts if not read.board.parts.get(n)]):
        # the feed has nothing to be asked for this board: its page is read, nothing held
        _page_for(job, f"the board lacks {', '.join(lacking)}, so the feed has no address")
        return None
    if job.page_for_rest:  # the feed rests: it is not asked, and the posting's page is read (`rested_page`)
        if flagged:
            _page_for(job, "the feed rests")
        else:
            job.page_instead = True
        return None
    api = polite.make()
    try:
        got = await postings.read_link(api, job.link, job.employer)  # its list call stays outside `posting_page`
    finally:
        await api.close()
    if text := whole_text(got.text):
        return {"result": browser_pace.TEXT, "text": text, "posted": got.facts.get("posted")}
    if got.outcome == postings.CLOSED:
        return {"result": browser_pace.GONE, "url": job.link, "note": got.gone}
    if got.stopped:  # a refusal or a rest of the host (the owner, 2026-11-28, every job system: a rest reads the page)
        if rested_page.flagged(job.link) and host_stops.is_rest(got.stopped):
            if flagged:
                _page_for(job, "the feed rests", asked=True)
            else:
                job.page_instead = True
        else:
            job.stopped = got.stopped
        return None
    if got.refused:  # robots.txt closes the feed's route (the owner, 2026-11-28, 5 A): its page is read where it allows
        job.detail_refused, job.page_instead, job.feed_closed = got.refused, True, True
        return None
    if flagged:  # the feed gave no word on the posting (it failed, or answered with no text): its page is read
        _page_for(job, "the feed gave no word on the posting (no address, a failure or no text)", asked=True)
        return None
    job.page_note = "the job system's own feed answered with no whole text of the posting"
    return None


async def _named_by_feed(job: Job, found: "ats.Link") -> dict | None:
    """A job added by its link, read from its job system's public feed when the system has one: the text from the feed's
    own answer for the posting, else from its board's list, and the title from the feed too, with the company the board
    names (the feed's own `company` when it gives one, else the customer the link names, `ats.customer_name`: never a
    job system's own domain word, a generic word or a bare host, PRD 32.3l),
    so the posting's page, which a host may refuse to a browser, is never asked (PRD 48.20, the owner, 2026-11-23). None
    when the feed gives no whole text, no title or no board (the page is read as before); the role is closed when the
    system says it is gone; a refused or resting feed holds the item with its own reason (`job.stopped`). A system whose
    runbook says `feed_then_page` (the owner, 2026-12-08) is asked as `_read_by_feed` asks it: its board needs the
    parts the feed's address names, not `ats.complete`'s."""
    if found.read is None:
        return None
    reader = found.read.reader
    if isinstance(reader, FeedAdapter) and _feed_then_page(reader):
        if any(not found.read.board.parts.get(n) for n in reader.feed.board_parts):
            return None  # the feed has nothing to be asked for this board: its page is read
    elif not ats.complete(found.read.board.system, found.read.board.parts):
        return None
    if not isinstance(reader, FeedAdapter) or not _feed_reader(reader):
        return None
    api = polite.make()
    said: dict = {}
    gone: str | None = None
    try:
        if reader.feed.detail is not None and not reader.detail_is_item:
            try:
                with polite.posting_page():
                    said = dict(await reader.detail(api, found.read.board.parts, found.read.posting))
            except adapters.AdapterError as exc:
                gone = polite.posting_gone(job.link, exc.status)
            except polite.RobotsRefused:
                pass
            except polite.Refused as exc:
                job.stopped = str(exc) or type(exc).__name__
                return None
            except (httpx.HTTPError, ValueError):
                pass
        if not (whole_text(said.get("text")) and said.get("title")) and not reader.runbook.flags.posting_only:
            try:
                board = await reader.read(api, found.read.board.parts)
            except (adapters.AdapterError, polite.RobotsRefused, httpx.HTTPError, ValueError):
                board = None
            except polite.Refused as exc:
                job.stopped = str(exc) or type(exc).__name__
                return None
            if board is not None:
                ext_id = str(found.read.posting["ext_id"])
                listed = next((p for p in board.postings if str(p.get("ext_id")) == ext_id), None)
                if listed is not None:
                    said = {**listed, **{k: v for k, v in said.items() if v}}
                    gone = None  # the list holds the posting, whatever its own answer said
                elif board.postings and not board.truncated:
                    gone = gone or f"the job system's own list of open postings does not hold posting {ext_id}."
    finally:
        await api.close()
    text, title = whole_text(said.get("text")), str(said.get("title") or "").strip()
    if text and title:
        host = urlsplit(job.link).hostname or ""
        company = str(said.get("company") or "").strip() or ats.customer_name(job.link) or ""
        if company and company.lower() != host.lower():
            out = {"result": browser_pace.TEXT, "text": text, "title": title, "company": company}
            if said.get("posted"):  # the day the feed gave, never an invented one (PRD 28.9)
                out["posted"] = said["posted"]
            return out
    if gone and not text:
        return {"result": browser_pace.GONE, "url": job.link, "note": gone}
    job.page_note = "the job system's own feed gave no whole text, title and company of the posting"
    return None


async def _read_by_board_search(job: Job, state: posting_link.SearchState, turn) -> dict | None:
    """A posting whose stored link is a saved search on a careers home (`posting_link.search_state`), found as a person
    finds it: the board's careers home is opened, the owner's title words are typed in its own search box and the row of
    this posting is clicked and read (`recipes/board_search.py`; the owner, 2026-12-06: "Yes."). The link is never
    opened cold. A hand-back's fields, or None when code cannot do it (the site has no page recipe with a search box,
    or the page does not allow it): a session is then given the steps (`items._offer`), never the link to open as it
    is. A search that shows no row of this posting is `gone`, settled once."""
    from app.jobsearch.browser.recipes import board_search

    if not job.page_recipe or job.page_recipe.get("kind") != "page":
        return None
    try:
        recipe = skills.parse_page(job.page_recipe)
        got = await board_search.read(recipe, state.home, list(job.search_terms), title=job.title,
                                      number=state.words, turn=turn, place_screen=job.place_screen)
    except polite.Refused as refused:  # the board refused: no try is used, as for any host that refuses
        job.stopped = str(refused)
        return None
    except (polite.Rested, ValueError, skills.SkillError) as exc:
        job.page_note = f"the board's own search could not be used ({str(exc)[:80]})"
        return None
    if got is None:
        return None
    if got.get("gone"):
        return {"result": browser_pace.GONE, "url": job.link, "note": got["gone"]}
    if out := got.get("place_out"):  # the place at the top of the row's page is a clear mismatch (2.58.1, PRD 28.20)
        return {"result": top_of_page.PLACE_OUT, "url": job.link, "location": out.get("location"),
                "work_mode": out.get("work_mode"), "note": out.get("reason")}
    return {"result": browser_pace.TEXT, "text": got["text"], "raw": got["raw"]}


def _unreadable_note(job: Job, why: str, both: str) -> str:
    """The note of a role's posting that code could not read."""
    if job.feed_unasked:  # the feed was never asked: the note says the page was read, not that the feed gave no text
        return (f"{noise.PAGE_READ_NOTE} ({job.feed_unasked}); {why}{both}; "
                "its postings are read by code, so it is tried again later")[:browser_pace.NOTE_MAX]
    return (f"{noise.JOB_SYSTEM_NOTE} ({why}){both}; "
            "its postings are read by code, so it is tried again later")[:browser_pace.NOTE_MAX]


async def read_by_code(job: Job, hosts: frozenset[str], turn) -> dict | None:
    """A `read` item tried by code: the job system's own answer, the page read politely, then the app's browser when the
    page draws itself. Returns a hand-back's fields, or None (a session reads it). `turn()` waits out the domain's page
    gap before the browser loads a second page there."""
    link = job.link
    if (saved := posting_link.search_state(link)) is not None:
        return await _read_by_board_search(job, saved, turn)  # a saved search is never opened cold (2026-12-06)
    found = _parse(job)
    if _feed(found) and found is not None and not job.named and not is_board_link(link, hosts):
        # A job system with a public feed is read from the feed and nowhere else (PRD 28.5): its posting page on the
        # system's shared host is never fetched or opened, so a block of that page holds no role of any employer.
        got = await _read_by_feed(job, found)
        return await _read_page(job, link, turn) if got is None and job.page_instead else got
    if job.named and _feed(found) and found is not None and not is_board_link(link, hosts):
        if got := await _named_by_feed(job, found):  # a job added by its link: the feed names it (PRD 48.20)
            return got
        if job.stopped:
            return None
    # Two tiers (the owner, 2026-11-21: "its a tier system. its 'try the API if we think we have it' if it doesn't work
    # for some reason, fall back to the browser"): a job system's own answer first, whatever browser is chosen; when it
    # gives no whole text, the page in the chosen browser. A refusal or a rest of the host is no reason to try again.
    if job.recipe is not None and not is_board_link(link, hosts) and not job.named:
        # The host's posting recipe is THE reader of its pages (the owner, 2026-10-22): the posting's own data request,
        # through the polite fetcher. A page it cannot read goes the way it always went.
        fetch = polite.make()
        try:
            recipe = skills.parse_recipe(job.recipe)
            if isinstance(recipe, skills.HtmlPostingRecipe):  # the posting's own HTML, read by selector (PRD 49)
                from app.jobsearch.browser.recipes import html_run as html_recipe

                seen = await html_recipe.read_text(fetch, recipe, link)
                job.recipe_ran = True
                if seen is not None and seen.text is None and (said := polite.posting_gone(link, seen.status)):
                    return {"result": browser_pace.GONE, "url": link, "note": said, "via_recipe": True}
                if seen is not None and seen.gone:  # the page says the posting is closed: not live text
                    return {"result": browser_pace.GONE, "url": link, "note": seen.gone, "via_recipe": True}
                if seen is not None and (text := whole_text(seen.text)):
                    return {"result": browser_pace.TEXT, "text": text, "raw": seen.raw, "via_recipe": True}
                read = None
            else:
                read = await skills.read_posting(fetch, recipe, link) if isinstance(
                    recipe, skills.PostingRecipe) else None
                job.recipe_ran = True
            if read is not None:
                if read.text is None and (said := polite.posting_gone(link, read.reply.status_code)):
                    return {"result": browser_pace.GONE, "url": link, "note": said, "via_recipe": True}
                if text := whole_text(read.text):
                    return {"result": browser_pace.TEXT, "text": text, "via_recipe": True}
        except polite.RobotsRefused:
            pass  # robots.txt closes the recipe's route: the page in the browser is read (it consults none)
        except polite.Refused as refused:
            if _stop_in_force(job, refused, link):  # a refusal or a rest of the host: the page is not loaded again
                return None
            # no stop or rest holds the host (an address not public, a refusal earlier in the run, a runbook that did
            # not load): the read goes on as it did before the recipe, never held untried with no end
        except (httpx.HTTPError, ValueError, skills.SkillError) as exc:
            if isinstance(exc, skills.SkillError) and (blocked := _recipe_refusal(exc, link)) is not None:
                return blocked
            job.recipe_ran = not isinstance(exc, httpx.HTTPError)  # a site that did not answer ran no recipe
            # a changed site: the read goes on as it did before the recipe
        finally:
            await fetch.close()
    if job.page_recipe is not None and not is_board_link(link, hosts) and not job.named:
        # The site's page recipe has an element that holds a posting's text: its page is opened in the page browser and
        # that element read, by code (the owner, 2026-10-22). A page it cannot read goes the way it always went.
        from app.jobsearch.browser.recipes import html_run as html_recipe
        from app.jobsearch.browser.recipes import page_run as page_recipe

        try:
            if job.page_recipe.get("kind") == "html":  # selectors recorded for the page a plain fetch gets (PRD 49)
                html_fetch = polite.make()
                try:
                    seen = await html_recipe.read_text(html_fetch, skills.HtmlRecipe.model_validate(job.page_recipe),
                                                       link)
                finally:
                    await html_fetch.close()
                if seen is not None and seen.gone:  # the page says the posting is closed: not live text
                    return {"result": browser_pace.GONE, "url": link, "note": seen.gone}
                read = {"text": seen.text or "", "raw": seen.raw} if seen is not None else None
            else:
                read = await page_recipe.read_posting(skills.parse_page(job.page_recipe), link, turn)
                if read is not None and read.get("gone"):  # a bare 403: the posting was taken down, no refusal
                    return {"result": browser_pace.GONE, "url": link, "note": read["gone"]}
        except polite.RobotsRefused:
            read = None  # robots.txt closes the recipe's route: the page in the browser is read
        except polite.Refused as refused:
            if _stop_in_force(job, refused, link):  # a refusal or a rest (`Rested`) of the host: not loaded again
                return None
            read = None  # no stop or rest holds the host: the page in the browser is read, as before the recipe
        except (ValueError, skills.SkillError) as exc:
            if isinstance(exc, skills.SkillError) and (blocked := _recipe_refusal(exc, link)) is not None:
                return blocked
            read = None
        if read is not None and (text := whole_text(read["text"])):
            return {"result": browser_pace.TEXT, "text": text, "raw": read["raw"]}
    if found and found.read and not job.named and not is_board_link(link, hosts):  # tier one: the job system's answer
        # Every job system (the owner, 2026-11-28, "yes, every job system"): while its feed rests, the feed is not
        # asked and the posting's page is read at the natural pace; only a rest does this, never a refusal.
        # (`job.page_for_rest`: worked out once, when the item was leased, at the turn's own clock.)
        if rested_page.page_only(link):
            job.page_instead = True  # a job system read only in the page browser: no plain call, the page is read
        elif not job.page_for_rest:
            api = polite.make()
            try:
                got = await postings.read_link(api, link)
            finally:
                await api.close()
            if text := whole_text(got.text):
                return {"result": browser_pace.TEXT, "text": text, "posted": got.facts.get("posted")}
            if got.outcome == postings.CLOSED:  # the job system says the posting is gone: its page is not loaded
                return {"result": browser_pace.GONE, "url": link, "note": got.gone}
            if got.stopped:
                if not (rested_page.flagged(link) and host_stops.is_rest(got.stopped)):
                    job.stopped = got.stopped  # a refusal of the host: no fallback around it
                    return None
                job.page_instead = True  # a rest of the feed: the page is read (every job system, 2026-11-28)
            elif got.refused:  # the reader's own route is refused, which is no word on the posting: the next reader
                job.detail_refused = got.refused
                job.page_instead = job.feed_closed = True
        else:
            job.page_instead = True
        if job.page_instead:
            # A job system's posting is read on its own page in the page browser because its feed gave no word on it
            # (it rests, or its route is closed). A read in the page browser consults no robots.txt, and none is
            # requested or loaded for it (the owner, 2026-11-30).
            return await _read_page(job, link, turn)
    return await _read_page(job, link, turn)


async def _read_page(job: Job, link: str, turn=None) -> dict | None:
    """The posting's page in the page browser, its text read from the page (`_from_page`). `turn()` reserves the natural
    gap (a gap, and a break every few pages) before the load, as every page load of the code worker does."""
    if turn is not None:
        await turn()
    shown = _place_screen.set(job.place_screen)
    try:
        page = await open_page(link)
    finally:
        _place_screen.reset(shown)
    if refusal := _refusal(page, link):
        return refusal
    if said := polite.posting_gone(link, page.status, page.html):
        return {"result": browser_pace.GONE, "url": link, "note": said}
    if page.place_out is not None:  # the place at the top of the page is a clear mismatch: the read ends there
        return {"result": top_of_page.PLACE_OUT, "url": link, "location": page.place_out.get("location"),
                "work_mode": page.place_out.get("work_mode"), "note": page.place_out.get("reason")}
    got = _from_page(page.html, job)
    if got is None:
        if closed := _says_closed(page, job):  # no text, and the page says why: the posting is closed, not unreadable
            return {"result": browser_pace.GONE, "url": link, "note": f"The page says: {closed}"}
        job.page_note = _no_text_note(page.html, job)
    return {**got, "raw": page.html.encode("utf-8")} if got else None


def _says_closed(page: Page, job: Job) -> str | None:
    """The closed-posting words a posting's own page shows in place of the posting (`closed_words`, read from the page's
    own main content only, never its menus or similar jobs), or None. Asked only when the page gave no text."""
    if page_state(page.html, page.url) != STATE_REMOVED:
        return None
    return closed_words.found(_own_words(page.html))


def fit_note(note) -> str | None:
    """A hand-back note as the door takes it: squashed and clipped to its length, never refused for it. A refusal for
    length put one item back in the queue 204 times in a night (found 2026-11-30); a short note is kept as is."""
    if not note:
        return note
    text = squash(note)
    return text[:browser_pace.NOTE_MAX].rstrip() if len(text) > browser_pace.NOTE_MAX else text


def _no_text_note(html: str, job: Job) -> str:
    """Why a posting's page gave no text, in the words the item keeps: the posting it embeds is titled as another job
    (both titles named), else the page held no whole text."""
    said = htmllib.unescape(posting_facts(html).get("title") or "") or None
    if said and not _its_title(job, said):
        return f"the page's posting is titled \"{said}\", not \"{job.title}\""
    failed = []
    if not posting_facts(html).get("text"):
        failed.append("no JobPosting description")
        if len(_common._cut_scripts(html)) > _common.HTML_TEXT_MAX:
            failed.append(f"page text over {_common.HTML_TEXT_MAX} characters")
        elif not whole_text(adapters.page_text(html)):
            failed.append("no main text")
    if not _is_this_job(html, job):
        failed.append("no title heading matched")
    why = ", ".join(failed or ["text too thin"])
    return f"the page in the app's browser showed no whole text of the posting: {why}"


def _says_no(status: int) -> bool:
    """Whether a page that showed a bot check has a status that already limits the app (a rest: 429, and a board's 999)
    or refuses it (403): `fault.judge`'s verdict on the answer. Any other status is made 403, the refusal."""
    verdict = fault.judge(fault.Status(status, posting=True, bot_check=True))
    return verdict.whose is fault.Whose.SITE_LIMITED or verdict.counts_as_refusal


def _host(address: str | None) -> str:
    return (urlsplit(address or "").hostname or "").lower()


def _refusal(page: Page, asked: str, state: str | None = None) -> dict | None:
    """A `blocked` hand-back's fields when a board did not show the listing but limited or refused the app: its status
    (429 or 999 a rest, 403 a refusal) or a bot check it showed (`state`, a stop). The hand-back's own rule tells a rest
    (`host_stops.is_rate_limit`: an hour, then eight, no try used) from a stop (the first refusal pauses the site to the
    owner's next off hours start and the item waits for it, the second, after that, stops it for good and the item is
    stuck with the reason on the role's card; a followed board's every refusal pauses it to then, PRD 48.14 d). A site
    that is down (a 5xx, a timeout) is no refusal and gives none here: the note says which in its words. None when the
    page is no refusal."""
    # a page that was redirected to another host: that host refused, so the hand-back names its address and the stop
    # falls there, not on the host the read started at
    where = {"url": page.url} if page.url and _host(page.url) not in ("", _host(asked)) else {}
    shows_check = bool(page.check or bot_checks.shows_check(page.html))
    verdict = fault.judge(fault.Status(page.status, posting=True, bot_check=shows_check))
    if verdict.whose is fault.Whose.SITE_LIMITED:
        return {"result": browser_pace.BLOCKED, **where,
                "note": f"HTTP {page.status}: the site is rate limiting the app, so it rests"}
    if verdict.counts_as_refusal and shows_check:
        # a 403 is a refusal only when the page shows a bot check (the owner, 2026-11-23: "only the first two. Two
        # postings being removed isn't a sign the site is blocking us."); a bare 403 on a posting's page is the
        # posting taken down, which the caller settles as gone (`polite.posting_gone`)
        return {"result": browser_pace.BLOCKED, **where,
                "note": f"HTTP {page.status}: the site refused the page (a bot check)"}
    if state == STATE_CHECK:
        return {"result": browser_pace.BLOCKED, **where,
                "note": "a security check page: the site asked the visitor to verify they are human"}
    return None


def _stop_in_force(job: Job, refused: Exception, link: str) -> bool:
    """Whether a recipe's refusal leaves a stop or rest of the host in force (`host_stops.stopped_reason`): then the
    item is held untried (`job.stopped`) and the next try finds the stop at its lease and waits for its end. A refusal
    that leaves none (an address not public, a refusal earlier in the run) is no reason to hold: with nothing to end the
    hold, the item went back every 15 minutes for ever (found in the 2.57.3 release review), so the read goes on."""
    if not host_stops.stopped_reason(link):
        return False
    job.stopped = str(refused) or type(refused).__name__
    return True


def _recipe_refusal(exc: "skills.SkillError", link: str) -> dict | None:
    """A `blocked` hand-back's fields when a recipe's own read failed with a refusal's status (429 a rest, 403 a bot
    check, 202 a challenge document), judged as a loaded page's is (`_refusal`), or None when the error is no refusal.
    The page is then not loaded again: the stop or rest is the hand-back's to record."""
    from app.jobsearch.browser.recipes import html_run

    status = exc.status
    if status is None:
        return None
    challenge = status in html_run.CHALLENGE_STATUSES
    shown = Page(url=link, status=403 if challenge else status, html="", check=challenge or status == 403)
    return _refusal(shown, link)


async def source_by_code(job: Job, hosts: frozenset[str], turn=None) -> dict | None:
    """A `source` item tried by code. At an address no job board owns (the employer's own posting page) the page is read
    as a `read` is, and when it is the whole posting of the role, the role is sourced at that address with the text.
    On any job board's listing (the owner, 2026-11-25) the listing is opened in the app's browser and the address of the
    employer's posting is read from the page's data; when the page holds none, its Apply control is pressed once and
    the address the click lands on is judged (`_judged`). A board that limits or refuses the app, or shows a bot check,
    is handed back as `blocked` (`_refusal`: the rest or the stop a session's hand-back would have made: otherwise the
    item would go on to a session with none). Returns a hand-back's fields, or None (a session sources it; `job.why`
    says why)."""
    if job.domain not in browser_pace.code_source_domains() and not is_board_link(job.link, hosts):
        if turn is None:
            return None
        got = await read_by_code(job, hosts, turn)
        if got is None:
            return None
        if got["result"] == browser_pace.TEXT:
            return {**got, "result": browser_pace.FOUND, "url": job.link, "source_kind": "employer"}
        # a refusal of the employer's own page is handed back as it is (a rest or stop is the hand-back's to record,
        # as for a board's listing): dropped, a session would load the refused page again
        return got if got["result"] in (browser_pace.GONE, browser_pace.BLOCKED) else None
    if turn is not None:
        await turn()  # the first load of a listing keeps the natural gap too
    page = await open_page(job.link)
    if refused := _refusal(page, job.link):
        return refused
    if said := polite.posting_gone(job.link, page.status, page.html):
        return {"result": browser_pace.GONE, "url": job.link, "note": said}
    read = apply_link(page.html, page.url or job.link, hosts)
    if refused := _refusal(page, job.link, read["state"]):
        return refused
    if read["state"] == STATE_REMOVED and read["gone_words"]:
        return {"result": browser_pace.GONE, "url": job.link, "note": f"The listing says: {read['gone_words']}"}
    if read["state"] != STATE_OPEN:
        return None  # a sign-in wall or a check: a session decides
    html = page.html
    if browser_pace.reads_postings(job.domain) and not read["url"] and not _has_flight(html) and turn is not None:
        # the page the browser shows holds none of the board's page data (its script text was taken out): the same page,
        # fetched once at the domain's own pace, does (robots.txt allows /job-detail)
        await turn()
        if fetched := await _fetched_html(job.link):
            html = fetched
            read = apply_link(html, page.url or job.link, hosts)
    if read["url"]:
        return {"result": browser_pace.FOUND, "url": read["url"], "source_kind": "employer"}
    if read["easy_apply"] and (text := listing_text(html)):
        got = {"result": browser_pace.EASY_APPLY, "url": job.link, "text": text}
        if read.get("apply_type"):
            got["note"] = f"the page data gives the apply type {read['apply_type']}, with no employer address"
        return got
    if not read["easy_apply"] and not read["candidates"] and turn is not None:
        # the page names no address: the listing's Apply is pressed once and where it leads is judged (2026-11-25)
        await turn()
        landing = await apply_click.click_apply(job.link)
        if not landing.clicked:
            # the listing was loaded again for the click: it is judged as any load is (a refusal, a bot check, a
            # posting taken down), never read as "no Apply" when it did not show a whole listing
            shown = Page(url=job.link, status=landing.status, html="", check=landing.check)
            if refused := _refusal(shown, job.link):
                return refused
            if said := polite.posting_gone(job.link, landing.status):
                return {"result": browser_pace.GONE, "url": job.link, "note": said}
            job.why = f"no address in the page's data and {landing.why or 'no Apply control could be pressed'}"
            if job.code_only and landing.why == apply_click.NO_CONTROL and not landing.thin:
                # no session will ever take it and the open page has nothing to press: nothing more will come of it
                return {"result": browser_pace.NOT_FOUND, "final": True,
                        "note": "the listing's page names no address and has no Apply control to press"}
        else:
            return _judged(job, hosts, html, landing)
    if job.code_only and browser_pace.reads_postings(job.domain) and read.get("apply_type") is None:
        # the page is open and was read, and its page data names no apply address: nothing more will come of it
        return {"result": browser_pace.NOT_FOUND, "final": True,
                "note": "the listing's page data names no address where Apply leads"}
    return None


def original_at_hand(link: str, hosts: frozenset[str]) -> tuple[str, str] | None:
    """What an address a board row's own data gives for where Apply leads (the owner, 2026-11-30, docs/PRD.md 32.6a:
    "no reason to use that status if we can immediately grab the original link") means, judged from the address alone
    (no page is read, no request made), the same three outcomes as `_judged`:

    - `("source", address)`: one employer's (or job system's) posting, the original;
    - `("career_site", address)`: a job system's board root or an employer's site root, no posting: the employer's
      career site, kept for the next night's full read;
    - None: another job board (skipped), a dead or unknown shape, a sign-in or apply page, or no address: nothing is
      concluded and the role is followed as it was (its source item clicks Apply, `source_by_code`)."""
    if not link or is_board_link(link, hosts):
        return None
    found = ats.parse(link)
    if is_single_posting(link) or (found is not None and found.one_posting):
        return ("source", link)
    parts = urlsplit(link)
    if found is not None and found.board is not None:
        site = _career_site(link, found)
    elif found is None and parts.hostname and parts.path in ("", "/") and not parts.query:
        site = _career_site(link, None)
    else:
        site = None
    return ("career_site", site) if site else None


def _stays_on_board(job: Job, hosts: frozenset[str], html: str | None) -> dict:
    """Apply opened nothing outside the listing (a form, a modal, a sign-in): the listing is left as it was. Its own
    text is an Easy Apply's, on a board the app knows; with none, or on a board it does not know, a try that found
    nothing."""
    if is_board_link(job.link, hosts) and (text := listing_text(html)):
        return {"result": browser_pace.EASY_APPLY, "url": job.link, "text": text,
                "note": "Apply opens no address outside the listing"}
    return {"result": browser_pace.NOT_FOUND, "note": "Apply opens no address outside the listing, and its text "
                                                      "could not be kept as an Easy Apply"}


def _career_site(landed: str, found: "ats.Link | None") -> str | None:
    """The address to keep as the employer's career site for a page that is no posting: a job system's board address
    where the address names a board, the page's own address (less its query and fragment) on any other site, None for
    a job system's own pages that name no board."""
    if found is not None and found.board is not None:
        return ats.board_url(found.board.system, found.board.parts) or None
    if found is not None and found.system is not None:
        return None
    parts = urlsplit(landed)
    return f"{parts.scheme}://{parts.netloc}{parts.path}" if parts.hostname else None


def _judged(job: Job, hosts: frozenset[str], html: str | None, landing: "apply_click.Landing") -> dict | None:
    """What the address a listing's Apply landed on means for the role (the owner, 2026-11-25), as a hand-back's fields,
    or None (a session decides; `job.why` says why):

    - the page stayed on the board (a form, a modal): `_stays_on_board`;
    - a bot check or a limit on the landing's host: `blocked`, the stop falls on that host (`_refusal`);
    - a dead link (404, 410, a removed page): `gone`, the role is let go;
    - another job board: not found for good, `Apply leads to another job board`, nothing chased;
    - the employer's posting, or a job system's posting: `found` at that address;
    - the employer's career site or a job system's board, no posting: not found for good, with the address in
      `career_site` for the caller to add as the employer's career site, so the next night's full read covers it."""
    landed = landing.url
    if not landing.moved or not landed:
        return _stays_on_board(job, hosts, html)
    shown = Page(landed, landing.status, landing.html)
    state = page_state(landing.html, landed) if landing.html else STATE_OPEN
    if refused := _refusal(shown, job.link, state):
        return refused
    removed = state == STATE_REMOVED and closed_words.found(_own_words(landing.html))
    if said := (polite.posting_gone(landed, landing.status, landing.html) or (
            f"the page says: {removed}" if removed else None)):
        return {"result": browser_pace.GONE, "url": job.link, "note": f"Apply leads to a dead link ({said})"[
            :browser_pace.NOTE_MAX]}
    if is_board_link(landed, hosts):
        if registry.key_of(_host(landed)) == registry.key_of(_host(job.link)):
            return _stays_on_board(job, hosts, html)
        return {"result": browser_pace.NOT_FOUND, "final": True, "note": "Apply leads to another job board"}
    found = ats.parse(landed, job.employer)
    if (is_single_posting(landed) or (found is not None and found.one_posting)
            or posting_facts(landing.html).get("title")):
        return {"result": browser_pace.FOUND, "url": landed, "source_kind": "employer"}
    if state == STATE_SIGN_IN:
        job.why = f"Apply leads to a sign-in page at {_host(landed)}, which is never signed in to"
        return None
    site = _career_site(landed, found)
    if site is None:
        job.why = f"Apply leads to a page of {_host(landed)} that names no posting and no career site"
        return None
    return {"result": browser_pace.NOT_FOUND, "final": True, "career_site": site,
            "note": f"Apply leads to the employer's career site ({_host(site)}), not to a posting; it is kept as the "
                    "employer's career site, so its postings are read in full the next night"}


def _has_flight(html: str | None) -> bool:
    """Whether a page holds the board's page data (the apply button's data, or the flight scripts that carry it)."""
    return bool(html) and ("applyButtonData" in html or "__next_f" in html)


async def _fetched_html(link: str) -> str | None:
    """One page fetched politely (robots.txt, the app's agent), or None when it was refused or did not answer."""
    fetch = polite.make()
    try:
        reply = await fetch.get(link, posting=True)
    except (polite.Refused, httpx.HTTPError, ValueError):
        return None
    finally:
        await fetch.close()
    return reply.text if reply.status_code == 200 else None


def listing_result(view: dict, job: Job) -> dict:
    """What a posting page's read-out (`signed_in.Run.view`) makes of a `listing` item, as a hand-back's fields: `gone`
    for a page that says the posting was removed; `text`, with the read-out as JSON bytes in `raw`
    (`capture.READ_KEYS`), for a page that gives the whole text (`whole.refusal` clean); a sign-in wall or a check shown
    in place of the posting, a rest or a stop; else `unreadable`, which keeps nothing: a page with no whole text is no
    page read."""
    capture = registry.board_reader("capture")  # it reads this module
    if capture is None:  # no reader of a board's pages here: such an item cannot have been made
        return {"result": browser_pace.UNREADABLE, "note": "the page showed no whole description of the posting"}
    name = browser_pace.site_name(job.domain)
    state = view.get("state")
    if state == STATE_REMOVED:
        return {"result": browser_pace.GONE, "url": job.link,
                "note": f"{name}'s page says the job is no longer accepting applications or has been removed"}
    if state == STATE_SIGN_IN:
        return {"result": browser_pace.BLOCKED, "note": signed_out_note(name)}
    if state == STATE_CHECK:
        return {"result": browser_pace.BLOCKED,
                "note": f"a security check page: {name} asked the visitor to verify they are human"}
    text = (view.get("text") or "").strip()
    if text and whole.refusal(text, f"the {name} posting's text") is None:
        read = json.dumps({key: view.get(key) for key in capture.READ_KEYS}, ensure_ascii=False)
        return {"result": browser_pace.TEXT, "raw": read.encode("utf-8")}
    return {"result": browser_pace.UNREADABLE, "note": "the page showed no whole description of the posting"}


def signed_out_note(name: str) -> str:
    """What a `listing` item says when the board (`name`) showed a sign-in page in a browser that is not the board's own
    (the guest or a session's): the browser is not signed in. It has the words of a rest ("try again later"), so the
    hand-back rests the board an hour and uses no try, as for a slow-down. (The board's own signed-in browser does not
    rest on a clock: it stops and asks the owner, `_board_signed_out`.)"""
    return f"{name} showed a sign-in page, so this browser is not signed in to {name}: try again later"


async def _board_signed_out(own_reader: Any, owner: str | None) -> NoReturn:
    """The board's own browser was found signed out (a sign-in page, or the board's 999): every read through it stops
    until the owner signs in again (`note_signed_out`: the record, and one notice for the owner), and this item
    waits with no try used and no rest on a clock (`BrowserUnavailable`). The owner, 2026-11-22 (PRD 48.20): "if
    [the board] gets signed out ... then it needs the human to intervene."."""
    await own_reader.note_signed_out(owner)
    await close_board_session()
    raise BrowserUnavailable(own_reader.unusable_words())


async def listing_by_code(job: Job, owner: str | None = None) -> dict:
    """A `listing` item tried by code: the role's board posting page opened in the board's own browser, one page in a
    tab of its own, and its read-out made a result (`listing_result`; the owner, 2026-11-05, docs/PRD.md 48.14). The
    page's turn on the app's one clock for the board was taken when the item was leased
    (`code_take`), so no second turn is taken here, and a slow-down is not waited out inside the run
    (`waits_out=False`: past `CODE_SECONDS` the item would time out with no rest recorded, and the next page would load
    thirty seconds later against a site that is limiting the app): the run ends and the hand-back rests the board an
    hour, then eight. Nothing is typed or clicked.

    Raises `BrowserUnavailable` when the board's own browser cannot be had (not installed or not signed in: nothing else
    is tried) or its tab would not open: no try is used. A check or a
    refusal is `blocked` with no rate-limit words (a stop: at the board until the owner's next off hours start, PRD
    48.14 d); a slow-down, or a sign-in page, with them (a rest)."""
    capture, own_reader = registry.board_reader("capture"), registry.board_reader("signed_in")
    if capture is None or own_reader is None:  # nothing here reads a board's pages
        return {"result": browser_pace.UNREADABLE, "note": "the app has no way to read this board's page"}
    name = browser_pace.site_name(job.domain)
    if not job.ext_id:  # the item names no posting that is still in the index: there is no page to open
        return {"result": browser_pace.UNREADABLE,
                "note": "the posting this item was made for is no longer in the index"}
    if not own_reader.own_browser():  # the board's own browser is not usable: nothing else reads its pages
        raise BrowserUnavailable(own_reader.unusable_words())
    views: list[dict] = []

    async def kept(_ext_id: str, view: dict) -> None:
        views.append(view)

    pages = await capture.read_pages(own_reader.make_driver(), [job.ext_id], kept, waits_out=False)
    if views:
        if views[0].get("state") == STATE_SIGN_IN:
            await _board_signed_out(own_reader, owner)
        return listing_result(views[0], job)
    if pages.unreachable:
        raise BrowserUnavailable(pages.unreachable)
    if pages.signed_out:
        await _board_signed_out(own_reader, owner)
    if pages.halted == capture.SLOWED:
        return {"result": browser_pace.BLOCKED, "note": f"{name} asked the app to slow down ({pages.stopped})"}
    if pages.stopped:  # a check or a refusal: a stop (`capture.RESTING` cannot come: no turn is taken here)
        return {"result": browser_pace.BLOCKED, "note": pages.stopped}
    return {"result": browser_pace.UNREADABLE, "note": f"{name} could not show the page (it answered with an error)"}


#: The one launch of a site's own browser that reads its waiting postings one after another (`capture.ReadSession`):
#: kept between the items of the code worker, closed when none waits (`code_once`), when a stop ends it, or when a read
#: fails (the owner, 2026-11-20: not "open, close, open, close"). In the app's one process.
_board: dict[str, Any] = {"session": None}
_board_lock = asyncio.Lock()


async def close_board_session() -> None:
    """The site's own browser closed, once, if a launch is open; harmless otherwise. Waits for the board lock, so a
    read of another worker is never cut under it (a caller that holds the lock closes with `_close_board_locked`)."""
    async with _board_lock:
        await _close_board_locked()


async def _close_board_locked() -> None:
    reading, _board["session"] = _board["session"], None
    if reading is not None:
        await reading.close()


async def wait_board_turn() -> None:
    """While the site's own browser is open, the next page's turn (its natural gap or break, `ReadSession.wait`) is
    waited out before the next item is taken, so no item is leased through a break (a lease is ten minutes; the
    item's time box is 120 seconds and starts after the wait). A stop met while waiting ends the launch."""
    async with _board_lock:
        reading = _board["session"]
        if reading is None or reading.ended or not reading.is_open:
            return
        if await reading.wait() is not None:
            await _close_board_locked()


#: Why a role whose posting names no company, and whose board page gives no address, is ended.
UNNAMED_CLIENT = ("The client is not named and the page gives no employer's address, so there is no site of its own "
                  "to find")


async def _read_publicly(job: Job, owner: str, ext_id: str, guest: Any, own_reader: Any) -> dict | None:
    """A `read` or `source` item of a board whose own browser cannot be used (signed out, or not set up): the posting's
    public guest page, one request through the board's one robots exception (`guest.read_posting`; no browser, no
    cookie), where that is switched on; else the item waits as it always did. A `read` is the
    page's whole text; a `source` is the employer's own Apply address when the page gives one, and waits (no try used)
    when it gives none, since only the signed-in page can say more. A page that says the posting is gone is `gone`.
    Raises `BrowserUnavailable` (when nothing public may be asked) with no try used; a page with no
    whole text is None, the caller's counted try (the owner, 2026-11-23: "if its signed out, it should use the public
    options")."""
    view = await guest.read_posting(owner, ext_id)
    name = browser_pace.site_name(job.domain)
    if view.get("state") == STATE_REMOVED:
        return {"result": browser_pace.GONE, "url": job.link,
                "note": f"{name}'s page says the job is no longer accepting applications or has been removed"}
    text = (view.get("text") or "").strip()
    whole_words = bool(text) and whole.refusal(text, f"the {name} posting's text") is None
    if job.kind == browser_pace.READ:
        return {"result": browser_pace.TEXT, "text": text} if whole_words else None
    if view.get("apply_url"):
        return {"result": browser_pace.FOUND, "url": view["apply_url"], "source_kind": "employer"}
    if text and employer_name.hidden(job.company):
        # the page was read and the client is unnamed: no employer's own site can be found for it, and the page gives no
        # address (the owner, 2026-11-28: "no need to keep it open")
        return {"result": browser_pace.GONE, "url": job.link, "note": UNNAMED_CLIENT}
    raise BrowserUnavailable(own_reader.unusable_words())  # no public address: only the signed-in page says it


async def _on_its_own_site(job: Job, owner: str) -> dict | None:
    """A `source` item of a board role, asked of the employer's own site before a public request of the board is
    spent on it (diagnosis F9, 2.40.0: the board answers a few public requests a night, then refuses): its posting there
    is the answer (`found`); the employer's board read, with no posting of that title on it, ends the role (`gone`:
    the owner, 2026-11-28, "If its not found, its not real. It might have been closed. no need to keep it open. Just
    close it."); a look that did not run (no employer site known, a refusal, a rest, a stop, a failure, two postings of
    the title) is None and concludes nothing, so the public page is read as before. A refusal is never asked again:
    the host's stop holds the board and the employer's board is tried once a day (`sourced.OWN_SITE_RETRY`)."""
    if job.role_id is None or employer_name.hidden(job.company):
        return None  # an unnamed client has no site of its own to look at
    from app.jobsearch.postings import sourced  # it reads this module's neighbours; imported here, never at the top

    look = await sourced.look_on_own_site(owner, job.role_id)
    if look.status == sourced.OWN_FOUND and look.link:
        return {"result": browser_pace.FOUND, "url": look.link, "source_kind": "employer"}
    if look.status == sourced.OWN_MISSING:
        return {"result": browser_pace.GONE, "url": job.link, "note": sourced.NOT_ON_ITS_OWN_SITE}
    return None


async def refused_by_code(job: Job, owner: str | None = None) -> dict | None:
    """An item whose link is on a board only its own browser reads, tried by code in the site's
    own browser (`registry.board_reader`): a `listing` is `listing_by_code`; a `source` or `read` is the posting's page
    read there, its Apply address (`source`) or its whole text (`read`) the answer. While that browser is unusable
    (signed out) a `source` or `read` is read from the posting's public page instead (`_read_publicly`). Raises
    `BrowserUnavailable`  when nothing can be read: the item waits, no try is used, and no session is
    handed it.
    Returns a hand-back's fields, or None when the page gave nothing (the caller makes it a counted try)."""
    capture, own_reader = registry.board_reader("capture"), registry.board_reader("signed_in")
    guest = registry.board_reader("guest")
    if job.kind == browser_pace.LISTING:
        return await listing_by_code(job, owner)
    if job.kind not in (browser_pace.SOURCE, browser_pace.READ):
        raise BrowserUnavailable("the page browser does not load this site, and no recording or scan of it is made")
    if capture is None or own_reader is None or guest is None:
        raise BrowserUnavailable(NEEDS_OWN_BROWSER)
    ext_id = guest.page_id(SimpleNamespace(owner=owner, employer_id=None, ext_id=None, url=job.link)) or ""
    name = browser_pace.site_name(job.domain)
    if not own_reader.own_browser():  # signed out or not set up: the public page, else it waits (the owner, 2026-11-23)
        if owner is None or not ext_id:
            raise BrowserUnavailable(own_reader.unusable_words())
        if job.kind == browser_pace.SOURCE and (found := await _on_its_own_site(job, owner)) is not None:
            return found  # the employer's own site said, so none of the board's few public requests is spent
        return await _read_publicly(job, owner, ext_id, guest, own_reader)
    if not ext_id:
        return {"result": browser_pace.UNREADABLE, "note": f"the link is not one of {name}'s posting pages"}
    views: list[dict] = []

    async def kept(_ext_id: str, view: dict) -> None:
        views.append(view)

    async with _board_lock:
        if _board["session"] is None or _board["session"].ended:
            _board["session"] = capture.ReadSession(own_reader.make_driver(), waits_out=False,
                                                    turn=lambda: capture.shared_turn(owner))
        reading = _board["session"]
        try:
            pages = await reading.read(ext_id, kept)
        except BaseException:  # a time out or a cancel leaves the browser in an unknown state: it is closed
            await _close_board_locked()
            raise
        if reading.ended:
            await _close_board_locked()
    if not views:
        if pages.unreachable:
            raise BrowserUnavailable(pages.unreachable)
        if pages.signed_out:
            await _board_signed_out(own_reader, owner)
        if pages.halted == capture.SLOWED:
            return {"result": browser_pace.BLOCKED, "note": f"{name} asked the app to slow down ({pages.stopped})"}
        if pages.stopped:
            return {"result": browser_pace.BLOCKED, "note": pages.stopped}
        return None
    view = views[0]
    state = view.get("state")
    if state == STATE_SIGN_IN:
        await _board_signed_out(own_reader, owner)
    if state == STATE_REMOVED:
        return {"result": browser_pace.GONE, "url": job.link,
                "note": f"{name}'s page says the job is no longer accepting applications or has been removed"}
    if state in (STATE_SIGN_IN, STATE_CHECK):
        return listing_result(view, job)
    text = (view.get("text") or "").strip()
    if job.kind == browser_pace.READ:
        if text and whole.refusal(text, f"the {name} posting's text") is None:
            return {"result": browser_pace.TEXT, "text": text}
        return None
    if view.get("apply_url"):
        return {"result": browser_pace.FOUND, "url": view["apply_url"], "source_kind": "employer"}
    if view.get("easy_apply") and text:
        return {"result": browser_pace.EASY_APPLY, "url": job.link, "text": text}
    return None


# --- the code-first worker --------------------------------------------------------------------------------------------


@dataclass
class Timing:
    """Where one item's seconds went, for the log line of its settling (`settled_line`): the pace waits, the wait for
    the job system's page lease, the seconds a page was read in the browser, and whether one was."""

    pace_wait: float = 0.0
    lock_wait: float = 0.0
    read: float = 0.0
    paged: bool = False
    turn_ready: datetime | None = None  # when the page turn this try reserved comes (its pace's ready time)


_timing: contextvars.ContextVar[Timing | None] = contextvars.ContextVar("code_timing", default=None)
#: The owner's place rule, set around the load of a read item's posting page (`_read_page`): the page's place is read
#: at the top of the page, before it is scrolled (`top_of_page`). None everywhere else.
_place_screen: contextvars.ContextVar[PlaceScreen | None] = contextvars.ContextVar("code_place_screen", default=None)


def settled_line(item_id, domain: str, timing: Timing) -> str:
    """The one log line of a settled item: its read group, the path it was read by (`code`: a page in the browser;
    `plain`: no page was opened), the seconds waited for the pace and for the lease, and the seconds read. No text of
    the page."""
    path = "code" if timing.paged else "plain"
    return (f"browser item {item_id} settled: group={groups.group_of_host(domain)} path={path} "
            f"pace_wait={timing.pace_wait:.1f} lock_wait={timing.lock_wait:.1f} read={timing.read:.1f}")


#: An item whose try took longer than this (seconds), or that has been tried this many times, is a WARNING line.
SLOW_ITEM_SECONDS = 300.0
WARN_TRIES = 3
#: The three ways an item's turn ends, in the night log's `browser.item` line.
SETTLED, HELD, HANDED_BACK = "settled", "held", "handed_back"


def _closed(outcome: str, result: object) -> dict[str, object]:
    """What the item cost (`kb`, `loads`, `reqs`) and what its bytes came to (`dead`: `failed` for an item that was
    blocked, held, unreadable or failed; `no_news` for a posting gone or not found, which is required work, not waste),
    from the item's accumulator (`work/functions.py`); nothing when no item was begun."""
    acc = functions.accumulator()
    if acc is None:
        return {}
    why = str(result or "")
    word = ("held" if outcome == HELD else "failed" if outcome == HANDED_BACK else
            why if why in (browser_pace.BLOCKED, browser_pace.UNREADABLE, browser_pace.FAILED) else
            functions.NO_NEWS if why in (browser_pace.GONE, browser_pace.NOT_FOUND) else "ok")
    got = acc.close(word)
    said: dict[str, object] = {
        "kb": got["kb"], "loads": got["loads"], "reqs": got["reqs"],
        "dead": "failed" if word in functions.FAILED else "no_news" if word == functions.NO_NEWS else "none"}
    if (spent := clock.open_split()) is not None:  # where the item's time went, from its span: the pace is not work
        w, cats = spent
        said["work_s"] = round(clock.w_net(w, cats), 1)
        said["waits"] = ",".join(f"{k}:{v:.1f}" for k, v in sorted(cats.items(), key=lambda kv: -kv[1])[:6]) or "none"
    return said


def say_item(outcome: str, item_id, kind: str, domain: str, timing: Timing | None, began: float | None, *,
             tries: int = 0, **more: object) -> None:
    """The one night line of an item's turn (`browser.item`): how it ended (`settled`, `held` untried, or `handed_back`
    to a session), its kind and read group, the seconds waited for the pace and for the lease and read, the seconds
    the turn took, the tries it had, and, on a hold or a failure, why and what it waited in. WARNING past
    `SLOW_ITEM_SECONDS` or at `WARN_TRIES` tries. Host and group names only: no address, no text of a page. Log only;
    never raises."""
    try:
        took = max(time.monotonic() - began, 0.0) if began is not None else 0.0
        timing = timing or Timing()
        spent = _closed(outcome, more.get("result"))
        traffic.say("browser.item", warn=took > SLOW_ITEM_SECONDS or tries >= WARN_TRIES, id=str(item_id), kind=kind,
                    outcome=outcome, group=groups.group_of_host(domain), path="code" if timing.paged else "plain",
                    pace_wait=round(timing.pace_wait, 1), lock_wait=round(timing.lock_wait, 1),
                    read=round(timing.read, 1), took=round(took, 1), tries=tries, **spent, **more)
    except Exception:  # a log that fails says nothing
        return


def lease_holder(domain: str) -> dict[str, object]:
    """Who holds the page lease of the domain's read group and for how long (`holder_site`, `held_for`), for the line of
    an item held back by it; empty when no lease is held. Names and seconds only."""
    try:
        lease = groups._LEASES.get(asyncio.get_running_loop(), {}).get(groups.group_of_host(domain))
        held = groups._holder(lease) if lease is not None else {}
        return {key: held[key] for key in ("holder_site", "held_for") if key in held}
    except Exception:
        return {}


def _waits(box: "time_box.Box | None") -> dict[str, object]:
    """The wait an item's try was last in (`last_wait`), for the line of a try that did not settle; empty when none."""
    last = getattr(box, "last_wait", None) if box is not None else None
    return {"last_wait": last} if last else {}


def _settled_note(got: dict) -> str:
    """The note of a "settled by code" line. A place_out names the place and way first, so the long reason that
    follows can be cut without losing what the close is judged by."""
    note = got.get("note") or ""
    if got.get("result") == top_of_page.PLACE_OUT:
        return f"place={got.get('location')}, work_mode={got.get('work_mode')}: {note[:120]}"
    return note[:200]


async def _turn(owner: str, domain: str, now: datetime | None = None,
                wall_left: Callable[[], float | None] | None = None) -> None:
    """Wait out the domain's page gap. With `wall_left` (the seconds left of the try's wall), a gap longer than that is
    not slept: `PaceAhead` is raised before anything is reserved (`browser_door.page_turn`)."""
    await page_guards()  # a load that would be held anyway takes no slot (each retry used to advance the gap)
    async with db.session_factory()() as session:
        at = now or datetime.now(UTC)
        if wall_left is None:
            wait = await browser_door.page_turn(session, owner, domain, at)
        else:
            wait = await browser_door.page_turn(session, owner, domain, at, wall_left=wall_left())
        await session.commit()
    if wait:
        if (timing := _timing.get()) is not None:
            timing.pace_wait += wait
            timing.turn_ready = at + timedelta(seconds=wait)
        # the item's box does not run through the gap
        async with time_box.waiting(f"the page gap of {domain}", "page_gap"):
            await sleep(wait)


#: What a page that crashed the browser's tab is settled with, once and twice. The first is a counted try; a page whose
#: last try ended the same way is settled for good (`final`), so it is never handed to the page browser again
#: (root-cause verdict, fix 2: a crashing page was read again every quarter of an hour).
CRASH_NOTE = "the page crashed the browser's tab"
CRASH_TWICE_NOTE = "the page crashed the browser twice"


class _ReadingFailed(Exception):
    """The reads that come before a try could not be made."""


#: How many code-first turns are open in this program (`code_once` between its start and its end): the nightly backup
#: waits for them (`work/night_backup.nothing_working`), since a turn works between the leases of its items too.
_turns_open = 0


def turns_open() -> int:
    """How many code-first turns are going on now."""
    return _turns_open


#: The code-first turns in flight, by worker id: the task running it and an event set when the turn is over. A drain
#: (`hand_back_in_flight`) reaches them through it.
_flying: dict[str, tuple[asyncio.Task, asyncio.Event]] = {}
#: The workers a drain asked to let go of their item: their turn's cancellation is that, not a shutdown.
_handing: set[str] = set()

#: The most a drain waits for the turns it cancelled to give their items back (a turn that does not let go in this
#: time is left; its item is given back with the rest by the lease release that follows).
HAND_BACK_WAIT = 5.0


async def hand_back_in_flight() -> int:
    """The lanes are stopping (`POST /agent/browser/drain`): every code-first turn in flight is cancelled where it is,
    in a pace wait or a read. It closes what it opened, and its item goes back to waiting untried (`_release_untried`:
    no try, no attempt row, no refusal), its domain's and group's pace left as reserved. The worker then takes no more
    (a drain hands out nothing). Returns how many turns were cancelled; waits for them to let go, up to
    `HAND_BACK_WAIT`."""
    flying = dict(_flying)
    for sid, (task, _) in flying.items():
        _handing.add(sid)
        task.cancel("the app is stopping")
    if flying:
        try:
            await asyncio.wait_for(asyncio.gather(*(over.wait() for _, over in flying.values())), HAND_BACK_WAIT)
        except TimeoutError:
            log.warning("%d code-first turn(s) did not let go of their item in %.0f seconds", len(flying),
                        HAND_BACK_WAIT)
    return len(flying)


async def _release_untried(owner: str, sid: str) -> None:
    """The turn of worker `sid` ended before it settled its item (a drain, or the app stopping): the item goes back to
    waiting as it was. Never raises: what it cannot give back comes back with its lease (`leases.expire`)."""
    try:
        async with db.session_factory()() as session:
            if await browser_door.code_release(session, owner, sid):
                log.info("browser item held by %s went back untried: the app is stopping", sid)
            await session.commit()
    except Exception:
        log.warning("the item of code-first worker %s could not be given back as the app stopped", sid, exc_info=True)


async def code_once(owner: str, sid: str, now: datetime | None = None, only: uuid.UUID | None = None) -> bool:
    """Lease the next item code tries first, try it, and hand back what came of it or pass it on to a session. Returns
    whether there was an item. The network work is done outside any transaction. With `only` (the owner door's
    `browser.try_item`) the item is that one waiting item, whatever the hour: handled and settled as any other. A drain
    or a stop cancels the turn: its item goes back untried (`hand_back_in_flight`)."""
    global _turns_open
    _turns_open += 1
    browser_pace.code_turn(sid, True)
    over = asyncio.Event()
    task = asyncio.current_task()
    if task is not None:
        _flying[sid] = (task, over)
    stack = contextlib.ExitStack()  # the item's tag and time span, begun once its kind is known (`_begin_item`)
    stack_token = _ITEM_STACK.set(stack)
    try:
        return await _code_once(owner, sid, now, only)
    except asyncio.CancelledError:
        handing = sid in _handing
        await _release_untried(owner, sid)
        if not handing:
            raise  # the app is shutting down, or the worker was ended: what is cancelled stays cancelled
        if task is not None:
            task.uncancel()  # a drain asked this turn alone to let go: the worker goes on (and takes nothing)
        return True
    finally:
        stack.close()  # in a finally: a failed or held item's time counts too
        _ITEM_STACK.reset(stack_token)
        _handing.discard(sid)
        _flying.pop(sid, None)
        over.set()
        browser_pace.code_turn(sid, False)
        _turns_open -= 1


#: The turn's exit stack (`code_once`): the item's tag and span are entered into it by `_begin_item`.
_ITEM_STACK: contextvars.ContextVar[contextlib.ExitStack | None] = contextvars.ContextVar("code_item_stack",
                                                                                         default=None)


def _begin_item(kind: str, item_id: object) -> None:
    """The item's turn is a piece of work of its function (`work/functions.py`: a `read` is a role page, a `map` a site
    learned, the rest are sites read): its bytes are counted to it and its seconds to the time ledger."""
    stack = _ITEM_STACK.get()
    if stack is None:
        return
    function = functions.of_item(kind)
    stack.enter_context(use.by("night_read"))
    stack.enter_context(functions.doing(function, item=str(item_id)))
    stack.enter_context(clock.span(function))


#: A write of a finished try that finds the database busy is tried this many times in all, `BUSY_WAIT_SECONDS` times the
#: try's number apart (short: the item's lease is under a minute, and a read already made is worth waiting for).
BUSY_TRIES, BUSY_WAIT_SECONDS = 4, 3.0
#: What a worker rests when its whole turn found the database busy, and how long an item is held when the try could not
#: be made for it (no try used).
BUSY_NAP_SECONDS, BUSY_HOLD_SECONDS = 5.0, 60.0
#: A code item turned away by the page browser's restart waits at most this long for it (seconds), then goes back as a
#: held item does; once the browser has restarted it goes back this many seconds on (2.54.4).
RESTART_WAIT_SECONDS, RESTART_RETRY_SECONDS = 240.0, 5.0


async def _pause(seconds: float) -> None:
    await sleep(seconds)  # this module's `sleep`, read at the call so a test can replace it


async def _writing[T](what: str, attempt: Callable[[AsyncSession], Awaitable[T]]) -> T:
    """Run `attempt` in a session of its own, committed after it, and again when the database is busy (`Busy`: the turn
    rolled back and changed nothing), up to `BUSY_TRIES`; the last `Busy` is raised."""
    async def once() -> T:
        async with db.session_factory()() as session:
            got = await attempt(session)
            await session.commit()
            return got

    return await busy.retrying(what, once, tries=BUSY_TRIES, wait=BUSY_WAIT_SECONDS, pause=_pause)


async def _hold(owner: str, sid: str, item_id: str, until: datetime, at: datetime, **kept) -> None:
    """Give the item back to waiting until `until`, untried (`code_hold`). A database that stays busy leaves it leased:
    its lease runs out and `leases.expire` gives it back; it is never passed on to a session for that."""
    async def hold(session: AsyncSession) -> None:
        await browser_door.code_hold(session, owner, sid, item_id, until, at, **kept)

    try:
        await _writing(f"the hold of browser item {item_id}", hold)
    except Busy:
        log.warning("browser item %s could not be held untried: the database stayed busy; its lease will run out",
                    item_id)


async def _code_once(owner: str, sid: str, now: datetime | None = None, only: uuid.UUID | None = None) -> bool:
    """The turn `code_once` counts."""
    await wait_board_turn()  # a launch left open waits out the natural gap (or break) now, before an item is leased
    async with db.session_factory()() as session:
        row = await browser_door.code_take(session, owner, sid, now, only)
        if row is None:
            await session.commit()
            if only is None:  # a try of one item asked for says nothing about the queue
                await close_board_session()  # nothing more waits: the browser of the site's postings closes once
            return False
        # the lease is committed first: the reads that follow are made in a reader's session, with no turn held
        leased = (str(row.id), row.kind, row.link or "", row.domain, row.site or "", row.role_id, row.posting_id,
                  bool(row.code_only), (row.last_note or "").startswith(CRASH_NOTE))
        tries = int(row.tries or 0)
        await session.commit()
    began0 = time.monotonic()
    item_id, kind, link, domain, site, role_id, posting_id, code_only, crashed_before = leased
    # A host or job system that rested or stopped after the item was handed out (the ask holds the ones the record
    # knows when it asks): nothing is tried. The item goes back untried until the stop ends, with no attempt row, no
    # try, no fetch and no page opened (the owner, 2026-11-24: "Once walls start to go up, we should avoid spending
    # cycles beaitng our head against the desk"). An item the owner asked to be tried (`only`) is tried as asked.
    at = now or datetime.now(UTC)
    # a rested feed's description is read on its page (`rested_page`), so only a hold that is no such rest stops it here
    on_page = rested_page.instead(link, kind, host_stops.holding_whys(link or domain, at))
    if only is None and host_stops.stopped_reason(link or domain, at) and not on_page:
        until = host_stops.stop_ends(link or domain, at)
        if until is None:  # a stop for good ends its items elsewhere (`host_stops.end_waiting`); no end is known
            from app.jobsearch.browser import takeable  # it reads the leases, which read this module
            from app.jobsearch.work import hours as night

            try:
                async with db.read_session_factory()() as reader:
                    until = night.later_day_tick((await profile_store.current(reader, owner)).settings,
                                                 takeable.grid_of_item(code_only), at)
            except Busy:
                until = at + timedelta(seconds=BUSY_HOLD_SECONDS)
        await _hold(owner, sid, item_id, until, at)
        log.info("browser item %s held untried by code: its host is stopped or resting until %s", item_id,
                 until.isoformat())
        say_item(HELD, item_id, kind, domain, None, began0, tries=tries, reason="its host is stopped or resting",
                 until=until.isoformat())
        return True
    job = Job(item_id=item_id, kind=kind, link=link, domain=domain, title=None, named=posting_id is not None,
              site=site, code_only=code_only, crashed_before=crashed_before, page_for_rest=on_page)
    hosts: frozenset[str] = frozenset()
    _begin_item(kind, item_id)
    why = "nothing whole and certain came of it"
    got: dict | None = None
    lease_held = False
    restart_held = False
    work_box: time_box.Box | None = None
    wall: asyncio.Timeout | None = None
    lease_taken = False  # the page lease was another site's: the line of the hold names its holder
    busy_held = False  # a write of the try found the database busy: nothing is known of the page, it waits a minute
    waited_out = False  # the try's waits ran past `CODE_WALL_SECONDS`: its domain is held, not only the item
    ahead: browser_door.PaceAhead | None = None  # the domain's next page is past what the wall leaves: held to then
    timing = Timing()
    began = time.monotonic()
    _timing.set(timing)

    turns_taken = 0

    def wall_left() -> float | None:
        # only the item's first turn may be answered with `PaceAhead`: a later turn (the re-fetch, the Apply click)
        # comes after a page loaded, which is not thrown away to be loaded again
        nonlocal turns_taken
        turns_taken += 1
        if turns_taken > 1:
            return None
        due = wall.when() if wall is not None else None
        return None if due is None else due - asyncio.get_running_loop().time()

    try:
        async with db.read_session_factory()() as reader:
            role = await reader.get(Opportunity, role_id) if role_id is not None else None
            page_of = (await reader.get(JobPosting, posting_id)
                       if kind == browser_pace.LISTING and posting_id is not None else None)
            # the board job whose page is opened: a posting of the nightly search holds its id, a role's own link
            # (the tracker's import) holds it in the link (`guest.page_id`)
            job.title = role.title if role is not None else None
            job.role_id, job.company = role_id, (role.company if role is not None else None)
            employer = await reader.get(Employer, role.employer_id) if role is not None and role.employer_id else None
            if employer is not None and employer.ats and employer.board:  # names the customer a link does not
                job.employer = ats.Board(employer.ats, dict(employer.board))
            guest = registry.board_reader("guest")  # it reads postings, which read this module
            job.ext_id = (guest.page_id(page_of) or "") if page_of is not None and guest is not None else ""
            hosts = await employer_posting.job_board_hosts(reader, owner)
            if kind == browser_pace.READ and not job.named:
                from app.jobsearch.browser.recipes import live as recipe_live  # it reads this module's neighbours

                page = await recipe_live.page_recipe_for(reader, owner, link)
                job.page_recipe = page.recipe if page is not None else None
                if posting_link.search_state(link) is not None:  # the board's own search takes the owner's words
                    current = await profile_store.current(reader, owner)
                    job.search_terms = tuple(current.criteria.search_phrases(first_only=True))
                    box = browser_pace.timebox(current.settings, kind, link)  # up to the scan box, not the 2 minutes
                    job.box_seconds = max(box.total_seconds(), CODE_SECONDS) if box is not None else None
                if role is not None:  # the owner's place rule: a page whose place it clearly rules out is not read
                    job.place_screen = PlaceScreen.of(await profile_store.current(reader, owner))

                posting_recipe = await recipe_live.posting_recipe_for(reader, owner, link)
                if posting_recipe is not None:
                    job.recipe, job.recipe_id = posting_recipe.recipe, posting_recipe.id
        reading = True
    except Exception:  # the item must not stay leased to this worker: it goes the way a failed try goes
        log.warning("reading for the code-first try of browser item %s failed", item_id, exc_info=True)
        why = "reading for the try failed"
        reading = False
        job = Job(item_id=item_id, kind=kind, link=link, domain=domain, title=None, named=posting_id is not None,
                  site=site, code_only=code_only, crashed_before=crashed_before)
    transient = not reading  # the try did not get to look at the page: it used no try
    faulted = False  # the page itself failed the browser: its own words, kept, and a counted try
    unloaded = False  # the page could not be loaded at all: it counts like a site that is down, no try used
    # A link on a board only its own browser reads is that browser's, or waits: no session is ever handed it.
    refused = registry.own_browser(link)
    if not (refused and kind in (browser_pace.SOURCE, browser_pace.READ)):
        await close_board_session()  # any other item (a listing opens the site's browser itself) ends the launch
    try:
        if not reading:
            raise _ReadingFailed
        # a saved-search read has the owner's scan box for its work and the wall of its waits on top of it
        async with asyncio.timeout((job.box_seconds or 0.0) + CODE_WALL_SECONDS) as wall, \
                time_box.box(job.box_seconds or CODE_SECONDS) as work_box:
            if refused:
                got = await refused_by_code(job, owner)
            elif job.kind == browser_pace.SOURCE:
                got = await source_by_code(job, hosts, lambda: _turn(owner, job.domain, now, wall_left))
            elif job.kind == browser_pace.RECORD:
                from app.jobsearch.browser.recipes import (
                    record as recipe_record,  # it uses this module's browser client
                )

                got = await recipe_record.record_by_code(owner, job.site)
            elif job.kind == browser_pace.LISTING:
                got = await listing_by_code(job, owner)
            else:
                got = await read_by_code(job, hosts, lambda: _turn(owner, job.domain, now, wall_left))
    except _ReadingFailed:
        pass  # `why` says so
    except browser_door.PaceAhead as pending:
        ahead = pending  # nothing was reserved or loaded: no try, no attempt row, no refusal (held below)
    except TimeoutError:
        if wall is not None and wall.expired():
            # the waits it was put through ran past the cap: nothing was lost, it is asked again when its turn comes
            lease_held, why, transient, waited_out = True, "it waited too long for its turn", True, True
            log.info("browser item %s: it waited %.0f seconds for its turn (%s): back untried", item_id,
                     CODE_WALL_SECONDS, work_box.last_wait if work_box is not None and work_box.last_wait else "a wait")
        else:
            # the box counts the item's work, never its waits (release 2.39.0): which wait it was last in is logged
            why, transient = "it took too long", True
            log.info("browser item %s: %s", item_id,
                     work_box.ran_out() if work_box is not None else "it took too long")
    except PageCrashed:
        # the page's own failure, one counted try: an unreadable page (a source's not found), never an absent browser
        why = CRASH_TWICE_NOTE if job.crashed_before else CRASH_NOTE
        got = {"result": browser_pace.NOT_FOUND if job.kind == browser_pace.SOURCE else
               browser_pace.UNREADABLE if job.kind in (browser_pace.READ, browser_pace.LISTING) else
               browser_pace.FAILED, "note": why}
        if job.crashed_before:  # the same item's page has now crashed the browser twice: settled, never read again
            got["final"] = True
    except LeaseHeld:
        # the page lease is another site's: nothing was loaded, nothing is tried
        lease_held, why, transient = True, "another site of this job system is being read now", True
        lease_taken = True
    except Held as short:
        # no memory for another tab, or our own connection is down: nothing was loaded, nothing is tried; it waits as
        # one whose lease is another's
        lease_held, why, transient = True, str(short), True
        restart_held = isinstance(short, DrainHeld)
    except Busy as busy_now:
        # the database was too busy for a write the try made (its page gap, a recipe's note): nothing is known of the
        # page, so no try is used and no session is paid to read it; it waits a minute (browser-01)
        lease_held, why, transient, busy_held = True, f"the database was busy ({str(busy_now)[:80]})", True, True
    except PageUnloadable as exc:
        # a page that could not be loaded at all counts like a site that is down (the owner, 2026-12-08): the kind's
        # own failure, with the note that tells the hand-back so; no try, no closing, no session handed the page. A
        # refusal never comes here (it is a result of the read or `PageWouldNotLoad`), nor a crashed tab
        unloaded = True
        detail = str(exc).split(": ", 1)[-1] if str(exc).startswith(_PAGE_FAULTS) else str(exc)
        why = f"{browser_pace.NO_LOAD_NOTE} ({detail[:80]})" if detail.strip() else browser_pace.NO_LOAD_NOTE
        got = {"result": browser_pace.NOT_FOUND if job.kind == browser_pace.SOURCE else
               browser_pace.UNREADABLE if job.kind in (browser_pace.READ, browser_pace.LISTING) else
               browser_pace.FAILED, "note": why}
    except BrowserUnavailable as exc:
        why, transient = f"the app's browser was not available ({str(exc)[:80]})", True
        if isinstance(exc, SiteTimeout):
            why = str(exc)  # the site's page, not an absent browser; the accounting below is the same
        counted = job.kind in (browser_pace.LISTING, browser_pace.RECORD) or (
            job.kind in (browser_pace.READ, browser_pace.SOURCE) and job.code_only)
        if counted and _page_fault(exc):
            # the page's own failure (its tab died, it would not load): one counted try, so a page that always does it
            # is given up on after the usual tries instead of being tried again every few minutes for ever; a code-only
            # read or source item is no longer left to `note_tab_failed` below, which used no try (found 2026-12-06:
            # six postings timed out every night with tries 0)
            faulted = True
            if job.kind in (browser_pace.READ, browser_pace.SOURCE):
                transient = False  # a counted try: the hand-back below must not rest it as an unlooked-at page
            # the browser's words about its tab ("would not load") are left out: the hand-back reads them as a tab
            # that never opened, which uses no try
            detail = str(exc).split(": ", 1)[-1] if str(exc).startswith(_PAGE_FAULTS) else str(exc)
            why = f"the page failed the browser ({detail[:80]})"
        elif job.kind in (browser_pace.LISTING, browser_pace.RECORD) or refused:
            browser_handback.note_tab_failed(job.item_id)  # the page was never seen: no try is used
    except Exception:  # whatever the try does, the item goes to a session
        log.warning("the app's code-first try of browser item %s failed", job.item_id, exc_info=True)
        why, transient = "the try failed", True
    if got is None and job.why and not transient and not faulted:  # code says why it could not settle it (logged)
        why = job.why
    via_recipe = bool(got and got.pop("via_recipe", False))
    # the host's recipe was asked: its health is how its reads go, but only a read it made counts; a held, rested,
    # refused, timed out or busy try is no failed read of it
    recipe_read = via_recipe or (job.recipe_ran and not job.stopped and not lease_held and not busy_held
                                 and ahead is None and not unloaded)
    if job.recipe_id is not None and recipe_read:
        from app.jobsearch.browser.recipes import live as recipe_live

        async def note(session: AsyncSession) -> None:
            await recipe_live.note_posting_read(session, job.recipe_id, via_recipe, now)

        try:
            await _writing(f"the recipe's health note of browser item {item_id}", note)
        except Busy:  # a health note lost is no reason to lose the read that follows
            log.warning("the recipe's health note of browser item %s was not kept: the database stayed busy", item_id)
    if ahead is not None and got is None and only is None:
        # The domain's next page is further off than the wall leaves (a break, a long gap, a rest's end): the item goes
        # back to waiting until then, with its domain and read group, with no try, attempt row or refusal counted, and
        # the worker takes the next item instead of sleeping on this one. It is takeable again only as any waiting item
        # is: in a ticked hour (`takeable`).
        await _hold(owner, sid, item_id, ahead.until, now or datetime.now(UTC), domain=domain)
        log.info("browser item %s held untried by code: its domain's next page is not due until %s", item_id,
                 ahead.until.isoformat())
        say_item(HELD, item_id, kind, domain, timing, began, tries=tries, reason="its domain's next page is not due",
                 until=ahead.until.isoformat(), **_waits(work_box))
        return True
    if lease_held and got is None and only is None:
        # Another site of the job system holds the page lease (PRD 28.5c): the item goes back to waiting for code, with
        # no attempt row, no try and no session woken, until the lease may be free (as a rest holds it, `code_hold`).
        hold_for = BUSY_HOLD_SECONDS if busy_held else groups.PAGE_TURN_WAIT
        if restart_held:
            # the browser is waiting to start again: the item waits for that (a bounded wait that takes no tab and no
            # page-gap slot), then goes back a few seconds on, not every two minutes through the whole drain (2.54.4)
            from app.jobsearch.browser import camoufox

            async with time_box.waiting("the page browser to start again", "lease"):
                restarted = await camoufox.shared().until_restart(RESTART_WAIT_SECONDS)
            hold_for = RESTART_RETRY_SECONDS if restarted else hold_for
        held_at = now or datetime.now(UTC)
        until = held_at + timedelta(seconds=hold_for)
        if waited_out and timing.turn_ready is not None:
            # the turn it was waiting for is the pace's ready time: nothing is offered before it (not a flat two
            # minutes, which sent a 1,144 second gap round 21 times in a night, each try loading its page)
            until = max(until, timing.turn_ready)
            hold_for = (until - held_at).total_seconds()
        await _hold(owner, sid, item_id, until, held_at, domain=domain if waited_out else None)
        log.info("browser item %s held untried by code: %s", item_id, why)
        say_item(HELD, item_id, kind, domain, timing, began, tries=tries, reason=why, hold_for=round(hold_for),
                 **(lease_holder(domain) if lease_taken else {}), **_waits(work_box))
        return True
    raw = got.pop("raw", None) if got is not None else None
    career_site = got.pop("career_site", None) if got is not None else None  # an address to keep as the employer's
    if got is not None:
        got.pop("via_recipe", None)
    if got is None and job.stopped:  # the host refused or rests: no try is used, the cause goes on with it
        why = f"the job system's own read was stopped ({job.stopped}); the page is not read around it"[
            :browser_pace.NOTE_MAX]
        # nothing of the posting was seen: no try is used, and it waits until the stop or rest ends, or until robots.txt
        # is read afresh (`ROBOTS_CACHE`), never the browser's short retry (the code worker re-took it all night)
        browser_handback.note_tab_failed(job.item_id, _waits_until(job, now or datetime.now(UTC)))
        if job.kind in (browser_pace.READ, browser_pace.SOURCE):  # it waits (no try used); no session reads around it
            got = {"result": browser_pace.NOT_FOUND if job.kind == browser_pace.SOURCE else browser_pace.UNREADABLE,
                   "note": why}
    elif (got is None and job.kind == browser_pace.READ and (system := _parse(job))
          and _code_reads(system)):  # its postings are read by code: never a session's, as before 2.18.0 (PRD 28.5c)
        both = f"; then {job.page_note}" if job.page_note else ""
        if job.detail_refused:  # the route was refused, so the page was read on: both reasons are the note's
            why = f"{job.detail_refused}; the job system's own route is not read, so the page is"
        # clipped to what the hand-back takes: a longer note was refused and the item handed out again, 204 times in a
        # night (found 2026-11-30); the cause stays up front
        got = {"result": browser_pace.UNREADABLE, "note": _unreadable_note(job, why, both)}
        if job.feed_closed:  # robots.txt closes the feed: the role is kept (handback), the prefix and reason unclipped
            head = f"{noise.FEED_CLOSED_NOTE}; {job.page_note or 'the page was not read'}"
            room = browser_pace.NOTE_MAX - len(head) - 4  # robots.txt's own words fill what is left, clipped
            got["note"] = f"{head} ({(job.detail_refused or '')[:room]})" if room > 20 and job.detail_refused else head[
                :browser_pace.NOTE_MAX]
        if transient or (job.detail_refused and not job.page_note):  # the page was not looked at: no try is used
            browser_handback.note_tab_failed(job.item_id)
    elif got is None and job.detail_refused:  # not an unreadable posting: no try is used, the cause goes on with it
        why = f"{job.detail_refused}; the job system's own route is not read, so the page is"[:browser_pace.NOTE_MAX]
    # no session is handed an item of a board only its own browser reads: what code could not read is a not found or an
    # unreadable page (a counted try; no try when the site's own browser was not there, `note_tab_failed` above), never
    # a pass to a session (a listing is settled below as it always was)
    if got is None and refused and job.kind != browser_pace.LISTING:
        got = {"result": browser_pace.NOT_FOUND if job.kind == browser_pace.SOURCE else
               browser_pace.UNREADABLE if job.kind == browser_pace.READ else browser_pace.FAILED,
               "note": why[:browser_pace.NOTE_MAX]}
    # no session takes a record item: a try that failed is a failed result
    if got is None and job.kind == browser_pace.RECORD:
        got = {"result": browser_pace.FAILED, "note": why}
    # nor a listing item: a try that found nothing is an unreadable page, never passed on (`code_pass_on` would leave it
    # waiting for nobody)
    if got is None and job.kind == browser_pace.LISTING:
        got = {"result": browser_pace.UNREADABLE, "note": why}
    # nor a role in Followup needed's source item (the owner, 2026-11-13): code is its only taker, so a try that found
    # nothing is a not found (three daily tries, then the role is closed as noise: `handback._source`); a try that could
    # not look (the browser, a time out, a failure of the try) is none: it rests, as a listing's does
    if got is None and job.kind == browser_pace.SOURCE and job.code_only:
        got = {"result": browser_pace.NOT_FOUND, "note": why[:browser_pace.NOTE_MAX]}
        if transient:
            browser_handback.note_tab_failed(job.item_id)
    # nor a role in Followup needed's read (PRD 32.6): a try that found nothing is an unreadable page, a counted try;
    # one that could not look rests, as a source's does
    if got is None and job.kind == browser_pace.READ and job.code_only:
        got = {"result": browser_pace.UNREADABLE, "note": why[:browser_pace.NOTE_MAX]}
        if transient:
            browser_handback.note_tab_failed(job.item_id)
    async def settle() -> bool:
        nonlocal why
        async with db.session_factory()() as session:
            if got is not None:
                try:
                    await browser_handback.hand_back(session, owner, job.item_id, got["result"], url=got.get("url"),
                                       text=got.get("text"), note=fit_note(got.get("note")), title=got.get("title"),
                                       company=got.get("company"), source_kind=got.get("source_kind"), now=now,
                                       sid=sid, raw=raw, final=bool(got.get("final")),
                                       place=got.get("location"), way=got.get("work_mode"),
                                       posted=got.get("posted"))
                    if career_site:
                        await keep_career_site(session, owner, role_id, career_site)
                    await session.commit()
                    timing.read = max(time.monotonic() - began - timing.pace_wait - timing.lock_wait, 0.0)
                    log.info("browser item %s settled by code: %s (%s): %s", job.item_id, got["result"],
                             br.host_of(job.link) or job.domain, _settled_note(got))
                    log.info(settled_line(job.item_id, job.domain, timing))
                    say_item(SETTLED, job.item_id, job.kind, job.domain, timing, began, tries=tries,
                             result=got["result"], **_waits(work_box))
                    return True
                except br.BrowserError as exc:
                    await session.rollback()
                    why = f"the app did not take it: {str(exc)[:120]}"
                    nobody_else = refused and job.kind in (browser_pace.SOURCE, browser_pace.READ)
                    if job.kind == browser_pace.LISTING or nobody_else:
                        # nobody else could take it (no session is handed a page of this board): a try that
                        # found nothing
                        await browser_handback.hand_back(session, owner, job.item_id,
                                                         browser_pace.NOT_FOUND if job.kind == browser_pace.SOURCE
                                                         else browser_pace.UNREADABLE,
                                                         note=why[:browser_pace.NOTE_MAX], now=now, sid=sid)
                        await session.commit()
                        return True
                    if job.kind in (browser_pace.SOURCE, browser_pace.READ) and job.code_only:  # likewise
                        await browser_handback.hand_back(session, owner, job.item_id,
                                                         browser_pace.NOT_FOUND if job.kind == browser_pace.SOURCE
                                                         else browser_pace.UNREADABLE,
                                                         note=why[:browser_pace.NOTE_MAX], now=now, sid=sid)
                        await session.commit()
                        return True
                    from app.jobsearch.browser import takeable  # it reads the leases, which read this module

                    if takeable.code_owns(job) or job.code_only:
                        # no session may take it, so a pass on only sets it up to be offered again at the next page
                        # gap (204 times in a night, found 2026-11-30): it waits an hour, nothing used (PRD 28.5c,
                        # 32.6)
                        at = now or datetime.now(UTC)
                        log.info("browser item %s held an hour by code: its hand-back was refused: %s", job.item_id,
                                 why[:200])
                        await browser_door.code_hold(session, owner, sid, job.item_id, at + timedelta(hours=1), at)
                        await session.commit()
                        say_item(HELD, job.item_id, job.kind, job.domain, timing, began, tries=tries,
                                 reason="its hand-back was refused: " + why[:80], hold_for=3600, **_waits(work_box))
                        return True
            log.info("browser item %s (%s) passed on to a session by code: %s", job.item_id,
                     br.host_of(job.link) or job.domain, why[:200])
            await browser_door.code_pass_on(session, owner, sid, job.item_id, why, now)
            await session.commit()
            say_item(HANDED_BACK, job.item_id, job.kind, job.domain, timing, began, tries=tries, reason=why[:80],
                     **_waits(work_box))
        return True

    try:
        return await busy.retrying(f"the hand-back of browser item {item_id}", settle, tries=BUSY_TRIES,
                                   wait=BUSY_WAIT_SECONDS, pause=_pause)
    except Busy:
        # the database stayed busy for a read that was made: its item goes back untried, never to a session for that
        # (it was read again, at a new pace slot, when it was left leased)
        log.warning("browser item %s: the hand-back found the database busy; it goes back untried", item_id)
        at = now or datetime.now(UTC)
        await _hold(owner, sid, item_id, at + timedelta(seconds=BUSY_HOLD_SECONDS), at)
        say_item(HELD, item_id, kind, domain, timing, began, tries=tries, reason="the database stayed busy",
                 hold_for=round(BUSY_HOLD_SECONDS))
        return True


async def keep_career_site(session: AsyncSession, owner: str, role_id: uuid.UUID | None, address: str) -> None:
    """Add the address Apply led to as the career site of the role's employer, through the path the scout's board answer
    takes (`doors.tools.board_found_reply`): the employer's careers page where it has none (one it has stays: no second
    site is made), and its job system when the address names a board. The night's seeding makes the site and watches it.
    A failure is logged and leaves the hand-back as it is."""
    from app.jobsearch.doors import tools as door_tools  # the door reads this module's neighbours; imported here

    role = await session.get(Opportunity, role_id) if role_id is not None else None
    employer = await session.get(Employer, role.employer_id) if role is not None and role.employer_id else None
    if employer is None:
        return
    try:
        async with session.begin_nested():
            await door_tools.board_found_reply(session, owner, employer.name, address)
    except Exception:
        log.warning("the career site %s could not be kept for employer %s", address, employer.id, exc_info=True)


def _waits_until(job: Job, now: datetime) -> datetime | None:
    """When an item whose job system's own read was stopped is to be taken again: when the stop or rest of its host
    (or its job system) ends, or, where robots.txt refuses its path, when robots.txt is next read (`ROBOTS_CACHE`).
    None when no end is known: it keeps the browser's short retry."""
    if robots_refused.host_of(job.stopped) is not None:
        return now + polite.ROBOTS_CACHE
    return host_stops.stop_ends(job.link, now)


def idle_sleep(due: datetime | None, now: datetime, rng: random.Random | None = None) -> float | None:
    """How long a worker with nothing to take sleeps: until the earliest waiting item is ready, held between
    `WAKE_LEAST` and `WAKE_MOST` seconds, plus up to `WAKE_JITTER` seconds so the workers do not look together. None
    when nothing waits (the caller then sleeps `CODE_IDLE_SECONDS`)."""
    if due is None:
        return None
    wait = min(max((due - now).total_seconds(), WAKE_LEAST), WAKE_MOST)
    return wait + (rng or random).uniform(0.0, WAKE_JITTER)


async def code_loop(owner: str, sid: str | None = None) -> None:
    """One code-first worker, for as long as the app runs (`main.lifespan`)."""
    sid = sid or f"{browser_pace.CODE}-{uuid.uuid4().hex[:8]}"
    groups.nightly()  # its reads of a job system go as a visit does (`groups.pace_wait`); this task's own context
    while True:
        try:
            did = await code_once(owner, sid)
        except asyncio.CancelledError:
            raise
        except Busy:  # the database was busy for a moment: nothing is wrong, the worker rests briefly and goes on
            log.info("the code-first worker %s found the database busy; it tries again shortly", sid)
            await sleep(BUSY_NAP_SECONDS)
            continue
        except Exception:  # a database blip must not end the worker
            log.warning("the code-first worker %s failed a turn", sid, exc_info=True)
            did = False
        if not did:
            await asyncio.sleep(idle_sleep(browser_door.code_due(sid), datetime.now(UTC)) or CODE_IDLE_SECONDS)


async def start(owner: str) -> list[asyncio.Task]:
    """Start the code-first workers: what an earlier start's held goes back, and sessions then wait for code to try
    each item first (`browser_pace.code_running`)."""
    async with db.session_factory()() as session:
        await browser_door.code_release_all(session, owner)
        await session.commit()
    browser_pace.code_running(owner, True)
    return [asyncio.create_task(code_loop(owner)) for _ in range(CODE_WORKERS)]


def stop(owner: str) -> None:
    browser_pace.code_running(owner, False)


# --- the sessions' digest ---------------------------------------------------------------------------------------------


#: The longest a session's `browser.page_digest` runs (seconds): under the door's 300, so the session is answered.
DIGEST_SECONDS = 240.0
#: The whole text of the last digest of each item's page, kept for `hand_back(digest_text=true)`: item id -> (the
#: addresses it answers to, text). Only a text that reads as the whole posting is kept; one entry per item at most.
_digested: dict[str, tuple[tuple[str, ...], str]] = {}
_DIGESTED_MAX = 200


async def digest_text(session: AsyncSession, owner: str, item_id, url=None) -> str:
    """The whole text the session's digest read for the item it holds, for a hand-back that sends it by reference. The
    digest must have been of this item's page (the `link`, or the `url` handed back) and read as whole; the hand-back
    still passes the app's whole-posting check on it."""
    row = await browser_leases._held_item(session, owner, browser_pace._asker())
    if row is None or str(row.id) != squash(item_id):
        raise browser_pace.BrowserWorkError("that is not the item you hold: call browser.next_item")
    kept = _digested.get(str(row.id))
    want = _same(br.web_address(squash(url))) if squash(url) else _same(row.link or "")
    if kept is None or want not in kept[0]:
        raise browser_pace.BrowserWorkError(
            "no whole text from browser.page_digest for that page: send text, copied exactly "
            "(or call browser.page_digest on it first)")
    return kept[1]


#: The most one call is held silent (seconds): the door's client aborts a tool call that says nothing for 300.
HOLD_MAX = 240.0
#: The most a digest call is silent in all, its pace wait and its page load together (seconds).
CLIENT_SILENCE = 290.0
async def page_digest(session: AsyncSession, owner: str, url, now: datetime | None = None,
                      owed_until: datetime | None = None) -> dict:
    """The door's `browser.page_digest`: the page at `url` loaded in the app's browser, under the domain's pace (the
    session need not call the heartbeat for it), and only its job-relevant content returned (`digest`). Only for a
    session that holds an item, and only a public web address. A pace wait past `HOLD_MAX` is answered early, with
    `owed_until` (when the page may load) in the reply for the door to keep; the door passes it back on the next call,
    which then reserves no second turn."""
    now = now or datetime.now(UTC)
    row, _ = await browser_leases.touch(session, owner, now)
    if row is None:
        raise browser_pace.BrowserWorkError("browser.page_digest goes with an item you hold: call browser.next_item")
    address = br.web_address(squash(url))
    if not polite.public_url(address):
        raise browser_pace.BrowserWorkError("that is not a public web address")
    if registry.own_browser(address):
        raise browser_pace.BrowserWorkError(
            "that site is not for this browser: its pages are never opened here. Hand the item back as it stands")
    domain = br.domain(address) or row.domain
    # a stopped or resting site is not read (the stop is read from the data only); asked with the address, so a stop
    # kept for one employer's board on a shared host is seen too
    if why := await host_stops.refresh(session, owner, address, now):
        raise browser_pace.BrowserWorkError(
            f"that site is stopped or resting now ({why}): its pages are not read. Hand the item back as it stands")
    if owed_until is not None:  # an earlier call answered before the site's pace was over: nothing reserved twice
        wait = max((owed_until - datetime.now(UTC)).total_seconds(), 0.0)
    else:
        wait = await browser_door.page_turn(session, owner, domain, now)
    # The pace wait and the page load are network time: the call commits first, so its connection goes back to the
    # pool (sessions digesting at once held more than the pool has, and the night's read starved).
    await session.commit()
    if wait > HOLD_MAX:  # too long to hold silent (the client gives up at 300 seconds): answer, owing the rest
        await sleep(HOLD_MAX)
        left = int((wait - HOLD_MAX) * 1000)
        return {"ok": True, "holding": True, "waited_ms": int(HOLD_MAX * 1000), "wait_ms": left,
                "owed_until": datetime.now(UTC) + timedelta(seconds=wait - HOLD_MAX),
                "next": f"The site's pace is not over: {left} ms still to wait. Call browser.page_digest again "
                        "with the same url (it holds the rest for you, and nothing is reserved twice)."}
    if wait:
        await sleep(wait)
    # the wait above and the load below are one silent call: together they stay under the client's 300 seconds
    box = max(min(DIGEST_SECONDS, CLIENT_SILENCE - wait), 1.0)
    try:
        from app.jobsearch.browser import camoufox, session_tools  # here: both import this module

        # the session's own open page on the host would hold the tab this read waits for; another session's, unused
        # for a while, is let go; a tab still held after `HOST_WAIT_SECONDS` is a refusal, never a wait past the
        # door's 300 seconds, and the whole read has its own limit
        await session_tools.free_host(browser_pace._asker(), br.host_of(address))
        waiting = camoufox.host_wait.set(camoufox.HOST_WAIT_SECONDS)
        try:
            async with asyncio.timeout(box):
                page = await open_page(address)
        except TimeoutError:
            raise SiteTimeout(f"the site's page took too long ({box:g} seconds)") from None
        finally:
            camoufox.host_wait.reset(waiting)
        browser_handback.note_tab_opened(str(row.id))
    except BrowserUnavailable as exc:
        if isinstance(exc, PageUnloadable):
            # the page could not be loaded at all: a session's note is its own words, so the fact is kept here, and a
            # failure it hands back for this item counts like a site that is down (`hand_back`)
            browser_handback.note_page_unloaded(str(row.id))
        if re.search(r"createTarget|could not be opened|not connected", str(exc)):
            # no tab: a not_found or unreadable that follows uses no try (`hand_back`)
            browser_handback.note_tab_failed(str(row.id))
        raise browser_pace.BrowserWorkError(
            (f"{exc}" if isinstance(exc, SiteTimeout) else f"the app's browser could not load it ({str(exc)[:80]})")
            + ": open the page in your tab "
            "and read it with take_snapshot") from exc
    if refusal := _refusal(page, address):  # a page the site limited or refused is no page to digest: said as such
        _digested.pop(str(row.id), None)
        return {"ok": False, "result": browser_pace.BLOCKED, "status": page.status,
                "reason": refusal["note"],
                "how_to_fix": "do not load that page again: hand the item back as blocked with this note"}
    hosts = await employer_posting.job_board_hosts(session, owner)
    out = digest(page.html, page.url or address, hosts)
    if out["text_whole"]:
        if len(_digested) >= _DIGESTED_MAX:
            _digested.pop(next(iter(_digested)))
        _digested[str(row.id)] = ((_same(address), _same(page.url or address)), out["text"])
    else:
        _digested.pop(str(row.id), None)
    return {"ok": True, **out, "status": page.status,
            "next": "Use what this gives; open the page in your tab and take a snapshot only when it lacks what the "
                    "item needs (text_whole false, no apply_url where one should be, or a state you must look at)."}
