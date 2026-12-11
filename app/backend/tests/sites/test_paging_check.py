"""The Check proves a site's paging and its search, and records the way the site is scanned (docs/PRD.md 29.2; the
owner, 2026-12-01: "I think reading 10 to make sure you've got it makes sense. I think there should also be a point to
check how paging works, since that helps to determine if we rely on search or a title scan - right?"). Every site is
made up (`jobs.example.test`) behind a mock transport; no network, no sleeps. The time box is run out by moving the
fetcher's deadline, as the other Check tests do."""

import re
import time

import httpx

from app import db
from app.jobsearch.fetch import polite
from app.jobsearch.fetch.polite import Fetcher
from app.sites import paging_check, site_check
from app.sites.models import Project
from app.sites.skills import parse_recipe
from tests.sites.builders import SYSTEM_A, board_of
from tests.sites.test_site_skills import _check, _job, _list_page, _request, _site_with, _use, _with_item
from tests.support import OWNER, load_profile


def _site(rows_for, per_page: int, *, ignore_page: bool = False, on_page=None, blank_status: int = 200):
    """A made-up site whose data request answers `per_page` rows of `rows_for(q)` a page (`q` is the search's word, ""
    for a blank one, None when the recipe sends none). `ignore_page`: it always answers the first page."""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/jobs":
            q = request.url.params.get("q")
            page = 1 if ignore_page else int(request.url.params.get("page", "1"))
            if on_page is not None:
                on_page(page)
            if q == "" and blank_status != 200:
                return httpx.Response(blank_status)
            rows = rows_for(q)[(page - 1) * per_page: page * per_page]
            return httpx.Response(200, json={"data": {"results": rows}})
        if request.url.path.startswith("/jobs/"):
            return httpx.Response(200, text="a posting")
        return httpx.Response(404)

    return handle


def _rows(n: int) -> list[dict]:
    return [_job(i) for i in range(1, n + 1)]


def _listing_asks(seen: list[httpx.Request]) -> list[httpx.Request]:
    return [r for r in seen if r.url.path == "/api/jobs"]


def _page(size: int) -> dict:
    return {"param": "page", "size": size}


def _searching(**over) -> dict:
    return _request(params={"q": "{phrase}"}, page=_page(4), **over)


async def _with_titles() -> None:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()


# --- a recipe that searches is checked with the owner's titles ----------------------------------------------------


async def test_check_reads_a_search_recipe_with_the_users_titles(js, monkeypatch):
    await _with_titles()
    data = await _site_with(_searching())
    _, seen = _use(monkeypatch, _site(lambda q: _rows(3) if q else _rows(8), 4))
    found = await _check(data)
    assert found["on_plan"] is True and found["found"] == [], found
    assert found["scan"]["way"] == "search" and found["count"] == 3
    assert {r.url.params["q"] for r in _listing_asks(seen)} == {"Director of Programs", ""}


async def test_check_search_recipe_with_no_titles_is_not_checked(js, monkeypatch):
    data = await _site_with(_searching())  # the owner's profile holds no titles
    _, seen = _use(monkeypatch, _site(lambda q: _rows(8), 4))
    found = await _check(data)
    assert found["on_plan"] is True and found["not_checked"] is True and found["found"] == []
    assert seen == [], "nothing was asked of the site"


# --- the trial of ten and the two pages ---------------------------------------------------------------------------


async def test_check_without_expected_count_reads_two_pages_not_the_whole_list(js, monkeypatch):
    data = await _site_with(_request(page=_page(20)))
    _, seen = _use(monkeypatch, _site(lambda q: _rows(1000), 20))
    found = await _check(data)
    assert found["on_plan"] is True, found
    assert len(_listing_asks(seen)) == 2 and len([r for r in seen if r.url.path.startswith("/jobs/")]) == 2
    assert (found["scan"]["way"], found["scan"]["paging"], found["scan"]["ended"]) == ("list", "paged", "not reached")


async def test_check_off_plan_when_the_site_gives_fewer_rows_than_the_recipes_page_size(js, monkeypatch):
    data = await _site_with(_request(page=_page(20)))
    _, seen = _use(monkeypatch, _site(lambda q: _rows(30), 10))
    found = await _check(data)
    assert found["on_plan"] is False
    [finding] = found["found"]
    assert finding["what"] == "Paging stops early"
    assert "10" in finding["detail"] and "20" in finding["detail"]
    assert found["scan"]["paging"] == "stops early" and len(_listing_asks(seen)) == 2


async def test_check_off_plan_when_page_two_repeats_page_one(js, monkeypatch):
    data = await _site_with(_request(page=_page(4)))
    _use(monkeypatch, _site(lambda q: _rows(4), 4, ignore_page=True))
    found = await _check(data)
    assert found["on_plan"] is False and [f["what"] for f in found["found"]] == ["Paging does not work"]
    assert found["scan"]["paging"] == "repeats"


async def test_check_one_page_list_ends_and_is_on_plan(js, monkeypatch):
    data = await _site_with(_request(page=_page(20)))
    _, seen = _use(monkeypatch, _site(lambda q: _rows(7), 20))
    found = await _check(data)
    assert found["on_plan"] is True and found["count"] == 7, found
    assert (found["scan"]["paging"], found["scan"]["ended"]) == ("one page", "end")
    assert len(_listing_asks(seen)) == 2, "one extra request asks for page 2, which comes back empty"


async def test_check_with_expected_count_walks_to_the_end_and_compares(js, monkeypatch):
    data = await _site_with(_request(page=_page(20)))
    _use(monkeypatch, _site(lambda q: _rows(50), 20))
    ok = await _check(_with_item(data, result={"expected_count": 50}))
    assert ok["on_plan"] is True and ok["count"] == 50 and ok["scan"]["ended"] == "end"
    off = await _check(_with_item(data, result={"expected_count": 80}))
    assert off["on_plan"] is False
    assert off["found"][0]["what"] == "The number of postings is not what the item expected"


async def test_check_count_shortfall_from_the_time_box_is_no_finding_when_paging_works(js, monkeypatch):
    data = await _site_with(_request(page=_page(2)))

    def clock(page: int) -> None:
        if page == 3:
            made[0].deadline = time.monotonic() - 1  # the check's own time runs out as the third page is answered

    made, _ = _use(monkeypatch, _site(lambda q: _rows(2000), 2, on_page=clock))
    found = await _check(_with_item(data, result={"expected_count": 2000}))
    assert found["on_plan"] is True and found["found"] == [], found
    assert (found["scan"]["paging"], found["scan"]["ended"]) == ("paged", "time")


# --- the site's own search ----------------------------------------------------------------------------------------


async def test_search_that_narrows_is_on_plan_and_costs_one_extra_request(js, monkeypatch):
    await _with_titles()
    data = await _site_with(_searching())
    _, seen = _use(monkeypatch, _site(lambda q: _rows(3) if q else _rows(8), 4))
    found = await _check(data)
    assert found["on_plan"] is True and found["scan"]["narrows"] is True, found
    blank = [r for r in _listing_asks(seen) if r.url.params["q"] == ""]
    assert len(blank) == 1 and len(_listing_asks(seen)) == 3, "the search's page, its page 2, and one blank search"


async def test_search_that_does_not_narrow_is_off_plan(js, monkeypatch):
    await _with_titles()
    data = await _site_with(_searching())
    _use(monkeypatch, _site(lambda q: _rows(8), 4))
    found = await _check(data)
    assert found["on_plan"] is False and found["scan"]["narrows"] is False
    [finding] = found["found"]
    assert finding["what"] == "The site's search does not narrow the list"
    assert "whole list" in finding["detail"]


async def test_narrowing_unknown_when_the_blank_search_answers_400(js, monkeypatch):
    await _with_titles()
    data = await _site_with(_searching())
    _use(monkeypatch, _site(lambda q: _rows(3) if q else _rows(8), 4, blank_status=400))
    found = await _check(data)
    assert found["on_plan"] is True and found["found"] == [] and found["scan"]["narrows"] is None


async def test_narrowing_unknown_when_robots_txt_closes_the_blank_search_and_a_refusal_is_still_a_refusal(
        js, monkeypatch):
    await _with_titles()
    data = await _site_with(_searching())
    _use(monkeypatch, _site(lambda q: _rows(3) if q else _rows(8), 4))
    real = Fetcher.request
    raised: list[Exception] = []

    async def request(self, method, url, **kw):
        if re.search(r"[?&]q=(&|$)", url) and raised:
            raise raised[0]
        return await real(self, method, url, **kw)

    monkeypatch.setattr(Fetcher, "request", request)
    raised.append(polite.RobotsRefused("robots.txt asks not to read /api/jobs"))
    closed = await _check(data)
    assert closed["on_plan"] is True and closed["found"] == [] and closed["scan"]["narrows"] is None
    raised[:] = [polite.Refused("the site said no")]
    refused = await _check(data)
    assert refused["on_plan"] is False and "asks not to be read" in refused["found"][0]["detail"]


# --- the way a site is scanned ------------------------------------------------------------------------------------


def test_scan_way_is_search_only_with_a_phrase_blank():
    assert paging_check.way(parse_recipe(_searching())) == "search"
    assert paging_check.way(parse_recipe(_request(params={"l": "{place}"}))) == "list"
    assert paging_check.way(parse_recipe(_request())) == "list"
    assert paging_check.way(parse_recipe(_list_page())) == "list"
    assert paging_check.way(parse_recipe({"kind": "adapter", "ats": SYSTEM_A, "board": board_of("acme")})) == "list"


async def test_read_ahead_reads_once_per_round_with_the_search(js, monkeypatch):
    await _with_titles()
    data = await _site_with(_searching(), project=True)
    _, seen = _use(monkeypatch, _site(lambda q: _rows(3) if q else _rows(8), 4))
    async with db.session_factory()() as session:
        import uuid

        project = await session.get(Project, uuid.UUID(data["project"]))
        ahead = await site_check.read_ahead(session, project)
        await session.commit()
    asked = len(seen)
    assert asked and len([r for r in _listing_asks(seen) if r.url.params["q"] == ""]) == 1
    with polite.read_ahead(ahead):
        first = await _check({**data, "item": {"key": "a", "status": "tried"}})
        second = await _check({**data, "item": {"key": "b", "status": "tried"}})
    assert first["scan"] == second["scan"] and first["scan"]["narrows"] is True
    assert len(_listing_asks(seen)) == len(_listing_asks(seen[:asked])), "the checks read nothing more of the listing"


def test_paging_finding_whats_are_fixed_sentences():
    seen = set()
    for how in ("repeats", "stops early", "paged", "one page", "not walked"):
        for narrowed in (True, False, None):
            for way in ("search", "list"):
                for found in paging_check.findings(way, how, narrowed, 20, 10):
                    seen.add(found["what"])
    assert seen == set(paging_check.WHATS)
    for what in seen:
        assert not re.search(r"\d", what) and " + " not in what


def test_said_has_no_counts_and_says_the_way():
    assert paging_check.said(None) == ""
    assert paging_check.said({"way": "list", "paging": "paged"}) == (
        "Scanned by title scan of the whole list; paging works")
    assert paging_check.said({"way": "search", "paging": "one page", "narrows": True}) == (
        "Scanned by the site's search; it narrows the list; the list is one page")
    assert not re.search(r"\d", paging_check.said({"way": "list", "paging": "stops early", "pages": [[10, 10]]}))
