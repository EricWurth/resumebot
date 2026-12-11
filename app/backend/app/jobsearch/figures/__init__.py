"""The figures hook: one registry every night measure plugs into (docs/PRD.md path 50.5).

A measure is one module here with `async def section(session, owner, day, start, end) -> Figure | None`, registered by
name. `Figure.door` is everything the measure says. night.summary returns it under `measures`, and the owner's screens
read their part through `figures/lines` (`GET /api/v1/measures/{screen}`). A section returns None when the day recorded
nothing (never an invented zero), runs on a reader session, takes no turn and writes nothing. A recording is a
day_tally add at the place the event happens, never a new column. The modules are imported by name below, in the
report's priority order, so a later lane edits only its own.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Figure:
    """What one measure says for one day: `door` is the whole answer, as plain JSON values."""

    door: dict = field(default_factory=dict)


Section = Callable[..., Awaitable["Figure | None"]]
SECTIONS: dict[str, Section] = {}


def register(name: str) -> Callable[[Section], Section]:
    """Put a section in the registry under `name`; the order of registration is the order of the answer."""
    def put(fn: Section) -> Section:
        SECTIONS[name] = fn
        return fn
    return put


async def door(session, owner: str, day: date, start: datetime, end: datetime) -> dict:
    """Every section's door part by name. A section with nothing to say is absent; one that fails is logged and left
    out, and never fails the answer."""
    out: dict = {}
    for name, section in list(SECTIONS.items()):
        try:
            got = await section(session, owner, day, start, end)
        except Exception:
            log.exception("figure %s failed and is left out", name)
            continue
        if got is not None:
            out[name] = got.door
    return out


async def door_of(names, session, owner: str, day: date, start: datetime, end: datetime) -> dict:
    """The door parts of the named sections only, as `door` does it (one that fails is logged and left out): what the
    measure lines on the owner's screens read (`figures/lines`)."""
    out: dict = {}
    for name in names:
        section = SECTIONS.get(name)
        if section is None:
            continue
        try:
            got = await section(session, owner, day, start, end)
        except Exception:
            log.exception("figure %s failed and is left out", name)
            continue
        if got is not None:
            out[name] = got.door
    return out


# Imported last, so each module finds `register` above.
from app.jobsearch.figures import (  # noqa: E402, F401
    backlog,
    by_job,
    claude_yield,
    funnel,
    launch,
    owner_waits,
    refusals,
    rescore,
    sessions,
    silent,
    site_learning,
    storage,
    writers,
)

# The report's priority order: g2, g7, g3, g13, g10, g14, g6, g16, g17, g11, g12, g15.
ORDER = ("by_job", "sessions", "site_learning", "refusals", "funnel", "launch", "backlog", "silent", "storage",
         "rescore", "claude_yield", "owner_waits", "writers")
SECTIONS.update({name: SECTIONS.pop(name) for name in ORDER})
