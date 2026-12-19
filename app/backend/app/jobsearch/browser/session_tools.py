"""The page tools of the browser door (`browser.page_*`): what a browser session (the reader: source, read, scan; the
pathfinder: map) uses to work a page in the shared Camoufox (`camoufox.shared()`): the only browser a session
has (the owner, 2026-11-24: "Remove anything about chrome. we aren't using it.").

**Tabs.** A session owns one tab of the shared browser, opened by `open` and closed by `close` (or when its item is
handed back, or after `IDLE_SECONDS` unused); it never touches another's. The host's one-tab-at-a-time lock of
`SharedBrowser.tab` is held while the tab is. A page tool works only while the session holds an item.

**Refusals** (each an ordinary result `{"ok": false, "reason", "how_to_fix"}`): an address that is not a public web
address, or a host a runbook that did not load names; a click on anything that says sign in, apply, account, consent and
the like, on a submit button of a form with a password field, or on a link that is not public; typing in anything but
a job-search form's own text box (never a password, a sign-in, apply or post field, a page showing a password, a box
twice, a text over 80 characters); a suggestion that does not match the words typed; a select option the list lacks.
A bot check is waited out by the driver (`PageDriver.settle`) and one that stays is a refusal (`blocked`); a banner is
accepted by it. Pace: the session calls `browser.heartbeat` before each page load as before; scrolling is the natural
dwell (`fetch/natural`)."""

import asyncio
import contextlib
import functools
import json
import logging
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from playwright._impl._errors import TargetClosedError
from playwright.async_api import TimeoutError as PlaywrightTimeout
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.jobsearch.browser import camoufox, use
from app.jobsearch.browser import code as bc
from app.jobsearch.browser import handback as browser_handback
from app.jobsearch.browser import leases as browser_leases
from app.jobsearch.browser import pace as browser_pace
from app.jobsearch.browser import reader as br
from app.jobsearch.browser.recipes import interact
from app.jobsearch.fetch import groups, host_stops, natural, polite
from app.sites import registry, search_fill

log = logging.getLogger(__name__)

#: A tab unused this long (seconds) is closed when the next session opens one.
IDLE_SECONDS = 900.0
#: A held tab unused this long (seconds) lets go of its host to a read that needs the host's one tab: sessions that end
#: without closing their page (a hand-back refused, a session that stopped) left it held for `IDLE_SECONDS`, and every
#: read of that site waited behind it (2026-11-23).
YIELD_SECONDS = 120.0
#: What a snapshot holds at most: elements, characters of text, and a label's characters.
ELEMENTS_MAX, TEXT_MAX, LABEL_MAX = 80, 3000, 80
#: What `text` returns at most, and how many answers `network` lists.
PAGE_TEXT_MAX, ANSWERS_MAX = 30_000, 80
#: Words a field of a job-search form may not carry besides `interact.NEVER`: a post, a message, a person's details.
#: Whole words only (a letter on either side is no match; `_`, digits, `-` and camelCase count as edges of a word):
#: "Postcode" and "Search job postings" are search boxes, "Registered Nurse" is a title (2.57.3 review, finding 27).
_NOT_A_SEARCH_BOX = re.compile(
    r"(?<![a-z])(?:post|message|comment|cover|resume|e-?mail|phone|mobile|first.?name|last.?name|full.?name|address|"
    r"salary|upload|attach)s?(?![a-z])", re.I)
_NEVER = re.compile(
    r"(?<![a-z])(?:" + interact.NEVER + r"|post a job|submit (?:an )?application|easy apply)s?(?![a-z])", re.I)
#: A link is judged by what it is, not by a word in a job's title: a link whose whole text is a control (Apply, sign in,
#: my account, subscribe, a policy) or that goes to a sign-in, apply or account route. "Account Executive" and
#: "Application Support Engineer" are results.
_LINK_CONTROL = re.compile(
    r"^\W*(?:easy\s+)?apply(?:\s+(?:now|here|today|(?:on|for|to|with)\b.*))?\W*$"
    r"|^\W*(?:sign|log)[\s-]*(?:in|up|out)\b"
    r"|^\W*(?:(?:my|your|create|manage|view)\s+)*(?:an?\s+)?account(?:\s+settings)?\W*$"
    r"|^\W*register(?:\s+(?:now|here))?\W*$|^\W*(?:forgot\s+)?password\W*$|^\W*subscribe\b"
    r"|^\W*(?:(?:create|set\s+up|manage)\s+)?(?:job\s+)?alerts?\W*$"
    r"|^\W*(?:privacy(?:\s+(?:policy|notice))?|terms(?:\s+(?:of\s+\w+|&\s+conditions|and\s+conditions))?|"
    r"cookies?(?:\s+(?:settings|policy|preferences))?)\W*$"
    r"|(?:submit|start|begin)\s+(?:an?\s+|your\s+)?application|post\s+a\s+job|(?<![a-z])easy\s+apply", re.I)
_LINK_ROUTE = re.compile(
    r"/(?:log-?in|sign-?in|sign-?up|register|apply|account|my-account|password|consent|privacy|cookies?)(?:/|$)", re.I)
#: "Apply filters" (and the like) is the site's filter control, not an application.
_FILTER_APPLY = re.compile(r"apply\s+(the\s+)?(filter|sort|search)", re.I)
#: A button whose whole text only moves a form on (2.58.1, the owner, 2026-12-07): it is pressed only in the site's own
#: job-search form or as a results pager, never bare in any other form.
_BARE_SUBMIT = re.compile(
    r"^\W*(?:submit|continue|next|proceed|send|finish|confirm|done|save(?:\s+(?:and|&)\s+continue)?)\W*$", re.I)
#: What marks a field as one of a search form: its type, a search landmark around it, or what it is called.
_SEARCH_WORDS = re.compile(
    r"search|keyword|job title|title|job|role|position|what|where|location|city|place|zip|postcode|company|skill|"
    r"\bq\b|query|find|near|remote|distance", re.I)

_VISIBLE = ("const seen = (el) => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el); "
            "return s.visibility !== 'hidden' && s.display !== 'none' && r.width > 0 && r.height > 0 "
            "&& !el.closest('[hidden], [aria-hidden=true]'); };")
_SELECTOR = ("a[href], button, input, select, textarea, [role=button], [role=link], [role=option], [role=combobox], "
             "[role=tab], [role=checkbox], [role=menuitem], [role=radio], [onclick]")
#: Describes one marked element; shared by the snapshot and the lookup of one.
_DESCRIBE = ("const label = (el) => ((el.getAttribute('aria-label') || el.innerText || el.placeholder || "
             "el.getAttribute('title') || el.value || el.alt || '').trim().replace(/\\s+/g, ' ')).slice(0, " +
             str(LABEL_MAX) + "); "
             "const pwPage = [...document.querySelectorAll('input[type=password]')].some(seen); "
             "const describe = (el, n) => { const f = el.form; const tag = el.tagName.toLowerCase(); "
             "const type = (el.getAttribute('type') || '').toLowerCase(); "
             "const href = tag === 'a' ? el.href : ''; "
             "return {n: n, tag: tag, type: type, role: el.getAttribute('role') || '', label: label(el), "
             "name: [el.name, el.id, el.getAttribute('autocomplete'), el.getAttribute('aria-labelledby')]"
             ".filter(Boolean).join(' ').slice(0, 120), href: href, "
             "value: (type === 'password' ? '' : (el.value || '')).toString().slice(0, 80), "
             "form: !!f, pager: !!el.closest(\"nav, [role=navigation], [class*=pagina i], [class*=pager i], "
             "[aria-label*=pagina i]\"), "
             "pw: pwPage || !!(f && f.querySelector('input[type=password]')), "
             "listbox: el.getAttribute('role') === 'option' || !!el.closest('[role=listbox]'), "
             "searchbox: type === 'search' || !!el.closest('[role=search], form[role=search]') "
             "|| /search/i.test(f ? (f.getAttribute('role') || '') + ' ' + (f.id || '') + ' ' + "
             "(f.className || '') : ''), "
             "checked: el.checked === true, disabled: el.disabled === true, "
             "options: tag === 'select' ? [...el.options].slice(0, 40).map((o) => ({value: o.value, text: "
             "(o.text || '').trim().slice(0, 60)})) : undefined}; };")
_SNAPSHOT = ("(() => { " + _VISIBLE + " " + _DESCRIBE + " "
             "document.querySelectorAll('[data-rb-n]').forEach((e) => e.removeAttribute('data-rb-n')); "
             "const out = []; let n = 0; let more = 0; "
             "for (const el of document.querySelectorAll(" + json.dumps(_SELECTOR) + ")) { "
             "if (!seen(el) || el.type === 'hidden') continue; "
             "if (out.length >= " + str(ELEMENTS_MAX) + ") { more += 1; continue; } "
             "n += 1; el.setAttribute('data-rb-n', String(n)); out.push(describe(el, n)); } "
             "const body = document.body ? document.body.innerText : ''; "
             "return JSON.stringify({url: location.href, title: document.title || '', "
             "text: body.replace(/\\s+/g, ' ').trim().slice(0, " + str(TEXT_MAX) + "), elements: out, more: more}); "
             "})()")
_LOOKUP = ("(() => { " + _VISIBLE + " " + _DESCRIBE + " const el = document.querySelector('[data-rb-n=\"%N%\"]'); "
           "return JSON.stringify(el ? describe(el, %N%) : null); })()")
_FACE = "JSON.stringify({url: location.href, title: document.title || ''})"
_TEXT = f"JSON.stringify({{url: location.href, title: document.title || '', text: (document.body ? " \
        f"document.body.innerText : '').slice(0, {PAGE_TEXT_MAX})}})"
_SELECT = ("(() => { const el = document.querySelector('[data-rb-n=\"%N%\"]'); "
           "if (!el || el.tagName !== 'SELECT') return JSON.stringify({set: false}); "
           "const want = %VALUE%; if (![...el.options].some((o) => o.value === want)) "
           "return JSON.stringify({set: false}); el.focus(); el.value = want; "
           "for (const t of ['input', 'change']) el.dispatchEvent(new Event(t, {bubbles: true})); "
           "return JSON.stringify({set: true}); })()")
_SELF = ("(() => { const el = document.querySelector('[data-rb-n=\"%N%\"]'); "
         "if (el && el.tagName === 'A') el.target = '_self'; return true; })()")
_AT_BOTTOM = camoufox._AT_BOTTOM


class Refused(Exception):
    """A call this door will not do; the reason and how to go on."""

    def __init__(self, reason: str, how_to_fix: str = "go on with what the page lets you do") -> None:
        super().__init__(reason)
        self.reason, self.how_to_fix = reason, how_to_fix


@dataclass
class Held:
    """The tab a session holds: the driver and tab of the shared browser, the host it locks, what it has typed."""

    stack: contextlib.AsyncExitStack
    driver: Any
    tab: Any
    host: str
    typed: set[str] = field(default_factory=set)
    words: list[str] = field(default_factory=list)
    #: The words of the item's search phrases and places (the owner's own): all that may be typed. Empty: not known.
    allowed: set[str] = field(default_factory=set)
    used: float = field(default_factory=time.monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


_held: dict[str, Held] = {}
_opening: dict[str, asyncio.Lock] = {}
#: The clock the idle sweep reads (tests replace it).
clock = time.monotonic
#: Waits between looks at a late-rendering page (tests replace it, with the clock).
pause = asyncio.sleep
#: A page whose text is shorter than this right after load may still be rendering; `RENDER_WAIT_SECONDS` is the most
#: a snapshot or text read waits for it, once, polling the page's own DOM (no request to the site).
NEAR_EMPTY, RENDER_WAIT_SECONDS, RENDER_POLL_SECONDS = 100, 10.0, 1.0
_TEXT_LENGTH = "(document.body ? document.body.innerText.trim().length : 0)"


def shared() -> Any:
    """The shared page browser (tests replace it)."""
    return camoufox.shared()


def _refused(reason: str, how_to_fix: str) -> dict:
    return {"ok": False, "reason": reason, "how_to_fix": how_to_fix}


def _covered() -> dict:
    """The reply when a site's pop-up covers the element: a refusal text, logged once at INFO (a real fault is not)."""
    log.info("a pop-up covers the element; the session was told to close it or pick another")
    return _refused("not clickable: a pop-up kept the click off it",
                    "close the pop-up with its own close or accept control (take a snapshot) or pick another element")


def _gone() -> dict:
    """The reply when the session's tab was closed under it (a crash, a browser restart): logged once at INFO, no
    refusal of any site (a tab gone says nothing about the site)."""
    log.info("the session's tab is gone; the session was told to open the page again")
    return _refused("the tab is gone", "open the page again with browser.page_open")


def _answered(fn):
    """A page tool never raises what a pop-up or a closed tab causes: a click kept off its element answers `_covered`,
    a closed tab answers `_gone` and its held tab is forgotten so the next page_open makes a new one (3.0.0). No
    retry, no typed address: the session decides what to do with the answer."""

    @functools.wraps(fn)
    async def wrapped(session: AsyncSession, owner: str, *args, **kwargs) -> dict:
        try:
            return await fn(session, owner, *args, **kwargs)
        except camoufox.RowBlocked:
            return _covered()
        except TargetClosedError:
            with contextlib.suppress(Exception):
                await close_session(await _gate(session, owner))
            return _gone()

    return wrapped


#: The result each kind of item takes for "the page was never opened" (as `mcp._busy_reply` names them): a source item
#: `not_found`, a read or listing item `unreadable`, a scan, map or record item `failed`. `unreadable` handed back for a
#: scan is refused (`handback`), so the reply names the one the item takes.
_NEVER_OPENED = {"source": "not_found", "read": "unreadable", "listing": "unreadable", "scan": "failed",
                 "map": "failed", "record": "failed"}


def lease_held_reply(kind: str | None = None) -> dict:
    """The reply to a page load another site of the job system's lease turned away: the session's ask ends at once. The
    item is the app's code's to read when the lease is free, so it is handed back untried (its note is read as a page
    never opened: no try used) instead of the session waiting out its time box (PRD 28.5c)."""
    result = _NEVER_OPENED.get(kind, "failed") if kind else (
        "the result the item takes for a page never opened (not_found for a source item, unreadable for a read or "
        "listing item, failed for a scan or map item)")
    return _refused("another site of this job system is being read now",
                    f'stop here and do not ask again: hand the item back now as {result} with the note: '
                    '"the browser did not open the page, another site of its job system was being read"')


def _json(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return None
    return raw


def _shown(info: dict) -> dict:
    """One element as the snapshot lists it: only what is set."""
    kind = info.get("role") or info.get("type") or info.get("tag")
    out = {"n": info["n"], "kind": "link" if info.get("tag") == "a" else kind, "label": info.get("label") or None}
    if info.get("href"):
        out["href"] = info["href"][:200]
    if info.get("value") and info.get("tag") in ("input", "textarea"):
        out["value"] = info["value"]
    if info.get("listbox"):
        out["option"] = True
    if info.get("checked"):
        out["checked"] = True
    if info.get("disabled"):
        out["disabled"] = True
    if info.get("options"):
        out["options"] = [o["value"] if o["value"] == o["text"] else f"{o['value']} = {o['text']}"
                          for o in info["options"]]
    return {k: v for k, v in out.items() if v not in (None, "", False)}


def vet_address(url: str) -> str:
    """`url` as an address this door may load, or Refused."""
    try:
        address = br.web_address((url or "").strip())
    except br.BrowserError as exc:
        raise Refused(str(exc), "give a full https:// address") from exc
    if not polite.public_url(address):
        raise Refused("that is not a public web address", "open a public page")
    if why := site_refusal(br.host_of(address)):
        raise Refused(why, "leave this site and hand the item back as it stands")
    return address


def site_refusal(host: str | None) -> str | None:
    """The plain reason a host is not loaded (a runbook of it did not load, or only its own browser reads it), or None
    (tests replace it)."""
    if registry.own_browser(host):  # typed, linked or landed on: a board only its own browser reads (PRD 48.16)
        return "that is a site only its own browser loads: the page browser never opens it"
    return registry.current().refusal(host)


_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")


def _spaced(text: str) -> str:
    """camelCase split into words, so an uppercase letter is a word edge though the edge check ignores case."""
    return _CAMEL.sub(" ", text)


def _never(*texts: str | None) -> bool:
    words = _spaced(" ".join(t for t in texts if t))
    return bool(_NEVER.search(words)) and not _FILTER_APPLY.search(words)


def click_refusal(info: dict | None) -> Refused | None:
    """Why this element may not be clicked, or None."""
    if not info:
        return Refused("no element has that number on this page", "take a new snapshot and use a number from it")
    tag, kind = info.get("tag"), info.get("type")
    if info.get("disabled"):
        return Refused("that element is disabled", "pick another")
    if kind in ("password", "file", "hidden"):
        return Refused("that is a field this door never touches", "pick another")
    if info.get("listbox"):
        return Refused("that is an entry of a suggestion list", "use browser.page_pick for a suggestion")
    if (tag == "button" or kind in ("submit", "button", "image")) and info.get("pw"):
        return Refused("that button belongs to a form with a password field: a sign-in", "leave it alone")
    said = info.get("value") if kind in ("submit", "button") else ""
    pressed = tag == "button" or kind in ("submit", "button", "image") or info.get("role") == "button"
    shown = " ".join(str(info.get("label") or said or "").split())
    if pressed and info.get("form") and not (info.get("searchbox") or info.get("pager")) and _BARE_SUBMIT.match(shown):
        return Refused("that moves a form that is not the job-search form on: this door never submits it",
                       "press only the search form's own button, its filters, or a results pager")
    if tag == "a":  # a link is judged by what it is: a result titled "Account Executive" is a result
        path = urlsplit(info.get("href") or "").path
        label = " ".join((info.get("label") or "").split())
        if (_LINK_CONTROL.search(label) and not _FILTER_APPLY.search(label)) or _LINK_ROUTE.search(path):
            return Refused("that says sign in, apply, account, consent or the like: this door never uses it",
                           "pick a control of the job-search form, its filters or its results")
    elif _never(info.get("label"), info.get("name"), said):
        return Refused("that says sign in, apply, account, consent or the like: this door never uses it",
                       "pick a control of the job-search form, its filters or its results")
    if info.get("href") and not polite.public_url(info["href"]):
        return Refused("that link does not go to a public web address", "pick another")
    if info.get("href") and (why := site_refusal(br.host_of(info["href"]))):
        return Refused(why, "pick another")
    return None


def typed_key(info: dict | None) -> str:
    """What marks a box as typed in: its name and id (never its label: a box with no placeholder is labelled by its
    own value, which typing changes), else its number on the page."""
    info = info or {}
    return (info.get("name") or "").strip() or f"#{info.get('n')}|{info.get('tag')}"


def type_refusal(info: dict | None, text: str, held: Held) -> Refused | None:
    """Why this text may not be typed in this element, or None. Only a job-search form's own text box takes text,
    once."""
    if not info:
        return Refused("no element has that number on this page", "take a new snapshot and use a number from it")
    tag, kind = info.get("tag"), info.get("type")
    if tag != "input" and info.get("role") != "combobox":
        return Refused("only a text box takes text", "pick a text box of the search form")
    if kind not in ("", "text", "search") and info.get("role") != "combobox":
        return Refused(f"a {kind} field is never typed in", "pick a text box of the search form")
    if info.get("pw"):
        return Refused("this page has a password field: a sign-in page, nothing is typed", "leave the page")
    named = f"{info.get('label') or ''} {info.get('name') or ''}"
    if _never(named) or _NOT_A_SEARCH_BOX.search(_spaced(named)):
        return Refused("that field is a sign-in, apply, post or personal-details field", "type only in the search form")
    if not (kind == "search" or info.get("searchbox") or _SEARCH_WORDS.search(named)):
        return Refused("that does not look like a field of the site's job-search form", "type only in the search form")
    if interact.clean_keyword(text) is None:
        return Refused("nothing to type, or not a plain search word", "type the owner's own search words")
    if len(" ".join(text.split())) > 80:
        return Refused("a search word is at most 80 characters", "shorten it")
    if info.get("disabled"):
        return Refused("that field is disabled", "pick another")
    if held.allowed and not set(re.findall(r"[a-z0-9]+", (interact.clean_keyword(text) or "").lower())) <= held.allowed:
        return Refused("those are not the owner's own search words",
                       "type only the item's own search phrases and places")
    if typed_key(info) in held.typed:
        return Refused("that field was already typed in once", "each box of the search form is typed once")
    return None


def suggestion_refusal(info: dict | None, held: Held) -> Refused | None:
    if not info:
        return Refused("no element has that number on this page", "take a new snapshot and use a number from it")
    if not info.get("listbox"):
        return Refused("that is not an entry of a suggestion list", "pick an entry marked option")
    if not held.words:
        return Refused("nothing was typed yet, so no suggestion matches", "type the search words first")
    entry = " ".join((info.get("label") or "").lower().split())
    if not entry:
        return Refused("that suggestion has no text to match the words typed", "pick a suggestion that shows its text")
    if _LINK_CONTROL.search(entry) or not any(w in entry or entry in w for w in held.words):
        return Refused("that suggestion does not match the words typed", "pick the suggestion that matches them")
    return None


def select_refusal(info: dict | None, value: str) -> Refused | None:
    if not info:
        return Refused("no element has that number on this page", "take a new snapshot and use a number from it")
    if info.get("tag") != "select":
        return Refused("that is not a select list", "pick a select of the filters or sort")
    if info.get("pw") or _never(f"{info.get('label') or ''} {info.get('name') or ''}"):
        return Refused("that list is part of a sign-in, apply or account form", "pick a filter or sort list")
    if value not in {o.get("value") for o in info.get("options") or []}:
        return Refused("that list has no such option", "use one of the options the snapshot shows")
    return None


async def _gate(session: AsyncSession, owner: str) -> str:
    """The session's id, once it is known that it holds an item."""
    sid = browser_pace._asker()
    row, _ = await browser_leases.touch(session, owner)
    if row is None:
        raise Refused("page tools go with an item you hold", "call browser.next_item")
    await session.commit()  # the lease is seen by others; the page work holds no transaction
    return sid


async def _kind_held(session: AsyncSession | None, sid: str, owner: str) -> str | None:
    """The kind of the item the session holds, for the words a reply names (None when it cannot be read)."""
    if session is None:
        return None
    try:
        row = await browser_leases._held_item(session, owner, sid)
        await db.release_if_free(session)
    except Exception:
        return None
    return str(row.kind) if row is not None else None


async def _owner_words(session: AsyncSession | None, owner: str) -> set[str]:
    """The words of the owner's own search phrases and places, the only words a session may type (one form rule): empty
    when they cannot be read (nothing is then judged by them)."""
    if session is None:
        return set()
    try:
        search = await search_fill.read(session, owner)
        await db.release_if_free(session)
    except Exception:
        return set()
    return {w for text in (*search.phrases, *search.places) for w in re.findall(r"[a-z0-9]+", str(text).lower())}


#: How often the watch looks at the held tabs (seconds), and the task that does.
WATCH_SECONDS = 60.0
_watch: asyncio.Task | None = None


async def _sweep() -> None:
    now = clock()
    for sid, held in list(_held.items()):
        if now - held.used > IDLE_SECONDS:
            log.info("the page browser's tab of a session unused for %.0f s is closed (host %s)", now - held.used,
                     held.host)
            await close_session(sid)


async def _watching() -> None:
    """Close the tabs a session left open, while any are held. The sweep used to run only when another session opened
    a page, so a session that stopped without closing its page held a tab of the browser for good and the browser never
    closed (the owner found its window open after 07:00 on 2026-11-25)."""
    while _held:
        await asyncio.sleep(WATCH_SECONDS)
        with contextlib.suppress(Exception):
            await _sweep()


def _arm_watch() -> None:
    global _watch
    if _watch is None or _watch.done():
        _watch = asyncio.get_running_loop().create_task(_watching())


async def close_session(sid: str) -> bool:
    """Close the session's tab, if it has one."""
    held = _held.pop(sid, None)
    if held is None:
        return False
    with contextlib.suppress(Exception):
        await held.stack.aclose()
    return True


async def free_host(sid: str | None, host: str) -> bool:
    """Before a read of `host` that needs the host's one tab: the caller's own page on the host is closed (it would hold
    the tab its read waits for; the read replaces it) and so is any other session's page on it that has been unused for
    `YIELD_SECONDS`. True when the caller's own page was closed."""
    now = clock()
    own = False
    for other, held in list(_held.items()):
        if held.host.lower() != host.lower():
            continue
        if other == sid:
            own = True
        elif now - held.used <= YIELD_SECONDS:
            continue
        await close_session(other)
    return own


async def _page_read(session: AsyncSession | None, owner: str, sid: str) -> None:
    """The session loaded a page itself: the app's mark that its own digest could not load the item's page ends, so
    what the session then hands back is judged as it was written (`handback.note_tab_opened`)."""
    if session is None:
        return
    try:
        row = await browser_leases._held_item(session, owner, sid)
        await db.release_if_free(session)
    except Exception:
        return
    if row is not None:
        browser_handback.note_tab_opened(str(row.id))


async def _mark_unloaded(session: AsyncSession | None, owner: str, sid: str) -> None:
    """The session's own load of its item's page could not finish: what it hands back for the item counts like a site
    that is down (`handback.note_page_unloaded`), as for the app's own digest."""
    if session is None:
        return
    try:
        row = await browser_leases._held_item(session, owner, sid)
        await db.release_if_free(session)
    except Exception:
        return
    if row is not None:
        browser_handback.note_page_unloaded(str(row.id))


async def _link_leaves_to_stopped_host(session: AsyncSession, owner: str, held: Held,
                                       info: dict | None) -> Refused | None:
    """A click or a pick on a link to another host loads that host's page: it passes the same stop check as
    `open_page` (a host in a pause, rest or stop for good is not loaded, whatever led to it)."""
    href = (info or {}).get("href") or ""
    host = br.host_of(href) if href else None
    if not host or host.lower() == held.host.lower():
        return None
    why = await host_stops.refresh(session, owner, href)
    if session is not None:  # a test may pass none, as with open_page
        await db.release_if_free(session)
    if why:
        return Refused(f"that link leads to a site that is stopped or resting now ({why})", "pick another")
    return None


async def _have(sid: str) -> Held:
    held = _held.get(sid)
    if held is None:
        raise Refused("you have no page open", "open one with browser.page_open")
    held.used = clock()
    return held


async def _face(held: Held) -> dict:
    got = _json(await held.driver.evaluate(held.tab, _FACE)) or {}
    return {"url": got.get("url") or str(held.tab.url), "title": got.get("title") or ""}


async def _landed(held: Held, went_check: str | None) -> dict:
    """What a page load or a click that may have loaded one left: refused when the tab ended on a page this door must
    not load, or on a bot check that stays."""
    face = await _face(held)
    if went_check == camoufox.STAYS:
        await _blank(held)
        return {**_refused("a bot check stays on that page", "hand the item back as blocked, with what it showed"),
                "blocked": True, "url": face["url"]}
    if not polite.public_url(face["url"]) or site_refusal(br.host_of(face["url"])):
        await _blank(held)
        return _refused("the page led to a site this door does not load", "go back to the site's own pages")
    return {"ok": True, **face, **({"check_cleared": True} if went_check == camoufox.CLEARED else {})}


async def _blank(held: Held) -> None:
    with contextlib.suppress(Exception):
        await held.driver.navigate(held.tab, camoufox.BLANK)


async def open_page(session: AsyncSession, owner: str, url: str) -> dict:
    """Load `url` in the session's own tab (opened if it has none, or for another host)."""
    try:
        sid = await _gate(session, owner)
        address = vet_address(url)
        await _sweep()
        host = br.host_of(address)
        why = await host_stops.refresh(session, owner, address)  # any host, not only the item's own (PRD 28.5)
        if session is not None:
            await db.release_if_free(session)  # the check reads; the tab and the load hold no write turn (2.58.3)
        if why:
            raise Refused(f"that site is stopped or resting now ({why})", "hand the item back as it stands")
        async with _opening.setdefault(sid, asyncio.Lock()):
            held = _held.get(sid)
            if held is not None and held.host != host:
                await close_session(sid)
                held = None
            if held is None:
                try:
                    await bc._room_for_a_tab()  # the owner's rule for every tab: none while memory is short
                except bc.MemoryHeld:
                    return _refused("the page browser has no memory to spare for another tab",
                                    "wait and try once more; if it fails again, hand the item back as it stands")
                stack = contextlib.AsyncExitStack()
                await free_host(None, host)  # a page another session left unused does not hold the host
                waiting = camoufox.host_wait.set(camoufox.HOST_WAIT_SECONDS)
                try:
                    with use.by("session"):
                        driver, tab = await stack.enter_async_context(shared().tab(host))
                except Exception as exc:
                    await stack.aclose()
                    return _refused(f"the page browser could not give a tab ({str(exc)[:80]})",
                                    "wait and try once more; if it fails again, hand the item back as it stands")
                finally:
                    camoufox.host_wait.reset(waiting)
                held = _held[sid] = Held(stack, driver, tab, host)
                _arm_watch()
            held.used = clock()
            held.typed.clear()
            held.words.clear()
            held.allowed = await _owner_words(session, owner)
            try:
                async with groups.page_turn_lease(host):  # one site of a job system at a time, the night's reads too
                    went = await held.driver.navigate(held.tab, address)
            except groups.TurnTimeUp:
                return lease_held_reply(await _kind_held(session, sid, owner))
            except bc.PageUnloadable as exc:
                # a load that never finished is a site that is down: a not_found handed back for it spends no try
                await _mark_unloaded(session, owner, sid)
                return _refused(f"the page did not load ({str(exc)[:80]})", "try once more, or hand the item back")
            except Exception as exc:
                return _refused(f"the page did not load ({str(exc)[:80]})", "try once more, or hand the item back")
            out = await _landed(held, went.check)
            landed = br.host_of(out.get("url") or "") if out.get("ok") else None
            moved = bool(landed) and landed.lower() != host.lower()
            if moved and (why := await host_stops.refresh(session, owner, out["url"])):
                await _blank(held)  # a redirect onto a stopped or paused host: it is stopped, whatever was asked
                return _refused(f"the page led to a site that is stopped or resting now ({why})",
                                "hand the item back as it stands")
            if out.get("ok"):
                out.update(status=went.status, consent_accepted=went.consent)
                await _page_read(session, owner, sid)
            return out
    except Refused as why:
        return _refused(why.reason, why.how_to_fix)


async def _await_render(held: Held) -> None:
    """A page that shows next to no text right after its load is given up to `RENDER_WAIT_SECONDS` to render, inside
    the call, so the session does not ask again and again; the DOM is looked at, nothing is requested."""
    deadline = clock() + RENDER_WAIT_SECONDS
    while True:
        try:
            n = int(await held.driver.evaluate(held.tab, _TEXT_LENGTH) or 0)
        except Exception:
            return
        if n >= NEAR_EMPTY or clock() >= deadline:
            return
        await pause(RENDER_POLL_SECONDS)


@_answered
async def snapshot(session: AsyncSession, owner: str) -> dict:
    """The page as text plus numbered interactive elements, compact."""
    try:
        sid = await _gate(session, owner)
        held = await _have(sid)
        await _await_render(held)
        got = _json(await held.driver.evaluate(held.tab, _SNAPSHOT))
        if not isinstance(got, dict):
            return _refused("the page could not be read", "try again, or hand the item back")
        await _page_read(session, owner, sid)
        out = {"ok": True, "url": got.get("url"), "title": got.get("title"), "text": got.get("text"),
               "elements": [_shown(e) for e in got.get("elements") or []]}
        if more := int(got.get("more") or 0):  # a pager or a control past the first 80 is not listed: say so
            out["more"] = more
            out["next"] = (f"{more} more elements are on the page than the {ELEMENTS_MAX} listed: scroll down and take "
                           "a new snapshot to list the ones further on")
        return out
    except Refused as why:
        return _refused(why.reason, why.how_to_fix)


async def _lookup(held: Held, n: int) -> dict | None:
    return _json(await held.driver.evaluate(held.tab, _LOOKUP.replace("%N%", str(int(n)))))


async def _acted(held: Held) -> dict:
    """After a click or a pick: a load is waited out like any (a bot check, a banner), and the page's face returned."""
    check, accepted = await held.driver.settle(held.tab)
    out = await _landed(held, check)
    if out.get("ok") and accepted:
        out["consent_accepted"] = True
    return out


@_answered
async def click(session: AsyncSession, owner: str, n: int) -> dict:
    """Click element `n` of the last snapshot."""
    try:
        sid = await _gate(session, owner)
        held = await _have(sid)
        info = await _lookup(held, n)
        if why := click_refusal(info):
            return _refused(why.reason, why.how_to_fix)
        if why := await _link_leaves_to_stopped_host(session, owner, held, info):
            return _refused(why.reason, why.how_to_fix)
        await held.driver.evaluate(held.tab, _SELF.replace("%N%", str(int(n))))
        if not await held.driver.click(held.tab, f'[data-rb-n="{int(n)}"]'):
            return _refused("that element is gone from the page", "take a new snapshot")
        return await _acted(held)
    except camoufox.RowBlocked:
        return _covered()
    except Refused as why:
        return _refused(why.reason, why.how_to_fix)


@_answered
async def type_text(session: AsyncSession, owner: str, n: int, text: str) -> dict:
    """Type `text` in the search-form text box `n`; nothing is submitted."""
    try:
        sid = await _gate(session, owner)
        held = await _have(sid)
        info = await _lookup(held, n)
        if why := type_refusal(info, text, held):
            return _refused(why.reason, why.how_to_fix)
        word = interact.clean_keyword(text) or ""
        if not await held.driver.type_text(held.tab, f'[data-rb-n="{int(n)}"]', word):
            return _refused("that box is gone from the page", "take a new snapshot")
        held.typed.add(typed_key(info))
        held.words.append(word.lower())
        return {"ok": True, "typed": word, "next": "Take a snapshot: a list of suggestions may have appeared."}
    except PlaywrightTimeout:
        return _covered()
    except Refused as why:
        return _refused(why.reason, why.how_to_fix)


@_answered
async def pick(session: AsyncSession, owner: str, n: int) -> dict:
    """Pick the entry `n` of the site's own suggestion list, when it matches the words typed."""
    try:
        sid = await _gate(session, owner)
        held = await _have(sid)
        info = await _lookup(held, n)
        if why := suggestion_refusal(info, held):
            return _refused(why.reason, why.how_to_fix)
        if why := await _link_leaves_to_stopped_host(session, owner, held, info):
            return _refused(why.reason, why.how_to_fix)
        if not await held.driver.click(held.tab, f'[data-rb-n="{int(n)}"]'):
            return _refused("that suggestion is gone from the page", "take a new snapshot")
        return await _acted(held)
    except camoufox.RowBlocked:
        return _covered()
    except Refused as why:
        return _refused(why.reason, why.how_to_fix)


@_answered
async def choose(session: AsyncSession, owner: str, n: int, value: str) -> dict:
    """Set the select list (a filter or sort) `n` to the option whose value is `value`."""
    try:
        sid = await _gate(session, owner)
        held = await _have(sid)
        info = await _lookup(held, n)
        if why := select_refusal(info, value):
            return _refused(why.reason, why.how_to_fix)
        got = _json(await held.driver.evaluate(
            held.tab, _SELECT.replace("%N%", str(int(n))).replace("%VALUE%", json.dumps(value))))
        if not (isinstance(got, dict) and got.get("set")):
            return _refused("the list could not be set", "take a new snapshot")
        return await _acted(held)
    except Refused as why:
        return _refused(why.reason, why.how_to_fix)


@_answered
async def scroll(session: AsyncSession, owner: str, fraction: float | None = None) -> dict:
    """Scroll the page by `fraction` of the window (0.1 to 2), or, with none, the natural dwell a person gives."""
    try:
        sid = await _gate(session, owner)
        held = await _have(sid)
        rng = random.Random()
        at_bottom = False
        if fraction is None:
            for step, pause in natural.dwell_steps(rng, registry.natural_for(held.host)):
                if at_bottom := await held.driver.scroll(held.tab, step, rng):
                    break
                await bc.sleep(pause)
        else:
            at_bottom = await held.driver.scroll(held.tab, min(max(float(fraction), 0.1), 2.0), rng)
        return {"ok": True, "at_bottom": bool(at_bottom)}
    except Refused as why:
        return _refused(why.reason, why.how_to_fix)
    except TargetClosedError:
        raise
    except Exception as exc:
        return _refused(f"the page could not be scrolled ({str(exc)[:80]})", "take a snapshot")


@_answered
async def read_text(session: AsyncSession, owner: str) -> dict:
    """The page's whole visible text (to 30,000 characters)."""
    try:
        sid = await _gate(session, owner)
        held = await _have(sid)
        await _await_render(held)
        got = _json(await held.driver.evaluate(held.tab, _TEXT))
        if not isinstance(got, dict):
            return _refused("the page could not be read", "try again")
        text = str(got.get("text") or "")
        return {"ok": True, "url": got.get("url"), "title": got.get("title"), "text": text,
                "truncated": len(text) >= PAGE_TEXT_MAX}
    except Refused as why:
        return _refused(why.reason, why.how_to_fix)


@_answered
async def network(session: AsyncSession, owner: str) -> dict:
    """The network responses the page has had (status, kind, address), the page's data requests first: for mapping."""
    try:
        sid = await _gate(session, owner)
        held = await _have(sid)
        seen, out = set(), []
        for a in await held.driver.responses(held.tab):
            key = (a.status, a.url.split("#")[0])
            if key in seen or a.kind not in ("xhr", "fetch", "document"):
                continue
            seen.add(key)
            out.append({"status": a.status, "kind": a.kind, "url": a.url[:240]})
        out.sort(key=lambda a: a["kind"] == "document")
        return {"ok": True, "answers": out[:ANSWERS_MAX], "more": max(len(out) - ANSWERS_MAX, 0)}
    except Refused as why:
        return _refused(why.reason, why.how_to_fix)


async def close(session: AsyncSession, owner: str) -> dict:
    """Close the session's own tab. It needs no item: a session told to stop holds none, and its tab is still its to
    close (the item's hand-back closes it too, but a session ending without one left it for the idle sweep)."""
    try:
        sid = await _gate(session, owner)
    except Refused:
        sid = browser_pace._asker()
    return {"ok": True, "closed": await close_session(sid)}

