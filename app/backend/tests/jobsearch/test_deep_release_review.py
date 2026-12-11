# ruff: noqa: F811  (the door fixture is imported)
"""Two regressions the release review of 2.57.3 found in the browser queue's deep-review lanes. Fakes only: no
browser, no network, every name made up.

1. A page digest's owed pace wait (`mcp._owed`, `digest:<sid>:<url>`) outlived its item when the item ended other than
   by a hand-back (a lease that ran out, a heartbeat that returned it), so a later digest of the same address loaded at
   once on a stale owed time, with no page turn reserved (PRD 28.5b: 45 to 150 seconds between pages).
2. A posting or page recipe's refusal that leaves no stop or rest in force (an address not public, a refusal earlier in
   the run) held the item untried with no end, so the code worker took it again every 15 minutes, forever.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.jobsearch.browser import code as bc
from app.jobsearch.browser import leases as bl
from app.jobsearch.browser import mcp as browser_mcp
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser.recipes import html_run
from app.jobsearch.fetch import host_stops, polite
from app.sites import skills
from tests.builders import DEFAULT_OWNER, ONE, WORKER, browser_world, in_session, lease
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_code import posting_page
from tests.jobsearch.test_browser_door import door  # noqa: F401  (the fixture)

ADDRESS = f"https://www.{ONE}/jobs/1"
EMPLOYER_PAGE = "https://careers.reviewco1.test/jobs/7"


@pytest.fixture
def owed():
    """The door's owed waits, emptied before and after (module state)."""
    browser_mcp._owed.clear()
    yield browser_mcp._owed
    browser_mcp._owed.clear()


@pytest.fixture
def no_tabs(monkeypatch):
    async def close(_sid):
        return None

    monkeypatch.setattr(browser_mcp.session_tools, "close_session", close)


def _digests_owed(owed: dict) -> list[str]:
    return [key for key in owed if key.startswith(f"digest:{WORKER}:")]


async def _digest_is_told(door, monkeypatch) -> list:
    """Ask the door for a digest of ADDRESS; returns what the digest was told was owed."""
    seen: list = []

    async def digest(session, owner, url, owed_until=None):
        seen.append(owed_until)
        return {"ok": True}

    async def fits(*a, **k):
        return True

    monkeypatch.setattr(browser_mcp.browser_code, "page_digest", digest)
    monkeypatch.setattr(browser_mcp.browser_door, "digest_turn_fits", fits)
    await browser_mcp.browser_page_digest(door, ADDRESS)
    return seen


# --- 1: a digest's owed wait ends with its item ----------------------------------------------------------------------


@pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "example_world", "no_tabs")
async def test_a_digest_owed_wait_ends_when_its_items_lease_runs_out(js, door, owed, monkeypatch):
    await browser_world(extra_sites=False)
    now = datetime.now(UTC)
    await lease(bp.SCAN, ONE, WORKER, now - bp.LEASE - timedelta(minutes=1))
    owed[f"digest:{WORKER}:{ADDRESS}"] = now - timedelta(seconds=30)  # a wait owed to an item that has since lapsed
    await in_session(WORKER, lambda s: bl.expire(s, DEFAULT_OWNER, now))
    await lease(bp.SCAN, ONE, WORKER, now)  # the session takes an item again
    assert await _digest_is_told(door, monkeypatch) == [None], "a new page turn is reserved, not a stale one used"


@pytest.mark.usefixtures("no_tabs")
async def test_a_heartbeat_that_returns_the_item_ends_its_digest_owed_waits(js, door, owed, monkeypatch):
    async def returned(session, owner, now=None):
        return {"ok": True, "holding": False, "item_returned": True, "next": "call browser.next_item"}

    monkeypatch.setattr(browser_mcp.browser_door, "heartbeat", returned)
    owed[f"digest:{WORKER}:{ADDRESS}"] = datetime.now(UTC) + timedelta(seconds=30)
    await browser_mcp.browser_heartbeat(door)
    assert _digests_owed(owed) == [], "the returned item's digest owes nothing now"
    assert await _digest_is_told(door, monkeypatch) == [None]


# --- 2: a recipe refusal that leaves no stop in force never holds the item for ever ----------------------------------


@pytest.fixture
def browser(monkeypatch):
    seen = SimpleNamespace(asked=[])

    async def open_page(url: str) -> bc.Page:
        seen.asked.append(url)
        return bc.Page(url, 200, posting_page())

    async def no_wait(_seconds: float) -> None:
        return None

    async def turn() -> None:
        return None

    class Fetch:
        async def close(self) -> None:
            return None

    seen.turn = turn
    monkeypatch.setattr(bc, "open_page", open_page)
    monkeypatch.setattr(bc, "sleep", no_wait)
    monkeypatch.setattr(bc, "is_board_link", lambda _link, _hosts=frozenset(): False)
    monkeypatch.setattr(polite, "make", lambda: Fetch())
    monkeypatch.setattr(host_stops, "stopped_reason", lambda *_a, **_k: None)  # nothing holds the host
    return seen


def _read_job(**fields) -> bc.Job:
    return bc.Job(item_id="i-1", kind=bp.READ, link=EMPLOYER_PAGE, domain=bc._host(EMPLOYER_PAGE),
                  title="Programs Director 1", named=False, **fields)


async def test_a_posting_recipe_refusal_with_no_stop_in_force_reads_the_page_as_before(browser, monkeypatch):
    async def refused(_fetch, _recipe, _link):
        raise polite.NotPublic("that address is not on the public internet")

    monkeypatch.setattr(skills, "parse_recipe", lambda _r: skills.PostingRecipe.model_construct())
    monkeypatch.setattr(skills, "read_posting", refused)
    job = _read_job(recipe={"x": 1}, recipe_id="r-1")
    got = await bc.read_by_code(job, frozenset(), browser.turn)
    assert not job.stopped, "no stop or rest is in force: nothing would ever end the hold"
    assert browser.asked == [EMPLOYER_PAGE] and got is not None and got["result"] == bp.TEXT


async def test_a_page_recipe_refusal_with_no_stop_in_force_reads_the_page_as_before(browser, monkeypatch):
    async def refused(_fetch, _recipe, _link):
        raise polite.EarlierRefusal("the host refused an earlier request in this run")

    monkeypatch.setattr(skills.HtmlRecipe, "model_validate", classmethod(lambda cls, _r: None))
    monkeypatch.setattr(html_run, "read_text", refused)
    job = _read_job(page_recipe={"kind": "html"})
    got = await bc.read_by_code(job, frozenset(), browser.turn)
    assert not job.stopped, "no stop or rest is in force: nothing would ever end the hold"
    assert browser.asked == [EMPLOYER_PAGE] and got is not None and got["result"] == bp.TEXT


async def test_a_recipe_refusal_with_a_stop_in_force_still_holds_the_item(browser, monkeypatch):
    async def refused(_fetch, _recipe, _link):
        raise polite.Refused("the host refused the request (403)")

    monkeypatch.setattr(host_stops, "stopped_reason", lambda *_a, **_k: "the host refused the request (403)")
    monkeypatch.setattr(skills, "parse_recipe", lambda _r: skills.PostingRecipe.model_construct())
    monkeypatch.setattr(skills, "read_posting", refused)
    job = _read_job(recipe={"x": 1}, recipe_id="r-1")
    assert await bc.read_by_code(job, frozenset(), browser.turn) is None
    assert job.stopped and browser.asked == []
