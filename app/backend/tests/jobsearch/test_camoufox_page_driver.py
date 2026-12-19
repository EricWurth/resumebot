"""The page browser (docs/PRD.md 28.19; the owner, 2026-11-20): Camoufox on a profile of its own with one fixed
identity, one launch at a time, the tunnel's proxy alone; a bot check waited out for up to 30
seconds with nothing clicked and a refusal when it stays; and a cookie banner's accept option clicked there. Fake
Playwright objects: no browser, no network."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.jobsearch import consent
from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as bc
from app.jobsearch.browser.recipes import interact


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """The clock is injected: a wait adds to `slept` and takes no time."""
    slept: list[float] = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(bc, "sleep", sleep)
    return slept


class FakePage:
    """A tab: its page text over time (a bot check while `checks` lasts), its banner's labels, and what was clicked."""

    def __init__(self, checks=0, labels=(), status=200, url="https://jobs.example.test/final", asks=False):
        self.checks, self.labels, self.url, self.status, self.asks = checks, list(labels), url, status, asks
        self.clicked: list[int] = []
        self.looks = 0
        self.empty_looks = 0

    async def goto(self, address, **options):
        return SimpleNamespace(status=self.status)

    def on(self, event, handler):
        pass

    async def evaluate(self, expression):
        if expression == cf._PAGE_TEXT:
            self.looks += 1
            if self.looks <= self.empty_looks:
                return ""
            return "Just a moment" if self.looks <= self.checks else "Jobs"
        if expression == interact._CONSENT_FIND:
            return self.labels
        for number in range(len(self.labels)):
            if expression == interact._CONSENT_CLICK.replace("%NUMBER%", str(number)):
                self.clicked.append(number)
                return {"clicked": True}
        return None


# --- the profile, its identity, the proxy ----------------------------------------------------------------------


def _fake_camoufox(monkeypatch, given, presets):
    class AsyncCamoufox:
        def __init__(self, **options):
            given.update(options)

    def preset(**options):
        presets.append(options)
        return {"os": "fixed", "n": len(presets)}

    fake = {"camoufox.async_api": SimpleNamespace(AsyncCamoufox=AsyncCamoufox),
            "camoufox.fingerprints": SimpleNamespace(get_random_preset=preset)}
    monkeypatch.setattr(cf.importlib, "import_module", lambda name: fake[name])


def test_the_profile_is_its_own_folder_and_its_identity_is_chosen_once_and_handed_back_every_launch(
        monkeypatch, tmp_path):
    given, presets = {}, []
    _fake_camoufox(monkeypatch, given, presets)
    monkeypatch.setattr(cf.egress.settings, "egress_proxy", "")
    profile = tmp_path / cf.PROFILE_FOLDER
    cf.launcher(profile)
    first = dict(given["fingerprint_preset"])
    cf.launcher(profile)
    assert len(presets) == 1 and given["fingerprint_preset"] == first, "chosen once, never replaced"
    assert json.loads((profile / cf.IDENTITY_FILE).read_text()) == first
    assert given["user_data_dir"] == str(profile) and given["persistent_context"] is True
    assert given["browser"] == cf.BROWSER_BUILD and given["humanize"] is True
    assert cf.PROFILE_FOLDER != "board-profile", "apart from the board's profile"


def test_through_the_tunnel_the_launch_passes_the_proxy_alone_and_makes_no_lookup_and_without_it_nothing(
        monkeypatch, tmp_path):
    """2026-11-29 (PRD 28.14, 28.19): a launch makes no request of its own, so no exit address or zone is asked."""
    given, presets = {}, []
    _fake_camoufox(monkeypatch, given, presets)
    monkeypatch.setattr(cf.egress.settings, "egress_proxy", "http://127.0.0.1:8630")

    assert not hasattr(cf, "exit_geo"), "the lookup is gone (2026-11-29)"
    cf.launcher(tmp_path / cf.PROFILE_FOLDER)
    assert given["proxy"] == {"server": "http://127.0.0.1:8630"}
    assert given["block_webrtc"] is True, "no UDP leaves outside the tunnel (the owner, 2026-11-30)"
    assert not {"timezone_id", "geoip"} & set(given) and set(given["config"]) <= set(cf.window_config({}))
    monkeypatch.setattr(cf.egress.settings, "egress_proxy", "")
    given.clear()
    cf.launcher(tmp_path / cf.PROFILE_FOLDER)
    assert not {"proxy", "timezone_id", "block_webrtc"} & set(given)


def test_a_saved_identity_that_claims_another_os_is_replaced_once_by_one_for_this_machines_os(
        monkeypatch, tmp_path):
    """2026-11-29 (PRD 28.19): a preset of a Mac's hardware on this PC reads as a privacy-hardened browser."""
    given, presets = {}, []
    _fake_camoufox(monkeypatch, given, presets)
    monkeypatch.setattr(cf, "_host_os", lambda: "windows")
    profile = tmp_path / cf.PROFILE_FOLDER
    profile.mkdir()
    (profile / cf.IDENTITY_FILE).write_text(json.dumps({"navigator": {"platform": "MacIntel"}}))
    first = cf.identity(profile)
    assert presets and presets[0]["os"] == "windows" and first == {"os": "fixed", "n": 1}
    assert json.loads((profile / cf.IDENTITY_FILE).read_text()) == first
    assert cf.identity(profile) == first and len(presets) == 1, "then kept as before"


def test_a_saved_identity_that_claims_this_machines_os_is_kept(monkeypatch, tmp_path):
    given, presets = {}, []
    _fake_camoufox(monkeypatch, given, presets)
    monkeypatch.setattr(cf, "_host_os", lambda: "windows")
    profile = tmp_path / cf.PROFILE_FOLDER
    profile.mkdir()
    saved = {"navigator": {"platform": "Win32"}}
    (profile / cf.IDENTITY_FILE).write_text(json.dumps(saved))
    assert cf.identity(profile) == saved and not presets


def test_a_preset_says_its_os_by_its_platform():
    assert cf.preset_os({"navigator": {"platform": "Win32"}}) == "windows"
    assert cf.preset_os({"navigator": {"platform": "MacIntel"}}) == "macos"
    assert cf.preset_os({"navigator": {"platform": "Linux x86_64"}}) == "linux"
    assert cf.preset_os({"os": "x"}) is None


def test_the_window_opens_at_the_identitys_available_screen_with_a_fallback_when_it_has_none(monkeypatch, tmp_path):
    """2026-11-30 (PRD 28.19): a 514x127 window was restored from the profile; the size is the identity's."""
    given, presets = {}, []
    _fake_camoufox(monkeypatch, given, presets)
    monkeypatch.setattr(cf.egress.settings, "egress_proxy", "")
    profile = tmp_path / cf.PROFILE_FOLDER
    profile.mkdir()
    saved = {"navigator": {"platform": "Win32"}, "screen": {"availWidth": 1536, "availHeight": 984}}
    (profile / cf.IDENTITY_FILE).write_text(json.dumps(saved))
    monkeypatch.setattr(cf, "_host_os", lambda: "windows")
    cf.launcher(profile)
    assert "window" not in given, "Camoufox's window= goes only to the generator a saved preset skips"
    assert given["config"] == {"window.outerWidth": 1536, "window.outerHeight": 984, "window.innerWidth": 1536,
                               "window.innerHeight": 984 - cf.FALLBACK_CHROME_HEIGHT}
    assert cf.window_size({"os": "x"}) == cf.FALLBACK_WINDOW
    assert cf.window_size({"screen": {"availWidth": 0, "availHeight": 5}}) == cf.FALLBACK_WINDOW
    assert cf.window_size({"screen": {"availWidth": "wide"}}) == cf.FALLBACK_WINDOW


def test_a_main_window_size_a_previous_run_saved_is_dropped_before_launch_and_other_entries_stay(
        monkeypatch, tmp_path):
    given, presets = {}, []
    _fake_camoufox(monkeypatch, given, presets)
    monkeypatch.setattr(cf.egress.settings, "egress_proxy", "")
    profile = tmp_path / cf.PROFILE_FOLDER
    profile.mkdir()
    store = {cf.MAIN_WINDOW_DOCUMENT: {cf.MAIN_WINDOW_ID: {"width": "514", "height": "127", "screenX": "3968"},
                                       "sidebar-title": {"value": "x"}},
             "chrome://devtools/content/framework/toolbox-window.xhtml": {"devtools-toolbox-window": {"width": "9"}}}
    (profile / cf.XULSTORE_FILE).write_text(json.dumps(store))
    cf.launcher(profile)
    kept = json.loads((profile / cf.XULSTORE_FILE).read_text())
    assert cf.MAIN_WINDOW_ID not in kept[cf.MAIN_WINDOW_DOCUMENT]
    assert kept[cf.MAIN_WINDOW_DOCUMENT]["sidebar-title"] == {"value": "x"}
    assert kept["chrome://devtools/content/framework/toolbox-window.xhtml"] == store[
        "chrome://devtools/content/framework/toolbox-window.xhtml"]
    (profile / cf.XULSTORE_FILE).write_text("not json")
    cf.launcher(profile)
    assert (profile / cf.XULSTORE_FILE).read_text() == "not json", "an unreadable file is left alone"


def test_camoufox_does_not_launch_when_the_vpn_is_wanted_and_not_up_and_launches_directly_when_not_wanted(
        monkeypatch, tmp_path):
    given, presets = {}, []
    _fake_camoufox(monkeypatch, given, presets)
    monkeypatch.setattr(cf.egress.settings, "egress_proxy", "")
    monkeypatch.setattr(cf.egress.settings, "egress_wanted", True)
    with pytest.raises(cf.bc.BrowserUnavailable, match="the VPN is wanted and not up"):
        cf.launcher(tmp_path / cf.PROFILE_FOLDER)
    assert not given, "nothing was launched"
    monkeypatch.setattr(cf.egress.settings, "egress_wanted", False)
    cf.launcher(tmp_path / cf.PROFILE_FOLDER)
    assert "proxy" not in given


class Launched:
    def __init__(self, context, log):
        self.context, self.log = context, log

    async def __aenter__(self):
        self.log.append("open")
        return self.context

    async def __aexit__(self, *exc):
        self.log.append("close")


def _driver(tmp_path, log):
    driver = cf.PageDriver(tmp_path / cf.PROFILE_FOLDER)
    driver.launch = lambda: Launched(SimpleNamespace(pages=[]), log)
    return driver


async def test_one_launch_uses_a_profile_at_a_time(tmp_path):
    log: list[str] = []
    first, second = _driver(tmp_path, log), _driver(tmp_path, log)
    await first.start()
    waiting = asyncio.create_task(second.start())
    await asyncio.sleep(0.05)
    assert not waiting.done() and log == ["open"], "the second waits for the profile"
    await first.stop()
    await asyncio.wait_for(waiting, 30)
    assert log == ["open", "close", "open"]
    await second.stop()


async def test_a_launch_that_fails_lets_the_profile_go(tmp_path):
    driver = cf.PageDriver(tmp_path / cf.PROFILE_FOLDER)

    def broken():
        raise RuntimeError("no browser")

    driver.launch = broken
    with pytest.raises(bc.BrowserUnavailable, match="could not be started"):
        await driver.start()
    assert not cf.profile_lock(tmp_path / cf.PROFILE_FOLDER).locked()


async def test_a_launch_that_never_comes_up_gives_up_and_lets_the_profile_go(tmp_path, monkeypatch):
    """Found when a page read waited with no end: a browser that does not start held the profile's lock for ever."""
    monkeypatch.setattr(cf, "LAUNCH_SECONDS", 0.05)
    log: list[str] = []

    class Hangs(Launched):
        async def __aenter__(self):
            await asyncio.sleep(60)

    driver = cf.PageDriver(tmp_path / cf.PROFILE_FOLDER)
    driver.launch = lambda: Hangs(SimpleNamespace(pages=[]), log)
    with pytest.raises(bc.BrowserUnavailable, match="did not start within"):
        await driver.start()
    assert not cf.profile_lock(tmp_path / cf.PROFILE_FOLDER).locked() and driver.context is None


async def test_a_browser_that_will_not_close_does_not_hold_the_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(cf, "CLOSE_SECONDS", 0.05)
    log: list[str] = []

    class Stuck(Launched):
        async def __aexit__(self, *exc):
            await asyncio.sleep(60)

    driver = cf.PageDriver(tmp_path / cf.PROFILE_FOLDER)
    driver.launch = lambda: Stuck(SimpleNamespace(pages=[]), log)
    await driver.start()
    await driver.stop()
    assert not cf.profile_lock(tmp_path / cf.PROFILE_FOLDER).locked()


# --- cookie banners ---------------------------------------------------------------------------------------------------


def test_the_accept_labels_are_told_from_the_ones_that_refuse():
    for label in ("Accept all", "I agree", "Allow all cookies", "Got it"):
        assert consent.is_accept(label), label
    for label in ("Reject all", "Necessary only", "Accept necessary cookies only", "Manage preferences", "", None):
        assert not consent.is_accept(label), label


async def test_camoufox_accepts_a_banner_once_and_never_declines_one():
    banner = ["Manage preferences", "Reject all", "Accept all"]
    page = FakePage(labels=banner)
    assert await interact.accept_consent(cf._Evaluator(page), "") is True and page.clicked == [2]
    assert not hasattr(interact, "decline_consent"), "the accept option is the one consent path"
    page = FakePage(labels=["Settings"])
    assert await interact.accept_consent(cf._Evaluator(page), "") is False and page.clicked == []


async def test_a_page_load_accepts_its_banner_and_reports_the_final_address_and_status(tmp_path):
    driver = _driver(tmp_path, [])
    page = FakePage(labels=["Reject all", "Accept all"], status=200)
    got = await driver.navigate(page, "https://jobs.example.test/start")
    assert got.status == 200 and got.url == "https://jobs.example.test/final" and got.consent is True
    assert got.check is None and page.clicked == [1]


# --- a bot check ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("checks, asks", [(4, False), (3, True)])
async def test_a_bot_check_that_clears_within_thirty_seconds_is_waited_out_and_nothing_is_clicked(
        tmp_path, no_waiting, checks, asks):
    """Plain, or one that shows a frame asking for input: old, a check that asked for input was a refusal at once,
    with no wait. New: it is waited out, nothing clicked, and one that clears after about six seconds is no refusal
    (PRD 28.5; the owner, 2026-11-24: "we are hitting a lot of cloudflare walls i helped you click through")."""
    driver = _driver(tmp_path, [])
    page = FakePage(checks=checks, labels=["Accept all"], asks=asks)
    got = await driver.navigate(page, "https://jobs.example.test/start")
    assert got.check == cf.CLEARED and no_waiting[1:] == [cf.CHECK_LOOK_SECONDS] * checks
    assert sum(no_waiting) < cf.CHECK_WAIT_SECONDS + cf.SETTLE_SECONDS
    assert page.clicked == [0], "only the banner after the check is gone, never the check itself"


@pytest.mark.parametrize("asks, labels", [(False, ["Accept all"]), (True, [])])
async def test_a_bot_check_that_stays_after_thirty_seconds_is_a_refusal_and_nothing_is_clicked(
        tmp_path, no_waiting, asks, labels):
    driver = _driver(tmp_path, [])
    page = FakePage(checks=10_000, labels=labels, asks=asks)
    got = await driver.navigate(page, "https://jobs.example.test/start")
    assert got.check == cf.STAYS and got.consent is False and page.clicked == []
    assert sum(no_waiting) == cf.CHECK_WAIT_SECONDS + cf.SETTLE_SECONDS


@pytest.mark.parametrize("status, checks, written", [
    (429, 3, 0),  # the check cleared by itself: no refusal line (2.58.5, the owner, 2026-12-08)
    (403, 3, 0),
    (429, 10_000, 1),  # the check stayed: a refusal
    (429, 0, 1),  # no check at all: the status is the refusal's
])
async def test_a_refusal_line_is_written_only_when_the_bot_check_stayed_or_there_was_none(
        tmp_path, no_waiting, monkeypatch, status, checks, written):
    """Old: a 403 or 429 whose check cleared by itself still wrote a refusal line. New: it writes none (PRD 28.5)."""
    lines: list[tuple] = []
    monkeypatch.setattr(cf.refusal_log, "refused", lambda *a, **k: lines.append(a))
    driver = _driver(tmp_path, [])
    page = FakePage(checks=checks, status=status)
    await driver.navigate(page, "https://jobs.example.test/start")
    assert len(lines) == written


async def test_a_202_page_with_no_text_yet_is_a_challenge_waited_on_until_it_draws(tmp_path, no_waiting):
    driver = _driver(tmp_path, [])
    page = FakePage(status=202)
    page.empty_looks = 4
    got = await driver.navigate(page, "https://jobs.example.test/start")
    assert got.check == cf.CLEARED and no_waiting[1:] == [cf.CHECK_LOOK_SECONDS] * 2


async def test_the_new_challenge_words_are_a_bot_check():
    from app.sites import refusals

    for word in ("performing security verification", "verifying you are human", "checking your browser"):
        assert word in refusals.CHALLENGE_WORDS


class _Link:
    """A locator whose real clicks fail `blocked` times, then land; it records every click and every script."""

    def __init__(self, blocked, addresses=("https://jobs.example.test/a",)):
        self.blocked, self.addresses, self.clicks, self.scripts, self.keys = blocked, list(addresses), [], [], []
        self.keyboard = SimpleNamespace(press=self.press)

    async def press(self, key):
        self.keys.append(key)

    def locator(self, selector):
        return self

    def nth(self, index):
        return self

    @property
    def first(self):
        return self

    async def count(self):
        return len(self.addresses)

    async def evaluate_all(self, script):
        self.scripts.append(script)
        return self.addresses

    async def evaluate(self, script):
        self.scripts.append(script)

    async def click(self, **options):
        self.clicks.append(options)
        if len(self.clicks) <= self.blocked:
            raise TimeoutError("Locator.click: Timeout exceeded. intercepts pointer events")


async def test_a_blocked_click_presses_escape_once_retries_once_then_gives_the_row_up_with_no_script_click():
    tab = _Link(blocked=2)
    with pytest.raises(cf.RowBlocked):
        await cf.PageDriver.click_row(SimpleNamespace(), tab, "a", "https://jobs.example.test/a")
    assert tab.keys == ["Escape"] and len(tab.clicks) == 2, "Escape once, one more real click, then the row is given up"
    assert sum(c["timeout"] for c in tab.clicks) <= cf.CLICK_TIMEOUT_MS, "the two tries share one budget"
    assert all("click()" not in s for s in tab.scripts), "never a click made by a script in the page"


async def test_a_click_that_lands_after_escape_is_one_real_click_and_a_row_not_on_the_page_is_false():
    tab = _Link(blocked=1)
    assert await cf.PageDriver.click_row(SimpleNamespace(), tab, "a", "https://jobs.example.test/a") is True
    assert tab.keys == ["Escape"] and len(tab.clicks) == 2
    assert await cf.PageDriver.click_row(SimpleNamespace(), _Link(0), "a", "https://jobs.example.test/b") is False


def test_no_script_the_browser_driver_sends_to_a_page_sets_an_attribute_or_clicks():
    """2026-11-30: a page's own scripts can see an attribute written into it and tell a script click from a person's."""
    import inspect

    source = inspect.getsource(cf)
    assert "setAttribute" not in source and ".click()" not in source and "dispatchEvent" not in source
    assert not hasattr(cf, "_mark_link") and not hasattr(cf, "_MARKED")


def test_the_real_camoufox_sizes_its_window_from_the_launch_config_and_keeps_it_inside_the_screen(
        monkeypatch, tmp_path):
    """2026-11-30 (PRD 28.19c): the library's own `launch_options`, run on the app's preset and options, gives the real
    window the identity's available screen; no browser is opened. Skipped where camoufox is not installed."""
    utils = pytest.importorskip("camoufox.utils", reason="camoufox is not in this environment")
    fingerprints = pytest.importorskip("camoufox.fingerprints")
    monkeypatch.setattr(cf.egress.settings, "egress_proxy", "")
    preset = fingerprints.get_random_preset(os="windows", ff_version="152")
    if not preset:
        pytest.skip("camoufox has no Windows preset for Firefox 152 here")
    screen = preset["screen"]
    options = utils.launch_options(headless=False, fingerprint_preset=preset, humanize=True,
                                   config=cf.window_config(preset), i_know_what_im_doing=True)
    config = json.loads(utils._camou_config_blob(options))
    outer = (config["window.outerWidth"], config["window.outerHeight"])
    inner = (config["window.innerWidth"], config["window.innerHeight"])
    assert outer[0] <= screen["availWidth"] and outer[1] <= screen["availHeight"] <= screen["height"]
    assert inner[0] <= outer[0] and outer[1] - inner[1] >= 86
    assert outer[0] <= cf.window_size(preset)[0] and outer[1] <= cf.window_size(preset)[1]


# --- a control-click load is counted once (2.48.0, the logging work) --------------------------------------------------


class _LoadedPage(FakePage):
    async def wait_for_load_state(self, state, timeout=None):
        return None


async def test_a_control_click_load_counts_one_request_for_its_host(tmp_path, monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(cf.refusal_log, "sent", lambda host, **_kw: sent.append(host))
    driver = _driver(tmp_path, [])
    await driver.loaded(_LoadedPage(url="https://jobs.example.test/posting"))
    assert sent == ["jobs.example.test"]


async def test_loaded_then_arrive_on_the_same_tab_counts_one_not_two(tmp_path, monkeypatch):
    sent: list[str] = []
    pages: list[str | None] = []
    monkeypatch.setattr(cf.refusal_log, "sent", lambda host, **_kw: sent.append(host))
    monkeypatch.setattr(cf.traffic, "page_load", lambda host=None: pages.append(host))
    driver = _driver(tmp_path, [])
    tab = _LoadedPage(url="https://jobs.example.test/posting")
    await driver.loaded(tab)
    await driver.arrive(tab)
    assert sent == ["jobs.example.test"] and pages == ["jobs.example.test"]


async def test_a_tab_with_no_address_yet_counts_nothing_for_a_made_up_host(tmp_path, monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(cf.refusal_log, "sent", lambda host, **_kw: sent.append(host))
    await _driver(tmp_path, []).loaded(_LoadedPage(url=""))
    assert sent == []


# --- the owner's rules the audit found weakly pinned (2026-12-07) -----------------------------------------------


def test_the_page_browser_launcher_is_never_headless(monkeypatch, tmp_path):
    """R-BRW-06 (the owner, 2026-11-22: "You will not hide the browser. ever."): no headless, no virtual display."""
    given, presets = {}, []
    _fake_camoufox(monkeypatch, given, presets)
    monkeypatch.setattr(cf.egress.settings, "egress_proxy", "")
    monkeypatch.delenv("MOZ_HEADLESS", raising=False)
    cf.launcher(tmp_path / cf.PROFILE_FOLDER)
    assert given["headless"] is False
    assert "MOZ_HEADLESS" not in given["env"] and "MOZ_HEADLESS" not in cf.BROWSER_ENV
    assert "virtual_display" not in given and given.get("headless") != "virtual"


class _OpenerPage(_Link):
    """The listing's page: a real click on its link opens a tab in the context when `opens`."""

    def __init__(self, context, opens=True, addresses=("https://jobs.example.test/a",)):
        super().__init__(0, addresses)
        self.context, self.opens, self.gotos = context, opens, []

    async def click(self, **options):
        await super().click(**options)
        if self.opens:
            self.context.open_tab()

    async def goto(self, address, **kw):
        self.gotos.append(address)


class _OpenedTab:
    def __init__(self):
        self.closed, self.handlers = False, {}

    def on(self, event, handler):
        self.handlers[event] = handler

    async def evaluate(self, expression):
        return None

    async def close(self):
        self.closed = True


class _TabContext:
    """A context that opens a tab only when something is clicked; it counts any other way of making one."""

    def __init__(self):
        self.listeners, self.removed, self.pages, self.new_pages, self.opened = [], [], [], 0, []
        self.future = None

    def on(self, event, handler):
        self.listeners.append((event, handler))

    def remove_listener(self, event, handler):
        self.removed.append((event, handler))

    async def new_page(self):
        self.new_pages += 1
        return _OpenedTab()

    def open_tab(self):
        tab = _OpenedTab()
        self.opened.append(tab)
        for _event, handler in self.listeners:
            handler(tab)
        if self.future is not None and not self.future.done():
            self.future.set_result(tab)

    def expect_page(self, timeout=None):
        context = self
        timeout = 0.05  # Playwright times out when no tab opens; the fake's clock is short

        class Expect:
            async def __aenter__(self):
                context.future = asyncio.get_running_loop().create_future()
                return SimpleNamespace(value=_await(context.future, timeout))

            async def __aexit__(self, *exc):
                return False

        return Expect()


async def _await(future, timeout):
    return await asyncio.wait_for(future, timeout)


async def test_a_background_tab_is_opened_by_one_control_click_on_the_rows_own_link(tmp_path):
    """R-BRD-07 (the owner, 2026-11-24: "i control click through the list"): one real click with Control held on the
    row's own anchor; no typed address, no new page, no window.open."""
    context = _TabContext()
    opener = _OpenerPage(context)
    driver = cf.PageDriver(tmp_path / cf.PROFILE_FOLDER)
    driver.context = context
    async with driver.background(opener, "a.row", "https://jobs.example.test/a") as page:
        assert page is context.opened[0], "the yielded tab is the one the context opened"
    assert len(opener.clicks) == 1 and opener.clicks[0]["modifiers"] == ["Control"]
    assert opener.gotos == [] and context.new_pages == 0
    assert not any("window.open" in s for s in opener.scripts)
    assert context.removed and context.removed[0][1] is context.listeners[0][1], "the listener is taken off"


async def test_a_control_click_that_opens_no_tab_yields_none_and_types_no_address(tmp_path):
    context = _TabContext()
    opener = _OpenerPage(context, opens=False)
    driver = cf.PageDriver(tmp_path / cf.PROFILE_FOLDER)
    driver.context = context
    async with driver.background(opener, "a.row", "https://jobs.example.test/a", ) as page:
        assert page is None
    assert opener.gotos == [] and context.new_pages == 0 and len(context.removed) == 1


class _WheelTab:
    def __init__(self, height):
        self.height, self.wheels, self.scripts, self.clicks = height, [], [], []
        self.mouse = SimpleNamespace(wheel=self.wheel, click=self.click)

    async def wheel(self, dx, dy):
        self.wheels.append((dx, dy))

    async def click(self, *a, **k):
        self.clicks.append((a, k))

    async def evaluate(self, expression):
        self.scripts.append(expression)
        return self.height if expression == "window.innerHeight" else False


async def test_the_page_browsers_scroll_is_small_wheel_turns_and_no_click():
    """R-PACE-03 (the owner, 2026-11-20): a posting's page is scrolled down in small wheel steps, no click."""
    import random

    tab = _WheelTab(900)
    await cf.PageDriver().scroll(tab, 0.75, random.Random(7))
    assert tab.wheels and all(dx == 0 and 0 < dy <= cf.WHEEL_PIXELS[1] for dx, dy in tab.wheels)
    assert sum(dy for _dx, dy in tab.wheels) == pytest.approx(900 * 0.75)
    assert tab.clicks == []
    assert not any(c in s for s in tab.scripts for c in ("scrollTo(", "scrollBy(", ".click("))


def test_two_page_drivers_in_a_row_use_the_same_profile_folder(monkeypatch, tmp_path):
    """R-BRW-05: the profile (and so the cookie jar) is one folder, whichever driver is made."""
    monkeypatch.setattr(cf, "data_dir", lambda: tmp_path)
    assert cf.PageDriver().profile == cf.profile_dir() == cf.PageDriver().profile
    assert cf.profile_dir() == tmp_path / cf.PROFILE_FOLDER


async def test_stopping_the_page_driver_clears_no_cookies_and_leaves_the_profile_files(tmp_path):
    """R-BRW-05 (the owner, 2026-11-29): stop closes the browser and nothing else."""
    profile = tmp_path / cf.PROFILE_FOLDER
    profile.mkdir()
    (profile / "cookies.sqlite").write_text("jar")
    cleared = []

    async def clear_cookies():
        cleared.append(1)

    context = SimpleNamespace(pages=[], clear_cookies=clear_cookies)
    driver = cf.PageDriver(profile)
    driver.launch = lambda: Launched(context, [])
    await driver.start()
    await driver.stop()
    assert cleared == [] and (profile / "cookies.sqlite").read_text() == "jar"


class _HungTab(_WheelTab):
    """A tab whose wheel, or whose script, never answers."""

    def __init__(self, *, hang_wheel=False, hang_evaluate=False):
        super().__init__(900)
        self.hang_wheel, self.hang_evaluate = hang_wheel, hang_evaluate

    async def wheel(self, dx, dy):
        if self.hang_wheel:
            await asyncio.Event().wait()
        await super().wheel(dx, dy)

    async def evaluate(self, expression):
        if self.hang_evaluate:
            await asyncio.Event().wait()
        return await super().evaluate(expression)


@pytest.mark.parametrize("hang", ["hang_wheel", "hang_evaluate"])
async def test_a_scroll_whose_wheel_or_script_never_answers_ends_within_its_bound_as_unavailable(monkeypatch, hang):
    monkeypatch.setattr(cf, "SCROLL_STEP_SECONDS", 0.05, raising=False)
    tab = _HungTab(**{hang: True})
    with pytest.raises(bc.BrowserUnavailable, match="could not be scrolled"):
        await asyncio.wait_for(cf.PageDriver().scroll(tab, 0.75), 2)


@pytest.mark.parametrize("hang", ["hang_wheel", "hang_evaluate"])
async def test_a_careers_page_whose_scroll_hangs_is_still_read_as_it_is(monkeypatch, hang):
    from contextlib import asynccontextmanager

    from app.jobsearch.employers import resolve
    from app.jobsearch.fetch import groups

    monkeypatch.setattr(cf, "SCROLL_STEP_SECONDS", 0.05, raising=False)
    monkeypatch.setattr(resolve, "PAGE_SECONDS", 5.0)
    tab = _HungTab(**{hang: True})
    real = cf.PageDriver()

    async def navigate(_tab, url):
        return cf.Navigated(200, url)

    async def evaluate(_tab, expression):
        return "<html>jobs</html>" if "outerHTML" in expression else None

    driver = SimpleNamespace(navigate=navigate, scroll=real.scroll, evaluate=evaluate)

    @asynccontextmanager
    async def a_tab(_host):
        yield driver, tab

    @asynccontextmanager
    async def lease(_host):
        yield

    monkeypatch.setattr(groups, "page_turn_lease", lease)
    monkeypatch.setattr(cf, "shared", lambda: SimpleNamespace(tab=a_tab))
    got = await asyncio.wait_for(resolve._page_of("https://c.example.test/jobs"), 4)  # pyright: ignore[reportPrivateUsage]
    assert got[2] is None and got[3] == "<html>jobs</html>"
