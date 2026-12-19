"""A recording by code makes its plain request after its tab has closed (found in the 12-12 morning check: the plain
request waited for the recording's own open tab until its deadline, and the item was held untried)."""

from contextlib import asynccontextmanager

from app.jobsearch.browser.recipes import html_record, page_run
from app.jobsearch.fetch import host_clock
from tests.jobsearch.test_html_recipes import (
    HOST,
    RENDERED,
    FakeFetcher,
    _host_asked,
    posting,
    scripted,
)
from tests.support import OWNER


class TabWatchingFetcher(FakeFetcher):
    """Notes how many tabs of the host's key are open at each plain request."""

    def __init__(self, pages) -> None:
        super().__init__(pages)
        self.tabs_open_at_request: list[int] = []

    async def get(self, url: str, **kw):
        self.tabs_open_at_request.append(host_clock._open_tabs.get(host_clock._key(HOST), 0))
        return await super().get(url, **kw)


async def test_record_by_code_posting_makes_its_plain_fetch_after_its_tab_closes(js, monkeypatch):
    from app.jobsearch.fetch import polite

    url = f"https://{HOST}/job/1"
    scripted(monkeypatch, RENDERED)
    inner = page_run._camoufox_tab

    @asynccontextmanager
    async def with_turn(host: str = ""):  # the page browser's tab holds its host's page turn for its whole life
        async with host_clock.turn(HOST, "page"), inner(host) as t:
            yield t

    monkeypatch.setattr(page_run, "_camoufox_tab", with_turn)
    fetch = TabWatchingFetcher({url: posting(1)})
    monkeypatch.setattr(polite, "make", lambda: fetch)
    await html_record.record_by_code(OWNER, await _host_asked())
    assert fetch.tabs_open_at_request, "the plain request was made"
    assert set(fetch.tabs_open_at_request) == {0}, "no tab of the site was open while the plain request ran"
