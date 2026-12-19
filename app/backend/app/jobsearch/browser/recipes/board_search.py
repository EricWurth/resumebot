"""One posting found through its board's own search (the owner, 2026-12-06, on a careers system whose stored posting
links are saved searches that never open to the posting: "Yes." to "open the employer's board and search for it the way
a person would").

A stored link that is a saved search on a careers home (`posting_link.search_state`) opens the careers home and not the
posting, whatever its query says, so it is never opened cold. The read does what a person does instead, with the page
recipe of the board's site: the careers home is opened (the link with its search left off), the owner's own title
words (`terms`, the target-title groups of the profile, the ones the role's title holds first) are typed once in the
site's own search box, the results are looked at, and the row whose title is the role's title (and whose number is
the saved search's, when the row shows one) is opened by a click on its own link, scrolled as a person scrolls, and its
text read.

**The form rule holds.** Nothing is typed but the owner's words in the site's own search box: never the posting's
title as the posting names it, never a requisition number. Nothing is clicked but the matching row's link (and the
cookie banner's accept option, which the page browser clicks as a page loads). Natural pace (`turn()` before the load),
the page browser alone, no sign-in, no apply, no CAPTCHA, and a refusal ends the read as it does anywhere.

**A board whose search control has no text box** (the recipe's `search` control is not an input that takes text) is
searched with no words typed: its own search button is clicked and the results are paged (`recipe.next`) for the
row, within the time box (2.57.1).

**No match settles once.** When every search shows rows (paged through, a typed search's too, as far as `PAGES_MOST`)
and none is this posting, the posting is gone from the board (a person who cannot find a job on its employer's board
takes it as closed): the result is `gone`, with that said, and the item is settled; it is not read again every night. A
search box that is not there, or a recipe with no results or text element, is no answer about the posting (None: a
session is given the steps instead, `items._offer`). So is a results page that never drew in every search, a later page
of results that did not draw, and a click that missed the row: none of them says the posting is closed, so each is read
another night (2.58.1, the owner, 2026-12-07).

Services flush; nothing here holds a transaction."""

import logging
import random
from typing import Any
from urllib.parse import urlsplit

from app.jobsearch.browser import camoufox, top_of_page
from app.jobsearch.browser import code as bc
from app.jobsearch.browser.recipes import interact as recipe_interact
from app.jobsearch.browser.recipes import page_run, person
from app.jobsearch.fetch import bot_checks, natural, polite
from app.jobsearch.gating import title_screen
from app.jobsearch.gating.place_screen import PlaceScreen
from app.jobsearch.postings import this_posting
from app.sites import skills

log = logging.getLogger(__name__)

#: The most searches one posting is looked for with (the owner's title words, each once): the first that finds the
#: row ends it. A property of the program, not a setting.
SEARCHES_MOST = 2
#: The most results pages one blank search is paged through for the row (the time box ends it sooner).
PAGES_MOST = 25
#: The note of a posting the board's own search does not show.
NOT_ON_BOARD = "the board's own search for the owner's title words shows no row that is this posting"


def terms_for(title: str | None, terms: list[str]) -> list[str]:
    """The owner's title words to type for a role, at most `SEARCHES_MOST`: the target-title groups the role's own title
    holds a word of first (`title_screen`), then the others, each once. Empty when the owner has none."""
    held = [t for t in terms if t and title_screen.passes(title, title_screen.meaningful([t]))
            and title_screen.meaningful([t])]
    rest = [t for t in terms if t and t not in held]
    return (held + rest)[:SEARCHES_MOST]


def match(rows: list[dict], title: str | None, number: str = "") -> dict | None:
    """The result row that is this posting: its title is the role's (`this_posting.is_title` either way round, so a row
    with a tag of its own still counts). Of several rows with that title, the one whose own id is the saved search's
    number; with none such, none (another posting of the same title is never read for this one). A single row of the
    title is the posting, whatever id it shows: the board's id and a requisition number are not the same thing. None
    when no row is."""
    if not title:
        return None
    titled = [r for r in rows if r.get("title") and (this_posting.is_title(title, r["title"])
                                                      or this_posting.is_title(r["title"], title))]
    said = " ".join(number.split()).lower()
    by_id = [r for r in titled if said and r.get("job_id") and said == str(r["job_id"]).strip().lower()]
    if by_id:
        return by_id[0]
    return titled[0] if len(titled) == 1 else None


async def read(recipe: skills.PageRecipe, home: str, terms: list[str], *, title: str | None, number: str = "",
               turn=None, rng: random.Random | None = None, place_screen: PlaceScreen | None = None) -> dict | None:
    """The posting by its board's own search. {text, raw} when the row was found and read, {gone} when the search shows
    no row that is this posting, None when the recipe or page cannot do it (no search box, results or text element, or
    no title or words to search, a results page that did not draw or a click that missed the row). With a
    `place_screen`, a row whose page names a clear mismatch place at its top is not scrolled or read: {place_out}.
    Raises `polite.Refused` on a refusal, `skills.SkillError` when the search box cannot be used, and
    `BrowserUnavailable` when the page browser is not there."""
    rng = rng or random.Random()
    words = [w for w in (recipe_interact.clean_keyword(x) for x in terms_for(title, terms)) if w]
    if not (recipe.search and recipe.links and recipe.text and title and polite.public_url(home)
            and page_run.on_careers_host(home, recipe.url)):
        return None
    host = urlsplit(home).hostname or ""
    fetch = polite.make()
    try:
        if turn is not None:
            await turn()
        async with page_run.one_tab_for(home), page_run.tab(url=home) as t:
            t.statuses = recipe_interact.BLOCKED_STATUSES
            if (status := await t.go(home)) is not None:  # a refusal or a bot check on the careers home itself
                raise await person._refuse(fetch, t, home, status)
            try:
                await person.await_box(t, recipe)
            except page_run.NotBegun as why:  # the page drew nothing: it says nothing of the posting, read again later
                log.info("board search: no word on the posting (%s)", why)
                return None
            if await t.value(_typable(recipe.search)) is not True:
                # the search control takes no text (no text box): the site's own search is run with nothing typed
                try:
                    row = await _find_unsearched(fetch, t, recipe, title, number, host, rng)
                except _Unsure as why:  # a timeout, the cap or an empty page says nothing of the posting: read again
                    log.info("board search: no word on the posting (%s)", why)
                    return None
            elif not words:
                return None
            else:
                visit = person.Visit()
                row = None
                listed = False
                for number_of, word in enumerate(words):
                    if number_of:
                        await person._pause(person.BETWEEN_SEARCHES, rng)
                    rows = await person._search(fetch, t, recipe, word, host, rng, None, visit)
                    if not rows:  # no row: a search the site has no answer to, or a page that never drew
                        continue
                    listed = True
                    try:
                        row = await _page_through(fetch, t, recipe, title, number, host, rng, rows)
                    except _Unsure as why:  # a later page that did not draw says nothing of the posting
                        log.info("board search: no word on the posting (%s)", why)
                        return None
                    if row is not None:
                        break
                if row is None and not listed:
                    return None  # no search showed a row (a slow draw, a quiet limit): no word on the posting
            if row is None:
                return {"gone": NOT_ON_BOARD}
            return await _open(fetch, t, recipe, row, host, rng, place_screen)
    finally:
        await fetch.close()


class _Unsure(Exception):
    """The results say nothing of the posting (they did not draw, were empty, or the page cap ended the look)."""


def _typable(selector: str) -> str:
    """Whether the search control is a text box (the door's own test for what takes text: an input of type text or
    search, or a combobox)."""
    return page_run._script(
        "typable", [selector],
        "let el = null; try { el = document.querySelector(A[0]); } catch (e) {} if (!el) return JSON.stringify(false); "
        "const kind = (el.getAttribute('type') || '').toLowerCase(); "
        "return JSON.stringify((el.tagName === 'INPUT' && ['', 'text', 'search'].includes(kind)) "
        "|| el.getAttribute('role') === 'combobox');")


async def _find_unsearched(fetch, t: page_run.Tab, recipe: skills.PageRecipe, title: str | None, number: str,
                           host: str, rng: random.Random) -> dict | None:
    """The row of this posting on a board whose search control has no text box: the site's own search is run with
    nothing typed (a click on its own search button, the recipe's `submit` or else its search control), and the
    results are looked through page by page, as the one-visit read pages them (`recipe.next`), until a row is this
    posting or the results are exhausted. The only clicks are the search button and the results' own next control."""
    backend: Any = t.backend
    driver, page = backend.driver, backend.page
    t.stop(host)
    if not await driver.click(page, recipe.submit or recipe.search):
        raise skills.SkillError("the search button on the board's page is not there any more")
    check, _banner = await driver.settle(page)
    await person._looked(fetch, t, recipe.url, host, check)
    if not await t.wait_for(recipe.links):
        raise _Unsure("the results did not draw")
    await person._pause(natural.RESULTS_LOOK_SECONDS, rng)  # looked at as every results page is (2.58.1)
    rows = await person._rows(t, recipe)
    if not rows:
        raise _Unsure("the results page was empty")
    return await _page_through(fetch, t, recipe, title, number, host, rng, rows)


async def _page_through(fetch, t: page_run.Tab, recipe: skills.PageRecipe, title: str | None, number: str, host: str,
                        rng: random.Random, rows: list[dict]) -> dict | None:
    """The row of this posting among the results, `rows` being the page shown now and the next pages those the site's
    own next control (`recipe.next`) shows, at most `PAGES_MOST` of them; None when the results run out with no such
    row. Raises `_Unsure` when a later page did not draw or the cap ended the look first. The only click is the next
    control."""
    backend: Any = t.backend
    driver, page = backend.driver, backend.page
    for _page in range(PAGES_MOST):
        if row := match(rows, title, number):
            return row
        if not recipe.next or not await t.value(page_run.has(recipe.next)):
            return None
        t.stop(host)
        clicked = await t.value(page_run.click(recipe.next))
        if not (isinstance(clicked, dict) and clicked.get("clicked")):
            return None
        check, _banner = await driver.settle(page)
        await person._looked(fetch, t, recipe.url, host, check)
        if not await t.wait_for(recipe.links):
            raise _Unsure("a later page of results did not draw")
        await person._pause(natural.RESULTS_LOOK_SECONDS, rng)
        rows = await person._rows(t, recipe)
    raise _Unsure("the page cap was reached before the results ran out")


async def _open(fetch, t: page_run.Tab, recipe: skills.PageRecipe, row: dict, host: str, rng: random.Random,
                place_screen: PlaceScreen | None = None) -> dict | None:
    """The found row opened by a click on its own link and read: {text, raw}, {gone} for a bare 403, {place_out} when
    the page names a clear mismatch place at its top, None when the page holds no whole text or the click missed the
    row (read another night)."""
    backend: Any = t.backend
    driver, page = backend.driver, backend.page
    assert recipe.text is not None
    t.stop(host)
    try:  # the row's own link, clicked for real; nothing is written into the page
        if not await driver.click_row(page, recipe.links, row["href"]):
            return None  # the row is not on the page any more: no word on the posting, read another night
    except camoufox.RowBlocked as blocked:  # a pop-up kept the click off the row: read another night
        log.info("board search: the row's click stayed blocked (%s)", blocked)
        return None
    check, _banner = await driver.settle(page)
    if check == camoufox.STAYS:
        raise await person._refuse(fetch, t, row["href"], page_run.CHALLENGE_STATUSES[0], via=bot_checks.RECIPE)
    if (status := t.stop(host)) is not None:
        if status == 403:  # a bare 403 on one posting's own page is that posting gone, counted against nothing
            here = await recipe_interact.snapshot(t.tools, t.sid)
            if gone := polite.posting_gone(row["href"], status, here.html if here is not None else None):
                return {"gone": gone}
        raise await person._refuse(fetch, t, row["href"], status)
    if not await t.wait_for(recipe.text):
        return None
    if place_screen is not None and (out := await top_of_page.read(driver, page, place_screen, camoufox.running)):
        return {"place_out": out, "url": row["href"]}  # the place at the top of the page: read no further
    await t.backend.scroll(bc.sleep)  # read as a person reads: the wheel in small steps, no click
    got = await t.value(page_run.text_of(recipe.text))
    text = (got.get("text") if isinstance(got, dict) else "") or ""
    html = await t.value(page_run._HTML)
    if len(text) < page_run.TEXT_MIN:
        return None
    raw = str(html.get("html") or "") if isinstance(html, dict) else ""
    return {"text": text, "raw": raw.encode("utf-8"), "url": row["href"]}
