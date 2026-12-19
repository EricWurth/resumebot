"""Camoufox (Firefox driven by Playwright) as the page browser: the one browser of every code-run page read (the owner,
2026-11-20; the app's Chrome was removed on 2026-11-24). This is the foundation: a generic page driver with the shape
of the board's `driver.Driver` (start, stop, tab, navigate, evaluate, snapshot, click, scroll), a final address, status
and the page's network responses. No site is named here.

**One browser build, one profile, one identity.** The build is `BROWSER_BUILD`, `official/152.0.4-beta.31`, not the
one package 0.5.9 pairs with (official 158.0.1-beta.41, which does not start on this Windows). It comes from
https://github.com/daijro/camoufox/releases/tag/font-bundle-v1, asset camoufox-152.0.4-beta.31-win.x86_64.zip
(493,147,697 bytes, sha256 ed63ea51d2a07f99bacdae0f43b9ff5518bfc9ac2f15d84e2251fe06c7141e81), and
`stack.py setup` fetches and checks it (`python -m camoufox fetch official/152.0.4-beta.31`, outside the Claude desktop
app, whose AppData writes are virtualised). It installs under the user cache folder, in
camoufox/camoufox/Cache/browsers/official/152.0.4-beta.31-ed63ea51. A launch prints a harmless "selected explicitly"
RuntimeWarning. The two Mac builds of that release are pinned too (`PINNED_SHA256`: -mac.arm64.zip, -mac.x86_64.zip).
It runs on a profile folder of its own,
`<data folder>/page-profile`, apart from the board's, with its own fixed identity (a fingerprint preset of that build's
Firefox version, chosen once and saved in the profile as `identity.json`, never replaced) and `humanize=True`. One lock
for each profile folder (`profile_lock`) lets one launch use it at a time: a driver holds it from `start` to `stop`.
Camoufox is imported only when a launch starts, so the app runs and type-checks without it.

**The fallback is Playwright's own Firefox, never Chrome** (the owner, 2026-12-11). When the pinned build is not
installed, records another checksum, has no pin for this system (`build_problem`), or Camoufox fails to launch, the page
browser runs on Firefox (`firefox_launcher`): visible, on a profile folder of its own beside the Camoufox one
(`FIREFOX_PROFILE_FOLDER`), the same proxy, WebRTC off, tabs muted, the same window size, its cookies kept across
nights. The fingerprint, its identity and `humanize` are Camoufox's alone and are skipped. One INFO line at each start
names the browser and, for Firefox, why. There is no setting for it.

**Through the tunnel** (docs/PRD.md 28.14) the launch passes the tunnel's proxy and nothing else: the launch makes no
request of its own, no address or time-zone lookup (the owner, 2026-11-29: "no extra side requests to confirm
anything"). With no proxy nothing is passed.

**The identity is this machine's own** (2026-11-29): a fingerprint preset that claims another OS than the one the
browser runs on (a Mac's hardware on this Windows PC reads as a privacy-hardened browser) is replaced, once, by one for
the real OS (`identity`). Nothing else of the identity is changed.

**Two owner rules (2026-11-20).** A bot-check page is waited out with no click for up to `CHECK_WAIT_SECONDS`: "i don't
see it as getting around a block, as much as not triggering a block. We aren't doing anything other than using a
different browser with more privacy." Still there after that, it is a refusal as before (`Navigated.check` is
`stays`). A check that shows a frame, checkbox or puzzle is waited on the same way (2026-11-24: the owner's own click on
his screen, or the challenge's own script, clears many of them, and a wall that cleared is no block); nothing is clicked
or solved. And a cookie banner's accept option is clicked, once, after the page loads: "Its a new browser -
lets accept tracking" (`recipe_interact.accept_consent`), and the page browser keeps its cookies across nights, as a
person's browser does (the owner, 2026-11-29: "Keep them across nights for the page browser"; the 2026-11-24 rule that
cleared them each night is gone), so a banner accepted once does not show again."""

import asyncio
import contextlib
import contextvars
import importlib
import importlib.util
import json
import logging
import os
import platform
import random
import sys
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app import db, egress, night_log, program
from app.jobsearch.browser import code as bc
from app.jobsearch.browser import pace as browser_pace
from app.jobsearch.browser import use
from app.jobsearch.browser.recipes import interact as recipe_interact
from app.jobsearch.fetch import cloudflare, host_clock, refusal_log, time_box, traffic
from app.jobsearch.work import clock, functions, resources
from app.settings import data_dir
from app.sites import refusals

log = logging.getLogger(__name__)
PROFILE_FOLDER = "page-profile"
#: The Firefox fallback's profile, beside `PROFILE_FOLDER` (a Camoufox profile is not shared with Firefox).
FIREFOX_PROFILE_FOLDER = "page-profile-firefox"
#: The browser build every launch uses, as Camoufox's `browser=` option and `camoufox fetch` name it.
BROWSER_BUILD = "official/152.0.4-beta.31"
IDENTITY_FILE = "identity.json"
#: The SHA-256 of the pinned build's archive for each (operating system, architecture) that has one, as the install
#: folder's `version.json` records it; `stack.py` holds the same table (a test holds them equal).
PINNED_SHA256 = {
    ("windows", "x86_64"): "ed63ea51d2a07f99bacdae0f43b9ff5518bfc9ac2f15d84e2251fe06c7141e81",
    ("macos", "arm64"): "7b8d12d61de9a9fbd3ce9c034399ba5307e44f4d8951873cc53ad39d20957737",
    ("macos", "x86_64"): "4a6f02ffc1992a41306b00851fc0ef339ff555c92a547fe865690f89b58d8840",
}
#: The most seconds Camoufox gets to come up before the Firefox fallback is tried in what is left of `LAUNCH_SECONDS`.
CAMOUFOX_TRY_SECONDS = 60.0
#: Why Camoufox failed to launch in this program, once it has: every later start of the page browser (its hourly and
#: idle restarts) goes straight to Firefox rather than spend another try on it; the app's next start tries it again
#: (the owner, 2026-12-11, "why wait").
_camoufox_failed: dict[str, str] = {}
LOAD_TIMEOUT_MS = 60_000
#: How long past `LOAD_TIMEOUT_MS` a load that the browser never answers is waited for (seconds).
LOAD_GRACE_SECONDS = 15.0
#: The most seconds a launch (the browser's start) and a close may take: a browser that never comes
#: up or never goes down must not hold the profile's lock, and with it every later read, for ever.
LAUNCH_SECONDS, CLOSE_SECONDS = 120.0, 30.0
CLICK_TIMEOUT_MS = 10_000
#: How long a bot-check page may take to clear itself, with nothing clicked, and how often it is looked at.
CHECK_WAIT_SECONDS, CHECK_LOOK_SECONDS = 30.0, 2.0
#: A page this long or longer is not looked at for a bot check.
CHECK_PAGE_LIMIT = refusals.PAGE_LIMIT
SETTLE_SECONDS = 2.0
WHEEL_PIXELS = (40, 120)
WHEEL_PAUSE = (0.03, 0.12)
TYPE_DELAY_MS = (45, 130)
BLANK = "about:blank"
CLEARED, STAYS = "cleared", "stays"
#: The statuses that are a refusal when a bot check did not clear by itself; one that cleared is none.
REFUSING = (401, 403, 429)
#: What the recipe backends drop from a challenge's own first document once the wall cleared: the refusals and the 202.
CLEARED_DROPS = (*REFUSING, 202)


def gap_seconds() -> float:
    """One browser-wide gap between two page loads: drawn within `browser.pace.PAGE_GAP` (5 to 12 s, the owner,
    2026-10-16). A name of its own so a test can zero it as it zeroes `SETTLE_SECONDS`."""
    from app.jobsearch.browser import pace  # late: pace reaches the database layer, which must not load with this file

    return pace.gap().total_seconds()


def _is_main_document(tab: Any, seen: Any) -> bool:
    """A page's own document answer: a `document` that is not an embedded frame's (Playwright gives frame navigations
    the same resource type). A response that names no frame counts as the page's."""
    if str(seen.request.resource_type) != "document":
        return False
    frame, main = getattr(seen, "frame", None), getattr(tab, "main_frame", None)
    return frame is None or main is None or frame is main


def _host_of(tab: Any) -> str:
    return urlsplit(str(getattr(tab, "url", "") or "")).hostname or "unknown"


_AT_BOTTOM = ("(() => { const e = document.scrollingElement || document.documentElement; "
              "return e.scrollTop + window.innerHeight >= e.scrollHeight - 2; })()")
#: The protocol the page's own load went over (`h2`, `http/1.1`), as the browser reports it.
_NEXT_HOP = "(performance.getEntriesByType('navigation')[0] || {}).nextHopProtocol || ''"
_PAGE_TEXT = "(document.title + ' ' + (document.body ? document.body.innerText : '')).slice(0, 60000)"
_JSON_ANSWERS = ("xhr", "fetch")
_locks: dict[str, asyncio.Lock] = {}


def _same_site(a: str, b: str) -> bool:
    """Whether two hosts are of one site: the same host, or the same last two labels (a first-party answer)."""
    from app.jobsearch.fetch import polite  # here: polite is not needed to import this module

    a, b = a.lower().strip("."), b.lower().strip(".")
    if not a or not b or b == "unknown":
        return False
    return a == b or polite.platform_of(a) == polite.platform_of(b)


def profile_dir() -> Path | None:
    folder = data_dir()
    return folder / PROFILE_FOLDER if folder else None


def installed() -> bool:
    return importlib.util.find_spec("camoufox") is not None


def profile_lock(profile: Path) -> asyncio.Lock:
    """The one lock of a profile folder: only one launch uses the profile at a time."""
    return _locks.setdefault(str(profile), asyncio.Lock())


LOCK_FILE_SUFFIX = ".lock"
LOCK_LOOK_SECONDS = 0.5


class PageWouldNotLoad(bc.BrowserUnavailable):
    """A tab was opened and its page would not load (a load that timed out, no answer): counted `load_failed`,
    apart from the other ways a tab fails (`SharedBrowser.tab`)."""


class ProfileHeld(bc.BrowserUnavailable):
    """The other program (or another process) holds the page browser's profile."""


class ProfileFileLock:
    """An operating-system lock on a file beside the profile folder, so the page program and the engine, which are two
    processes, do not launch a browser on one profile together (a profile in use fails the second launch). The OS
    drops the lock when its process dies, so a lock left by a dead process never blocks (msvcrt on Windows, fcntl
    elsewhere)."""

    def __init__(self, profile: Path) -> None:
        self.path = profile.parent / (profile.name + LOCK_FILE_SUFFIX)
        self._handle: Any = None

    def _try(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        try:
            if sys.platform == "win32":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        return True

    async def acquire(self, seconds: float) -> None:
        """Take the lock, waiting up to `seconds`; `ProfileHeld` (in words) when another process still holds it."""
        loop = asyncio.get_running_loop()
        until = loop.time() + seconds
        while not self._try():
            if loop.time() >= until:
                raise ProfileHeld(f"the page browser's profile is held by the other program (the page program and the "
                                  f"engine share one profile and take turns); it was not free within {seconds:g} "
                                  "seconds")
            with clock.wait("lease"):  # the other program holds the profile
                await asyncio.sleep(min(LOCK_LOOK_SECONDS, max(until - loop.time(), 0.01)))

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            handle.close()


def _host_os() -> str:
    return {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")


def _system() -> tuple[str, str]:
    """The operating system and architecture as the Camoufox package names them."""
    machine = platform.machine().lower()
    return _host_os(), {"amd64": "x86_64", "x86": "x86_64", "aarch64": "arm64"}.get(machine, machine)


def build_problem() -> str | None:
    """Why the pinned Camoufox build cannot be used on this system, or None when it can: the package is missing, there
    is no pin for the system, the build is not installed, or it records another checksum than the pin. Reads two small
    files; no browser starts and nothing is fetched."""
    if importlib.util.find_spec("camoufox") is None:
        return "the camoufox package is not installed"
    system, machine = _system()
    pinned = PINNED_SHA256.get((system, machine))
    if pinned is None:
        return f"no Camoufox build is pinned for {system} {machine}"
    try:
        folder = importlib.import_module("camoufox.multiversion").find_installed_version(BROWSER_BUILD)
        record = json.loads((Path(folder) / "version.json").read_text(encoding="utf-8")) if folder else {}
        recorded = record.get("sha256")
    except Exception:
        recorded, folder = None, None
    if not folder:
        return f"the Camoufox build {BROWSER_BUILD} is not installed"
    if recorded != pinned:
        return f"the Camoufox build {BROWSER_BUILD} records the checksum {recorded or 'none'}, not the pinned one"
    return None


def preset_os(preset: Any) -> str | None:
    """The OS a fingerprint preset claims, by its `navigator.platform` (`windows`, `macos`, `linux`), None when it says
    none."""
    nav = preset.get("navigator") if isinstance(preset, dict) else None
    platform = str((nav or {}).get("platform") or "") if isinstance(nav, dict) else ""
    if platform.startswith("Win"):
        return "windows"
    if platform.startswith("Mac"):
        return "macos"
    if platform.startswith(("Linux", "X11")):
        return "linux"
    return None


def identity(profile: Path) -> dict:
    """The profile's fingerprint preset: read from the profile folder, or chosen for `BROWSER_BUILD`'s Firefox version
    and saved there. It claims the OS this machine runs (`_host_os`): a saved one that claims another is replaced once
    by one for the real OS, and then kept as before."""
    path = profile / IDENTITY_FILE
    if path.is_file():
        saved = json.loads(path.read_text(encoding="utf-8"))
        claimed = preset_os(saved)
        if claimed is None or claimed == _host_os():
            return saved
    version = BROWSER_BUILD.rsplit("/", 1)[-1].split(".", 1)[0]
    made = importlib.import_module("camoufox.fingerprints").get_random_preset(os=_host_os(), ff_version=version)
    if not made:
        raise bc.BrowserUnavailable(f"Camoufox has no fingerprint preset for Firefox {version} on {_host_os()}")
    profile.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(made), encoding="utf-8")
    os.replace(temp, path)
    return made


def proxy_options(proxy: str | None = None) -> dict[str, Any]:
    """The launch options the tunnel adds: the proxy, and nothing that needs a request (no exit lookup: the launch asks
    nobody anything). Nothing without a proxy."""
    proxy = egress.proxy_url() if proxy is None else proxy
    if egress.down() and not proxy:
        raise bc.BrowserUnavailable(egress.WHY_DOWN)
    if not proxy:
        return {}
    return {"proxy": {"server": proxy}}


def launch_options(proxy: str | None = None) -> dict[str, Any]:
    """`proxy_options`, and with a tunnel set WebRTC off (`block_webrtc`): it would otherwise send the PC's real address
    over UDP outside the tunnel, against "job searching goes through the VPN, all the time" (the owner, 2026-11-30,
    "Confirm these settings and correct as needed"). No request is made. The time zone stays the PC's: camoufox can
    match it to the exit only through its geoip database, which is a download (not in the package), and the launch
    asks nobody anything."""
    options = proxy_options(proxy)
    if options:
        options["block_webrtc"] = True
    return options


#: Firefox settings that keep the browser to one window of tabs, show no crash page and hold little memory (the owner,
#: 2026-11-21: "you're opening new WINDOWS on literally everything", 28 "Tab crash reporter" windows, and the PC at its
#: memory commit limit). A page opened from the anchor tab is a tab (`open_newwindow` 3, restriction 0); no tab-crashed
#: report is offered; two content processes at most; no closed-tab or session memory; a small memory cache.
FIREFOX_PREFS: dict[str, Any] = {
    "browser.link.open_newwindow": 3,
    "browser.link.open_newwindow.restriction": 0,
    "browser.tabs.closeWindowWithLastTab": False,
    "dom.disable_open_during_load": False,
    "browser.tabs.crashReporting.sendReport": False,
    "browser.crashReports.unsubmittedCheck.enabled": False,
    "browser.crashReports.unsubmittedCheck.autoSubmit2": False,
    "dom.ipc.processCount": 2,
    "browser.sessionstore.max_tabs_undo": 0,
    "browser.sessionstore.max_windows_undo": 0,
    "browser.sessionstore.resume_from_crash": False,
    "browser.cache.memory.capacity": 65536,
    # every tab is muted, later ones too, autoplay untouched (the owner, 2026-12-02)
    "media.volume_scale": "0.0",
}
#: Environment for the launched browser: the crash reporter stays on so a crash writes its minidump (and `.extra`) into
#: the profile's `minidumps` folder, but it shows no reporter window and sends nothing anywhere (`NO_REPORT`). Setting
#: `MOZ_CRASHREPORTER_DISABLE` as well turned the dump off, which is why no crash of the page browser ever named a cause
#: (root-cause verdict, item 12).
BROWSER_ENV = {"MOZ_CRASHREPORTER_NO_REPORT": "1"}
DUMP_FOLDER = "minidumps"
DUMP_WAIT_SECONDS = 3.0  # a dump is written a moment after the tab dies


def newest_dump(profile: Path | None, since: float = 0.0) -> Path | None:
    """The newest `.dmp` or `.extra` file in the profile's minidumps folder written at or after `since` (a wall-clock
    time), or None when there is none or the folder cannot be read."""
    if profile is None:
        return None
    try:
        found = [(f.stat().st_mtime, f) for f in (profile / DUMP_FOLDER).iterdir() if f.suffix in (".dmp", ".extra")]
    except OSError:
        return None
    found = [item for item in found if item[0] >= since]
    return max(found, key=lambda item: item[0])[1] if found else None


XULSTORE_FILE = "xulstore.json"
MAIN_WINDOW_DOCUMENT = "chrome://browser/content/browser.xhtml"
MAIN_WINDOW_ID = "main-window"
FALLBACK_WINDOW = (1280, 800)
FALLBACK_CHROME_HEIGHT = 86  # Camoufox 0.5.9's BROWSER_CHROME_HEIGHT, used when its module cannot be read


def window_size(preset: Any) -> tuple[int, int]:
    """The window's size: the identity's available screen (`screen.availWidth` by `availHeight`), so the window is the
    size the fingerprint claims; `FALLBACK_WINDOW` when the preset gives no usable pair."""
    screen = preset.get("screen") if isinstance(preset, dict) else None
    if not isinstance(screen, dict):
        return FALLBACK_WINDOW
    try:
        width, height = int(screen["availWidth"]), int(screen["availHeight"])
    except (TypeError, KeyError, ValueError):
        return FALLBACK_WINDOW
    return (width, height) if width > 0 and height > 0 else FALLBACK_WINDOW


def window_config(preset: Any) -> dict[str, int]:
    """The window geometry Camoufox sizes the real window from (`window.outerWidth` and the rest of its config): the
    window is the identity's available screen (`window_size`), the inner area is the outer less the browser's own chrome
    (Camoufox's `BROWSER_CHROME_HEIGHT`, so its `window-chrome` repair finds nothing to change), and nothing is larger
    than the claimed screen or the real display. Camoufox reads these only from its `config`: its `window=` option goes
    to the fingerprint generator, which a saved preset skips, and a preset holds no window of its own (found 2026-11-30,
    after 27bb0ff99 passed `window=`). Camoufox's coherence repairs still run on the result."""
    width, height = window_size(preset)
    try:
        chrome = int(importlib.import_module("camoufox.coherence").BROWSER_CHROME_HEIGHT)
    except Exception:
        chrome = FALLBACK_CHROME_HEIGHT
    try:
        bound = importlib.import_module("camoufox.utils").get_screen_cons(False)
        width = min(width, int(bound.max_width or width))
        height = min(height, int(bound.max_height or height))
    except Exception:
        pass
    return {"window.outerWidth": width, "window.outerHeight": height,
            "window.innerWidth": width, "window.innerHeight": max(height - chrome, 1)}


def forget_window(profile: Path) -> None:
    """Drops the main window's saved size and place from the profile's `xulstore.json`, so Firefox does not restore a
    window a previous run left tiny or off screen (the owner, 2026-11-30: a 514x127 window; the browser is never hidden
    or off screen). Every other entry stays. A missing or unreadable file is left alone."""
    path = profile / XULSTORE_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        document = data[MAIN_WINDOW_DOCUMENT]
        if MAIN_WINDOW_ID not in document:
            return
        del document[MAIN_WINDOW_ID]
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(temp, path)
    except (OSError, ValueError, KeyError, TypeError):
        return


def launcher(profile: Path) -> Any:
    """Camoufox on `profile`: a persistent context, visible, on `BROWSER_BUILD`, with the profile's saved identity, at
    the identity's available screen size, never at a size or place a previous run saved."""
    module = importlib.import_module("camoufox.async_api")
    preset = identity(profile)
    forget_window(profile)
    return module.AsyncCamoufox(headless=False, persistent_context=True, user_data_dir=str(profile),
                                browser=BROWSER_BUILD, fingerprint_preset=preset, humanize=True,
                                config=window_config(preset),
                                firefox_user_prefs=dict(FIREFOX_PREFS), env={**os.environ, **BROWSER_ENV},
                                **launch_options())


def firefox_options(profile: Path) -> dict[str, Any]:
    """Playwright's Firefox launch options for the page browser: visible, the page browser's tabs-not-windows and memory
    prefs, muted, WebRTC off always (not only with a tunnel: the fallback has no other guard), the tunnel's proxy alone
    and the window at the size the Camoufox identity claims (`window_size`). No fingerprint and no `humanize`: those are
    Camoufox's."""
    try:
        preset = json.loads((profile / IDENTITY_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        preset = {}
    width, height = window_size(preset)
    prefs = {**FIREFOX_PREFS, "media.peerconnection.enabled": False}
    return {"headless": False, "firefox_user_prefs": prefs, "env": {**os.environ, **BROWSER_ENV},
            "no_viewport": True, "args": ["-width", str(width), "-height", str(height)], **proxy_options()}


class FirefoxLaunch:
    """Playwright's Firefox on a persistent profile, shaped like `AsyncCamoufox`: `__aenter__` gives the browser context
    and `__aexit__` closes it and stops Playwright's driver."""

    def __init__(self, profile: Path, options: dict[str, Any]) -> None:
        self.profile, self.options = profile, options
        self._playwright: Any = None
        self._context: Any = None
        self._connection: Any = None  # the driver's connection, where `driver_process` looks for its process

    async def __aenter__(self) -> Any:
        module = importlib.import_module("playwright.async_api")
        self._playwright = await module.async_playwright().start()
        self._connection = getattr(self._playwright, "_connection", None)
        try:
            self._context = await self._playwright.firefox.launch_persistent_context(str(self.profile), **self.options)
        except BaseException:
            with contextlib.suppress(Exception):
                await self._playwright.stop()
            raise
        return self._context

    async def __aexit__(self, *exc: Any) -> None:
        try:
            if self._context is not None:
                await self._context.close()
        finally:
            if self._playwright is not None:
                await self._playwright.stop()


def firefox_launcher(profile: Path) -> Any:
    """The Firefox fallback for the Camoufox profile `profile`: its own folder beside it (`FIREFOX_PROFILE_FOLDER`),
    never a window size or place a previous run saved."""
    folder = profile.parent / FIREFOX_PROFILE_FOLDER
    options = firefox_options(profile)
    folder.mkdir(parents=True, exist_ok=True)
    forget_window(folder)
    return FirefoxLaunch(folder, options)


OPEN_TAB_MS = 10_000
STOP_SECONDS = 2.0
#: The most seconds closing a tab (or emptying the only window) gets. A tab that will not close is let go: the read
#: leaves the browser, so the hourly restart is not held back by it, and `sweep` closes the stray later.
TAB_CLOSE_SECONDS = 10.0
SCROLL_STEP_SECONDS = 10.0  # one wheel turn or one script of a scroll; a hang is a failed scroll


class RowBlocked(Exception):
    """A real click on a listing row's link stayed blocked (a site's pop-up over it) after Escape and one more try:
    the row is given up for tonight, never clicked by a script and never opened by a typed address."""


async def row_link(tab: Any, links: str, href: str) -> Any:
    """The locator of the anchor among `links` whose address is `href` (no fragment), or None when the page has none.
    It only reads the page (the addresses of the anchors); nothing is written into it."""
    found = tab.locator(links)
    addresses = await found.evaluate_all("(els) => els.map((e) => e.href || '')")
    for index, address in enumerate(addresses or []):
        if str(address).split("#")[0] == href:
            return found.nth(index)
    return None


async def real_click(tab: Any, link: Any, *, modifiers: list[str] | None = None,
                     budget_ms: int = CLICK_TIMEOUT_MS) -> None:
    """A real (trusted) mouse click on `link`, scrolled into view by the locator. When it is blocked (a marketing
    pop-up takes the pointer), Escape is pressed once, as a person closes a pop-up, and the click is tried once more;
    still blocked, `RowBlocked`. The two tries share `budget_ms`. No script ever clicks."""
    options: dict[str, Any] = {"modifiers": modifiers} if modifiers else {}
    first = max(1, budget_ms * 3 // 5)
    try:
        await link.click(timeout=first, **options)
        return
    except Exception as exc:
        log.info("a click was blocked (%s: %s); Escape once, then one more try", type(exc).__name__,
                 str(exc).splitlines()[0] if str(exc) else "")
    with contextlib.suppress(Exception):
        await tab.keyboard.press("Escape")
    try:
        await link.click(timeout=max(1, budget_ms - first), **options)
    except Exception as exc:
        raise RowBlocked(f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}") from exc


async def take_page(context: Any, busy: Any = (), anchor: Any = None) -> Any:
    """A page for one read, as a tab of the anchor's window. `anchor` is the window's one tab that stays for the
    browser's life (a blank page; never taken, never closed here): the read's page is opened from it so it lands
    beside it as a tab, not in a window of its own. With no anchor (a context just started) the blank page the context
    opened with is taken (extra blank ones are closed), else a new page. A page in `busy` (a tab another caller holds)
    is neither taken nor closed."""
    if anchor is not None:
        try:
            async with context.expect_page(timeout=OPEN_TAB_MS) as opened:
                await anchor.evaluate("window.open('about:blank')")
            return await opened.value
        except Exception as exc:  # a browser that will not open a tab from the anchor opens a page the old way
            log.info("a tab could not be opened from the anchor tab (%s: %s)", type(exc).__name__, exc)
    blanks = [p for p in list(getattr(context, "pages", None) or [])
              if str(getattr(p, "url", "")) == BLANK and p not in busy and p is not anchor]
    for stray in blanks[1:]:
        with contextlib.suppress(Exception):
            await stray.close()
    return blanks[0] if blanks else await context.new_page()


async def put_back(context: Any, page: Any, anchor: Any = None) -> None:
    """Done with a tab: its load stopped (a page still loading is not closed mid-load), then closed. The anchor is
    never closed; a page that is the context's only window (no anchor) is emptied to a blank page instead."""
    if anchor is not None and page is anchor:
        return
    with contextlib.suppress(Exception):
        await asyncio.wait_for(page.evaluate("window.stop()"), STOP_SECONDS)
    pages = list(getattr(context, "pages", None) or [])
    if anchor is None and page in pages and not [p for p in pages if p is not page]:
        await asyncio.wait_for(page.goto(BLANK), TAB_CLOSE_SECONDS)
    else:
        await asyncio.wait_for(page.close(), TAB_CLOSE_SECONDS)


def tree_bytes(rows: list[tuple[int, int, int, str]], marker: str) -> int | None:
    """The private memory of the browser started on the profile `marker` names and of all its child processes, from
    (pid, parent pid, private bytes, command line) rows; None when no such browser runs."""
    members = {pid for pid, _, _, command in rows if marker in command}
    if not members:
        return None
    grew = True
    while grew:
        grew = False
        for pid, parent, _, _ in rows:
            if parent in members and pid not in members:
                members.add(pid)
                grew = True
    return sum(size for pid, _, size, _ in rows if pid in members)


_memory_failed_at: float | None = None
MEMORY_FAIL_LOG_SECONDS = 60.0


def _memory_failure(why: str) -> None:
    """The memory reading failed: said in the log, at most once a minute, so the guard's blindness is visible."""
    global _memory_failed_at
    now = time.monotonic()
    if _memory_failed_at is None or now - _memory_failed_at >= MEMORY_FAIL_LOG_SECONDS:
        _memory_failed_at = now
        log.warning("the page browser's memory could not be read, so its size guard cannot act (%s)", why)


def browser_memory(profile: Path | None) -> int | None:
    """Private memory in bytes of the page browser (the process on `profile` and its children), or None when it cannot
    be read. Sync: it runs in an executor."""
    if profile is None:
        return None
    marker = str(profile)
    try:
        import subprocess
        if sys.platform == "win32":
            script = ("Get-CimInstance Win32_Process -Filter \"Name='camoufox.exe' OR Name='firefox.exe'\" | "
                      "Select-Object ProcessId,ParentProcessId,PrivatePageCount,CommandLine | ConvertTo-Json -Compress")
            done = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                                  timeout=20, creationflags=0x08000000, check=False)
            if done.returncode != 0:
                _memory_failure(f"PowerShell exited {done.returncode}: {(done.stderr or '').strip()[:200]}")
                return None
            rows = json.loads(done.stdout or "[]")
            rows = [rows] if isinstance(rows, dict) else rows
            return tree_bytes([(int(r["ProcessId"]), int(r["ParentProcessId"]), int(r["PrivatePageCount"] or 0),
                                str(r.get("CommandLine") or "")) for r in rows], marker)
        done = subprocess.run(["ps", "-axo", "pid=,ppid=,rss=,args="], capture_output=True, text=True, timeout=20,
                              check=False)
        found = []
        for line in done.stdout.splitlines():
            parts = line.split(None, 3)
            if len(parts) == 4 and parts[0].isdigit():
                found.append((int(parts[0]), int(parts[1]), int(parts[2]) * 1024, parts[3]))
        if done.returncode != 0:
            _memory_failure(f"ps exited {done.returncode}: {(done.stderr or '').strip()[:200]}")
            return None
        return tree_bytes(found, marker)
    except Exception as exc:  # a timeout or a program that would not run
        _memory_failure(f"{type(exc).__name__}: {exc}")
        return None


@dataclass
class Answer:
    """One network response the page had: its status, address, kind (`xhr`, `fetch`, `document`...) and, for a JSON
    answer when bodies were asked for, its text."""

    status: int
    url: str
    kind: str
    text: str | None = None


@dataclass
class Navigated:
    """What an address answered: the document's status (0 when none was seen), the address the tab ended on, the
    page's responses in order, whether a bot check was met (`cleared` by itself, or `stays`: a refusal) and whether a
    cookie banner was accepted."""

    status: int
    url: str
    answers: list[Answer] = field(default_factory=list)
    check: str | None = None
    consent: bool = False

    @property
    def settled_status(self) -> int:
        """The status once a bot check that cleared by itself is no refusal: 0 for a refusing status over a check
        that cleared (CLAUDE.md, 2026-11-20), else the status as it was."""
        return 0 if self.check == CLEARED and self.status in REFUSING else self.status


#: What each tab is doing against the browser right now (a name given where the call is made), so a crash can say which
#: call it died under. Keyed by the tab's id; set and cleared by `running`.
_RUNNING: dict[int, str] = {}


@contextlib.contextmanager
def running(tab: Any, name: str) -> Iterator[None]:
    """`name` is what `tab` is doing (a load, an evaluate) for as long as the block runs."""
    key = id(tab)
    before = _RUNNING.get(key)
    _RUNNING[key] = name
    try:
        yield
    finally:
        if before is None:
            _RUNNING.pop(key, None)
        else:
            _RUNNING[key] = before


class _Evaluator:
    """A page seen as the `tools.call("Runtime.evaluate", ...)` the banner code speaks."""

    def __init__(self, page: Any) -> None:
        self.page = page

    async def call(self, method: str, params: dict, sid: str) -> dict:
        try:
            return {"result": {"value": await self.page.evaluate(params["expression"])}}
        except Exception as exc:
            raise bc.BrowserUnavailable(f"the page could not be asked: {exc}") from exc


#: what Playwright says when the tab's process died under a call (the crash event may come after the error)
_TAB_DIED = ("target crashed", "page crashed", "target page, context or browser has been closed",
             "page has been closed", "page was closed", "context has been closed", "browser has been closed")


def _says_tab_died(exc: BaseException | None) -> bool:
    """True when the error, or one it was raised from, says the target crashed or was closed under the call."""
    seen = 0
    while exc is not None and seen < 5:
        if any(text in str(exc).lower() for text in _TAB_DIED):
            return True
        exc, seen = exc.__cause__, seen + 1
    return False


def driver_process(launch: Any) -> Any:
    """The Playwright driver's process (node) behind a launch, None when it cannot be found: it is the one the browser's
    window hangs from, and it outlived the window on 2026-11-25 when a close was let go (private attributes of
    Playwright, read defensively)."""
    return getattr(getattr(getattr(launch, "_connection", None), "_transport", None), "_proc", None)


def _kill_tree(pid: int) -> None:
    if sys.platform == "win32":
        import subprocess

        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=15,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)
    else:
        os.kill(pid, 9)


async def end_driver(proc: Any) -> bool:
    """End the driver's process and the browser under it when it is still running. The process object itself says so
    (never a bare pid, which may have been reused). True when it was running."""
    if proc is None or getattr(proc, "returncode", 0) is not None:
        return False
    with contextlib.suppress(Exception):
        await asyncio.get_running_loop().run_in_executor(None, functions.carrying(_kill_tree, proc.pid))
    with contextlib.suppress(Exception):
        if proc.returncode is None:
            proc.kill()
    return True


#: A document's own answers that are the site's, never an unloadable page: a refusal, or a posting that is gone.
SITE_ANSWERS = (401, 403, 404, 410, 429, 451)


class PageDriver:
    """A Camoufox profile as a page driver. `launch` (tests replace it) returns the object whose `__aenter__` gives the
    browser context and whose `__aexit__` closes it."""

    def __init__(self, profile: Path | None = None) -> None:
        self.profile = profile or profile_dir()
        #: the Camoufox profile, kept when the Firefox fallback moves `profile` to its own folder
        self._base_profile: Path | None = None
        #: which browser the last start used, and why it is Firefox when it is
        self.browser_name = "Camoufox"
        self.fallback_why: str | None = None
        self._launch: Any = None
        self._proc: Any = None  # the Playwright driver's process (`driver_process`)
        self.context: Any = None
        self._lock: asyncio.Lock | None = None
        self._file_lock: ProfileFileLock | None = None
        self._seen: dict[Any, list[Any]] = {}
        self._busy: set[Any] = set()
        self._listened: set[Any] = set()
        self._anchor: Any = None
        self._crashed: set[Any] = set()
        self._reports: set[Any] = set()  # the tasks that look for a crash's dump (kept so they are not dropped)
        #: one hand-out at a time: Playwright's new-page event names no opener, so two callers asking at once could
        #: each be given the other's tab
        self._handout = asyncio.Lock()
        #: per tab: (host, monotonic time of its last goto), for the crash line
        self._went: dict[Any, tuple[str, float]] = {}
        #: per tab: the function (and item accumulator) captured when the tab was held, kept after the hold ends so an
        #: answer that arrives late is still credited to it (`work/resources.py`)
        self._tags: night_log.Bounded = night_log.Bounded(256)
        #: the browser's memory at the last look (`SharedBrowser`), None when never read
        self.last_memory: int | None = None
        #: a tab crashed: its content process is dead and the window may still hold its tabs, so the browser is
        #: started again between reads (`SharedBrowser._enter`)
        self.crashed = False
        #: the driver itself closed the browser (`stop`): a read stopped by that is not a crash
        self._stopped = False

    def _tag(self, page: Any) -> None:
        """Remember what the task that holds this tab is doing (its function and its item), for the answers its tab
        receives, which come on the browser's own callbacks and not in this task."""
        frame = functions.FRAME.get()
        self._tags[page] = [functions.current(), frame.acc if frame is not None else None, "unknown"]

    def _keep(self, page: Any, response: Any) -> None:
        tag = self._tags.get(page) or (functions.OTHER, None)
        late = page not in self._seen
        if (kept := self._seen.get(page)) is not None:  # a late answer of a page already left is not kept for reading
            kept.append(response)
        # ... but its bytes were downloaded: they are counted, as a late answer, to the function the tab was held for
        task = asyncio.ensure_future(self._count_bytes(response, tag[0], tag[1], self._host_for(page), late))
        self._reports.add(task)
        task.add_done_callback(self._reports.discard)

    def _host_for(self, page: Any) -> str:
        went = self._went.get(page)
        if went:
            return went[0]
        tag = self._tags.get(page)
        return tag[2] if tag else "unknown"

    def _failed(self, page: Any) -> None:
        """A request of the tab failed (blocked, aborted, no answer): counted, to the tab's function."""
        resources.page_failed((self._tags.get(page) or [functions.OTHER])[0])

    @staticmethod
    async def _count_bytes(response: Any, function: str = functions.OTHER, acc: Any = None, host: str = "unknown",
                           late: bool = False) -> None:
        """The bytes an answer took on the wire, for the night's downloads (`traffic`): the browser's own count of its
        body and headers, else its Content-Length; nothing when it says neither (counted as unsized)."""
        with contextlib.suppress(Exception):
            try:
                rtype = getattr(response.request, "resource_type", None)
                theirs = urlsplit(str(getattr(response, "url", "") or "")).hostname or ""
            except Exception:
                rtype, theirs = None, ""
            first_party = _same_site(theirs, host)
            try:
                sizes = await response.request.sizes()
                down = int(sizes["responseBodySize"]) + int(sizes["responseHeadersSize"])
                up = int(sizes.get("requestBodySize", 0)) + int(sizes.get("requestHeadersSize", 0))
            except Exception:
                down = int((response.headers or {}).get("content-length") or 0)
                up = 0
                if not down:
                    resources.page_unsized(function)
            traffic.page_bytes(down)
            resources.page_response(function, theirs or host, first_party, rtype, down, up, late=late, acc=acc)

    def launch(self) -> Any:
        if self.profile is None:
            raise bc.BrowserUnavailable("the app has no data folder to keep the page browser's profile in")
        if self._base_profile is not None:
            self.profile = self._base_profile
        self.browser_name, self.fallback_why = "Camoufox", None
        why = build_problem()
        if why is None and (earlier := _camoufox_failed.get("why")):
            why = f"{earlier}, earlier in this run; Camoufox is tried again when the app next starts"
        if why is None:
            proxy_options()  # a tunnel that is down refuses here, before either browser is tried
            try:
                return launcher(self.profile)
            except Exception as exc:
                why = _camoufox_failed["why"] = f"Camoufox could not be set up ({type(exc).__name__}: {exc})"
        return self._firefox(why)

    def _firefox(self, why: str) -> Any:
        """The Firefox fallback, for `why`."""
        if self._base_profile is None:
            self._base_profile = self.profile
        assert self._base_profile is not None
        self.browser_name, self.fallback_why = "Firefox", why
        launch = firefox_launcher(self._base_profile)
        self.profile = launch.profile
        return launch

    async def start(self) -> None:
        if self.profile is None:
            raise bc.BrowserUnavailable("the app has no data folder to keep the page browser's profile in")
        base = self._base_profile or self.profile  # a fallback moved self.profile; the base is what launches share
        lock = profile_lock(base)
        try:  # another launch in this program may hold the profile for as long as its browser stays open
            with clock.wait("lease"):
                await asyncio.wait_for(lock.acquire(), LAUNCH_SECONDS)
        except TimeoutError as exc:
            raise bc.BrowserUnavailable(
                f"the page browser's profile was not free within {LAUNCH_SECONDS:g} seconds (another read holds it)"
            ) from exc
        self._lock = lock
        try:
            self._file_lock = ProfileFileLock(base)
            await self._file_lock.acquire(LAUNCH_SECONDS)
            await asyncio.wait_for(self._open(), LAUNCH_SECONDS)
        except BaseException as exc:
            launch, self._launch, self.context = self._launch, None, None
            proc, self._proc = self._proc or driver_process(launch), None
            if launch is not None:  # a browser half up is closed before the profile is let go
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await self._close_launch(launch, proc, "a launch that failed")
            self._release()
            # Which program and which profile, so a launch that fails because the other program holds the profile can
            # be told from one that fails alone.
            log.warning("the page browser (Camoufox) did not start in the %s program (profile %s): %s: %s",
                        program.PROGRAM, self.profile, type(exc).__name__, exc)
            if isinstance(exc, TimeoutError):
                raise bc.BrowserUnavailable(
                    f"the page browser (Camoufox) did not start within {LAUNCH_SECONDS:g} seconds") from exc
            if not isinstance(exc, Exception) or isinstance(exc, bc.BrowserUnavailable):
                raise
            raise bc.BrowserUnavailable(f"the page browser (Camoufox) could not be started: {exc}") from exc

    async def _open(self) -> None:
        self._stopped = False
        loop = asyncio.get_running_loop()
        self._launch = await loop.run_in_executor(None, functions.carrying(self.launch))
        if self.browser_name == "Camoufox" and getattr(self.launch, "__func__", None) is PageDriver.launch:
            try:
                self.context = await asyncio.wait_for(self._launch.__aenter__(), CAMOUFOX_TRY_SECONDS)
            except Exception as exc:  # Camoufox would not come up: Playwright's Firefox, never Chrome
                failed, self._launch = self._launch, None
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await self._close_launch(failed, driver_process(failed), "a Camoufox launch that failed")
                why = _camoufox_failed["why"] = f"Camoufox failed to launch ({type(exc).__name__}: {exc})"
                self._launch = await loop.run_in_executor(None, functions.carrying(self._firefox, why))
                self.context = await self._launch.__aenter__()
        else:
            self.context = await self._launch.__aenter__()
        self._proc = driver_process(self._launch)
        if self.fallback_why:
            log.info("the page browser runs on Firefox, not Camoufox: %s (program=%s)", self.fallback_why,
                     program.PROGRAM)
        else:
            log.info("the page browser runs on %s (program=%s)", self.browser_name, program.PROGRAM)

    async def _close_launch(self, launch: Any, proc: Any, why: str) -> None:
        """Close a launched browser, once, and say how it went (one INFO line each time). A browser that will not close
        within `CLOSE_SECONDS`, or fails to, is let go with its driver ended, so no window or node process is left."""
        how = "closed"
        try:
            await asyncio.wait_for(launch.__aexit__(None, None, None), CLOSE_SECONDS)
        except TimeoutError:
            how = f"did not close within {CLOSE_SECONDS:g} seconds and was let go"
        except asyncio.CancelledError:
            how = "was let go when its close was cancelled"
            raise
        except Exception as exc:
            how = f"did not close cleanly ({type(exc).__name__}: {exc}) and was let go"
        finally:
            ended = await asyncio.shield(end_driver(proc))
            log.info("the page browser %s (%s; program=%s)%s", how, why, program.PROGRAM,
                     "; its driver process was still running and was ended" if ended else "")

    def _release(self) -> None:
        file_lock, self._file_lock = self._file_lock, None
        if file_lock is not None:
            file_lock.release()
        lock, self._lock = self._lock, None
        if lock is not None and lock.locked():
            lock.release()

    async def stop(self, why: str = "stopped") -> None:
        self._stopped = True
        launch, self._launch, self.context = self._launch, None, None
        proc, self._proc = self._proc or driver_process(launch), None
        self._listened.clear()
        self._anchor = None
        try:
            if launch is not None:  # a browser that will not close is let go: the profile's lock must not wait on it
                await self._close_launch(launch, proc, why)
        finally:
            self._release()

    def _anchor_tab(self) -> Any:
        """The window's one tab kept for the browser's life: the blank page the context opened with."""
        anchor = self._anchor
        if anchor is not None and getattr(anchor, "is_closed", lambda: False)():
            anchor = self._anchor = None
        if anchor is None:
            blanks = [p for p in list(getattr(self.context, "pages", None) or [])
                      if str(getattr(p, "url", "")) == BLANK and p not in self._busy]
            if blanks:
                anchor = self._anchor = blanks[0]
        return anchor

    def _crash(self, page: Any) -> None:
        """A tab's content process died: its tab is closed (no crash page is left in the window) and its read fails."""
        self._crashed.add(page)
        self.crashed = True
        host, went_at = self._went.get(page, ("unknown", None))
        since = f"{time.monotonic() - went_at:.1f}s" if went_at is not None else "no load yet"
        memory = f"{self.last_memory / 1024 ** 3:.1f} GB" if self.last_memory is not None else "unknown"
        log.warning("a tab of the page browser crashed (program=%s); it is closed: host=%s, since its goto=%s, "
                    "tabs held=%d, call=%s, browser memory=%s", program.PROGRAM, host, since, len(self._busy),
                    _RUNNING.get(id(page), "none"), memory)
        traffic.say("browser.crash", warn=True, program=program.PROGRAM, host=host, since_goto=since,
                    tabs=len(self._busy), call=_RUNNING.get(id(page), "none"), memory=memory)
        with contextlib.suppress(Exception):
            loop = asyncio.get_running_loop()
            loop.create_task(self._close_crashed(page))
            self._reports.add(task := loop.create_task(self._report_dump(time.time() - 1.0)))
            task.add_done_callback(self._reports.discard)

    async def _report_dump(self, since: float) -> None:
        """Say where the crash's minidump is, when one appeared (a crash that left none is said too)."""
        with contextlib.suppress(Exception):
            await asyncio.sleep(DUMP_WAIT_SECONDS)
            found = newest_dump(self.profile, since)
            if found is not None:
                log.warning("the page browser's crash left a dump: %s", found)
            else:
                log.warning("the page browser's crash left no dump in %s", (self.profile or Path()) / DUMP_FOLDER)

    @staticmethod
    async def _close_crashed(page: Any) -> None:
        with contextlib.suppress(Exception):
            await page.close()

    @contextlib.asynccontextmanager
    async def tab(self) -> AsyncIterator[Any]:
        if self.context is None:
            raise bc.BrowserUnavailable("the page browser (Camoufox) is not started")
        try:
            async with self._handout:
                page = await take_page(self.context, self._busy, self._anchor_tab())
                self._busy.add(page)
        except Exception as exc:
            raise bc.BrowserUnavailable(f"a tab of the page browser would not open: {exc}") from exc
        async with self._hold(page):
            yield page

    @contextlib.asynccontextmanager
    async def _hold(self, page: Any) -> AsyncIterator[Any]:
        """A page already in `_busy` held for a read: its responses and crash noted, and put back when the read is
        done."""
        try:  # the setup is inside the try that releases the page: a failure there leaves nothing marked busy
            self._seen.setdefault(page, [])
            self._tag(page)  # in this task's context: the function and the item the tab is held for
            if page not in self._listened:
                self._listened.add(page)
                page.on("response", lambda response, page=page: self._keep(page, response))
                page.on("requestfailed", lambda *_, page=page: self._failed(page))
                page.on("crash", lambda *_, page=page: self._crash(page))
            try:
                yield page
            except Exception as exc:  # a read that dies with its tab fails as the page's crash, not the browser's
                if page not in self._crashed and not self._stopped and _says_tab_died(exc):
                    self._crash(page)  # Playwright's error came before the page's "crash" event
                if page in self._crashed and not isinstance(exc, bc.PageCrashed):
                    raise bc.PageCrashed("a tab of the page browser crashed") from exc
                raise
            if page in self._crashed:
                raise bc.PageCrashed("a tab of the page browser crashed")
        finally:
            self._seen.pop(page, None)
            self._went.pop(page, None)
            _RUNNING.pop(id(page), None)
            self._busy.discard(page)
            crashed = page in self._crashed
            self._crashed.discard(page)
            self._listened.discard(page)
            if not crashed:
                with contextlib.suppress(Exception):
                    await asyncio.shield(put_back(self.context, page, self._anchor))

    @contextlib.asynccontextmanager
    async def background(self, opener: Any, links: str, href: str) -> AsyncIterator[Any]:
        """A tab opened the way a person opens one from a list: the control key held, the listing row's own link
        clicked, so the page opens in a background tab of the same window (the owner, 2026-11-24: "i control click
        through the list to open all the tabs"). `opener` is the page that shows the list, `links` the selector of its
        posting anchors, `href` the address of the one to open. Yields the new tab, held like any other (`_hold`), or
        None when the click opened none (no such link on the page, or a link the page handles itself): the caller
        then clicks the row in the listing's own tab (`click_row`); an address is never typed (the owner,
        2026-11-30)."""
        page = await self._ctrl_click(opener, links, href)
        if page is None:
            yield None
            return
        async with self._hold(page):
            yield page

    async def _ctrl_click(self, opener: Any, links: str, href: str) -> Any:
        if self.context is None:
            raise bc.BrowserUnavailable("the page browser (Camoufox) is not started")
        context = self.context
        try:
            link = await row_link(opener, links, href)
        except Exception as exc:
            log.info("a listing row's link could not be found (%s: %s)", type(exc).__name__, exc)
            return None
        if link is None:
            return None
        fresh: list[Any] = []
        frame = functions.FRAME.get()
        held = [functions.current(), frame.acc if frame is not None else None, _host_of(opener)]

        def early(page: Any) -> None:  # at the page's creation, so its first answers are heard
            fresh.append(page)
            self._busy.add(page)
            self._seen[page] = []
            # the browser's callback is not in this task: the tag was taken before the click
            self._tags[page] = list(held)
            self._listened.add(page)
            page.on("response", lambda response, page=page: self._keep(page, response))
            page.on("requestfailed", lambda *_, page=page: self._failed(page))
            page.on("crash", lambda *_, page=page: self._crash(page))

        try:
            async with self._handout:
                context.on("page", early)
                try:
                    async with context.expect_page(timeout=OPEN_TAB_MS) as opened:
                        await real_click(opener, link, modifiers=["Control"], budget_ms=OPEN_TAB_MS)
                    page = await opened.value
                finally:
                    context.remove_listener("page", early)
        except Exception as exc:
            log.info("a control-click on a listing row opened no tab (%s: %s)", type(exc).__name__, exc)
            for stray in fresh:
                self._forget(stray)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(stray.close(), STOP_SECONDS)
            if isinstance(exc, RowBlocked):
                raise
            return None
        if page not in fresh:  # the event did not name it first: held all the same
            early(page)
        return page

    def _forget(self, page: Any) -> None:
        self._busy.discard(page)
        self._seen.pop(page, None)
        self._listened.discard(page)

    async def sweep(self) -> int:
        """Between reads (no tab in use): close every tab that is neither the anchor nor held, the orphans a failed
        close leaves. Returns how many were closed; with no anchor nothing is closed."""
        anchor = self._anchor_tab()
        if self.context is None or anchor is None:
            return 0
        closed = 0
        for page in list(getattr(self.context, "pages", None) or []):
            if page is anchor or page in self._busy:
                continue
            try:
                await asyncio.wait_for(page.close(), STOP_SECONDS)
                closed += 1
            except Exception as exc:
                log.info("a stray tab of the page browser would not close (%s: %s)", type(exc).__name__, exc)
        if closed:
            log.warning("%d stray tab(s) of the page browser were closed (program=%s)", closed, program.PROGRAM)
        return closed

    async def _check_shown(self, tab: Any) -> bool:
        try:
            with running(tab, "bot-check look (page text)"):
                text = str(await tab.evaluate(_PAGE_TEXT) or "").lower()
        except Exception:
            return False
        text = " ".join(text.split())
        return len(text) < CHECK_PAGE_LIMIT and any(w in text for w in refusals.CHALLENGE_WORDS)

    async def _wait_out_check(self, tab: Any, status: int = 0) -> str | None:
        """None: no bot check. Otherwise the check is waited out with nothing clicked, whether it shows a frame, a
        checkbox or only words (the owner, 2026-11-24: walls "i helped you click through" and ones that clear by
        themselves were counted as blocks): `cleared` as soon as it is gone, within `CHECK_WAIT_SECONDS`, and `stays`
        (a refusal) only when it is still there at the end. A 202 whose page holds no text yet is a challenge not yet
        drawn, and is waited on the same way. Each decision is logged: the path, the outcome and the seconds waited."""
        shown = await self._check_shown(tab)
        if not shown and status == 202:
            shown = await self._body_empty(tab)
        if not shown:
            return None
        waited = 0.0
        while waited < CHECK_WAIT_SECONDS:
            with clock.wait("bot_wait"):
                await bc.sleep(CHECK_LOOK_SECONDS)
            waited += CHECK_LOOK_SECONDS
            if not await self._check_shown(tab) and not (status == 202 and await self._body_empty(tab)):
                log.info("bot check (camoufox): cleared after %.0f s at %s", waited, _host_of(tab))
                return CLEARED
        log.info("bot check (camoufox): still shown after %.0f s at %s", waited, _host_of(tab))
        return STAYS

    async def _body_empty(self, tab: Any) -> bool:
        try:
            with running(tab, "bot-check look (empty body)"):
                return not str(await tab.evaluate(_PAGE_TEXT) or "").strip()
        except Exception:
            return False

    async def navigate(self, tab: Any, url: str, *, bodies: bool = False) -> Navigated:
        self._seen[tab] = []
        self._went[tab] = (urlsplit(url).hostname or "unknown", time.monotonic())
        if tag := self._tags.get(tab):
            tag[2] = self._went[tab][0]
        blank = url.strip().lower().startswith("about:")  # an about:blank is no page load (counted apart)
        if blank:
            resources.page_load(blank=True)
        else:
            db.outside_transaction(f"a page load of {urlsplit(url).hostname or 'a page'}")
            refusal_log.sent(urlsplit(url).hostname or "")
            traffic.page_load(urlsplit(url).hostname)
        began, via = time.monotonic(), urlsplit(url).hostname or ""
        try:
            with running(tab, "goto"):
                # the load ends at its own limit even when the browser never answers its own timeout
                response = await asyncio.wait_for(tab.goto(url, wait_until="load", timeout=LOAD_TIMEOUT_MS),
                                                  LOAD_TIMEOUT_MS / 1000 + LOAD_GRACE_SECONDS)
        except Exception as exc:
            if not blank:
                traffic.request_failed(via, traffic.PAGE)
            raise self._no_load(tab, exc) from exc
        if not blank:
            traffic.request_answered(via, int(response.status) if response is not None else 0,
                                     (time.monotonic() - began) * 1000, traffic.PAGE)
        if response is not None:  # the page's own answer: its headers say whether the host is behind Cloudflare
            await cloudflare.record(urlsplit(str(getattr(response, "url", None) or url)).hostname,
                                    getattr(response, "headers", None))
        return await self._look(tab, int(response.status) if response is not None else 0, bodies,
                                getattr(response, "headers", None))

    def _no_load(self, tab: Any, exc: BaseException) -> bc.BrowserUnavailable:
        """What a load that failed raises. A page that could not be loaded at all (the load's own time out or a
        network-level load error) is `PageUnloadable`: it counts like a site that is down, with no try used. The
        refusal comes first: a document that answered 401, 403, 404, 410, 429 or 451 (`SITE_ANSWERS`) before the load
        failed is the site's answer, so it stays the plain failure it was.
        A crashed or closed tab and the tunnel's own errors are none of it."""
        message = f"a page of the page browser would not load: {str(exc) or 'timed out'}"
        refused = any(_is_main_document(tab, seen) and int(seen.status or 0) in SITE_ANSWERS
                      for seen in list(self._seen.get(tab, [])))
        no_load = (isinstance(exc, TimeoutError) and not _says_tab_died(exc)) or (
            browser_pace.unloadable_text(str(exc)) and not _says_tab_died(exc))
        if no_load and not refused:
            return bc.PageUnloadable(message)
        return PageWouldNotLoad(message)

    async def loaded(self, tab: Any) -> None:
        """A tab opened in the background by a control-click (`background`): its load waited for, nothing more. The
        visit waits for it in its job system's turn, since the click is what started the load (PRD 28.18)."""
        counted = tab in self._went  # `arrive` calls this again for a tab the visit already waited for: one request
        self._went[tab] = (_host_of(tab), time.monotonic())
        if tag := self._tags.get(tab):
            tag[2] = self._went[tab][0]
        # a control-click load is a request like any other: counted for the pace check and the refusal's request number,
        # once for each tab, and for no made-up host (a tab with no address yet)
        if not counted and self._went[tab][0] != "unknown":
            refusal_log.sent(self._went[tab][0])
            traffic.page_load(self._went[tab][0])
        try:
            with running(tab, "load"):
                await asyncio.wait_for(tab.wait_for_load_state("load", timeout=LOAD_TIMEOUT_MS),
                                       LOAD_TIMEOUT_MS / 1000 + LOAD_GRACE_SECONDS)
        except Exception as exc:
            traffic.request_failed(self._went[tab][0], traffic.PAGE)
            raise self._no_load(tab, exc) from exc
        traffic.meter.done(self._went[tab][0], traffic.PAGE)

    async def arrive(self, tab: Any) -> Navigated:
        """A tab opened in the background by a control-click (`background`): its load waited for (at once, when
        `loaded` has), then the same look a load gets (a bot check waited out, a cookie banner accepted)."""
        await self.loaded(tab)
        status = 0
        for seen in list(self._seen.get(tab, [])):  # the document's own answer: the last one that is no redirect
            if _is_main_document(tab, seen) and not 300 <= int(seen.status or 0) < 400:
                status = int(seen.status or 0)
        return await self._look(tab, status)

    async def show(self, tab: Any) -> None:
        """A background tab brought to the front to be read, as a person switches to it."""
        with contextlib.suppress(Exception):
            await tab.bring_to_front()

    async def _request_facts(self, tab: Any) -> refusal_log.Facts | None:
        """What the page load that was refused looked like, for its log record (headers as the browser sent them, the
        protocol the connection used, the kind of read). Log only; None when the browser cannot say."""
        try:
            document = None
            for seen in list(self._seen.get(tab, [])):
                if _is_main_document(tab, seen):
                    document = seen
            if document is None:
                return None
            headers = await asyncio.wait_for(document.request.all_headers(), STOP_SECONDS)
            protocol = None
            with contextlib.suppress(Exception):
                protocol = await asyncio.wait_for(tab.evaluate(_NEXT_HOP), STOP_SECONDS)
            return refusal_log.Facts(list(headers.items()), protocol or None, None, refusal_log.KIND.get() or "page")
        except Exception:
            return None

    async def _look(self, tab: Any, status: int, bodies: bool = False, headers: Any = None) -> Navigated:
        await bc.sleep(SETTLE_SECONDS)
        check = await self._wait_out_check(tab, status)
        # a bot check that cleared by itself is no refusal: no refusal line for the 403 or 429 it came with (2.58.5)
        if check == STAYS or (status in (403, 429) and check != CLEARED):
            refusal_log.refused(urlsplit(str(tab.url)).hostname or "",
                                refusal_log.BOT_CHECK if check == STAYS else status,
                                (headers or {}).get("retry-after"), facts=await self._request_facts(tab))
        accepted = False
        if check != STAYS:
            accepted = await recipe_interact.accept_consent(_Evaluator(tab), "")
        answers = []
        for seen in list(self._seen.get(tab, [])):
            kind = str(seen.request.resource_type)
            text = await self._text(seen) if bodies and kind in _JSON_ANSWERS else None
            answers.append(Answer(int(seen.status or 0), str(seen.url), kind, text))
        return Navigated(status, str(tab.url), answers, check, accepted)

    @staticmethod
    async def _text(answer: Any) -> str | None:
        if answer.status != 200:
            return None
        try:
            return await answer.text()  # Playwright decodes it as UTF-8
        except Exception:  # an answer the browser no longer holds, or one that is not text (a gzip or binary body)
            return None

    async def evaluate(self, tab: Any, expression: str) -> Any:
        try:
            return await tab.evaluate(expression)
        except Exception as exc:
            raise bc.BrowserUnavailable(f"the page could not be asked: {exc}") from exc

    async def snapshot(self, tab: Any) -> recipe_interact.Snapshot | None:
        try:
            return recipe_interact.Snapshot(str(tab.url), (await tab.content())[:recipe_interact.HTML_MAX])
        except Exception:
            return None

    async def scroll(self, tab: Any, fraction: float, rng: random.Random | None = None) -> bool:
        """The page scrolled down by `fraction` of the window's height with the mouse wheel, in small turns with short
        pauses; true when the page is then at its bottom."""
        rng = rng or random.Random()
        try:
            with running(tab, "scroll"):
                height = await asyncio.wait_for(tab.evaluate("window.innerHeight"), SCROLL_STEP_SECONDS)
                left = float(height or 0) * fraction
            while left > 0:
                turn = min(left, float(rng.randint(*WHEEL_PIXELS)))
                await asyncio.wait_for(tab.mouse.wheel(0, turn), SCROLL_STEP_SECONDS)
                left -= turn
                await bc.sleep(rng.uniform(*WHEEL_PAUSE))
            return bool(await asyncio.wait_for(tab.evaluate(_AT_BOTTOM), SCROLL_STEP_SECONDS) is True)
        except Exception as exc:
            raise bc.BrowserUnavailable(f"the page could not be scrolled: {exc}") from exc

    async def settle(self, tab: Any) -> tuple[str | None, bool]:
        """After a click that may have loaded a page: the same look a load gets, a bot check waited out (or `stays`, a
        refusal) and a cookie banner accepted once. Returns (the check, whether a banner was accepted)."""
        await bc.sleep(SETTLE_SECONDS)
        check = await self._wait_out_check(tab)
        accepted = False
        if check != STAYS:
            accepted = await recipe_interact.accept_consent(_Evaluator(tab), "")
        return check, accepted

    async def type_text(self, tab: Any, selector: str, text: str, rng: random.Random | None = None) -> bool:
        """`text` typed into the first element `selector` matches (scrolled into view and focused, never clicked), key
        by key with short pauses; False when nothing matches."""
        rng = rng or random.Random()
        if not await tab.locator(selector).count():
            return False
        field = tab.locator(selector).first
        # Not a click on the box: in this build (humanize on) a click on a site's search box timed out live on 19 of 20
        # career sites though the box was found (2026-11-29). Scroll it into view, focus it, type with a person's delay.
        await field.scroll_into_view_if_needed(timeout=CLICK_TIMEOUT_MS)
        await field.focus(timeout=CLICK_TIMEOUT_MS)
        await field.fill("")
        await field.press_sequentially(text, delay=rng.randint(*TYPE_DELAY_MS))
        return True

    async def responses(self, tab: Any) -> list[Answer]:
        """The network responses the tab has had since it was last loaded by `navigate`, in order (no bodies)."""
        return [Answer(int(seen.status or 0), str(seen.url), str(seen.request.resource_type))
                for seen in list(self._seen.get(tab, []))]

    async def click_row(self, tab: Any, links: str, href: str) -> bool:
        """A real click, in `tab`, on the listing row whose link goes to `href` (a plain click: the page loads in this
        tab, and Back returns). False when the row is not on the page; `RowBlocked` when a pop-up keeps the click off
        it after Escape and one more try. Nothing is written into the page."""
        link = await row_link(tab, links, href)
        if link is None:
            return False
        await real_click(tab, link)
        return True

    async def click_nth(self, tab: Any, selector: str, index: int) -> bool:
        """A real click on the `index`th element `selector` matches (as a page read counted them); False when there is
        none. A blocked click is retried once after Escape, then `RowBlocked`."""
        if index < 0 or index >= await tab.locator(selector).count():
            return False
        await real_click(tab, tab.locator(selector).nth(index))
        return True

    async def click(self, tab: Any, selector: str) -> bool:
        """A real click on the first element `selector` matches; False when nothing matches. A blocked click is
        retried once after Escape, then `RowBlocked` (never a script click)."""
        if not await tab.locator(selector).count():
            return False
        await real_click(tab, tab.locator(selector).first)
        return True


#: How long the shared browser stays open with no tab in use, before it is closed: the engine's (it does the night's
#: reads); the page program's go checks let the profile go after `PAGE_IDLE_SECONDS` so the engine can launch on it.
#: A property of the program, not a setting.
IDLE_SECONDS = 300.0
PAGE_IDLE_SECONDS = 10.0
#: The browser is started again, between reads, when its processes hold more private memory than this. Measured
#: 2026-11-21: one browser left open for hours held 13.9 GB in 27 processes and the PC reached its commit limit; a
#: window with a few tabs needs about 1 GB, so 3 GB is generous. A property of the program, not a setting.
MEMORY_LIMIT_BYTES = 3 * 1024 ** 3
MEMORY_LOOK_SECONDS = 30.0
#: A browser that was over the limit is let stay open when its memory is known and under this fraction of it.
MEMORY_CLEAR_FRACTION = 0.8
DRAIN_LOOK_SECONDS = 0.25
#: The browser is started again, between reads, once it has been up this long: the crashes of 2026-11-21 came from one
#: browser left open nearly five hours. A property of the program, not a setting.
MAX_AGE_SECONDS = 60 * 60.0
#: How long a read that asks for it waits for its host's one tab (seconds), set around a session's read with
#: `host_wait`. A read of a session must answer before the door's own wait of 300 seconds runs out, so a host's tab
#: held by a stuck load or by a session's open page ends the wait with a refusal; the code workers set nothing and
#: queue as before. A property of the program, not a setting.
HOST_WAIT_SECONDS = 90.0
host_wait: contextvars.ContextVar[float | None] = contextvars.ContextVar("host_wait", default=None)
#: How long a read that asks for it waits for the browser's restart (seconds: reads under way hold the old browser
#: while it is over its memory), set around a code worker's page load with `drain_wait`. Past it the
#: load is `MemoryHeld`: nothing was loaded, nothing is tried, the item waits a minute. Unset (None) for every other
#: read, which waits as before; 0 holds it at once, with no wait. A property of the program, not a setting.
DRAIN_WAIT_SECONDS = 90.0
#: A drain that has lasted this long (seconds) is named in the night log, in debug mode, with the tabs that hold
#: it. Early enough that the window up to it is longer than `SAMPLE_SECONDS`, so a sample falls inside it.
LONG_DRAIN_SECONDS = 240.0
#: How often the night log gets one `browser.sample` line while a browser is up (seconds). Log only.
SAMPLE_SECONDS = 300.0
drain_wait: contextvars.ContextVar[float | None] = contextvars.ContextVar("drain_wait", default=None)


class SharedBrowser:
    """The one long-lived page browser (the owner, 2026-11-20: one browser with a tab per site, not several profiles).
    It starts on the first tab asked for, stays open while work comes, and closes `idle` seconds after the last tab is
    given back. Each caller gets a tab of its own, at most one at a time for a host; how many tabs are open at once is
    bounded by the callers (the code workers). The profile's lock is held from the browser's start to its close
    (`PageDriver.start`, `stop`), never for a tab."""

    def __init__(self, make: Any = None, idle: float = IDLE_SECONDS, memory: Any = None) -> None:
        self.make = make or PageDriver
        self.idle = idle
        self.memory = memory or browser_memory  # (profile) -> private bytes of the browser, None when unknown
        self._looked = 0.0
        self._over = False
        self._up_since = 0.0
        self._drain_began: float | None = None  # when the open browser was first due for a restart it could not make
        self._changed = asyncio.Event()  # set (and replaced) when the browser restarts
        self.driver: Any = None
        self.users = 0
        self._start_reason = "first start"  # why the next browser starts, for the night log
        self._sampler: asyncio.Task | None = None
        self._watcher: asyncio.Task | None = None
        self._guard = asyncio.Lock()
        self._hosts: dict[str, asyncio.Lock] = {}
        #: Pages of different sites load at least one `gap_seconds()` apart, whoever loads them (the owner, 2026-11-24:
        #: "youre moving through these pages pretty quick"): the per-host pace stays, this is a floor on top of it.
        self._load_lock = asyncio.Lock()
        self._next_load_at = 0.0
        self.clock: Any = time.monotonic
        self._timer: asyncio.Task | None = None

    async def _too_big(self, driver: Any) -> bool:
        """Whether the open browser is to be started again for its memory. It is looked at every `MEMORY_LOOK_SECONDS`,
        also while it drains: over `MEMORY_LIMIT_BYTES` sets the latch, and the latch is cleared when the memory is
        known and under `MEMORY_CLEAR_FRACTION` of the limit (found 2026-12-04: one long read held the drain 45
        minutes after the browser was back to 1.9 GB and every code item was held). Unknown memory changes nothing."""
        loop = asyncio.get_running_loop()
        if loop.time() - self._looked >= MEMORY_LOOK_SECONDS:
            self._looked = loop.time()
            used = await loop.run_in_executor(None, functions.carrying(self.memory, getattr(driver, "profile", None)))
            if used is not None:
                traffic.memory(used)  # the night's scorecard keeps the largest (`work/scorecard.py`)
                with contextlib.suppress(Exception):
                    driver.last_memory = used
                if not self._over and used > MEMORY_LIMIT_BYTES:
                    log.warning("the page browser holds %.1f GB; it is started again between reads (program=%s)",
                                used / 1024 ** 3, program.PROGRAM)
                    self._over = True
                elif self._over and used < MEMORY_LIMIT_BYTES * MEMORY_CLEAR_FRACTION:
                    log.info("the page browser is back to %.1f GB; it is not started again (program=%s)",
                             used / 1024 ** 3, program.PROGRAM)
                    self._over = False
        return self._over

    def _notify(self) -> None:
        """Wake whoever waits for the restart (`until_restart`): the browser restarted."""
        old, self._changed = self._changed, asyncio.Event()
        old.set()

    def _review_drain(self, now: float) -> tuple[str, bool]:
        """`_looked_drain`, with the moment the browser first became due kept for the long-drain line (`sample`)."""
        got = self._looked_drain(now)
        if got[0] and self.users:
            if self._drain_began is None:
                self._drain_began = now
        else:
            self._drain_began = None
        return got

    def _looked_drain(self, now: float) -> tuple[str, bool]:
        """(the reason the open browser is due for a restart, whether that reason is age alone). A browser over its
        memory drains: reads under way finish and no new read joins it. A browser past its age alone does not (2.57.3:
        one visit held its tabs 7,466 s and kept every code item waiting): reads join as before, and the restart is
        made at the first moment no read holds it (`_enter` with no users, `_leave` of the last read). Looks at nothing
        outside this object, so a read turned away can ask it."""
        if self._over:
            return "its memory is over the limit", False
        if now - self._up_since < MAX_AGE_SECONDS:
            return "", False
        if self.users:
            return "", True  # due for its age, but a read holds it: nothing is turned away, it restarts when idle
        return f"it has been up {MAX_AGE_SECONDS / 60:.0f} minutes", True

    def draining(self) -> bool:
        """Whether a read that asks now is turned away: the open browser is due for a restart and reads under way still
        hold it. A crashed browser or one nobody holds is restarted at once, so it is not draining."""
        if self.driver is None or not self.users or getattr(self.driver, "crashed", False):
            return False
        return bool(self._review_drain(asyncio.get_running_loop().time())[0])

    async def until_restart(self, bound: float) -> bool:
        """Waits, at most `bound` seconds, until the browser has restarted; True when it did.
        Takes no tab and no load-gap slot (2.54.4)."""
        loop = asyncio.get_running_loop()
        end = loop.time() + bound
        while self.draining():
            left = end - loop.time()
            if left <= 0:
                return False
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), left)
        return True

    async def _restart(self, reason: str, held: int) -> None:
        """Stops the open browser (the guard is held by the caller); the next read starts a new one."""
        loop = asyncio.get_running_loop()
        driver, self.driver = self.driver, None
        self.users = 0
        log.warning("the page browser is started again (reason: %s; %d read(s) still held a tab; program=%s)",
                    reason, held, program.PROGRAM)
        traffic.say("browser.restart", warn=True, reason=reason, held=held, program=program.PROGRAM,
                    up=round(loop.time() - self._up_since))
        self._start_reason = reason
        self._drain_began = None
        await driver.stop()
        self._notify()

    async def _enter(self) -> Any:
        """The driver to take a tab from. A crashed browser is not waited for: its held tabs are abandoned (their reads
        fail as a failed try) and a new browser starts at once, so a read waiting on the restart begins as soon as the
        fresh browser is up. A browser over its memory is started again between reads, never during one: reads under
        way finish first and no new read joins it. A browser past its age alone takes new reads and is started again
        at the first moment no read holds it (2.57.3). A read that set `drain_wait` is not kept past that
        many seconds: `MemoryHeld`."""
        began = asyncio.get_running_loop().time()
        while True:
            async with self._guard:
                if self._timer is not None:
                    self._timer.cancel()
                    self._timer = None
                loop = asyncio.get_running_loop()
                crashed = self.driver is not None and bool(getattr(self.driver, "crashed", False))
                reason = "a tab crashed" if crashed else ""
                if not reason and self.driver is not None:
                    await self._too_big(self.driver)
                    reason = self._review_drain(loop.time())[0]
                draining = bool(reason)
                if draining and (crashed or not self.users) and self.driver is not None:
                    await self._restart(reason, self.users)
                    draining = False
                elif not self.users and self.driver is not None:
                    sweep = getattr(self.driver, "sweep", None)
                    if sweep is not None:
                        await sweep()
                if not draining:
                    if self.driver is None:
                        driver = self.make()
                        started = loop.time()
                        await driver.start()
                        self.driver = driver
                        self._over, self._looked = False, loop.time()
                        self._up_since = loop.time()
                        traffic.say("browser.start", reason=self._start_reason, program=program.PROGRAM,
                                    pid=getattr(getattr(driver, "_proc", None), "pid", None),
                                    ms=round((loop.time() - started) * 1000))
                        self._start_reason = "restart after a stop"
                        self._begin_sampling()
                    self.users += 1
                    return self.driver
            # reads under way finish first; no new read joins the old browser. The wait is the app's own, not the
            # item's work: an item's box does not run through it (`time_box`, release 2.39.0)
            bound = drain_wait.get()
            # a bound of 0 holds the read at once
            if bound is not None and (not bound or asyncio.get_running_loop().time() - began >= bound):
                raise bc.DrainHeld(f"the page browser is waiting to start again and reads under way still hold it "
                                    f"(waited {bound:.0f} s)")
            async with time_box.waiting("the page browser to start again", "lease"):
                await asyncio.sleep(DRAIN_LOOK_SECONDS)
            if (bound := drain_wait.get()) is not None and asyncio.get_running_loop().time() - began >= bound:
                raise bc.DrainHeld(f"the page browser is waiting to start again and reads under way still hold it "
                                    f"(waited {bound:.0f} s)")

    def sample(self) -> bool:
        """One `browser.sample` night line (tabs held, readers, minutes up, memory, whether a tab crashed) while a
        browser is up; nothing, and False, when none is. Log only."""
        driver = self.driver
        if driver is None:
            return False
        memory = getattr(driver, "last_memory", None)
        self._say_long_drain(driver)
        traffic.say("browser.sample", program=program.PROGRAM, tabs=len(getattr(driver, "_busy", ()) or ()),
                    users=self.users, up_min=round((asyncio.get_running_loop().time() - self._up_since) / 60, 1),
                    memory_mb=round(memory / 1024 ** 2) if memory is not None else "unknown",
                    crashed=bool(getattr(driver, "crashed", False)))
        return True

    def _say_long_drain(self, driver: Any) -> None:
        """Debug mode only (2.56.0): when the browser has been due for a restart over `LONG_DRAIN_SECONDS` and reads
        still hold it, one night line names who holds a tab, by caller and host (never an address). Log only."""
        began = self._drain_began
        if began is None or not resources._debug():
            return
        waited = asyncio.get_running_loop().time() - began
        if waited < LONG_DRAIN_SECONDS:
            return
        held: dict[str, int] = {}
        for page in list(getattr(driver, "_busy", ()) or ()):
            tag = (getattr(driver, "_tags", None) or {}).get(page) or [functions.OTHER, None, "unknown"]
            who = f"{tag[0]}@{tag[2] if len(tag) > 2 else 'unknown'}"
            held[who] = held.get(who, 0) + 1
        traffic.say("browser.drain_long", program=program.PROGRAM, minutes=round(waited / 60, 1), users=self.users,
                    tabs=",".join(f"{who}x{n}" for who, n in sorted(held.items())) or "none")

    def _begin_sampling(self) -> None:
        if self._sampler is not None and not self._sampler.done():
            self._sampler.cancel()
        self._sampler = asyncio.get_running_loop().create_task(self._sampling())
        if self._watcher is not None and not self._watcher.done():
            self._watcher.cancel()
        self._watcher = asyncio.get_running_loop().create_task(self._watching(self.driver))

    async def _watching(self, driver: Any) -> None:
        """Looks at the open browser's memory every `MEMORY_LOOK_SECONDS` on its own, so a browser that crosses the
        limit while reads hold it is known to be due at once and no new read joins it (found 2026-12-04: memory was
        looked at only when a read asked to join, so a session's read that joined after the limit was crossed held the
        restart and every later read waited 41 minutes). It ends when that browser is gone. Never ends a
        read: the restart still happens between reads."""
        while self.driver is driver and driver is not None:
            await asyncio.sleep(MEMORY_LOOK_SECONDS)
            if self.driver is not driver:
                return
            try:
                await self._too_big(driver)
            except Exception as exc:  # a failed look is tried again at the next one
                log.debug("the page browser's memory look failed: %s", exc)

    async def _sampling(self) -> None:
        """Every `SAMPLE_SECONDS` while a browser is up; it ends when none is (the next start begins it again)."""
        while True:
            await asyncio.sleep(SAMPLE_SECONDS)
            if not self.sample():
                return

    async def _leave(self, driver: Any = None) -> None:
        async with self._guard:
            if driver is not None and driver is not self.driver:
                return  # its browser was abandoned: the count it was part of is gone
            self.users = max(0, self.users - 1)
            if self.users == 0 and self.driver is not None and (reason := self._review_drain(
                    asyncio.get_running_loop().time())[0]):
                try:
                    await self._restart(reason, 0)  # the last read let go of a browser that was due (2.54.4)
                except Exception as exc:  # the stop failing must not fail the read that is leaving
                    log.warning("the page browser would not stop cleanly (%s: %s); the next tab starts a new one",
                                type(exc).__name__, exc)
                    self._notify()
            elif self.users == 0:
                self._timer = asyncio.get_running_loop().create_task(self._close_when_idle())

    async def _close_when_idle(self) -> None:
        await asyncio.sleep(self.idle)
        await self.close(only_idle=True)

    async def close(self, only_idle: bool = False) -> None:
        async with self._guard:
            if only_idle and self.users:
                return
            if (timer := self._timer) is not None and timer is not asyncio.current_task():
                timer.cancel()
            self._timer = None
            driver, self.driver = self.driver, None
            if driver is not None:
                if self._sampler is not None:
                    self._sampler.cancel()
                    self._sampler = None
                if self._watcher is not None:
                    self._watcher.cancel()
                    self._watcher = None
                self._start_reason = "restart after a stop"
                await driver.stop()

    async def _discard(self, driver: Any) -> None:
        """A driver whose browser is gone (its window closed, its process killed) is let go, so the next tab starts a
        new browser: the idle close never runs while reads keep coming, and a dead handle kept would fail each one."""
        async with self._guard:
            if self.driver is driver:
                self.driver = None
                self.users = 0  # its readers are gone with it: their `_leave` returns early (as `_restart` does)
                for name in ("_timer", "_sampler", "_watcher"):
                    task = getattr(self, name)
                    if task is not None and task is not asyncio.current_task():
                        task.cancel()
                    setattr(self, name, None)
        try:
            await driver.stop()
        except Exception as exc:  # a browser that is already gone may not close cleanly
            log.info("the page browser's dead handle did not close cleanly: %s: %s", type(exc).__name__, exc)

    async def _open_tab(self, stack: contextlib.AsyncExitStack) -> tuple[Any, Any]:
        """(the driver, a tab of it). A tab that will not open on a driver already in use means its browser died: the
        driver is let go and one new browser is tried; a second failure is the read's."""
        for attempt in (0, 1):
            driver = await self._enter()
            try:
                return driver, await stack.enter_async_context(driver.tab())
            except bc.BrowserUnavailable as exc:
                await asyncio.shield(self._leave(driver))
                if attempt:
                    await self._discard(driver)
                    raise
                log.warning("the page browser would not open a tab (%s); it is started again (program=%s)", exc,
                            program.PROGRAM)
                await self._discard(driver)
            except BaseException:
                await asyncio.shield(self._leave(driver))
                raise
        raise AssertionError("unreachable")

    async def _wait_for_turn(self) -> None:
        """Wait until `_next_load_at`, then set the next one a gap off. Loads are queued one by one, so two hosts opened
        back to back wait one gap between them."""
        async with time_box.waiting("the page browser's gap between loads", "page_gap"), self._load_lock:
            if (left := self._next_load_at - self.clock()) > 0:
                await bc.sleep(left)
            self._next_load_at = self.clock() + gap_seconds()

    @contextlib.asynccontextmanager
    async def tab(self, host: str) -> AsyncIterator[tuple[Any, Any]]:
        """(the driver, a tab of its own) for a page of `host`; the host's one tab at a time. What each caller used is
        counted (`browser/use.py`): tabs, seconds waited for the tab, seconds it was held, and how it ended."""
        who = use.CALLER.get()
        asked = self.clock()
        got: list[float] = []
        outcome = ""
        try:
            async with self._tab(host) as pair:
                got.append(self.clock())
                yield pair
        except asyncio.CancelledError:
            outcome = "cut"  # an outer time box cancelled it
            raise
        except (bc.Held, bc.LeaseHeld):
            outcome = "held"  # our own refusal (a restart, no memory, the connection down, a lease): no tab was got
            raise
        except (PageWouldNotLoad, bc.PageUnloadable):
            outcome = "load_failed"  # a tab was got and its page would not load (told apart from other failures)
            raise
        except BaseException:
            outcome = "failed"
            raise
        finally:
            try:
                ended = self.clock()
                opened = got[0] if got else ended
                held = outcome == "held" and not got  # a hold got no tab: no tab and no busy time (2.56.0)
                if not held:
                    use.note("tabs", caller=who)
                use.note("wait_s", max(0.0, opened - asked), caller=who)
                if not held:
                    use.note("busy_s", max(0.0, ended - opened) if got else 0.0, caller=who)
                if outcome:
                    use.note(outcome, caller=who)
            except Exception:  # a count that fails changes nothing
                log.debug("page browser use not counted", exc_info=True)

    @contextlib.asynccontextmanager
    async def _tab(self, host: str) -> AsyncIterator[tuple[Any, Any]]:
        if drain_wait.get() == 0 and self.draining():
            # a code worker's read is turned away before it takes a host's tab or a load-gap slot (2.54.4: 307
            # turned-away reads took about 1000 s of the gap from the two reads the restart waited for)
            raise bc.DrainHeld("the page browser is waiting to start again and reads under way still hold it "
                               "(waited 0 s)")
        lock = self._hosts.setdefault(host.lower(), asyncio.Lock())
        # the app's own wait: the item's box does not count it
        async with time_box.waiting("this site's one tab", "lease"):
            if (wait := host_wait.get()) is not None:
                try:
                    await asyncio.wait_for(lock.acquire(), wait)
                except TimeoutError:
                    raise bc.BrowserUnavailable(
                        f"a tab of the page browser could not be opened: another read holds this site's tab "
                        f"(waited {wait:.0f} s)") from None
            else:
                await lock.acquire()
        try:
            driver = None
            try:
                await self._wait_for_turn()
                # the stack is left with the read's own error, so the driver's tab sees a read that died with its tab
                # (`PageDriver.tab` turns it into the page's crash); `aclose()` would hand it none
                async with contextlib.AsyncExitStack() as stack:
                    # the tab's whole life takes its turn with the plain reads of the site (`fetch/host_clock.py`)
                    await stack.enter_async_context(host_clock.turn(host, "page"))
                    driver, tab = await self._open_tab(stack)
                    yield driver, tab
            finally:
                if driver is not None:
                    await asyncio.shield(self._leave(driver))
        finally:
            lock.release()


_shared: SharedBrowser | None = None


def shared() -> SharedBrowser:
    """The process's one shared page browser."""
    global _shared
    if _shared is None:
        _shared = SharedBrowser(idle=PAGE_IDLE_SECONDS if program.PROGRAM == "page" else IDLE_SECONDS)
    return _shared
