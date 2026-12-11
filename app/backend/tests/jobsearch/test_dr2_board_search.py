"""Deep review 2 (app 2.58.1, lane dr2-visit-reads): a posting found through its board's own search. An undrawn results
page or a click that missed the row says nothing of the posting, so it is read another night and never settled as
gone (docs/PRD.md 28.5j, the owner, 2026-12-07); the typed
search's results are paged for the row as the search with no text box is; the scan looks at a page as long as every
results look does (15 to 30 seconds, `natural.RESULTS_LOOK_SECONDS`). A fake tab stands in for the page browser; every
host, title and number is made up."""

import contextlib

import pytest

from app.jobsearch.browser import code as bc
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser.recipes import board_search, page_run
from app.jobsearch.fetch import natural
from tests.jobsearch import test_saved_search_link as saved
from tests.jobsearch.test_person_read import RECIPE, FakeDriver, listed
from tests.jobsearch.test_saved_search_link import BLANK, HtmlTab, _job, _turn

# the fixtures of that file, under their own names (pytest finds a fixture by the name it is held under here)
world = saved.world
paged = saved.paged
careers_system = saved.a_careers_system_whose_saved_searches_carry_a_keyword


async def test_a_search_whose_results_never_drew_is_no_word_on_the_posting_and_never_gone(world):
    """Kept as it was (found already right by deep review 2, item 1): with no search showing a row, the read is None."""
    world.results.update({"Programs Lead": []})
    got = await bc.read_by_code(_job(terms=("Programs Lead",)), frozenset(), _turn)
    assert got is None


async def test_a_row_whose_page_names_a_clear_mismatch_place_at_its_top_is_not_read_by_the_saved_search_scan(
        world, monkeypatch):
    """Item 28 for the saved-search read (the owner, 2026-12-07): its row's page is asked for its place first, and a
    clear mismatch ends the read as a place_out hand-back, as the code worker's own page read does."""
    from app.jobsearch.browser import top_of_page
    from tests.jobsearch.test_person_read import _place_screen

    ld = ('<script type="application/ld+json">{"@context":"https://schema.org","@type":"JobPosting",'
          '"title":"Programs Lead","jobLocation":{"@type":"Place","address":{"@type":"PostalAddress",'
          '"addressLocality":"Budapest","addressCountry":"Hungary"}}}</script>')

    async def evaluate(self, tab, expression):
        return {"ld": [ld], "head": ""}

    monkeypatch.setattr(FakeDriver, "evaluate", evaluate, raising=False)
    job = _job()
    job.place_screen = _place_screen()
    got = await bc.read_by_code(job, frozenset(), _turn)
    assert got is not None and got["result"] == top_of_page.PLACE_OUT
    assert "scroll" not in world.events


async def test_a_click_that_missed_the_row_is_read_another_night_and_never_gone(world, monkeypatch):
    async def missed(self, page, links, href) -> bool:
        return False

    monkeypatch.setattr(FakeDriver, "click_row", missed)
    got = await bc.read_by_code(_job(), frozenset(), _turn)
    assert got is None


class _TypedPagedTab(HtmlTab):
    """A typed search whose results run over pages: the world's `pages`, `at` the page shown; next moves on."""

    async def value(self, expression: str):
        w = self.world
        if expression.startswith("/*rb:has*/"):
            return w.at + 1 < len(w.pages)
        if expression.startswith("/*rb:click*/"):
            w.at += 1
            w.events.append("next")
            return {"clicked": True}
        return await super().value(expression)


@pytest.fixture
def typed_paged(world, monkeypatch):
    world.pages = [[listed(5, "Timekeeper")], [listed(1)]]
    world.at = 0
    world.rows = lambda: world.pages[world.at] if world.state == "results" else []

    @contextlib.asynccontextmanager
    async def tab(url=None):
        yield _TypedPagedTab(world)

    monkeypatch.setattr(page_run, "tab", tab)
    return world


async def test_the_results_of_a_typed_search_are_paged_for_the_row_before_it_is_called_gone(typed_paged):
    job = _job(recipe=RECIPE | {"next": "a.next"})
    got = await bc.read_by_code(job, frozenset(), _turn)
    assert got is not None and got["result"] == bp.TEXT, (job.page_note, job.why, typed_paged.events)
    assert typed_paged.events.count("next") == 1


async def test_a_typed_search_whose_pages_run_out_with_no_row_settles_once_as_gone(typed_paged):
    typed_paged.pages = [[listed(5, "Timekeeper")], [listed(6, "Cook")]]
    got = await bc.read_by_code(_job(recipe=RECIPE | {"next": "a.next"}), frozenset(), _turn)
    assert got is not None and got["result"] == bp.GONE and board_search.NOT_ON_BOARD in got["note"]
    assert typed_paged.events.count("next") == 1 and typed_paged.opened == []


async def test_the_scan_of_a_board_with_no_text_box_looks_at_a_page_as_long_as_every_results_look(paged):
    await bc.read_by_code(_job(recipe=BLANK, terms=()), frozenset(), _turn)
    low, high = natural.RESULTS_LOOK_SECONDS
    assert paged.sleeps and all(low <= s <= high for s in paged.sleeps), paged.sleeps
