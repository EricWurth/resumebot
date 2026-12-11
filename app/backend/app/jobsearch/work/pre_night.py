"""The check before the day's reading (the owner, 2026-11-29: "A short check before 1 AM that the night's pieces start:
browser, tunnel, queue." and "it only reads"): about a quarter of an hour before the first ticked hour of each calendar
day of the missions that read the search's boards (`READING`, docs/PRD.md 25.10), once for each day, the engine
looks that the pieces the day needs will start, and changes nothing. A day with no ticked hour has none; search
activity paused makes none.

**What it looks at.**
- *The page browser:* its package and pinned build are installed and it starts. It is launched with the app's own
  launcher and profile (`camoufox.PageDriver`), visible, to its blank page, no page is loaded, and it is closed fully
  before the night begins. When a read already holds the browser (or another program holds its profile) this part is
  skipped: the browser is up, which is what it was for.
- *The tunnel:* when the owner set a VPN, its local proxy accepts a connection on its local port. A connection to this
  computer only; nothing goes out.
- *The queue:* the night has work (a site to read that is switched on, or a browser item waiting) and the owner's search
  words are set.
- *The runners:* each session runner of the pool answers its own `/health` on this computer.

**What it never does.** It asks no job site and no outside host, fixes nothing, holds nothing and has no setting. The
result goes to Activity (`EVENT`); when a piece fails, the owner is told once through the app's own notifications, in
plain words, naming what failed. A check that passes tells nobody.

**When.** The minute tick asks (`start_if_due`): the day's first ticked hour begins within `LEAD` (from outside a ticked
hour), and this day's check has not been made (`FACT`, the start of that hour, so a restart does not make a second
one). It runs as a task of the engine and never waits for the browser."""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlsplit, urlunsplit

import httpx
from sqlalchemy import func, select

from app import db, egress
from app.jobsearch import facts
from app.jobsearch.gating import title_screen
from app.jobsearch.models import BrowserItem
from app.jobsearch.profile import store as profile_store
from app.jobsearch.profile.schema import Settings
from app.jobsearch.states import BrowserState
from app.jobsearch.work import hours as night
from app.jobsearch.work import schedule_gate, wake
from app.settings import settings
from app.sites.models import SEARCH, Site
from app.timeutil import iso_utc
from app.trail import service as trail

log = logging.getLogger(__name__)

#: The grids the check goes by: the missions that open the page browser and the tunnel to read the search's boards (the
#: reads of boards, of the scout's sites, of the browser's queue and Follow up's). Research of employers is left out:
#: its default grid ticks every hour, which would leave the day no beginning to check before.
READING = schedule_gate.SEARCHING
#: How long before the day's first ticked hour begins the check is made.
LEAD = timedelta(minutes=15)
#: The engine fact that holds the day (the start of its first ticked hour as UTC text) the check was made for.
FACT = "pre_night:checked"
EVENT = "pre_night_checked"
NOTE_KIND = "pre_night_failed"
#: How long a connection to this computer, or a runner's answer, is waited for (seconds).
LOCAL_SECONDS = 3.0
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})

#: The check being made in this program: the engine's own memory, never shown.
_running: asyncio.Task | None = None
#: The night each owner's check was made for whose fact could not be saved (a busy database): remembered here, so the
#: minute tick does not make the check again every minute (deep review 2, item 60). Memory only; a restart forgets it.
_checked: dict[str, str] = {}


@dataclass(frozen=True)
class Result:
    """One piece: `problem` is None when it will start (or was skipped), else what is wrong, in plain words."""

    piece: str
    problem: str | None = None
    skipped: str | None = None


# --- when -------------------------------------------------------------------------------------------------------


def night_key(s: Settings, now: datetime) -> str | None:
    """The day the check at `now` is for, when that day's first ticked hour (of the missions that read the network)
    begins within `LEAD`; None otherwise (inside a ticked hour, further off, or a day with no ticked hour). The coming
    midnight's day counts when its first hour is within `LEAD` of it."""
    if night.in_ticked(s, READING, now):
        return None
    today = night.day_of(now)
    for day in (today, today + timedelta(days=1)):
        first = night.first_ticked_of_day(s, READING, day)
        if first is not None and timedelta(0) < first - now <= LEAD:
            return iso_utc(first)
    return None


async def due(owner: str, now: datetime) -> str | None:
    """The night to check, when a check is due now. Reads on a reader, takes no writer's turn."""
    async with db.read_session_factory()() as reader:
        s = (await profile_store.current(reader, owner)).settings
        key = night_key(s, now)
        if (key is None or _checked.get(owner) == key or await facts.get(reader, owner, FACT) == key
                or await schedule_gate.paused(reader, owner)):
            return None
        return key


async def start_if_due(owner: str, now: datetime) -> bool:
    """The minute tick's look: start the check when it is due. Never raises and never waits for it. True when it
    started."""
    global _running
    if _running is not None and not _running.done():
        return False
    try:
        key = await due(owner, now)
    except Exception:
        log.warning("pre-night check: the look at whether one is due failed; the next minute tries again",
                    exc_info=True)
        return False
    if key is None or (_running is not None and not _running.done()):
        return False
    _running = asyncio.create_task(run(owner, key))
    return True


# --- the pieces -------------------------------------------------------------------------------------------------


async def browser_piece() -> Result:
    """The page browser starts. Skipped while a read holds it. The launch is the app's own, visible, to a blank page;
    no page is loaded and it is closed fully before this returns."""
    from app.jobsearch.browser import camoufox  # late: it must not load with the queue's handlers

    piece = "the page browser"
    shared = camoufox.shared()
    if getattr(shared, "driver", None) is not None or getattr(shared, "users", 0):
        return Result(piece, skipped="a read already has it open")
    if not camoufox.installed():
        return Result(piece, "its package (Camoufox) is not installed")
    profile = camoufox.profile_dir()
    if profile is None:
        return Result(piece, "the app has no data folder to keep its profile in")
    driver = camoufox.PageDriver(profile)
    try:
        await driver.start()
    except camoufox.ProfileHeld:
        return Result(piece, skipped="another program has its profile open")
    except Exception as error:
        return Result(piece, f"it did not start: {error}")
    with contextlib.suppress(Exception):
        await asyncio.shield(driver.stop("the check before the night"))
    return Result(piece)


async def _accepts(host: str, port: int) -> bool:
    try:
        _reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), LOCAL_SECONDS)
    except (OSError, TimeoutError):
        return False
    writer.close()
    with contextlib.suppress(Exception):
        await writer.wait_closed()
    return True


async def tunnel_piece(s: Settings) -> Result:
    """With a VPN set, its local proxy accepts a connection on its local port: to this computer only."""
    piece = "the VPN tunnel"
    if not egress.wanted(s):
        return Result(piece, skipped="no VPN is set")
    url = egress.proxy_url()
    if not url:
        return Result(piece, "a VPN is set and its tunnel is not running")
    parts = urlsplit(url if "//" in url else f"//{url}")
    host, port = parts.hostname or "", parts.port
    if host not in LOOPBACK or not port:
        return Result(piece, "its local proxy address is not one on this computer, so it was not tried")
    if not await _accepts(host, port):
        return Result(piece, f"its local proxy does not answer on port {port}")
    return Result(piece)


async def queue_piece(owner: str, criteria) -> Result:
    """The night has work (a site switched on to read, or a browser item waiting) and the search words are set."""
    piece = "the night's queue"
    async with db.read_session_factory()() as reader:
        sites = await reader.scalar(select(func.count()).select_from(Site).where(
            Site.owner == owner, Site.list_name == SEARCH, Site.on.is_(True)))
        waiting = await reader.scalar(select(func.count()).select_from(BrowserItem).where(
            BrowserItem.owner == owner, BrowserItem.state == BrowserState.WAITING.value))
    problems = []
    if not sites and not waiting:
        problems.append("no site is switched on to read and no browser item is waiting")
    if not title_screen.for_criteria(criteria):
        problems.append("no search words are set")
    return Result(piece, "; ".join(problems) or None)


def health_url(runner: str) -> str | None:
    """A runner's `/health` address (`wake.runner_url`'s host and port), None with no wake address."""
    url = wake.runner_url(runner)
    if url is None:
        return None
    return urlunsplit(urlsplit(url)._replace(path="/health", query="", fragment=""))


async def runner_piece() -> Result:
    """Each session runner of the pool answers its own health address, on this computer."""
    piece = "the session runners"
    from app.setup_cli import LANE_COUNT  # late: the install code is large and only the count is wanted

    urls = {f"session-{n}": health_url(f"session-{n}") for n in range(1, LANE_COUNT + 1)}
    if not settings.wake_url or not any(urls.values()):
        return Result(piece, skipped="no runner address is set")
    silent: list[str] = []
    async with httpx.AsyncClient(timeout=LOCAL_SECONDS, trust_env=False) as client:
        for name, url in urls.items():
            if url is None or (urlsplit(url).hostname or "") not in LOOPBACK:
                silent.append(name)
                continue
            try:
                if (await client.get(url)).status_code != 200:
                    silent.append(name)
            except httpx.HTTPError:
                silent.append(name)
    return Result(piece, f"{', '.join(silent)} did not answer" if silent else None)


# --- the check --------------------------------------------------------------------------------------------------

#: The pieces that look at the page browser and the runners: a name each, so a test can replace one.
browser_check: Callable[[], Awaitable[Result]] = browser_piece
runner_check: Callable[[], Awaitable[Result]] = runner_piece


async def check(owner: str) -> list[Result]:
    """Every piece, once. Never raises: a piece that raises is a failed piece."""
    async with db.read_session_factory()() as reader:
        current = await profile_store.current(reader, owner)
    s, criteria = current.settings, current.criteria
    looks: tuple[tuple[str, Callable[[], Awaitable[Result]]], ...] = (
        ("the page browser", lambda: browser_check()),
        ("the VPN tunnel", lambda: tunnel_piece(s)),
        ("the night's queue", lambda: queue_piece(owner, criteria)),
        ("the session runners", lambda: runner_check()),
    )
    results: list[Result] = []
    for piece, look in looks:
        try:
            results.append(await look())
        except Exception as error:
            log.warning("pre-night check: looking at %s failed", piece, exc_info=True)
            results.append(Result(piece, f"the look at it failed: {type(error).__name__}"))
    return results


async def run(owner: str, key: str) -> bool:
    """Make the check, say so in Activity, and tell the owner once when a piece fails. The night is marked checked
    whatever the result (one check a night). Never raises. True when every piece passed or was skipped."""
    try:
        results = await check(owner)
        failed = [r for r in results if r.problem]
        skipped = [r.piece for r in results if r.skipped]
        async with db.session_factory()() as session:
            if failed:
                from app.inbox import service as inbox  # the inbox reads missions' tables, so it is brought in here

                what = "; ".join(f"{r.piece}: {r.problem}" for r in failed)
                await trail.record(session, owner, event=EVENT, actor="app", who=trail.APP_WHO, mark="attention",
                                   sentence=f"The check before tonight's read found a problem. {what}"[:140],
                                   detail=what)
                await inbox.notify(session, owner, key=f"pre-night:{key}", kind=NOTE_KIND, level="attention",
                                   title="Tonight's read may not start: " + ", ".join(r.piece for r in failed),
                                   body=what)
            else:
                more = f" (not looked at: {', '.join(skipped)})" if skipped else ""
                await trail.record(session, owner, event=EVENT, actor="app", who=trail.APP_WHO,
                                   sentence=f"The check before tonight's read found every piece ready{more}."[:140])
            await facts.put(session, owner, FACT, key)
            await session.commit()
        return not failed
    except Exception:
        _checked[owner] = key  # the check was made or tried: the next minute does not make it again
        log.warning("pre-night check: it could not be made", exc_info=True)
        return False
