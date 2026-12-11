"""A varied start for a part of a mission that runs at a time of day of its own (`Kind.parts`): the part starts a random
number of minutes after its time, 0 to `MAX_MINUTES`, so a board is not read at the same minute every day (the owner,
2026-11-19). The number is drawn once for a day and a time and kept as a fact (`facts.py`, `read_offset:<date>:<time>`),
so a restart in between does not draw it again. `draw` is the one place that picks the number: a test replaces it."""

import random
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch import facts
from app.timeutil import owner_zone

MAX_MINUTES = 40
FACT = "read_offset:"


def draw() -> int:
    """A fresh number of minutes, 0 to `MAX_MINUTES`."""
    return random.randint(0, MAX_MINUTES)


def key_of(moment: datetime) -> str:
    local = moment.astimezone(owner_zone())
    return f"{FACT}{local.date().isoformat()}:{local:%H:%M}"


async def of(session: AsyncSession, owner: str, moment: datetime) -> timedelta:
    """How long after `moment` (a time a part names, on a day) the part starts: the kept number, else a fresh draw,
    kept. The caller commits."""
    key = key_of(moment)
    saved = await facts.get(session, owner, key)
    minutes = int(saved) if saved is not None and saved.isdigit() else None
    if minutes is None:
        minutes = max(0, min(MAX_MINUTES, draw()))
        await facts.put(session, owner, key, str(minutes))
    return timedelta(minutes=minutes)
