"""Page recipes (the owner, 2026-10-22): a site that draws its listings in the browser and has no data request a recipe
can repeat is read by steps and selectors recorded once, then run every night by code in a tab of the page browser
(Camoufox), with no Claude session (`sites/skills.PageRecipe`).

**Running** (`run`). The recipe's start page is loaded and, for each of the owner's target
terms (`profile.search_phrases`), the term is typed in the recipe's search box, the search is run, and the result
pages are walked by the recipe's next control, the posting anchors read from each. With no search box the page is
read as
it loads. About a request a second (`ACTION_GAP`), the page browser's own identity, a refusal (401, 403,
429) or a bot check is a stop (`SkillError` with the status; `recipes.blocked` cools the site); a cookie banner is
neither: it is accepted and the page read on (`Tab.go`). Nothing is clicked here but the recipe's own search and next
controls and a cookie banner's control that accepts cookies (a listing's Apply is `apply_click`'s, PRD 32.3a; a role
card's dismiss X, PRD 48.15, is the followed board's own reader's), nothing typed but the term, and a link is kept
only when it is a public address on the start page's own careers host (`on_careers_host`: the rest of the employer's
site is not it) and no sign-in, account, application or consent. A listing found by searching terms is a partial
view of the board, so it is marked truncated and closes nothing. The night's time limit bounds it (docs/PRD.md 28.17):
the run is given the shorter of its own time and what is left of the night (`polite.READ_BY`), and a site whose turn
at the one browser does not come before the night's time is out is not begun (`NotBegun`: left for the next read, like a
board not begun).

**Reading a posting** (`read_posting`). The posting's page is opened in the page browser and
the
recipe's text element read, the page's HTML kept as the raw copy. Used by the browser's read items on the recipe's site
(`browser_code.read_by_code`): the posting is read by code, never by a session.

**Recording** (`record`, from `recipe_record.record_by_code`). In the page browser, the same finders a visitor's
steps
use (`recipe_interact`: the search box, the next page control) are marked on the live page and each one's selector is
worked out; the posting links are the group an attribute selector on one path word matches whose addresses look most
like single postings (`link_groups`: an id leaf, a posting word; not a team's, a category's or one place's page), a few
of them opened to see they are postings and not pages that list jobs (`_sample`); the posting's text element is the
opened posting's description. The recipe made is run once for real (`verify`); it is kept, live, only when it reads
postings. A recording re-made after two failed nights is the same code. Nothing here is a model's, and nothing a page
says is run: the scripts below read the page and click the recipe's controls. Services flush; the caller commits."""

import asyncio
import collections
import contextlib
import hashlib
import json
import logging
import random
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.jobsearch.adapters import TIME_RAN_OUT, Listing, _posting, stopped_at
from app.jobsearch.browser import camoufox, use
from app.jobsearch.browser import code as bc
from app.jobsearch.browser.recipes import interact as recipe_interact
from app.jobsearch.browser.recipes import record as recipe_record
from app.jobsearch.browser.recipes import tab_backend
from app.jobsearch.fetch import bot_checks, groups, host_stops, natural, polite, soft_limits, time_box
from app.jobsearch.fetch.polite import Fetcher, Refused, public_url
from app.jobsearch.profile import store as profile_store
from app.jobsearch.profile.schema import SITE_READ_PAGES
from app.sites import added, refusals, search_fill, skills, where
from app.sites.models import Site, SiteRecipe, SiteRecording

log = logging.getLogger(__name__)

#: A request a second: the pause between two actions on a site's page. The time a page is given to answer one. How long
#: a page is looked at for the element a step needs before the step is called changed.
ACTION_GAP = 1.0
#: Why a read stopped at the site's own share of the night's time while the night itself had time left: not a cut by
#: the night's end (`postings.mark_end`).
SHARE_RAN_OUT = "the site's share of the read's time ran out"
_look_rng = random.Random()  # draws each results page's look (`natural.RESULTS_LOOK_SECONDS`); a test swaps it
SETTLE_SECONDS = 3.0
FIND_SECONDS = 12.0
#: The most result pages one term may walk (a guard against a next control that never ends; a page that repeats ends it
#: sooner) is the owner's, Where to look (`Settings.site_read_pages`): the run then stops, truncated, and says so. A
#: run has no time of its own: it gets its share of the night left (`seconds`, `Night.seconds_for`).
#: A recipe is kept only if the real run it is tested with reads at least this many postings.
VERIFY_ROWS = skills.VERIFY_ROWS
#: The least characters a posting's text must have to be a whole description rather than a stub.
TEXT_MIN = 200
#: What a document answered with that is a bot check and not a page (a WAF challenge answers 202 with no body).
CHALLENGE_STATUSES = (202,)
#: One browser, one tab at a time: the runs and the readings take turns.
_one_tab = asyncio.Lock()


class NotBegun(Exception):
    """The night's time ran out before this run's turn at the page browser came: nothing was read, and the site
    waits for the next read (`run`)."""


#: The most seconds a run that lent its turn waits to take it back (2.54.4). Past it the run ends early (its
#: rows so far are stored once, the rest kept as a read cut by its time keeps them), so a run with a tab open is never
#: stuck behind another's long read. A property of the program.
TURN_RETAKE_SECONDS = 600.0


class _Turn:
    """The run's hold on `_one_tab`. `give` lends it between two tabs of a visit, so a read of one posting that is
    waiting for it (`read_posting`, the browser's READ items) has its turn while the visit goes on; `nap` lends it
    through a natural-pace sleep between two pages (2.54.4). Both take it back within `TURN_RETAKE_SECONDS`; when it
    does not come back, `lapsed` is set and the caller ends its run."""

    def __init__(self) -> None:
        self.held = True
        self.lapsed = False

    async def give(self, bound: float | None = None) -> bool:
        """Lend the turn for an instant. False when it did not come back in `bound` seconds (default
        `TURN_RETAKE_SECONDS`): the turn is then no longer held and the run must end."""
        return await self._lent(asyncio.sleep(0), bound)

    async def nap(self, seconds: float, bound: float | None = None) -> bool:
        """Lend the turn through a pace sleep of `seconds`; False as `give`."""
        return await self._lent(bc.sleep(seconds), bound)

    async def _lent(self, during: Awaitable[Any], bound: float | None) -> bool:
        if not self.held:  # the lock is another read's now (2.58.1): nothing is released, nothing is taken
            close = getattr(during, "close", None)
            if close is not None:
                close()  # the coroutine that was to run while lent is never awaited
            return False
        self.held = False
        _one_tab.release()
        try:
            await during
        finally:
            try:
                await asyncio.wait_for(_one_tab.acquire(), TURN_RETAKE_SECONDS if bound is None else bound)
            except TimeoutError:
                self.lapsed = True
            else:
                self.held = True
        return not self.lapsed


@asynccontextmanager
async def one_tab_for(url: str) -> AsyncIterator[None]:
    """`_one_tab` for one page read of a code worker, with the guards `_load_page` has: the connection and memory looks
    first (no wait for a tab that would be held), the wait for the lock outside the item's work box (`time_box.waiting`,
    so a long wait never expires the box and sends a read for a page code never loaded to a session), and the job
    system's one-site-at-a-time page lease while the tab is open. A lease that does not come raises `LeaseHeld`."""
    await bc.page_guards()
    async with time_box.waiting("the page browser's one tab", "lease"):
        await _one_tab.acquire()
    try:
        async with contextlib.AsyncExitStack() as stack:
            try:
                await stack.enter_async_context(groups.page_turn_lease(urlsplit(url).hostname))
            except groups.TurnTimeUp as late:
                raise bc.LeaseHeld(f"the page could not be loaded now: {late}") from None
            yield
    finally:
        _one_tab.release()


@asynccontextmanager
async def _turn_at_the_browser(fetch: Fetcher) -> AsyncIterator[_Turn]:
    """The page browser's one tab at a time (`_one_tab`), waited for no longer than the night's time: past
    `fetch.deadline` a run that has not had its turn is `NotBegun`. A fetcher with no deadline waits for as long as
    the runs before it take."""
    left = None if fetch.deadline is None else max(fetch.deadline - time.monotonic(), 0.0)
    try:
        await asyncio.wait_for(_one_tab.acquire(), left)
    except TimeoutError:
        raise NotBegun("the night's time ran out before this site's turn at the browser") from None
    turn = _Turn()
    try:
        yield turn
    finally:
        if turn.held:
            _one_tab.release()


# --- the scripts ----------------------------------------------------------------------------------------------
# Each starts with a marker comment and the call's arguments as one line of JSON, so a script says what it is and
# what it
# was given, and the code that runs it never builds one from a page's words.


def _script(name: str, args: list, body: str) -> str:
    return f"/*rb:{name}*/ //{json.dumps(args)}\n(() => {{ const A = {json.dumps(args)}; {body} }})()"


_SEEN = ("const seen = (el) => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el); "
         "if (s.visibility === 'hidden' || s.display === 'none') return false; "
         "return (r.width > 0 && r.height > 0) || (el.innerText || '').trim().length > 0; }; ")


def has(selector: str) -> str:
    """Whether an element is on the page, shown and not disabled."""
    return _script("has", [selector], _SEEN + "let el = null; try { el = document.querySelector(A[0]); } catch (e) {} "
                   "return JSON.stringify(!!el && seen(el) && !el.disabled && "
                   "el.getAttribute('aria-disabled') !== 'true');")


#: What the place box is held to when the run types in it (the finders' own vetting, `recipe_interact`): a plain text
#: box, none of the words an account, a sign-in, an application or a consent is made of in what it says of itself or in
#: its form's address, no password field in its form or on the page's form, and no list of suggestions offered.
_PLAIN_BOX = ("const said = [el.getAttribute('aria-label'), el.getAttribute('title'), el.getAttribute('name'), "
              "el.getAttribute('placeholder'), el.id].filter(Boolean).join(' '); "
              "const type = (el.getAttribute('type') || 'text').toLowerCase(); "
              "const form = el.closest('form'); "
              "if (!['text', 'search'].includes(type) || el.disabled || el.readOnly || "
              "new RegExp(A[2], 'i').test(said) || (form && (form.querySelector('input[type=password]') || "
              "new RegExp(A[2], 'i').test((form.getAttribute('action') || '') + ' ' + (form.id || '')))) || "
              "(!A[3] && (el.getAttribute('list') || el.getAttribute('aria-autocomplete') || "
              "el.getAttribute('aria-haspopup') || el.closest('[role=combobox]') || "
              "['combobox', 'searchbox'].includes((el.getAttribute('role') || '').toLowerCase())))) "
              "return JSON.stringify({typed: false}); ")


def password_shown() -> str:
    """Whether the page shows a password field: a sign-in page, where nothing is typed (the recording's own guard,
    kept at replay; R-BRW-01)."""
    return _script("password", [], _SEEN + "return JSON.stringify({password: "
                   "[...document.querySelectorAll('input[type=password]')].some(seen)});")


async def shows_password(t: "Tab") -> bool:
    """Whether the page the tab is on shows a password field."""
    got = await t.value(password_shown())
    return isinstance(got, dict) and got.get("password") is True


def type_in(selector: str, word: str, vetted: bool = False, suggest: bool = False) -> str:
    """Type one word in a box, the way a visitor does (the page hears an input and a change). With `vetted` (the place
    box) the box is first held to what the recording held it to (`_PLAIN_BOX`): one that is not a text box of a search
    form is not typed in, and one that shows a list of suggestions only with `suggest` (the recipe picks from it)."""
    return _script("type", [selector, word, recipe_interact.NEVER if vetted else None, suggest],
                   "const el = document.querySelector(A[0]); "
                   "if (!el || el.tagName !== 'INPUT') return JSON.stringify({typed: false}); "
                   f"if (A[2]) {{ {_PLAIN_BOX} }} " "el.focus(); "
                   "Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, A[1]); "
                   "for (const t of ['input', 'change']) el.dispatchEvent(new Event(t, {bubbles: true})); "
                   "return JSON.stringify({typed: true});")


def mark_box(selector: str) -> str:
    """Marks the place box (`recipe_interact.MARK`) so that the list of suggestions under it can be read."""
    return _script("mark", [selector],
                   f"document.querySelectorAll('[{recipe_interact.MARK}]').forEach((e) => "
                   f"e.removeAttribute('{recipe_interact.MARK}')); "
                   "const el = document.querySelector(A[0]); if (!el) return JSON.stringify({marked: false}); "
                   f"el.setAttribute('{recipe_interact.MARK}', '1'); return JSON.stringify({{marked: true}});")


def click(selector: str, box: str | None = None) -> str:
    """Click a control. With `box` (the search box) and no control, run the box's own search: the button near it, its
    form's submit, or Enter."""
    return _script("click", [selector, box],
                   "const el = document.querySelector(A[0]); if (!el) return JSON.stringify({clicked: false}); "
                   "if (el.tagName === 'A') el.target = '_self'; "
                   "if (A[1] && el.tagName === 'INPUT') { el.focus(); const form = el.form; "
                   "const scope = form || el.closest('div, section, header'); "
                   "const near = scope && [...scope.querySelectorAll('button, input[type=submit], [role=button]')]"
                   ".find((b) => /search|find|go|submit/i.test((b.innerText || '') + ' ' + "
                   "(b.getAttribute('aria-label') || '') + ' ' + (b.value || ''))); "
                   "if (near) near.click(); else if (form && form.requestSubmit) form.requestSubmit(); "
                   "else { for (const t of ['keydown', 'keyup']) el.dispatchEvent(new KeyboardEvent(t, "
                   "{key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true})); } } else el.click(); "
                   "return JSON.stringify({clicked: true});")


def rows_of(links: str, row: str | None, location: str | None, company: str | None = None,
            job_id: str | None = None, apply: str | None = None) -> str:
    """The posting anchors on the page: address, words and, inside the row, the place, the employer's name, the
    board's own id for the posting (the row itself when the selector names it) and the address of the role's own apply
    or employer link (read from the element's attribute here; pressing Apply to see where it leads is
    `apply_click`'s, a separate step)."""
    asked = [apply, list(skills.APPLY_ATTRS)] if apply else []  # the script reads A[5] and A[6] only when apply is set
    return _script("rows", [links, row, location, company, job_id, *asked],
                   "const out = []; for (const a of document.querySelectorAll(A[0])) { "
                   "if (!a.href || !/^https?:/i.test(a.href)) continue; "
                   "let title = ((a.innerText || a.getAttribute('aria-label') || a.title || '') + '').trim(); "
                   "title = title.split('\\n').map((t) => t.trim()).filter(Boolean)[0] || ''; "
                   "let place = null; if (A[1] && A[2]) { const r = a.closest(A[1]); "
                   "const p = r && r.querySelector(A[2]); place = p ? (p.innerText || '').trim() : null; } "
                   "let who = null; if (A[1] && A[3]) { const r = a.closest(A[1]); "
                   "const c = r && r.querySelector(A[3]); who = c ? (c.innerText || '').trim() : null; } "
                   "let ident = null; if (A[1] && A[4]) { const r = a.closest(A[1]); "
                   "const n = r && (r.querySelector(A[4]) || (r.matches(A[4]) ? r : null)); "
                   "ident = n ? (n.getAttribute('data-job-id') || n.getAttribute('data-id') || "
                   "n.getAttribute('data-jobid') || n.id || (n.innerText || '').trim()) : null; } "
                   "let apply = null; if (A[1] && A[5]) { const r = a.closest(A[1]); "
                   "const n = r && (r.querySelector(A[5]) || (r.matches(A[5]) ? r : null)); "
                   "if (n) { for (const k of A[6]) { const v = n.getAttribute(k); "
                   "if (v) { try { apply = new URL(v, document.baseURI).href; } catch (e) { apply = null; } "
                   "break; } } } } "
                   "out.push({href: a.href, title: title.slice(0, 300), apply: apply, "
                   "location: place ? place.slice(0, 200) : null, "
                   "company: who ? who.slice(0, 200) : null, job_id: ident ? String(ident).slice(0, 100) : null}); "
                   "if (out.length >= 2000) break; } return JSON.stringify(out);")


def page_look() -> str:
    """Where the tab is, what it is called and its first 200 characters of text (a page that drew nothing has none)."""
    return _script("look", [], "return JSON.stringify({url: location.href, title: document.title || '', "
                   "text: ((document.body && document.body.innerText) || '').trim().slice(0, 200)});")


def text_of(selector: str) -> str:
    return _script("text", [selector], "const el = document.querySelector(A[0]); "
                   "return JSON.stringify({text: el ? (el.innerText || '').trim() : ''});")


_HTML = ("/*rb:html*/ //[]\nJSON.stringify({url: location.href, "
         f"html: document.documentElement.outerHTML.slice(0, {bc.PAGE_MAX_CHARS})}})")


# --- driving one tab --------------------------------------------------------------------------------------------------


class Tab:
    """One tab of the page browser, with what the page asked for noted so a refusal is seen."""

    def __init__(self, backend: tab_backend.TabBackend) -> None:
        #: The browser tab under this one (`tab_backend.CamoufoxBackend`); `tools` and `sid` are what the recipe code
        #: speaks to it.
        self.backend = backend
        self.tools, self.sid = self.backend.tools, self.backend.sid
        self._reported: set[str] = set()
        #: The address that refused or showed a bot check in the last look (after redirects), None when none did.
        self.refused_at: str | None = None
        #: The statuses of a page that are a refusal (`sites/refusals.py`): the run's table widens them.
        self.statuses: tuple[int, ...] = recipe_interact.BLOCKED_STATUSES

    async def value(self, expression: str) -> Any:
        got = await self.tools.call("Runtime.evaluate", {"expression": expression, "returnByValue": True}, self.sid)
        value = (got.get("result") or {}).get("value")
        if isinstance(value, str):
            try:
                return json.loads(value)
            except ValueError:
                return value
        return value

    def stop(self, host: str) -> int | None:
        """The status of a refusal among the requests made since the last look (`recipe_interact.refused`)."""
        fresh = [r for r in self.backend.requests() if r["request_id"] not in self._reported]
        self._reported.update(r["request_id"] for r in fresh if r["status"] is not None)
        got = recipe_interact.refusal(fresh, host, self.statuses)
        self.refused_at = (got[1] or None) if got else None
        return got[0] if got else None

    async def settle(self, seconds: float | None = None) -> None:
        await self.backend.settle(SETTLE_SECONDS if seconds is None else seconds)

    async def go(self, url: str) -> int | None:
        """Load a page and let it draw; the status of a refusal or of a bot check, or None. A cookie banner the page
        shows is no stop: its control that accepts cookies is clicked (`recipe_interact.accept_consent`), and the page
        is read on."""
        await self.backend.load(url)
        return await self._looked_at(url)

    async def look(self, url: str) -> int | None:
        """`go` for a tab a control-click opened in the background (`tab_backend.CamoufoxBackend.arrive`): the load is
        waited for, not started; the same look at what the page answered."""
        await self.backend.arrive()
        return await self._looked_at(url)

    async def _looked_at(self, url: str) -> int | None:
        await self.settle()
        if await self.backend.answer_consent():
            await self.settle()
        if (status := self.stop(urlsplit(url).hostname or "")) is not None:
            return status
        if (status := self.challenged()) is not None:  # a bot check answered in place of the page: it is counted
            await bot_checks.record(urlsplit(self.refused_at or url).hostname, bot_checks.RECIPE)
        return status

    def challenged(self) -> int | None:
        """The status of a page the site answered with a bot check instead of its page (HTTP 202 for a document, as an
        AWS WAF challenge does): a stop like a refusal, never worked around (the owner: nothing solves a bot check)."""
        for r in self.backend.requests():
            if r.get("kind") == "Document" and r.get("status") in CHALLENGE_STATUSES:
                self.refused_at = r.get("url") or None
                return int(r["status"])
        return None

    async def wait_for(self, selector: str) -> bool:
        loop = asyncio.get_running_loop()
        until = loop.time() + FIND_SECONDS
        while True:
            if await self.value(has(selector)) is True:
                return True
            if loop.time() >= until:
                return False
            await bc.sleep(1.0)


@asynccontextmanager
async def tab(url: str | None = None) -> AsyncIterator[Tab]:
    """A fresh tab of the page browser, closed when done (`url` names the host the tab is for). Raises
    `browser_code.BrowserUnavailable`."""
    async with _camoufox_tab((urlsplit(url).hostname if url else "") or url or "") as t:
        yield t


@asynccontextmanager
async def _camoufox_tab(host: str = "") -> AsyncIterator[Tab]:
    """A tab of the one shared page browser (`camoufox.shared()`), never a launch of its own: a read does not wait
    behind the shared browser or fail because it holds the profile."""
    # The wait for the browser's restart is bounded: a read holds `_one_tab` while it waits, and a visit that lent its
    # turn is waiting to take it back with a tab still open, so an unbounded wait here is a deadlock (2026-12-02).
    waited = camoufox.drain_wait.set(camoufox.DRAIN_WAIT_SECONDS)
    try:
        with use.by("board_visit"):  # the page browser's use is counted as the board read's (`browser/use.py`)
            async with camoufox.shared().tab(host) as (driver, page):
                camoufox.drain_wait.reset(waited)
                waited = None
                backend = tab_backend.CamoufoxBackend(driver, page)
                try:
                    yield Tab(backend)
                finally:
                    backend.close()
    finally:
        if waited is not None:
            camoufox.drain_wait.reset(waited)


# --- running a recipe -------------------------------------------------------------------------------------------------


#: What a posting link's address may never hold as a whole path part, and what its words may never be on their own: a
#: sign-in, an account, an application, a consent (a job titled "Account Manager" is a posting, not an account page).
NEVER_SEGMENTS = {"login", "signin", "sign-in", "logout", "register", "signup", "sign-up", "account", "accounts",
                  "apply", "application", "applications", "password", "cookie", "cookies", "consent", "privacy",
                  "terms", "subscribe", "newsletter", "alert", "alerts", "captcha"}
NEVER_TITLE = (r"(sign[\s-]*in|log[\s-]*in|sign[\s-]*up|register|apply( now)?|create (an )?account|my account|"
               r"privacy( policy)?|terms( of (use|service))?|cookies?( settings)?|subscribe|job alerts?)")


def careers_host(url: str) -> str:
    """The host a recipe's start page is on, without a leading `www.` (that is the employer's whole site, so its
    subdomains are in it)."""
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def on_careers_host(href: str, base: str) -> bool:
    """Whether a link stays on the careers host of the start page `base`: that host or one under it (a careers site's
    `apply.` host). A link to the rest of the employer's site leaves it."""
    host, home = (urlsplit(href).hostname or "").lower(), careers_host(base)
    return bool(home) and (host == home or host.endswith("." + home))


def ext_id_of(href: str) -> str:
    """A posting's id from its address: the path, with the query that names it (tracking words left out)."""
    parts = urlsplit(href)
    tracking = re.compile(r"(utm_|ref$|source$|src$|gh_src$|lang$)", re.I)
    keep = [(k, v) for k, v in parse_qsl(parts.query) if not tracking.match(k)]
    out = parts.path + (f"?{urlencode(keep)}" if keep else "")
    return out if 0 < len(out) <= 200 else hashlib.sha1(href.encode()).hexdigest()[:20]


#: The posting shape.
#: A single posting's address names one: a path part that is a posting word (`/job/`, `/job_details/`), or an id
#: (a GUID, a number of four digits or more, a long code with digits) in its path or query while no part names a hub
#: (a team, a category, a place: a page that lists jobs). Migration 0120 holds a frozen copy of this rule.
POSTING_WORDS = frozenset({"job", "job_details", "job-details", "jobdetails", "jobdetail", "job-detail", "position",
                           "requisition", "req", "posting", "opening", "vacancy"})
#: Plurals that name a list of postings unless ids follow them (`/jobs/` is a search, `/jobs/12345` a posting).
POSTING_PLURALS = frozenset({"jobs", "positions", "requisitions", "reqs", "postings", "openings", "vacancies"})
HUB_WORDS = frozenset({"team", "teams", "job-family", "job-families", "jobfamily", "jobfamilies", "family",
                       "families", "category", "categories", "department", "departments", "location", "locations",
                       "area", "areas", "function", "functions", "search", "results", "benefits", "culture", "life",
                       "students", "events", "blog", "news", "about", "stories", "story", "landing_pages",
                       "how-we-hire", "hiring-process"})
_GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def _parts(href: str) -> list[str]:
    return [p for p in urlsplit(href).path.split("/") if p]


def is_id(part: str) -> bool:
    """Whether a path part or query value is an id: a GUID, four digits in a row, or a long code with three digits."""
    return bool(_GUID.search(part) or re.search(r"\d{4,}", part)
                or (len(part) >= 10 and re.fullmatch(r"[0-9A-Za-z]+", part) and sum(c.isdigit() for c in part) >= 3))


#: A query key that names a posting's id (`?jobId=`, `?gh_jid=`, `?id=`, `?req=`); another key's number is a filter's
#: (a category's search, `?listFilterMode=true&11760[0]=27877240`), not a posting's.
_ID_KEY = re.compile(r"(^|_)(id|jid|job|jobid|job_id|req|reqid|requisition|requisitionid|posting|postingid|pid)$", re.I)


def _query_id(href: str) -> bool:
    return any(_ID_KEY.search(k) and is_id(v) for k, v in parse_qsl(urlsplit(href).query))


def has_id(href: str) -> bool:
    return any(is_id(p) for p in _parts(href)) or _query_id(href)


def posting_shaped(href: str) -> bool:
    """Whether an address looks like one posting's page (a `POSTING_WORDS` part, a posting's id in its query, or an id
    in its path with no `HUB_WORDS` part), not a page that lists jobs or describes the employer."""
    words = {p.lower() for p in _parts(href)}
    if words & POSTING_WORDS or _query_id(href):
        return True
    return any(is_id(p) for p in _parts(href)) and not words & HUB_WORDS


def _kept(row: dict, base: str) -> dict | None:
    """A row of the page as a posting row, or None when it is no posting of this site: off its careers host, a sign-in
    or an application, or an address that is not posting-shaped (`posting_shaped`), at recording and at every read."""
    href = str(row.get("href") or "").split("#", 1)[0]
    title = " ".join(str(row.get("title") or "").split())
    if not title or not public_url(href) or not on_careers_host(href, base) or not posting_shaped(href):
        return None
    segments = {p.lower() for p in re.split(r"[/_.]+", urlsplit(href).path) if p}
    if segments & NEVER_SEGMENTS or re.fullmatch(NEVER_TITLE, title, re.I):
        return None
    place = " ".join(str(row.get("location") or "").split()) or None
    company = " ".join(str(row.get("company") or "").split())[:200] or None
    ident = " ".join(str(row.get("job_id") or "").split())
    kept = {"href": href, "title": title, "location": place, "company": company,
            "job_id": ident if re.fullmatch(r"[\w.:/@-]{1,100}", ident) else None}
    if employer := skills.employer_address(row.get("apply"), base):  # where the card says the role's own page is
        kept["apply"] = employer
    return kept


async def _refused(guard: refusals.Guard | None, host: str, status: int, final: str | None = None) -> Exception:
    """The error for a page that answered a refusal's status in the middle of a search: a stop the table names stops the
    host until the owner's next off hours (`refusals.Guard.halt`); any other is a refusal that rests the site."""
    if guard is not None and guard.table.statuses.get(status) == refusals.STOP:
        return await guard.halt(status, f"{urlsplit(final).hostname if final else host} answered {status}",
                                final=final)
    return skills.SkillError(f"{host} answered {status}", status)


class NoEntry(Exception):
    """The site's own list of suggestions has no entry that is the place: that place is not searched."""

    def __init__(self, place: str) -> None:
        super().__init__(place)
        self.place = place


def _refusal(exc: Exception) -> bool:
    """Whether a run ended by `exc` met the site's refusal or rest (not a page of another shape): a `Refused` (or the
    `Rested` under it), or the run's own error carrying a status."""
    return isinstance(exc, Refused) or getattr(exc, "refused", False) or getattr(exc, "status", None) is not None


async def _soft_sign(soft: soft_limits.Signs, kind: str, host: str) -> None:
    """A soft-limit sign of the run (a blank posting tab, a search that listed nothing: `soft_limits`): two in a row
    rest the host the way a refusal rests it, never for good, and end the read (`polite.Rested`)."""
    if soft.sign(kind):
        reason = soft.reason()
        await host_stops.record_fetch_rest(host, reason)
        raise polite.Rested(reason)


async def pick_suggestion(t: Tab, selector: str, place: str) -> None:
    """The place was typed in the box: wait for the site's own list of suggestions and pick the entry that is the place
    (exactly, else starting with it), and nothing else. Raises `NoEntry` when the list shows none such."""
    options: list[str] = []
    for i in range(recipe_interact.SUGGEST_POLLS):
        if i:
            await bc.sleep(1.0)
        if (await t.value(mark_box(selector))) != {"marked": True}:
            break
        if options := await recipe_interact.suggestions(t.tools, t.sid):
            break
    index = search_fill.pick_suggestion(options, place)
    if index is None or not await recipe_interact.pick_option(t.tools, t.sid, index):
        raise NoEntry(place)


async def _terms_run(t: Tab, recipe: skills.PageRecipe, word: str | None, found: dict[str, dict], loop,
                     until: float, enough: int | None = None, place: str | None = None,
                     guard: refusals.Guard | None = None, first_page: bool = False,
                     most_pages: int = SITE_READ_PAGES,
                     visit: Callable[[Tab, list[dict]], Awaitable[None]] | None = None,
                     nap: Callable[[float], Awaitable[bool]] | None = None,
                     lapsed: Callable[[], bool] | None = None,
                     time_note: str = TIME_RAN_OUT) -> tuple[str | None, int, int]:
    """Search one term (or read the page as it loads) and walk its pages. With `place` and a recipe that has a place
    box, the place is typed in it after the title and the one search is run. Returns why it stopped early (or None) and
    how many pages were read, and how many rows the search listed (known ones too). With `visit`, the postings a page
    newly lists are handed to it before the next page is
    asked for (the one-visit read: the survivors of the page's titles are opened in tabs of their own, `visit.py`),
    while the listing page stays where it is. With `enough`, it stops as soon as that many postings are found (a test of
    a recipe needs no more). Raises SkillError on a refusal or a changed shape."""
    host = urlsplit(recipe.url).hostname or ""
    if recipe.search:
        if not await t.wait_for(recipe.search):
            raise skills.SkillError("the search box the recipe types in is not on the page any more")
        if word is not None:
            if await shows_password(t):  # the page turned into a sign-in page since the recording: nothing is typed
                raise skills.SkillError("the page shows a password field: a sign-in page, nothing is typed")
            if (await t.value(type_in(recipe.search, word))) != {"typed": True}:
                raise skills.SkillError("the search box could not be typed in")
        if recipe.place and place is not None:
            if not await t.wait_for(recipe.place):
                raise skills.SkillError("the place box the recipe types in is not on the page any more")
            if (await t.value(type_in(recipe.place, place, vetted=True, suggest=recipe.place_pick))) != {"typed": True}:
                raise skills.SkillError("the place box could not be typed in")
            if recipe.place_pick:
                await pick_suggestion(t, recipe.place, place)
        await bc.sleep(ACTION_GAP)
        t.stop(host)
        if recipe.submit:
            clicked = await t.value(click(recipe.submit))
        else:
            clicked = await t.value(click(recipe.search, recipe.search))
        if not (isinstance(clicked, dict) and clicked.get("clicked")):
            raise skills.SkillError("the search could not be run")
        await t.settle()
        if (status := t.stop(host)) is not None:
            raise await _refused(guard, host, status, t.refused_at)
    pages = 0
    mine: set[str] = set()  # what this search's own pages listed: a page repeats when it adds nothing to these
    while True:
        pages += 1
        loaded_at = loop.time()  # the page has loaded: its look runs from here, the visit's tabs included
        got = await t.value(rows_of(recipe.links, recipe.row, recipe.location, recipe.company, recipe.job_id,
                                       recipe.apply))
        grown_here = 0
        listed = 0
        fresh: list[dict] = []
        for raw in got if isinstance(got, list) else []:
            row = _kept(raw, recipe.url)
            if row is None:
                continue
            listed += 1
            key = f"id:{row['job_id']}" if row.get("job_id") else row["href"]
            grown_here += key not in mine
            mine.add(key)
            if key not in found:
                fresh.append(row)
            found.setdefault(key, row)
        if visit is not None and fresh:
            await visit(t, fresh)
            if lapsed is not None and lapsed():  # the turn did not come back: no further page is loaded (2.58.1)
                return stopped_at(len(found), "the browser's turn did not come back in time"), pages, len(mine)
        if enough is not None and len(found) >= enough:
            return None, pages, len(mine)
        if first_page:
            return stopped_at(len(found), "only the first page was asked for"), pages, len(mine)
        if not recipe.next or not await t.value(has(recipe.next)):
            return None, pages, len(mine)
        if listed and not grown_here:  # judged against this search's own pages, not an earlier search's (2.58.1)
            return stopped_at(len(found), "a page repeated one already read"), pages, len(mine)
        if loop.time() >= until:
            return stopped_at(len(found), time_note), pages, len(mine)
        if pages >= most_pages:
            return stopped_at(len(found), f"{most_pages} pages were read"), pages, len(mine)
        wait = loaded_at + _look_rng.uniform(*natural.RESULTS_LOOK_SECONDS) - loop.time()
        if wait > 0:  # looked at as a person reads a board's titles; what the visit already took counts
            if loop.time() + wait >= until:
                return stopped_at(len(found), time_note), pages, len(mine)
            # the browser's turn is lent through the look (2.54.4): a visit or a READ item waiting for it has its tab
            if nap is not None and not await nap(wait):
                return stopped_at(len(found), "the browser's turn did not come back in time"), pages, len(mine)
            if nap is None:
                await bc.sleep(wait)
        t.stop(host)
        clicked = await t.value(click(recipe.next))
        if not (isinstance(clicked, dict) and clicked.get("clicked")):
            return None, pages, len(mine)
        await t.settle()
        if (status := t.stop(host)) is not None:
            raise await _refused(guard, host, status, t.refused_at)


async def run(recipe: skills.PageRecipe, terms: list[str], *, seconds: Callable[[], float | None] | None = None,
              enough: int | None = None, places: list[str] | None = None, first_page: bool = False,
              most_pages: int = SITE_READ_PAGES, visit: Any = None) -> Listing:
    """Read the site by its page recipe: each term searched and its pages walked (or the page read as it loads when the
    recipe has no search box). A recipe with a `place` box types each of `places` (the owner's, from Search settings)
    after each term, one search for each pair; with no place, or no place box, the term is searched alone. Raises
    `SkillError` on a
    refusal or a changed shape, `BrowserUnavailable` when the page browser is not there, `NotBegun` when the night's
    time (the
    fetcher's deadline: `polite.READ_BY`) runs out before the run's turn at the browser comes. The run is given
    `seconds()` (asked once it has its turn: its share of what is left of the night), or what is left of the night's
    time
    when that is less; with neither it runs until the night's time is out; each
    term walks at most `most_pages` pages. With `enough`, the read stops once that many
    postings are found (`verify`: a recording's test run must fit the code-first try's time). With `first_page` (the
    owner's `sites.try_read`: "at most its first page"), only the first search is run and only its first page read.
    With `visit` (a `visit.Visit`, the one-visit read), the postings each results page lists are visited before the next
    page: the survivors of its title screen, which the index holds no text of, are opened in tabs and read, and
    their text goes on the postings."""
    words: list[str | None] = [w for w in (recipe_interact.clean_keyword(x) for x in terms) if w] \
        if recipe.search else [None]
    if recipe.search and not words:
        words = [None]  # no terms: the search box is run empty, as a visitor looks at all the jobs
    unpicked: list[str] = []
    where: list[str | None] = []
    if recipe.place and any(words):
        where = [p for p in (recipe_interact.clean_keyword(x) for x in places or []) if p]
    pairs: list[tuple[str | None, str | None]] = [(w, p) for w in words for p in (where or [None])]
    if first_page:
        pairs = pairs[:1]
    fetch = polite.make()
    where_host = urlsplit(recipe.url).hostname or ""
    guard = refusals.Guard(refusals.table_for(recipe.refusals, added.refusals_of(where_host)), where_host,
                           skills.SkillError)
    soft = soft_limits.Signs(where_host)  # the signs of a site that quietly gives less (PRD 28.5a)
    try:
        found: dict[str, dict] = {}
        stopped: str | None = None
        refused_after = False  # a refusal ended the read after rows were listed (kept, not judged for its size)
        requests = 0  # the pages read and the tabs opened, kept for the next night's plan (`Night.add`)
        async with _turn_at_the_browser(fetch) as turn:
            loop = asyncio.get_running_loop()
            given = seconds() if seconds is not None else None
            left = [x for x in (given, None if fetch.deadline is None else fetch.deadline - time.monotonic())
                    if x is not None]
            until = loop.time() + min(left) if left else float("inf")
            # a stop at the site's own share, with the night still running, is no stop by the night's time (2.58.1)
            time_note = TIME_RAN_OUT if given is None or (len(left) == 2 and left[1] <= given) else SHARE_RAN_OUT
            async with tab(url=recipe.url) as t:
                t.statuses = tuple(dict.fromkeys((*recipe_interact.BLOCKED_STATUSES, *guard.table.statuses)))
                visiting: Callable[[Tab, list[dict]], Awaitable[None]] | None = None
                if visit is not None and enough is None and not first_page:
                    run_of = visit.run_of(guard=guard, statuses=t.statuses, turn=turn.give,
                                          expired=lambda: turn.lapsed or loop.time() >= until or polite.timeup(fetch),
                                          left=lambda: until - loop.time())

                    async def visit_rows(listing_tab: Tab, rows: list[dict]) -> None:
                        await visit.page(listing_tab, recipe, rows, run_of)

                    visiting = visit_rows
                for i, (word, place) in enumerate(pairs):
                    if i:
                        await bc.sleep(ACTION_GAP)
                    if enough is not None and len(found) >= enough:
                        break
                    if place in unpicked:  # the site's list has no entry for this place: tried once, not for each term
                        continue
                    if turn.lapsed:
                        stopped = stopped or stopped_at(len(found), "the browser's turn did not come back in time")
                        break
                    if loop.time() >= until:
                        stopped = stopped_at(len(found), time_note)
                        break
                    try:
                        status = await t.go(recipe.url)
                        while status is not None and await guard.status(status, final=t.refused_at) == refusals.REST:
                            await bc.sleep(refusals.wait_for(guard.rests.row, ACTION_GAP))  # rested: ask again
                            status = await t.go(recipe.url)
                        if status is not None:
                            raise skills.SkillError(f"{urlsplit(recipe.url).hostname} answered {status}", status)
                        grown = len(found)
                        why, pages_read, listed_rows = await _terms_run(t, recipe, word, found, loop, until, enough,
                                                                        place, guard, first_page, most_pages,
                                                                        visiting, turn.nap, lambda: turn.lapsed,
                                                                        time_note)
                        stopped = stopped or why
                        requests += pages_read
                        if len(found) == grown and not listed_rows:  # it listed nothing: why? (empty, sign-in)
                            here = await recipe_interact.snapshot(t.tools, t.sid)
                            if here is not None:
                                if await guard.page(here.html, here.url, recipe.url, 0) == refusals.OTHER:
                                    # a search that listed nothing and says nothing of why: a sign, two rest the host
                                    await _soft_sign(soft, soft_limits.EMPTY_SEARCH, where_host)
                        else:
                            soft.good()
                            await guard.page("", None, None, len(found) - grown)
                    except refusals.SkipSearch:
                        continue  # the site sent this search to a sign-in page: the other searches are read
                    except NoEntry as exc:  # the site's own list has no entry for this place: it is not searched
                        if exc.place not in unpicked:
                            unpicked.append(exc.place)
                if not found and (why := guard.skipped_all(len(pairs))):
                    raise guard.fail(why, 401)  # a refusal that read nothing: the site rests, the recipe is not bad
            if visit is not None:
                requests += visit.tally.get("tabs", 0)  # the postings' tabs are requests of the site too (2.58.1)
    except (Refused, skills.SkillError, NotBegun) as exc:
        if not found or not _refusal(exc):
            raise  # a refusal that read nothing, a changed page and a turn that never came mean something to the caller
        # A refusal after postings were read (2.58.1; PRD 28.20, the owner, 2026-12-07): the stop is recorded already
        # (`guard`, `host_stops`), the read ends here, and the postings and texts read before it are kept as a read
        # stopped, so the same tabs are not loaded again after the pause.
        log.warning("the page read of %s was refused after %d postings (%s)", where_host, len(found), exc)
        stopped = stopped or stopped_at(len(found), f"the site refused it ({exc})"[:200])
        refused_after = True
        if visit is not None:
            requests += visit.tally.get("tabs", 0)
    except Exception as exc:
        # Whatever else ends the run after rows were read (a step that times out, a tab or the turn that will not close
        # while the browser restarts) ends it early: what was read, texts included, is kept as a read stopped
        # (2.54.4, PRD 28.20). A run that read nothing fails as before, its reason naming the exception.
        if not found:
            raise
        log.warning("the page read of %s ended early after %d postings (%s: %s)", where_host, len(found),
                    type(exc).__name__, exc, exc_info=True)
        stopped = stopped or stopped_at(len(found), f"it ended early ({type(exc).__name__}: {exc})"[:200])
    finally:
        await fetch.close()
    postings: list[dict] = []
    for row in found.values():
        posting = _posting(raw=row, ext_id=row.get("job_id") or ext_id_of(row["href"]), title=row["title"],
                           location=row["location"], url=row["href"],
                           apply_url=row.get("apply") or row["href"])
        if row.get("company"):  # the employer the card names; the night's read files the role under it
            posting["company"] = row["company"]
        if row.get("text"):  # the page its tab was read of (the one-visit read)
            posting["text"] = row["text"]
        postings.append(posting)
    searched = [w for w in words if w]
    note = "; ".join(x for x in (stopped, f"read for {len(searched)} search terms: {', '.join(searched)}"[:300]
                                 if searched else None, f"in {len(where)} places" if where else None,
                                 f"not searched, the site's own list of places has no entry for: {', '.join(unpicked)}"
                                 [:300] if unpicked else None) if x) or None
    return guard.answer(Listing(postings, truncated=bool(searched) or stopped is not None or bool(guard.skipped),
                                note=note, requests=requests, refused=refused_after))


async def read_posting(recipe: skills.PageRecipe, link: str, turn=None) -> dict | None:
    """A posting's text by the recipe: the page opened in the page browser and its text element read. {text, raw} (raw
    is the page's HTML), {gone} when a bare 403 (no bot check on the page) says the posting was taken down (the owner,
    2026-11-23: a bare 403 on one posting's page is no refusal; `polite.posting_gone`), or None when the recipe has no
    text element, the element is not there or holds too little. Raises
    `SkillError` on a refusal."""
    if not recipe.text or not public_url(link) or not on_careers_host(link, recipe.url):
        return None  # a link that leaves the careers host is no posting of the recipe's site
    if turn is not None:
        await turn()
    async with one_tab_for(link), tab(url=link) as t:
        if (status := await t.go(link)) is not None:
            if status == 403:  # a bare 403 on one posting's page is that posting gone, counted against no host
                here = await recipe_interact.snapshot(t.tools, t.sid)
                if gone := polite.posting_gone(link, status, here.html if here is not None else None):
                    return {"gone": gone}
            raise skills.SkillError(f"{urlsplit(link).hostname} answered {status}", status)
        if not await t.wait_for(recipe.text):
            return None
        await t.backend.scroll(bc.sleep)  # read as a person reads: scrolled down, no click
        got = await t.value(text_of(recipe.text))
        text = (got.get("text") if isinstance(got, dict) else "") or ""
        page = await t.value(_HTML)
    if len(text) < TEXT_MIN:
        return None
    html = str(page.get("html") or "") if isinstance(page, dict) else ""
    return {"text": text, "raw": html.encode("utf-8")}


# --- recording --------------------------------------------------------------------------------------------------------

_SELECTOR_OF = """
const marked = document.querySelector('[%(mark)s]'); if (!marked) return JSON.stringify({selector: null});
const esc = (v) => (window.CSS && CSS.escape) ? CSS.escape(v) : v.replace(/[^\\w-]/g, '');
const unique = (s) => { try { return document.querySelectorAll(s).length === 1; } catch (e) { return false; } };
const tag = marked.tagName.toLowerCase();
const tries = [];
if (marked.id) tries.push('#' + esc(marked.id));
for (const a of ['data-testid', 'data-test', 'data-automation-id', 'aria-label', 'name', 'placeholder', 'title',
    'type']) {
  const v = marked.getAttribute(a);
  if (v && v.length < 80 && !/["\\\\]/.test(v)) tries.push(tag + '[' + a + '="' + v + '"]');
}
for (const c of [...marked.classList].filter((c) => /^[A-Za-z][\\w-]{2,40}$/.test(c) && !/\\d{3,}/.test(c))) {
  tries.push(tag + '.' + c);
}
for (const t of tries) { if (unique(t)) return JSON.stringify({selector: t}); }
const path = []; let el = marked;
while (el && el.nodeType === 1 && path.length < 6) {
  let part = el.tagName.toLowerCase();
  if (el.id) { path.unshift('#' + esc(el.id)); break; }
  const same = [...el.parentNode.children].filter((c) => c.tagName === el.tagName);
  if (same.length > 1) part += ':nth-of-type(' + (same.indexOf(el) + 1) + ')';
  path.unshift(part); el = el.parentNode;
  if (unique(path.join(' > '))) break;
}
const s = path.join(' > '); return JSON.stringify({selector: unique(s) ? s : null});
""".replace("%(mark)s", recipe_interact.MARK)

#: The page's links on its own site, each with its address (`href` absolute, `raw` as written, which a CSS attribute
#: selector matches), its words and the row that holds it. The grouping is done in Python (`link_groups`).
_ANCHORS = """
const NEVER = new RegExp(A[0], 'i');
const home = location.hostname.toLowerCase().replace(/^www\\./, '');
const plain = (c) => /^[A-Za-z][\\w-]{2,40}$/.test(c) && !/\\d{3,}/.test(c);
const out = [];
for (const a of document.querySelectorAll('a[href]')) {
  const t = (a.innerText || '').trim(); let same = false;
  try { const h = new URL(a.href).hostname.toLowerCase(); same = h === home || h.endsWith('.' + home); }
  catch (e) {}
  if (!same || t.length < 6 || t.length > 160 || NEVER.test(a.href) || NEVER.test(t)) continue;
  const row = a.closest('li, tr, article'); let rowSel = null;
  if (row) { const cls = [...row.classList].find(plain);
    rowSel = cls ? row.tagName.toLowerCase() + '.' + cls : row.tagName.toLowerCase(); }
  out.push({href: a.href, raw: a.getAttribute('href') || '', title: t.split('\\n')[0].slice(0, 160), row: rowSel});
  if (out.length >= 3000) break;
}
return JSON.stringify(out);
"""

#: The fewest links a group of posting links has; how many groups are tried, and how many of a group's links are
#: opened to see they are postings; how many posting-shaped links make an opened page a list of jobs.
MIN_GROUP = 3
CANDIDATES = 3
SAMPLES = 2
HUB_LINKS = 5
_TOKEN = re.compile(r"[A-Za-z0-9._~%-]{2,60}")


def _matches(selector: str, raw: str) -> bool:
    """What the browser's `a[href*="v"]` / `a[href$="v"]` matches, on the attribute as written."""
    got = re.fullmatch(r'a\[href([*$])="([^"]+)"\]', selector)
    if not got:
        return False
    return got.group(2) in raw if got.group(1) == "*" else raw.endswith(got.group(2))


def _mask(href: str) -> tuple[bool, ...]:
    return tuple(is_id(p) for p in _parts(href))


def link_groups(anchors: list[dict]) -> list[dict]:
    """The page's groups of links that may be its postings, the likeliest first: {selector, row, count, members}.
    Each group is the links an attribute selector built on one path word matches. A group is likelier the more of its
    links are posting-shaped (an id leaf, a posting word: `/job_details/123`, `/<place>/<slug>/<GUID>/job`), and much
    less likely when its word names a hub (`/teams/`, `/job-family/`) or pins one value of a part that varies among
    links of the same shape (one town of many: the common word is chosen over it)."""
    rows: dict[str, dict] = {}
    for a in anchors if isinstance(anchors, list) else []:
        if isinstance(a, dict) and isinstance(a.get("href"), str) and a["href"].startswith("http"):
            rows.setdefault(a["href"].split("#", 1)[0], {**a, "raw": str(a.get("raw") or a["href"])})
    links = list(rows.values())
    selectors: dict[str, str] = {}
    for r in links:
        for part in _parts(r["href"]):
            if is_id(part) or part.lower() in NEVER_SEGMENTS or not _TOKEN.fullmatch(part):
                continue
            selectors.setdefault(f'a[href*="/{part}/"]', part)
            selectors.setdefault(f'a[href$="/{part}"]', part)
    groups: dict[frozenset, dict] = {}
    for selector, word in selectors.items():
        members = [r for r in links if _matches(selector, r["raw"])]
        if len(members) < MIN_GROUP:
            continue
        low = word.lower()
        ids = sum(has_id(m["href"]) for m in members) / len(members)
        named = low in POSTING_WORDS or (low in POSTING_PLURALS and ids >= 0.5)
        weight = (1 + 3 * ids) * (3 if named else 1) * (0.1 if low in HUB_WORDS else 1)
        if _pins(word, members, links):
            weight *= 0.3
        rows_seen = collections.Counter(m.get("row") for m in members if m.get("row"))
        group = {"selector": selector, "row": rows_seen.most_common(1)[0][0] if rows_seen else None,
                 "count": len(members), "members": members, "score": len(members) * weight, "named": named}
        key = frozenset(m["href"] for m in members)
        held = groups.get(key)
        if held is None or (group["score"], group["named"], -len(selector)) > (
                held["score"], held["named"], -len(held["selector"])):
            groups[key] = group
    return sorted(groups.values(), key=lambda g: (-g["score"], not g["named"], len(g["selector"])))


def _pins(word: str, members: list[dict], links: list[dict]) -> bool:
    """Whether `word` is one value of a path part that varies: a link of the same shape outside the group has another
    word where the group's links have this one (`/springdale-xx/<slug>/<id>/job` beside `/riverton-yy/...`)."""
    inside = {m["href"] for m in members}
    for m in members:
        parts = _parts(m["href"])
        if word not in parts:
            continue
        at, mask = parts.index(word), _mask(m["href"])
        for other in links:
            if other["href"] in inside or _mask(other["href"]) != mask:
                continue
            if _parts(other["href"])[at] != word:
                return True
    return False


def is_hub(link: str, anchors: Any) -> bool:
    """Whether an opened link is a page that lists jobs (a team's, a category's or a place's page) and not a posting:
    its own address names no id (`/job/engineering`, `/teams/design`) and it links to many posting-shaped addresses."""
    if has_id(link):
        return False
    hrefs = {str(a.get("href") or "").split("#", 1)[0] for a in anchors if isinstance(a, dict)} \
        if isinstance(anchors, list) else set()
    return sum(1 for h in hrefs if h != link and posting_shaped(h)) >= HUB_LINKS

_DESCRIPTION = """
const cands = ['[itemprop=description]', '[data-automation-id*=description i]', '[class*=job-description i]',
  '[class*=jobdescription i]', '[class*=description i]', '[id*=description i]', 'article', 'main', '[role=main]'];
for (const s of cands) { const el = document.querySelector(s);
  if (el && (el.innerText || '').trim().length >= A[0]) return JSON.stringify({selector: s}); }
return JSON.stringify({selector: null});
"""


async def _mark(t: Tab, step: str) -> dict | None:
    """The element a visitor's step would use (`recipe_interact`'s finders), marked in the page, nothing clicked."""
    return await recipe_interact.find(t.tools, t.sid, step)


def _marked_tag() -> str:
    return _script("tag", [], f"const el = document.querySelector('[{recipe_interact.MARK}]'); "
                   "return JSON.stringify(el ? el.tagName : '');")


async def _selector(t: Tab) -> str | None:
    got = await t.value(f"(() => {{ {_SELECTOR_OF} }})()")
    sel = got.get("selector") if isinstance(got, dict) else None
    try:
        return skills.css(sel, "selector") if sel else None
    except ValueError:
        return None


async def _sample(t: Tab, group: dict, base: str) -> tuple[bool, str | None, int | None]:
    """Open a few of a group's links (a request a second) and see each is a posting, not a page
    that lists jobs (`is_hub`). (are they postings, the posting text element found, the status of a refusal). A group
    with no posting-shaped link is no group of postings, and one whose links could not be opened is taken on its
    shape."""
    links = [k["href"] for k in (_kept(m, base) for m in group["members"]) if k][:SAMPLES]
    if not links:
        return False, None, None
    text: str | None = None
    for link in links:
        await bc.sleep(ACTION_GAP)
        if (status := await t.go(link)) is not None:
            return False, None, status
        if is_hub(link, await t.value(_script("anchors", [recipe_interact.NEVER], _ANCHORS))):
            return False, None, None
        if text is None:
            got = await t.value(_script("description", [TEXT_MIN], _DESCRIPTION))
            text = got.get("selector") if isinstance(got, dict) and got.get("selector") else None
    return True, text, None


async def _place_box(t: Tab, place: str) -> tuple[str, bool] | None:
    """The selector of the page's place box once `place` is typed in it, and whether the box shows the site's own
    list of suggestions that the place was picked from, or None: a text box of the site's own search form (the finder's
    vetting, `recipe_interact`), typed in again by the vetted script. A box that shows a list of suggestions is typed
    in, and
    the entry of the list that is the place (exactly, else starting with it) is the one click; with no such entry the
    box is not used. Nothing else is touched."""
    box = await _mark(t, "place")
    if box is None:
        return None
    if await t.value(_marked_tag()) != "INPUT" or not (sel := await _selector(t)):
        return None
    plain = bool(box.get("plain"))
    if await t.value(type_in(sel, place, vetted=True, suggest=not plain)) != {"typed": True}:
        return None
    if plain:
        return sel, False
    try:
        await pick_suggestion(t, sel, place)
    except NoEntry:
        return None
    return sel, True


async def propose(url: str, term: str | None, place: str | None = None,
                  ) -> tuple[dict | None, str | None, int | None]:
    """Steps recorded on the live site: the recipe they make, why none could be made, or the status of a refusal. The
    finders are a visitor's (`recipe_interact`), the page is loaded once and the search run once with `term` and, when
    the page has a plain place box and `place` is given (an added site's recording: the owner's first place), the place
    typed beside it."""
    recipe: dict[str, Any] = {"kind": "page", "url": url}
    async with one_tab_for(url), tab(url=url) as t:
        if (status := await t.go(url)) is not None:
            return None, None, status
        here = await recipe_interact.snapshot(t.tools, t.sid)
        if here is not None and recipe_record.looks_walled(here.html):
            await bot_checks.record(urlsplit(here.url or url).hostname, bot_checks.RECIPE)
            return None, None, recipe_record.BOT_WALL_STATUS
        host = urlsplit(url).hostname or ""
        box = await _mark(t, "search")
        if box is not None and box.get("what") == "search box" and not box.get("href"):
            # The finder may mark a button ("Search jobs") as the search box; only a box that takes typing is one.
            is_box = await t.value(_marked_tag()) == "INPUT"
            if is_box and (sel := await _selector(t)):
                typed = term is None or await t.value(type_in(sel, term)) == {"typed": True}
                if typed:
                    recipe["search"] = sel
                if term and typed:
                    if place and (placed := await _place_box(t, place)):
                        recipe["place"] = placed[0]
                        if placed[1]:
                            recipe["place_pick"] = True
                    await bc.sleep(ACTION_GAP)
                    t.stop(host)
                    await t.value(click(sel, sel))
                    await t.settle()
                    if (status := t.stop(host)) is not None:
                        return None, None, status
        groups = link_groups(await t.value(_script("anchors", [recipe_interact.NEVER], _ANCHORS)))
        if not groups:
            await bc.sleep(FIND_SECONDS / 4)
            groups = link_groups(await t.value(_script("anchors", [recipe_interact.NEVER], _ANCHORS)))
        if not groups:
            return None, "no group of posting links could be told apart on the page", None
        if await _mark(t, "next") is not None and (sel := await _selector(t)):
            recipe["next"] = sel
        chosen = None
        for group in groups[:CANDIDATES]:
            postings, text, status = await _sample(t, group, url)
            if status is not None:
                return None, None, status
            if postings:
                chosen = group
                if text:
                    recipe["text"] = text
                break
        if chosen is None:
            return None, ("the links on the page lead to pages that list jobs (a team's, a category's or a place's), "
                          "not to single postings"), None
        recipe["links"] = chosen["selector"]
        if chosen.get("row"):
            recipe["row"] = chosen["row"]
    try:
        skills.parse_recipe(recipe)
    except ValueError as exc:
        return None, f"the steps recorded make no valid recipe ({exc})", None
    return recipe, None, None


async def terms_of(session: AsyncSession, owner: str) -> list[str]:
    """The owner's own target terms, the phrases a site that needs a typed search is searched with."""
    return (await profile_store.current(session, owner)).criteria.search_phrases()


async def verify(recipe: dict, terms: list[str], places: list[str] | None = None,
                 ) -> tuple[int, str | None, int | None]:
    """Run the recipe once for real with the first term (and, for a recipe with a place box, the first place), until
    `VERIFY_ROWS` postings are read (the test needs no more, and a whole walk of a big site does not fit the code-first
    try's time): (postings read, why not, status of a refusal)."""
    try:
        listing = await run(skills.parse_page(recipe), terms[:1], enough=VERIFY_ROWS, places=(places or [])[:1])
    except skills.SkillError as exc:
        return 0, str(exc), exc.status
    except Refused as exc:
        return 0, str(exc), None
    return len(listing.postings), None, None


async def keep(session: AsyncSession, owner: str, rec: SiteRecording, recipe: dict, rows: int, now: datetime,
               ) -> SiteRecipe:
    """The verified recipe as the site's next version, live; the version before it is retired. A site that is off and
    that nobody has decided about is switched on by it (`where.runbook_saved`)."""
    recipe = {**recipe, "provenance": {"recorded_at": now.isoformat(), "recording_sha256": "", "model": None,
                                       "prompt_version": "page-1", "tested_on": rows}}
    parsed = skills.parse_recipe(recipe)
    last = await session.scalar(select(func.max(SiteRecipe.version)).where(SiteRecipe.site_id == rec.site_id))
    for old in (await session.scalars(select(SiteRecipe).where(
            SiteRecipe.site_id == rec.site_id, SiteRecipe.retired_at.is_(None)))).all():
        old.state, old.retired_at = "retired", now
    row = SiteRecipe(owner=owner, site_id=rec.site_id, version=(last or 0) + 1,
                     recipe=parsed.model_dump(mode="json", by_alias=True), recording_id=rec.id, state="live",
                     created_at=now, bad_nights=0, health=[])
    session.add(row)
    rec.state, rec.recorded_at = "written", now
    await session.flush()
    await where.runbook_saved(session, rec.site_id)
    from app.jobsearch.browser.recipes import live as recipe_live  # it uses this module's neighbours

    await recipe_live.after_kept(session, owner, rec.site_id)
    return row


async def is_page_site(session: AsyncSession, site_id) -> bool:
    """Whether the site's recipe in force, or the last it had that was not retired, is a page recipe (a re-record
    makes another). A retired version is history: a site whose page recipe was retired is recorded as an API site."""
    last = await session.scalar(select(SiteRecipe).where(SiteRecipe.site_id == site_id, SiteRecipe.state != "retired")
                                .order_by(SiteRecipe.version.desc()).limit(1))
    return last is not None and (last.recipe or {}).get("kind") == "page"


async def record_by_code(owner: str, rec_id) -> dict:
    """The code-first worker's `record` item for a page recipe: record the steps on the live site, run the recipe
    once for real, keep it when it reads postings. Returns a hand-back's fields (`finished` or `blocked`, a note)."""
    from app.jobsearch.browser import pace as browser_pace

    async with db.session_factory()() as session:
        rec = await session.get(SiteRecording, rec_id)
        site = await session.get(Site, rec.site_id) if rec is not None and rec.site_id else None
        if rec is None or site is None or rec.state != "requested":
            return {"result": browser_pace.FINISHED, "note": "no recording was asked for any more"}
        terms = await terms_of(session, owner)
        url = site.url
        places = (await search_fill.read(session, owner)).places if added.owner_added_search(site) else ()
    recipe, why, status = await propose(url, terms[0] if terms else None, places[0] if places else None)
    rows = 0
    if recipe is not None:
        rows, why, status = await verify(recipe, terms, list(places))
        if status is None and why is None and rows < VERIFY_ROWS:
            why = f"the steps recorded read {rows} postings when run for real (at least {VERIFY_ROWS} are needed)"
    async with db.session_factory()() as session:
        rec = await session.get(SiteRecording, rec_id)
        if rec is None or rec.state != "requested":
            return {"result": browser_pace.FINISHED, "note": "the request was answered already"}
        if status is not None:
            return {"result": browser_pace.BLOCKED, "url": url,
                    "note": f"the page answered {status} or showed a bot check: a block, so the site rests"}
        if recipe is None or why is not None:
            rec.state, rec.note = "failed", (why or "no steps could be recorded")[:300]
            await session.commit()
            return {"result": browser_pace.FINISHED, "note": rec.note}
        await keep(session, owner, rec, recipe, rows, datetime.now(UTC))
        await session.commit()
    return {"result": browser_pace.FINISHED, "note": f"a page recipe was recorded and read {rows} postings"}
