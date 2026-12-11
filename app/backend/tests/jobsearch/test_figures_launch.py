"""Figure `launch` (docs/PRD.md path 50.5, G14): every Launch run is kept, compact, and the door says what each run did:
tabs opened against roles taken, cents a tab, roles closed at the check by reason, and the packets' queue wait against
work minutes. Door only. Made-up roles, packets and seat runs; an injected day."""

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import figures
from app.jobsearch.browser import go as apply_go
from app.jobsearch.browser import go_status
from app.jobsearch.figures import launch
from app.jobsearch.models import GoRun, Opportunity, Packet, SeatRun
from app.jobsearch.owner_actions import runner
from app.jobsearch.writing import packets
from tests.builders import counted
from tests.jobsearch.test_apply_go_tabs import GONE_AT_ENTRY, _go, _world
from tests.jobsearch.test_go_checks import _packet, pages, role  # noqa: F401
from tests.support import OWNER, fake_open_links

DAY = datetime(2026, 12, 2, tzinfo=UTC)
START, END = DAY, DAY + timedelta(days=1)


def _record(hour: int, **more) -> dict:
    at = DAY + timedelta(hours=hour)
    ended = (at + timedelta(minutes=30)).isoformat()
    return {"pressed_at": at.isoformat(), "begun_at": at.isoformat(), "ended_at": ended,
            "outcome": "done", "roles_taken": 3, "roles_opened": 2, "closed_at_check": 0, **more}


async def _keep(*records: dict) -> None:
    async with db.session_factory()() as session:
        session.add(GoRun(owner=OWNER, state={}, kpi={"runs": list(records)}))
        await session.commit()


async def _figure():
    async with db.read_session_factory()() as session:
        return await launch.section(session, OWNER, DAY.date(), START, END)


async def _seated(slug: str, at: datetime, minutes: list[tuple[int, int]], usd: float, *, launch_asked=True) -> None:
    """A finished packet asked at `at`, whose seats ran at the given (start, end) minutes after it, costing `usd`."""
    async with db.session_factory()() as session:
        found = (await session.scalars(select(Opportunity).where(Opportunity.slug == slug))).one()
        instance = uuid.uuid4()
        packet = Packet(owner=OWNER, role_id=found.id, version=1, status="ready", brief={}, resume={}, letter={},
                        comp={}, reasoning={}, checks=[], instance_id=instance, created_at=at,
                        written_at=at + timedelta(minutes=max(e for _, e in minutes)))
        if launch_asked:
            packets.mark_launched(packet)
        session.add(packet)
        for first, last in minutes:
            session.add(SeatRun(owner=OWNER, wait_id=uuid.uuid4(), instance_id=instance, process_key="jobsearch_packet",
                                element="Compose", model="sonnet", started_at=at + timedelta(minutes=first),
                                ended_at=at + timedelta(minutes=last), ok=True, cost_usd=usd / len(minutes)))
        await session.commit()


async def test_an_install_with_no_run_says_nothing(js):
    assert await _figure() is None


async def test_a_run_outside_the_day_is_not_the_days(js):
    await _keep(_record(-5))
    assert await _figure() is None


async def test_a_run_after_twenty_kept_ones_keeps_them_all_where_the_old_cap_would_drop_the_first(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("a", fit=9))
    await _packet("a", "ready")
    await _keep(*(_record(1, n=i) for i in range(20)))
    await _go()
    async with db.session_factory()() as session:
        row = await session.get(GoRun, OWNER)
        assert row is not None
        runs = row.kpi["runs"]
    assert len(runs) == 21 and runs[0]["n"] == 0, "the first run is still there"
    assert all(len(json.dumps(r)) < 1024 for r in runs), "each record stays compact"


async def test_the_press_keeps_every_earlier_run_not_the_last_nineteen(js):
    old = [_record(1, n=i) for i in range(25)]
    await _keep(*old)
    async with db.session_factory()() as session:
        await go_status.ask(session, OWNER)
        await session.commit()
    async with db.session_factory()() as session:
        row = await session.get(GoRun, OWNER)
        assert row is not None and len(row.kpi["runs"]) == 26


async def test_a_run_of_five_tabs_and_four_packets_at_forty_cents_is_eight_cents_a_tab(js):
    await _world(*(role(s, fit=9) for s in "abcd"))
    await _keep(_record(2, roles_taken=6, roles_opened=5))
    at = DAY + timedelta(hours=2, minutes=1)
    for s in "abcd":
        await _seated(s, at, [(0, 2)], 0.10)
    got = await _figure()
    assert got is not None
    [run] = got.door["runs"]
    assert run["tabs"] == 5 and run["taken"] == 6 and run["cents_per_tab"] == 8.0 and run["packets"] == 4


async def test_queue_wait_is_the_packets_time_not_spent_in_a_seat_and_work_is_the_time_in_seats(js):
    await _world(role("a", fit=9))
    await _keep(_record(3))
    at = DAY + timedelta(hours=3, minutes=1)
    await _seated("a", at, [(4, 6), (8, 10)], 0.2)  # asked at 0, done at 10: 4 minutes in seats, 6 waiting
    got = await _figure()
    assert got is not None
    [run] = got.door["runs"]
    assert run["work_min"] == 4.0 and run["queue_wait_min"] == 6.0


async def test_a_packet_launch_did_not_ask_for_is_not_the_runs(js):
    await _world(role("a", fit=9))
    await _keep(_record(3))
    await _seated("a", DAY + timedelta(hours=3, minutes=1), [(0, 2)], 0.5, launch_asked=False)
    got = await _figure()
    assert got is not None
    [run] = got.door["runs"]
    assert run["packets"] == 0 and run["cents_per_tab"] is None


async def test_the_door_gives_the_days_runs_and_the_last_in_full(js):
    await _keep(_record(1), _record(5, closed_reasons={"The posting is gone.": 2}, closed_at_check=2))
    got = await _figure()
    assert got is not None
    assert [r["pressed_at"][11:13] for r in got.door["runs"]] == ["01", "05"]
    last = got.door["last"]
    assert last["closed_reasons"] == {"The posting is gone.": 2} and last["minutes_to_window"] is None
    assert last["outcome"] == "done"


@pytest.mark.usefixtures("pages")
async def test_a_role_closed_at_the_check_is_counted_under_its_reason(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("a", fit=9), role("gone", fit=8, **GONE_AT_ENTRY, **counted()))
    await _packet("a", "ready")
    await _go()
    async with db.session_factory()() as session:
        row = await session.get(GoRun, OWNER)
        assert row is not None
        [kept] = row.kpi["runs"]
    assert kept["closed_at_check"] == 1
    assert sum(kept["closed_reasons"].values()) == 1 and all(isinstance(k, str) and k for k in kept["closed_reasons"])


async def test_night_summary_carries_the_launch_figure_and_the_screen_payloads_do_not(js):
    await _keep(_record(2))
    async with db.session_factory()() as session:
        got = (await runner.read(session, OWNER, "night.summary", {"night": "2026-12-02"}))["result"]
    assert got["measures"]["launch"]["runs"][0]["tabs"] == 2
    assert "last" not in await go_status.stored(OWNER), "door only: the Launch screen's payload is unchanged"
    assert "launch" in figures.SECTIONS
