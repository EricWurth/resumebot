"""The one-visit board read (the owner, 2026-11-24). A board is read the way the owner reads it: "i spent 15-30 seconds
reading the title, then i control click through the list to open all the tabs ... After that, i start to go through
tabs. Once i've read the tab I save it or close it. In your case, just log it and move on." A page recipe's listing
gives titles and links (`page_run.run`); this module is what follows, for each results page, in the page browser
(Camoufox):

1. **Which rows.** Only the rows whose title survives the title screen (`gating/title_screen.py`: a word of the owner's
   target titles, generic words never counting), that name no employer whose own board the night reads
   (`Visit.screen`, `gating/employer_screen.py`), and whose posting the index holds no text of yet (`Visit.known_text`,
   a read made before any tab is open) are opened. A posting that holds text is never opened again. No robots.txt is
consulted for
   a page the browser opens (the owner, 2026-11-30: "IF we are using the browser we are just automating a user driven
   workflow ... We are job hunting.").
2. **How.** In batches: `BATCH_START` tabs are opened at once by a control-click on the listing row's own link, so each
   lands in a background tab of the same window, and never more than `MAX_OPEN` are open at any time. A link the click
   opens no tab for is clicked in the listing's own tab (`PageDriver.click_row`, Back follows), and a row no longer on
   the page is stored without text, given up for the night; no posting is ever opened by its address.
   The tabs are then read one at a time, each for a random `READ_SECONDS` (the owner:
   "Read it over 30s-60s and then close it"): the page scrolled as a person scrolls, the recipe's text element read
   with the recipe's own script, the tab closed, and the next one read. Between two tabs the run lends the browser's one
   turn (`page_run._Turn.give`), so a READ item waiting for it is served.
3. **Memory** (the owner: "we need to not open 200 tabs that crash memory"). Before each tab is opened the page
   browser's memory (its process tree, `camoufox.browser_memory`) and the machine's free memory (`free_bytes`) are
   looked at; while the browser is over `BROWSER_MEMORY_MAX` or the machine under `FREE_MEMORY_MIN`, no new tab is
   opened. A batch opened so far is read and closed. If no tab is open and one of the limits still holds, the visit
   ends: the rows left are stored without text, as every row of a board that was not visited. One line a batch is
   logged, with the tab count, the page browser's memory and the machine's free memory.
4. **What it stores.** Nothing: a tab's text goes on its posting's row (`row["text"]`) and the board is written once, by
   the night's read, after the last tab (`site_reads.refresh`), so no transaction is open while a tab is. A tab that
   failed (would not load, crashed, had no text element) is a posting stored without text; the browser's READ item for
   it is made as before. A posting's page that refuses is a stop of the host, as it always was (`guard.status`: the host
   is stopped; the run ends with the refusal). The night's time bounds the visit: when it is out, no tab is opened.

Nothing here is clicked but a listing row's own link, with the control key held; nothing is typed; a cookie banner is
accepted by the page browser as a page loads (`PageDriver.arrive`); a bot check is waited out and, if it stays, is a
refusal."""

import asyncio
import contextlib
import ctypes
import logging
import random
import subprocess
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from app.jobsearch.browser import camoufox, top_of_page
from app.jobsearch.browser import code as bc
from app.jobsearch.browser.recipes import interact as recipe_interact
from app.jobsearch.browser.recipes import page_run, tab_backend
from app.jobsearch.fetch import groups, host_stops, polite, soft_limits
from app.jobsearch.gating import employer_screen, title_screen
from app.jobsearch.gating.place_screen import PlaceScreen
from app.jobsearch.postings import board_log
from app.jobsearch.work import clock, functions
from app.sites import skills

log = logging.getLogger(__name__)

#: How many tabs are opened at once (about 8), and the most that are ever open at the same time.
BATCH_START = 8
MAX_OPEN = 15
#: No new tab while the machine has less free memory than this, or while the page browser holds more than this (the
#: owner, 2026-11-24: "we need to not open 200 tabs that crash memory"). Properties of the program, not settings.
FREE_MEMORY_MIN = int(1.5 * 1024 ** 3)
BROWSER_MEMORY_MAX = camoufox.MEMORY_LIMIT_BYTES
#: How long a tab is read before it is closed, drawn for each tab (seconds; the owner: "Read it over 30s-60s").
READ_SECONDS = (30.0, 60.0)
#: The posting ids a read asks the index about at once.
ASK_AT_ONCE = 500
#: How long one step of a visit may take at most (seconds, 2.56.0): a tab's open (its turn at the job system, the click
#: and the load), its read (the load's look, the find, the 30 to 60 second dwell, the scroll and the text) and its
#: close. A step past its bound ends the visit, which closes its tabs and gives back its turn and lease: a wait that
#: never ends (a wedged tab) held the page browser's hourly restart for 90 minutes on 2026-12-05. Each is also held to
#: what is left of the run's time plus `STEP_GRACE_SECONDS`. Properties of the program, not settings.
OPEN_STEP_SECONDS = 240.0
READ_STEP_SECONDS = 240.0
CLOSE_STEP_SECONDS = 30.0
STEP_GRACE_SECONDS = 30.0


def free_bytes() -> int | None:
    """The machine's free memory in bytes, or None when it cannot be read. Sync: it runs in an executor."""
    try:
        if sys.platform == "win32":
            class _Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total_phys", ctypes.c_ulonglong),
                            ("avail_phys", ctypes.c_ulonglong), ("total_page", ctypes.c_ulonglong),
                            ("avail_page", ctypes.c_ulonglong), ("total_virtual", ctypes.c_ulonglong),
                            ("avail_virtual", ctypes.c_ulonglong), ("avail_extended", ctypes.c_ulonglong)]

            status = _Status()
            status.length = ctypes.sizeof(_Status)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
                return None
            return int(status.avail_phys)
        if sys.platform == "darwin":
            done = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=10, check=False)
            size, pages = 4096, 0
            for line in done.stdout.splitlines():
                if "page size of" in line:
                    size = int(line.split("page size of")[1].split()[0])
                elif line.split(":")[0] in ("Pages free", "Pages inactive", "Pages speculative"):
                    pages += int(line.split(":")[1].strip().rstrip("."))
            return pages * size
        with open("/proc/meminfo", encoding="utf-8") as meminfo:
            for line in meminfo:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except Exception as exc:  # a memory that cannot be read is no reason to stop a read
        log.info("the machine's free memory could not be read (%s: %s)", type(exc).__name__, exc)
    return None


def _gb(size: int | None) -> str:
    return "unknown" if size is None else f"{size / 1024 ** 3:.1f} GB"


def _measure(driver: Any) -> tuple[int | None, int | None]:
    """(the page browser's memory, the machine's free memory), as bytes or None. Sync: it runs in an executor."""
    return camoufox.browser_memory(getattr(driver, "profile", None)), free_bytes()


def too_much(browser: int | None, free: int | None) -> str | None:
    """Why no new tab is opened for these readings, or None when the memory allows one."""
    if browser is not None and browser > BROWSER_MEMORY_MAX:
        return f"the page browser holds {_gb(browser)}, over {_gb(BROWSER_MEMORY_MAX)}"
    if free is not None and free < FREE_MEMORY_MIN:
        return f"the machine has {_gb(free)} free, under {_gb(FREE_MEMORY_MIN)}"
    return None


@dataclass
class VisitRun:
    """What one run of a page recipe gives the visit: the refusal guard of the run, the statuses that are refusals, the
    way to lend the browser's turn between two tabs, and whether the run's time is out. A page opened in the browser is
    never held to robots.txt (the owner, 2026-11-30)."""

    guard: Any
    statuses: tuple[int, ...]
    turn: Callable[[], Awaitable[None]]
    expired: Callable[[], bool]
    #: Seconds of the run's time left (None: not known), which bounds every step of the visit.
    left: Callable[[], float] | None = None


@dataclass
class _Open:
    """A row whose tab is open (`page`), or whose address is opened when its turn to be read comes (`page` None)."""

    row: dict
    stack: contextlib.AsyncExitStack
    page: Any = None
    #: The tab as a recipe backend, once its load was waited for in its job system's turn (`_open`); `skipped`: no
    #: turn came, or the tab would not load.
    backend: Any = None
    skipped: bool = False
    #: The listing's tab, when the row is read by a plain click in it (and Back) because no background tab opened.
    opener: Any = None


@dataclass
class Visit:
    """The one-visit read of one board: `title_words` are the title screen's words (`title_screen.meaningful`),
    `known_text` says which of the posting ids the index already holds text of. `rng` draws each tab's reading time;
    `measure` (None: `_measure`) gives the memory readings."""

    title_words: frozenset[str]
    known_text: Callable[[list[str]], Awaitable[set[str]]]
    rng: random.Random = field(default_factory=random.Random)
    measure: Callable[[Any], tuple[int | None, int | None]] | None = None
    #: The employer screen's set (`gating/employer_screen.py`), given for a job board: a row of an employer whose own
    #: board the night reads is not opened. None: no screen.
    screen: employer_screen.ReadEmployers | None = None
    #: The owner's place rule (`gating/place_screen.py`): a row whose own place it clearly rules out is not opened
    #: (it is still on the listing, and the intake gate stops its posting with the place reason). None: no place gate.
    place_screen: PlaceScreen | None = None
    #: Why the visit ended before the board did (time out, memory, a crashed browser, a listing page that moved).
    off: str | None = None
    tried: set[str] = field(default_factory=set)
    #: The last memory readings, for the visit's night-log line.
    last: tuple[int | None, int | None] = (None, None)
    #: Who the visit is for, as its `board.visit` line names it: the board's `employer8`, host and read group.
    employer8: str = ""
    host: str = ""
    group: str = ""
    #: The visit's tab counts, folded into its line (`board.visit`): tabs opened, opened by control-click, rows given
    #: up for tonight, texts read, and rows listed, surviving the title screen and opened.
    tally: dict[str, int] = field(default_factory=dict)
    #: Which of the posting ids a tab was opened for lately and gave no text (the index's own record, 2.58.1: a posting
    #: tried and not read is left alone for `postings.index.DETAIL_RETRY_DAYS`), and how a tab that gave none is noted
    #: (asked and told with no tab open). None: the caller keeps no such record.
    tried_lately: Callable[[list[str]], Awaitable[set[str]]] | None = None
    mark_tried: Callable[[list[str]], Awaitable[None]] | None = None
    #: The ids of the tabs of this visit that gave no text, told to `mark_tried` once no tab is open.
    untexted: list[str] = field(default_factory=list)
    #: The soft-limit signs the visit has met on its host (blank posting tabs in a row: `fetch/soft_limits.py`).
    soft: soft_limits.Signs | None = None

    def run_of(self, *, guard: Any, statuses: tuple[int, ...], turn: Callable[[], Awaitable[None]],
               expired: Callable[[], bool], left: Callable[[], float] | None = None) -> VisitRun:
        return VisitRun(guard, statuses, turn, expired, left)

    async def _boxed(self, step: Awaitable[Any], bound: float, run: VisitRun, what: str) -> bool:
        """Await `step` for no longer than `bound` seconds, or what is left of the run's time plus the grace when that
        is less. False, and the visit ends (`off`), when it did not finish: it is cancelled, so what it held is given
        back. The step's own exceptions go on."""
        if run.left is not None:
            bound = min(bound, max(run.left(), 0.0) + STEP_GRACE_SECONDS)
        try:
            await asyncio.wait_for(step, bound)
        except TimeoutError:
            log.warning("board visit: %s did not finish in %.0f s; the visit ends", what, bound)
            self.off = self.off or f"{what} did not finish in time"
            return False
        return True

    @staticmethod
    def _id(row: dict) -> str:
        return str(row.get("job_id") or page_run.ext_id_of(row["href"]))

    async def _looked_at(self, driver: Any) -> tuple[int | None, int | None]:
        measure = self.measure or _measure
        self.last = await asyncio.get_running_loop().run_in_executor(None, functions.carrying(measure, driver))
        return self.last

    async def page(self, t: page_run.Tab, recipe: skills.PageRecipe, rows: list[dict], run: VisitRun) -> None:
        """Visit the rows a results page newly lists (`t` is the listing's tab, which stays where it is)."""
        backend = t.backend
        if self.off or not recipe.text or not isinstance(backend, tab_backend.CamoufoxBackend):
            return
        fresh = [r for r in rows if r["href"] not in self.tried]
        self.tried.update(r["href"] for r in fresh)
        survivors = [r for r in fresh if title_screen.passes(r.get("title"), self.title_words)
                     and not (self.screen is not None and self.screen.covers(r.get("company")))]
        if self.place_screen is not None:  # a row whose place is a clear mismatch is listed and never opened
            placed = [r for r in survivors if not self.place_screen.fails(r.get("location"), None)]
            self._count("outside_places", len(survivors) - len(placed))
            survivors = placed
        known: set[str] = set()
        ids = [self._id(r) for r in survivors]
        for at in range(0, len(ids), ASK_AT_ONCE):  # asked with no tab open: the read takes no turn at the database
            known |= await self.known_text(ids[at:at + ASK_AT_ONCE])
        todo = [r for r in survivors if self._id(r) not in known]
        if self.tried_lately is not None and todo:  # a posting whose tab gave no text lately is left alone for now
            lately: set[str] = set()
            ask = [self._id(r) for r in todo]
            for at in range(0, len(ask), ASK_AT_ONCE):
                lately |= await self.tried_lately(ask[at:at + ASK_AT_ONCE])
            self._count("tried_lately", sum(1 for r in todo if self._id(r) in lately))
            todo = [r for r in todo if self._id(r) not in lately]
        before = dict(self.tally)
        self._count("listed", len(fresh))
        self._count("survive", len(survivors))
        self._count("hold_text", len(survivors) - len(todo))
        self._count("to_open", len(todo))
        driver, opener = backend.driver, backend.page
        size = min(BATCH_START, MAX_OPEN)  # a batch is never more than may be open at once
        try:
            for at in range(0, len(todo), size):
                if self.off:
                    break
                await self._batch(driver, opener, recipe, todo[at:at + size], run)
        finally:
            self._count("texts", sum(1 for r in todo if r.get("text")))
            await self._stamp()
            self._say(before)

    async def _stamp(self) -> None:
        """Tell `mark_tried` of the tabs that gave no text, now that none is open (a record that cannot be kept is
        logged and dropped)."""
        if self.mark_tried is None or not self.untexted:
            return
        ids, self.untexted = self.untexted, []
        try:
            await self.mark_tried(ids)
        except Exception:
            log.warning("board visit: the tabs that gave no text were not noted", exc_info=True)

    async def _blank(self, row: dict) -> None:
        """A tab that gave no text: noted for `mark_tried`, and a soft-limit sign (a posting's page that loads blank,
        `soft_limits.BLANK_POSTING`); two in a row rest the host the way a refusal rests it, never for good, and end the
        visit (`polite.Rested`, 2.58.1)."""
        self.untexted.append(self._id(row))
        host = urlsplit(row["href"]).hostname or ""
        if self.soft is None:
            self.soft = soft_limits.Signs(host)
        if self.soft.sign(soft_limits.BLANK_POSTING):
            reason = self.soft.reason()
            await host_stops.record_fetch_rest(host, reason)
            self.off = self.off or reason
            raise polite.Rested(reason)

    def _count(self, key: str, n: int = 1) -> None:
        self.tally[key] = self.tally.get(key, 0) + n

    def _say(self, before: dict[str, int]) -> None:
        """The visit's one line for this results page (`board.visit`): who it is for, the title screen's word count
        (never the words), the rows by stage and the tabs by outcome. A line that cannot be written is dropped."""
        try:
            board_log.write(
                logging.INFO, "board.visit", employer8=self.employer8, host=self.host, group=self.group,
                title_words=board_log.num(len(self.title_words)),
                **{k: board_log.num(v - before.get(k, 0)) for k, v in sorted(self.tally.items())},
                browser_gb=_gb(self.last[0]).split()[0], free_gb=_gb(self.last[1]).split()[0],
                ended_by=self.off or "complete")
        except Exception:
            log.debug("the visit's line was not written", exc_info=True)

    async def _batch(self, driver: Any, opener: Any, recipe: skills.PageRecipe, rows: list[dict],
                     run: VisitRun) -> None:
        opened: list[_Open] = []
        try:
            await self._open(driver, opener, recipe, rows, run, opened)
            self._count("tabs", len(opened))
            self._count("clicked", sum(1 for o in opened if o.page is not None))
            self._count("given_up", sum(1 for o in opened if o.skipped))
            for n, entry in enumerate(opened):
                if not self.off and run.expired():
                    self.off = "the time allowed for the read ran out"
                if n and not self.off:
                    await run.turn()  # a READ item waiting for the browser's turn has it before the next tab
                    if run.expired():  # the turn's give lapsed: the one-tab lock is gone, so no further entry is read
                        self.off = "the time allowed for the read ran out"
                try:
                    if not self.off:
                        await self._boxed(self._read(driver, recipe, entry, run), READ_STEP_SECONDS, run,
                                          "the read of a tab")
                finally:
                    await self._close(entry, run)
        finally:
            for entry in opened:
                await self._close(entry, run)

    async def _close(self, entry: _Open, run: VisitRun | None = None) -> None:
        """The entry's tab closed (once, and in no more than `CLOSE_STEP_SECONDS`): a tab that crashed is a posting
        without text, and the browser is started again between reads."""
        try:
            if run is None:
                await entry.stack.aclose()
            else:
                await self._boxed(entry.stack.aclose(), CLOSE_STEP_SECONDS, run, "the close of a tab")
        except bc.BrowserUnavailable as exc:
            log.info("board visit: a tab crashed (%s)", exc)
            self.off = "a tab of the page browser crashed"
        except Exception as exc:
            log.info("board visit: a tab would not close (%s: %s)", type(exc).__name__, exc)

    async def _open(self, driver: Any, opener: Any, recipe: skills.PageRecipe, rows: list[dict], run: VisitRun,
                    opened: list[_Open]) -> None:
        listing = str(getattr(opener, "url", "") or "")
        for row in rows:
            if run.expired():
                self.off = "the time allowed for the read ran out"
                return
            if sum(1 for o in opened if o.page) + bc.code_tabs_open() >= MAX_OPEN:
                log.info("board visit: no new tab, %d are open (the code workers' count too)", MAX_OPEN)
                if not opened:
                    self.off = f"{MAX_OPEN} tabs are open"
                return
            browser, free = await self._looked_at(driver)
            if why := too_much(browser, free):
                log.warning("board visit: no new tab while %s (%d open)", why, sum(1 for o in opened if o.page))
                if not opened:
                    self.off = why
                return
            if opened:
                with clock.wait("page_gap"):
                    await bc.sleep(camoufox.gap_seconds())  # the click-through is slow, as a person's is
            stack = contextlib.AsyncExitStack()
            entry = _Open(row, stack, opener=opener)
            if not await self._boxed(self._enter_tab(driver, opener, recipe, entry, run), OPEN_STEP_SECONDS, run,
                                     "the opening of a tab"):
                entry.skipped = True  # cancelled mid-way: the tab (if any) is closed with the others, no text
                with contextlib.suppress(Exception):
                    await self._boxed(stack.aclose(), CLOSE_STEP_SECONDS, run, "the close of a tab")
            page = entry.page
            opened.append(entry)
            if self.off:  # a step that did not finish ended the visit: no further tab is opened
                return
            if page is None and str(getattr(opener, "url", "") or "") != listing:
                self.off = "the listing page moved when a link was clicked"  # nothing more can be clicked on it
                with contextlib.suppress(Exception):
                    await opener.go_back()
                return

    async def _enter_tab(self, driver: Any, opener: Any, recipe: skills.PageRecipe, entry: _Open,
                         run: VisitRun) -> None:
        """Open the entry's row in a background tab (`entry.page`, `entry.backend`), waiting for its load in its job
        system's turn. A tab that did not open is a row stored without text (`entry.skipped`)."""
        row, stack = entry.row, entry.stack
        try:
            # the click starts the page's load, so the load is waited for in the same turn of the job system
            async with groups.page_turn_lease(urlsplit(row["href"]).hostname):
                entry.page = await stack.enter_async_context(driver.background(opener, recipe.links, row["href"]))
                if entry.page is not None:
                    entry.backend = tab_backend.CamoufoxBackend(driver, entry.page)
                    await entry.backend.loaded()
        except groups.TurnTimeUp as late:  # no turn came: nothing was clicked, the posting is stored without text
            log.info("board visit: no turn to open a page (%s)", late)
            entry.skipped = True
        except camoufox.RowBlocked as blocked:  # a pop-up kept the click off the row: read another night
            log.info("board visit: the row is given up for tonight, a click on it stayed blocked (%s)", blocked)
            entry.skipped = True
        except bc.BrowserUnavailable as exc:  # the tab would not load, or crashed: stored without text
            log.info("board visit: a tab did not load (%s: %s)", type(exc).__name__, exc)
            entry.skipped = entry.page is not None
            if getattr(driver, "crashed", False):
                self.off = "a tab of the page browser crashed"
        except Exception as exc:
            log.info("board visit: a control-click failed (%s: %s)", type(exc).__name__, exc)

    async def _refused(self, tab: page_run.Tab, run: VisitRun, row: dict, href: str, status: int) -> bool:
        """A tab's page answered `status`, a refusal: True when it is a bare 403 on one posting's page (that posting is
        gone, counted against no host); else the refusal is put to the run's table (`guard.status`, which raises when
        it says stop) and raised."""
        if status == 403:
            here = await recipe_interact.snapshot(tab.tools, tab.sid)
            if polite.posting_gone(href, status, here.html if here is not None else None):
                return True
        await run.guard.status(status, final=tab.refused_at)  # raises when the table says stop
        raise skills.SkillError(f"{urlsplit(href).hostname} answered {status}", status)

    async def _read(self, driver: Any, recipe: skills.PageRecipe, entry: _Open, run: VisitRun) -> None:
        """Read one tab for the owner's 30 to 60 seconds and put its text on its row. A tab that fails is no text, and
        the visit goes on; a refusal is raised (`guard.status` has stopped the host), as it is for a posting read."""
        row, href, text_of = entry.row, entry.row["href"], recipe.text
        if not text_of or entry.skipped:
            return
        try:
            page, inplace = entry.page, False
            if page is None and entry.opener is not None:
                # no tab opened: the row's own link is clicked in the listing's tab, as a person does, and Back follows
                backend = tab_backend.CamoufoxBackend(driver, entry.opener)
                try:
                    async with groups.page_turn_lease(urlsplit(href).hostname):
                        inplace = await driver.click_row(entry.opener, recipe.links, href)
                except groups.TurnTimeUp as late:
                    log.info("board visit: no turn to open a page (%s)", late)
                    backend.close()
                    return
                except camoufox.RowBlocked as blocked:  # given up for tonight: never a script click, never its address
                    log.info("board visit: the row is given up for tonight, a click on it stayed blocked (%s)", blocked)
                    backend.close()
                    return
                except Exception as exc:
                    log.info("board visit: a click in the listing failed (%s: %s)", type(exc).__name__, exc)
                    backend.close()
                    inplace = False
                if not inplace:
                    # the row is not on the listing page any more: nothing can be clicked, and a posting is never
                    # opened by its address (the owner, 2026-11-30): it is stored without text, read another night
                    log.info("board visit: the row is not on the listing page; it is stored without text and given up "
                             "for tonight")
                    backend.close()
                    return
                page = entry.opener
            if page is None:  # no opener to click in: the posting is never opened by its address
                return
            if not inplace:
                backend = entry.backend or tab_backend.CamoufoxBackend(driver, page)
            try:
                tab = page_run.Tab(backend)
                tab.statuses = run.statuses
                await driver.show(page)
                status = await tab.look(href)
                if status is not None:
                    if await self._refused(tab, run, row, href, status):
                        return  # a bare 403 on one posting's page is that posting gone, counted against no host
                if not await tab.wait_for(text_of):
                    await self._blank(row)
                    return
                if self.place_screen is not None and (out := await top_of_page.read(
                        driver, page, self.place_screen, camoufox.running)):
                    # the place at the top of the page is a clear mismatch with the owner's rule: the read ends there,
                    # nothing scrolled, and the place the page names goes on the row for the intake gate (2.58.1)
                    row["location"] = out.get("location") or row.get("location")
                    self._count("place_out")
                    return
                await backend.scroll(bc.sleep)  # read as a person reads: scrolled down
                with clock.wait("dwell"):  # the owner's pace: a person's read of the page
                    await bc.sleep(self.rng.uniform(*READ_SECONDS))
                if (status := tab.stop(urlsplit(href).hostname or "")) is not None:  # a refusal during the dwell
                    if await self._refused(tab, run, row, href, status):
                        return
                got = await tab.value(page_run.text_of(text_of))
                text = (got.get("text") if isinstance(got, dict) else "") or ""
                if len(text) >= page_run.TEXT_MIN:
                    row["text"] = text
                    if self.soft is not None:
                        self.soft.good()
                else:
                    await self._blank(row)
            finally:
                backend.close()
                if inplace and entry.opener is not None:  # Back, as a person leaves a posting
                    with contextlib.suppress(Exception):
                        await entry.opener.go_back(wait_until="load")
        except bc.BrowserUnavailable as exc:  # would not load, or crashed: this posting is stored without text
            log.info("board visit: a tab could not be read (%s: %s)", type(exc).__name__, exc)
            if getattr(driver, "crashed", False):
                self.off = "a tab of the page browser crashed"
