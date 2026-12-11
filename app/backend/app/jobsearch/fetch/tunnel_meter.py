"""The tunnel's own byte counter (the owner, 2026-12-01: "yes, add both [tunnel counter, Claude Code telemetry]" and
"baseline the bandwidth just like we do for other things"; docs/PRD.md 28.18). The launcher starts wireproxy with its
`-i` listener on loopback (page port + 300) when that port is free, and `GET /metrics` there answers key=value lines,
`rx_bytes=` and `tx_bytes=` for each peer, cumulative since wireproxy began. This module reads it once a minute and
keeps the change for each calendar day of the owner's zone in the day's cost row (`js_cost_nights.data["tunnel"]`),
where the nightly scorecard and `night.summary` find it. It is what actually went through the tunnel, WireGuard framing
included, so it is larger than the bodies the app counts (`traffic.py`, `work/resources.py`).

**It is a read of our own child, not of a site.** It does not go through the fetcher, the egress guard, host stops,
`traffic.py` or robots rules, uses no proxy, and any failure (no answer, a status other than 200, an unreadable body) is
a quiet nothing: no refusal, rest, pause or stop. The body holds the tunnel's endpoint address, so it is never logged.
Nothing runs when `settings.egress_info` is blank (no tunnel, or its counter port was taken).

**What a restart does.** The first read after the engine starts only sets the last figures, and a wireproxy restart
shows as a counter that went down (the new figure is then the change), so at most one interval is lost. A day's
shares (what the app's own counters say each function moved, a floor) are stored as None, never zero, when the engine
restarted in the day, because the app's counters begin again with it."""

import asyncio
import contextlib
import logging
import weakref
from datetime import UTC, datetime

import httpx
from sqlalchemy import select

from app import db
from app.jobsearch.models import CostNight
from app.jobsearch.work import hours
from app.settings import settings

log = logging.getLogger(__name__)

POLL_SECONDS = 60
FLUSH_SECONDS = 600
TIMEOUT_SECONDS = 5

_last: list[tuple[int, int] | None] = [None]  # the counter's last reading
_pending: dict = {}  # day -> {"rx", "tx", "since"}: the change not yet written
_ledger: dict = {}  # day -> {"base", "end"}: the app's own counters at the day's first and latest reading
_began: set = set()  # days this process has written into a row
_flushed_at: list[datetime | None] = [None]


def reset() -> None:
    """Forget everything held in memory (the tests use it)."""
    _last[0] = None
    _pending.clear()
    _ledger.clear()
    _began.clear()
    _flushed_at[0] = None


def parse(body: str) -> tuple[int, int]:
    """The received and sent bytes, summed over every peer; every other line is ignored and garbage is (0, 0)."""
    rx = tx = 0
    for line in (body or "").splitlines():
        name, _, value = line.strip().partition("=")
        if name in ("rx_bytes", "tx_bytes") and value.strip().isdigit():
            if name == "rx_bytes":
                rx += int(value)
            else:
                tx += int(value)
    return rx, tx


def _function_bytes() -> dict[str, dict[str, int]]:
    """What the app's own ledger holds so far for each function: the body bytes down and up, plain and page browser."""
    from app.jobsearch.work import resources

    out: dict[str, dict[str, int]] = {}
    for (scope, metric), value in list(resources._c.items()):
        if scope == resources.SYS or metric not in ("down", "pdown", "up", "pup"):
            continue
        got = out.setdefault(scope, {"rx": 0, "tx": 0})
        got["rx" if metric in ("down", "pdown") else "tx"] += int(value)
    return out


def _shares(day) -> dict[str, dict[str, int]]:
    base, end = _ledger[day]["base"], _ledger[day]["end"]
    shares = {}
    for fn, got in end.items():
        was = base.get(fn, {"rx": 0, "tx": 0})
        rx, tx = got["rx"] - was["rx"], got["tx"] - was["tx"]
        if rx > 0 or tx > 0:
            shares[fn] = {"rx": max(rx, 0), "tx": max(tx, 0)}
    return shares


def note(rx: int, tx: int, now: datetime) -> None:
    """One reading of the counter: the change since the last one goes to the day it was read in."""
    before, _last[0] = _last[0], (rx, tx)
    day = hours.day_of(now)
    ledger = _function_bytes()
    _ledger.setdefault(day, {"base": ledger, "end": ledger})  # the first reading of the day is where its shares begin
    if before is None:
        return
    d_rx = rx - before[0] if rx >= before[0] else rx
    d_tx = tx - before[1] if tx >= before[1] else tx
    entry = _pending.setdefault(day, {"rx": 0, "tx": 0, "since": now})
    entry["rx"] += d_rx
    entry["tx"] += d_tx
    _ledger[day]["end"] = ledger


async def poll(client: httpx.AsyncClient, url: str, now: datetime | None = None) -> None:
    """Read the counter once. Any failure is a quiet nothing."""
    try:
        answer = await client.get(f"{url.rstrip('/')}/metrics", timeout=TIMEOUT_SECONDS)
        if answer.status_code != 200:
            return
        rx, tx = parse(answer.text)
    except Exception:  # a meter that fails says nothing and changes nothing
        return
    if rx or tx:
        note(rx, tx, now or datetime.now(UTC))


async def flush(owner: str, day=None) -> None:
    """Add what is pending (for `day`, or for every day, the oldest first) into the day's cost row. One short writer
    transaction for each day; no network inside it. One flush at a time (the step's and the stop's cannot count the same
    bytes twice), and a day's figures are taken before the write and subtracted after it, so what a reading adds while
    the row is being written stays pending for the next flush (deep review 2, item 58)."""
    async with _flushing():
        for each in sorted(_pending) if day is None else ([day] if day in _pending else []):
            entry = _pending[each]
            took_rx, took_tx = entry["rx"], entry["tx"]
            if not took_rx and not took_tx:
                continue
            async with db.session_factory()() as session:
                row = (await session.execute(select(CostNight).where(
                    CostNight.owner == owner, CostNight.night == each))).scalar()
                if row is None:
                    row = CostNight(owner=owner, night=each, total_usd=0.0, sessions=0, data={})
                    session.add(row)
                data = dict(row.data or {})
                had = data.get("tunnel")
                rx = (had["rx_bytes"] if had else 0) + took_rx
                tx = (had["tx_bytes"] if had else 0) + took_tx
                # An entry an earlier engine wrote, or one that has no shares, leaves the day's shares unknown.
                restarted = had is not None and (each not in _began or had.get("shares") is None)
                data["tunnel"] = {
                    "rx_bytes": rx, "tx_bytes": tx, "total_bytes": rx + tx, "total_gb": round((rx + tx) / 1e9, 3),
                    "shares": None if restarted else _shares(each),
                    "measured_from": (had or {}).get("measured_from") or entry["since"].isoformat()}
                row.data = data
                await session.flush()
                await session.commit()
            _began.add(each)
            entry["rx"] -= took_rx
            entry["tx"] -= took_tx
        for each in [d for d, e in _pending.items() if not e["rx"] and not e["tx"] and d != hours.day_of()]:
            _pending.pop(each, None)


_FLUSH_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()


def _flushing() -> asyncio.Lock:
    """The flush's lock for the running loop (a lock belongs to the loop it is used in)."""
    loop = asyncio.get_running_loop()
    return _FLUSH_LOCKS.setdefault(loop, asyncio.Lock())


async def step(client: httpx.AsyncClient, url: str, owner: str, now: datetime | None = None) -> None:
    """One minute's work: read the counter; write when ten minutes have passed or the day changed."""
    now = now or datetime.now(UTC)
    await poll(client, url, now)
    last, today = _flushed_at[0], hours.day_of(now)
    moved = [d for d, e in _pending.items() if e["rx"] or e["tx"]]
    if moved and (last is None or (now - last).total_seconds() >= FLUSH_SECONDS or any(d != today for d in moved)):
        _flushed_at[0] = now
        try:
            await flush(owner)
        except Exception:
            log.warning("the tunnel's byte count could not be stored this time")


async def loop(owner: str | None = None) -> None:
    """The engine's task: read the counter every minute until cancelled."""
    if not settings.egress_info:
        return
    who = owner or settings.owner
    async with httpx.AsyncClient(trust_env=False) as client:
        while True:
            await step(client, settings.egress_info, who)
            await asyncio.sleep(POLL_SECONDS)


async def stop(owner: str | None = None) -> None:
    """The engine ends: what is pending goes to the day's row."""
    with contextlib.suppress(Exception):
        await flush(owner or settings.owner)
