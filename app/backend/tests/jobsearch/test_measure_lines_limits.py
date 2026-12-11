"""The `limits` measure parts (docs/PRD.md path 50.5; G16, G17), built from fixture doors in the real shapes.
Everything is made up."""

from datetime import date, datetime

from app.jobsearch import figures
from app.jobsearch.figures.lines import limits

DAY = date(2026, 12, 2)
T = datetime(2026, 12, 2)


def _storage(covered=True, failed=0, last=True):
    return {"last_backup": {"at": "2026-12-02T06:41:00", "seconds": 12.0, "mb": 1843.0, "ok": True} if last else None,
            "size_trend_mb": [], "covered": covered, "failed_attempts": failed, "disk_free_gb": 212.4,
            "bodies": {"owed": 5, "eta_days": 2.0}}


async def _build(monkeypatch, doors):
    async def fake(names, session, owner, day, start, end):
        return doors

    monkeypatch.setattr(figures, "door_of", fake)
    return await limits.build(None, "o", DAY, T, T)


async def test_the_backup_part_maps_the_storage_door_and_drops_seconds_and_bodies(monkeypatch):
    got = await _build(monkeypatch, {"storage": _storage()})
    assert got["backup"] == {"last_at": "2026-12-02T06:41:00", "covered": True, "failed_last": False,
                             "size_mb": 1843.0, "free_gb": 212.4}


async def test_covered_false_stays_false(monkeypatch):
    got = await _build(monkeypatch, {"storage": _storage(covered=False, last=False)})
    assert got["backup"]["covered"] is False and got["backup"]["last_at"] is None


async def test_a_failure_the_day_did_not_cover_is_failed_last(monkeypatch):
    got = await _build(monkeypatch, {"storage": _storage(covered=False, failed=1)})
    assert got["backup"]["failed_last"] is True


async def test_a_failure_followed_by_a_covering_backup_says_nothing(monkeypatch):
    got = await _build(monkeypatch, {"storage": _storage(covered=True, failed=2)})
    assert got["backup"]["failed_last"] is False


async def test_no_backup_recorded_gives_backup_null(monkeypatch):
    got = await _build(monkeypatch, {})
    assert got["backup"] is None


async def test_silent_keeps_the_top_three_with_plain_labels(monkeypatch):
    by_kind = {"stuck_runs_closed": 9, "leases_expired": 5, "claims_lapsed": 3, "some_new_kind": 1}
    got = await _build(monkeypatch, {"silent": {"by_kind": by_kind, "total": 18}})
    assert got["silent"]["total"] == 18
    assert got["silent"]["by_kind"] == [
        {"kind": "stuck_runs_closed", "label": "stuck runs closed", "n": 9},
        {"kind": "leases_expired", "label": "leases expired", "n": 5},
        {"kind": "claims_lapsed", "label": "claims lapsed", "n": 3}]


async def test_an_unknown_kind_shows_its_underscores_as_spaces(monkeypatch):
    got = await _build(monkeypatch, {"silent": {"by_kind": {"some_new_kind": 2}, "total": 2}})
    assert got["silent"]["by_kind"][0]["label"] == "some new kind"


async def test_silent_total_zero_gives_silent_null(monkeypatch):
    assert (await _build(monkeypatch, {"silent": {"by_kind": {}, "total": 0}}))["silent"] is None
    assert (await _build(monkeypatch, {}))["silent"] is None
