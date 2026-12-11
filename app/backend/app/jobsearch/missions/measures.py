"""The day's measures, worked out once for the two readers that show them (the owner, 2026-12-02: the 2.51.0 measures;
docs/PRD.md 28.8c, 25.14, 50.5): the owner door's `night.summary` and the page's `GET /missions` (the Schedule tab).
Both read what the engine kept: the day's tally (`work/day_tally.py`: the page browser's use by caller, the hours a
mission was held and why), the day's mission runs (their numbers, `run_counts`) and the grids (`work/hours.py`), and
what the night left (`night_left.py`). Everything here reads on the session it is given and writes nothing, takes no
turn; a day with nothing kept says so (an empty map, a `None`, `complete` false) and invents no zero.

`day` is the door's answer for one day, by caller and by mission. `today` is the page's: one figure object for each
mission, `None` for a mission with nothing to say, computed for the whole list at once (one tally read, one query for
the day's runs). The wording of why a mission was held is one table here (`WHY`)."""

from collections import defaultdict
from collections.abc import Collection, Sequence
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.missions import night_left, record, run_counts
from app.jobsearch.models import Mission, MissionRun
from app.jobsearch.profile import store as profile_store
from app.jobsearch.profile.schema import WEEKDAYS
from app.jobsearch.work import day_tally, hours
from app.timeutil import aware, owner_zone, utc_now

#: The mission each page-browser caller (`browser/use.py` CALLERS) belongs to; `other` belongs to none.
CALLER_MISSION = {"night_read": record.BROWSER, "session": record.BROWSER, "board_visit": record.READ,
                  "research": record.RESEARCH, "catch_up": record.RESEARCH, "launch": record.GO}

#: Why a mission was not started in a ticked hour, in plain words (the reasons `record.skip` is given). A reason this
#: table does not hold is said by its own name.
WHY = {"peak_hours": "Claude peak hours were on", "search_paused": "Search activity was paused",
       "held_wait": "It was due and waited for a limit to lift", "held_skip": "Its start time passed (app down)"}
#: Not a held ticked hour: the clock was outside the grid, which is no reason to show.
OUTSIDE = "outside_ticked_hours"
SKIPS_SHOWN = 3
#: The browser queue's kinds in words (plural, singular), for the backlog line on the Read in your browser and Follow up
#: grids; the order is the line's.
BACKLOG_WORDS = {"read": ("reads", "read"), "source": ("sources", "source"), "listing": ("listings", "listing"),
                 "scan": ("scans", "scan"), "map": ("maps", "map"), "record": ("recordings", "recording")}
_COUNTS = ("looks", "found", "would_not_load", "let_go", "refused", "tabs", "failed", "load_failed", "held")
_SECONDS = ("busy_s", "wait_s")


def _number(value: float) -> int | float:
    return int(value) if float(value).is_integer() else round(float(value), 1)


def _raw_by_caller(sums: dict) -> dict[str, dict[str, float]]:
    """The tally's `pb:<caller>:<name>` sums, by caller."""
    out: dict[str, dict[str, float]] = defaultdict(dict)
    for key, amount in sums.items():
        if key.startswith("pb:") and key.count(":") >= 2:
            _, caller, name = key.split(":", 2)
            out[caller][name] = out[caller].get(name, 0) + amount
    return out


def _figures(raw: dict[str, float]) -> dict | None:
    """One caller's (or one mission's) figures from its raw sums; None when nothing was counted."""
    looks = raw.get("looks", 0)
    out: dict = {name: int(raw.get(name, 0)) for name in _COUNTS}
    out.update({name: _number(raw.get(name, 0)) for name in _SECONDS})
    out["seconds_per_look"] = round(raw.get("look_s", 0) / looks, 1) if looks else None
    return out if any(out[n] for n in (*_COUNTS, *_SECONDS)) else None


def page_browser_by_caller(sums: dict) -> dict[str, dict]:
    """`{caller: {looks, found, would_not_load, let_go, refused, tabs, busy_s, wait_s, seconds_per_look, failed,
    load_failed, held}}` for each caller the day counted anything for."""
    found = {caller: _figures(raw) for caller, raw in _raw_by_caller(sums).items()}
    return {caller: figures for caller, figures in sorted(found.items()) if figures is not None}


def page_browser_of(sums: dict, mission_key: str) -> dict | None:
    """The page browser's use summed over the callers of one mission, with the screen's names for the times, or None."""
    total: dict[str, float] = defaultdict(float)
    for caller, raw in _raw_by_caller(sums).items():
        if CALLER_MISSION.get(caller) == mission_key:
            for name, amount in raw.items():
                total[name] += amount
    got = _figures(total)
    if got is None:
        return None
    return {"looks": got["looks"], "found": got["found"], "would_not_load": got["would_not_load"],
            "let_go": got["let_go"], "seconds_per_look": got["seconds_per_look"], "busy_seconds": got["busy_s"],
            "waiting_seconds": got["wait_s"]}


def backlog_of(door: dict | None, mission_key: str) -> dict | None:
    """What waits in the browser queue for one mission's grid, from the `backlog` figure's door: `{kinds: [{kind, label,
    waiting, oldest_hours, per_hour, nights_to_clear}]}` for each kind with something waiting, or None (also for a
    mission that is neither Read in your browser nor Follow up). A rate or a nights figure not known is None."""
    mine = ((door or {}).get("by_kind") or {}).get(mission_key)
    if mission_key not in (record.BROWSER, record.FOLLOWUP) or not mine:
        return None
    kinds = []
    for kind in BACKLOG_WORDS:
        got = mine.get(kind) or {}
        waiting = int(got.get("waiting_now") or 0)
        if waiting >= 1:
            kinds.append({"kind": kind, "label": BACKLOG_WORDS[kind][waiting == 1], "waiting": waiting,
                          "oldest_hours": got.get("oldest_hours"), "per_hour": got.get("settled_per_hour"),
                          "nights_to_clear": got.get("nights_to_clear")})
    return {"kinds": kinds} if kinds else None


def skips_of(by_reason: dict[str, list[str]]) -> list[dict]:
    """The latest held spells, newest first, at most `SKIPS_SHOWN`: each `{at, why}` where `at` is the last hour of a
    run of consecutive hours held for one reason (an hour of the same reason after the last folds into it)."""
    spells: list[tuple[datetime, str]] = []
    for reason, cells in by_reason.items():
        if reason == OUTSIDE:
            continue
        moments = sorted({datetime.fromisoformat(c) for c in cells})
        for i, moment in enumerate(moments):
            if i + 1 == len(moments) or moments[i + 1] - moment > timedelta(hours=1):
                spells.append((moment, reason))
    spells.sort(key=lambda s: s[0], reverse=True)
    return [{"at": moment.isoformat(), "why": WHY.get(reason, reason.replace("_", " ").capitalize())}
            for moment, reason in spells[:SKIPS_SHOWN]]


def _held_cells(sets: dict) -> dict[str, dict[str, list[str]]]:
    """The tally's `skip:<mission>:<reason>` sets, as `{mission: {reason: [hour, ...]}}`."""
    out: dict[str, dict[str, list[str]]] = defaultdict(dict)
    for name, cells in sets.items():
        if name.startswith("skip:") and name.count(":") >= 2:
            _, key, reason = name.split(":", 2)
            out[key][reason] = sorted(cells)
    return out


def _grid_hour(s, key: str, cell: datetime) -> bool:
    """Whether the owner ticked the cell on the mission's grid (the grid as set, before any peak mask)."""
    local = cell.astimezone(owner_zone())
    return local.hour in ((s.run_hours or {}).get(key) or {}).get(WEEKDAYS[local.weekday()], ())


def _day_cells(day: date, now: datetime) -> list[datetime]:
    """Each hour cell of the owner's day that has begun by `now`."""
    out, cell, end = [], hours.cell_start(hours.day_start(day)), hours.day_end(day)
    while cell < end and cell <= now:
        out.append(cell)
        cell += hours.HOUR
    return out


def _ran_cells(spans: list[tuple[datetime, datetime]]) -> set[datetime]:
    out: set[datetime] = set()
    for began, ended in spans:
        cell = hours.cell_start(began)
        while cell <= ended and len(out) < 400:
            out.add(cell)
            cell += hours.HOUR
    return out


def _tallied_cells(sets: dict, key: str) -> set[datetime]:
    """The hour cells the tally's `ran:<mission>` set holds: hours a mission worked without opening a run (Follow up,
    whose code-only items settle in the browser queue; `browser/handback.py`)."""
    out: set[datetime] = set()
    for item in sets.get(f"ran:{key}") or ():
        try:
            out.add(datetime.fromisoformat(item))
        except ValueError:
            continue
    return out


def _held_in_ticked(s, key: str, held: dict[str, list[str]]) -> dict[str, list[str]]:
    """The held hours of a mission that the owner ticked on its grid: a cell the grid does not tick is no hour it
    was owed, however many looks the peak hours or a pause made in it (deep review 2, item 68)."""
    out: dict[str, list[str]] = {}
    for reason, cells in held.items():
        kept = [c for c in cells if _grid_hour(s, key, datetime.fromisoformat(c))]
        if kept:
            out[reason] = kept
    return out


async def _overnight(session: AsyncSession, owner: str, day: date) -> list[tuple[MissionRun, str]]:
    """The runs that began before the owner's day and were still going at its start: their hours after midnight were
    worked in this day too (deep review 2, item 69). Only their spans are used, never their numbers: a run's numbers
    are the day it began's."""
    return [(run, key) for run, key in (await session.execute(
        select(MissionRun, Mission.key).join(Mission, Mission.id == MissionRun.mission_id).where(
            MissionRun.owner == owner, MissionRun.started_at < hours.day_start(day),
            (MissionRun.ended_at.is_(None) & (MissionRun.outcome == "running"))
            | (MissionRun.ended_at >= hours.day_start(day))).order_by(MissionRun.started_at))).all()]


def _hours_of(s, key: str, cells: list[datetime], spans: list[tuple[datetime, datetime]], held: dict,
              tallied: Collection[datetime] = ()) -> dict:
    ticked = [c for c in cells if _grid_hour(s, key, c)]
    held = _held_in_ticked(s, key, held)
    if key == record.BROWSER:  # idle runs stay open for hours: an hour counts when a run began in it (or a tally mark)
        spans = [(began, began) for began, _ in spans]
    ran = (_ran_cells(spans) | set(tallied)) & set(ticked)
    return {"ticked_hours": len(ticked), "ran_hours": len(ran), "did_not_run_hours": len(ticked) - len(ran),
            "held": {reason: len(got) for reason, got in sorted(held.items()) if reason != OUTSIDE and got}}


async def _runs(session: AsyncSession, owner: str, day: date) -> list[tuple[MissionRun, str]]:
    return [(run, key) for run, key in (await session.execute(
        select(MissionRun, Mission.key).join(Mission, Mission.id == MissionRun.mission_id).where(
            MissionRun.owner == owner, MissionRun.started_at >= hours.day_start(day),
            MissionRun.started_at < hours.day_end(day)).order_by(MissionRun.started_at))).all()]


def _spans(runs: list[tuple[MissionRun, str]], now: datetime) -> dict[str, list[tuple[datetime, datetime]]]:
    """Each mission's hours of work. The catch-up (an IMPORT run opened under Analyse the finds) is the research
    mission's work, so its span goes to Research employers; any other IMPORT run is beside a mission's own run, not its
    schedule, and has no span."""
    out: dict[str, list[tuple[datetime, datetime]]] = defaultdict(list)
    for run, key in runs:
        if run.started_by == record.IMPORT:
            if key != record.ANALYSE:
                continue
            key = record.RESEARCH
        began = aware(run.started_at) or now
        out[key].append((began, aware(run.ended_at) or now))
    return out


def totals(runs: Sequence[tuple[MissionRun, str]], counts: Sequence[dict | None]) -> dict[str, dict]:
    """`{mission: {runs, seconds, items, page_loads, usd, idle_runs}}` over the day's runs and their numbers. A figure
    no run of the mission had is None, not a zero."""
    sums: dict[str, dict] = {}
    for (_, key), got in zip(runs, counts, strict=True):
        row = sums.setdefault(key, {"runs": 0, "seconds": None, "items": 0, "page_loads": None, "usd": None,
                                    "idle_runs": 0})
        row["runs"] += 1
        got = got or {}
        row["items"] += int(got.get("items") or 0)
        row["idle_runs"] += 1 if got.get("idle") else 0
        for name in ("seconds", "page_loads", "usd"):
            if got.get(name) is not None:
                row[name] = (row[name] or 0) + got[name]
    for row in sums.values():
        row["usd"] = None if row["usd"] is None else round(row["usd"], 4)
    return sums


async def day(session: AsyncSession, owner: str, day: date, runs: list[tuple[MissionRun, str]] | None = None,
              now: datetime | None = None) -> dict:
    """The door's measures for one day: `{day, page_browser, held, left}` (see the module)."""
    now = now or utc_now()
    tally = await day_tally.read(session, owner, day)
    runs = await _runs(session, owner, day) if runs is None else runs
    s = (await profile_store.current(session, owner)).settings
    held_cells, cells = _held_cells(tally.get("sets") or {}), _day_cells(day, now)
    spans = _spans([*runs, *await _overnight(session, owner, day)], now)
    held: dict[str, dict] = {}
    if tally.get("first_at") or held_cells or runs:
        for key in record.KINDS:
            tallied = _tallied_cells(tally.get("sets") or {}, key)
            got = _hours_of(s, key, cells, spans.get(key, []), held_cells.get(key, {}), tallied)
            if got["held"] or spans.get(key) or tallied or got["ticked_hours"]:
                held[key] = got
    return {"day": day.isoformat(), "page_browser": page_browser_by_caller(tally.get("sums") or {}), "held": held,
            "left": await night_left.of(session, owner, day, now)}


async def today(session: AsyncSession, owner: str, now: datetime | None = None) -> dict[str, dict | None]:
    """The page's figures for each mission, for the owner's day that `now` is in: `{mission: {held, ticked_hours,
    ran_hours, did_not_run_hours, idle_runs, left (the read only), page_browser, skips, backlog (the two browser
    grids only)}}`, or None for a mission with no run, no held hour, no page browser use, no backlog and nothing
    left. One tally read and one query for the day's runs; the numbers a run kept are used, none is worked out."""
    now = now or utc_now()
    day_ = hours.day_of(now)
    tally = await day_tally.read(session, owner, day_)
    runs = await _runs(session, owner, day_)
    s = (await profile_store.current(session, owner)).settings
    held_cells, cells = _held_cells(tally.get("sets") or {}), _day_cells(day_, now)
    spans = _spans([*runs, *await _overnight(session, owner, day_)], now)
    idle: dict[str, int] = defaultdict(int)
    for run, key in runs:
        if run.started_by == record.IMPORT:
            continue
        kept = (run.started or {}).get(run_counts.COUNTS)
        idle[key] += 1 if isinstance(kept, dict) and kept.get("idle") else 0
    left = await night_left.of(session, owner, day_, now)
    from app.jobsearch import figures  # here: the figures reach the browser queue, which reaches the missions
    from app.jobsearch.pool import cost_report

    backlog_door = (await figures.door_of(("backlog",), session, owner, day_, *cost_report.window(day_))).get("backlog")
    has_left = any(left["boards"].get(n) is not None for n in ("owed", "done")) or left["texts"]["owed"] is not None
    out: dict[str, dict | None] = {}
    for key in record.KINDS:
        tallied = _tallied_cells(tally.get("sets") or {}, key)
        got = _hours_of(s, key, cells, spans.get(key, []), held_cells.get(key, {}), tallied)
        browser = page_browser_of(tally.get("sums") or {}, key)
        shown_left = left if key == record.READ and has_left else None
        if not (got["held"] or spans.get(key) or tallied or browser or shown_left or backlog_of(backlog_door, key)):
            out[key] = None
            continue
        out[key] = {**got, "idle_runs": idle[key], "skips": skips_of(_held_in_ticked(s, key, held_cells.get(key, {}))),
                    **({"left": shown_left} if shown_left else {}), **({"page_browser": browser} if browser else {}),
                    **({"backlog": waiting} if (waiting := backlog_of(backlog_door, key)) else {})}
    return out

