"""The code worker's refusals and settle (the deep review of the browser queue, findings 1, 4, 5, 6, 37, 46). Fakes
only: the page browser, the click and the polite fetch are stand-ins. Every site and address is made up."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from app.jobsearch.browser import apply_click, rested_page
from app.jobsearch.browser import code as bc
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import reader as br
from app.jobsearch.fetch import host_stops, polite
from app.jobsearch.postings import index as postings
from app.sites import skills
from tests.builders import WORKER, browser_world, in_session, next_item
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_code import CAREERS, CODE, _sourced, posting_page
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "example_world")

NOW = datetime(2026, 10, 9, 22, 0, tzinfo=UTC)
EMPLOYER_PAGE = "https://careers.deepco1.test/jobs/7"
BOARD = "https://www.deepboard.test/jobs/view/9"
BOARD_PAGE = posting_page(body="<button class='go'>Apply</button>")


def _job(link: str, **fields) -> bc.Job:
    return bc.Job(item_id="i-1", kind=fields.pop("kind", bp.SOURCE), link=link, domain=bc._host(link),
                  title="Programs Director 1",
                  named=False, **fields)


@pytest.fixture
def browser(monkeypatch):
    seen = SimpleNamespace(shown={}, asked=[], clicks=[], landing=None)

    async def open_page(url: str) -> bc.Page:
        seen.asked.append(url)
        return seen.shown[url]

    async def click_apply(url: str) -> apply_click.Landing:
        seen.clicks.append(url)
        return seen.landing

    async def no_wait(_seconds: float) -> None:
        return None

    async def turn() -> None:
        return None

    seen.turn = turn
    monkeypatch.setattr(bc, "open_page", open_page)
    monkeypatch.setattr(bc, "sleep", no_wait)
    monkeypatch.setattr(apply_click, "click_apply", click_apply)
    monkeypatch.setattr(bc, "is_board_link", lambda link, _hosts=frozenset(): link.startswith(BOARD.rsplit("/", 2)[0]))
    return seen


# --- 1: a refusal of the employer's own page is handed back, not dropped ---


async def test_an_employer_page_that_answers_429_is_handed_back_blocked_by_a_source_item(browser):
    browser.shown[EMPLOYER_PAGE] = bc.Page(EMPLOYER_PAGE, 429, "<html>slow down</html>")
    got = await bc.source_by_code(_job(EMPLOYER_PAGE), frozenset(), browser.turn)
    assert got is not None and got["result"] == bp.BLOCKED
    assert "429" in got["note"]
    assert browser.asked == [EMPLOYER_PAGE], "the refused page is loaded once"


# --- 4: a listing that did not show itself is no word on its Apply ---


def _board_job(**fields) -> bc.Job:
    return _job(BOARD, code_only=True, **fields)


async def _source_with(browser, landing: apply_click.Landing) -> dict | None:
    browser.shown[BOARD] = bc.Page(BOARD, 200, BOARD_PAGE)
    browser.landing = landing
    return await bc.source_by_code(_board_job(), frozenset({"www.deepboard.test"}), browser.turn)


async def test_a_reload_that_showed_a_bot_check_is_blocked_and_never_a_final_not_found(browser):
    got = await _source_with(browser, apply_click.Landing(False, status=403, check=True, why="a bot check"))
    assert got is not None and got["result"] == bp.BLOCKED
    assert not got.get("final")


async def test_a_reload_answered_429_is_a_rest_not_a_final_not_found(browser):
    got = await _source_with(browser, apply_click.Landing(False, status=429, why=apply_click.NO_CONTROL))
    assert got is not None and got["result"] == bp.BLOCKED


async def test_a_thin_reload_with_no_apply_control_is_never_final(browser):
    got = await _source_with(browser, apply_click.Landing(False, why=apply_click.NO_CONTROL, thin=True))
    assert got is None or not got.get("final")


async def test_a_full_listing_with_no_apply_control_is_still_settled_for_good(browser):
    got = await _source_with(browser, apply_click.Landing(False, why=apply_click.NO_CONTROL))
    assert got is not None and got["result"] == bp.NOT_FOUND and got["final"] is True


async def test_a_reload_answered_404_is_gone(browser):
    got = await _source_with(browser, apply_click.Landing(False, status=404, why=apply_click.NO_CONTROL))
    assert got is not None and got["result"] == bp.GONE


# --- 5: a recipe's refusal ends the read, the same page is not loaded again ---


def _recipe_job(**fields) -> bc.Job:
    return _job(EMPLOYER_PAGE, kind=bp.READ, recipe={"x": 1}, recipe_id="r-1", **fields)


@pytest.fixture
def recipe(monkeypatch, browser):
    """The posting recipe's own read raises `raises`; the page the browser would show is counted."""
    state = SimpleNamespace(raises=None)

    class Fetch:
        async def close(self) -> None:
            return None

    async def read_posting(_fetch, _recipe, _link):
        raise state.raises

    monkeypatch.setattr(polite, "make", lambda: Fetch())
    monkeypatch.setattr(skills, "parse_recipe", lambda _r: skills.PostingRecipe.model_construct())
    monkeypatch.setattr(skills, "read_posting", read_posting)
    browser.shown[EMPLOYER_PAGE] = bc.Page(EMPLOYER_PAGE, 200, posting_page())
    return state


async def test_a_recipe_refused_by_the_host_stops_the_item_and_the_page_is_not_loaded(recipe, browser, monkeypatch):
    recipe.raises = polite.Refused("the host refused the app")
    # the fetcher records the refusal's pause before it raises (`Fetcher._refused`): a stop is in force
    monkeypatch.setattr(host_stops, "stopped_reason", lambda *_a, **_k: "the host refused the app")
    job = _recipe_job()
    assert await bc.read_by_code(job, frozenset(), browser.turn) is None
    assert job.stopped and "refused" in job.stopped
    assert browser.asked == []


async def test_a_recipe_answered_429_is_handed_back_blocked_and_the_page_is_not_loaded(recipe, browser):
    recipe.raises = skills.SkillError("answered 429", 429)
    got = await bc.read_by_code(_recipe_job(), frozenset(), browser.turn)
    assert got is not None and got["result"] == bp.BLOCKED
    assert browser.asked == []


async def test_a_recipe_met_by_a_challenge_document_is_blocked(recipe, browser):
    recipe.raises = skills.SkillError("showed a bot check", 202)
    got = await bc.read_by_code(_recipe_job(), frozenset(), browser.turn)
    assert got is not None and got["result"] == bp.BLOCKED


async def test_a_recipe_closed_by_robots_txt_still_falls_back_to_the_page_browser(recipe, browser):
    recipe.raises = polite.RobotsRefused("robots.txt asks not to read it")
    got = await bc.read_by_code(_recipe_job(), frozenset(), browser.turn)
    assert browser.asked == [EMPLOYER_PAGE]
    assert got is not None and got["result"] == bp.TEXT


async def test_a_recipe_whose_site_changed_still_falls_back_to_the_page_browser(recipe, browser):
    recipe.raises = skills.SkillError("the page changed shape")
    job = _recipe_job()
    got = await bc.read_by_code(job, frozenset(), browser.turn)
    assert browser.asked == [EMPLOYER_PAGE] and got is not None
    assert job.recipe_ran, "a recipe that ran and found a changed site is a failed read of it"


async def test_a_recipe_that_met_a_down_site_ran_no_read(recipe, browser):
    recipe.raises = httpx.ConnectError("down")
    job = _recipe_job()
    await bc.read_by_code(job, frozenset(), browser.turn)
    assert not job.recipe_ran


# --- 37: a job system's "gone" ends the read ---


async def test_a_job_systems_closed_answer_is_gone_and_the_page_is_not_loaded(monkeypatch, browser):
    link = "https://jobs.deepsys.test/co/abc"

    async def read_link(_api, _link, _employer=None):
        return postings.Reading(None, {}, "the system says it is gone")

    class Api:
        async def close(self) -> None:
            return None

    monkeypatch.setattr(postings, "read_link", read_link)
    monkeypatch.setattr(polite, "make", lambda: Api())
    monkeypatch.setattr(bc, "_parse", lambda _job: SimpleNamespace(read=SimpleNamespace()))
    monkeypatch.setattr(bc, "_feed", lambda _found: False)
    monkeypatch.setattr(rested_page, "page_only", lambda _link: False)
    got = await bc.read_by_code(_job(link, kind=bp.READ), frozenset(), browser.turn)
    assert got is not None and got["result"] == bp.GONE
    assert browser.asked == []


# --- 46: the digest of a refused page says so ---


async def test_a_digest_of_a_page_the_site_refused_says_blocked_and_keeps_no_text(js, monkeypatch, browser):
    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    browser.shown[link] = bc.Page(link, 200, posting_page(title="Head Chef"))
    bp.code_running(OWNER, True)
    await bc.code_once(OWNER, CODE, NOW)  # code passes it on to a session
    got = await next_item(WORKER, NOW + timedelta(seconds=20))
    link = got["item"]["link"]
    browser.shown[link] = bc.Page(link, 429, "<html>slow down</html>")
    digested = await in_session(WORKER, lambda s: bc.page_digest(s, OWNER, link, NOW))
    assert digested["ok"] is False and digested["result"] == bp.BLOCKED
    assert "429" in digested["reason"]
    with pytest.raises(br.BrowserError, match="no whole text from browser.page_digest"):
        await in_session(WORKER, lambda s: bc.digest_text(s, OWNER, got["item"]["item_id"], None))


# --- 6: only a read the recipe made is counted in its health ---


@pytest.fixture
def health(js, monkeypatch, browser):
    """A read item of a host with a posting recipe: what `note_posting_read` is told is recorded."""
    from app.jobsearch.browser.recipes import live as recipe_live

    noted: list[bool] = []

    async def posting_recipe_for(_reader, _owner, _link):
        return SimpleNamespace(recipe={"x": 1}, id="r-1")

    async def note_posting_read(_session, _row_id, ok, _now=None):
        noted.append(ok)

    async def no_page(_reader, _owner, _link):
        return None

    monkeypatch.setattr(recipe_live, "posting_recipe_for", posting_recipe_for)
    monkeypatch.setattr(recipe_live, "page_recipe_for", no_page)
    monkeypatch.setattr(recipe_live, "note_posting_read", note_posting_read)
    return noted


async def _try_a_read(monkeypatch, reads) -> None:
    await browser_world(extra_sites=False)
    await _sourced(1)
    monkeypatch.setattr(bc, "read_by_code", reads)
    assert await bc.code_once(OWNER, CODE, NOW) is True


async def test_a_held_try_adds_no_failed_read_to_the_recipes_health(health, monkeypatch):
    async def held(_job, _hosts, _turn):
        raise bc.LeaseHeld("another site of this job system is being read now")

    await _try_a_read(monkeypatch, held)
    assert health == []


async def test_a_try_stopped_by_a_refusal_adds_no_failed_read(health, monkeypatch):
    async def refused(job, _hosts, _turn):
        job.stopped = "the host refused"

    await _try_a_read(monkeypatch, refused)
    assert health == []


async def test_a_recipe_that_ran_and_gave_no_text_is_one_failed_read(health, monkeypatch):
    async def ran_empty(job, _hosts, _turn):
        job.recipe_ran = True

    await _try_a_read(monkeypatch, ran_empty)
    assert health == [False]


async def test_a_recipe_that_gave_the_text_is_one_good_read(health, monkeypatch):
    async def gave_text(_job, _hosts, _turn):
        return {"result": bp.TEXT, "text": "x" * 10, "via_recipe": True}

    await _try_a_read(monkeypatch, gave_text)
    assert health == [True]


# --- 4: the click's own load of the listing is judged ---


async def test_a_listing_whose_bot_check_stayed_is_never_asked_for_its_apply(monkeypatch):
    from app.jobsearch.browser import camoufox
    from tests.jobsearch.test_source_by_apply_click import _browser

    driver, _ = _browser(monkeypatch, found=False)

    async def navigate(_tab, url):
        return camoufox.Navigated(403, url, check=camoufox.STAYS)

    monkeypatch.setattr(driver, "navigate", navigate)
    got = await apply_click._in_camoufox(driver.start)
    assert (got.clicked, got.check, got.status) == (False, True, 403) and driver.clicked == []


async def test_a_listing_that_never_drew_is_a_thin_page_not_a_page_with_no_apply(monkeypatch):
    from tests.jobsearch.test_source_by_apply_click import _browser

    driver, _ = _browser(monkeypatch, found=False)
    real = driver.evaluate

    async def evaluate(tab, expression):
        return 0 if expression == bc._TEXT_LENGTH else await real(tab, expression)

    monkeypatch.setattr(driver, "evaluate", evaluate)
    got = await apply_click._in_camoufox(driver.start)
    assert got.clicked is False and got.why == apply_click.NO_CONTROL and got.thin is True
