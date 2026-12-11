"""A board visit cannot hold the page browser's hourly restart (found 2026-12-05: a one-visit read held six tabs and its
job system's lease for 7,466 s, so the restart due at 02:00 came at 03:29). Every wait inside a visit is bounded: a
step that does not finish in its time ends the visit, which closes its tabs and gives back its turn (PRD 28.20). A
fake driver stands in for the browser and a step that never answers stands in for the wedged one."""

import asyncio
import contextlib

from app.jobsearch.browser import camoufox
from app.jobsearch.browser.recipes import page_run as page_recipe
from app.jobsearch.browser.recipes import visit as board_visit
from tests.jobsearch.test_one_visit import BODY, World, rows_of, texts

HOST_OF = "https://"


def _fast(monkeypatch) -> None:
    monkeypatch.setattr(board_visit, "READ_STEP_SECONDS", 0.05)
    monkeypatch.setattr(board_visit, "OPEN_STEP_SECONDS", 0.05)
    monkeypatch.setattr(board_visit, "CLOSE_STEP_SECONDS", 0.05)
    monkeypatch.setattr(board_visit, "STEP_GRACE_SECONDS", 0.0)


async def _ends(coro):
    return await asyncio.wait_for(coro, 30)


async def test_a_tab_read_that_never_answers_ends_the_visit_closes_its_tabs_and_gives_back_the_turn(monkeypatch):
    _fast(monkeypatch)
    world = World(monkeypatch, rows_of(4))
    real_arrive = world.driver.arrive
    seen: list[str] = []

    async def arrive(tab):
        seen.append(tab.url)
        if len(seen) == 2:
            await asyncio.Event().wait()  # a wedged tab: no answer, ever
        return await real_arrive(tab)

    world.driver.arrive = arrive
    got = await _ends(world.run())
    assert sum(1 for v in texts(got).values() if v) == 1, "the tab read before the wedged one keeps its text"
    assert world.driver.open_now == 0, "every tab is closed"
    assert not page_recipe._one_tab.locked(), "the browser's turn is given back"
    assert "did not finish" in (world.last_visit.off or "")


async def test_a_tab_whose_load_never_answers_is_given_up_and_the_visit_ends(monkeypatch):
    _fast(monkeypatch)
    world = World(monkeypatch, rows_of(4))

    async def loaded(tab):
        await asyncio.Event().wait()

    world.driver.loaded = loaded
    await _ends(world.run())
    assert world.driver.open_now == 0
    assert not page_recipe._one_tab.locked()
    assert "did not finish" in (world.last_visit.off or "")


async def test_a_tab_that_will_not_close_does_not_hold_the_visit(monkeypatch):
    _fast(monkeypatch)
    world = World(monkeypatch, rows_of(2))
    real = world.driver.background

    @contextlib.asynccontextmanager
    async def background(opener, links, href):
        async with real(opener, links, href) as page:
            try:
                yield page
            finally:
                await asyncio.Event().wait()  # the close never comes back

    world.driver.background = background
    await _ends(world.run())
    assert not page_recipe._one_tab.locked()


async def test_a_visit_whose_run_time_is_out_bounds_a_step_by_what_is_left(monkeypatch):
    monkeypatch.setattr(board_visit, "STEP_GRACE_SECONDS", 0.0)
    world = World(monkeypatch, rows_of(2))
    run = board_visit.VisitRun(guard=None, statuses=(), turn=lambda: asyncio.sleep(0), expired=lambda: False,
                               left=lambda: 0.05)
    visit = world.visit()

    async def never():
        await asyncio.Event().wait()

    assert await _ends(visit._boxed(never(), 1000.0, run, "a test step")) is False
    assert "did not finish" in (visit.off or "")
    assert BODY and camoufox  # the names the module shares with its neighbours


# --- the long drain's debug line ---


class _Driver:
    crashed = False
    profile = None
    last_memory = None

    def __init__(self) -> None:
        self._busy = set()
        self._tags = {}


async def _drained(monkeypatch, debug: bool):
    from app.jobsearch.work import resources

    monkeypatch.setattr(resources, "_debug", lambda: debug)
    shared = camoufox.SharedBrowser(make=_Driver, idle=3600)
    shared.driver, shared.users, shared._up_since = _Driver(), 1, 0.0
    shared._over = True  # over its memory: an age alone no longer drains (2.57.3)
    page = object()
    shared.driver._busy.add(page)
    shared.driver._tags[page] = ["board_visit", None, "jobs.example.test"]
    return shared


async def test_a_drain_over_ten_minutes_names_the_open_tabs_by_caller_and_host_in_debug_mode(monkeypatch, caplog):
    shared = await _drained(monkeypatch, True)
    loop_now = asyncio.get_running_loop().time()
    shared._drain_began = loop_now - camoufox.LONG_DRAIN_SECONDS - 1
    with caplog.at_level("INFO"):
        shared.sample()
    lines = [r.getMessage() for r in caplog.records if "browser.drain_long" in r.getMessage()]
    assert len(lines) == 1 and "board_visit@jobs.example.test" in lines[0] and "http" not in lines[0]


async def test_a_short_drain_or_a_drain_with_debug_off_says_nothing_more(monkeypatch, caplog):
    shared = await _drained(monkeypatch, False)
    shared._drain_began = asyncio.get_running_loop().time() - camoufox.LONG_DRAIN_SECONDS - 1
    with caplog.at_level("INFO"):
        shared.sample()
    shared2 = await _drained(monkeypatch, True)
    shared2._drain_began = asyncio.get_running_loop().time() - 5
    with caplog.at_level("INFO"):
        shared2.sample()
    assert not [r for r in caplog.records if "browser.drain_long" in r.getMessage()]
