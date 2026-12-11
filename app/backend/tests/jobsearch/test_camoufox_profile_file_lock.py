"""One page-browser profile is launched on by one process at a time: the page program and the engine share it. A second
holder is faked with a second lock on the same file. Fake launcher, no browser."""

import pytest

from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as bc


class Launch:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, *exc):
        return None


class Driver(cf.PageDriver):
    def launch(self):
        return Launch()


async def test_a_launch_while_the_other_program_holds_the_profile_fails_in_words(tmp_path, monkeypatch):
    monkeypatch.setattr(cf, "LAUNCH_SECONDS", 0.2)
    monkeypatch.setattr(cf, "LOCK_LOOK_SECONDS", 0.05)
    profile = tmp_path / "page-profile"
    other = cf.ProfileFileLock(profile)
    await other.acquire(1)
    driver = Driver(profile)
    with pytest.raises(bc.BrowserUnavailable, match="held by the other program"):
        await driver.start()
    assert not cf.profile_lock(profile).locked(), "the in-process lock is let go too"
    other.release()
    await driver.start()  # the other program closed: the launch goes through
    await driver.stop()
    again = cf.ProfileFileLock(profile)
    await again.acquire(0.1)  # a stop released the file lock
    again.release()


async def test_a_launch_waits_in_this_program_for_the_profile_only_a_bounded_time(tmp_path, monkeypatch):
    monkeypatch.setattr(cf, "LAUNCH_SECONDS", 0.1)
    profile = tmp_path / "page-profile"
    first = Driver(profile)
    await first.start()
    with pytest.raises(bc.BrowserUnavailable, match="another read holds it"):
        await Driver(profile).start()
    await first.stop()
