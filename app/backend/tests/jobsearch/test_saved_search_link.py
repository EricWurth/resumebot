"""A posting whose stored link is a saved search on a careers home is found through the board's own search (the owner,
2026-12-06, answering "one careers system's posting links are saved searches that never open to the posting;
alternative: open the employer's board and search for it the way a person would": "Yes."; docs/PRD.md 28.5j). The link
is never opened cold; the owner's own title words are the only thing typed; the row of the posting is clicked and read;
no matching row settles the item once as gone; an ordinary posting link goes as ever. A fake tab stands in for the
page browser, every host, title and number is made up."""


import pytest

from app import db
from app.jobsearch import posting_link as pl
from app.jobsearch.browser import code as bc
from app.jobsearch.browser import items as browser_door
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser.recipes import board_search, page_run
from app.sites import address_rules, registry
from app.sites.registry import Registry
from app.sites.schema import Runbook
from tests.jobsearch.test_person_read import BASE, BODY, RECIPE, FakeDriver, FakeTab, World, listed
from tests.support import OWNER, save_criteria

HOST = "jobs.example.test"
SAVED = f"{BASE}?c=77&d=Acme&keyword=26-3873"
POSTING = f"{BASE}/job/Oakfield/Role-1_R1"
WORDS = "Programs Lead"


@pytest.fixture(autouse=True)
def a_careers_system_whose_saved_searches_carry_a_keyword():
    doc = {"schema": 1, "key": "careersbox", "name": "Careersbox", "kind": "host", "hosts": ["example.test"],
           "address": {"one_posting": [{"query": {"jobid": "any"}}], "keep_query": ["c", "d", "keyword"],
                       "search_query": ["keyword"]}}
    with registry.replaced(Registry([Runbook.model_validate(doc)], restricted_present=True, terms=())):
        yield


class HtmlTab(FakeTab):
    """The fake tab, which also answers the page's own HTML."""

    async def value(self, expression: str):
        if expression.startswith("/*rb:typable*/"):
            return True  # the search control is a text box
        if expression.startswith("/*rb:html*/"):
            return {"url": POSTING, "html": f"<html><body>{self.world.body}</body></html>"}
        return await super().value(expression)


@pytest.fixture
def world(monkeypatch):
    import contextlib

    w = World({WORDS: [listed(1), listed(2, "Programs Lead 2")]})

    @contextlib.asynccontextmanager
    async def tab(url=None):
        yield HtmlTab(w)

    async def sleep(seconds):
        w.sleeps.append(float(seconds))

    async def cold(url):
        raise AssertionError(f"a saved search was opened as it is: {url}")

    monkeypatch.setattr(page_run, "tab", tab)
    monkeypatch.setattr(bc, "sleep", sleep)
    monkeypatch.setattr(bc, "open_page", cold)
    return w


async def _turn():
    return None


def _job(title="Programs Lead 1", link=SAVED, recipe=RECIPE, terms=(WORDS,)) -> bc.Job:
    return bc.Job("i", "read", link, HOST, title, False, page_recipe=recipe, search_terms=terms)


# --- how a link is known for a saved search ---------------------------------------------------------------------------


def test_a_link_with_the_runbooks_search_parameter_and_no_posting_is_a_saved_search_on_the_careers_home():
    got = pl.search_state(SAVED)
    assert got is not None and got.words == "26-3873"
    assert got.home == f"{BASE}?c=77&d=Acme", "the careers home: the link with its search left off"


@pytest.mark.parametrize("link", [
    f"{BASE}?c=77&d=Acme&keyword=",  # no words held
    f"{BASE}?c=77&d=Acme",  # no search at all
    f"{BASE}/search?jobid=9&keyword=26-3873",  # a posting's own page (the runbook's rule): not a search
    "https://careers.unknown.test/jobs?keyword=26-3873",  # a host whose runbook names no search parameter
    "", None, "not a link"])
def test_any_other_link_is_not_a_saved_search(link):
    assert pl.search_state(link) is None


def test_a_runbook_names_its_search_parameters_as_lower_case_names_or_it_does_not_load():
    address_rules.check({"search_query": ["keyword"]})
    for bad in ("keyword", ["Keyword"], [""], [3]):
        with pytest.raises(ValueError, match="search_query"):
            address_rules.check({"search_query": bad})


# --- the read through the board's own search --------------------------------------------------------------------------


async def test_the_board_is_opened_the_owners_words_typed_and_the_matching_row_clicked_and_read(world):
    got = await bc.read_by_code(_job(), frozenset(), _turn)
    assert got is not None and got["result"] == bp.TEXT and BODY.strip() in got["text"]
    assert world.events == [
        f"load {BASE}?c=77&d=Acme", f"type {WORDS}", "enter", f"click {BASE}/job/Oakfield/Role-1_R1", "scroll"
    ], "the careers home (never the saved link), the owner's words, the row's click"
    assert "26-3873" not in " ".join(world.events), "a posting's number is never typed or opened"


async def test_the_row_whose_number_is_the_searches_is_the_posting_when_two_share_a_title(world):
    world.results[WORDS] = [("Programs Lead 1", f"{BASE}/job/Oakfield/Role-a_R1", "Oakfield", "R11"),
                            ("Programs Lead 1", f"{BASE}/job/Oakfield/Role-b_R2", "Oakfield", "26-3873")]
    got = await bc.read_by_code(_job(), frozenset(), _turn)
    assert got is not None and got["result"] == bp.TEXT
    assert world.opened == [f"{BASE}/job/Oakfield/Role-b_R2"]


async def test_no_row_for_the_posting_settles_the_item_once_as_gone_with_its_reason(world):
    world.results[WORDS] = [listed(3, "Timekeeper - Temporary")]
    got = await bc.read_by_code(_job(), frozenset(), _turn)
    assert got is not None and got["result"] == bp.GONE and board_search.NOT_ON_BOARD in got["note"]
    assert world.opened == [], "nothing was clicked: no row was the posting"


async def test_of_two_rows_of_one_title_none_with_the_searches_number_is_no_posting_of_it(world):
    world.results[WORDS] = [("Programs Lead 1", f"{BASE}/job/Oakfield/Role-a_R1", "Oakfield", "R11"),
                            ("Programs Lead 1", f"{BASE}/job/Oakfield/Role-b_R2", "Oakfield", "R12")]
    got = await bc.read_by_code(_job(), frozenset(), _turn)
    assert got is not None and got["result"] == bp.GONE and world.opened == []


async def test_the_words_typed_are_the_owners_target_titles_the_roles_own_first_and_never_more_than_two(world):
    world.results.update({"Chef": [], "Programs Lead": [listed(9, "Timekeeper")], "Director": []})
    got = await bc.read_by_code(_job(terms=("Chef", "Programs Lead", "Director")), frozenset(), _turn)
    assert got is not None and got["result"] == bp.GONE
    assert [e for e in world.events if e.startswith("type")] == ["type Programs Lead", "type Chef"]


async def test_a_site_with_no_recipe_that_can_search_is_given_to_a_session_not_opened_cold(world):
    assert await bc.read_by_code(_job(recipe=None), frozenset(), _turn) is None
    assert await bc.read_by_code(_job(recipe={**RECIPE, "kind": "html"}), frozenset(), _turn) is None
    no_box = {k: v for k, v in RECIPE.items() if k != "search"}
    assert await bc.read_by_code(_job(recipe=no_box), frozenset(), _turn) is None
    assert world.events == []


async def test_a_refusal_of_the_board_ends_the_read_with_no_try_and_no_cold_open(world, monkeypatch):
    from app.jobsearch.fetch import host_stops

    async def recorded(*args, **kwargs):
        return None

    monkeypatch.setattr(host_stops, "record_fetch_refusal", recorded)
    world.refuse["board"] = 403
    job = _job()
    assert await bc.read_by_code(job, frozenset(), _turn) is None
    assert job.stopped and world.events == [f"load {BASE}?c=77&d=Acme"]


async def test_an_ordinary_posting_link_is_read_as_it_always_was(monkeypatch):
    opened: list[str] = []

    async def page(url, *args, **kwargs):
        opened.append(url)
        return bc.Page(url=url, status=200, html="<html><body>plain</body></html>")

    monkeypatch.setattr(bc, "open_page", page)
    got = await bc.read_by_code(_job(link=POSTING, recipe=None), frozenset(), _turn)
    assert opened == [POSTING] and (got is None or got["result"] != bp.GONE)


# --- what a session is told ------------------------------------------------------------------------------------------


async def test_a_session_is_told_the_steps_and_the_owners_words_for_a_saved_search_and_nothing_for_a_posting(js):
    await save_criteria(OWNER, target_roles=[{"id": "t0", "name": WORDS, "titles": [WORDS]}])
    async with db.session_factory()() as session:
        told = await browser_door._saved_search(session, OWNER, pl.search_state(SAVED))
    assert told["board_home"] == f"{BASE}?c=77&d=Acme" and told["type_these_words"] == [WORDS]
    assert "never open it as it is" in told["steps"] and "26-3873" in told["steps"]
    assert pl.search_state(POSTING) is None, "an ordinary link has no saved_search"


# --- a board whose search control has no text box (2.57.1, the owner, 2026-12-06) ----------------------------------

BLANK = RECIPE | {"submit": "button#go", "next": "a.next"}  # its "search" control takes no text


class _PagedDriver(FakeDriver):
    """The fake driver with a search button; typing anywhere is a defect of the read."""

    async def type_text(self, page, selector, text, rng=None) -> bool:
        raise AssertionError("a board with no text box is never typed in")

    async def click(self, page, selector) -> bool:
        assert selector == BLANK["submit"], "the only click before the results is the site's own search button"
        self.world.events.append("search")
        self.world.enter("results")
        return True


class _PagedTab(HtmlTab):
    """Results listed on pages: the world's `pages` list, `at` the page shown; the next control moves on."""

    def __init__(self, world) -> None:
        super().__init__(world)
        self.backend.driver = _PagedDriver(world)

    async def value(self, expression: str):
        w = self.world
        if expression.startswith("/*rb:typable*/"):
            return False
        if expression.startswith("/*rb:has*/"):
            return w.at + 1 < len(w.pages)
        if expression.startswith("/*rb:click*/"):
            w.at += 1
            w.events.append("next")
            return {"clicked": True}
        return await super().value(expression)


@pytest.fixture
def paged(world, monkeypatch):
    import contextlib

    world.pages = [[listed(5, "Timekeeper"), listed(6, "Cook")], [listed(1)]]
    world.at = 0
    world.rows = lambda: world.pages[world.at] if world.state == "results" else []

    @contextlib.asynccontextmanager
    async def tab(url=None):
        yield _PagedTab(world)

    monkeypatch.setattr(page_run, "tab", tab)
    return world


async def test_a_board_with_no_text_box_is_searched_with_its_button_and_its_results_paged_for_the_row(paged):
    job = _job(recipe=BLANK, terms=())
    got = await bc.read_by_code(job, frozenset(), _turn)
    assert got is not None, (job.page_note, job.why, job.stopped, paged.events)
    assert got["result"] == bp.TEXT and BODY.strip() in got["text"]
    assert paged.events == [f"load {BASE}?c=77&d=Acme", "search", "next",
                            f"click {BASE}/job/Oakfield/Role-1_R1", "scroll"]
    assert not [e for e in paged.events if e.startswith("type")], "nothing is typed"


async def test_a_board_with_no_text_box_whose_results_run_out_settles_once_as_gone(paged):
    paged.pages = [[listed(5, "Timekeeper")], [listed(6, "Cook")]]
    got = await bc.read_by_code(_job(recipe=BLANK, terms=()), frozenset(), _turn)
    assert got is not None and got["result"] == bp.GONE and board_search.NOT_ON_BOARD in got["note"]
    assert paged.events.count("next") == 1 and paged.opened == []


async def test_the_steps_for_a_session_say_what_to_do_when_there_is_no_text_box(js):
    await save_criteria(OWNER, target_roles=[{"id": "t0", "name": WORDS, "titles": [WORDS]}])
    async with db.session_factory()() as session:
        told = await browser_door._saved_search(session, OWNER, pl.search_state(SAVED))
    assert "no text box" in told["steps"] and "type nothing" in told["steps"] and "next control" in told["steps"]


# --- the box: up to the scan box for a saved search (2.57.1; the owner, 2026-12-06: "up to 15 minutes") ---------------


def test_a_read_of_a_saved_search_has_the_scan_box_and_every_other_read_keeps_its_own():
    from app.jobsearch.profile.schema import Settings

    s = Settings()
    assert bp.timebox(s, bp.READ, SAVED) == bp.timebox(s, bp.SCAN) and bp.timebox(s, bp.SCAN).total_seconds() == 900
    assert bp.timebox(s, bp.READ, POSTING).total_seconds() == s.read_item_minutes * 60
    assert bp.timebox(s, bp.READ).total_seconds() == s.read_item_minutes * 60
    assert bp.timebox(s, bp.SOURCE, SAVED).total_seconds() == s.source_item_minutes * 60


async def test_the_code_workers_lease_of_a_saved_search_read_outlasts_its_box_and_an_ordinary_one_does_not(js):
    from app.jobsearch.models import BrowserItem

    async with db.session_factory()() as session:
        saved = BrowserItem(owner=OWNER, kind="read", domain=HOST, link=SAVED, target="x")
        plain = BrowserItem(owner=OWNER, kind="read", domain=HOST, link=POSTING, target="y")
        assert (await browser_door._saved_extra(session, OWNER, saved)).total_seconds() == 900
        assert (await browser_door._saved_extra(session, OWNER, plain)).total_seconds() == 0
