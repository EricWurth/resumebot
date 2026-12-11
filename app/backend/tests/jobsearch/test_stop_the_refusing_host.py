"""A refusal or bot check stops the host that gave it: the one the page's final address (after redirects) names, not the
host the read started at (found 2026-11-20: a job system's shared board host was stopped because a company's board
page there redirected to the company's own site, which showed a bot check, and every other company on the shared host
lost its reads). Where no final address is known the host the read started at is stopped, as before. Made-up hosts."""

import pytest

from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser.recipes import html_run as html_recipe
from app.jobsearch.browser.recipes import page_run as page_recipe
from app.jobsearch.fetch import bot_checks, host_stops
from app.sites import search_fill, skills
from tests.jobsearch.test_html_recipes import HOST, START, _parsed
from tests.jobsearch.test_page_recipes import FakeBrowser, row
from tests.jobsearch.test_refusals_in_reads import (
    API,
    CHECK,
    Scripted,
    page,
    quick,  # noqa: F401 (an autouse fixture there)
    request_recipe,
    scripted,
)

OWN = "careers.company.test"
OWN_PAGE = f"https://{OWN}/jobs"


@pytest.fixture
def stops(monkeypatch):
    told: list[tuple[str, int]] = []

    async def record(host: str, status: int, why=None, via=None) -> None:
        told.append((host, status))

    monkeypatch.setattr(host_stops, "record_fetch_refusal", record)
    return told


@pytest.fixture
def checks(monkeypatch):
    seen: list[str] = []

    async def record(host, via, now=None):
        seen.append(host)

    monkeypatch.setattr(bot_checks, "record", record)
    return seen


class Redirected(FakeBrowser):
    """The page browser whose pages end at `ends_at`: the document request carries the final address, as DevTools
    keeps a request's id through its redirects."""

    ends_at: str | None = None

    async def call(self, method, params=None, session_id=None):
        got = await super().call(method, params, session_id)
        if method == "Page.navigate" and self.ends_at and self.events:
            for ev in self.events[-2:]:
                if ev["method"] == "Network.requestWillBeSent":
                    ev["params"]["request"]["url"] = self.ends_at
        return got


async def test_html_a_refusal_after_a_redirect_stops_the_host_that_refused(stops):
    with pytest.raises(skills.SkillError):
        await html_recipe.run(Scripted({START: [(403, "no", OWN_PAGE)]}), _parsed())
    assert stops == [(OWN, 403)]


async def test_html_a_bot_check_after_a_redirect_stops_the_host_that_showed_it(stops):
    with pytest.raises(skills.SkillError):
        await html_recipe.run(Scripted({START: [(200, CHECK, OWN_PAGE)]}), _parsed())
    assert stops == [(OWN, 403)]


async def test_html_a_refusal_with_no_redirect_stops_the_host_the_read_started_at(stops):
    with pytest.raises(skills.SkillError):
        await html_recipe.run(Scripted({START: [(403, "no")]}), _parsed())
    assert stops == [(HOST, 403)]


async def test_request_a_refusal_after_a_redirect_stops_the_host_that_refused(stops):
    with pytest.raises(skills.SkillError):
        await skills.run_recipe(Scripted({API.replace("{phrase}", "Chef"): [(401, "", OWN_PAGE)]}), request_recipe(),
                                search=search_fill.Search(("Chef",), ()))
    assert stops == [(OWN, 401)]


async def test_page_a_refusal_after_a_redirect_stops_the_host_that_refused(stops, monkeypatch):
    fake = scripted(monkeypatch, Redirected({"a": [[row(1)]]}, status=403))
    fake.ends_at = OWN_PAGE
    with pytest.raises(skills.SkillError):
        await page_recipe.run(page(), ["a"])
    assert stops == [(OWN, 403)]


async def test_page_a_bot_check_after_a_redirect_is_counted_for_the_host_that_showed_it(stops, checks, monkeypatch):
    fake = scripted(monkeypatch, Redirected({"a": [[row(1)]]}, status=202))
    fake.ends_at = OWN_PAGE
    with pytest.raises(skills.SkillError):
        await page_recipe.run(page(), ["a"])
    assert checks == [OWN]


async def test_page_a_refusal_with_no_redirect_stops_the_host_the_read_started_at(stops, monkeypatch):
    scripted(monkeypatch, FakeBrowser({"a": [[row(1)]]}, status=403))
    with pytest.raises(skills.SkillError):
        await page_recipe.run(page(), ["a"])
    assert stops == [("careers.example.test", 403)]


def test_code_a_listing_that_ended_at_another_host_hands_back_that_address():
    board = "https://boards.shared.test/company"
    got = browser_code._refusal(browser_code.Page(OWN_PAGE, 403, "", check=True), board)
    assert got is not None and got["url"] == OWN_PAGE
    same_host = browser_code._refusal(browser_code.Page(board, 403, "", check=True), board) or {}
    assert "url" not in same_host, "same host: as before"
