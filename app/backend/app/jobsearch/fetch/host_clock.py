"""Plain requests and page-browser tabs of one site take turns (2.49.0, audit browser-07).

The fetcher paces its plain requests and the page browser paces its page loads, each with a clock of its own. This
module is the one thing they share: a plain request and a tab of one site never overlap, and neither begins closer than
the site's floor to the end of the other, so the natural pace of one door is not undercut by the other. It is cross-door
turn-taking plus a floor; plain-to-plain and page-to-page spacing stay with their own clocks.

A plain request is waited for while a tab of its key is open and until the floor has passed since the last tab closed;
a tab waits for the plain request in flight and for the floor since the last one ended. The wait only waits: it asks
nothing of any site. A plain request still waiting at its `deadline` gives up as a `groups.TurnTimeUp` (the fetcher's
`TurnLate`: nothing was asked, no refusal, no stop, no failed read).

Scope: this process only, memory only (a restart forgets the floors); the page program's own loads and a lane session's
WebFetch are outside it. Time is read through `groups.now` and `groups.sleep` at call time, so a test that fakes the
groups clock fakes this one too.
"""

import contextlib
import logging
import random
from collections.abc import AsyncIterator

from app.jobsearch.fetch import groups, host_stops, time_box

log = logging.getLogger(__name__)

PLAIN, PAGE = "plain", "page"
#: The longest a wait sleeps at once, so a cancel and the deadline end it promptly.
SLICE = 1.0

_plain_in_flight: dict[str, int] = {}
_plain_end: dict[str, float] = {}
_open_tabs: dict[str, int] = {}
_page_end: dict[str, float] = {}


def reset() -> None:
    """Forget every floor, request and tab (a test's start and end)."""
    _plain_in_flight.clear()
    _plain_end.clear()
    _open_tabs.clear()
    _page_end.clear()


def _key(host: str) -> str:
    """What the two doors are matched on: the job system's group for a calm one, else the host's registrable domain."""
    group = groups.group_of_host(host)
    return group if groups.is_calm(group) else host_stops.domain_of(host)


def _gap(key: str, host: str) -> float:
    """The seconds the doors keep apart: the site's own floor (a runbook's or an added site's pace), a calm system's
    floor, or a visit-like draw within the browser's page gap, whichever is longest. No Crawl-delay (plain reads only)
    and no 45 to 150 s page gap."""
    from app.jobsearch.browser import pace  # imported here: the browser package reaches the fetcher
    from app.sites import added

    group = groups.group_of_host(host)
    calm = groups.floor_seconds(group) if groups.is_calm(group) else 0.0
    return max(added.floor_for_domain(host_stops.domain_of(host)), calm, random.uniform(*pace.PAGE_GAP))


def _blocked(door: str, key: str, gap: float) -> float:
    """Seconds still to wait for this door (0.0 when it may begin); a tab or request in the way counts as one slice."""
    now = groups.now()
    if door == PLAIN:
        if _open_tabs.get(key, 0) > 0:
            return SLICE
        return max(0.0, _page_end.get(key, float("-inf")) + gap - now)
    if _plain_in_flight.get(key, 0) > 0:
        return SLICE
    return max(0.0, _plain_end.get(key, float("-inf")) + gap - now)


async def _wait(door: str, key: str, host: str, gap: float, deadline: float | None) -> None:
    waited = 0.0
    if _blocked(door, key, gap) <= 0:
        return
    async with time_box.waiting(f"the other door of {host}", "pace"):
        while (left := _blocked(door, key, gap)) > 0:
            if deadline is not None:
                if groups.now() >= deadline:
                    raise groups.TurnTimeUp(f"no turn for {host} between the plain reads and the page browser")
                left = min(left, deadline - groups.now())
            step = min(left, SLICE)
            await groups.sleep(step)
            waited += step
    if waited >= 1.0:
        log.info("%s door of %s waited %.1f s for the other door", door, key, waited)


@contextlib.asynccontextmanager
async def turn(host: str, door: str, *, deadline: float | None = None) -> AsyncIterator[None]:
    """One plain request (`door` "plain") or one tab's whole life ("page") of `host`, taken in turn with the other door.
    `deadline` (in `groups.now` seconds) bounds a plain wait; a page wait is bounded by the page's own time box."""
    key = _key(host)
    gap = _gap(key, host)
    await _wait(door, key, host, gap, deadline if door == PLAIN else None)
    counts = _plain_in_flight if door == PLAIN else _open_tabs
    ends = _plain_end if door == PLAIN else _page_end
    counts[key] = counts.get(key, 0) + 1
    try:
        yield
    finally:
        counts[key] -= 1
        if counts[key] <= 0:
            counts.pop(key, None)
        ends[key] = groups.now()
