"""A board read the way a person reads a career site (the owner, 2026-11-29: "I want our requests to be normal ass
traffic for loading a website. nothing shady. no extra probing. no extra side requests to confirm anything."; "Here is
your test: Are you doing anything that I wouldn't do? If so, stop it. Think like a human."; "Just try to load a career
site and open a posting."). Eight person-like visits that day to boards whose feed had refused the app that week all
worked, and the pages' own data calls answered 200 forty times of forty; the app's own feed reads of the same boards
drew a 429 on their first requests every night. This is that visit, in the page browser (Camoufox, the one profile,
visible), for a board the owner marked (`postings/person_read.py`).

**The visit.** One tab, one page at a time: the board's address is opened; for each of the owner's target-title groups
(at most `SEARCHES_MOST`) the words are typed in the site's own search box at a person's typing speed and Enter is
pressed; the results are looked at for a few seconds; of the rows whose titles pass the title screen and whose posting
the index holds no text of, at most `NEW_MOST` postings a board a night are opened by a real click on the row's own
title link, scrolled in small wheel steps for 20 to 40 seconds, read, and left by the browser's own Back. Every row the
results listed comes back, the opened ones with their text, as the listing read stores them (a posting's id and address
as the feed gives them: `shape`).

**What it never does.** It makes no request of its own: the pages the browser loads, and what those pages ask for
themselves, are all there is. No feed request, no lookup, and no robots.txt (the owner, 2026-11-30: "I only want
robots.txt to be read if we are
using the API. IF we are using the browser we are just automating a user driven workflow and driving on behalf of the
user; we are not crawling their site or scraping it. We are job hunting."). Nothing is typed but the owner's words in
the site's own search box; nothing is clicked but a
result's title link and the cookie banner's accepting control (the page browser does that as a page loads). No Referer
or Origin is made up, no header or fingerprint is set. A refusal (a document answered 401, 403 or 429, any request of
the board's own host answered 429, or a bot check still there after the page browser's 30-second wait with no click)
ends the board for the night at once: it is recorded as a refusal under the existing rules
(`host_stops.record_fetch_refusal`) and nothing is asked again. A bare 403 on one posting's own page is that posting
gone, as it is anywhere (`polite.posting_gone`).

Services flush; nothing here holds a transaction (the index is asked, in sessions of its own, before a tab opens)."""

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from app import night_log
from app import settings as app_settings
from app.jobsearch.browser import camoufox, top_of_page
from app.jobsearch.browser import code as bc
from app.jobsearch.browser.recipes import interact as recipe_interact
from app.jobsearch.browser.recipes import page_run, tab_backend
from app.jobsearch.fetch import bot_checks, host_stops, polite
from app.jobsearch.fetch.polite import Fetcher, Refused
from app.jobsearch.gating import title_screen
from app.jobsearch.gating.place_screen import PlaceScreen
from app.jobsearch.postings import board_log
from app.jobsearch.postings import dates as posted_dates
from app.sites import skills
from app.timeutil import utc_now

log = logging.getLogger(__name__)

#: The most searches and the most new postings opened a board a night ("about 4" and "about 5": a person's visit). The
#: pauses, in seconds, drawn for each: after typing and before Enter, to look at the results before choosing one, on a
#: posting's page (scrolling included), after Back, and between two searches.
#: How many more waits of `page_run.FIND_SECONDS` a search box that has not drawn is given before the page is called
#: unloaded or changed (12-12: a page browser under load drew the box late on 37 of 51 boards). Inside the time box.
BOX_LATE_WAITS = 3
SEARCHES_MOST = 4
NEW_MOST = 5
TYPED_PAUSE = (0.6, 1.8)
LOOK_PAUSE = (3.0, 8.0)
ON_PAGE = (20.0, 40.0)
BACK_PAUSE = (2.0, 5.0)
BETWEEN_SEARCHES = (4.0, 10.0)
#: The most seconds one call to the browser (typing a search, Enter, a click, the settle after a load, Back, the look at
#: a page's top) gets, and the most seconds a whole visit gets. A call or a visit past its bound ends the visit as a
#: site that did not answer: the rows it has are kept, its tab is closed and its lease given back, and it counts as no
#: refusal, no rest and no try (2026-12-16: one visit's calls after `board.page_date` never returned, and it held its
#: job system's lease for 3 h 34 min). Properties of the program, not settings.
STEP_SECONDS = 120.0
VISIT_SECONDS = 1800.0

@dataclass
class Visit:
    """What the visit found: every row the results listed (each as `page_run._kept` made it, the opened ones with their
    `text`), how many searches were run and postings opened, and what the site said of how many it found."""

    rows: list[dict] = field(default_factory=list)
    searches: int = 0
    opened: int = 0
    found: list[str] = field(default_factory=list)
    off: str | None = None
    #: Rows the results listed whose place the owner's place rule clearly rules out: listed, never opened.
    outside: int = 0
    #: The owner's place rule, for the place a posting's own page names at its top (2.58.1: a clear mismatch ends the
    #: read of that page before it is scrolled).
    place_screen: PlaceScreen | None = None
    #: The refusal that ended the visit after rows were listed (2.58.1): the rows and texts so far come back with it and
    #: the caller counts the refusal as it counts any (the stop itself is recorded already, `_refuse`).
    refusal: Refused | None = None
    #: The job system's group, for the one debug line each opened page writes (`_dated`).
    group: str = ""


async def _refuse(fetch: Fetcher, t: page_run.Tab, url: str, status: int, via: str | None = None) -> Exception:
    """The board is refused: the stop is recorded under the existing rules (the first refusal pauses the board, the
    second stops it) and the error that ends the visit is returned. Nothing is asked again. `via`: the refusal was a bot
    check the page browser waited out and that stayed, so it is recorded as one (`bot_checks`)."""
    final = t.refused_at or url
    host = urlsplit(final).hostname or urlsplit(url).hostname or ""
    if hasattr(fetch, "refused_hosts"):
        fetch.refused_hosts.add(host_stops.scope_key(final))
    await host_stops.record_fetch_refusal(final, status, f"{host} showed a bot check" if via else None, via)
    if not via:
        return Refused(f"{host} answered {status}")
    # the status is named only when the page really answered it: a check that stayed on a 200 page is recorded as 202,
    # which the site never said (found 2026-12-01)
    heard = any(r.get("status") == status and not r.get("assumed") for r in t.backend.requests())
    return Refused(f"{host} showed a bot check (answered {status})" if heard else f"{host} showed a bot check")


async def _looked(fetch: Fetcher, t: page_run.Tab, url: str, host: str, check: str | None = None) -> None:
    """After a click or a Back led to a page: a refusal ends the visit (`_refuse`)."""
    if check == camoufox.STAYS:
        raise await _refuse(fetch, t, url, page_run.CHALLENGE_STATUSES[0], via=bot_checks.RECIPE)
    if (status := t.stop(host)) is not None:
        raise await _refuse(fetch, t, url, status)


def _own_place(row: dict) -> str | None:
    return row.get("location")


async def _bounded[T](step: Awaitable[T], what: str) -> T:
    """Await one call to the browser for no longer than `STEP_SECONDS`; `tab_backend.StepTimeout` when it did not answer
    (the call is cancelled). Its own exceptions go on."""
    try:
        return await asyncio.wait_for(step, STEP_SECONDS)
    except TimeoutError:
        raise tab_backend.StepTimeout(
            f"the page browser did not answer {what} within {STEP_SECONDS:g} seconds") from None


async def _pause(span: tuple[float, float], rng: random.Random) -> None:
    await bc.sleep(rng.uniform(*span))


async def _rows(t: page_run.Tab, recipe: skills.PageRecipe) -> list[dict]:
    got = await t.value(page_run.rows_of(recipe.links, recipe.row, recipe.location, recipe.company, recipe.job_id))
    kept = (page_run._kept(raw, recipe.url) for raw in got if isinstance(raw, dict)) if isinstance(got, list) else ()
    return [row for row in kept if row is not None]


async def await_box(t: page_run.Tab, recipe: skills.PageRecipe) -> None:
    """The site's search box is on the page: waited for, then once more for a longer bounded time (a page that draws
    late is not a changed shape). Still absent: a page that drew no text at all is a page that could not be loaded, like
    a site that is down (the owner, 2026-12-08), so `page_run.NotBegun`: no try spent, nothing closed, read on a later
    day; a page that drew other content is a changed shape, `skills.SkillError`."""
    assert recipe.search is not None
    for _ in range(1 + BOX_LATE_WAITS):
        if await t.wait_for(recipe.search):
            return
    seen = await t.value(page_run.page_look())
    seen = seen if isinstance(seen, dict) else {}
    if app_settings.settings.debug:
        log.info("person read: the search box is missing at %s (title %r): %r", seen.get("url"), seen.get("title"),
                 str(seen.get("text") or "")[:200])
    if not str(seen.get("text") or "").strip():
        raise page_run.NotBegun("the board's page drew nothing, so it could not be loaded")
    raise skills.SkillError("the search box on the board's page is not there any more")


async def _search(fetch: Fetcher, t: page_run.Tab, recipe: skills.PageRecipe, term: str, host: str,
                  rng: random.Random, count: str | None, visit: Visit) -> list[dict]:
    """One search as a person makes it: the words typed in the site's own box, Enter, the results waited for and looked
    at. The rows listed (empty when the site found none)."""
    backend: Any = t.backend
    driver, page = backend.driver, backend.page
    assert recipe.search is not None
    await await_box(t, recipe)
    if await page_run.shows_password(t):  # the page turned into a sign-in page since the recording: nothing is typed
        raise skills.SkillError("the page shows a password field: a sign-in page, nothing is typed")
    if not await _bounded(driver.type_text(page, recipe.search, term, rng), "the typing of a search"):
        raise skills.SkillError("the search box could not be typed in")
    await _pause(TYPED_PAUSE, rng)
    t.stop(host)  # what was asked so far is behind us: only the search's own answers count
    await _bounded(page.keyboard.press("Enter"), "Enter")
    check, _banner = await _bounded(driver.settle(page), "the settle after a search")
    await _looked(fetch, t, recipe.url, host, check)
    visit.searches += 1
    if not await t.wait_for(recipe.links):
        return []
    if count:
        said = await t.value(page_run.text_of(count))
        if isinstance(said, dict) and said.get("text"):
            visit.found.append(f"{term}: {' '.join(str(said['text']).split())[:40]}")
    await _pause(LOOK_PAUSE, rng)
    return await _rows(t, recipe)


async def _open(fetch: Fetcher, t: page_run.Tab, recipe: skills.PageRecipe, row: dict, host: str, rng: random.Random,
                visit: Visit) -> bool:
    """Open one result as a person does: a click on its title link, the page read for 20 to 40 seconds with the wheel,
    then Back to the results. False when the results are not on the page again (the rest of this search's rows are
left)."""
    backend: Any = t.backend
    driver, page = backend.driver, backend.page
    assert recipe.text is not None
    t.stop(host)
    try:  # the row's own link, found by its address and clicked for real; nothing is written into the page
        if not await _bounded(driver.click_row(page, recipe.links, row["href"]), "the click on a row"):
            return True  # the row is not on the page any more: another is taken
    except camoufox.RowBlocked as blocked:  # a pop-up kept the click off it: given up for tonight, read another night
        log.info("person read: the row is given up for tonight, a click on it stayed blocked (%s)", blocked)
        return True
    visit.opened += 1
    check, _banner = await _bounded(driver.settle(page), "the settle after a click")
    if check == camoufox.STAYS:
        raise await _refuse(fetch, t, row["href"], page_run.CHALLENGE_STATUSES[0], via=bot_checks.RECIPE)
    if (status := t.stop(host)) is not None:
        if status == 403:  # a bare 403 on one posting's own page is that posting gone, counted against nothing
            here = await recipe_interact.snapshot(t.tools, t.sid)
            if polite.posting_gone(row["href"], status, here.html if here is not None else None):
                return await _back(fetch, t, recipe, host, rng)
        raise await _refuse(fetch, t, row["href"], status)
    started = time.monotonic()
    if await t.wait_for(recipe.text):
        # the page's own data, asked once
        top = await _bounded(top_of_page.look(driver, page, camoufox.running), "the look at the page's top")
        _dated(row, top, visit)
        if visit.place_screen is not None and (out := top_of_page.place_out(top, visit.place_screen)):
            # the place at the top of the page is a clear mismatch with the owner's rule: the read ends there, nothing
            # scrolled, and the place the page names goes on the row for the intake gate (2.58.1)
            row["location"] = out.get("location") or row.get("location")
            return await _back(fetch, t, recipe, host, rng)
        await t.backend.scroll(bc.sleep)  # read as a person reads: the wheel in small steps, no click
        await bc.sleep(max(0.0, rng.uniform(*ON_PAGE) - (time.monotonic() - started)))
        got = await t.value(page_run.text_of(recipe.text))
        text = (got.get("text") if isinstance(got, dict) else "") or ""
        if len(text) >= page_run.TEXT_MIN:
            row["text"] = text
            if not row.get("posted") and (said := posted_dates.day_of(text, utc_now())):  # "posted on 11/20/2026"
                row["posted"] = said.isoformat()
        if (status := t.stop(host)) is not None:
            raise await _refuse(fetch, t, row["href"], status)
    return await _back(fetch, t, recipe, host, rng)


def _dated(row: dict, top: top_of_page.Top | None, visit: Visit) -> None:
    """The day the opened page says the posting was posted, on the row: the `datePosted` of the job posting it embeds,
    else the date words of the first lines of its text (a relative day counts from the read). Nothing is put on the row
    when the page says none: a day is never invented. One debug line says what the page held, so a job system whose
    pages hold no date shows it."""
    posted = top.posted if top is not None else None
    words = None
    if top is not None and not posted:
        words = posted_dates.day_of("\n".join(top.head.splitlines()[:posted_dates.HEADER_LINES]), utc_now())
    if posted or words:
        row["posted"] = posted or words.isoformat()  # type: ignore[union-attr]
    if night_log.debug_on():
        board_log.write(logging.INFO, "board.page_date", group=visit.group,
                        block=board_log.num(int(bool(top and top.block))), date_posted=board_log.num(int(bool(posted))),
                        head_words=board_log.num(int(bool(words))))


async def _back(fetch: Fetcher, t: page_run.Tab, recipe: skills.PageRecipe, host: str, rng: random.Random) -> bool:
    """The browser's own Back, as a person leaves a posting; whether the results are on the page again."""
    backend: Any = t.backend
    await _bounded(backend.page.go_back(wait_until="load"), "Back")
    await _pause(BACK_PAUSE, rng)
    await _looked(fetch, t, recipe.url, host)
    return await t.wait_for(recipe.links)


async def read(recipe: skills.PageRecipe, terms: list[str], *, fetch: Fetcher, title_words: frozenset[str],
               known_text: Callable[[list[str]], Awaitable[set[str]]], ext_id_of: Callable[[dict], str | None],
               count: str | None = None, rng: random.Random | None = None, employer8: str = "",
               group: str = "", place_screen: PlaceScreen | None = None,
               place_of_row: Callable[[dict], str | None] | None = None) -> Visit:
    """Read the board the way a person does (the module's words). `terms` are the owner's, one for each target-title
    group; `known_text` says which posting ids the index holds the text of (asked with no tab open), and `ext_id_of`
gives     a row the id the index knows it by. Raises `Refused` for a refusal (robots.txt is never consulted),
    `skills.SkillError` when the page is not the shape the visit needs, `page_run.NotBegun` when the night's time is out
    before the browser's turn comes, and `BrowserUnavailable` when the page browser is not there."""
    rng = rng or random.Random()
    host = urlsplit(recipe.url).hostname or ""
    words = [w for w in (recipe_interact.clean_keyword(x) for x in terms) if w][:SEARCHES_MOST]
    visit = Visit(place_screen=place_screen, group=group)
    if not recipe.search or not recipe.text or not words:
        return visit
    limit = asyncio.timeout(None)  # started once the tab is open: the wait for the browser's turn is no visit time
    cut = ""
    try:
        try:
            async with limit:
                return await _read(recipe, words, host, fetch=fetch, title_words=title_words, known_text=known_text,
                                   ext_id_of=ext_id_of, count=count, rng=rng, visit=visit, place_screen=place_screen,
                                   place_of_row=place_of_row, employer8=employer8, group=group, limit=limit)
        except tab_backend.StepTimeout as exc:
            cut = str(exc)
        except TimeoutError:
            if not limit.expired():
                raise
            cut = f"the visit did not finish within {VISIT_SECONDS:g} seconds"
        # A call that never answered, or a visit that ran past its time (2026-12-16): the tab is closed and the lease
        # given back (the unwinding did both), and it is no refusal, rest or try. With rows listed they are stored and
        # the visit says why it ended; with none it was not begun, as a page that cannot be loaded is.
        log.warning("person read: %s; the visit ends with %d row(s) listed", cut, len(visit.rows))
        if not visit.rows:
            raise page_run.NotBegun(cut)
        visit.off = visit.off or cut[:200]
        return visit
    except Refused as exc:
        if not visit.rows:
            raise
        # A refusal after rows were listed (2.58.1; the owner, 2026-12-07): the stop is recorded, the rows and the texts
        # read before it come back with the refusal told, so they are stored and the same postings are not opened again
        # after the pause.
        visit.refusal = exc
        visit.off = visit.off or f"refused: {exc}"[:200]
        return visit
    finally:  # one `board.visit` line for the visit, whatever ended it (a line that fails is dropped)
        try:
            board_log.write(logging.INFO, "board.visit", employer8=employer8, host=host, group=group,
                            title_words=board_log.num(len(title_words)), searches=board_log.num(visit.searches),
                            listed=board_log.num(len(visit.rows)), opened=board_log.num(visit.opened),
                            outside=board_log.num(visit.outside),
                            ended_by=visit.off or "complete")
        except Exception:
            log.debug("the visit's line was not written", exc_info=True)


def _search_line(employer8: str, host: str, group: str, number: int, words: str, **counts: int) -> None:
    """One `board.visit.search` line for the search just typed (engine log only: which words found or opened what). A
    line that fails is dropped."""
    try:
        board_log.write(logging.INFO, "board.visit.search", employer8=employer8, host=host, group=group,
                        number=board_log.num(number), words=words,
                        **{k: board_log.num(v) for k, v in counts.items()})
    except Exception:
        log.debug("a search's line was not written", exc_info=True)


async def _read(recipe: skills.PageRecipe, words: list[str], host: str, *, fetch: Fetcher,
                title_words: frozenset[str], known_text: Callable[[list[str]], Awaitable[set[str]]],
                ext_id_of: Callable[[dict], str | None], count: str | None, rng: random.Random,
                visit: Visit, place_screen: PlaceScreen | None = None,
                place_of_row: Callable[[dict], str | None] | None = None, employer8: str = "",
                group: str = "", limit: asyncio.Timeout | None = None) -> Visit:
    """The visit's work (`read`), with the visit it fills given. `limit` is the visit's clock: it starts when the tab
    is open (the browser's turn and the host's tab are waits for another's visit, not this one's time)."""
    async with page_run._turn_at_the_browser(fetch) as turn:
        async with page_run.tab(url=recipe.url) as t:
            if limit is not None:
                limit.reschedule(asyncio.get_running_loop().time() + VISIT_SECONDS)
            t.statuses = recipe_interact.BLOCKED_STATUSES
            if (status := await t.go(recipe.url)) is not None:  # a refusal or a bot check on the board's own page
                raise await _refuse(fetch, t, recipe.url, status)
            tried: set[str] = set()
            for number, word in enumerate(words):
                if polite.timeup(fetch):
                    visit.off = "the night's time ran out"
                    break
                if number:
                    await _pause(BETWEEN_SEARCHES, rng)
                listed = await _search(fetch, t, recipe, word, host, rng, count, visit)
                fresh = [r for r in listed if r["href"] not in tried]
                tried.update(r["href"] for r in fresh)
                visit.rows.extend(fresh)
                opened_before, outside_before = visit.opened, visit.outside
                survivors = [r for r in fresh if title_screen.passes(r.get("title"), title_words)]
                if place_screen is not None:  # a row whose place the owner's rule clearly rules out is never opened
                    placed = [r for r in survivors
                              if not place_screen.fails((place_of_row or _own_place)(r), None)]
                    visit.outside += len(survivors) - len(placed)
                    survivors = placed
                ids = {id(r): ext_id_of(r) for r in survivors}
                known = await known_text([i for i in ids.values() if i])
                todo = [r for r in survivors if ids[id(r)] not in known]
                for row in todo:
                    if visit.opened >= NEW_MOST or polite.timeup(fetch):
                        break
                    if visit.opened:
                        # a read of one posting waiting for the browser has its turn between two tabs; the turn that
                        # does not come back in time ends the visit, its rows so far stored (2.54.4)
                        if not await turn.give():
                            visit.off = "the browser's turn did not come back in time"
                            break
                    if not await _open(fetch, t, recipe, row, host, rng, visit):
                        break
                _search_line(employer8, host, group, number + 1, word, seen=len(listed), new=len(fresh),
                             passing=len(survivors), to_open=len(todo), opened=visit.opened - opened_before,
                             outside=visit.outside - outside_before)
                if visit.off:
                    break
                if visit.opened >= NEW_MOST:  # the opens are full: the visit ends, no further search is typed
                    break
    return visit
