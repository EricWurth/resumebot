"""The night's resources by function (2.48.0, the owner, 2026-12-01: "we need a layer deeper ... have specific
breakdowns for each major action"): the one function tag, the bandwidth ledger, the page browser's answers, the write
turn's function, and the mail's bytes. Fakes only: mock transports, fake tabs, injected clocks, no network."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import text

from app import db
from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as bc
from app.jobsearch.fetch import polite, refusal_log, traffic
from app.jobsearch.pool import cost_report
from app.jobsearch.work import functions, resources


@pytest.fixture(autouse=True)
def fresh():
    resources.reset()
    traffic.meter.reset()
    yield
    resources.uninstall()
    resources.reset()
    traffic.meter.reset()


def seen(function: str, metric: str) -> float:
    return resources._c.get((function, metric), 0.0)


async def _fetcher(host: str = "boards.example.test") -> polite.Fetcher:
    """A fetcher on a mock transport that has read the host's robots.txt already, with the ledger begun again, so the
    requests a test makes are the only ones counted."""
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text="x" * 500)

    fetch = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)
    await fetch.get(f"https://{host}/warm")
    resources.reset()
    return fetch


# --- the one tag ----------------------------------------------------------------------------------------------------


async def test_a_description_read_inside_a_board_read_run_is_metered_under_reading_role_pages():
    fetch = await _fetcher()
    with functions.doing(functions.READING_SITES):
        await fetch.get("https://boards.example.test/feed")
        with polite.posting_page():
            await fetch.get("https://boards.example.test/posting/1")
    assert seen(functions.READING_SITES, "reqs") == 1
    assert seen(functions.READING_ROLE_PAGES, "reqs") == 1
    assert seen(functions.READING_SITES, "down") > 0


async def test_a_request_kind_decides_the_function_unless_an_explicit_tag_is_inside():
    fetch = await _fetcher()
    with functions.doing(functions.ANALYSING):  # the run default: the lowest layer
        with refusal_log.reading(refusal_log.FEED):
            await fetch.get("https://boards.example.test/a")
        with refusal_log.reading(refusal_log.DESCRIPTION):
            await fetch.get("https://boards.example.test/b")
        await fetch.get("https://boards.example.test/c")  # no kind: the run's own function
    assert seen(functions.READING_SITES, "reqs") == 1
    assert seen(functions.READING_ROLE_PAGES, "reqs") == 1
    assert seen(functions.ANALYSING, "reqs") == 1


async def test_a_feed_read_by_a_learn_check_is_metered_under_learning_sites_not_reading_sites():
    fetch = await _fetcher()

    @functions.tagged(functions.LEARNING_SITES, explicit=True)
    async def check() -> None:
        with refusal_log.reading(refusal_log.FEED):
            await fetch.get("https://boards.example.test/feed")

    with functions.doing(functions.READING_SITES):
        await check()
    assert seen(functions.LEARNING_SITES, "reqs") == 1
    assert seen(functions.READING_SITES, "reqs") == 0


def test_the_learn_checks_and_the_research_board_find_carry_their_explicit_tag():
    from app.jobsearch.owner_actions import site_try
    from app.jobsearch.research import employer
    from app.sites import site_check, tools

    for fn in (site_try.try_read, site_check._read_site, tools.skill_try):
        assert fn.__function_tag__ == functions.LEARNING_SITES, fn.__name__
    assert employer.find_board.__function_tag__ == functions.RESEARCHING
    from app.jobsearch.missions import catch_up

    assert catch_up.action_boards.__function_tag__ == functions.RESEARCHING


async def test_the_catch_ups_job_system_lookup_runs_as_researching_in_the_schedule_loops_untagged_task(monkeypatch):
    from app.jobsearch.missions import catch_up

    got: list[str] = []

    async def entry(session, data):
        got.append(functions.current())
        raise RuntimeError("stop here")

    monkeypatch.setattr(catch_up, "_entry", entry)
    with pytest.raises(RuntimeError):
        await catch_up.action_boards(None, None, {})
    assert got == [functions.RESEARCHING]


async def test_the_research_board_finds_requests_land_under_researching():
    fetch = await _fetcher()

    @functions.tagged(functions.RESEARCHING, explicit=True)
    async def find_board() -> None:
        with refusal_log.reading(refusal_log.FEED):
            await fetch.get("https://boards.example.test/careers")

    with functions.doing(functions.READING_SITES):
        await find_board()
    assert seen(functions.RESEARCHING, "reqs") == 1 and seen(functions.READING_SITES, "reqs") == 0


async def test_a_request_with_no_tag_lands_under_other_and_is_counted_never_dropped():
    fetch = await _fetcher()
    await fetch.get("https://boards.example.test/x")
    assert seen(functions.OTHER, "reqs") == 1 and seen(functions.OTHER, "down") > 0


async def test_two_child_tasks_each_set_their_own_frame_and_neither_changes_the_parents():
    inside: dict[str, str] = {}

    async def child(name: str) -> None:
        with functions.doing(name):
            await asyncio.sleep(0)
            inside[name] = functions.current()

    with functions.doing(functions.ANALYSING):
        before = functions.FRAME.get()
        await asyncio.gather(child(functions.PARSING), child(functions.MAIL))
        assert functions.FRAME.get() is before and functions.current() == functions.ANALYSING
    assert inside == {functions.PARSING: functions.PARSING, functions.MAIL: functions.MAIL}


async def test_a_thread_started_with_the_carrying_helper_keeps_the_tasks_function():
    with functions.doing(functions.PARSING):
        got = await asyncio.get_running_loop().run_in_executor(None, functions.carrying(functions.current))
    assert got == functions.PARSING


def test_the_door_tool_and_queue_topic_and_mission_defaults_name_their_functions():
    assert functions.of_tool("jobs.analysis_next") == functions.ANALYSING
    assert functions.of_tool("jobs.packet_submit") == functions.PACKETS
    assert functions.of_tool("something.else") == functions.OTHER
    assert functions.of_topic("posting.sift") == functions.SCREENING_TITLES
    assert functions.of_topic("tick.minute") == functions.OTHER
    assert functions.of_mission("scout_boards") == functions.FINDING_BOARDS
    assert functions.of_item("read") == functions.READING_ROLE_PAGES and functions.of_item("map") == (
        functions.LEARNING_SITES)


# --- the bandwidth ledger -------------------------------------------------------------------------------------------


async def test_a_plain_read_counts_requests_bodies_status_and_host_by_function():
    fetch = await _fetcher()
    with functions.doing(functions.READING_SITES):
        with refusal_log.reading(refusal_log.FEED):
            await fetch.get("https://boards.example.test/feed?q=secret&token=abc")
    assert seen(functions.READING_SITES, "reqs") == 1
    assert seen(functions.READING_SITES, "k:feed") == 1 and seen(functions.READING_SITES, "st:2xx") == 1
    assert seen(functions.READING_SITES, "h:boards.example.test:r") == 1
    assert not any("secret" in key[1] or "token" in key[1] for key in resources._c), "a query never reaches a key"


async def test_dead_bytes_split_into_failed_and_no_news_and_an_item_says_what_it_cost():
    with functions.doing(functions.READING_SITES, item="abc12345") as acc:
        assert acc is not None
        acc.add(bytes_down=4000, loads=2, reqs=3)
        closed = acc.close("blocked")
        assert closed == {"kb": 4, "loads": 2, "reqs": 3, "outcome": "blocked"}
        assert acc.close("ok")["outcome"] == "blocked", "closing twice keeps the first outcome"
    with functions.doing(functions.READING_SITES, item="def45678") as quiet:
        assert quiet is not None
        quiet.add(bytes_down=1000)
        quiet.close(functions.NO_NEWS)
    assert seen(functions.READING_SITES, "dead_failed") == 4000
    assert seen(functions.READING_SITES, "no_news") == 1000, "nothing new is required work, kept apart from waste"


def test_the_item_line_of_a_browser_item_carries_what_it_cost():
    with functions.doing(functions.READING_ROLE_PAGES, item="1"):
        acc = functions.accumulator()
        assert acc is not None
        acc.add(bytes_down=2500, loads=1, reqs=4)
        said = bc._closed(bc.HANDED_BACK, None)
    assert said == {"kb": 2, "loads": 1, "reqs": 4, "dead": "failed"}
    assert bc._closed(bc.SETTLED, "ok") == {}, "an item that was never begun costs nothing to say"


# --- the page browser -----------------------------------------------------------------------------------------------


class _Req:
    resource_type = "script"

    async def sizes(self):
        return {"responseBodySize": 900, "responseHeadersSize": 100, "requestBodySize": 40, "requestHeadersSize": 60}


class _Resp:
    request = _Req()
    url = "https://cdn.tracker.test/app.js"
    headers: dict = {}


class _Page:
    url = "https://jobs.example.test/list"

    def __init__(self, status: int = 200):
        self.status = status

    def on(self, *_a, **_k):
        pass

    async def goto(self, address, **_options):
        return SimpleNamespace(status=self.status)


async def test_a_page_answer_that_arrives_after_the_hold_ended_is_credited_to_the_held_function_and_counted_late(
        tmp_path):
    driver = cf.PageDriver(tmp_path / cf.PROFILE_FOLDER)
    page = _Page()
    with functions.doing(functions.READING_ROLE_PAGES):
        async with driver._hold(page):
            pass  # the hold ends: its responses are no longer kept
    assert driver._tags[page][0] == functions.READING_ROLE_PAGES
    with functions.doing(functions.ANALYSING):  # whoever is running when the browser's callback fires
        driver._keep(page, _Resp())
        await asyncio.gather(*driver._reports)
    assert seen(functions.READING_ROLE_PAGES, "late") == 1
    assert seen(functions.READING_ROLE_PAGES, "pdown") == 1000 and seen(functions.READING_ROLE_PAGES, "pup") == 100
    assert seen(functions.READING_ROLE_PAGES, "rt:script") == 1000
    assert seen(functions.ANALYSING, "resp") == 0


async def test_a_page_answer_is_first_party_or_other_site_and_an_unsized_one_is_counted(tmp_path):
    driver = cf.PageDriver(tmp_path / cf.PROFILE_FOLDER)

    class Unsized(_Resp):
        request = SimpleNamespace(resource_type="image", sizes=None)
        url = "https://jobs.example.test/logo.png"

    page = _Page()
    driver._tags[page] = [functions.READING_SITES, None, "jobs.example.test"]
    driver._seen[page] = []
    driver._keep(page, _Resp())
    driver._keep(page, Unsized())
    await asyncio.gather(*driver._reports)
    assert seen(functions.READING_SITES, "other_down") == 1000 and seen(functions.READING_SITES, "unsized") == 1
    assert seen(functions.READING_SITES, "late") == 0


async def test_an_about_blank_navigation_is_not_a_page_load_but_a_blank(tmp_path, monkeypatch):
    driver = cf.PageDriver(tmp_path / cf.PROFILE_FOLDER)

    async def look(tab, status, bodies=False, headers=None):
        return cf.Navigated(status, "about:blank")

    monkeypatch.setattr(driver, "_look", look)
    with functions.doing(functions.READING_SITES):
        await driver.navigate(_Page(), "about:blank")
        await driver.navigate(_Page(), "https://jobs.example.test/a")
    assert seen(functions.READING_SITES, "blank") == 1
    assert seen(functions.READING_SITES, "loads") == 1
    assert traffic.figures()["page_loads"] == 1


# --- the write turn -------------------------------------------------------------------------------------------------


async def test_a_write_turn_records_the_function_at_take_time_even_when_released_elsewhere(js):
    resources.install("engine")
    async with db.session_factory()() as session:
        with functions.doing(functions.PARSING):
            await session.execute(text("select 1"))  # the turn is taken here
        with functions.doing(functions.MAIL):
            await session.commit()  # and let go here
    assert seen(functions.PARSING, "t_n") == 1 and seen(functions.MAIL, "t_n") == 0
    assert seen(functions.PARSING, "t_held") > 0
    assert seen(functions.PARSING, "t_stmt") > 0
    held, stmt = seen(functions.PARSING, "t_held"), seen(functions.PARSING, "t_stmt")
    assert held - stmt >= 0, "the idle hold is the held time less the statements'"


async def test_a_reader_transaction_is_counted_as_a_read_hold_and_takes_no_turn(js):
    resources.install("engine")
    async with db.read_session_factory()() as reader:
        with functions.doing(functions.SCREENING_TITLES):
            await reader.execute(text("select 1"))
            await reader.commit()
    assert seen(functions.SCREENING_TITLES, "rt_n") == 1
    assert seen(functions.SCREENING_TITLES, "t_n") == 0


# --- the cost: browser readers split by what they handed back ---------------------------------------------------------


def test_browser_reader_cost_splits_across_functions_by_the_kind_of_item_each_session_handed_back():
    session = {"id": "s1", "kind": "browser_reader", "usd": 1.0, "tokens": {"input": 1000, "output": 500},
               "seconds": 60.0, "door_s": 10.0, "page_s": 20.0, "webfetch": 4}
    split = {"s1": {"read": 3, "source": 1}}
    shares = cost_report.session_function_shares(session, split)
    assert shares == {functions.READING_ROLE_PAGES: 0.75, functions.READING_SITES: 0.25}
    got = cost_report.claude_by_function([session], split)
    assert got[functions.READING_ROLE_PAGES]["usd"] == pytest.approx(0.75)
    assert got[functions.READING_SITES]["usd"] == pytest.approx(0.25)
    assert got[functions.READING_SITES]["up"] == pytest.approx(1000 * 4 * 0.25)
    assert got[functions.READING_ROLE_PAGES]["down"] == pytest.approx(500 * 4 * 0.75)
    assert got[functions.READING_SITES]["webfetch"] == pytest.approx(1.0)
    assert cost_report.session_function_shares({**session, "id": "s2"}, split) == {functions.READING_SITES: 1.0}


# --- the mail ----------------------------------------------------------------------------------------------------


def test_the_mail_connection_counts_the_bytes_it_sends_and_reads_under_mail():
    from app.mailmine import imap

    class Fake:
        def send(self, data):
            return None

        def read(self, size):
            return b"x" * size

        def readline(self):
            return b"* OK\r\n"

    class Guarded(imap._Guard, Fake):
        pass

    conn = Guarded()
    conn.send(b"A1 NOOP\r\n")
    conn.read(100)
    conn.readline()
    assert seen(functions.MAIL, "imap_up") == 9 and seen(functions.MAIL, "imap_down") == 106


def test_a_queue_topic_with_no_tag_of_its_own_is_queue_work_and_the_clock_ticks_stay_other():
    assert functions.of_topic("deck.dirty") == functions.QUEUE_WORK
    assert functions.of_topic("ready.analysis") == functions.QUEUE_WORK
    assert functions.of_topic("posting.sift") == functions.SCREENING_TITLES  # a tagged topic keeps its tag
    assert functions.of_topic("tick.hour") == functions.OTHER


def test_a_coaching_tool_is_coaching_and_no_longer_a_packet():
    assert functions.of_tool("jobs.coach_next") == functions.COACHING
    assert functions.of_tool("jobs.packet_next") == functions.PACKETS


def test_careers_looks_and_job_system_probes_carry_their_own_explicit_tag():
    from app.jobsearch.employers import resolve

    assert resolve._page_of.__function_tag__ == functions.CAREERS_LOOKS
    assert resolve.find_by_search.__function_tag__ == functions.PROBING
    assert resolve.complete_boards.__function_tag__ == functions.PROBING


async def test_a_careers_look_request_is_counted_under_careers_looks_not_other():
    fetch = await _fetcher()

    @functions.tagged(functions.CAREERS_LOOKS, explicit=True)
    async def page() -> None:
        await fetch.get("https://boards.example.test/careers")

    await page()
    assert seen(functions.CAREERS_LOOKS, "reqs") == 1 and seen(functions.OTHER, "reqs") == 0


async def test_a_plain_careers_read_made_by_the_research_board_step_is_counted_under_researching(js, monkeypatch):
    """R-RES-02: the research board step's plain read of a careers page (no job system yet, no page-browser hour) is
    metered under researching, never under other or reading sites."""
    from app.jobsearch.employers import core as employers
    from app.jobsearch.employers import resolve
    from app.jobsearch.research import employer as research_employer
    from tests.support import OWNER

    host = "careers.acme-works.test"
    fetch = await _fetcher(host)
    monkeypatch.setattr(polite, "make", lambda: fetch)

    async def noop(*a, **k):
        return {}

    async def closed(*a, **k):
        return False

    for name in ("from_links", "complete_boards", "find_by_search"):
        monkeypatch.setattr(resolve, name, noop)
    monkeypatch.setattr(research_employer, "page_browser_hours_open", closed)
    async with db.session_factory()() as session:
        employer = await employers.find_or_make(session, OWNER, "Acme Works")
        employer.careers_url = f"https://{host}/"
        await research_employer.find_board(session, OWNER, employer)
    assert seen(functions.RESEARCHING, "reqs") == 1
    assert seen(functions.OTHER, "reqs") == 0 and seen(functions.READING_SITES, "reqs") == 0
