"""The `profile` screen's measure parts (docs/PRD.md path 50.5; G11): what the newest re-score did, after a profile
edit, a release or an ask. Numbers only; the screen words them. Per-stage moves and the backlog stay in the door."""

from app.jobsearch import figures

PARTS = ('rescore',)


def _rescore(door) -> dict | None:
    passes = (door or {}).get('passes') or ()
    if not passes:
        return None
    one = max(passes, key=lambda p: p.get('started_at') or '')
    finished = bool(one.get('finished'))
    return {'at': one.get('started_at'), 'trigger': one.get('trigger'),
            'roles': (one.get('roles') or 0) if finished else 0,
            'moved': sum((one.get('moved') or {}).values()) if finished else 0,
            'minutes': one.get('minutes') if finished else None, 'finished': finished}


async def build(session, owner, day, start, end) -> dict:
    doors = await figures.door_of(PARTS, session, owner, day, start, end)
    return {'rescore': _rescore(doors.get('rescore'))}
