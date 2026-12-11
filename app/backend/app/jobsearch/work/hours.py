"""The clock (docs/PRD.md 25.8 and 25.10): "When it runs", the owner's 7 x 24 grid of ticked hours for each scheduled
mission (`Settings.run_hours`), Claude's peak hours (weekdays, 5 am to 11 am Pacific, as Anthropic published them in
March 2026), which the owner can ask the missions to avoid, and a mission's latest finish time. Times of day are read in
a zone: the peak window in its own (stored as Pacific, daylight saving followed), the grid and a finish time in the
owner's.

The grid's cells are local wall-clock hours. Everything here works on instants: the cell an instant is in is the local
hour it reads, so on spring-forward day the hour the clock skips is never an instant and never runs, and on fall-back
day the repeated hour is two passes and runs twice. A cell is one elapsed hour long. A zone whose clock shifts by half
an hour (Lord Howe) is not supported.

A `mission` argument is a mission's key (`profile.schema.RUN_MISSIONS`) or several keys: a cell then counts when
any of them ticks it (`DAY`, the missions that search, is the union the day's machinery runs on). The
off-hours window and the search days the grid replaced are gone: nothing decides by them any more."""

import re
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import Conflict
from app.jobsearch.profile import store as profile_store
from app.jobsearch.profile.schema import CLAUDE_MISSIONS, NETWORK_MISSIONS, WEEKDAYS, Settings
from app.timeutil import owner_zone, utc_now

CLOCK = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")
HOUR = timedelta(hours=1)
DAY_LENGTH = timedelta(days=1)
#: The missions the day's machinery (the order of the sites, the day's caps, the time shared out over the sites, the
#: budget's pace, the backup) works over: those that search, as one union of their grids.
DAY: tuple[str, ...] = NETWORK_MISSIONS
#: How far ahead a search for a ticked hour looks: a week and a day (a grid repeats weekly; the extra covers the hour
#: a daylight-saving change adds).
_SCAN = 8 * 24
Mission = str | Sequence[str]


def clock(text: str | None) -> time | None:
    m = CLOCK.fullmatch(str(text or "").strip())
    return time(int(m.group(1)), int(m.group(2))) if m else None


def _window_on(day, s: Settings, *, any_day: bool = False) -> tuple[datetime, datetime] | None:
    """The peak window that starts on `day` (a date in the peak zone), as UTC times. Anthropic publishes peak hours for
    weekdays only (Monday to Friday, 5 am to 11 am Pacific), so a Saturday or Sunday has none; `any_day` gives the
    window as it would be on that day, for saying what it is."""
    if day.weekday() >= 5 and not any_day:
        return None
    start, end = clock(s.peak_start), clock(s.peak_end)
    if start is None or end is None:
        return None
    zone = ZoneInfo(s.peak_zone)
    a = datetime.combine(day, start, zone)
    b = datetime.combine(day, end, zone)
    if b <= a:
        b += timedelta(days=1)
    return a.astimezone(UTC), b.astimezone(UTC)


def _windows_near(s: Settings, now: datetime) -> list[tuple[datetime, datetime]]:
    today = now.astimezone(ZoneInfo(s.peak_zone)).date()
    return [w for d in (today - timedelta(days=1), today) if (w := _window_on(d, s))]


def in_peak(s: Settings, now: datetime | None = None) -> bool:
    """Whether new Claude work should wait: the owner asked to avoid peak hours, and it is inside the window."""
    now = now or datetime.now(UTC)
    return bool(s.avoid_peak) and any(a <= now < b for a, b in _windows_near(s, now))


def peak_ends(s: Settings, now: datetime | None = None) -> datetime | None:
    now = now or datetime.now(UTC)
    return next((b for a, b in _windows_near(s, now) if a <= now < b), None)


def last_peak_end(s: Settings, now: datetime | None = None) -> datetime | None:
    """The end of the most recent peak window that has ended (the stuck sweep counts waiting time from it)."""
    now = now or datetime.now(UTC)
    ended = [b for _, b in _windows_near(s, now) if b <= now]
    return max(ended) if s.avoid_peak and ended else None


# --- "When it runs": the grid -------------------------------------------------------------------------------------


def _keys(mission: Mission) -> tuple[str, ...]:
    return (mission,) if isinstance(mission, str) else tuple(mission)


def cell_start(at: datetime) -> datetime:
    """The start (UTC) of the grid cell the instant `at` is in: the top of its hour on the owner's clock. In the
    repeated hour of a fall-back night the two passes are two cells."""
    return at.astimezone(owner_zone()).replace(minute=0, second=0, microsecond=0).astimezone(UTC)


def day_of(at: datetime | None = None) -> date:
    """The owner's calendar day an instant belongs to: the one meaning of "a night" now (the owner, 2026-11-28: "Can one
    night not be reframed to 24 hour window? Just one calendar day?"). An hour belongs to the day its own row of
    the grid is, even in a block that began the evening before."""
    return (at or utc_now()).astimezone(owner_zone()).date()


def day_start(day: date) -> datetime:
    """The first instant (UTC) of an owner's calendar day."""
    return wall_moment(day, time(0, 0), owner_zone())


def day_end(day: date) -> datetime:
    """The instant (UTC) the owner's calendar day ends: the start of the next."""
    return day_start(day + timedelta(days=1))


def _peak_between(s: Settings, a: datetime, b: datetime) -> bool:
    return any(w0 < b and a < w1 for w0, w1 in {*_windows_near(s, a), *_windows_near(s, b)})


def is_peak_cell(s: Settings, start: datetime) -> bool:
    """Whether the cell that starts at `start` overlaps any part of Claude's peak window, however short: such a cell is
    a peak cell. It does not say whether the owner asked to avoid peak hours (`Settings.avoid_peak`)."""
    return _peak_between(s, start, start + HOUR)


def peak_grid(s: Settings, week_of: date) -> dict[str, list[int]]:
    """The peak cells of the week (Monday to Sunday, the owner's days) that holds `week_of`, in the shape of a grid:
    each weekday's name to the hours that overlap the peak window. Computed for that week, as the peak window is
    Pacific and the two zones change their clocks on different days; the screen greys these while the box is
    checked."""
    monday = week_of - timedelta(days=week_of.weekday())
    zone = owner_zone()
    out: dict[str, list[int]] = {}
    for i, name in enumerate(WEEKDAYS):
        day = monday + timedelta(days=i)
        hours = set()
        for h in range(24):
            start = wall_moment(day, time(h), zone)
            if start.astimezone(zone).hour == h and is_peak_cell(s, start):  # an hour the clock skips has no cell
                hours.add(h)
        out[name] = sorted(hours)
    return out


def _ticked_cell(s: Settings, keys: tuple[str, ...], start: datetime) -> bool:
    """Whether the cell that starts at `start` is ticked on the grid of any of `keys`, and not held by the peak mask:
    with "Avoid Claude's peak hours" on, a peak cell does not run a mission that needs Claude (a tick the owner
    made stays stored, and runs again when the box is unchecked)."""
    local = start.astimezone(owner_zone())
    name, hour = WEEKDAYS[local.weekday()], local.hour
    peak: bool | None = None
    for key in keys:
        if hour not in (s.run_hours.get(key) or {}).get(name, ()):
            continue
        if key in CLAUDE_MISSIONS and s.avoid_peak:
            peak = is_peak_cell(s, start) if peak is None else peak
            if peak:
                continue
        return True
    return False


def in_ticked(s: Settings, mission: Mission, now: datetime | None = None) -> bool:
    """Whether the owner's clock reads a ticked hour of `mission`'s grid now. The one gate in front of everything the
    schedule starts: what the owner starts by hand never asks. An empty grid is never."""
    return _ticked_cell(s, _keys(mission), cell_start(now or datetime.now(UTC)))


def next_ticked(s: Settings, mission: Mission, at: datetime | None = None) -> datetime | None:
    """The first instant at or after `at` that is in a ticked hour: `at` itself inside one, else the top of the next
    ticked hour. None when no hour is ticked (an empty grid, or every ticked hour held by the peak mask)."""
    at = (at or datetime.now(UTC)).astimezone(UTC)
    keys = _keys(mission)
    cell = cell_start(at)
    if _ticked_cell(s, keys, cell):
        return at
    for _ in range(_SCAN):
        cell += HOUR
        if _ticked_cell(s, keys, cell):
            return cell
    return None


def refusal_until(s: Settings, mission: Mission, now: datetime | None = None) -> datetime:
    """When a pause that a refusal (a rest, a soft limit, a 429 that answers again) puts on a host or a board ends, for
    the mission that waits on it (the owner, 2026-11-28: "Next block after 24 hours have passed"): the first ticked
    instant at or after a day on. Nothing ticked: a day on."""
    day_on = (now or datetime.now(UTC)).astimezone(UTC) + DAY_LENGTH
    return next_ticked(s, mission, day_on) or day_on


def added_until(s: Settings, mission: Mission, now: datetime | None = None) -> datetime:
    """The same for a site the user added (the owner, 2026-11-28: "Next block after 48 hours have passed"): two days."""
    two_days = (now or datetime.now(UTC)).astimezone(UTC) + 2 * DAY_LENGTH
    return next_ticked(s, mission, two_days) or two_days


def later_day_tick(s: Settings, mission: Mission, now: datetime | None = None) -> datetime:
    """The first ticked instant on a later calendar day than `now`'s: when a second failure, a site that is down or an
    item held for a reason that is no refusal waits (it is no pause of a day's length). Nothing ticked: that day's
    midnight."""
    midnight = day_end(day_of(now))
    return next_ticked(s, mission, midnight) or midnight


def _cells(s: Settings, keys: tuple[str, ...], a: datetime, b: datetime):
    """Each cell that overlaps [a, b), with its overlap clipped to it and whether it is ticked."""
    cell = cell_start(a)
    while cell < b:
        lo, hi = max(cell, a), min(cell + HOUR, b)
        if lo < hi:
            yield lo, hi, _ticked_cell(s, keys, cell)
        cell += HOUR


def ticked_seconds(s: Settings, mission: Mission, a: datetime, b: datetime) -> float:
    """The elapsed seconds of [a, b) that fall in ticked hours (elapsed, not the difference of two wall clocks, so a
    23 or 25 hour day counts what it holds). At most a month is counted."""
    a = a.astimezone(UTC)
    b = min(b.astimezone(UTC), a + 31 * DAY_LENGTH)
    return sum((hi - lo).total_seconds() for lo, hi, ticked in _cells(s, _keys(mission), a, b) if ticked)


def blocks_between(s: Settings, mission: Mission, a: datetime, b: datetime) -> list[tuple[datetime, datetime]]:
    """The ticked stretches inside [a, b), clipped to it, each a run of ticked hours with no gap."""
    out: list[tuple[datetime, datetime]] = []
    for lo, hi, ticked in _cells(s, _keys(mission), a.astimezone(UTC), b.astimezone(UTC)):
        if not ticked:
            continue
        if out and out[-1][1] == lo:
            out[-1] = (out[-1][0], hi)
        else:
            out.append((lo, hi))
    return out


def day_blocks(s: Settings, mission: Mission, day: date) -> list[tuple[datetime, datetime]]:
    """The ticked stretches of one owner's calendar day, in order, each cut at the day's two midnights: a block that
    runs past midnight is two, one in each day."""
    return blocks_between(s, mission, day_start(day), day_end(day))


def ticked_in_day(s: Settings, mission: Mission, day: date) -> float:
    """The elapsed seconds a calendar day has ticked: what the day's time is shared out from."""
    return sum((hi - lo).total_seconds() for lo, hi in day_blocks(s, mission, day))


def ticked_left_today(s: Settings, mission: Mission, now: datetime | None = None) -> float:
    """The elapsed seconds of ticked time left in the owner's calendar day from `now`."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    return ticked_seconds(s, mission, now, day_end(day_of(now)))


def block_began(s: Settings, mission: Mission, now: datetime | None = None) -> datetime | None:
    """When the block of ticked hours `now` is in began (UTC): a block runs on across midnight and from Sunday into
    Monday. None when `now` is in no block, and when it has no beginning (every hour of the week ticked)."""
    keys = _keys(mission)
    cell = cell_start((now or datetime.now(UTC)).astimezone(UTC))
    if not _ticked_cell(s, keys, cell):
        return None
    for _ in range(_SCAN):
        if not _ticked_cell(s, keys, cell - HOUR):
            return cell
        cell -= HOUR
    return None


def block_ends(s: Settings, mission: Mission, now: datetime | None = None) -> datetime | None:
    """When the block of ticked hours `now` is in ends (UTC): the start of the first hour after it that is not ticked.
    None when `now` is in no block, and when it never ends (every hour of the week ticked: the day's end, `day_end`,
    is then the edge to use)."""
    keys = _keys(mission)
    cell = cell_start((now or datetime.now(UTC)).astimezone(UTC))
    if not _ticked_cell(s, keys, cell):
        return None
    for _ in range(_SCAN):
        cell += HOUR
        if not _ticked_cell(s, keys, cell):
            return cell
    return None


def first_ticked_of_day(s: Settings, mission: Mission, day: date) -> datetime | None:
    """The start of the day's first ticked hour, or None when the day has none."""
    blocks = day_blocks(s, mission, day)
    return blocks[0][0] if blocks else None


def last_block_end(s: Settings, mission: Mission, day: date) -> datetime | None:
    """The end of the day's last ticked block (the day's own midnight when the block runs on past it), or None when the
    day has none: when the day's backup is due."""
    blocks = day_blocks(s, mission, day)
    return blocks[-1][1] if blocks else None


def wall_moment(day, at: time, zone, fold: int = 0) -> datetime:
    """The UTC instant a clock reads `at` on `day` in `zone`. On fall-back night a time inside the repeated hour is
    two instants: `fold` 0 is the first, 1 the second. A time in the hour spring-forward skips is read as the hour
    after it. Times are compared as instants, never as wall-clock times of one zone, which ignore the repeat."""
    return datetime.combine(day, at, zone).replace(fold=fold).astimezone(UTC)


def _words(t: datetime) -> str:
    return t.strftime("%I:%M %p").lstrip("0")


def when_words(when: datetime, now: datetime | None = None) -> str:
    """A time as the owner reads it: "3:00 PM" today, "Oct 14, 3:00 AM" another day."""
    local, today = when.astimezone(owner_zone()), (now or utc_now()).astimezone(owner_zone()).date()
    clock = local.strftime("%I:%M %p").lstrip("0")
    return clock if local.date() == today else f"{local.strftime('%b')} {local.day}, {clock}"


def window_words(s: Settings, now: datetime | None = None) -> str:
    """The window in the owner's own time: "8:00 AM to 2:00 PM"."""
    now = now or datetime.now(UTC)
    w = _window_on(now.astimezone(ZoneInfo(s.peak_zone)).date(), s, any_day=True)
    if w is None:
        return "not set"
    zone = owner_zone()
    return f"{_words(w[0].astimezone(zone))} to {_words(w[1].astimezone(zone))}"


def peak_view(s: Settings, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    ends = peak_ends(s, now)
    return {"avoid": bool(s.avoid_peak), "window": window_words(s, now), "start": s.peak_start, "end": s.peak_end,
            "zone": s.peak_zone, "now": ends is not None and bool(s.avoid_peak),
            "resumes_at": ends.isoformat() if ends and s.avoid_peak else None,
            "resumes_words": _words(ends.astimezone(owner_zone())) if ends and s.avoid_peak else None}


#: What a refusal adds to say how to run the work anyway; a screen that cannot offer the checkbox leaves it off.
BLACKOUT_HINT = " To run it now, uncheck \"Avoid Claude's peak hours\" on the Missions tab of Agent Settings."


def blackout(s: Settings, now: datetime | None = None) -> str | None:
    """Why Claude work is refused right now, or None: inside the peak window with the box ticked, nothing runs
    through Claude, not even by hand (docs/PRD.md 25.8)."""
    now = now or datetime.now(UTC)
    ends = peak_ends(s, now)
    if not s.avoid_peak or ends is None:
        return None
    return f"Claude's peak hours: no Claude work until {_words(ends.astimezone(owner_zone()))}." + BLACKOUT_HINT


class PeakHours(Conflict):
    """Claude work asked for inside the peak window the owner chose to avoid; the message says until when."""


async def refuse_in_blackout(session: AsyncSession, owner: str) -> None:
    """Refuse Claude work inside the peak window when the owner asked to avoid it (docs/PRD.md 25.8)."""
    why = blackout((await profile_store.current(session, owner)).settings)
    if why:
        raise PeakHours(why)


def finish_moment(started: datetime, finish_by: str | None) -> datetime | None:
    """The first time `finish_by` (owner's time of day) comes after a run started."""
    at = clock(finish_by)
    if at is None:
        return None
    zone = owner_zone()
    day = started.astimezone(zone).date()
    # The first instant after the start that the clock reads `at`: on fall-back night that may be the second pass
    # through the repeated hour.
    return next(m for d in (day, day + timedelta(days=1)) for fold in (0, 1)
                if (m := wall_moment(d, at, zone, fold)) > started)
