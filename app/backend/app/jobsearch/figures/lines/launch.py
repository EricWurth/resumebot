"""The `launch` screen's measure parts (docs/PRD.md path 50.5; G14, G15): the last Launch run of the day and what the
owner waited on (jobs he added, the check). Numbers only; the screen words them. Queue wait against work minutes, parse
clicks and engine ask times stay in the doors."""

from app.jobsearch import figures

PARTS = ('last', 'waits')
DOORS = ('launch', 'owner_waits')


def _last(door) -> dict | None:
    row = (door or {}).get('last')
    if not row:
        return None
    reasons = row.get('closed_reasons') or {}
    return {'at': row.get('pressed_at'), 'tabs': row.get('tabs') or 0, 'roles': row.get('taken') or 0,
            'cents_per_tab': row.get('cents_per_tab'),
            'closed_at_check': [{'reason': why, 'n': n} for why, n in reasons.items() if n]}


def _waits(door) -> dict | None:
    added = (door or {}).get('added_job') or {}
    check = ((door or {}).get('check_click_seconds') or {}).get('median')
    text, score = added.get('median_minutes_to_text'), added.get('median_minutes_to_score')
    if text is None and score is None and check is None:
        return None
    return {'added_job_minutes_to_text': text, 'added_job_minutes_to_score': score, 'n': added.get('n') or 0,
            'check_click_seconds': check}


async def build(session, owner, day, start, end) -> dict:
    doors = await figures.door_of(DOORS, session, owner, day, start, end)
    return {'last': _last(doors.get('launch')), 'waits': _waits(doors.get('owner_waits'))}
