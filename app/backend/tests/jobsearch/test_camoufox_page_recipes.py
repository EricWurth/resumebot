"""A page recipe of a host the owner chose Camoufox for is replayed in Camoufox (2026-11-20): the same steps, the same
listing as in the page browser, a refusal and a bot check a stop, a cookie banner accepted. A fake page and a fake
driver stand in for Camoufox; no test starts a browser or reaches the network. The page's scripts are answered by
the `FakeBrowser` of the browser tests."""

import asyncio
import contextlib
import json
from types import SimpleNamespace

import pytest

from app.jobsearch.browser import camoufox
from app.jobsearch.browser.recipes import page_run as page_recipe
from app.sites import skills
from tests.jobsearch.test_page_recipes import HOST, START, FakeBrowser, _recipe, quick, row, scripted  # noqa: F401

RESULTS = {"program manager": [[row(1), row(2)], [row(3)]]}


class FakeMouse:
    def __init__(self) -> None:
        self.turns: list[tuple[float, float]] = []

    async def wheel(self, dx: float, dy: float) -> None:
        self.turns.append((dx, dy))


class FakePage:
    """A Camoufox page whose scripts the scripted `FakeBrowser` answers."""

    def __init__(self, browser_: FakeBrowser) -> None:
        self.scripted, self.mouse = browser_, FakeMouse()
        self.listeners: list = []
        self.url = ""

    def on(self, name: str, fn) -> None:
        assert name == "response"
        self.listeners.append(fn)

    def remove_listener(self, name: str, fn) -> None:
        self.listeners.remove(fn)

    async def evaluate(self, expression: str):
        if expression.startswith("JSON.stringify({w: window.innerWidth"):  # the dwell's look at the window
            return json.dumps({"w": 1000, "h": 800, "bottom": False})
        got = await self.scripted.call("Runtime.evaluate", {"expression": expression})
        return got["result"]["value"]

    def answer(self, status: int, url: str, kind: str = "document") -> None:
        response = SimpleNamespace(status=status, url=url, request=SimpleNamespace(resource_type=kind))
        for fn in list(self.listeners):
            fn(response)


class FakeDriver:
    """`camoufox.PageDriver`'s public methods, over a `FakePage`."""

    def __init__(self, browser_: FakeBrowser, *, check: str | None = None, consent: bool = False) -> None:
        self.page, self.check, self.consent = FakePage(browser_), check, consent
        self.started = self.stopped = False
        self.navigated: list[str] = []

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    @contextlib.asynccontextmanager
    async def tab(self):
        yield self.page

    async def navigate(self, tab: FakePage, url: str, *, bodies: bool = False) -> camoufox.Navigated:
        self.navigated.append(url)
        await tab.scripted.call("Page.navigate", {"url": url})
        tab.url = url
        tab.answer(tab.scripted.status, url)
        return camoufox.Navigated(tab.scripted.status, url, [], self.check, self.consent)


def driven(monkeypatch, fake: FakeBrowser, **kw) -> FakeDriver:
    fake.events = []
    driver = FakeDriver(fake, **kw)
    shared = camoufox.SharedBrowser(make=lambda: driver, idle=3600)
    monkeypatch.setattr(camoufox, "_shared", shared)
    return driver


async def test_a_recipe_replays_on_camoufox_and_lists_what_it_lists_on_browser(monkeypatch):
    on_browser = FakeBrowser(RESULTS)
    original = page_recipe._camoufox_tab
    scripted(monkeypatch, on_browser)
    want = await page_recipe.run(skills.parse_recipe(_recipe()), ["program manager"])
    monkeypatch.setattr(page_recipe, "_camoufox_tab", original)

    fake = FakeBrowser(RESULTS)
    driver = driven(monkeypatch, fake)
    got = await page_recipe.run(skills.parse_recipe(_recipe()), ["program manager"])

    assert [(p["title"], p["url"], p["location"]) for p in got.postings] == [
        (p["title"], p["url"], p["location"]) for p in want.postings] and len(got.postings) == 3
    assert fake.typed == on_browser.typed == ["program manager"]
    assert fake.clicked == on_browser.clicked, "the same search and next-page clicks"
    assert driver.navigated == [START] and driver.started
    await camoufox.shared().close()
    assert driver.stopped, "the shared browser closes when idle, not when a read is done"
    assert not driver.page.listeners, "the tab's listener is taken off when it is done"


async def test_a_posting_is_read_on_camoufox_scrolled_down_with_the_wheel(monkeypatch):
    fake = FakeBrowser({}, body="Five years of programs experience. " * 20)
    driver = driven(monkeypatch, fake)

    got = await page_recipe.read_posting(skills.parse_recipe(_recipe()), f"https://{HOST}/job/1")
    assert got is not None and got["text"].startswith("Five years") and got["raw"] == b"<html>raw</html>"
    assert driver.navigated == [f"https://{HOST}/job/1"]
    assert driver.page.mouse.turns, "read as a person reads: the wheel turned, nothing clicked"


@pytest.mark.parametrize("status", [401, 403, 429])
async def test_a_refusal_on_camoufox_is_a_stop_that_cools_the_site(monkeypatch, status):
    driven(monkeypatch, FakeBrowser(RESULTS, status=status))
    with pytest.raises(skills.SkillError) as stop:
        await page_recipe.run(skills.parse_recipe(_recipe()), ["program manager"])
    assert stop.value.status == status


async def test_a_bot_check_that_stays_on_camoufox_is_a_stop(monkeypatch):
    driven(monkeypatch, FakeBrowser(RESULTS), check=camoufox.STAYS)
    with pytest.raises(skills.SkillError) as stop:
        await page_recipe.run(skills.parse_recipe(_recipe()), ["program manager"])
    assert stop.value.status == 202


async def test_a_bot_check_that_cleared_by_itself_on_camoufox_is_no_stop(monkeypatch):
    driven(monkeypatch, FakeBrowser(RESULTS), check=camoufox.CLEARED)
    got = await page_recipe.run(skills.parse_recipe(_recipe()), ["program manager"])
    assert len(got.postings) == 3


async def test_camoufox_accepts_a_cookie_banner_while_loading_and_the_recipe_clicks_none_again(monkeypatch):
    fake = FakeBrowser(RESULTS)
    fake.banner = ["Necessary only", "Accept all"]
    driver = driven(monkeypatch, fake, consent=True)
    await page_recipe.run(skills.parse_recipe(_recipe()), ["program manager"])
    assert fake.declined == [], "the page browser accepted it while loading (`PageDriver.navigate`): no second click"
    assert driver.navigated == [START]


async def test_a_recipe_read_while_the_shared_browser_is_open_gets_a_tab_and_does_not_wait_for_it(monkeypatch):
    """A page read of another site opened the shared browser; two minutes later a recipe read comes. It takes a tab of
    that browser: it is not a second launch queued behind the profile's lock until the idle close."""
    driver = driven(monkeypatch, FakeBrowser(RESULTS))
    monkeypatch.setattr(camoufox, "LAUNCH_SECONDS", 0.2)
    async with camoufox.shared().tab("another.example.test"):
        got = await asyncio.wait_for(page_recipe.run(skills.parse_recipe(_recipe()), ["program manager"]), 5)
    assert len(got.postings) == 3 and driver.navigated == [START]
    await camoufox.shared().close()
