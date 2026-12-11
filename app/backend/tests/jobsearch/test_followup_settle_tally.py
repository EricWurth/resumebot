"""A browser item settled by the app's code leaves its mark on the day's tally (docs/PRD.md 28.8c, 50.5a): a code-only
item (Follow up's) marks its hour in `ran:followup`, since Follow up opens no mission run, and a posting text taken
adds to `done:texts`, which the night's left list shows. Every name is made up; fakes only."""

from types import SimpleNamespace

import pytest

from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import handback
from app.jobsearch.browser import pace as bp
from app.jobsearch.work import day_tally, hours
from tests.builders import browser_world, items
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_code import CAREERS, NOW, _sourced, no_browser, posting_page, shows  # noqa: F401
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures(
    "the_queue_is_made_before_a_hand_out", "map_window_open", "example_world", "no_browser")

CODE = "code-test0001"


@pytest.fixture(autouse=True)
def _fresh():
    day_tally.reset()
    yield
    day_tally.reset()


async def _settle(pages) -> None:
    await browser_world(extra_sites=False)
    await _sourced(1)
    shows(pages, {CAREERS.format(n=1): (200, posting_page())})
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert (await items(kind="read"))[0].last_result == "text"


async def test_a_text_the_code_took_adds_one_to_the_days_texts_filled(js, no_browser):  # noqa: F811
    await _settle(no_browser)
    assert day_tally._sums[hours.day_of(NOW)]["done:texts"] == 1
    assert "ran:followup" not in day_tally._sets.get(hours.day_of(NOW), {})  # not a code-only item


def test_a_code_only_item_marks_its_hour_for_follow_up_and_one_that_is_not_marks_none():
    day = hours.day_of(NOW)
    handback._tally_settled(SimpleNamespace(code_only=True, kind=bp.READ), bp.TEXT, bp.DONE, NOW, False)
    assert day_tally._sets[day]["ran:followup"] == {hours.cell_start(NOW).isoformat()}
    assert day_tally._sums[day]["done:texts"] == 1
    day_tally.reset()
    handback._tally_settled(SimpleNamespace(code_only=False, kind=bp.READ), bp.UNREADABLE, bp.WAITING, NOW, False)
    assert "ran:followup" not in day_tally._sets[day] and not day_tally._sums  # only its own mission's mark


def test_a_connection_that_is_down_marks_nothing():
    handback._tally_settled(SimpleNamespace(code_only=True, kind=bp.READ), bp.UNREADABLE, bp.WAITING, NOW, True)
    assert not day_tally._sets and not day_tally._sums


def test_a_sessions_item_marks_its_hour_for_read_in_your_browser():
    day = hours.day_of(NOW)
    handback._tally_settled(SimpleNamespace(code_only=False, kind=bp.READ), bp.UNREADABLE, bp.WAITING, NOW, False)
    assert day_tally._sets[day]["ran:read_browser"] == {hours.cell_start(NOW).isoformat()}
