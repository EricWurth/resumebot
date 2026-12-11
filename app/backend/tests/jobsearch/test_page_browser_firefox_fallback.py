"""The page browser falls back to Playwright's own Firefox, never Chrome (the owner, 2026-12-11; PRD 28.19), when the
pinned Camoufox build is not installed, does not match its checksum, has no pin for the system, or fails to launch.
The fallback keeps the page browser's rules: visible, a profile of its own, the tunnel's proxy, WebRTC off, tabs
muted, one window size. Fake Playwright and Camoufox objects: no browser, no network, no download."""

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as bc

WIN = ("windows", "x86_64")


class FakeContext:
    def __init__(self):
        self.closed = False
        self.pages = []

    async def close(self):
        self.closed = True


def fakes(monkeypatch, *, camoufox_enters=True, found_sha=None, given=None, entered=None):
    """Fake modules for `importlib.import_module`: Camoufox (whose launch may fail), its install lookup and Playwright's
    Firefox. `given` collects the keyword arguments of each launch, `entered` the browsers that came up."""
    given = {} if given is None else given
    entered = [] if entered is None else entered

    class AsyncCamoufox:
        def __init__(self, **options):
            given["camoufox"] = options

        async def __aenter__(self):
            given["camoufox_tries"] = given.get("camoufox_tries", 0) + 1
            if not camoufox_enters:
                raise RuntimeError("camoufox would not start")
            entered.append("camoufox")
            return FakeContext()

        async def __aexit__(self, *exc):
            return None

    class Firefox:
        async def launch_persistent_context(self, user_data_dir, **options):
            given["firefox"] = {"user_data_dir": user_data_dir, **options}
            entered.append("firefox")
            return FakeContext()

    class Started:
        firefox = Firefox()

        async def stop(self):
            given["stopped"] = True

    class Manager:
        async def start(self):
            return Started()

    def find(build):
        return None if found_sha is None else Path("installed")

    def reading(self, *args, **kwargs):
        return json.dumps({"sha256": found_sha})

    modules = {"camoufox.async_api": SimpleNamespace(AsyncCamoufox=AsyncCamoufox),
               "camoufox.fingerprints": SimpleNamespace(get_random_preset=lambda **o: {"os": "x"}),
               "camoufox.multiversion": SimpleNamespace(find_installed_version=find),
               "playwright.async_api": SimpleNamespace(async_playwright=lambda: Manager())}
    monkeypatch.setattr(cf.importlib, "import_module", lambda name: modules[name])
    monkeypatch.setattr(cf.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: reading(self) if self.name == "version.json"
                        else Path.read_bytes(self).decode("utf-8"))
    monkeypatch.setattr(cf.egress.settings, "egress_proxy", "")
    monkeypatch.setattr(cf, "_camoufox_failed", {})  # what a failed launch is remembered in: fresh for each test
    return given, entered


def test_a_build_that_is_installed_with_the_pinned_checksum_is_usable_and_every_other_state_says_why(monkeypatch):
    monkeypatch.setattr(cf, "_system", lambda: WIN)
    fakes(monkeypatch, found_sha=cf.PINNED_SHA256[WIN])
    assert cf.build_problem() is None
    fakes(monkeypatch, found_sha="0" * 64)
    assert "checksum" in (cf.build_problem() or "")
    fakes(monkeypatch, found_sha=None)
    assert "not installed" in (cf.build_problem() or "")
    monkeypatch.setattr(cf, "_system", lambda: ("linux", "x86_64"))
    assert "no Camoufox build is pinned" in (cf.build_problem() or "")
    monkeypatch.setattr(cf, "_system", lambda: WIN)
    monkeypatch.setattr(cf.importlib.util, "find_spec", lambda name: None)
    assert "package" in (cf.build_problem() or "")


def test_the_firefox_launch_is_visible_on_a_profile_of_its_own_with_webrtc_off_the_tunnel_proxy_and_muted_tabs(
        monkeypatch, tmp_path):
    given, entered = fakes(monkeypatch)
    monkeypatch.setattr(cf.egress.settings, "egress_proxy", "http://127.0.0.1:8630")
    profile = tmp_path / cf.PROFILE_FOLDER
    launch = cf.firefox_launcher(profile)
    context = asyncio.run(launch.__aenter__())
    options = given["firefox"]
    assert options["user_data_dir"] == str(tmp_path / cf.FIREFOX_PROFILE_FOLDER) != str(profile)
    assert options["headless"] is False, "the browser is never hidden"
    assert options["proxy"] == {"server": "http://127.0.0.1:8630"}
    prefs = options["firefox_user_prefs"]
    assert prefs["media.peerconnection.enabled"] is False and prefs["media.volume_scale"] == "0.0"
    assert prefs["browser.link.open_newwindow"] == 3, "a page opened from the anchor is a tab"
    assert not {"fingerprint_preset", "humanize", "block_webrtc", "config", "browser"} & set(options)
    assert "-width" in options["args"] and "-height" in options["args"]
    asyncio.run(launch.__aexit__(None, None, None))
    assert context.closed and given["stopped"]


def test_without_a_tunnel_the_firefox_launch_passes_no_proxy(monkeypatch, tmp_path):
    given, entered = fakes(monkeypatch)
    asyncio.run(cf.firefox_launcher(tmp_path / cf.PROFILE_FOLDER).__aenter__())
    assert "proxy" not in given["firefox"]


def start_driver(tmp_path, caplog):
    driver = cf.PageDriver(tmp_path / cf.PROFILE_FOLDER)
    caplog.set_level(logging.INFO, logger=cf.log.name)
    asyncio.run(driver.start())
    return driver


def test_a_missing_build_starts_the_page_browser_on_firefox_and_the_start_line_names_it_and_why(
        monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(cf, "_system", lambda: WIN)
    given, entered = fakes(monkeypatch, found_sha=None)
    driver = start_driver(tmp_path, caplog)
    assert entered == ["firefox"] and "camoufox" not in given
    assert driver.profile == tmp_path / cf.FIREFOX_PROFILE_FOLDER
    lines = [r.getMessage() for r in caplog.records if "page browser runs on" in r.getMessage()]
    assert len(lines) == 1 and "Firefox" in lines[0] and "not installed" in lines[0]


def test_a_camoufox_that_fails_to_launch_falls_back_to_firefox_and_the_line_says_what_failed(
        monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(cf, "_system", lambda: WIN)
    given, entered = fakes(monkeypatch, camoufox_enters=False, found_sha=cf.PINNED_SHA256[WIN])
    driver = start_driver(tmp_path, caplog)
    assert entered == ["firefox"]
    lines = [r.getMessage() for r in caplog.records if "page browser runs on" in r.getMessage()]
    assert len(lines) == 1 and "Firefox" in lines[0] and "camoufox would not start" in lines[0]
    asyncio.run(driver.stop())


def test_a_usable_camoufox_is_the_browser_and_the_line_names_it(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(cf, "_system", lambda: WIN)
    given, entered = fakes(monkeypatch, found_sha=cf.PINNED_SHA256[WIN])
    driver = start_driver(tmp_path, caplog)
    assert entered == ["camoufox"] and driver.profile == tmp_path / cf.PROFILE_FOLDER
    lines = [r.getMessage() for r in caplog.records if "page browser runs on" in r.getMessage()]
    assert len(lines) == 1 and "Camoufox" in lines[0]
    asyncio.run(driver.stop())


def test_a_launch_a_test_replaces_is_never_retried_on_firefox(monkeypatch, tmp_path):
    given, entered = fakes(monkeypatch)

    class Broken:
        async def __aenter__(self):
            raise RuntimeError("down")

        async def __aexit__(self, *exc):
            return None

    driver = cf.PageDriver(tmp_path / cf.PROFILE_FOLDER)
    driver.launch = lambda: Broken()
    with pytest.raises(bc.BrowserUnavailable):
        asyncio.run(driver.start())
    assert entered == []


def test_a_restart_after_a_fallback_holds_the_base_profile_lock_not_the_firefox_folders(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(cf, "_system", lambda: WIN)
    fakes(monkeypatch, found_sha=None)
    base = tmp_path / cf.PROFILE_FOLDER
    driver = cf.PageDriver(base)
    caplog.set_level(logging.INFO, logger=cf.log.name)

    async def twice():
        await driver.start()
        await driver.stop()
        await driver.start()
        held = (cf.profile_lock(base).locked(), cf.profile_lock(tmp_path / cf.FIREFOX_PROFILE_FOLDER).locked())
        await driver.stop()
        return held

    assert asyncio.run(twice()) == (True, False)


def test_after_camoufox_fails_to_launch_the_next_start_goes_straight_to_firefox_with_no_second_try(
        monkeypatch, tmp_path, caplog):
    # The owner (2026-12-11, "why wait"): a Camoufox that would not start is not tried again at the page browser's
    # hourly or idle restart, which would spend up to CAMOUFOX_TRY_SECONDS each time; the app's next start tries it
    # again.
    monkeypatch.setattr(cf, "_system", lambda: WIN)
    given, entered = fakes(monkeypatch, camoufox_enters=False, found_sha=cf.PINNED_SHA256[WIN])
    asyncio.run(start_driver(tmp_path, caplog).stop())
    caplog.clear()
    asyncio.run(start_driver(tmp_path, caplog).stop())
    assert given["camoufox_tries"] == 1 and entered == ["firefox", "firefox"]
    lines = [r.getMessage() for r in caplog.records if "page browser runs on" in r.getMessage()]
    assert len(lines) == 1 and "camoufox would not start" in lines[0]
