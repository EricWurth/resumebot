"""A failure between taking a page and the read's start leaves nothing marked busy (the hold's setup is inside the
try that releases it). Fake Playwright objects: no browser."""

import pytest

from tests.jobsearch.camoufox_fakes import Context, Tab, _driver


@pytest.mark.asyncio
async def test_a_hold_whose_setup_raises_releases_the_page(tmp_path, monkeypatch):
    context = Context()
    driver = _driver(tmp_path, context)
    taken = []

    def broken_on(self, event, handler):
        taken.append(self)
        raise RuntimeError("the page would not take a listener")

    monkeypatch.setattr(Tab, "on", broken_on)
    with pytest.raises(RuntimeError):
        async with driver.tab():
            pass
    page = taken[0]
    assert page not in driver._busy
    assert page not in driver._listened
    assert page not in driver._seen
    monkeypatch.undo()
    async with driver.tab() as again:
        assert again in driver._busy
    assert not driver._busy


