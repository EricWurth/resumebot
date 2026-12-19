"""The one gate in front of everything the schedule starts (docs/PRD.md 25.10, the owner, 2026-11-28: "nothing scheduled
runs outside ticked hours"), and "Pause search activity".

**Rule B.** Searching, the mail, research, ranking and every read of the network that the schedule or the pool starts of
its own wait for a ticked hour of the grid of the mission they belong to (`hours.in_ticked`). What the owner starts
himself (Run now, Wake up, Launch, a packet he asked for, a door run, the re-ranking his own profile edit asks for) runs
at any hour, and so does the code that only touches the database (the pipeline's settling and sifting, the work queue,
the minute and hour ticks, the sweep of stuck runs).

**Which grid.** A mission's work is governed by its own grid. A scheduled rung of the pool that has no mission of its
own is governed by the grid of the work it is nearest to (`RUNG_GRIDS`): the maps and a site's learning by the missions
that search (`SEARCHING`), and the packets, the interview prep, the reads of a header and the tagging by
Analyse the finds. The peak-hours mask is the clock's (`hours.in_ticked` reads it for the missions that need Claude).

**Pause search activity.** One engine fact (`PAUSED`) the owner sets and clears (`missions/routes.py`). While it stands
nothing the schedule runs starts, a scheduled run in flight stops after its current item (`missions.core.advance`), the
browser stays open and the rest of the app (the owner's own work, the pipeline, the page) goes on. It holds the schedule
and nothing else: Agent Settings' "Pause all" holds the Claude session kinds, a mission's own pause holds that mission,
and none of the three stops work the owner started.

**The backup's hold.** From 23:30 to 00:30, while the nightly backup is due and blocked, the new scheduled work of
Research employers and Analyse the finds alone does not start (`night_backup.holding`; docs/PRD.md 17.11)."""

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch import facts
from app.jobsearch.profile.schema import Settings
from app.jobsearch.work import hours
from app.timeutil import utc_now

#: The engine fact that holds the moment the owner paused search activity; there is none while it runs.
PAUSED = "schedule:paused"

#: The missions that search: the scout, the reads of boards, the browser's queue and Follow up (its code-only part).
#: What the owner adds (a site, a job's text) and the maps and a site's learning wait for a ticked hour of these.
SEARCHING: tuple[str, ...] = ("read_boards", "scout_boards", "read_browser", "followup")

#: The grid that governs each rung of the pool's order (`work_order`), by the rung's key: the missions it is the work
#: of. A rung left out (the owner's own: Launch, the parser, a check of his roles, Find Gaps, the packets he asked for)
#: is never held by a grid.
RUNG_GRIDS: dict[str, tuple[str, ...]] = {
    "mail": ("read_mail",),
    "map": SEARCHING,
    "browser": ("read_boards", "read_browser"),
    "site_learning": SEARCHING,
    "night_packets": ("analyse_finds",),
    "coach": ("analyse_finds",),
    "facts": ("analyse_finds",),
    "employer_research": ("research_employers",),
    "analysis": ("analyse_finds",),
    "search": ("scout_boards",),
    "tagging": ("analyse_finds",),
}

#: What a step's name is prefixed with among the kinds a pull is told not to start (`session_kinds._look`).
STEP_PREFIX = "step:"

#: The grid of each step of the pool's pull (`pool/pull.py`): role research and ranking are Analyse the finds', an
#: employer's research is Research employers', the search is the scout's.
STEP_GRIDS: dict[str, tuple[str, ...]] = {
    "research": ("analyse_finds",),
    "employer": ("research_employers",),
    "rank": ("analyse_finds",),
    "search": ("scout_boards",),
}


#: The missions whose new scheduled work the nightly backup's deadline holds (`night_backup.holding`, PRD 17.11).
BACKUP_HELD: frozenset[str] = frozenset({"research_employers", "analyse_finds"})


def _held(grid: hours.Mission, now: datetime | None) -> bool:
    """Whether the nightly backup's deadline holds the new scheduled work of this grid: only a grid of Research
    employers and Analyse the finds alone (`night_backup.holding`, docs/PRD.md 17.11). Every other grid is answered
    before the backup's module is imported: it imports half the app, and the gate is on hot paths (found in the 2.55.3
    check, where a first import inside a read's time box cost a test its boards)."""
    keys = hours._keys(grid)
    if not keys or not set(keys) <= BACKUP_HELD:
        return False
    from app.jobsearch.work import night_backup

    return night_backup.holding(now or hours.utc_now())


async def paused(session: AsyncSession, owner: str) -> bool:
    """Whether the owner paused search activity (and has not resumed it). It only reads."""
    return await facts.get(session, owner, PAUSED) is not None


async def pause(session: AsyncSession, owner: str, now: datetime | None = None) -> bool:
    """Pause search activity. True when this changed it (it was running). Flushes; the caller commits."""
    if await paused(session, owner):
        return False
    await facts.put(session, owner, PAUSED, (now or utc_now()).isoformat())
    return True


async def resume(session: AsyncSession, owner: str) -> bool:
    """Resume it. True when it was paused. Flushes; the caller commits."""
    return await facts.drop(session, owner, PAUSED)


async def since(session: AsyncSession, owner: str) -> datetime | None:
    """When search activity was paused, or None when it runs."""
    text = await facts.get(session, owner, PAUSED)
    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None


def ticked(settings: Settings, mission: hours.Mission, now: datetime | None = None) -> bool:
    """Whether the owner's clock reads a ticked hour of the mission's grid now (`hours.in_ticked`, called through the
    module so a test that patches the clock binds)."""
    return hours.in_ticked(settings, mission, now)


async def running(session: AsyncSession, owner: str, settings: Settings, mission: hours.Mission,
                  now: datetime | None = None) -> bool:
    """Whether the schedule may start the mission's work now: a ticked hour of its grid, and search activity not
    paused. The gate for everything that starts by the clock; what the owner starts by hand never asks it."""
    return ticked(settings, mission, now) and not _held(mission, now) and not await paused(session, owner)


def rung_open(settings: Settings, rung: str, now: datetime | None = None) -> bool:
    """Whether the grid of the rung's work reads a ticked hour now. A rung with no grid is never held."""
    grid = RUNG_GRIDS.get(rung)
    return True if grid is None else ticked(settings, grid, now) and not _held(grid, now)


def step_open(settings: Settings, step: str, now: datetime | None = None) -> bool:
    """The same for a step of the pool's pull."""
    grid = STEP_GRIDS[step]
    return ticked(settings, grid, now) and not _held(grid, now)
