"""The day's cost row when the tunnel's bytes made it first (`fetch/tunnel_meter.py` writes a row holding only
'tunnel' early in the day): `cost_report.note_night` still builds the day's report into it, and keeps the tunnel's
bytes. Fakes only: an injected clock, made-up transcripts."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.fetch import tunnel_meter
from app.jobsearch.models import CostNight
from app.jobsearch.pool import cost_report
from app.settings import settings
from tests.jobsearch.test_cost_report import HAIKU, NIGHT, _assistant, _prompt, _session, _world
from tests.support import OWNER


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr(settings, "timezone", "America/New_York")
    monkeypatch.setattr(cost_report, "utc_now", lambda: datetime(2026, 10, 19, 10, 0, tzinfo=UTC))
    tunnel_meter.reset()
    cost_report._EXAMINED.clear()
    yield
    tunnel_meter.reset()
    cost_report._EXAMINED.clear()


async def _tunnel_only_row() -> None:
    at = datetime(2026, 10, 18, 16, 0, tzinfo=UTC)
    tunnel_meter.note(100, 100, at)
    tunnel_meter.note(5100, 3100, at)
    await tunnel_meter.flush(OWNER)


async def _row() -> CostNight:
    async with db.session_factory()() as session:
        return (await session.execute(select(CostNight).where(CostNight.owner == OWNER))).scalar_one()


def test_a_row_holding_only_the_tunnel_is_not_built():
    assert not cost_report.built(None)
    assert not cost_report.built(CostNight(owner=OWNER, night=NIGHT, total_usd=0, sessions=0, data={}))
    assert not cost_report.built(CostNight(owner=OWNER, night=NIGHT, data={"tunnel": {"total_bytes": 1}}))
    assert cost_report.built(CostNight(owner=OWNER, night=NIGHT, data={"total": {}, "kinds": {}}))


async def test_a_tunnel_only_row_is_built_by_the_day_end_and_keeps_the_tunnel(js, tmp_path):
    await _world(tmp_path)
    await _tunnel_only_row()
    before = await _row()
    assert before.total_usd == 0 and before.data["tunnel"]["total_bytes"] == 8000 and not cost_report.built(before)
    async with db.session_factory()() as session:
        report = await cost_report.note_night(session, OWNER, tmp_path)
        await session.commit()
    assert report and report["night"] == NIGHT.isoformat()
    after = await _row()
    assert after.total_usd > 0 and after.sessions > 0 and cost_report.built(after)
    assert after.data["tunnel"]["total_bytes"] == 8000


async def test_a_day_with_no_session_stays_tunnel_only_and_is_not_read_again(js, tmp_path, monkeypatch):
    (tmp_path / "claude").mkdir()
    await _tunnel_only_row()
    reads = []
    real = cost_report.report_night

    async def counting(*a, **k):
        reads.append(1)
        return await real(*a, **k)

    monkeypatch.setattr(cost_report, "report_night", counting)
    for _ in range(2):
        async with db.session_factory()() as session:
            assert await cost_report.note_night(session, OWNER, tmp_path) is None
    row = await _row()
    assert reads == [1] and not cost_report.built(row) and row.data["tunnel"]["total_bytes"] == 8000


async def test_a_built_row_is_not_rebuilt(js, tmp_path, monkeypatch):
    await _world(tmp_path)
    async with db.session_factory()() as session:
        await cost_report.report_night(session, OWNER, NIGHT, tmp_path)
        await session.commit()
    _session(tmp_path, "scout", "late", [_prompt("Call jobs.profile for your task"), _assistant("z", HAIKU, out=1000)])
    async with db.session_factory()() as session:
        assert await cost_report.note_night(session, OWNER, tmp_path) is None


async def test_working_the_night_out_again_keeps_the_tunnel(js, tmp_path):
    await _world(tmp_path)
    await _tunnel_only_row()
    async with db.session_factory()() as session:
        await cost_report.report_night(session, OWNER, NIGHT, tmp_path)
        await session.commit()
    assert (await _row()).data["tunnel"]["total_bytes"] == 8000


async def test_the_cost_row_waits_for_a_claude_session_alone_not_a_leased_item_or_handler(js, tmp_path, monkeypatch):
    import uuid

    from app.jobsearch.models import BrowserItem
    from app.jobsearch.work.queue import loop as queue_loop
    from app.models.agent import AgentRunner

    at = datetime(2026, 10, 19, 4, 0, tzinfo=UTC)
    await _world(tmp_path)
    monkeypatch.setattr(queue_loop, "handlers_running", lambda besides=(): 1)
    async with db.session_factory()() as session:
        session.add(BrowserItem(id=uuid.uuid4(), owner=OWNER, kind="listing", target="t", link="https://x.test/a",
                                domain="x.test", state="leased", tries=0, next_at=at, priority=1, order_at=at,
                                code_only=False, created_at=at, leased_by="w", lease_until=at))
        runner = AgentRunner(owner=OWNER, name="session-1", state="working", kind="scout",
                             since=datetime(2026, 10, 19, 9, 55, tzinfo=UTC),
                             seen_at=datetime(2026, 10, 19, 9, 59, tzinfo=UTC))
        session.add(runner)
        await session.commit()
        assert await cost_report.note_night(session, OWNER, tmp_path) is None, "a Claude session is writing"
        runner.state = "idle"
        await session.commit()
        report = await cost_report.note_night(session, OWNER, tmp_path)
        await session.commit()
    assert report and report["night"] == NIGHT.isoformat()
