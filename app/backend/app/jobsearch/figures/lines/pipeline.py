"""The `pipeline` screen's measure parts (docs/PRD.md path 50.5; G10): the roles the age gate closed before they were
read, and the open roles that have waited over the funnel's stalled days, by stage. Numbers only; the screen words
them. The door's `lost_to_age` is one figure for the whole day, so it is First Impression's alone, where the age gate
acts before a read; entered, left and the medians stay in the door."""

from app.jobsearch import figures, stages

PARTS = ('notes',)
PARTS_DOORS = ('funnel',)

#: The stage the age gate acts in, before a read.
_AGE_STAGE = 'first_impression'


def stage_key(status: str) -> str:
    """The rail's stage key of a funnel status: a status is its own stage, except the three that end a role."""
    return 'ended' if status in stages.ENDED else status


def _notes(door) -> dict | None:
    if not door:
        return None
    days = door.get('stalled_after_days') or 0
    waited: dict[str, int] = {}
    for status, n in (door.get('stalled') or {}).items():
        if n:
            key = stage_key(status)
            waited[key] = waited.get(key, 0) + int(n)
    aged = int(door.get('lost_to_age') or 0)
    notes = {}
    for key in (*waited, *((_AGE_STAGE,) if aged and _AGE_STAGE not in waited else ())):
        notes[key] = {'aged_out': (aged or None) if key == _AGE_STAGE else None,
                      'waited_over_days': waited.get(key) or None, 'days': days}
    return notes or None


async def build(session, owner, day, start, end) -> dict:
    doors = await figures.door_of(PARTS_DOORS, session, owner, day, start, end)
    return {'notes': _notes(doors.get('funnel'))}

