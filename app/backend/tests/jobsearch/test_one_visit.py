"""The one-visit board read (the owner, 2026-11-24: "When i read a job board, I spent 15-30 seconds reading the
title, then i control click through the list to open all the tabs ... Once i've read the tab I save it or close it";
"we need to not open 200 tabs that crash memory"; "Read it over 30s-60s and then close it"). A page recipe's
listing is read in Camoufox; the rows whose title survives the title screen and whose posting holds no text yet
are opened in background tabs a batch at a time, each read for 30 to 60 seconds and closed, and their text goes
on the postings the night stores once. A fake driver and fake pages stand in for the page browser; no test opens
a browser or reaches the network, the sleeps are recorded, and the memory readings are given."""

import asyncio
import contextlib
import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import camoufox
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser.recipes import page_run as page_recipe
from app.jobsearch.browser.recipes import visit as board_visit
from app.jobsearch.fetch import polite
from app.jobsearch.gating import title_screen
from app.jobsearch.models import JobPosting
from app.jobsearch.postings import role_postings, site_reads
from app.sites import skills
from tests.builders import browser_world
from tests.jobsearch.test_camoufox_page_recipes import FakeBrowser, FakePage
from tests.jobsearch.test_page_recipes import HOST, _live_site, _recipe, row
from tests.support import OWNER

NOW = datetime(2026, 11, 24, 1, 0, tzinfo=UTC)
BODY = "Five years of programs experience. " * 20
GB = 1024 ** 3


def rows_of(n: int) -> list[tuple]:
    return [row(i) for i in range(1, n + 1)]


class VisitDriver:
    """`camoufox.PageDriver`'s public methods over fake pages. The first tab asked for is the listing's; a control-click
    opens a tab of the posting browser unless `ctrl` says the click opens none, and then the address is loaded in a tab
    of its own. It counts the tabs open at once and notes everything in `events`."""

    def __init__(self, listing: FakeBrowser, post: FakeBrowser, ctrl=lambda href: True) -> None:
        self.page = FakePage(listing)
        self.post, self.ctrl = post, ctrl
        post.events = []
        self.crashed, self.profile = False, None
        self.open_now = self.max_open = 0
        self.events: list[str] = []
        self.clicks: list[str] = []
        self.by_address: list[str] = []
        self.in_place: list[str] = []
        self.statuses: dict[str, int] = {}
        self.failing: set[str] = set()
        self.listing_held = False
        self.hook = None

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    @contextlib.contextmanager
    def _counted(self):
        self.open_now += 1
        self.max_open = max(self.max_open, self.open_now)
        try:
            yield
        finally:
            self.open_now -= 1

    @contextlib.asynccontextmanager
    async def tab(self):
        if not self.listing_held:  # the read's own tab, the page that lists
            self.listing_held = True
            try:
                yield self.page
            finally:
                self.listing_held = False
            return
        with self._counted():
            yield FakePage(self.post)

    @contextlib.asynccontextmanager
    async def background(self, opener, links, href):
        self.clicks.append(href)
        if not self.ctrl(href):
            yield None
            return
        page = FakePage(self.post)
        page.url = href
        with self._counted():
            self.events.append(f"open {href}")
            yield page

    async def click_row(self, tab, links, href):
        """A plain click on the row in the listing's own tab: the posting loads there and Back returns."""
        self.in_place.append(href)
        self.events.append(f"click {href}")
        tab.listing_url, tab.url = tab.url, href
        return True

    async def navigate(self, tab, url, *, bodies=False):
        if tab is self.page:  # the listing's own load
            await tab.scripted.call("Page.navigate", {"url": url})
            tab.url = url
            tab.answer(tab.scripted.status, url)
            return camoufox.Navigated(tab.scripted.status, url, [], None, False)
        self.by_address.append(url)
        self.events.append(f"goto {url}")
        status = self.statuses.get(url, 200)
        tab.url = url
        tab.answer(status, url)
        if url in self.failing:
            raise browser_code.BrowserUnavailable("the page would not load")
        return camoufox.Navigated(status, url, [], None, False)

    async def loaded(self, tab):
        if tab.url in self.failing:
            raise browser_code.BrowserUnavailable("the page would not load")

    async def arrive(self, tab):
        href = tab.url
        self.events.append(f"read {href}")
        if self.hook is not None:
            self.hook(href)
        if href in self.failing:
            raise browser_code.BrowserUnavailable("the page would not load")
        status = self.statuses.get(href, 200)
        tab.answer(status, href)
        return camoufox.Navigated(status, href, [], None, False)

    async def show(self, tab) -> None:
        self.events.append("show")


class World:
    """One run's fixtures: the listing's fake page, the posting pages' fake page, the driver, the recorded sleeps
    and the memory readings (`memory`: what `Visit.measure` answers, a reading a call, the last one kept)."""

    def __init__(self, monkeypatch, rows, ctrl=lambda href: True) -> None:
        self.listing = FakeBrowser({"": [rows]})
        self.listing.events = []
        self.post = FakeBrowser({}, body=BODY)
        self.driver = VisitDriver(self.listing, self.post, ctrl)
        self.sleeps: list[float] = []
        self.memory: list[tuple[int | None, int | None]] = [(1 * GB, 8 * GB)]
        self.measured = 0
        self.gaps = 0
        self.known: set[str] = set()
        self.known_asked: list[list[str]] = []
        self.known_with_tabs_open: list[int] = []
        monkeypatch.setattr(camoufox, "_shared", camoufox.SharedBrowser(make=lambda: self.driver, idle=3600))

        async def sleep(seconds):
            self.sleeps.append(float(seconds))

        def gap():
            self.gaps += 1
            return 0.0

        monkeypatch.setattr(browser_code, "sleep", sleep)
        monkeypatch.setattr(board_visit, "_measure", self.measure)  # never this machine's own memory
        monkeypatch.setattr(camoufox, "gap_seconds", gap)
        monkeypatch.setattr(page_recipe, "SETTLE_SECONDS", 0.0)
        monkeypatch.setattr(page_recipe, "FIND_SECONDS", 0.0)

    def measure(self, _driver):
        got = self.memory[min(self.measured, len(self.memory) - 1)]
        self.measured += 1
        return got

    async def known_text(self, ids):
        self.known_asked.append(list(ids))
        self.known_with_tabs_open.append(self.driver.open_now)
        return {i for i in ids if i in self.known}

    def visit(self, phrases=("program manager",)) -> board_visit.Visit:
        return board_visit.Visit(title_screen.meaningful(list(phrases)), self.known_text, measure=self.measure)

    async def run(self, visit=None, **kw):
        visit = visit or self.visit()
        self.last_visit = visit
        return await page_recipe.run(skills.parse_recipe(_recipe(search=None)), [], visit=visit, **kw)


@pytest.fixture(autouse=True)
def reset(monkeypatch):
    async def allowed(self, url):
        return "disallowed" not in url

    monkeypatch.setattr(polite.Fetcher, "allows", allowed)
    yield


def texts(listing) -> dict[str, str | None]:
    return {p["ext_id"]: p.get("text") for p in listing.postings}


async def test_only_the_survivors_of_the_title_screen_are_opened_and_known_text_is_never_opened_again(monkeypatch):
    rows_ = [row(1), ("Timekeeper - Temporary", f"https://{HOST}/job/9", "Springdale"), row(2), row(3)]
    world = World(monkeypatch, rows_)
    world.known = {"/job/2"}  # the index holds its text already
    got = await world.run()
    assert world.driver.clicks == [f"https://{HOST}/job/1", f"https://{HOST}/job/3"]
    assert texts(got) == {"/job/1": BODY, "/job/9": None, "/job/2": None, "/job/3": BODY}
    assert world.known_asked == [["/job/1", "/job/2", "/job/3"]], "asked of the survivors only, once"
    assert world.driver.by_address == []


async def test_a_title_no_target_word_matches_is_stored_but_has_no_tab(monkeypatch):
    world = World(monkeypatch, [("Timekeeper - Temporary", f"https://{HOST}/job/9", "Springdale")])
    got = await world.run()
    assert [p["title"] for p in got.postings] == ["Timekeeper - Temporary"], "the row is still on the listing"
    assert world.driver.clicks == [] and world.driver.max_open == 0


async def test_a_title_with_no_target_word_is_not_opened_though_its_place_and_link_hold_one(monkeypatch):
    """R-BRD-02: the title screen reads the row's title alone, never its place or its link's words."""
    world = World(monkeypatch, [("Timekeeper - Temporary", f"https://{HOST}/job/program-manager-9", "Program Manager")])
    got = await world.run()
    assert world.driver.clicks == [] and world.driver.max_open == 0
    assert [p["title"] for p in got.postings] == ["Timekeeper - Temporary"] and texts(got) == {
        "/job/program-manager-9": None}, "listed, screened, no text"


async def test_a_row_of_an_employer_whose_own_board_the_night_reads_is_stored_but_has_no_tab(monkeypatch):
    """The employer screen (`gating/employer_screen.py`) is asked before a tab is opened: a board's row of such an
    employer is on the listing, and its page is not opened (PRD 28.20)."""
    asked: list = []

    class Screen:
        def covers(self, company, employer_id=None):
            asked.append(company)
            return True

    world = World(monkeypatch, rows_of(3))
    visit = world.visit()
    visit.screen = Screen()
    got = await world.run(visit)
    assert len(asked) == 3, "every row that survives the title screen is asked of the screen"
    assert world.driver.clicks == [] and world.driver.max_open == 0
    assert len(got.postings) == 3 and all(v is None for v in texts(got).values())


async def test_a_row_whose_place_is_clearly_abroad_is_stored_but_has_no_tab(monkeypatch):
    """The place screen is asked beside the title screen (PRD 30.3a neighbour): a row the owner's place rule clearly
    rules out is on the listing, never opened; a row with no place, or no clear mismatch, is read as now."""
    from app.jobsearch.gating.place_screen import PlaceScreen
    from app.jobsearch.profile.schema import Profile

    gates = {"location": {"remote": {"on": True, "locations": ["United States"]},
                          "hybrid": {"on": True, "locations": ["Oakfield, OH"]},
                          "in_person": {"on": True, "locations": ["Oakfield, OH"]}}}
    rows_ = [row(1, "Budapest, Hungary"), row(2, "Oakfield, OH"), row(3, "3 Locations"), row(4, "")]
    world = World(monkeypatch, rows_)
    visit = world.visit()
    visit.place_screen = PlaceScreen.of(Profile.model_validate({"gates": gates}))
    got = await world.run(visit)
    assert world.driver.clicks == [f"https://{HOST}/job/{n}" for n in (2, 3, 4)]
    assert len(got.postings) == 4 and texts(got)["/job/1"] is None
    assert world.known_asked == [["/job/2", "/job/3", "/job/4"]]


async def test_a_visit_is_asked_the_known_text_before_a_tab_opens_and_never_while_one_is_open(monkeypatch):
    world = World(monkeypatch, rows_of(3))
    await world.run()
    assert world.known_with_tabs_open == [0], "no tab open at the read, so no transaction is held with one open"
    assert world.driver.events[0].startswith("open"), "the read comes before the first tab"


async def test_never_more_than_fifteen_tabs_are_open_and_a_batch_starts_at_eight(monkeypatch):
    world = World(monkeypatch, rows_of(40))
    got = await world.run()
    assert world.driver.max_open == board_visit.BATCH_START == 8
    assert all(texts(got).values()), "every survivor was read, batch after batch"
    monkeypatch.setattr(board_visit, "BATCH_START", 40)  # a larger batch is held to the most that may be open
    again = World(monkeypatch, rows_of(40))
    got = await again.run()
    assert again.driver.max_open == board_visit.MAX_OPEN == 15
    assert all(texts(got).values()), "the rows past the cap are read in the next batch, none is lost"


async def test_no_new_tab_is_opened_while_the_page_browser_holds_more_than_its_limit(monkeypatch):
    world = World(monkeypatch, rows_of(5))
    world.memory = [(board_visit.BROWSER_MEMORY_MAX + 1, 8 * GB)]
    got = await world.run()
    assert world.driver.clicks == [] and world.driver.max_open == 0
    assert all(v is None for v in texts(got).values()) and len(got.postings) == 5, "stored without text"
    assert "page browser holds" in (world.last_visit.off or "")


async def test_no_new_tab_is_opened_while_the_machine_has_too_little_free_memory(monkeypatch):
    world = World(monkeypatch, rows_of(5))
    world.memory = [(1 * GB, board_visit.FREE_MEMORY_MIN - 1)]
    got = await world.run()
    assert world.driver.clicks == [] and all(v is None for v in texts(got).values())
    assert "free" in (world.last_visit.off or "")


async def test_a_batch_cut_short_by_memory_is_read_and_closed_and_the_visit_ends_while_memory_stays_short(monkeypatch):
    world = World(monkeypatch, rows_of(12))
    low = (1 * GB, board_visit.FREE_MEMORY_MIN - 1)
    world.memory = [(1 * GB, 8 * GB)] * 3 + [low]  # three tabs open, then the machine runs short
    got = await world.run()
    assert len(world.driver.clicks) == 3 and world.driver.open_now == 0
    assert sum(1 for v in texts(got).values() if v) == 3, "the three that were open were read"
    assert world.last_visit.off


async def test_memory_is_looked_at_before_each_tab_is_opened(monkeypatch):
    world = World(monkeypatch, rows_of(5))
    await world.run()
    assert world.measured == 5


async def test_each_tab_is_read_for_thirty_to_sixty_seconds_on_the_injected_clock(monkeypatch):
    world = World(monkeypatch, rows_of(10))
    await world.run()
    reads = [s for s in world.sleeps if s >= 30.0]
    assert len(reads) == 10 and all(30.0 <= s <= 60.0 for s in reads)
    assert len(set(reads)) > 1, "drawn for each tab, not one length for all"


async def test_one_board_visit_line_a_page_says_the_tab_count_and_the_memory(monkeypatch, caplog):
    """2.48.0 (PRD 28.20, the night log): the per-batch line is folded into the one `board.visit` line a results page
    gets, which names the board and carries the tab counts and the memory the last batch saw. Old: two lines, one per
    batch of eight tabs. New: one line for the ten rows."""
    world = World(monkeypatch, rows_of(10))
    world.memory = [(2 * GB, 6 * GB)]
    with caplog.at_level(logging.INFO, logger="app.night"):
        await world.run()
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("board.visit")]
    assert len(lines) == 1, "ten rows are two batches and one line"
    assert "tabs=10" in lines[0] and "clicked=10" in lines[0] and "to_open=10" in lines[0]
    assert "browser_gb=2.0" in lines[0] and "free_gb=6.0" in lines[0]
    assert not [r for r in caplog.records if "tab(s) in the batch" in r.getMessage()], "no second line"


async def test_a_link_the_control_click_opens_no_tab_for_is_clicked_in_the_listings_tab_and_never_opened_by_address(
        monkeypatch, caplog):
    """2026-11-30 (PRD 28.20, 28.5j): an overlay took the control-click's pointer; the row is clicked in the listing's
    own tab (and Back follows), not loaded by its typed address as before."""
    world = World(monkeypatch, rows_of(3), ctrl=lambda href: not href.endswith("/2"))
    went_back = []

    async def go_back(**_):
        went_back.append(1)

    world.driver.page.go_back = go_back
    with caplog.at_level(logging.INFO, logger="app.jobsearch.browser.recipes.visit"):
        got = await world.run()
    assert world.driver.clicks == [f"https://{HOST}/job/{n}" for n in (1, 2, 3)]
    assert world.driver.in_place == [f"https://{HOST}/job/2"]
    assert world.driver.by_address == [], "no posting is opened by its address when its row is on the page"
    assert went_back == [1]
    assert all(texts(got).values())


async def test_a_row_a_pop_up_keeps_the_click_off_is_given_up_for_tonight_with_a_reason_and_never_opened_by_address(
        monkeypatch, caplog):
    """2026-11-30 (PRD 28.20, 28.5j): after Escape and one more real click the row is given up: kept, without text, no
    script click and no typed address."""
    world = World(monkeypatch, rows_of(3), ctrl=lambda href: not href.endswith("/2"))
    real = world.driver.click_row

    async def blocked(tab, links, href):
        if href.endswith("/2"):
            raise camoufox.RowBlocked("TimeoutError: intercepts pointer events")
        return await real(tab, links, href)

    world.driver.click_row = blocked
    with caplog.at_level(logging.INFO, logger="app.jobsearch.browser.recipes.visit"):
        got = await world.run()
    assert texts(got) == {"/job/1": BODY, "/job/2": None, "/job/3": BODY}
    assert world.driver.by_address == [], "never a typed address when the row is on the page"
    assert any("given up for tonight" in r.getMessage() and "intercepts pointer events" in r.getMessage()
               for r in caplog.records)


async def test_a_row_that_is_no_longer_on_the_listing_is_stored_without_text_and_never_opened_by_address(
        monkeypatch):
    """2026-12-01 (browser-04; the owner, 2026-11-30: postings are opened by a click, never by their address): the
    control-click opened no tab and the row is not on the page, so nothing can be clicked: the posting is kept without
    text, given up for the night, and its address is never loaded."""
    world = World(monkeypatch, rows_of(3), ctrl=lambda href: not href.endswith("/2"))
    real = world.driver.click_row

    async def gone(tab, links, href):
        if href.endswith("/2"):
            return False
        return await real(tab, links, href)

    world.driver.click_row = gone
    got = await world.run()
    assert texts(got) == {"/job/1": BODY, "/job/2": None, "/job/3": BODY}
    assert world.driver.by_address == [], "never a typed address"


async def test_a_tab_that_failed_to_load_is_a_posting_without_text_and_the_others_are_read(monkeypatch):
    world = World(monkeypatch, rows_of(3))
    world.driver.failing = {f"https://{HOST}/job/2"}
    got = await world.run()
    assert texts(got) == {"/job/1": BODY, "/job/2": None, "/job/3": BODY}
    assert world.driver.open_now == 0


async def test_a_page_that_has_no_text_element_is_a_posting_without_text(monkeypatch):
    world = World(monkeypatch, rows_of(2))
    world.post.body = "short"
    got = await world.run()
    assert all(v is None for v in texts(got).values()) and len(got.postings) == 2


async def test_a_tab_that_is_refused_stops_the_host_closes_the_tabs_and_ends_the_run(monkeypatch):
    """Old: the refusal was raised and the rows and texts read before it were lost. New (2.58.1, PRD 28.20): the run
    ends there and keeps them as a read stopped, the refusal told in its note."""
    world = World(monkeypatch, rows_of(4))
    world.driver.statuses = {f"https://{HOST}/job/2": 429}
    got = await world.run()
    assert texts(got) == {"/job/1": BODY, "/job/2": None, "/job/3": None, "/job/4": None}
    assert got.truncated and "answered 429" in (got.note or "")
    assert world.driver.open_now == 0, "the tabs still open were closed"
    assert world.driver.events.count(f"read https://{HOST}/job/3") == 0, "nothing was read after the refusal"


async def test_a_bare_403_on_one_postings_page_is_that_posting_gone_and_the_visit_goes_on(monkeypatch):
    world = World(monkeypatch, rows_of(3))
    world.driver.statuses = {f"https://{HOST}/job/2": 403}
    got = await world.run()
    assert texts(got) == {"/job/1": BODY, "/job/2": None, "/job/3": BODY}


async def test_a_row_is_opened_without_asking_robots_txt_for_it(monkeypatch):
    """A page opened in the browser consults no robots.txt (the owner, 2026-11-30; PRD 28.5g): a row the fetcher's
    robots check would refuse is opened like any other, and the check is not asked of it."""
    world = World(monkeypatch, [row(1), ("Programs Director 2", f"https://{HOST}/job/disallowed", "Springdale")])
    asked: list[str] = []

    async def allowed(self, url):
        asked.append(url)
        return "disallowed" not in url

    monkeypatch.setattr(polite.Fetcher, "allows", allowed)
    await world.run()
    assert world.driver.clicks == [f"https://{HOST}/job/1", f"https://{HOST}/job/disallowed"]
    assert not [u for u in asked if "/job/" in u]


async def test_the_nights_time_running_out_ends_the_visit_and_keeps_what_was_read(monkeypatch):
    world = World(monkeypatch, rows_of(12))
    monkeypatch.setattr(page_recipe.polite, "timeup", lambda _fetch: len(world.driver.clicks) >= 3 and sum(
        1 for e in world.driver.events if e.startswith("read")) >= 2)
    got = await world.run()
    assert sum(1 for v in texts(got).values() if v) == 2, "the two tabs read before the time was out are kept"
    assert world.driver.open_now == 0 and len(world.driver.clicks) <= 8


async def test_a_read_item_waiting_for_the_browser_has_its_turn_between_two_tabs(monkeypatch):
    world = World(monkeypatch, rows_of(4))
    events: list[str] = []
    tasks: list[asyncio.Task] = []

    async def read_item():
        async with page_recipe._one_tab:
            events.append("a READ item read its posting")

    def at_read(href):
        events.append(f"read {href}")
        if len(tasks) == 0:
            tasks.append(asyncio.get_running_loop().create_task(read_item()))

    world.driver.hook = at_read
    monkeypatch.setattr(page_recipe, "_one_tab", asyncio.Lock())
    await world.run()
    await tasks[0]
    served = events.index("a READ item read its posting")
    assert 1 <= served < len(events) - 1, "the READ item was served in the middle of the visit"
    assert not page_recipe._one_tab.locked()


async def test_a_turn_whose_give_lapsed_the_time_reads_no_further_entry(monkeypatch):
    world = World(monkeypatch, rows_of(4))
    tasks: list[asyncio.Task] = []
    lapsed = {"now": False}

    async def read_item():
        async with page_recipe._one_tab:
            lapsed["now"] = True  # the time ran out while the READ item held the browser's one turn

    def at_read(href):
        if not tasks:
            tasks.append(asyncio.get_running_loop().create_task(read_item()))

    world.driver.hook = at_read
    monkeypatch.setattr(page_recipe, "_one_tab", asyncio.Lock())
    monkeypatch.setattr(page_recipe.polite, "timeup", lambda _fetch: lapsed["now"])
    await world.run()
    await tasks[0]
    reads = [e for e in world.driver.events if e.startswith("read")]
    assert len(reads) == 1, "no entry is read after the turn's give lapsed, so none is read without the one-tab lock"
    assert world.driver.open_now == 0


async def test_between_two_clicks_the_browsers_own_gap_is_waited(monkeypatch):
    world = World(monkeypatch, rows_of(4))
    await world.run()
    assert world.gaps == 3 + 1, "three between the four clicks, one before the listing"


async def test_a_listing_page_that_moved_when_a_click_failed_ends_the_visit(monkeypatch):
    world = World(monkeypatch, rows_of(3), ctrl=lambda href: False)
    page = world.driver.page

    async def go_back():
        world.went_back = True

    page.go_back = go_back
    original = world.driver.background

    @contextlib.asynccontextmanager
    async def moving(opener, links, href):
        opener.url = "https://elsewhere.example.test/"  # the click went to the link instead of opening a tab
        async with original(opener, links, href) as got:
            yield got

    world.driver.background = moving
    got = await world.run()
    assert world.last_visit.off and "moved" in world.last_visit.off and len(got.postings) == 3
    assert getattr(world, "went_back", False)


async def test_a_visit_reads_nothing_on_a_recipe_with_no_text_element(monkeypatch):
    world = World(monkeypatch, rows_of(3))
    got = await page_recipe.run(skills.parse_recipe(_recipe(search=None, text=None)), [], visit=world.visit())
    assert world.driver.clicks == [] and all(v is None for v in texts(got).values())


async def test_the_owners_try_of_a_site_opens_no_tabs(monkeypatch):
    world = World(monkeypatch, rows_of(3))
    await world.run(first_page=True)
    assert world.driver.clicks == []


async def test_a_posting_listed_again_on_a_later_page_is_visited_once(monkeypatch):
    world = World(monkeypatch, [])
    world.listing.results = {"": [[row(1), row(2)], [row(2), row(3)]]}
    recipe = skills.parse_recipe(_recipe(search=None))
    await page_recipe.run(recipe, [], visit=world.visit())
    assert world.driver.clicks == [f"https://{HOST}/job/{n}" for n in (1, 2, 3)]


async def test_the_pages_listing_tab_is_never_the_one_that_is_read_for_text(monkeypatch):
    world = World(monkeypatch, rows_of(2))
    await world.run()
    assert world.driver.page.mouse.turns == [], "the listing page was not scrolled; the posting tabs were"


# --- the night's read stores the board once, after the last tab -------------------------------------------------------


async def _stored(session) -> dict[str, str]:
    """The text each posting holds by its address, as every reader asks for it (docs/PRD.md 58: the cleaned copy, the
    column only for a posting with none): the writers no longer fill the column."""
    postings = (await session.scalars(select(JobPosting))).all()
    copies = await role_postings.copy_texts(session, postings)
    return {p.ext_id: role_postings.working_text(p, copies[p.id][0] if p.id in copies else None) for p in postings}


async def test_the_nights_read_stores_the_text_with_the_board_and_a_text_held_is_not_opened_again(js, monkeypatch):
    await browser_world(extra_sites=False)
    await _live_site()
    world = World(monkeypatch, [row(1), row(2)])
    world.driver.failing = {f"https://{HOST}/job/2"}

    async def night(day: int) -> dict:
        async with db.session_factory()() as session:
            _built_in, reads = await site_reads.plan(session, OWNER, [])
            fetch = polite.Fetcher()
            try:
                counts = await site_reads.refresh(session, OWNER, fetch, reads, NOW + timedelta(days=day))
            finally:
                await fetch.close()
            await session.commit()
        return counts

    counts = await night(0)
    assert counts["new"] == 2 and counts["failed"] == 0
    async with db.session_factory()() as session:
        stored = await _stored(session)
    assert stored["/job/1"] == BODY.strip() and not stored["/job/2"], "a failed tab is stored without text"
    first_night = list(world.driver.clicks)
    assert first_night == [f"https://{HOST}/job/1", f"https://{HOST}/job/2"]

    world.driver.failing = set()
    world.listing.word, world.listing.page, world.listing.searched = "", 0, False
    await night(1)
    assert world.driver.clicks[len(first_night):] == [f"https://{HOST}/job/2"], "only the one without text is opened"
    async with db.session_factory()() as session:
        stored = await _stored(session)
    assert stored["/job/2"] == BODY.strip()


async def test_a_row_abroad_is_never_opened_and_the_sift_stops_it_with_the_place_rule_and_makes_no_role(js,
                                                                                                          monkeypatch):
    """R-BRD-03: the place screen keeps the abroad row's tab shut, the night stores it with no text, and the sift stops
    it with the location gate's own sentence, so no role is made of it; the row at home is read and goes on."""
    from app.jobsearch.gating import sift
    from app.jobsearch.models import Opportunity
    from app.jobsearch.profile import store as profile_store
    from app.jobsearch.profile.gates import location_says
    from tests.jobsearch.text_layers import raw_text_of
    from tests.support import PROFILE

    gates = {"location": {"remote": {"on": True, "locations": ["United States"]},
                          "hybrid": {"on": True, "locations": ["Oakfield, OH"]},
                          "in_person": {"on": True, "locations": ["Oakfield, OH"]}}}
    await browser_world(extra_sites=False)
    await _live_site()
    world = World(monkeypatch, [row(1, "Budapest, Hungary"), row(2, "Oakfield, OH")])
    async with db.session_factory()() as session:
        await profile_store.save(session, OWNER, "gates", {**PROFILE["gates"], **gates}, by="test")
        await session.commit()
    async with db.session_factory()() as session:
        _built_in, reads = await site_reads.plan(session, OWNER, [])
        fetch = polite.Fetcher()
        try:
            await site_reads.refresh(session, OWNER, fetch, reads, NOW)
        finally:
            await fetch.close()
        await session.commit()
    assert world.driver.clicks == [f"https://{HOST}/job/2"], "no click for the row abroad"
    async with db.session_factory()() as session:
        rows = {p.ext_id: p for p in (await session.scalars(select(JobPosting))).all()}
        assert set(rows) == {"/job/1", "/job/2"}, "the row abroad is stored all the same"
        assert not await raw_text_of(session, rows["/job/1"]) and await raw_text_of(session, rows["/job/2"])
        profile = await profile_store.current(session, OWNER)
        result = await sift.sift(session, OWNER, profile, now=NOW)
        assert result["stopped"] == {location_says(profile.gates.location): 1}
        assert rows["/job/1"].filtered_by == location_says(profile.gates.location)
        assert rows["/job/2"].filtered_by is None
        assert [c["posting"].ext_id for c in result["candidates"]] == ["/job/2"]
        made = (await session.scalars(select(Opportunity).where(Opportunity.title == rows["/job/1"].title))).all()
        assert made == [], "no role is made of the row abroad"


async def test_the_board_is_stored_once_and_only_after_the_last_tab_is_closed(js, monkeypatch):
    """R-BRD-09: one `postings.store` call for the board's 20 matching rows, made with no tab open and after every
    tab was clicked and read (count calls, not commits: the store is sliced)."""
    await browser_world(extra_sites=False)
    await _live_site()
    world = World(monkeypatch, rows_of(20))
    calls: list[tuple[int, int, int]] = []
    real = site_reads.postings.store

    async def spy(*args, **kwargs):
        calls.append((world.driver.open_now, len(world.driver.clicks), world.driver.max_open))
        return await real(*args, **kwargs)

    monkeypatch.setattr(site_reads.postings, "store", spy)
    async with db.session_factory()() as session:
        _built_in, reads = await site_reads.plan(session, OWNER, [])
        fetch = polite.Fetcher()
        try:
            await site_reads.refresh(session, OWNER, fetch, reads, NOW)
        finally:
            await fetch.close()
        await session.commit()
    assert len(world.driver.clicks) == 20 and world.driver.open_now == 0
    assert calls == [(0, 20, world.driver.max_open)], "one store, no tab open, every tab already opened"


def test_the_visit_constants_are_the_owners(monkeypatch):
    assert board_visit.BATCH_START == 8 and board_visit.MAX_OPEN == 15 and board_visit.READ_SECONDS == (30.0, 60.0)
    assert board_visit.FREE_MEMORY_MIN == int(1.5 * GB) and board_visit.BROWSER_MEMORY_MAX == 3 * GB


def test_free_memory_is_read_on_this_machine():
    got = board_visit.free_bytes()
    assert got is None or got > 0


def test_a_missing_reading_is_no_reason_to_hold_back():
    assert board_visit.too_much(None, None) is None
    assert board_visit.too_much(board_visit.BROWSER_MEMORY_MAX, board_visit.FREE_MEMORY_MIN) is None
    assert SimpleNamespace  # the fakes above are plain


# --- the page loads of the visit take their job system's turn (the owner, 2026-11-24; PRD 28.18) -------------------


@pytest.fixture
def systems(monkeypatch):
    """Two made-up job systems: `example.test` (the recipe's host and siblings) is `sysa`, `other.test` is `sysb`."""
    from app.jobsearch import adapters
    from app.sites import registry

    boards = {"example.test": SimpleNamespace(key="sysa", kind="job_system", public_api=True),
              "other.test": SimpleNamespace(key="sysb", kind="job_system", public_api=False)}

    def for_host(host):
        host = (host or "").lower()
        return next((r for d, r in boards.items() if host == d or host.endswith("." + d)), None)

    monkeypatch.setattr(registry, "for_host", for_host)
    real = registry.current()

    class Stand:
        runbooks = list(boards.values())

        def __getattr__(self, name):
            return getattr(real, name)

    monkeypatch.setattr(registry, "current", Stand)
    monkeypatch.setitem(adapters.ADAPTERS, "sysa", object())
    monkeypatch.setitem(adapters.ADAPTERS, "sysb", object())
    return boards


async def _holding(group: str, site: str):
    """A task that holds the group's turn for `site` until `release` is set; returns (task, release)."""
    from app.jobsearch.fetch import groups

    held, release = asyncio.Event(), asyncio.Event()

    async def hold():
        async with groups.site_turn(group, site, groups.TURN):
            held.set()
            await release.wait()

    task = asyncio.create_task(hold())
    await held.wait()
    return task, release


async def _let_run():
    for _ in range(20):
        await asyncio.sleep(0)


async def test_a_background_tab_waits_for_another_site_of_its_job_system_and_loads_once_it_is_over(
        systems, monkeypatch):
    task, release = await _holding("system:sysa", "sibling.example.test")
    world = World(monkeypatch, rows_of(2))
    run = asyncio.create_task(world.run())
    await _let_run()
    assert world.driver.clicks == [], "no click, so no load, while another site of the system is being read"
    release.set()
    got = await run
    await task
    assert all(texts(got).values()), "the turn came, and both tabs were opened and read"


async def test_a_background_tab_of_a_different_job_system_does_not_wait(systems, monkeypatch):
    task, release = await _holding("system:sysb", "one.other.test")
    world = World(monkeypatch, rows_of(2))
    got = await asyncio.wait_for(world.run(), 5)
    release.set()
    await task
    assert all(texts(got).values()) and len(world.driver.clicks) == 2


async def test_a_background_tab_whose_turn_does_not_come_in_time_is_given_up_and_stored_without_text(
        systems, monkeypatch):
    from app.jobsearch.fetch import groups

    monkeypatch.setattr(groups, "PAGE_TURN_WAIT", 0.0)
    task, release = await _holding("system:sysa", "sibling.example.test")
    world = World(monkeypatch, rows_of(2))
    got = await world.run()
    release.set()
    await task
    assert world.driver.clicks == [] and world.driver.by_address == [], "nothing was loaded"
    assert len(got.postings) == 2 and all(v is None for v in texts(got).values())
    assert world.driver.open_now == 0


async def test_a_row_clicked_in_the_listings_tab_takes_its_turn_too_and_gives_up_past_the_wait(systems, monkeypatch):
    from app.jobsearch.fetch import groups

    task, release = await _holding("system:sysa", "sibling.example.test")
    world = World(monkeypatch, rows_of(1), ctrl=lambda href: False)  # no tab opens: a click in the listing
    run = asyncio.create_task(world.run())
    await _let_run()
    assert world.driver.in_place == [], "the row is not clicked while another site holds the turn"
    release.set()
    got = await run
    await task
    assert world.driver.in_place == [f"https://{HOST}/job/1"] and all(texts(got).values())
    assert world.driver.by_address == []

    monkeypatch.setattr(groups, "PAGE_TURN_WAIT", 0.0)
    task, release = await _holding("system:sysa", "sibling.example.test")
    late = World(monkeypatch, rows_of(1), ctrl=lambda href: False)
    got = await late.run()
    release.set()
    await task
    assert late.driver.in_place == [] and late.driver.by_address == [] and all(v is None for v in texts(got).values())
