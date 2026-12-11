"""A browser session works through the door's page tools in the app's page browser (Camoufox) and has no other browser
(the owner, 2026-11-24: "Remove anything about chrome. we aren't using it."): a board only its own browser reads is
held for the off hours whoever asks, and the instructions a session is sent are the page tools' text, with no setting to
choose either. The hand-out of such a board's items is `test_own_browser_board.py`. Every site here is made up."""

import types

import pytest

from app.harness import instructions as hi
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import takeable
from tests.builders import ONE, PATHFINDER, WORKER, browser_world
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_reader import offered
from tests.jobsearch.test_own_browser_board import OWN, own_browser_board  # noqa: F401  (the fixture)

pytestmark = pytest.mark.usefixtures("example_world")

PLAIN = "https://www.plainboard.test/jobs/view/3/"


def test_a_board_only_its_own_browser_reads_is_an_off_hours_read_and_any_other_is_not(own_browser_board):  # noqa: F811
    own = types.SimpleNamespace(domain="ownbrowser.test", link=OWN, kind=bp.READ)
    assert takeable.board_posting_read(own)
    plain = types.SimpleNamespace(domain="plainboard.test", link=PLAIN, kind=bp.SOURCE)
    assert not takeable.board_posting_read(plain)
    assert not takeable.board_posting_read(types.SimpleNamespace(domain="ownbrowser.test", link=OWN, kind=bp.SCAN))


def _page_texts_are_clean(name: str) -> None:
    text = hi.read("instructions", name)
    assert "browser.page_open" in text and "browser.page_snapshot" in text and "browser.heartbeat" in text
    assert "chrome" not in text.lower() and "take_snapshot" not in text and "new_page" not in text, name
    assert "never apply" in text.lower() and hi.placeholders(text) == set(), name
    assert hi.word_count(text) <= hi.REVIEW_WORDS, name


async def test_the_workers_instructions_are_the_page_tools_text(js):
    await browser_world()
    _page_texts_are_clean("browser.reader.page")
    assert (await offered("scan", ONE, WORKER))["instructions"] == hi.read("instructions", "browser.reader.page")


async def test_the_pathfinders_instructions_are_the_page_tools_text(js):
    await browser_world(learned=False, extra_sites=False)
    _page_texts_are_clean("browser.learner.page")
    assert (await offered("map", ONE, PATHFINDER))["instructions"] == hi.read("instructions", "browser.learner.page")
