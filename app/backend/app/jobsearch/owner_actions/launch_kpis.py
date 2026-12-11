"""`launch.kpis`: how Launch in Browser did, for the morning report (the owner, 2026-12-01: "yes, add the KPIs").
A read of the last runs (the times Launch kept on its row, `browser/go.py` `GoRun`) and the last packets (what their
seats cost and how many rounds they took, from `SeatRun`). It writes nothing and has no screen."""

from datetime import datetime
from typing import Any

from pydantic import Field
from sqlalchemy import select

from app.jobsearch.models import GoRun, Opportunity, Packet, SeatRun
from app.jobsearch.owner_actions.registry import Args, Ctx, Outcome, register
from app.jobsearch.pool import cost_report
from app.jobsearch.profile import store as profile_store
from app.jobsearch.writing import packets
from app.jobsearch.writing.packet_writer import FINAL_FIX, FIX

#: The most runs or packets one read gives.
MOST = 50
FIXES = (FIX, FINAL_FIX)


def _at(stamp: str | None) -> datetime | None:
    return cost_report._when(stamp)


def _minutes(first: datetime | None, last: datetime | None) -> float | None:
    return round((last - first).total_seconds() / 60, 1) if first is not None and last is not None else None


def run_row(record: dict) -> dict:
    """One Launch run as the KPIs say it: what was kept on the row, and the minutes between its steps."""
    pressed, checks = _at(record.get("pressed_at")), _at(record.get("checks_done_at"))
    packets_done, opened = _at(record.get("packets_done_at")), _at(record.get("window_opened_at"))
    return {
        **record,
        "minutes_to_checks": _minutes(pressed, checks),
        "minutes_to_packets": _minutes(checks, packets_done),
        "minutes_to_window": _minutes(pressed, opened),
    }


def seat_usd(run: SeatRun, s) -> float:
    """What one seat run cost: Claude Code's own figure when it gave one, else its tokens at its own model's prices."""
    if run.cost_usd is not None:
        return float(run.cost_usd)
    fresh = max(run.input_tokens - run.cache_read_tokens - run.cache_write_tokens, 0)
    return cost_report.message_usd(run.model, {
        "input_tokens": fresh, "cache_read_input_tokens": run.cache_read_tokens,
        "cache_creation_input_tokens": run.cache_write_tokens, "output_tokens": run.output_tokens}, s)


def packet_row(packet: Packet, runs: list[SeatRun], s) -> dict:
    """One packet's KPIs from its seat runs: seats, fix rounds, whether it was right the first time, its tokens and
    cents, and the minutes from the ask to a finished packet."""
    cache_read = sum(r.cache_read_tokens for r in runs)
    cache_write = sum(r.cache_write_tokens for r in runs)
    fix_rounds = sum(1 for r in runs if r.element in FIXES)
    ended = [r.ended_at for r in runs if r.ended_at]
    done = packet.written_at or (max(ended) if ended and packet.status != "writing" else None)
    return {
        "packet_id": str(packet.id), "role_id": str(packet.role_id), "version": packet.version,
        "status": packet.status, "launch_asked": packets.launched(packet),
        "seats": len(runs), "fix_rounds": fix_rounds, "first_try": bool(runs) and fix_rounds == 0,
        "tokens": {"input": max(sum(r.input_tokens for r in runs) - cache_read - cache_write, 0),
                   "cache_read": cache_read, "cache_write": cache_write,
                   "output": sum(r.output_tokens for r in runs)},
        "cents": round(sum(seat_usd(r, s) for r in runs) * 100, 2),
        "minutes": _minutes(packet.created_at, done),
        "asked_at": packet.created_at.isoformat() if packet.created_at else None,
    }


class KpiArgs(Args):
    runs: int = Field(10, ge=1, le=MOST, description="How many of the last Launch runs to give.")
    packets: int = Field(20, ge=1, le=MOST, description="How many of the last packets to give.")
    launch_only: bool = Field(False, description="Only packets Launch asked for.")


def _summary(rows: list[dict]) -> dict[str, Any]:
    n = len(rows)
    if not n:
        return {"packets": 0}
    timed = [r["minutes"] for r in rows if r["minutes"] is not None]
    return {"packets": n, "first_try": sum(r["first_try"] for r in rows),
            "cents_each": round(sum(r["cents"] for r in rows) / n, 2),
            "minutes_each": round(sum(timed) / len(timed), 1) if timed else None}


@register("launch.kpis", "How Launch in Browser did: its last runs (minutes from the press to the checks, the packets "
          "and the opened window; roles taken, closed at the check, packets built, failed or timed out) and its last "
          "packets (seats, fix rounds, first try, tokens by kind, cents, minutes from the ask to ready).", KpiArgs)
async def launch_kpis(ctx: Ctx, args: KpiArgs) -> Outcome:
    s, owner = ctx.session, ctx.owner
    row = await s.get(GoRun, owner)
    kept = (row.kpi or {}).get("runs", []) if row is not None else []
    runs = [run_row(r) for r in reversed(kept[-args.runs:]) if isinstance(r, dict)]
    query = select(Packet).where(Packet.owner == owner, Packet.instance_id.is_not(None)).order_by(
        Packet.created_at.desc())
    found = (await s.scalars(query.limit(args.packets * (4 if args.launch_only else 1)))).all()
    if args.launch_only:
        found = [p for p in found if packets.launched(p)][:args.packets]
    ids = [p.instance_id for p in found]
    by_instance: dict = {}
    if ids:
        for r in (await s.scalars(select(SeatRun).where(SeatRun.instance_id.in_(ids)).order_by(
                SeatRun.started_at))).all():
            by_instance.setdefault(r.instance_id, []).append(r)
    settings = (await profile_store.current(s, owner)).settings
    rows = [packet_row(p, by_instance.get(p.instance_id, []), settings) for p in found]
    titles = {str(i): (t, c) for i, t, c in (await s.execute(
        select(Opportunity.id, Opportunity.title, Opportunity.company).where(
            Opportunity.id.in_([p.role_id for p in found])))).all()} if found else {}
    for r in rows:
        r["role"] = " at ".join(x for x in titles.get(r["role_id"], ("", "")) if x) or None
    return Outcome(result={"runs": runs, "packets": rows, "packet_summary": _summary(rows)})
