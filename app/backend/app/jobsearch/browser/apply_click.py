"""Where a listing's Apply leads, found by clicking the control (the owner, 2026-11-25).

A job board's listing often shows the address of the employer's own posting only after Apply is clicked. The owner's
rule is that nothing signs in to an employer's system or submits a resume for him; it is not that a button labelled
Apply is never pressed. So the app's code opens the listing, finds the control whose own label is Apply (a link or a
button: `is_apply_label`), presses it once with a real pointer click (as the dismiss X click of a results page is,
docs/PRD.md 48.15), reads the address the tab (or the tab it opened) lands on, and closes what it opened. It types
nothing, presses nothing else, and never presses a button that submits a form. What the address means (a posting, a
dead link, a career site, another board) is `code.source_by_code`'s to judge; this module only says where the click
went.

`click_apply(url)` is the one door (tests replace it): the listing is read in a tab of the page browser (Camoufox), one
site of a job system at a time; a board only its own browser reads is never loaded there, and an address the click
lands on that such a board owns is never read, only named."""

import json
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.jobsearch.browser import use
from app.sites import registry

#: The label of a control that is the Apply of a listing: the word alone, with now, here, today or online after it, or
#: "on the company's site" (or the employer's, site, page or website). Not Easy Apply, not "Applications", not
#: "Apply for alerts", not "Sign in to apply": the whole label must be this and nothing else.
APPLY_PATTERN = (r"^\s*apply(?:\s+(?:now|here|today|online))?"
                 r"(?:\s+(?:on|at|via|through)\s+(?:the\s+)?(?:company|employer)(?:'s|’s|s)?"
                 r"\s*(?:web\s*)?(?:site|page))?\s*$")
_LABEL = re.compile(APPLY_PATTERN, re.I)

#: How long the click waits for a landing (a new tab, or the tab's address changing), asked every `NAV_EVERY` seconds.
NAV_SECONDS, NAV_EVERY = 8.0, 1.0
#: What a landing says when the page has no Apply control.
NO_CONTROL = "the page has no Apply control"


def is_apply_label(text: str | None) -> bool:
    """Whether a control's label is the Apply of a listing (`APPLY_PATTERN`), whatever its case or spacing."""
    return bool(_LABEL.match(re.sub(r"\s+", " ", text or "")))


def _script(body: str) -> str:
    return "(() => { " + body + " })()"


#: The controls the Apply is looked for among, in the page's order; the one found is clicked by its place in this list.
CONTROLS = 'a, button, [role="button"]'
#: Finds the control (a link, a button or a button-role element, shown, whose own text or aria-label is Apply) and
#: answers `{found, label, href, index}`, its place among `CONTROLS`. It only reads the page: nothing is marked,
#: changed or overridden in it. A button that would submit a form, or an input, is never the control.
FIND_JS = _script(f"""
  const want = new RegExp({json.dumps(APPLY_PATTERN)}, 'i');
  const clean = (t) => (t || '').replace(/\\s+/g, ' ');
  const shown = (e) => {{
    const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && !e.disabled;
  }};
  const submits = (e) => e.tagName === 'BUTTON' && e.form && (e.getAttribute('type') || 'submit') === 'submit';
  const all = [...document.querySelectorAll({json.dumps(CONTROLS)})];
  const pick = all.find((e) => shown(e) && !submits(e) &&
    (want.test(clean(e.getAttribute('aria-label'))) || want.test(clean(e.innerText || e.textContent))));
  if (!pick) return JSON.stringify({{found: false}});
  return JSON.stringify({{found: true, label: clean(pick.getAttribute('aria-label') || pick.innerText),
    href: pick.tagName === 'A' ? pick.href : null, index: all.indexOf(pick)}});
""")
#: The address the tab is at.
HREF_JS = "location.href"
#: The page the tab shows: its address, the document's status and its HTML (`%d`: the most characters kept).
READ_JS = _script("""
  const n = performance.getEntriesByType('navigation')[0];
  return JSON.stringify({url: location.href, status: (n && n.responseStatus) || 0,
    html: document.documentElement.outerHTML.slice(0, %d)});
""")


@dataclass(frozen=True)
class Landing:
    """Where the click on a listing's Apply went. `clicked`: a control was found and pressed (False: none was, or the
    page browser may not load where it leads). `moved`: the tab ended somewhere else than the listing, or a tab was
    opened. `url`, `status` and `html`: the page it landed on (`html` empty when the page browser never loads the host).
    `opened`: the tabs the click opened, which the caller closes."""

    clicked: bool
    url: str = ""
    status: int = 0
    html: str = ""
    moved: bool = False
    opened: tuple[str, ...] = ()
    why: str = ""  # when nothing was clicked: the reason in a few words
    check: bool = False  # nothing was clicked: the listing's own load showed a bot check that stayed (status 403)
    thin: bool = False  # nothing was clicked: the listing did not show a whole page (blank, or too little text), so
    #                     "no Apply control" is no word on it; when set, `status` is the listing's own load status


def _same(url: str) -> str:
    parts = urlsplit(url or "")
    return f"{(parts.hostname or '').lower().removeprefix('www.')}{parts.path.rstrip('/')}?{parts.query}".rstrip("?")


async def _in_camoufox(url: str) -> Landing:
    with use.by("launch"):  # the page browser's use is counted as Launch's (`browser/use.py`)
        return await _press_in_camoufox(url)


async def _press_in_camoufox(url: str) -> Landing:
    """The listing in a tab of the page browser, its Apply pressed with the driver's real click."""
    from app.jobsearch.browser import camoufox
    from app.jobsearch.browser import code as bc
    from app.jobsearch.browser.reader import host_of

    async with camoufox.shared().tab(host_of(url) or url) as (driver, tab):
        went = await driver.navigate(tab, url)
        # the listing is judged as `code._in_tab` judges any load: a bot check that stays is a refusal, one that cleared
        # by itself is none, and a page that has not drawn is waited for before it is asked for its Apply
        status = int(went.status or 0)
        if went.check == camoufox.STAYS:
            return Landing(False, status=status if status in (429, 999) else 403, check=True,
                           why="the listing showed a bot check")
        if went.check == camoufox.CLEARED and status in (401, 403, 429):
            status = 0
        await bc.sleep(bc.SETTLE_SECONDS)
        shown = 0
        for _ in range(int(bc.FILL_SECONDS / bc.FILL_EVERY)):
            try:
                with camoufox.running(tab, "wait for the page's text (text length)"):
                    shown = int(await driver.evaluate(tab, bc._TEXT_LENGTH) or 0)
            except (TypeError, ValueError):
                shown = 0
            if shown >= bc.FILL_CHARS:
                break
            await bc.sleep(bc.FILL_EVERY)
        with camoufox.running(tab, "find the Apply control"):
            found = json.loads(await driver.evaluate(tab, FIND_JS) or "{}")
        if not found.get("found"):
            return Landing(False, status=status, why=NO_CONTROL, thin=shown < bc.FILL_CHARS)
        if found.get("href") and registry.own_browser(found["href"]):
            return Landing(False, why="its Apply leads to a site only its own browser loads")
        start = str(await driver.evaluate(tab, HREF_JS) or url)
        before = list(tab.context.pages)
        with camoufox.running(tab, "press the Apply control"):
            try:
                if not await driver.click_nth(tab, CONTROLS, int(found.get("index", -1))):
                    return Landing(False, why="the Apply control could not be pressed")
            except camoufox.RowBlocked:  # a pop-up kept the click off it, after Escape and one more try
                return Landing(False, why="the Apply control stayed covered by a pop-up")
        landed, opened = tab, []
        for _ in range(max(1, int(NAV_SECONDS / NAV_EVERY))):
            await bc.sleep(NAV_EVERY)
            new = [p for p in tab.context.pages if p not in before]
            if new:
                landed, opened = new[0], new
                break
            if _same(str(await driver.evaluate(tab, HREF_JS) or "")) != _same(start):
                break
        try:
            here = str(await driver.evaluate(landed, HREF_JS) or start)
            moved = landed is not tab or _same(here) != _same(start)
            if not moved:
                return Landing(True, start, 0, "", False)
            if registry.own_browser(here):  # named, never loaded or read
                return Landing(True, here, 0, "", True)
            for _ in range(int(bc.FILL_SECONDS)):  # wait for the landing to load
                if await driver.evaluate(landed, "document.readyState") == "complete":
                    break
                await bc.sleep(NAV_EVERY)
            await bc.sleep(bc.SETTLE_SECONDS)
            read = json.loads(str(await driver.evaluate(landed, READ_JS % bc.PAGE_MAX_CHARS) or "{}"))
            return Landing(True, str(read.get("url") or here), int(read.get("status") or 0),
                           str(read.get("html") or ""), True)
        finally:
            for page in opened:
                try:
                    await page.close()
                except Exception:  # a tab that is already gone
                    pass


async def click_apply(url: str) -> Landing:
    """Open the listing at `url` in the page browser, press its Apply control once and say where it led (tests replace
    this); one site of a job system at a time (`groups.page_turn_lease`). Raises `code.BrowserUnavailable` when the
    browser cannot be had or the board is one only its own browser reads, and `code.LeaseHeld` when the turn did not
    come."""
    from app.jobsearch.browser import code as bc
    from app.jobsearch.browser.reader import host_of
    from app.jobsearch.fetch import groups

    if registry.own_browser(url):
        raise bc.BrowserUnavailable("a page of a board only its own browser reads: the page browser does not load it")
    try:
        async with groups.page_turn_lease(host_of(url)):
            return await _in_camoufox(url)
    except groups.TurnTimeUp as late:
        raise bc.LeaseHeld(f"the page could not be loaded now: {late}") from None
