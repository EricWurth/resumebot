"""A marked board is read the way a person reads a career site, in the page browser (the owner, 2026-11-29: "I want our
requests to be normal ass traffic for loading a website. nothing shady. no extra probing. no extra side requests to
confirm anything."; "keep ... overall ... Then you will have some workdays using the new browser process. some
using the API."). A fake tab stands in for the page browser: no test opens a browser or reaches the network, and the
transport the fetcher is given fails the test on any request at all."""

import contextlib
import json
import re
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import adapters
from app.jobsearch.adapters import Listing, _posting
from app.jobsearch.browser import camoufox
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser.recipes import page_run, person
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import host_stops
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.gating import title_screen
from app.jobsearch.models import Employer, JobPosting
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import person_read, role_postings
from app.sites import skills
from tests.support import EXAMPLE_SYSTEM, OWNER, save_criteria

NIGHT = datetime(2026, 11, 30, 6, 0, tzinfo=UTC)
BASE = "https://jobs.example.test/Careers"
BODY = "Five years of programs experience, a degree or the same in experience. " * 8
RECIPE = {"kind": "page", "url": BASE, "search": "input#q", "links": "a.job", "row": "li.row", "location": ".where",
          "job_id": ".req", "text": "div#desc"}


def listed(n: int, title: str | None = None) -> tuple:
    return (title or f"Programs Lead {n}", f"{BASE}/job/Oakfield/Role-{n}_R{n}", "Oakfield", f"R{n}")


class World:
    """The site: what each typed phrase finds, what a click opens, and everything the visit did, in order."""

    def __init__(self, results: dict[str, list[tuple]]) -> None:
        self.results = results
        self.events: list[str] = []
        self.state = "none"
        self.typed = ""
        self.marked: str | None = None
        self.opened: list[str] = []
        self.refuse: dict[str, int] = {}  # a state it is refused in -> the status
        self.check_stays_at: str | None = None
        self.pending: int | None = None
        self.sleeps: list[float] = []
        self.robots_asked: list[str] = []
        self.body = BODY
        self.known: set[str] = set()
        self.password = False  # the page shows a password field
        self.box = True  # the search box ever draws on the board's page
        self.box_late = 0  # the waits for the box that come back empty before it draws
        self.waits_for_box = 0

    def rows(self) -> list[tuple]:
        return self.results.get(self.typed, [])

    def enter(self, state: str) -> None:
        self.state = state
        self.pending = self.refuse.get(state)


class FakeDriver:
    def __init__(self, world: World) -> None:
        self.world = world

    async def type_text(self, page, selector, text, rng=None) -> bool:
        assert selector == RECIPE["search"], "the owner's words go in the site's own search box and nowhere else"
        self.world.typed = text
        self.world.events.append(f"type {text}")
        return True

    async def click_row(self, page, links, href) -> bool:
        assert links == RECIPE["links"], "the only click is on the result's own title link"
        w = self.world
        if not any(h == href for _t, h, _p, _i in w.rows()):
            return False
        w.marked = href
        self.world.events.append(f"click {self.world.marked}")
        self.world.opened.append(self.world.marked or "")
        self.world.enter("posting")
        return True

    async def settle(self, page):
        return (camoufox.STAYS if self.world.check_stays_at == self.world.state else None), False


class FakePage:
    def __init__(self, world: World) -> None:
        self.world = world
        self.keyboard = SimpleNamespace(press=self.press)

    async def press(self, key: str) -> None:
        assert key == "Enter"
        self.world.events.append("enter")
        self.world.enter("results")

    async def go_back(self, **options) -> None:
        self.world.events.append("back")
        self.world.enter("results")


class FakeTab:
    """`page_run.Tab`'s face as the visit uses it, over the world's state."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.backend = SimpleNamespace(driver=FakeDriver(world), page=FakePage(world), scroll=self.scroll)
        self.tools, self.sid = None, ""
        self.statuses: tuple[int, ...] = ()
        self.refused_at: str | None = None

    async def scroll(self, sleep) -> int:
        self.world.events.append("scroll")
        return 3

    async def go(self, url: str):
        self.world.events.append(f"load {url}")
        self.world.enter("board")
        return self.world.refuse.get("board")

    def stop(self, host: str):
        got, self.world.pending = self.world.pending, None
        self.refused_at = f"https://{host}/x" if got else None
        return got

    async def wait_for(self, selector: str) -> bool:
        w = self.world
        if selector == "input#q" and w.state == "board":
            w.waits_for_box += 1
            if not w.box or w.box_late >= w.waits_for_box:
                return False
        return {"input#q": w.state in ("board", "results"), "a.job": w.state == "results" and bool(w.rows()),
                "div#desc": w.state == "posting"}.get(selector, False)

    async def value(self, expression: str):
        name, args = re.match(r"/\*rb:(\w+)\*/ //(.*)", expression).groups()
        args = json.loads(args)
        w = self.world
        if name == "rows":
            return [{"href": h, "title": t, "location": p, "job_id": i, "company": None, "apply": None}
                    for t, h, p, i in w.rows()]
        if name == "password":
            return {"password": w.password}
        if name == "look":
            return {"url": BASE, "title": "Careers", "text": w.body.strip()[:200]}
        if name == "text":
            return {"text": ("Count 12 results" if args[0] == "#count" else w.body)}
        raise AssertionError(f"the visit ran a script it should not: {name}")


class Adapter:
    """A job system's reader with a feed (`read`) and a way to be read as a person (`person_page`, `person_posting`)."""

    filters = False

    def __init__(self, person_page: bool = True, page_only: bool = False, calm: bool = False) -> None:
        self.feed_reads = 0
        self.page_only = page_only
        self.calm = calm
        self.person_page = self._page if person_page else None

    def _page(self, board: dict) -> dict:
        return {"recipe": RECIPE, "count": "#count"}

    def person_posting(self, board: dict, row: dict) -> dict | None:
        tail = row["href"].split("/Careers", 1)[1]
        return {"ext_id": row.get("job_id") or tail, "url": row["href"]}

    async def read(self, fetch, board):
        self.feed_reads += 1
        return Listing([_posting(ext_id="F1", title="Programs Lead via the feed", location="Oakfield",
                                 url=f"{BASE}/job/Oakfield/Feed_F1")])


def _no_request(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"the app made a request of its own: {request.method} {request.url}")


def _fetch() -> Fetcher:
    return Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(_no_request)), per_host_seconds=0)


@pytest.fixture
def world(monkeypatch):
    w = World({"Director of Programs": [listed(1), listed(2), listed(3, "Timekeeper - Temporary")]})

    @contextlib.asynccontextmanager
    async def tab(url=None):
        yield FakeTab(w)

    async def sleep(seconds):
        w.sleeps.append(float(seconds))

    async def allowed(self, url):
        w.robots_asked.append(url)
        return "disallowed" not in url

    monkeypatch.setattr(page_run, "tab", tab)
    monkeypatch.setattr(browser_code, "sleep", sleep)
    monkeypatch.setattr(Fetcher, "allows", allowed)
    monkeypatch.setattr(postings.ats, "board_url", lambda system, board: BASE)
    return w


async def _marked(session, adapter, marked=True, name="Marked Co"):
    e = await employers.find_or_make(session, OWNER, name)
    e.ats, e.board = EXAMPLE_SYSTEM, {"slug": name}
    if marked:
        person_read.set_mark(e, True)
    await session.flush()
    return e


async def _target(*phrases):
    await save_criteria(OWNER, target_roles=[
        {"id": f"t{i}", "name": p, "titles": [p]} for i, p in enumerate(phrases)])


async def _texts(session) -> dict[str, str | None]:
    rows = (await session.scalars(select(JobPosting))).all()
    copies = await role_postings.copy_texts(session, rows)
    return {p.ext_id: role_postings.working_text(p, copies[p.id][0] if p.id in copies else None) for p in rows}


async def test_a_marked_board_is_read_by_search_and_click_and_its_postings_are_stored_with_their_text(js, monkeypatch,
                                                                                                     world):
    adapter = Adapter()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    await _target("Director of Programs")
    async with db.session_factory()() as session:
        await _marked(session, adapter)
        done = await postings.refresh(session, OWNER, _fetch(), now=NIGHT)
        await session.commit()
    assert world.events == [
        f"load {BASE}", "type Director of Programs", "enter", f"click {BASE}/job/Oakfield/Role-1_R1", "scroll",
        "back", f"click {BASE}/job/Oakfield/Role-2_R2", "scroll", "back"], \
        "one page load, the words typed, Enter, then a click on each title that passes the screen, and Back"
    assert adapter.feed_reads == 0, "a marked board is not asked through its feed"
    assert (done["failed"], done["unread"], done["new"]) == (0, 0, 3)
    async with db.session_factory()() as session:
        texts = await _texts(session)
        employer = (await session.scalars(select(Employer))).one()
    assert texts["R1"] == BODY.strip() and texts["R2"] == BODY.strip()
    assert not texts["R3"], "a row the title screen stopped is stored all the same, with no text and no tab"
    assert employer.fetch_ok and "read like a person: 1 searches, 2 postings opened" in employer.fetch_note
    assert world.sleeps and max(world.sleeps) >= 60, "a person's gap follows the board"


async def test_a_search_box_that_draws_after_the_first_wait_is_typed_in_and_the_board_read(js, monkeypatch, world):
    """12-12: 37 of 51 boards failed as a changed shape after one 12-second wait for a box a loaded browser drew late.
    Old: the first empty wait raised. New: the box is waited for again, and the board is read."""
    adapter = Adapter()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    world.box_late = 1
    await _target("Director of Programs")
    async with db.session_factory()() as session:
        await _marked(session, adapter)
        done = await postings.refresh(session, OWNER, _fetch(), now=NIGHT)
    assert (done["failed"], done["new"]) == (0, 3) and "type Director of Programs" in world.events


async def test_a_box_that_never_draws_on_a_page_with_no_text_is_a_page_not_loaded_and_holds_nothing(
        js, monkeypatch, world):
    """Old: kind=shape, and the board's turn held through the 60 to 120 second gap. New (the owner, 2026-12-08: a page
    that cannot be loaded counts like a site that is down): not begun, no failure, no gap, nothing typed."""
    adapter = Adapter()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    world.box, world.body = False, ""
    await _target("Director of Programs")
    async with db.session_factory()() as session:
        await _marked(session, adapter)
        done = await postings.refresh(session, OWNER, _fetch(), now=NIGHT)
    assert done["failed"] == 0 and done["new"] == 0
    assert world.events == [f"load {BASE}"] and not world.sleeps


async def test_a_box_missing_on_a_page_that_drew_other_content_is_still_a_changed_shape(js, monkeypatch, world):
    adapter = Adapter()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    world.box = False
    await _target("Director of Programs")
    async with db.session_factory()() as session:
        await _marked(session, adapter)
        done = await postings.refresh(session, OWNER, _fetch(), now=NIGHT)
    assert done["failed"] == 1 and world.events == [f"load {BASE}"]


async def test_an_unmarked_board_is_read_through_its_feed_as_ever(js, monkeypatch, world):
    adapter = Adapter()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    await _target("Director of Programs")
    async with db.session_factory()() as session:
        await _marked(session, adapter, marked=False)
        done = await postings.refresh(session, OWNER, _fetch(), now=NIGHT)
    assert adapter.feed_reads == 1 and world.events == [] and done["new"] == 1


async def test_every_board_of_a_page_only_job_system_is_read_like_a_person_marked_or_not(js, monkeypatch, world):
    """Old: only a marked board was. New (2.44.1, the owner, 2026-11-30: "move them all to browser based reads
    tonight."; PRD 28.5j): an unmarked board of a system that is read only in the page browser is too, and no feed is
    asked."""
    adapter = Adapter(page_only=True)
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    await _target("Director of Programs")
    async with db.session_factory()() as session:
        employer = await _marked(session, adapter, marked=False)
        assert person_read.is_marked(employer) and person_read.page_of(employer) is not None
        done = await postings.refresh(session, OWNER, _fetch(), now=NIGHT)
    assert adapter.feed_reads == 0 and [e for e in world.events if e.startswith("load")] == [f"load {BASE}"]
    assert done["new"] == 3


def test_a_board_not_fetched_in_the_last_day_is_read_before_one_fetched_within_it():
    from datetime import timedelta

    fresh = Employer(owner=OWNER, name="a", fetched_at=NIGHT - timedelta(hours=5))
    stale = Employer(owner=OWNER, name="b", fetched_at=NIGHT - timedelta(days=2))
    never = Employer(owner=OWNER, name="c", fetched_at=None)
    assert [postings.needs_a_read(e, NIGHT) for e in (fresh, stale, never)] == [False, True, True]


async def test_three_boards_refused_in_the_page_browser_in_a_row_rest_the_calm_job_system(monkeypatch):
    """The calm rest counts a page refusal (a page-only system sends no plain request, so it is the only kind): the
    third different board raises `Rested`, a board read through in between forgets the count."""
    from app.jobsearch.fetch import groups
    from app.jobsearch.fetch.polite import Refused, Rested

    rests: list[str] = []

    async def rested(host, why):
        rests.append(why)

    monkeypatch.setattr(host_stops, "record_fetch_rest", rested)
    monkeypatch.setattr(groups, "group_of_host", lambda host: "system:pageonly")
    adapter = Adapter(page_only=True, calm=True)
    boards = [f"https://t{n}.example.test/Careers" for n in range(3)]
    try:
        await person_read._calm_rest(boards[0], adapter, Refused("429"))
        await person_read._calm_rest(boards[1], adapter, Refused("429"))
        with pytest.raises(Rested):
            await person_read._calm_rest(boards[2], adapter, Refused("429"))
        assert len(rests) == 1 and "3 different boards" in rests[0]
        groups.calm_read("system:pageonly")
        await person_read._calm_rest(boards[0], adapter, Refused("429"))
        await person_read._calm_rest(boards[1], adapter, Refused("429"))
    finally:
        groups.calm_read("system:pageonly")


async def test_a_mark_on_a_board_whose_job_system_cannot_be_read_so_changes_nothing(js, monkeypatch, world):
    adapter = Adapter(person_page=False)
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    await _target("Director of Programs")
    async with db.session_factory()() as session:
        await _marked(session, adapter)
        await postings.refresh(session, OWNER, _fetch(), now=NIGHT)
    assert adapter.feed_reads == 1 and world.events == []


@pytest.mark.parametrize("status", [403, 429])
async def test_a_refusal_ends_the_board_for_the_night_with_no_retry_and_no_feed_request(js, monkeypatch, world, status):
    adapter = Adapter()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    stops: list[tuple] = []

    async def recorded(host, code, why=None, via=None):
        stops.append((host, code, via))

    monkeypatch.setattr(host_stops, "record_fetch_refusal", recorded)
    world.refuse["results"] = status
    await _target("Director of Programs", "Programs Manager")
    async with db.session_factory()() as session:
        await _marked(session, adapter)
        done = await postings.refresh(session, OWNER, _fetch(), now=NIGHT)
    assert (done["failed"], done["new"]) == (1, 0)
    assert done["faults"][0]["kind"] == "refused" and str(status) in done["faults"][0]["why"]
    assert world.events == [f"load {BASE}", "type Director of Programs", "enter"], "nothing is asked again"
    assert [(code, via) for _h, code, via in stops] == [(status, None)], "counted once, under the refusal rules"
    assert adapter.feed_reads == 0


async def test_a_bot_check_that_stays_is_a_refusal_recorded_as_one_and_nothing_is_clicked(js, monkeypatch, world):
    adapter = Adapter()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    stops: list[tuple] = []

    async def recorded(host, code, why=None, via=None):
        stops.append((code, via))

    monkeypatch.setattr(host_stops, "record_fetch_refusal", recorded)
    world.check_stays_at = "results"
    await _target("Director of Programs")
    async with db.session_factory()() as session:
        await _marked(session, adapter)
        done = await postings.refresh(session, OWNER, _fetch(), now=NIGHT)
    assert done["failed"] == 1 and not world.opened and stops == [(202, "recipe")]


async def test_a_replayed_search_types_nothing_when_the_page_shows_a_password_field(js, monkeypatch, world):
    """R-BRW-01 (2.57.4): nothing is typed in a sign-in field and never a password; a board page that turned into a
    sign-in page gets no word typed, no Enter, and the read fails as a replay: no refusal, no stop."""
    adapter = Adapter()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    stops: list[tuple] = []

    async def recorded(host, code, why=None, via=None):
        stops.append((code, via))

    monkeypatch.setattr(host_stops, "record_fetch_refusal", recorded)
    world.password = True
    await _target("Director of Programs")
    async with db.session_factory()() as session:
        await _marked(session, adapter)
        done = await postings.refresh(session, OWNER, _fetch(), now=NIGHT)
    assert done["failed"] == 1 and stops == []
    assert not any(e.startswith(("type", "enter", "click")) for e in world.events)


async def test_a_refusal_on_a_postings_own_page_ends_the_board_too(js, monkeypatch, world):
    adapter = Adapter()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    monkeypatch.setattr(host_stops, "record_fetch_refusal", lambda *a, **k: _async_none())
    world.refuse["posting"] = 429
    await _target("Director of Programs")
    async with db.session_factory()() as session:
        await _marked(session, adapter)
        done = await postings.refresh(session, OWNER, _fetch(), now=NIGHT)
    # Old: the board failed and its rows were lost. New (2.58.1, PRD 28.5j): the rows listed before the refusal are
    # stored and the refusal is told in the board's note.
    assert done["failed"] == 0 and done["new"] == 3 and len(world.opened) == 1, "the second posting is never clicked"


async def _async_none():
    return None


async def test_no_request_but_page_loads_is_made_for_a_marked_board(js, monkeypatch, world):
    """The fetcher's transport fails on any request, and the visit's own events are only a load, typing, Enter, clicks,
    scrolls and Back."""
    adapter = Adapter()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    await _target("Director of Programs")
    fetch = _fetch()
    async with db.session_factory()() as session:
        await _marked(session, adapter)
        await postings.refresh(session, OWNER, fetch, now=NIGHT)
    assert fetch.requests == 0
    assert {e.split(" ")[0] for e in world.events} <= {"load", "type", "enter", "click", "scroll", "back"}
    assert [e for e in world.events if e.startswith("load")] == [f"load {BASE}"]


async def test_the_most_searches_and_new_postings_of_a_night_are_a_persons(monkeypatch, world):
    phrases = [f"Programs Role {n}" for n in range(6)]
    world.results = {p: [listed(10 * i + n, f"Programs Lead {10 * i + n}") for n in range(1, 5)]
                     for i, p in enumerate(phrases)}
    recipe = skills.parse_page(RECIPE)

    async def nothing_known(ids):
        return set()

    visit = await person.read(recipe, phrases, fetch=_fetch(), title_words=title_screen.meaningful(phrases),
                              known_text=nothing_known, ext_id_of=lambda row: row["job_id"], count="#count")
    assert person.SEARCHES_MOST == 4 and visit.opened == person.NEW_MOST == 5
    assert visit.searches == 2, "the opens fill in the second search: no third search is typed"
    assert len([e for e in world.events if e.startswith("type")]) == 2
    assert len(visit.rows) == 8 and sum(1 for r in visit.rows if r.get("text")) == 5
    assert visit.found and visit.found[0].startswith("Programs Role 0: Count")


async def test_the_visit_ends_when_the_opens_are_full_and_types_no_further_search(monkeypatch, world):
    phrases = [f"Programs Role {n}" for n in range(4)]
    world.results = {p: [listed(10 * i + n, f"Programs Lead {10 * i + n}") for n in range(1, 8)]
                     for i, p in enumerate(phrases)}
    recipe = skills.parse_page(RECIPE)

    async def nothing_known(ids):
        return set()

    visit = await person.read(recipe, phrases, fetch=_fetch(), title_words=title_screen.meaningful(phrases),
                              known_text=nothing_known, ext_id_of=lambda row: row["job_id"], count="#count")
    assert visit.opened == person.NEW_MOST and visit.searches == 1
    assert [e for e in world.events if e.startswith("type")] == ["type Programs Role 0"]
    assert len(visit.rows) == 7, "the rows listed so far stay kept"


async def test_with_fewer_opens_than_the_most_every_word_is_still_searched(monkeypatch, world):
    phrases = [f"Programs Role {n}" for n in range(4)]
    world.results = {p: [listed(10 * i + 1, f"Programs Lead {10 * i + 1}")] for i, p in enumerate(phrases)}
    recipe = skills.parse_page(RECIPE)

    async def nothing_known(ids):
        return set()

    visit = await person.read(recipe, phrases, fetch=_fetch(), title_words=title_screen.meaningful(phrases),
                              known_text=nothing_known, ext_id_of=lambda row: row["job_id"], count="#count")
    assert visit.opened == 4 < person.NEW_MOST and visit.searches == 4


async def test_a_posting_whose_text_the_index_holds_is_not_opened_again(monkeypatch, world):
    recipe = skills.parse_page(RECIPE)
    asked: list[list[str]] = []

    async def known(ids):
        asked.append(list(ids))
        return {"R1"}

    visit = await person.read(recipe, ["Director of Programs"], fetch=_fetch(),
                              title_words=title_screen.meaningful(["Director of Programs"]), known_text=known,
                              ext_id_of=lambda row: row["job_id"])
    assert asked == [["R1", "R2"]], "asked once with no tab open, and only of the rows that pass the title screen"
    assert world.opened == [f"{BASE}/job/Oakfield/Role-2_R2"] and visit.opened == 1


async def test_a_page_the_fetchers_robots_check_would_refuse_is_opened_and_never_asked_about(monkeypatch, world):
    """A read in the page browser consults no robots.txt (the owner, 2026-11-30; PRD 28.5g, 28.5j). Old: a posting
    robots.txt disallowed was not opened. New: it is opened, and `Fetcher.allows` is never asked."""
    world.results = {"Director of Programs": [("Programs Lead", f"{BASE}/job/Oakfield/disallowed-1_R1", "O", "R1"),
                                              listed(2)]}
    recipe = skills.parse_page(RECIPE)

    async def nothing_known(ids):
        return set()

    await person.read(recipe, ["Director of Programs"], fetch=_fetch(),
                      title_words=title_screen.meaningful(["Director of Programs"]), known_text=nothing_known,
                      ext_id_of=lambda row: row["job_id"])
    assert world.opened == [f"{BASE}/job/Oakfield/disallowed-1_R1", f"{BASE}/job/Oakfield/Role-2_R2"]
    assert world.robots_asked == []


async def test_a_board_page_is_visited_with_no_robots_txt_asked(monkeypatch, world):
    """Old: a board robots.txt disallowed raised `Refused`. New: it is visited; nothing asks robots.txt."""
    recipe = skills.parse_page({**RECIPE, "url": f"{BASE}/disallowed"})

    async def nothing_known(ids):
        return set()

    await person.read(recipe, ["Director of Programs"], fetch=_fetch(),
                      title_words=title_screen.meaningful(["Director of Programs"]), known_text=nothing_known,
                      ext_id_of=lambda row: row["job_id"])
    assert world.events and world.robots_asked == []


async def test_the_nights_end_ends_the_visit_before_the_next_search(monkeypatch, world):
    world.results = {"Programs One": [listed(1)], "Programs Two": [listed(2)]}
    recipe = skills.parse_page(RECIPE)
    fetch = _fetch()

    async def nothing_known(ids):
        fetch.deadline = time.monotonic() - 1  # the night's time runs out while the first search is read
        return set()

    visit = await person.read(recipe, ["Programs One", "Programs Two"], fetch=fetch,
                              title_words=title_screen.meaningful(["Programs"]), known_text=nothing_known,
                              ext_id_of=lambda row: row["job_id"])
    assert visit.searches == 1 and visit.opened == 0


# --- the mark -------------------------------------------------------------------------------------------------------


async def test_the_owner_marks_employers_through_the_action_door_and_unmarks_them(js, monkeypatch):
    from app.jobsearch.owner_actions.person_read import PersonReadArgs, mark_person_read
    from app.jobsearch.owner_actions.registry import REGISTRY, Ctx

    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Adapter()})
    assert REGISTRY["employer.person_read"].writes
    async with db.session_factory()() as session:
        e = await _marked(session, Adapter(), marked=False)
        ctx = Ctx(session, OWNER)
        dry = await mark_person_read(Ctx(session, OWNER, dry_run=True), PersonReadArgs(employers=["Marked Co"]))
        assert not person_read.is_marked(e) and dry.result["employers"] == ["Marked Co"]
        out = await mark_person_read(ctx, PersonReadArgs(employers=["Marked Co", "No Such Co"]))
        assert person_read.is_marked(e) and out.result["not_found"] == ["No Such Co"]
        assert out.result["read_by_feed_still"] == []
        await mark_person_read(ctx, PersonReadArgs(employers=[str(e.id)], on=False))
        assert not person_read.is_marked(e)


async def test_the_answer_says_when_a_board_has_no_way_to_be_read_so(js, monkeypatch):
    from app.jobsearch.owner_actions.person_read import PersonReadArgs, mark_person_read
    from app.jobsearch.owner_actions.registry import Ctx

    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Adapter(person_page=False)})
    async with db.session_factory()() as session:
        await _marked(session, Adapter(person_page=False), marked=False)
        out = await mark_person_read(Ctx(session, OWNER), PersonReadArgs(employers=["Marked Co"]))
    assert out.result["read_by_feed_still"] == ["Marked Co"]


def test_the_terms_are_one_phrase_for_each_target_group_as_the_owner_wrote_it():
    criteria = _roles(("Programs", ["Director of  Programs", "Program Lead"]), ("Operations", []),
                      ("programs", ["director of programs"]))
    assert person_read.terms_of(criteria) == ["Director of Programs", "Operations"]


class _Box:
    """A search box whose click times out, as in the live build; focus and typing work (PRD 28.5j)."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def count(self) -> int:
        return 1

    @property
    def first(self) -> "_Box":
        return self

    async def click(self, **_kw) -> None:
        raise TimeoutError("click timed out")

    async def scroll_into_view_if_needed(self, **_kw) -> None:
        self.calls.append("scroll")

    async def focus(self, **_kw) -> None:
        self.calls.append("focus")

    async def fill(self, value: str, **_kw) -> None:
        self.calls.append("fill")

    async def press_sequentially(self, text: str, delay: int = 0) -> None:
        self.calls.append(f"type:{text}")


class _BoxTab:
    def __init__(self, box: _Box) -> None:
        self.box = box

    def locator(self, _selector: str) -> _Box:
        return self.box


async def test_the_search_box_is_focused_and_typed_in_never_clicked():
    from app.jobsearch.browser import camoufox

    box = _Box()
    driver = camoufox.PageDriver.__new__(camoufox.PageDriver)
    assert await driver.type_text(_BoxTab(box), "input", "data analyst") is True
    assert box.calls == ["scroll", "focus", "fill", "type:data analyst"]


# ---- the row screen: a listed row with a clear foreign place is never opened (docs/PRD.md 30.3a neighbour) ----------

def _place_screen():
    from app.jobsearch.gating.place_screen import PlaceScreen
    from app.jobsearch.profile.schema import Profile

    gates = {"location": {"remote": {"on": True, "locations": ["United States"]},
                          "hybrid": {"on": True, "locations": ["Oakfield, OH"]},
                          "in_person": {"on": True, "locations": ["Oakfield, OH"]}}}
    return PlaceScreen.of(Profile.model_validate({"gates": gates}))


async def _read_places(world, rows, **kwargs):
    world.results = {"Director of Programs": rows}

    async def nothing_known(ids):
        return set()

    return await person.read(skills.parse_page(RECIPE), ["Director of Programs"], fetch=_fetch(),
                             title_words=title_screen.meaningful(["Director of Programs"]), known_text=nothing_known,
                             ext_id_of=lambda row: row["job_id"], **kwargs)


def _three_places():
    return [("Programs Lead 1", f"{BASE}/job/x/Role-1_R1", "Budapest, Hungary", "R1"),
            ("Programs Lead 2", f"{BASE}/job/x/Role-2_R2", "Oakfield, OH", "R2"),
            ("Programs Lead 3", f"{BASE}/job/x/Role-3_R3", "3 Locations", "R3")]


async def test_a_row_whose_place_is_clearly_abroad_is_listed_and_never_opened(world):
    visit = await _read_places(world, _three_places(), place_screen=_place_screen(),
                               place_of_row=lambda r: r["location"])
    assert world.opened == [f"{BASE}/job/x/Role-2_R2", f"{BASE}/job/x/Role-3_R3"] and visit.opened == 2
    assert [r["job_id"] for r in visit.rows] == ["R1", "R2", "R3"], "every row comes back, the stopped one unread"
    assert "text" not in visit.rows[0] and visit.outside == 1


async def test_with_no_place_gate_every_row_is_opened_as_before(world):
    visit = await _read_places(world, _three_places())
    assert visit.opened == 3 and visit.outside == 0


async def test_a_row_with_no_place_takes_the_place_its_link_names_for_the_screen(world):
    rows = [("Programs Lead 1", f"{BASE}/job/Budapest-HU/Role-1_R1", None, "R1"),
            ("Programs Lead 2", f"{BASE}/job/Oakfield-OH/Role-2_R2", None, "R2")]
    link = {"R1": "Budapest, Hungary", "R2": None}
    visit = await _read_places(world, rows, place_screen=_place_screen(),
                               place_of_row=lambda r: r["location"] or link[r["job_id"]])
    assert world.opened == [f"{BASE}/job/Oakfield-OH/Role-2_R2"] and visit.outside == 1


async def test_a_row_with_no_place_whose_link_names_one_abroad_is_unopened_stored_and_stopped_by_the_place_rule(
        js, monkeypatch, world):
    """R-BRD-03: the place a link's path names stands in for a row that shows none, from the click screen
    to the sift."""
    from app.jobsearch import ats
    from app.jobsearch.gating import sift
    from app.jobsearch.profile import store as profile_store
    from app.jobsearch.profile.gates import location_says
    from tests.support import PROFILE

    away, home = f"{BASE}/job/Budapest-HU/Role-1_R1", f"{BASE}/job/Oakfield-OH/Role-2_R2"
    places = {away: "Budapest, Hungary", home: "Oakfield, OH"}

    class Placing(Adapter):
        def link_place(self, url):
            return places.get(url)

    monkeypatch.setattr(ats, "place_of_link", lambda url: places.get(url))
    adapter = Placing()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    world.results = {"Director of Programs": [("Programs Lead 1", away, None, "R1"),
                                              ("Programs Lead 2", home, None, "R2")]}
    await _target("Director of Programs")
    gates = {"location": {"remote": {"on": True, "locations": ["United States"]},
                          "hybrid": {"on": True, "locations": ["Oakfield, OH"]},
                          "in_person": {"on": True, "locations": ["Oakfield, OH"]}}}
    async with db.session_factory()() as session:
        await profile_store.save(session, OWNER, "gates", {**PROFILE["gates"], **gates}, by="test")
        await _marked(session, adapter)
        await postings.refresh(session, OWNER, _fetch(), now=NIGHT)
        await session.commit()
    assert world.opened == [home], "the row whose link names a place abroad is never opened"
    async with db.session_factory()() as session:
        texts = await _texts(session)
        assert texts["R2"] == BODY.strip() and not texts["R1"], "stored all the same, with no text"
        profile = await profile_store.current(session, OWNER)
        result = await sift.sift(session, OWNER, profile, now=NIGHT)
        rows = {p.ext_id: p for p in (await session.scalars(select(JobPosting))).all()}
    assert rows["R1"].filtered_by == location_says(profile.gates.location), "stopped with the work-location reason"
    assert rows["R2"].filtered_by is None and result["stopped"] == {location_says(profile.gates.location): 1}


# ---- one `board.visit.search` line for each search typed (the engine log only) -------------------------------------

def _sink(monkeypatch) -> list[tuple[str, dict]]:
    from app.jobsearch.postings import board_log

    lines: list[tuple[str, dict]] = []
    monkeypatch.setattr(board_log, "write", lambda level, event, **fields: lines.append((event, fields)))
    return lines


async def _two_searches(world, monkeypatch):
    phrases = ["Director of Programs", "Programs Manager"]
    world.results = {phrases[0]: [listed(1), listed(2), listed(3, "Timekeeper - Temporary")],
                     phrases[1]: [listed(2), listed(4, "Programs Lead 4"),
                                  ("Programs Lead 5", f"{BASE}/job/x/Role-5_R5", "Budapest, Hungary", "R5")]}

    async def nothing_known(ids):
        return set()

    return await person.read(skills.parse_page(RECIPE), phrases, fetch=_fetch(),
                             title_words=title_screen.meaningful(phrases), known_text=nothing_known,
                             ext_id_of=lambda row: row["job_id"], employer8="abcd1234", group="g1",
                             place_screen=_place_screen(), place_of_row=lambda r: r["location"])


async def test_each_search_typed_writes_one_line_with_its_words_and_counts_in_order(world, monkeypatch):
    lines = _sink(monkeypatch)
    await _two_searches(world, monkeypatch)
    each = [f for event, f in lines if event == "board.visit.search"]
    assert [f["number"] for f in each] == ["1", "2"]
    assert [f["words"] for f in each] == ["Director of Programs", "Programs Manager"]
    first, second = each
    assert (first["seen"], first["new"], first["passing"], first["to_open"], first["opened"], first["outside"]) == (
        "3", "3", "2", "2", "2", "0")
    assert (second["seen"], second["new"], second["passing"], second["to_open"], second["opened"],
            second["outside"]) == ("3", "2", "1", "1", "1", "1")
    assert first["employer8"] == "abcd1234" and first["group"] == "g1" and first["host"] == "jobs.example.test"


async def test_a_search_that_lists_nothing_still_writes_its_line_with_seen_zero(world, monkeypatch):
    lines = _sink(monkeypatch)
    world.results = {}

    async def nothing_known(ids):
        return set()

    await person.read(skills.parse_page(RECIPE), ["Director of Programs"], fetch=_fetch(),
                      title_words=title_screen.meaningful(["Director of Programs"]), known_text=nothing_known,
                      ext_id_of=lambda row: row["job_id"])
    (one,) = [f for event, f in lines if event == "board.visit.search"]
    assert one["seen"] == "0" and one["opened"] == "0" and one["words"] == "Director of Programs"


async def test_the_final_visit_line_is_unchanged_by_the_search_lines(world, monkeypatch):
    lines = _sink(monkeypatch)
    visit = await _two_searches(world, monkeypatch)
    (final,) = [f for event, f in lines if event == "board.visit"]
    assert set(final) == {"employer8", "host", "group", "title_words", "searches", "listed", "opened", "outside",
                          "ended_by"}
    assert final["searches"] == "2" and final["listed"] == str(len(visit.rows)) and final["opened"] == "3"
    assert [event for event, _ in lines][-1] == "board.visit"


def _roles(*specs):
    from app.jobsearch.profile import schema as p
    return p.Criteria(target_roles=[p.TargetRole(id=f"r{i}", name=name, titles=titles)
                                    for i, (name, titles) in enumerate(specs)])


@pytest.mark.parametrize("specs", [
    [],
    [("Alpha", ["A1", "A2"])],
    [("Alpha", ["A1", "A2"]), ("Beta", []), ("", ["C1", "C2", "C3"])],
    [("R0", ["T0", "T1"]), ("R1", ["T0b"]), ("R2", ["t0", "X"]), ("R3", []), ("R4", ["Y"]), ("R5", ["Z1", "Z2"])],
    [("Alpha", []), ("", []), ("Beta", ["B1"])],
], ids=["no roles", "one role", "three roles", "six roles with repeats", "a role with neither"])
def test_the_one_word_builder_gives_the_first_round_of_the_full_list(specs):
    c = _roles(*specs)
    first = c.search_phrases(first_only=True)
    assert person_read.terms_of(c) == first
    assert set(first) <= set(c.search_phrases()), "every first-round phrase is also in the full list"
    assert len({x.lower() for x in first}) == len(first)


async def test_a_visit_whose_lent_turn_does_not_come_back_in_time_ends_with_its_rows_stored(monkeypatch, world):
    """2.54.4: `_Turn.give` took the one-tab lock back with no bound, so a visit that lent it to a long read waited
    with its tabs open for hours (found 2026-12-05). Old: it waited for as long as the other read took. New: past
    `TURN_RETAKE_SECONDS` the visit ends cleanly (`ended_by`), the rows listed so far are kept, nothing is refused."""
    import asyncio

    monkeypatch.setattr(page_run, "_one_tab", asyncio.Lock())
    monkeypatch.setattr(page_run, "TURN_RETAKE_SECONDS", 0.05)
    world.results = {"Director of Programs": [listed(1), listed(2), listed(3)]}
    rivals: list[asyncio.Task] = []

    async def rival():  # a long read of another site: takes the turn the visit lends and keeps it
        async with page_run._one_tab:
            await asyncio.sleep(0.4)

    real_click = FakeDriver.click_row

    async def click(self, page, links, href):
        if not rivals:
            rivals.append(asyncio.get_running_loop().create_task(rival()))
        return await real_click(self, page, links, href)

    monkeypatch.setattr(FakeDriver, "click_row", click)

    async def nothing_known(ids):
        return set()

    visit = await person.read(skills.parse_page(RECIPE), ["Director of Programs"], fetch=_fetch(),
                              title_words=title_screen.meaningful(["Director of Programs"]), known_text=nothing_known,
                              ext_id_of=lambda row: row["job_id"], count="#count")
    assert visit.off == "the browser's turn did not come back in time"
    assert visit.opened == 1 and len(visit.rows) == 3, "the rows listed stay kept; the unopened ones have no text"
    await rivals[0]
    assert not page_run._one_tab.locked(), "the visit released nothing that was not its own"


async def test_a_turn_that_does_not_come_back_is_lapsed_and_never_released_by_its_run():
    import asyncio

    lock = asyncio.Lock()
    page_run._one_tab, saved = lock, page_run._one_tab
    try:
        async with page_run._turn_at_the_browser(SimpleNamespace(deadline=None)) as turn:
            async def rival():
                async with lock:
                    await asyncio.sleep(0.2)

            other = asyncio.get_running_loop().create_task(rival())
            assert await turn.give(0.02) is False and turn.lapsed and not turn.held
        await other
        assert not lock.locked()
    finally:
        page_run._one_tab = saved
