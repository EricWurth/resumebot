"""Fixtures for every test under tests/jobsearch."""
import time

import pytest

from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser.recipes import visit

GB = 1024 ** 3


@pytest.fixture(autouse=True)
def _ample_memory_reading(monkeypatch):
    """A fixed, ample reading for the code workers' tab guard (`code._room_for_a_tab`), so a test never sees this
    machine's real free memory (a busy PC under parallel workers dips under `visit.FREE_MEMORY_MIN` and holds the
    tab). A test of the guard fakes its own reading after this runs (`monkeypatch.setattr(visit, "_measure", ...)`)."""
    monkeypatch.setattr(visit, "_measure", lambda driver: (1 * GB, 8 * GB))
    # A fresh, clear look is already cached, so no test pays the executor hop of a first look (a test that counts
    # event-loop turns relies on that); a test of the guard resets it to (-1e9, None) beside its own reading.
    monkeypatch.setattr(browser_code, "_memory_look", (time.monotonic(), None))
