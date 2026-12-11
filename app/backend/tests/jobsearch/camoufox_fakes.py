"""Fake Playwright and driver objects shared by the page browser's tab tests: no browser."""

import asyncio
import contextlib
from types import SimpleNamespace

import pytest

from app.jobsearch.browser import camoufox as cf


class Tab:
    def __init__(self, url="about:blank"):
        self.url, self.closed, self.stopped, self.handlers, self.opened_from = url, False, False, {}, None

    def on(self, event, handler):
        self.handlers[event] = handler

    def is_closed(self):
        return self.closed

    async def evaluate(self, expression):
        if expression == "window.stop()":
            self.stopped = True
        elif expression.startswith("window.open"):
            self.context.make(self)

    async def close(self):
        self.closed = True
        self.context.pages.remove(self)

    async def goto(self, address, **options):
        self.url = address
        return SimpleNamespace(status=200)


class Context:
    """A browser context whose `expect_page` and `new_page` both add a tab (and say which way)."""

    def __init__(self):
        self.pages: list[Tab] = []
        self.new_windows = 0
        self.future: asyncio.Future | None = None
        first = Tab()
        self.add(first)

    def add(self, tab):
        tab.context = self
        self.pages.append(tab)
        return tab

    def make(self, opener):
        tab = self.add(Tab())
        tab.opened_from = opener
        if self.future is not None:
            self.future.set_result(tab)

    @contextlib.asynccontextmanager
    async def expect_page(self, timeout=None):
        self.future = asyncio.get_running_loop().create_future()
        info = SimpleNamespace()

        async def value():
            return await self.future

        info.value = value()
        yield info

    async def new_page(self):
        self.new_windows += 1
        return self.add(Tab())


def _driver(tmp_path, context):
    driver = cf.PageDriver(tmp_path / cf.PROFILE_FOLDER)
    driver.context = context
    return driver


class Driver:
    """A driver that does nothing: `made` lists every one built since the `clock` fixture last ran."""

    made: list = []

    def __init__(self):
        self.profile = "p"
        self.stopped = False
        Driver.made.append(self)

    async def start(self):
        pass

    async def stop(self):
        self.stopped = True

    def tab(self):
        @contextlib.asynccontextmanager
        async def one():
            yield object()
        return one()


@pytest.fixture
def clock(monkeypatch):
    Driver.made = []
    monkeypatch.setattr(cf, "MEMORY_LOOK_SECONDS", 0.0)
    monkeypatch.setattr(cf, "DRAIN_LOOK_SECONDS", 0.01)


async def _one(browser):
    async with browser.tab("b.example") as pair:
        return pair
