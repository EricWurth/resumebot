"""The `limits` screen's measure parts (docs/PRD.md path 50.5; G16, G17): the day's backup and the silent work that
fixed itself. Numbers only; the screen words them. Seconds, old-bodies ETA and per-attempt detail stay in the door."""

from app.jobsearch import figures

PARTS = ('backup', 'silent')
KINDS_SHOWN = 3
LABELS = {
    'stuck_runs_closed': 'stuck runs closed',
    'jobs_failed_late': 'jobs failed late',
    'leases_expired': 'leases expired',
    'claims_lapsed': 'claims lapsed',
    'searches_resumed': 'searches resumed',
    'todos_dropped': 'to-dos dropped',
    'board_sweeps': 'board sweeps',
    'own_lookups': 'own lookups',
    'wake_retries': 'wake retries',
    'planner_retries': 'planner retries',
    'first_reads': 'first reads',
}


def _backup(door) -> dict | None:
    if not door:
        return None
    last = door.get('last_backup') or {}
    covered = bool(door.get('covered'))
    return {'last_at': last.get('at'), 'covered': covered,
            'failed_last': (door.get('failed_attempts') or 0) > 0 and not covered,
            'size_mb': last.get('mb'), 'free_gb': door.get('disk_free_gb')}


def _silent(door) -> dict | None:
    by_kind = (door or {}).get('by_kind') or {}
    total = (door or {}).get('total') or 0
    if total < 1:
        return None
    top = sorted(by_kind.items(), key=lambda kv: -kv[1])[:KINDS_SHOWN]
    rows = [{'kind': k, 'label': LABELS.get(k) or k.replace('_', ' '), 'n': n} for k, n in top]
    return {'total': total, 'by_kind': rows}


async def build(session, owner, day, start, end) -> dict:
    doors = await figures.door_of(('storage', 'silent'), session, owner, day, start, end)
    return {'backup': _backup(doors.get('storage')), 'silent': _silent(doors.get('silent'))}
