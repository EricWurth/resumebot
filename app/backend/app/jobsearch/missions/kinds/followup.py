"""Follow up: the code-only part of the browser's queue (docs/PRD.md 25.10, 32.6; the owner, 2026-12-03: "yes to the
split"): the source, read and listing items of the roles in Followup needed, which the app's own code takes and no
Claude session ever does (`browser/takeable.follows_up`). It has a grid of its own, and Read in your browser's grid
governs the session and browser work alone. The app's code worker runs by that grid; there is nothing to start, so
Run now is refused in words that say so. Both grids share one page browser, so hours that overlap compete for it."""

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.missions.kinds.base import Kind, Seed, Start
from app.jobsearch.missions.record import FOLLOWUP, RUNS_BY_ITS_GRID, MissionError
from app.jobsearch.models import Mission


class Followup(Kind):
    key = FOLLOWUP
    name = "Follow up"
    activity = "following-up"
    needs_claude = False
    group = None
    elsewhere = True
    refuses_run = RUNS_BY_ITS_GRID
    defaults = {}

    def first(self, last_search: datetime | None) -> Seed:
        return Seed(playbook=None, schedule={"kind": "outside"}, settings={}, state="on")

    def done_when(self, settings: dict) -> str | None:
        return "every Followup needed role has its posting text or is closed"

    async def start(self, session: AsyncSession, owner: str, mission: Mission, by: str) -> Start:
        """Nothing the app starts: its code worker takes the items in the ticked hours of the grid."""
        raise MissionError(RUNS_BY_ITS_GRID)


KIND = Followup()
