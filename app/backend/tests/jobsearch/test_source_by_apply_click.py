"""A `source` item on any job board is tried by the app's code, which finds the role's original posting where the
listing's Apply leads (the owner, 2026-11-25: "finding a role's original posting is pulling a link: open the board's
listing, take where Apply leads"; his rule: never clicking Apply does not mean never clicking a button labelled Apply,
it means never signing in and submitting a resume). Fakes only: the app's browser is a stand-in, the click is a
stand-in that says where it landed, and no test reaches a network. Every site, name and address is made up."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import apply_click, takeable
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import pace as bp
from app.jobsearch.employers import core as employers
from app.jobsearch.models import Employer, Opportunity
from app.sites import registry, where
from app.sites.models import Site
from tests.builders import WORKER, browser_world, items, next_item
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_code import (
    CAREERS,
    CODE,
    _get,
    _notes_of_the_code_worker,
    _role,
    posting_page,
    serve,
    static_page,
)
from tests.support import DEFAULT_OWNER as OWNER

# The board's own reader (its signed-in, guest and capture parts) is the restricted folder's code, which the public copy
# leaves out: there no runbook names a reader, so no board is one only its own browser reads.
BOARD_CODE = Path(__file__).resolve().parents[2] / "restricted_runbooks" / "code"

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "example_world")

NOW = datetime(2026, 10, 9, 22, 0, tzinfo=UTC)
#: The listing of role 1 (a job board the owner lists, which is on no followed or code-read list) and the page it shows.
LISTING = "https://www.listings.example.test/jobs/view/1001"
#: Where each landing may be: the employer's own posting, its careers home, a job system's board, another board.
POSTING = CAREERS.format(n=1)
CAREERS_HOME = "https://careers.northwind1.test/"
SYSTEM_BOARD = "https://jobs.slugsys.test/initech1"
OTHER_BOARD = "https://www.thirdboard.test/job-detail/77"
LIST_PAGE = static_page(title="Open roles", extra="<ul><li>Programs Director 1</li><li>Head Chef</li></ul>")
BOARD_PAGE = posting_page(body="<button class='go'>Apply</button>")


@pytest.fixture
def world(monkeypatch):
    """The browser shows `shown[url]`; a click on a listing lands where `lands[url]` says and is counted in `clicks`."""
    seen = SimpleNamespace(shown={LISTING: BOARD_PAGE}, lands={}, clicks=[], asked=[])

    async def open_page(url: str) -> browser_code.Page:
        seen.asked.append(url)
        if url not in seen.shown:
            raise browser_code.BrowserUnavailable("no browser in tests")
        return browser_code.Page(url, 200, seen.shown[url])

    async def click_apply(url: str) -> apply_click.Landing:
        seen.clicks.append(url)
        return seen.lands[url]

    async def no_wait(_seconds: float) -> None:
        return None

    monkeypatch.setattr(browser_code, "open_page", open_page)
    monkeypatch.setattr(browser_code, "sleep", no_wait)
    monkeypatch.setattr(apply_click, "click_apply", click_apply)
    yield seen
    bp.code_running(OWNER, False)


def lands(url: str, html: str = "", status: int = 200) -> apply_click.Landing:
    return apply_click.Landing(clicked=True, url=url, status=status, html=html, moved=True)


async def _employer_role(n: int = 1, **fields):
    async with db.session_factory()() as session:
        employer = await employers.make(session, OWNER, f"Initech {n}")
        employer.website = f"https://www.northwind{n}.test"  # a careers page is kept only on the employer's own site
        await session.commit()
        employer_id = employer.id
    return employer_id, await _role(n, employer_id=employer_id, **fields)


async def _try(n_times: int = 1, *, takes: bool = True) -> None:
    bp.code_running(OWNER, True)
    for i in range(n_times):
        assert await browser_code.code_once(OWNER, CODE, NOW + timedelta(seconds=30 * i)) is takes


async def _refresh() -> None:
    from app.jobsearch.browser import queue as bq

    async with db.session_factory()() as session:
        await bq.refresh(session, OWNER, NOW)
        await session.commit()


async def _sessions_were_given_nothing() -> None:
    row = (await items(kind="source"))[0]
    assert row.leased_by is None
    got = await next_item(WORKER, NOW + timedelta(seconds=5))
    assert got.get("item", {}).get("kind") != "source", "no session is given the item"


# --- the label of the control ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("label", ["Apply", "apply now", " Apply  on company site ", "Apply on employer site",
                                   "Apply on the company's website", "APPLY"])
def test_a_control_labelled_apply_is_the_one_to_click(label):
    assert apply_click.is_apply_label(label)


@pytest.mark.parametrize("label", ["Easy Apply", "Applications", "Applied", "Apply for alerts", "Save", "",
                                   "Sign in to apply"])
def test_any_other_control_is_left_alone(label):
    assert not apply_click.is_apply_label(label)


# --- a board the old list did not name is tried by code -------------------------------------------------------------


async def test_a_board_that_was_on_no_list_is_tried_by_code_first(js, world):
    await browser_world(extra_sites=False)
    await _role(1)
    await _refresh()
    row = (await items(kind="source"))[0]
    assert "listings.example.test" not in bp.code_source_domains(), "the board is on neither list the code knew"
    assert takeable.code_first(row), "the item waits for the app's code, not for a session"


async def test_the_address_the_pages_data_names_is_found_with_no_click(js, world, monkeypatch):
    await browser_world(extra_sites=False)
    role_id = await _role(1)
    world.shown[LISTING] = posting_page(body=f'<script>{{"companyApplyUrl":"{POSTING}"}}</script>')
    serve(monkeypatch, {POSTING: (200, posting_page())})
    await _try()
    assert world.asked == [LISTING] and world.clicks == [], "read from the page's data: nothing was clicked"
    role = await _get(Opportunity, role_id)
    assert (role.source_url, role.source_kind) == (POSTING, "employer")
    assert (await items(kind="source"))[0].last_result == "found"


# --- the address that appears only after a click --------------------------------------------------------------------


async def test_the_address_apply_leads_to_is_found_by_one_click_and_no_session_is_used(js, world, monkeypatch):
    await browser_world(extra_sites=False)
    role_id = await _role(1)
    world.lands[LISTING] = lands(POSTING, posting_page())
    serve(monkeypatch, {POSTING: (200, posting_page())})
    await _try()
    assert world.clicks == [LISTING], "exactly one click"
    role = await _get(Opportunity, role_id)
    assert (role.source_url, role.source_kind) == (POSTING, "employer")
    row = (await items(kind="source"))[0]
    assert (row.state, row.last_result, row.leased_by) == ("done", "found", None)


async def test_an_apply_that_leads_to_a_dead_link_lets_the_role_go_with_no_session(js, world):
    await browser_world(extra_sites=False)
    role_id = await _role(1)
    world.lands[LISTING] = lands(POSTING, "Not found", status=404)
    await _try()
    assert world.clicks == [LISTING]
    row = (await items(kind="source"))[0]
    assert (row.state, row.last_result) == ("done", "gone")
    assert "dead link" in (row.last_note or "")
    assert (await _get(Opportunity, role_id)).status != "second_impression", "the role is let go"


async def test_an_apply_that_leads_to_a_page_saying_the_job_is_gone_lets_the_role_go(js, world):
    await browser_world(extra_sites=False)
    await _role(1)
    gone = static_page(title="Programs Director 1", words="This job is no longer available. No longer accepting "
                                                         "applications.")
    world.lands[LISTING] = lands(POSTING, gone)
    await _try()
    assert (await items(kind="source"))[0].last_result == "gone"


# --- the employer's career site --------------------------------------------------------------------------------------


async def test_an_apply_that_leads_to_the_employers_career_site_adds_it_once_and_uses_no_session(js, world):
    await browser_world(extra_sites=False)
    employer_id, _ = await _employer_role(1)
    world.lands[LISTING] = lands(CAREERS_HOME, LIST_PAGE)
    await _try()
    employer = await _get(Employer, employer_id)
    assert employer.careers_url == CAREERS_HOME
    row = (await items(kind="source"))[0]
    assert (row.state, row.last_result, row.leased_by) == ("stuck", "not_found", None)
    assert "career site" in (row.last_note or "")
    await _sessions_were_given_nothing()


async def test_the_career_site_of_a_second_role_of_the_employer_makes_no_second_site(js, world):
    await browser_world(extra_sites=False)
    employer_id, _ = await _employer_role(1)
    second = "https://www.listings.example.test/jobs/view/1002"
    await _role(2, employer_id=employer_id, url=second, company="Initech 1")
    world.shown[second] = BOARD_PAGE
    world.lands[LISTING] = lands(CAREERS_HOME, LIST_PAGE)
    world.lands[second] = lands(CAREERS_HOME + "?ref=2", LIST_PAGE)
    await _try(2)
    assert sorted(world.clicks) == sorted([LISTING, second])
    async with db.session_factory()() as session:
        await where.seed_employer_sites(session, OWNER)
        await where.seed_employer_sites(session, OWNER)
        await session.commit()
        sites = (await session.scalars(select(Site).where(Site.employer_id == employer_id))).all()
    assert [s.url for s in sites] == [CAREERS_HOME]
    assert (await _get(Employer, employer_id)).careers_url == CAREERS_HOME


async def test_a_job_systems_board_root_is_the_employers_board_and_career_site(js, world):
    await browser_world(extra_sites=False)
    employer_id, _ = await _employer_role(1)
    world.lands[LISTING] = lands(SYSTEM_BOARD, LIST_PAGE)
    await _try()
    employer = await _get(Employer, employer_id)
    assert employer.ats == "slugsys" and employer.careers_url == SYSTEM_BOARD
    assert (await items(kind="source"))[0].leased_by is None


async def test_a_job_systems_posting_gives_the_employers_board_from_the_address_alone(js):
    """No page, no session: the resolution pass reads the posting's own address (`resolve.from_links`)."""
    from app.jobsearch.employers import resolve

    await browser_world(extra_sites=False)
    employer_id, _ = await _employer_role(
        1, url="https://jobs.slugsys.test/initech1/0a1b2c3d-0a1b-0a1b-0a1b-0a1b2c3d4e5f")
    async with db.session_factory()() as session:
        await resolve.from_links(session, OWNER)
        await session.commit()
    employer = await _get(Employer, employer_id)
    assert employer.ats == "slugsys" and employer.careers_url == SYSTEM_BOARD


# --- another job board ------------------------------------------------------------------------------------------------


async def test_an_apply_that_leads_to_another_job_board_is_skipped_for_good_with_no_session(js, world):
    await browser_world(extra_sites=False)
    employer_id, _ = await _employer_role(1)
    world.lands[LISTING] = lands(OTHER_BOARD, posting_page())
    await _try()
    assert world.clicks == [LISTING], "no chase: the other board is not opened"
    assert world.asked == [LISTING]
    row = (await items(kind="source"))[0]
    assert (row.state, row.last_result, row.leased_by) == ("stuck", "not_found", None)
    assert row.last_note == "Apply leads to another job board"
    assert (await _get(Employer, employer_id)).careers_url is None, "a board is no employer's career site"
    await _sessions_were_given_nothing()


async def test_an_apply_that_lands_on_the_www_form_of_the_same_board_stays_on_the_board(js, world):
    await browser_world(extra_sites=False)
    role_id = await _role(1)
    world.lands[LISTING] = lands(LISTING.replace("://www.", "://"), BOARD_PAGE)
    await _try()
    row = (await items(kind="source"))[0]
    assert (row.state, row.last_result) == ("done", "easy_apply"), "the same board, not another job board"
    assert (await _get(Opportunity, role_id)).source_url == LISTING


# --- Apply that stays on the board -----------------------------------------------------------------------------------


async def test_an_apply_that_stays_on_the_board_is_the_listings_own_easy_apply_after_one_click(js, world):
    await browser_world(extra_sites=False)
    role_id = await _role(1)
    world.lands[LISTING] = apply_click.Landing(clicked=True, url=LISTING, status=200, html=BOARD_PAGE, moved=False)
    await _try()
    assert world.clicks == [LISTING]
    row = (await items(kind="source"))[0]
    assert (row.state, row.last_result) == ("done", "easy_apply")
    role = await _get(Opportunity, role_id)
    assert (role.source_url, role.source_kind) == (LISTING, "board")
    assert "Five years of programs experience" in (role.description or "")


async def test_an_apply_that_stays_on_the_board_with_no_readable_text_is_not_found(js, world):
    await browser_world(extra_sites=False)
    await _role(1)
    world.shown[LISTING] = static_page(title="Programs Director 1", words="short")
    world.lands[LISTING] = apply_click.Landing(clicked=True, url=LISTING, status=200, html="", moved=False)
    await _try()
    row = (await items(kind="source"))[0]
    assert (row.last_result, row.leased_by) == ("not_found", None)
    assert row.state == "waiting", "an ordinary counted try, not a final one"


# --- what code cannot do goes to a session, with the reason logged ----------------------------------------------------


async def test_a_listing_with_no_apply_control_goes_to_a_session_with_the_reason_and_the_host_logged(js, world):
    await browser_world(extra_sites=False)
    await _role(1)
    world.lands[LISTING] = apply_click.Landing(clicked=False)
    await _try()
    row = (await items(kind="source"))[0]
    assert (row.state, row.tries, row.code_at) == ("waiting", 0, NOW)
    notes = await _notes_of_the_code_worker()
    assert any("no Apply control" in n for n in notes), notes
    assert (await next_item(WORKER, NOW + timedelta(seconds=20)))["item"]["kind"] == "source"


async def test_a_sign_in_wall_before_the_click_is_left_as_it_was_and_nothing_is_clicked(js, world):
    await browser_world(extra_sites=False)
    await _role(1)
    world.shown[LISTING] = static_page(title="Join now to see", words="Sign in to view this job. Join now to see.")
    await _try()
    assert world.clicks == []
    assert (await items(kind="source"))[0].code_at == NOW, "passed on, as today"


async def test_an_apply_that_lands_on_a_sign_in_page_goes_to_a_session_and_adds_no_career_site(js, world):
    """R-LCH-11: the app never signs in, so a sign-in landing is left to a session (no try used) and kept nowhere."""
    await browser_world(extra_sites=False)
    employer_id, _ = await _employer_role(1)
    sign_in = "https://careers.northwind1.test/account/signin"
    world.lands[LISTING] = lands(sign_in, static_page(title="Join now to see",
                                                      words="Sign in to view this job. Join now to see."))
    await _try()
    assert world.clicks == [LISTING], "one click, no second press on the sign-in page"
    row = (await items(kind="source"))[0]
    assert (row.state, row.tries, row.code_at) == ("waiting", 0, NOW)
    assert (await _get(Employer, employer_id)).careers_url is None
    assert (await _get(Opportunity, row.role_id)).source_url is None
    notes = await _notes_of_the_code_worker()
    assert any("sign-in page at careers.northwind1.test" in n for n in notes), notes


async def test_a_landing_that_is_a_bot_check_is_a_refusal_of_that_host_not_a_posting(js, world):
    from tests.support import CHECK_PAGE

    await browser_world(extra_sites=False)
    role_id = await _role(1)
    world.lands[LISTING] = lands(POSTING, CHECK_PAGE, status=403)
    await _try()
    row = (await items(kind="source"))[0]
    assert row.state != "done" and (await _get(Opportunity, role_id)).source_url is None


async def test_a_host_that_is_resting_is_not_tried(js, world):
    from app.jobsearch.fetch import host_stops

    await browser_world(extra_sites=False)
    await _role(1)
    await _refresh()
    async with db.session_factory()() as session:
        await host_stops.stop(session, OWNER, host_stops.scope_key(LISTING), NOW, "a refusal", rest=True)
        await session.commit()
    await _try(takes=False)
    assert world.asked == [] and world.clicks == [], "no page opened, nothing clicked"


@pytest.mark.skipif(not BOARD_CODE.is_dir(), reason="the board's own reader is not in this image")
async def test_a_listing_on_a_board_only_its_own_browser_reads_is_never_opened_or_clicked_here(js, world):
    from app.sites.registry import Registry
    from app.sites.schema import Runbook

    await browser_world(extra_sites=False)
    real = registry.current()
    made = Runbook.model_validate({"schema": 1, "key": "ownlist", "name": "Ownlist", "kind": "board",
                                   "hosts": ["listings.example.test"], "reader": "ownlistfeed"})
    reg = Registry([*real.runbooks, made], real.problems, restricted_present=real.restricted_present,
                   terms=real._terms, hook_folder=real._hook_folder)
    with registry.replaced(reg):
        await _role(1)
        await _try(takes=False)
    assert world.asked == [] and world.clicks == [], "its own browser reads it, or nothing does"


# --- the click itself, over a scripted page browser ------------------------------------------------------------------


class _Tab:
    def __init__(self, pages: list):
        self.context = SimpleNamespace(pages=pages)
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class _Driver:
    """A scripted page driver: answers the questions the click asks, records what it does, and moves the tab (or opens
    one) when the control is clicked."""

    def __init__(self, tab: _Tab, *, found=True, href=None, goes="same", start="https://board.test/jobs/1",
                 end="https://employer.test/jobs/9"):
        self.tab, self.found, self.href, self.goes, self.start, self.end = tab, found, href, goes, start, end
        self.popup = _Tab(tab.context.pages)
        self.clicked: list[str] = []
        self.typed: list[str] = []

    async def navigate(self, tab, url):
        from app.jobsearch.browser import camoufox

        return camoufox.Navigated(200, url)  # the listing's own load, judged as any load is (2.57.3, finding 4)

    async def click_nth(self, tab, selector: str, index: int) -> bool:
        self.clicked.append((selector, index))
        if self.goes == "tab":
            tab.context.pages.append(self.popup)
        return True

    async def evaluate(self, tab, expression: str):
        if expression == apply_click.FIND_JS:
            return json.dumps({"found": self.found, "label": "Apply", "href": self.href, "index": 3})
        if expression == apply_click.HREF_JS:
            if tab is self.popup or (self.clicked and self.goes == "same"):
                return self.end
            return self.start
        if expression == "document.readyState":
            return "complete"
        if expression == browser_code._TEXT_LENGTH:  # the listing has drawn: a whole page's text
            return 5000
        if expression.startswith("(() => {") and "responseStatus" in expression:
            return json.dumps({"url": self.end, "status": 200, "html": "<html>employer</html>"})
        raise AssertionError(f"the click asked the page something else: {expression[:60]}")


def _browser(monkeypatch, **kwargs):
    from contextlib import asynccontextmanager

    from app.jobsearch.browser import camoufox

    tab = _Tab([])
    tab.context.pages.append(tab)
    driver = _Driver(tab, **kwargs)

    class _Shared:
        @asynccontextmanager
        async def tab(self, host):
            yield driver, tab

    async def no_wait(_seconds: float) -> None:
        return None

    monkeypatch.setattr(camoufox, "shared", lambda: _Shared())
    monkeypatch.setattr(browser_code, "sleep", no_wait)
    return driver, tab


async def test_the_click_is_one_press_of_the_marked_control_and_types_or_submits_nothing(monkeypatch):
    driver, _ = _browser(monkeypatch, goes="same")
    got = await apply_click._in_camoufox(driver.start)
    assert driver.clicked == [(apply_click.CONTROLS, 3)] and driver.typed == [], \
        "one real click on the control the page read named, nothing typed"
    assert (got.clicked, got.moved, got.url) == (True, True, driver.end)
    assert got.opened == ()


async def test_a_tab_the_click_opens_is_read_and_closed(monkeypatch):
    driver, _ = _browser(monkeypatch, goes="tab")
    got = await apply_click._in_camoufox(driver.start)
    assert (got.clicked, got.moved, got.url) == (True, True, driver.end)
    assert driver.popup.closed, "the tab the click opened is closed after it is read"


async def test_a_click_that_changes_nothing_is_a_page_that_stayed(monkeypatch):
    driver, _ = _browser(monkeypatch, goes="none")
    got = await apply_click._in_camoufox(driver.start)
    assert (got.clicked, got.moved, got.url) == (True, False, driver.start)


async def test_with_no_apply_control_nothing_is_clicked(monkeypatch):
    driver, _ = _browser(monkeypatch, found=False)
    got = await apply_click._in_camoufox(driver.start)
    assert got.clicked is False and got.why == apply_click.NO_CONTROL and driver.clicked == []


async def test_an_apply_link_to_a_board_only_its_own_browser_reads_is_not_clicked(monkeypatch):
    driver, _ = _browser(monkeypatch, href="https://www.ownbrowser.test/apply")
    monkeypatch.setattr(registry, "own_browser", lambda address: "ownbrowser.test" in (address or ""))
    got = await apply_click._in_camoufox(driver.start)
    assert got.clicked is False and driver.clicked == []


async def test_a_listing_on_a_board_only_its_own_browser_reads_is_never_opened_for_the_click(monkeypatch):
    monkeypatch.setattr(registry, "own_browser", lambda address: "ownbrowser.test" in (address or ""))
    with pytest.raises(browser_code.BrowserUnavailable):
        await apply_click.click_apply("https://www.ownbrowser.test/jobs/1")


def test_the_apply_finder_never_picks_a_button_that_submits_a_form():
    """R-LCH-11: the finder skips a form's submit button, and the controls it may press hold no form field."""
    assert "!submits(e)" in apply_click.FIND_JS
    assert "e.form" in apply_click.FIND_JS and "'submit'" in apply_click.FIND_JS
    assert "input" not in apply_click.CONTROLS, "an input (a text box or a submit) is never a control to press"
