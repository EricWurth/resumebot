"""A closed-job phrase closes a role only when the posting's own part of the page says it (`browser_code.page_state`):
another listing's notice in a sidebar, or on a page whose posting part cannot be found, closes nothing. Fake pages."""

import datetime as _dt

import httpx

from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import go_checks
from app.jobsearch.browser.code import Page
from app.jobsearch.browser.recipes import html_run
from app.jobsearch.fetch.polite import Fetcher
from app.sites import html_select as _hs

URL = "https://careers.example.test/job/1"
OTHER = "<li>Analyst: No longer accepting applications</li>"


def test_a_closed_phrase_in_a_sidebar_outside_the_main_section_does_not_close_the_role():
    page = (f"<html><body><div class='rail'><ul>{OTHER}</ul></div>"
            "<main><h1>Product Lead</h1><p>Lead the product team and ship things.</p></main></body></html>")
    assert browser_code.page_state(page, URL) == browser_code.STATE_OPEN
    assert browser_code.apply_link(page, URL)["gone_words"] is None


def test_a_closed_phrase_in_a_similar_jobs_block_inside_the_main_section_does_not_close_the_role():
    page = ("<html><body><main><h1>Product Lead</h1><p>Lead the product team.</p>"
            f"<div class='similar-jobs'><ul>{OTHER}</ul></div></main></body></html>")
    assert browser_code.page_state(page, URL) == browser_code.STATE_OPEN


def test_a_closed_phrase_in_the_postings_own_main_section_closes_the_role():
    page = ("<html><body><main><h1>Product Lead</h1><p>No longer accepting applications</p></main>"
            "</body></html>")
    assert browser_code.page_state(page, URL) == browser_code.STATE_REMOVED
    assert browser_code.apply_link(page, URL)["gone_words"]


def test_a_closed_phrase_on_a_page_whose_own_part_cannot_be_found_closes_nothing():
    page = f"<html><body><nav>{OTHER}</nav></body></html>"
    assert browser_code.page_state(page, URL) == browser_code.STATE_OPEN


def test_a_perk_line_that_is_no_longer_available_closes_nothing():
    """launch-r2-4: a live posting's own sentence about a perk has no posting as its subject."""
    from app.jobsearch.postings import closed_words as cw
    for text in ("The 2024 relocation stipend is no longer available to new hires",
                 "Remote option no longer available"):
        assert cw.found(text) is None, text


def test_a_posting_that_is_no_longer_available_still_closes():
    from app.jobsearch.postings import closed_words as cw
    for text in ("This position is no longer available", "This job is no longer available"):
        assert cw.found(text), text


# --- Go reads the posting's own text too (PRD 15.1.7, 32.3g) ----------------------------------------------------------

_BODY = "<p>" + " ".join(f"word{n}" for n in range(80)) + "</p>"
_SIDE = "<aside><p>Analyst: No longer accepting applications</p></aside>"
_OPEN_WITH_SIDEBAR = (f"<html><body><main><h1>Product Lead</h1><p>Lead the product team.</p>{_BODY}</main>"
                      f"{_SIDE}</body></html>")
_TODAY = _dt.date.today()


def _ld(day: _dt.date) -> str:
    return ('<script type="application/ld+json">{"@type": "JobPosting", "title": "Product Lead", '
            f'"validThrough": "{day:%Y-%m-%d}T00:00"}}</script>')


async def _plain(html: str):
    handler = lambda request: httpx.Response(404 if request.url.path == "/robots.txt" else 200, html=html)  # noqa: E731
    fetch = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handler)), per_host_seconds=0)
    try:
        return await go_checks.open_state(fetch, URL, _TODAY)
    finally:
        await fetch.close()


def test_go_page_verdict_does_not_close_an_open_posting_for_another_listings_sidebar_words():
    state, _ = go_checks.page_verdict(Page(url=URL, status=200, html=_OPEN_WITH_SIDEBAR), URL, _TODAY)
    assert state != go_checks.CLOSED


async def test_go_open_state_plain_read_does_not_close_an_open_posting_for_a_sidebar():
    state, _ = await _plain(_OPEN_WITH_SIDEBAR)
    assert state != go_checks.CLOSED


async def test_go_still_closes_on_the_postings_own_words_and_on_a_bare_gone_page():
    own = ("<html><body><main><h1>Product Lead</h1><p>No longer accepting applications</p></main></body></html>")
    bare = "<html><body><p>This job is no longer accepting applications.</p></body></html>"
    for html in (own, bare):
        assert go_checks.page_verdict(Page(url=URL, status=200, html=html), URL, _TODAY)[0] == go_checks.CLOSED
        assert (await _plain(html))[0] == go_checks.CLOSED


async def test_go_still_closes_on_a_past_valid_through_in_both_reads():
    html = f"<html><head>{_ld(_TODAY - _dt.timedelta(days=3))}</head><body><main>{_BODY}</main></body></html>"
    assert go_checks.page_verdict(Page(url=URL, status=200, html=html), URL, _TODAY)[0] == go_checks.CLOSED
    state, said = await _plain(html)
    assert state == go_checks.CLOSED and "took applications until" in said


def test_a_jsonld_recipe_closed_note_ignores_a_sidebar_phrase():
    root = _hs.parse(_OPEN_WITH_SIDEBAR)
    assert html_run.closed_note(URL, _OPEN_WITH_SIDEBAR, root, None) is None
