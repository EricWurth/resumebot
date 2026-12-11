"""The `where` screen's measure parts (docs/PRD.md path 50.5; G3, G13): what learning sites cost and what refusals and
stops held back. Numbers only; the screen words them. Host keys, refusals by path and kind, the group split and the
rounds stay in the door: only counts leave here."""

from app.jobsearch import figures

PARTS = ('site_learning', 'refusals')


def _site_learning(door) -> dict | None:
    if not door:
        return None
    projects = door.get('projects') or {}
    return {'started': projects.get('started') or 0, 'learned': projects.get('succeeded') or 0,
            'given_up': projects.get('given_up') or 0, 'waiting': door.get('waiting') or 0,
            'usd_per_learned': door.get('usd_per_project'), 'days_to_readable': door.get('days_to_readable')}


def _refusals(door) -> dict | None:
    if not door:
        return None
    return {'newly_stopped': len(door.get('stopped_new') or ()), 'lifted': len(door.get('lifted') or ()),
            'waiting_behind_stop': door.get('waiting_reads') or 0, 'robots_unread': door.get('robots_unread') or 0}


async def build(session, owner, day, start, end) -> dict:
    doors = await figures.door_of(PARTS, session, owner, day, start, end)
    return {'site_learning': _site_learning(doors.get('site_learning')), 'refusals': _refusals(doors.get('refusals'))}
