"""The tunnel's byte counter (`fetch/tunnel_meter.py`): wireproxy's /metrics read from the launcher's loopback
listener, the change kept for each calendar day in the day's cost row. Fakes only: a mock transport for the endpoint,
the app's own counters, an injected clock; no wireproxy runs."""

import asyncio
import contextlib
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.fetch import tunnel_meter
from app.jobsearch.models import CostNight
from app.jobsearch.work import resources
from app.settings import settings
from tests.support import OWNER

URL = "http://127.0.0.1:8730"
T0 = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
DAY = date(2026, 11, 22)


def metrics(*peers: tuple[int, int]) -> str:
    out = ["# wireproxy", "private_key=REDACTED"]
    for n, (rx, tx) in enumerate(peers):
        out += [f"public_key=peer{n}", "endpoint=203.0.113.9:51820", f"rx_bytes={rx}", f"tx_bytes={tx}"]
    return "\n".join(out)


def client(answer) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(answer))


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(settings, "timezone", "UTC")
    tunnel_meter.reset()
    yield
    tunnel_meter.reset()


async def _row(day=DAY) -> CostNight | None:
    async with db.session_factory()() as session:
        found = await session.execute(select(CostNight).where(CostNight.owner == OWNER, CostNight.night == day))
        return found.scalar()


def test_parse_sums_every_peer_and_ignores_the_other_lines():
    assert tunnel_meter.parse(metrics((10, 5), (7, 3))) == (17, 8)
    assert tunnel_meter.parse("private_key=REDACTED\nrx_bytes=abc") == (0, 0)
    assert tunnel_meter.parse("<html>nope") == (0, 0) and tunnel_meter.parse("") == (0, 0)


async def test_the_first_read_counts_nothing_and_the_second_adds_the_change():
    reading = [(100, 40)]
    async with client(lambda r: httpx.Response(200, text=metrics(reading[0]))) as c:
        await tunnel_meter.poll(c, URL, T0)
        assert tunnel_meter._pending == {}
        reading[0] = (160, 70)
        await tunnel_meter.poll(c, URL, T0 + timedelta(minutes=1))
    assert tunnel_meter._pending[DAY]["rx"] == 60 and tunnel_meter._pending[DAY]["tx"] == 30


async def test_a_lower_counter_after_a_wireproxy_restart_adds_the_new_value():
    reading = [(1000, 500)]
    async with client(lambda r: httpx.Response(200, text=metrics(reading[0]))) as c:
        await tunnel_meter.poll(c, URL, T0)
        reading[0] = (30, 20)
        await tunnel_meter.poll(c, URL, T0 + timedelta(minutes=1))
    assert (tunnel_meter._pending[DAY]["rx"], tunnel_meter._pending[DAY]["tx"]) == (30, 20)


@pytest.mark.parametrize("answer", [
    lambda r: httpx.Response(500, text="boom"),
    lambda r: (_ for _ in ()).throw(httpx.ConnectTimeout("slow")),
    lambda r: httpx.Response(200, text="not a metrics page"),
])
async def test_a_failed_or_unreadable_answer_changes_nothing_and_raises_nothing(answer):
    async with client(answer) as c:
        await tunnel_meter.poll(c, URL, T0)
        await tunnel_meter.poll(c, URL, T0 + timedelta(minutes=1))
    assert tunnel_meter._pending == {} and tunnel_meter._last[0] is None


async def test_a_flush_makes_the_row_when_the_night_had_no_session_and_two_flushes_add(js):
    tunnel_meter.note(100, 50, T0)
    tunnel_meter.note(1_100_000_100, 500_000_050, T0 + timedelta(minutes=1))
    await tunnel_meter.flush(OWNER)
    row = await _row()
    assert row is not None and row.total_usd == 0 and row.sessions == 0
    t = row.data["tunnel"]
    assert t["rx_bytes"] == 1_100_000_000 and t["tx_bytes"] == 500_000_000 and t["total_gb"] == 1.6
    assert t["measured_from"] == (T0 + timedelta(minutes=1)).isoformat()
    tunnel_meter.note(1_100_000_100 + 2_000_000_000, 500_000_050, T0 + timedelta(minutes=2))
    await tunnel_meter.flush(OWNER)
    t = (await _row()).data["tunnel"]
    assert t["rx_bytes"] == 3_100_000_000 and t["total_gb"] == 3.6


async def test_a_flush_adds_into_an_existing_row_without_touching_its_other_keys(js):
    async with db.session_factory()() as session:
        session.add(CostNight(owner=OWNER, night=DAY, total_usd=4.5, sessions=3, data={"total": {"usd": 4.5}}))
        await session.commit()
    tunnel_meter.note(0, 0, T0)
    tunnel_meter.note(10, 20, T0 + timedelta(minutes=1))
    await tunnel_meter.flush(OWNER)
    row = await _row()
    assert row.total_usd == 4.5 and row.sessions == 3 and row.data["total"] == {"usd": 4.5}
    assert row.data["tunnel"]["total_bytes"] == 30


async def test_a_day_change_flushes_the_old_day_to_the_old_row(js):
    tunnel_meter.note(1, 1, T0)
    tunnel_meter.note(101, 1, T0 + timedelta(hours=11))  # 23:00
    tunnel_meter.note(201, 1, T0 + timedelta(hours=13))  # 01:00 next day
    async with client(lambda r: httpx.Response(200, text=metrics((201, 1)))) as c:
        await tunnel_meter.step(c, URL, OWNER, T0 + timedelta(hours=13))
    old, new = await _row(DAY), await _row(DAY + timedelta(days=1))
    assert old.data["tunnel"]["rx_bytes"] == 100 and new.data["tunnel"]["rx_bytes"] == 100


async def test_shares_come_from_the_apps_counters_and_are_unknown_after_a_restart(js, monkeypatch):
    monkeypatch.setattr(resources, "_c", resources.defaultdict(float))
    tunnel_meter.note(0, 0, T0)
    resources.add("some_function", "down", 700)
    resources.add("some_function", "pdown", 300)
    resources.add("some_function", "up", 5)
    tunnel_meter.note(2000, 10, T0 + timedelta(minutes=1))
    await tunnel_meter.flush(OWNER)
    assert (await _row()).data["tunnel"]["shares"] == {"some_function": {"rx": 1000, "tx": 5}}
    tunnel_meter.reset()  # the engine restarted in the day
    tunnel_meter.note(0, 0, T0 + timedelta(minutes=5))
    tunnel_meter.note(50, 5, T0 + timedelta(minutes=6))
    await tunnel_meter.flush(OWNER)
    t = (await _row()).data["tunnel"]
    assert t["shares"] is None and t["rx_bytes"] == 2050


async def test_the_client_has_no_proxy_and_nothing_runs_without_an_address(monkeypatch):
    built = []
    real = httpx.AsyncClient

    def spy(*a, **k):
        built.append(k)
        return real(*a, **k)

    monkeypatch.setattr(tunnel_meter.httpx, "AsyncClient", spy)
    monkeypatch.setattr(settings, "egress_info", "")
    await tunnel_meter.loop()
    assert built == [], "no address: nothing is built, nothing runs"
    monkeypatch.setattr(settings, "egress_info", URL)
    task = asyncio.create_task(tunnel_meter.loop())
    await asyncio.sleep(0)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert built and built[0].get("trust_env") is False and "proxy" not in built[0] and "proxies" not in built[0]


async def test_bytes_noted_while_a_flush_is_writing_are_kept_for_the_next_flush(js, monkeypatch):
    """Deep review 2, item 58 (docs/PRD.md 28.18): the flush took the pending figures, awaited the write and then set
    them to zero, so what a minute's reading added in between was lost."""
    tunnel_meter.note(0, 0, T0)
    tunnel_meter.note(100, 10, T0 + timedelta(minutes=1))
    real = tunnel_meter._shares

    def shares_while_a_reading_comes(day):
        tunnel_meter.note(160, 25, T0 + timedelta(minutes=2))  # arrives while the row is being written
        return real(day)

    monkeypatch.setattr(tunnel_meter, "_shares", shares_while_a_reading_comes)
    await tunnel_meter.flush(OWNER)
    left = tunnel_meter._pending.get(DAY, {})
    assert (left.get("rx", 0), left.get("tx", 0)) == (60, 15)
    assert (await _row()).data["tunnel"]["rx_bytes"] == 100
    monkeypatch.setattr(tunnel_meter, "_shares", real)
    await tunnel_meter.flush(OWNER)
    assert (await _row()).data["tunnel"]["rx_bytes"] == 160
