"""Deep review 2 (app 2.58.1, lane dr2-visit-reads): the one-visit board read and the page, HTML and request recipes'
walks (docs/PRD.md 28.20, 28.5a, 28.5b; the owner, 2026-12-07: "fix it. go with your recommendations"). A refusal part
way through a read keeps what was read; a later search is judged against its own pages; a blank tab or an empty first
search is a soft-limit sign; a tab that gave no text is not opened again inside the retry days; a refusal during the
dwell is seen; the opened tabs are counted; a lapsed turn ends the walk and releases nothing it does not hold; a place
the site's list lacks is tried once; a posting's place at the top of its page ends the read on a clear mismatch. A fake
driver and fake pages stand in for the page browser; every site, page and word is made up."""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser.recipes import live as recipe_live
from app.jobsearch.browser.recipes import page_run as page_recipe
from app.jobsearch.fetch import host_stops, polite
from app.jobsearch.gating.place_screen import PlaceScreen
from app.jobsearch.models import JobPosting
from app.jobsearch.profile.schema import Profile
from app.sites import skills
from app.sites.search_fill import Search
from tests.jobsearch import test_html_recipes as html_tests
from tests.jobsearch import test_one_visit as one_visit
from tests.jobsearch import test_page_recipes as page_tests
from tests.jobsearch.test_board_chain import WHERE, PlaceBrowser
from tests.jobsearch.test_one_visit import BODY, HOST, World, rows_of, texts
from tests.sites import test_search_blanks as blanks
from tests.support import OWNER, scripted_tab

# the autouse fixtures of those files, under their own names
reset = one_visit.reset
quick = page_tests.quick


def _stops(monkeypatch) -> list[int]:
    got: list[int] = []

    async def recorded(host, code, why=None, via=None, path="page"):
        got.append(code)

    monkeypatch.setattr(host_stops, "record_fetch_refusal", recorded)
    return got


def _rests(monkeypatch) -> list[str]:
    got: list[str] = []

    async def rested(host, why):
        got.append(host)

    monkeypatch.setattr(host_stops, "record_fetch_rest", rested)
    return got


def _track_pages(world: World) -> list:
    """Every background tab the driver opens, in order."""
    pages: list = []
    original = world.driver.background

    @contextlib.asynccontextmanager
    async def tracked(opener, links, href):
        async with original(opener, links, href) as page:
            pages.append(page)
            yield page

    world.driver.background = tracked
    return pages


# --- item 2: a refusal part way through keeps what was read -------------------------------------------------------


async def test_a_refusal_after_two_tabs_stores_the_rows_and_texts_and_still_records_the_stop(monkeypatch):
    """Old: the refusal was raised and the rows and texts of the two tabs read before it were lost, so the same tabs
    were loaded again after the pause. New: the read ends as a read stopped, with them, and the stop is recorded."""
    world = World(monkeypatch, rows_of(4))
    world.driver.statuses = {f"https://{HOST}/job/3": 401}
    stops = _stops(monkeypatch)
    got = await world.run()
    assert texts(got) == {"/job/1": BODY, "/job/2": BODY, "/job/3": None, "/job/4": None}
    assert stops == [401], "the host's stop is recorded as before"
    assert got.truncated and "refus" in (got.note or "")
    assert got.refused, "the listing says a refusal ended it: no judgement against the recipe's median"
    assert world.driver.open_now == 0 and world.driver.events.count(f"read https://{HOST}/job/4") == 0


def test_a_read_a_refusal_ended_after_rows_is_not_judged_against_the_recipes_size():
    """Review of the lane, item 2: a refusal after rows is no `blocked` night any more, and a short listing must not
    count as a bad night either (two make the recipe stale): the read is kept and not judged, as a cut one is."""
    from types import SimpleNamespace

    from app.jobsearch.postings import site_reads

    stopped = SimpleNamespace(truncated=True, refused=True, postings=[{"title": "t"}])
    assert site_reads._unjudged(None, stopped, SimpleNamespace(deadline=None))
    whole = SimpleNamespace(truncated=False, refused=False, postings=[{"title": "t"}])
    assert not site_reads._unjudged(None, whole, SimpleNamespace(deadline=None))
    assert not site_reads._unjudged("an error", stopped, SimpleNamespace(deadline=None))


async def test_a_refusal_before_any_row_is_still_raised(monkeypatch):
    fake = scripted_tab(monkeypatch, page_tests.FakeBrowser({"a": [[page_tests.row(1)]]}, status=401))
    assert fake is None or True
    with pytest.raises(skills.SkillError) as stop:
        await page_recipe.run(skills.parse_recipe(page_tests._recipe()), ["a"])
    assert stop.value.status == 401


# --- item 32: a refusal during a tab's dwell is seen --------------------------------------------------------------


async def test_a_refusal_during_a_tabs_dwell_is_seen_and_ends_the_visit(monkeypatch):
    world = World(monkeypatch, rows_of(3))
    pages = _track_pages(world)
    stops = _stops(monkeypatch)
    inner = browser_code.sleep
    dwells: list[float] = []

    async def sleep(seconds):
        await inner(seconds)
        if seconds >= 30.0:
            dwells.append(seconds)
            if len(dwells) == 2:  # the second tab's page is answered 401 while it is being read
                pages[1].answer(401, pages[1].url)

    monkeypatch.setattr(browser_code, "sleep", sleep)
    got = await world.run()
    assert stops == [401]
    assert texts(got) == {"/job/1": BODY, "/job/2": None, "/job/3": None}, "nothing is kept of a refused page"
    assert len(dwells) == 2, "no tab is read after the refusal"


# --- item 7: soft-limit signs --------------------------------------------------------------------------------------


async def test_two_blank_tabs_in_a_row_rest_the_host_and_end_the_visit(monkeypatch):
    world = World(monkeypatch, rows_of(4))
    world.post.body = "short"
    rests = _rests(monkeypatch)
    got = await world.run()
    assert rests == [HOST], "the host is rested the way a refusal rests it, no stop for good"
    assert len([e for e in world.driver.events if e.startswith("read")]) == 2, "no third tab is read"
    assert len(got.postings) == 4 and all(v is None for v in texts(got).values())
    assert world.driver.open_now == 0


async def test_two_searches_that_listed_nothing_and_say_nothing_rest_the_host(monkeypatch):
    scripted_tab(monkeypatch, page_tests.FakeBrowser({"a": [[]], "b": [[]]}))

    async def plain_page(_tools, _sid):
        return SimpleNamespace(html="<html><body>Welcome to our careers.</body></html>", url=page_tests.START)

    monkeypatch.setattr(page_recipe.recipe_interact, "snapshot", plain_page)
    rests = _rests(monkeypatch)
    with pytest.raises(polite.Rested):
        await page_recipe.run(skills.parse_recipe(page_tests._recipe()), ["a", "b"])
    assert rests == [page_tests.HOST]


async def test_searches_that_listed_rows_but_added_nothing_new_are_no_soft_limit_sign(monkeypatch):
    """Overlapping searches (similar title words) list the same rows. A search that listed rows says something, so it
    is no sign even when it adds nothing new (PRD 28.5a: a sign is a search that listed nothing)."""
    same = [[page_tests.row(1), page_tests.row(2)]]
    scripted_tab(monkeypatch, page_tests.FakeBrowser({"a": same, "b": same, "c": same}))

    async def plain_page(_tools, _sid):
        return SimpleNamespace(html="<html><body>Welcome to our careers.</body></html>", url=page_tests.START)

    monkeypatch.setattr(page_recipe.recipe_interact, "snapshot", plain_page)
    rests = _rests(monkeypatch)
    got = await page_recipe.run(skills.parse_recipe(page_tests._recipe()), ["a", "b", "c"])
    assert rests == [], "the host is not rested"
    assert len(got.postings) == 2


# --- item 30, 31: no text, not asked again inside the retry days --------------------------------------------------


async def test_a_tab_that_gave_no_text_is_not_opened_again_inside_the_retry_days(monkeypatch):
    world = World(monkeypatch, rows_of(2))
    world.post.body = "short"
    marked: list[str] = []

    async def mark(ids):
        marked.extend(ids)

    first = world.visit()
    first.mark_tried = mark  # type: ignore[attr-defined]
    await world.run(first)
    assert sorted(marked) == ["/job/1", "/job/2"], "each tab that gave no text is stamped"
    opened = len(world.driver.clicks)

    async def tried(ids):
        return {i for i in ids if i in marked}

    again = world.visit()
    again.tried_lately = tried  # type: ignore[attr-defined]
    await world.run(again)
    assert len(world.driver.clicks) == opened, "inside the retry days nothing is opened again"


def _row_of_details(session, source, ext_id, *, tried: datetime | None):
    session.add(JobPosting(owner=OWNER, employer_id=source, ats="own_site", ext_id=ext_id, company="Acme",
                           title="Analyst", url=f"https://{HOST}/{ext_id}", links=[f"https://{HOST}/{ext_id}"],
                           first_seen=datetime(2026, 12, 1, tzinfo=UTC), last_seen=datetime(2026, 12, 1, tzinfo=UTC),
                           detail_at=tried))


async def test_a_detail_that_gave_no_text_is_stamped_and_not_asked_for_again_inside_the_retry_days(js, monkeypatch):
    import uuid

    asked: list[str] = []

    async def read_detail(_fetch, _recipe, ext_id):
        asked.append(ext_id)
        return SimpleNamespace(text=None)

    monkeypatch.setattr(skills, "parse_recipe", lambda _r: skills.RequestRecipe.model_construct(detail=object()))
    monkeypatch.setattr(skills, "read_detail", read_detail)
    source = uuid.uuid4()
    row = SimpleNamespace(owner=OWNER, recipe={})
    async with db.session_factory()() as session:
        _row_of_details(session, source, "e0", tried=None)
        await session.commit()
    for _ in range(2):
        async with db.session_factory()() as session:
            listing = SimpleNamespace(postings=[{"ext_id": "e0"}, {"ext_id": "e9"}])
            await recipe_live.with_details(session, polite.Fetcher(), row, listing, source)
            await session.commit()
    assert asked == ["e0", "e9", "e9"], "the posting stamped by the first try is left alone the second night"
    async with db.session_factory()() as session:
        stamped = await session.scalar(select(JobPosting.detail_at).where(JobPosting.ext_id == "e0"))
    assert stamped is not None


async def test_the_running_visit_is_built_with_the_records_of_tabs_that_gave_no_text(monkeypatch):
    from app.jobsearch.postings import site_reads

    got = {}

    async def run(recipe, terms, **kw):
        got["visit"] = kw["visit"]

    item = SimpleNamespace(skill=SimpleNamespace(recipe={}), site=SimpleNamespace(owner=OWNER, url=f"https://{HOST}/x"),
                           source_id=None, group_key="sys:example")
    monkeypatch.setattr(skills, "parse_page", lambda recipe: SimpleNamespace(text=True))
    monkeypatch.setattr(page_recipe, "run", run)
    await site_reads._page_read(item, ["x"])
    assert got["visit"].tried_lately is not None and got["visit"].mark_tried is not None


async def test_a_tab_that_gave_no_text_is_stamped_and_reported_tried_lately(js):
    """Item 31 in the running app: a tab that gave no text is stamped (`detail_at`) and is then reported as tried
    lately; a posting not stamped is not."""
    import uuid

    from app.jobsearch.postings import site_reads

    source = uuid.uuid4()
    async with db.session_factory()() as session:
        for ext in ("e1", "e2"):
            _row_of_details(session, source, ext, tried=None)
        await session.commit()
    tried = site_reads._tried_lately(OWNER, source)
    assert await tried(["e1", "e2"]) == set()
    await site_reads._mark_tried(OWNER, source)(["e1"])
    assert await tried(["e1", "e2"]) == {"e1"}


async def test_a_detail_tried_before_the_retry_days_is_asked_for_again(js, monkeypatch):
    import uuid

    asked: list[str] = []

    async def read_detail(_fetch, _recipe, ext_id):
        asked.append(ext_id)
        return SimpleNamespace(text="the text")

    monkeypatch.setattr(skills, "parse_recipe", lambda _r: skills.RequestRecipe.model_construct(detail=object()))
    monkeypatch.setattr(skills, "read_detail", read_detail)
    source = uuid.uuid4()
    async with db.session_factory()() as session:
        _row_of_details(session, source, "old", tried=datetime.now(UTC) - timedelta(days=30))
        await session.commit()
        listing = SimpleNamespace(postings=[{"ext_id": "old"}])
        await recipe_live.with_details(session, polite.Fetcher(), SimpleNamespace(owner=OWNER, recipe={}), listing,
                                       source)
    assert asked == ["old"]


# --- item 33: the opened tabs are counted -------------------------------------------------------------------------


async def test_the_opened_tabs_are_counted_in_the_listings_requests(monkeypatch):
    world = World(monkeypatch, rows_of(3))
    got = await world.run()
    assert got.requests == 1 + 3, "one results page and three tabs"


# --- item 35: a lapsed turn ----------------------------------------------------------------------------------------


async def test_a_lapsed_turn_ends_the_walk_and_never_releases_a_lock_it_does_not_hold(monkeypatch):
    results = [rows_of(4), [("Programs Director 9", f"https://{HOST}/job/9", "Springdale")]]
    world = World(monkeypatch, rows_of(4))
    world.listing.results = {"": results}
    lock = asyncio.Lock()
    hogs: list[asyncio.Task] = []

    async def hog():
        async with lock:
            await asyncio.sleep(3600)

    def at_read(href):
        if not hogs:
            hogs.append(asyncio.get_running_loop().create_task(hog()))

    world.driver.hook = at_read
    monkeypatch.setattr(page_recipe, "_one_tab", lock)
    monkeypatch.setattr(page_recipe, "TURN_RETAKE_SECONDS", 0.05)
    try:
        got = await world.run()
        assert lock.locked(), "the lock another read holds was not released by a turn that no longer had it"
        assert "button.next" not in world.listing.clicked, "no further page is loaded after the turn lapsed"
        assert {p["ext_id"] for p in got.postings} == {f"/job/{n}" for n in range(1, 5)}
    finally:
        for task in hogs:
            task.cancel()
        await asyncio.gather(*hogs, return_exceptions=True)


async def test_lending_a_turn_that_is_not_held_changes_nothing(monkeypatch):
    class Counting(asyncio.Lock):
        releases = 0

        def release(self) -> None:
            self.releases += 1
            super().release()

    lock = Counting()
    await lock.acquire()  # another read's
    turn = page_recipe._Turn()
    turn.held, turn.lapsed = False, True
    monkeypatch.setattr(page_recipe, "_one_tab", lock)
    assert await turn.give() is False
    assert lock.releases == 0 and lock.locked()


# --- item 6: a repeated page is judged against this search's own pages ---------------------------------------------


async def test_a_later_search_whose_first_page_overlaps_an_earlier_one_is_still_paged(monkeypatch):
    row = page_tests.row
    scripted_tab(monkeypatch, page_tests.FakeBrowser({"a": [[row(1), row(2)], [row(3)]],
                                                      "b": [[row(1), row(2)], [row(4)]]}))
    listing = await page_recipe.run(skills.parse_recipe(page_tests._recipe()), ["a", "b"])
    assert {p["ext_id"] for p in listing.postings} == {f"/job/{n}" for n in (1, 2, 3, 4)}
    assert "repeated" not in (listing.note or "")


async def test_a_page_that_repeats_its_own_search_still_ends_the_walk(monkeypatch):
    row = page_tests.row
    scripted_tab(monkeypatch, page_tests.FakeBrowser({"a": [[row(1), row(2)], [row(1), row(2)], [row(3)]],
                                                      "b": [[row(1), row(2)], [row(1), row(2)], [row(4)]]}))
    listing = await page_recipe.run(skills.parse_recipe(page_tests._recipe()), ["a", "b"])
    assert {p["ext_id"] for p in listing.postings} == {"/job/1", "/job/2"} and "repeated" in (listing.note or "")


async def test_a_later_html_search_whose_first_page_overlaps_an_earlier_one_is_still_paged():
    from app.jobsearch.browser.recipes import html_run

    listing = html_tests.listing
    search = f"https://{html_tests.HOST}/s?q={{phrase}}"
    a, b = f"https://{html_tests.HOST}/s?q=a", f"https://{html_tests.HOST}/s?q=b"
    fetch = html_tests.FakeFetcher({a: listing([1, 2], next_to="/s?q=a&p=2"), f"{a}&p=2": listing([3]),
                                    b: listing([1, 2], next_to="/s?q=b&p=2"), f"{b}&p=2": listing([4])})
    got = await html_run.run(fetch, html_tests._parsed(search_url=search), search=Search(("a", "b")))
    assert {p["ext_id"] for p in got.postings} == {f"/job/{n}" for n in (1, 2, 3, 4)}
    assert "repeated" not in (got.note or "")


async def test_a_later_request_search_whose_first_page_overlaps_an_earlier_one_is_still_paged():
    seen: list[httpx.Request] = []

    def handle(request):
        start = int(request.url.params["start"])
        base = 100 if request.url.params["q"] == "b" else 0
        ids = [1, 2] if start == 0 else [base + 3]  # both searches share their first page
        return httpx.Response(200, json={"jobs": blanks._rows(*ids)})

    recipe = blanks._recipe(params={"q": "{phrase}", "start": "{offset}"}, page={"param": "offset", "size": 2})
    got = await skills.run_recipe(blanks._fetcher(handle, seen), recipe, search=Search(("a", "b")))
    assert [(r.url.params["q"], r.url.params["start"]) for r in seen] == [("a", "0"), ("a", "2"), ("b", "0"),
                                                                           ("b", "2")]
    assert sorted(p["ext_id"] for p in got.postings) == ["1", "103", "2", "3"]


# --- item 36: a place with no entry is tried once ------------------------------------------------------------------


async def test_a_place_the_sites_list_has_no_entry_for_is_tried_once_not_for_every_term(monkeypatch):
    fake = PlaceBrowser({"a": [[page_tests.row(1)]], "b": [[page_tests.row(2)]]})
    scripted_tab(monkeypatch, fake)
    tried: list[str] = []

    async def no_entry(_t, _selector, place):
        tried.append(place)
        raise page_recipe.NoEntry(place)

    monkeypatch.setattr(page_recipe, "pick_suggestion", no_entry)
    recipe = skills.parse_recipe(page_tests._recipe(place=WHERE, place_pick=True))
    listing = await page_recipe.run(recipe, ["a", "b"], places=["Nowhere"])
    assert tried == ["Nowhere"]
    assert "Nowhere" in (listing.note or "")


# --- item 28: the posting's place at the top of its page ends the read on a clear mismatch ----------------------


def _budapest_page(state=None):
    ld = ('<script type="application/ld+json">{"@context":"https://schema.org","@type":"JobPosting",'
          '"title":"Programs Director","jobLocation":{"@type":"Place","address":{"@type":"PostalAddress",'
          '"addressLocality":"Budapest","addressCountry":"Hungary"}}}</script>')

    async def evaluate(self, tab, expression):
        return {"ld": [ld], "head": ""}

    return evaluate


def _screen() -> PlaceScreen:
    gates = {"location": {"remote": {"on": True, "locations": ["United States"]},
                          "hybrid": {"on": True, "locations": ["Oakfield, OH"]},
                          "in_person": {"on": True, "locations": ["Oakfield, OH"]}}}
    return PlaceScreen.of(Profile.model_validate({"gates": gates}))


async def test_a_visit_tab_whose_page_names_a_clear_mismatch_place_is_not_scrolled_or_read(monkeypatch):
    monkeypatch.setattr(one_visit.VisitDriver, "evaluate", _budapest_page(), raising=False)
    world = World(monkeypatch, [("Programs Director 1", f"https://{HOST}/job/1", "")])
    visit = world.visit()
    visit.place_screen = _screen()
    pages = _track_pages(world)
    got = await world.run(visit)
    assert texts(got) == {"/job/1": None}, "the read ended at the top of the page"
    assert not any(s >= 30.0 for s in world.sleeps), "no dwell"
    assert pages and not pages[0].mouse.turns, "nothing was scrolled"
    assert "Budapest" in (got.postings[0]["location"] or ""), "the place the page names is on the posting"


async def test_a_visit_tab_whose_page_place_is_fine_is_read_as_before(monkeypatch):
    world = World(monkeypatch, [("Programs Director 1", f"https://{HOST}/job/1", "")])
    visit = world.visit()
    visit.place_screen = _screen()
    got = await world.run(visit)
    assert texts(got) == {"/job/1": BODY}
