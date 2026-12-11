"""The code worker reads a host the owner chose Camoufox for in a tab of the one shared page browser (the owner,
2026-11-20: one browser with a tab per site): one browser started on first use and closed after an idle spell, a tab of
its own for each caller and one at a time for a host, the page read as the browser path reads it, and a refusal
recorded the same way. A fake driver: no browser, no network. Every site is made up."""

import asyncio
from types import SimpleNamespace

import pytest

from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as bc
from app.jobsearch.browser import pace as bp
from app.sites import registry
from tests.jobsearch.test_browser_code import static_page

HOST = "careers.chosen.test"
LINK = f"https://{HOST}/jobs/1"
OTHER = "https://jobs.otherchosen.test/roles/2"


class FakeDriver:
    """Stands in for `PageDriver`: counts starts and stops, hands out tabs, answers a page per address."""

    made: list["FakeDriver"] = []
    pages: dict[str, dict] = {}
    gate: asyncio.Event | None = None

    def __init__(self):
        self.started = self.stopped = 0
        self.open_tabs = 0
        self.most_tabs = 0
        self.visited: list[str] = []
        self.scrolls = 0
        self.crashed = False  # as PageDriver: no tab of it has crashed
        FakeDriver.made.append(self)

    async def start(self):
        self.started += 1

    async def stop(self):
        self.stopped += 1

    async def sweep(self):
        return 0  # as PageDriver: no stray tab to close

    def tab(self):
        driver = self

        class Tab:
            async def __aenter__(self):
                driver.open_tabs += 1
                driver.most_tabs = max(driver.most_tabs, driver.open_tabs)
                return SimpleNamespace(address="")

            async def __aexit__(self, *exc):
                driver.open_tabs -= 1

        return Tab()

    async def navigate(self, tab, url, *, bodies=False):
        tab.address = url
        self.visited.append(url)
        if self.gate is not None:
            await self.gate.wait()
        page = FakeDriver.pages.get(url, {})
        return cf.Navigated(page.get("status", 200), page.get("url", url), [], page.get("check"), False)

    async def scroll(self, tab, fraction, rng=None):
        self.scrolls += 1
        return self.scrolls >= 2

    async def evaluate(self, tab, expression):
        return FakeDriver.pages.get(tab.address, {}).get("html", static_page())


@pytest.fixture(autouse=True)
def fake_browser(monkeypatch):
    FakeDriver.made, FakeDriver.pages, FakeDriver.gate = [], {}, None
    shared = cf.SharedBrowser(make=FakeDriver, idle=0.05)
    monkeypatch.setattr(cf, "_shared", shared)

    async def instant(seconds):
        return None

    monkeypatch.setattr(bc, "sleep", instant)
    yield shared


def _job():
    return bc.Job("i", "read", LINK, HOST, "Programs Director 1", False)


async def _turn():
    return None


async def test_a_host_is_read_in_a_tab_of_the_page_browser(monkeypatch):
    got = await bc.read_by_code(_job(), frozenset(), _turn)
    assert got is not None and got["result"] == bp.TEXT and "Five years of programs experience" in got["text"]
    driver = FakeDriver.made[0]
    assert driver.visited == [LINK] and driver.scrolls == 2, "scrolled at the natural pace until the bottom"


async def test_the_page_comes_back_as_browsers_does_with_the_final_address_and_status():
    FakeDriver.pages[LINK] = {"status": 404, "url": f"https://{HOST}/gone"}
    page = await bc.open_page(LINK)
    assert (page.url, page.status) == (f"https://{HOST}/gone", 404)
    got = await bc.read_by_code(_job(), frozenset(), _turn)
    assert got is not None and got["result"] == bp.GONE


async def test_two_hosts_at_once_use_two_tabs_of_one_browser(fake_browser):
    gate = asyncio.Event()
    FakeDriver.gate = gate
    first = asyncio.create_task(bc.open_page(LINK))
    await asyncio.sleep(0)
    second = asyncio.create_task(bc.open_page(OTHER))
    for _ in range(20):
        await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(first, second)
    assert len(FakeDriver.made) == 1 and FakeDriver.made[0].started == 1
    assert FakeDriver.made[0].most_tabs == 2


async def test_a_host_has_one_tab_at_a_time():
    gate = asyncio.Event()
    FakeDriver.gate = gate
    first = asyncio.create_task(bc.open_page(LINK))
    await asyncio.sleep(0)
    second = asyncio.create_task(bc.open_page(LINK))
    for _ in range(20):
        await asyncio.sleep(0)
    assert FakeDriver.made[0].open_tabs == 1, "the second waits for the host's tab"
    gate.set()
    await asyncio.gather(first, second)
    assert FakeDriver.made[0].most_tabs == 1


async def test_the_browser_stays_open_while_work_comes_and_closes_after_an_idle_spell(fake_browser):
    await bc.open_page(LINK)
    await bc.open_page(LINK)
    assert len(FakeDriver.made) == 1 and FakeDriver.made[0].stopped == 0
    await asyncio.sleep(0.2)
    assert FakeDriver.made[0].stopped == 1 and fake_browser.driver is None
    await bc.open_page(LINK)
    assert len(FakeDriver.made) == 2, "the next read starts it again"


async def test_a_bot_check_that_stays_is_a_refusal_recorded_as_on_browser():
    FakeDriver.pages[LINK] = {"check": cf.STAYS}
    page = await bc.open_page(LINK)
    assert page.status == 403
    got = await bc.read_by_code(_job(), frozenset(), _turn)
    assert got is not None and got["result"] == bp.BLOCKED and "refused" in got["note"]
    assert FakeDriver.made[0].scrolls == 0, "a refused page is not scrolled"


async def test_a_host_a_runbook_keeps_for_its_own_browser_is_not_read_here(monkeypatch):
    monkeypatch.setattr(registry.Registry, "own_browser", lambda self, address: True)
    with pytest.raises(bc.BrowserUnavailable):
        await bc.open_page(LINK)
    assert not FakeDriver.made
